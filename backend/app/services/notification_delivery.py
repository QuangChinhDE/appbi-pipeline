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
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, ErrorCategory
from app.core.logging import log_event
from app.core.secrets import secret_store
from app.models.enums import AlertEventType, NotificationStatus, ProductResourceType, Severity
from app.models.ops import Notification, NotificationChannel

logger = logging.getLogger(__name__)

#: A Base Chat webhook message cannot expand on click -- that needs an
#: interactive app, not an incoming webhook -- so a "+N more" chip is a dead end:
#: the reader can never see the hidden names. List every affected table instead.
#: The only reason to ever omit one is Base Chat's own ~2000-char section limit;
#: build_payload trims on a table boundary and says plainly how many remain, so
#: the message never cuts a name in half or implies a click that does nothing.
#: This hard cap only guards against a pathological pipeline with a huge stream
#: count producing an absurd query/message; realistic pipelines fall well under.
_IMPACT_MAX = 200
#: Base Chat rejects a section whose text exceeds this; keep the list within it.
_SECTION_LIMIT = 2000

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


def _deep_link(note: Notification, base_url: str | None = None) -> tuple[str, str] | None:
    """A (url, label) into the app for the resource this notification names.

    `base_url` is the host the workspace is actually reached on, learned from
    requests; it falls back to `frontend_base_url`. So the button points at
    localhost in dev and at the forwarded domain in production without anyone
    configuring it. Returns None when there is nothing to point at.
    """
    base = (base_url or settings.frontend_base_url).rstrip("/")
    ws = note.workspace_id
    link = _RESOURCE_LINK.get(note.resource_type) if note.resource_type else None
    if link and note.resource_id:
        segment, query, label = link
        return f"{base}/workspaces/{ws}/{segment}/{note.resource_id}{query}", label
    if note.run_id:
        return f"{base}/workspaces/{ws}/runs/{note.run_id}?tab=summary", "View the run"
    return None


