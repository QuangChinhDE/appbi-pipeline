"""Push notifications to external channels (e.g. a Base Chat webhook).

Kept deliberately apart from `alerts.evaluate_run`: raising a notification is a
database write on the request/worker path, and a network POST to a third party
must never be allowed to stall or roll back that write. So delivery runs after
the fact, over its own query of undelivered notifications, the way the engine
outbox runs after an engine call -- a slow or broken endpoint costs a retry on
the next loop, nothing more.

The endpoint URL is a credential. It lives in the secret store, addressed by
`NotificationChannel.secret_ref`; it is never held on the channel row, returned
in an API response, or written to a log line.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import utcnow
from app.core.logging import log_event
from app.core.secrets import secret_store
from app.models.enums import AlertEventType, NotificationStatus, ProductResourceType, Severity
from app.models.ops import Notification, NotificationChannel

logger = logging.getLogger(__name__)

# Only recent notifications are considered for delivery, so an old backlog is
# not rescanned forever and a channel added today does not replay last month.
_LOOKBACK = timedelta(hours=6)
_HTTP_TIMEOUT = 10.0

_SEVERITY_RANK = {
    Severity.INFO: 0, Severity.WARNING: 1, Severity.ERROR: 2, Severity.CRITICAL: 3,
}
_SEVERITY_EMOJI = {
    Severity.INFO: "✅", Severity.WARNING: "⚠️", Severity.ERROR: "🔴", Severity.CRITICAL: "🚨",
}

#: A poster takes a URL and a JSON body and performs the POST, raising on any
#: non-2xx or transport error. Injected so tests never touch the network.
Poster = Callable[[str, dict], Awaitable[None]]
#: Resolves a channel's endpoint URL from the secret store.
UrlResolver = Callable[[NotificationChannel], Awaitable[str]]


# Where a notification's "Open …" button points, by the resource it names.
# `{tab}` kept empty where a screen has no meaningful default tab.
_RESOURCE_LINK = {
    ProductResourceType.PIPELINE: ("pipelines", "?tab=status", "Open pipeline"),
    ProductResourceType.SOURCE: ("sources", "?tab=overview", "Open source"),
    ProductResourceType.DESTINATION: ("destinations", "", "Open destination"),
}


def _deep_link(note: Notification) -> tuple[str, str] | None:
    """A (url, label) into the app for the resource this notification names.

    Built from `frontend_base_url`, the same base the OAuth redirect uses, so a
    deployment that sets a public host gets working links and localhost is the
    honest default otherwise. Returns None when there is nothing to point at.
    """
    base = settings.frontend_base_url.rstrip("/")
    ws = note.workspace_id
    link = _RESOURCE_LINK.get(note.resource_type) if note.resource_type else None
    if link and note.resource_id:
        segment, query, label = link
        return f"{base}/workspaces/{ws}/{segment}/{note.resource_id}{query}", label
    if note.run_id:
        return f"{base}/workspaces/{ws}/runs/{note.run_id}?tab=summary", "View the run"
    return None


def build_payload(note: Notification) -> dict:
    """A Base Chat block message built from a notification.

    Mirrors the Slack-style block body Base Chat accepts: a header, a section
    with the detail, a context line, and -- when the notification names a
    resource -- an actions block with a button that deep-links into the app so
    an operator can jump straight to the failing pipeline. Base Chat requires a
    button to carry an `action_id`. Only text already shown in-app is included,
    never a credential or connection string.
    """
    emoji = _SEVERITY_EMOJI.get(note.severity, "•")
    header = f"{emoji} {note.title}"
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": header[:150]}},
    ]
    if note.body:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": note.body[:2000]},
        })
    context = note.event_type.value.replace("_", " ").title()
    if note.occurrence_count and note.occurrence_count > 1:
        context += f" · ×{note.occurrence_count}"
    blocks.append({
        "type": "context",
        "elements": [{"type": "plain_text", "text": context}],
    })
    link = _deep_link(note)
    if link is not None:
        url, label = link
        blocks.append({
            "type": "actions",
            "elements": [{
                "type": "button",
                "action_id": "open_resource",
                "text": {"type": "plain_text", "text": f"{label} →"},
                "url": url,
                "style": "primary",
            }],
        })
    return {"text": note.title, "blocks": blocks}


def _applies(note: Notification, channel: NotificationChannel) -> bool:
    """Whether this notification should go to this channel.

    A recovery message rides on `send_recovery`, not on severity -- it is an
    INFO that must still reach a channel whose floor is ERROR, otherwise the
    "✅ recovered" follow-up to an ERROR alert would be silently dropped.
    """
    if note.event_type is AlertEventType.RECOVERED:
        return channel.send_recovery
    return _SEVERITY_RANK.get(note.severity, 0) >= _SEVERITY_RANK.get(channel.min_severity, 2)


async def _read_url(channel: NotificationChannel, session: AsyncSession) -> str:
    payload = await secret_store.read(session, channel.secret_ref)
    return str(payload.get("url", ""))


async def _http_post(url: str, body: dict) -> None:
    import httpx

    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        response = await client.post(url, json=body)
        response.raise_for_status()


async def flush(
    session: AsyncSession,
    *,
    poster: Poster | None = None,
    resolve_url: UrlResolver | None = None,
) -> int:
    """Deliver undelivered notifications to each enabled channel.

    Operates on the passed session and leaves committing to the caller (the
    worker), so a test can drive it with a fake session. Returns how many
    notifications were delivered to at least one channel.

    Failure is isolated per channel: a channel that errors records `last_error`
    and is skipped; its notifications keep `delivered_at = NULL` and are retried
    on the next flush. One bad endpoint never stops another, and never raises.
    """
    post = poster or _http_post

    async def resolve(channel: NotificationChannel) -> str:
        if resolve_url is not None:
            return await resolve_url(channel)
        return await _read_url(channel, session)

    channels = list((await session.scalars(
        select(NotificationChannel).where(NotificationChannel.enabled.is_(True))
    )).all())
    if not channels:
        return 0

    by_ws: dict = {}
    for channel in channels:
        by_ws.setdefault(channel.workspace_id, []).append(channel)

    cutoff = utcnow() - _LOOKBACK
    delivered = 0

    for workspace_id, ws_channels in by_ws.items():
        notes = list((await session.scalars(
            select(Notification).where(
                Notification.workspace_id == workspace_id,
                Notification.delivered_at.is_(None),
                Notification.status == NotificationStatus.NEW,
                Notification.created_at >= cutoff,
            ).order_by(Notification.created_at)
        )).all())

        for note in notes:
            sent = False
            for channel in ws_channels:
                if not _applies(note, channel):
                    continue
                try:
                    url = await resolve(channel)
                    if not url:
                        raise ValueError("channel has no endpoint URL")
                    await post(url, build_payload(note))
                    channel.last_delivery_at = utcnow()
                    channel.last_error = None
                    sent = True
                except Exception as exc:  # noqa: BLE001 - one channel must not break another
                    channel.last_error = str(exc)[:500]
                    # The URL is a secret: log the channel id, never the URL or
                    # the exception verbatim if it could echo the endpoint.
                    log_event(logger, logging.WARNING, "notification.delivery_failed",
                              channel_id=str(channel.id), error=type(exc).__name__)
            if sent:
                note.delivered_at = utcnow()
                delivered += 1

    return delivered


async def send_test(session: AsyncSession, channel: NotificationChannel) -> None:
    """Deliver a sample message so an operator can confirm a webhook works."""
    url = await _read_url(channel, session)
    if not url:
        raise ValueError("channel has no endpoint URL")
    body = {
        "text": "AppBI test notification",
        "blocks": [
            {"type": "header",
             "text": {"type": "plain_text", "text": "✅ AppBI test notification"}},
            {"type": "section",
             "text": {"type": "mrkdwn",
                      "text": f"Channel *{channel.name}* is connected."}},
        ],
    }
    await _http_post(url, body)