def _local_time_label(dt: datetime | None, tz_name: str | None) -> str | None:
    """Format a UTC instant in the workspace's timezone, e.g. `14:00 14/12/2026
    (GMT+7)`.

    Notifications are written by a worker that has no request and therefore no
    reader's timezone, so the instant is stored in UTC. Delivery is where a
    reader finally exists: the workspace sets a timezone (default Asia/Bangkok,
    UTC+7), and the message shows the error time in it rather than in UTC, which
    is what an operator actually reads the clock against.
    """
    if dt is None:
        return None
    try:
        zone = ZoneInfo(tz_name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    local = dt.astimezone(zone)
    offset = local.utcoffset() or timedelta()
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    hh, mm = divmod(abs(minutes), 60)
    gmt = f"GMT{sign}{hh}" + (f":{mm:02d}" if mm else "")
    return local.strftime("%H:%M %d/%m/%Y") + f" ({gmt})"


def _affected_tables_text(names: list[str]) -> str:
    """The "Affected tables" section text, listing every table it can.

    A webhook message is not interactive, so the whole list must be readable in
    place. We only ever hold tables back when the full line would exceed Base
    Chat's section limit, and then we keep whole table names and append a plain
    "and N more" -- never a "+N" that looks clickable and never a name cut in
    half mid-string.
    """
    prefix = "*Affected tables:* "
    marked = [f"`{name}`" for name in names]
    full = prefix + ", ".join(marked)
    if len(full) <= _SECTION_LIMIT:
        return full
    kept: list[str] = []
    for mark in marked:
        remaining = len(marked) - len(kept) - 1
        trial = prefix + ", ".join([*kept, mark]) + f", and {remaining} more"
        if len(trial) > _SECTION_LIMIT:
            break
        kept.append(mark)
    hidden = len(marked) - len(kept)
    return prefix + ", ".join(kept) + f", and {hidden} more"


def build_payload(
    note: Notification,
    *,
    tz_name: str | None = None,
    impact: list[str] | None = None,
    base_url: str | None = None,
) -> dict:
    """A Base Chat block message built from a notification.

    Mirrors the Slack-style block body Base Chat accepts: a header, the detail,
    the affected tables (summarised), a context line carrying the error time in
    the workspace timezone, and -- when the notification names a resource -- an
    actions block with a button that deep-links into the app. Base Chat requires
    a button to carry an `action_id`. Only text already shown in-app is
    included, never a credential or connection string.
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
    if impact:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": _affected_tables_text(impact)},
        })
    context = note.event_type.value.replace("_", " ").title()
    if note.occurrence_count and note.occurrence_count > 1:
        context += f" · ×{note.occurrence_count}"
    elements = [{"type": "plain_text", "text": context}]
    when = _local_time_label(note.last_seen_at or note.created_at, tz_name)
    if when:
        elements.append({"type": "plain_text", "text": f"🕒 {when}"})
    blocks.append({"type": "context", "elements": elements})
    link = _deep_link(note, base_url)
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


async def _workspace_meta(session: AsyncSession, workspace_id) -> tuple[str | None, str | None]:
    """The (timezone, external base URL) a workspace's notifications render with."""
    from app.models.identity import Workspace

    row = (await session.execute(
        select(Workspace.timezone, Workspace.app_base_url).where(Workspace.id == workspace_id)
    )).first()
    if row is None:
        return None, None
    return row[0], row[1]


async def _impact_tables(session: AsyncSession, note: Notification) -> list[str] | None:
    """The destination tables a failing pipeline writes.

    A pipeline's selected streams become `namespace.stream_name` tables in the
    destination, so naming them tells an operator which datasets a failure
    touches. Every selected table is returned (up to a pathological-case safety
    bound); build_payload decides how many fit in the message. The webhook cannot
    expand on click, so holding tables back behind a "+N more" chip would hide
    them for good -- we list them all instead.
    """
    if note.resource_type is not ProductResourceType.PIPELINE or note.resource_id is None:
        return None
    from app.models.integration import PipelineStream

    rows = (await session.execute(
        select(PipelineStream.namespace, PipelineStream.stream_name).where(
            PipelineStream.pipeline_id == note.resource_id,
            PipelineStream.selected.is_(True),
        ).order_by(PipelineStream.stream_name).limit(_IMPACT_MAX)
    )).all()
    if not rows:
        return None
    return [f"{ns}.{sn}" if ns else sn for ns, sn in rows]


async def _http_post(url: str, body: dict) -> None:
    import httpx

    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        response = await client.post(url, json=body)
        response.raise_for_status()


def _safe_delivery_error(exc: Exception) -> str:
    """A credential-safe one-line reason for a failed delivery.

    `str(exc)` on an httpx error contains the request URL -- which is the secret
    webhook token -- and this string is persisted to `last_error` and shown in
    the UI, so it must never be used directly. Only the HTTP status (not a URL)
    and our own already-safe messages are surfaced.
    """
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return f"The webhook returned HTTP {exc.response.status_code}."
    if isinstance(exc, httpx.RequestError):
        return "Could not reach the webhook endpoint."
    if isinstance(exc, ValueError):
        # Raised by this module (e.g. "channel has no endpoint URL"); no URL in it.
        return str(exc)[:500]
    return type(exc).__name__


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
        tz_name, base_url = await _workspace_meta(session, workspace_id)
        notes = list((await session.scalars(
            select(Notification).where(
                Notification.workspace_id == workspace_id,
                Notification.delivered_at.is_(None),
                Notification.status == NotificationStatus.NEW,
                Notification.created_at >= cutoff,
            ).order_by(Notification.created_at)
        )).all())

        for note in notes:
            impact = await _impact_tables(session, note)
            payload = build_payload(note, tz_name=tz_name, impact=impact, base_url=base_url)
            sent = False
            for channel in ws_channels:
                if not _applies(note, channel):
                    continue
                try:
                    url = await resolve(channel)
                    if not url:
                        raise ValueError("channel has no endpoint URL")
                    await post(url, payload)
                    channel.last_delivery_at = utcnow()
                    channel.last_error = None
                    sent = True
                except Exception as exc:  # noqa: BLE001 - one channel must not break another
                    # The URL is a secret. httpx bakes the full request URL --
                    # token and all -- into str(HTTPStatusError) and into most
                    # transport errors, and last_error is persisted and returned
                    # verbatim to the UI. So store a sanitized string, never
                    # str(exc), the same way send_test classifies its failures.
                    channel.last_error = _safe_delivery_error(exc)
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
    # A webhook that rejects the test, or that cannot be reached, is a normal
    # outcome the operator must see and act on -- a wrong URL or a revoked
    # token -- not a server fault. Letting httpx's exception bubble turned it
    # into the generic 500 "something unexpected went wrong", which told the
    # operator nothing and looked like our bug. Classify it instead, and never
    # put the URL (it is the secret) into the message or details.
    import httpx

    try:
        await _http_post(url, body)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise AppError(
            f"The webhook rejected the test message (HTTP {status}).",
            code="WEBHOOK_TEST_FAILED",
            category=ErrorCategory.VALIDATION,
            status_code=502,
            details={"status": status},
        ) from exc
    except httpx.RequestError as exc:
        raise AppError(
            "Could not reach the webhook endpoint.",
            code="WEBHOOK_TEST_FAILED",
            category=ErrorCategory.VALIDATION,
            status_code=502,
        ) from exc

    # The test reached the endpoint and it accepted the message: record it on the
    # channel so the result is a persistent "last sent" marker on the row, not a
    # toast that vanishes after a few seconds. A success here also clears a stale
    # `last_error` left by an earlier failed real delivery -- the channel works
    # now. The router commits on this success path (it does not on failure, where
    # the AppError above rolls the request back).
    channel.last_delivery_at = utcnow()
    channel.last_error = None
