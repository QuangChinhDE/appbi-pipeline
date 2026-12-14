"""Outbound delivery to a Base Chat webhook.

Delivery is isolated from the notification write and driven off a query of
undelivered rows, so these exercise `flush` against a fake session and a fake
poster -- no network, no database. The webhook URL is a credential: it is read
from the secret store, never stored on the channel row, and never appears in a
payload or a log.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

from app.models.enums import (
    AlertEventType, NotificationChannelKind, NotificationStatus, ProductResourceType, Severity,
)
from app.models.ops import Notification, NotificationChannel
from app.services import notification_delivery as delivery

WS = uuid.uuid4()
NOW = datetime.now(timezone.utc)
URL = "https://platform.base.vn/webhook/incoming/SECRET-TOKEN-xyz/send"


class _Scalars:
    def __init__(self, rows): self._rows = rows
    def all(self): return self._rows
    def first(self): return self._rows[0] if self._rows else None


class _FakeSession:
    def __init__(self, channels, notes):
        self.channels = channels
        self.notes = notes

    async def scalars(self, stmt):
        s = str(stmt)
        if "notification_channels" in s:
            return _Scalars(self.channels)
        if "notifications" in s:
            return _Scalars(self.notes)
        return _Scalars([])

    async def scalar(self, stmt):
        # Workspace timezone lookup and the impact-count query: the fake keeps
        # delivery simple (no timezone, no affected-table list).
        return None

    async def execute(self, stmt):
        return _Scalars([])


def _channel(min_severity=Severity.ERROR, send_recovery=True, enabled=True):
    return NotificationChannel(
        id=uuid.uuid4(), workspace_id=WS, name="Ops chat",
        kind=NotificationChannelKind.WEBHOOK, secret_ref="secret://test/abc",
        min_severity=min_severity, send_recovery=send_recovery, enabled=enabled,
    )


def _note(severity=Severity.ERROR, event_type=AlertEventType.RUN_FAILED):
    return Notification(
        id=uuid.uuid4(), workspace_id=WS, event_type=event_type, severity=severity,
        title="Pipeline 'Orders' failed to sync", body="upstream timed out",
        dedup_key="k", occurrence_count=1, status=NotificationStatus.NEW,
        resource_type=ProductResourceType.PIPELINE, resource_id=uuid.uuid4(),
        created_at=NOW,
    )


def _collector():
    sent = []

    async def poster(url, body):
        sent.append((url, body))

    return sent, poster


async def _const_url(_channel):
    return URL


def test_webhook_payload_shape():
    body = delivery.build_payload(_note())
    assert body["text"] == "Pipeline 'Orders' failed to sync"
    kinds = [b["type"] for b in body["blocks"]]
    assert kinds[0] == "header"
    assert "section" in kinds
    assert "context" in kinds
    assert body["blocks"][0]["text"]["text"].startswith("🔴")


def test_payload_carries_a_deep_link_button():
    # A notification naming a pipeline gets an actions button that links to it,
    # with the action_id Base Chat requires.
    body = delivery.build_payload(_note())
    actions = [b for b in body["blocks"] if b["type"] == "actions"]
    assert len(actions) == 1
    button = actions[0]["elements"][0]
    assert button["type"] == "button"
    assert button["action_id"]
    assert "/pipelines/" in button["url"]


def test_payload_shows_error_time_in_workspace_timezone():
    note = _note()
    note.created_at = datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)
    body = delivery.build_payload(note, tz_name="Asia/Bangkok")
    context = [b for b in body["blocks"] if b["type"] == "context"][0]
    texts = " ".join(e["text"] for e in context["elements"])
    # 07:00 UTC is 14:00 GMT+7.
    assert "14:00 14/12/2026" in texts
    assert "GMT+7" in texts


def test_payload_lists_every_affected_table():
    # A webhook message is not interactive, so every table must be named in
    # place -- no "+N more" chip the reader can never expand.
    tables = ["raw.orders", "raw.order_items", "raw.customers", "raw.payments",
              "raw.refunds", "raw.shipments", "raw.inventory", "raw.returns"]
    body = delivery.build_payload(_note(), impact=tables)
    sections = [b for b in body["blocks"] if b["type"] == "section"]
    joined = " ".join(s["text"]["text"] for s in sections)
    assert "Affected tables" in joined
    for name in tables:
        assert name in joined
    assert "more" not in joined  # nothing was collapsed


def test_payload_collapses_affected_tables_only_past_the_section_limit():
    # When the full list would overflow Base Chat's section limit, keep whole
    # table names and say plainly how many remain -- never cut a name in half
    # and never imply a clickable chip.
    tables = [f"raw.table_{i:03d}" for i in range(400)]
    body = delivery.build_payload(_note(), impact=tables)
    section = next(b for b in body["blocks"]
                   if b["type"] == "section" and "Affected tables" in b["text"]["text"])
    text = section["text"]["text"]
    assert len(text) <= 2000
    assert text.endswith("more")
    import re
    m = re.search(r"and (\d+) more", text)
    assert m is not None
    shown = text.count("`raw.table_")
    assert shown + int(m.group(1)) == len(tables)
    # No table name was cut mid-string: every shown name is the full 13 chars.
    assert "`raw.table_" in text and "…" not in text


def test_button_uses_the_workspace_host():
    # The deep link follows the host the workspace is reached on, not a static
    # config, so local and forwarded deployments both link correctly.
    body = delivery.build_payload(_note(), base_url="https://app.forwarded.example")
    button = [b for b in body["blocks"] if b["type"] == "actions"][0]["elements"][0]
    assert button["url"].startswith("https://app.forwarded.example/workspaces/")


def test_payload_without_a_resource_has_no_button():
    note = _note()
    note.resource_type = None
    note.resource_id = None
    note.run_id = None
    body = delivery.build_payload(note)
    assert all(b["type"] != "actions" for b in body["blocks"])


def test_delivery_respects_min_severity():
    sent, poster = _collector()
    channel = _channel(min_severity=Severity.ERROR)
    notes = [_note(severity=Severity.WARNING), _note(severity=Severity.CRITICAL)]
    sess = _FakeSession([channel], notes)
    delivered = asyncio.run(delivery.flush(sess, poster=poster, resolve_url=_const_url))
    # The WARNING is below the channel floor; only the CRITICAL goes out.
    assert delivered == 1
    assert len(sent) == 1
    assert notes[0].delivered_at is None
    assert notes[1].delivered_at is not None


def test_recovery_bypasses_severity_floor():
    sent, poster = _collector()
    channel = _channel(min_severity=Severity.ERROR, send_recovery=True)
    recovery = _note(severity=Severity.INFO, event_type=AlertEventType.RECOVERED)
    sess = _FakeSession([channel], [recovery])
    delivered = asyncio.run(delivery.flush(sess, poster=poster, resolve_url=_const_url))
    assert delivered == 1
    assert recovery.delivered_at is not None


def test_webhook_url_is_secret():
    # The channel row carries a ref, not the URL, and the URL never leaks into
    # the payload the poster is handed.
    channel = _channel()
    assert channel.secret_ref and "http" not in channel.secret_ref
    sent, poster = _collector()
    sess = _FakeSession([channel], [_note(severity=Severity.CRITICAL)])
    asyncio.run(delivery.flush(sess, poster=poster, resolve_url=_const_url))
    payload_json = json.dumps(sent[0][1])
    assert "SECRET-TOKEN" not in payload_json


def test_delivery_retries_and_is_isolated():
    # A failing endpoint raises nothing, leaves the note undelivered for a later
    # retry, and records the error on the channel.
    async def boom(url, body):
        raise RuntimeError("connection refused")

    channel = _channel()
    note = _note(severity=Severity.CRITICAL)
    sess = _FakeSession([channel], [note])
    delivered = asyncio.run(delivery.flush(sess, poster=boom, resolve_url=_const_url))
    assert delivered == 0
    assert note.delivered_at is None
    assert channel.last_error is not None


def test_delivery_error_never_leaks_the_webhook_url():
    # httpx bakes the full request URL (which carries the secret token) into
    # str(HTTPStatusError). flush must sanitize that before storing last_error,
    # which is persisted and returned to the UI. Regression for the credential
    # leak on the worker path (send_test's path was already covered).
    import httpx

    async def rejects(url, body):
        request = httpx.Request("POST", url)
        response = httpx.Response(404, request=request)
        response.raise_for_status()

    channel = _channel()
    note = _note(severity=Severity.CRITICAL)
    sess = _FakeSession([channel], [note])
    delivered = asyncio.run(delivery.flush(sess, poster=rejects, resolve_url=_const_url))
    assert delivered == 0
    assert channel.last_error is not None
    assert "SECRET-TOKEN" not in channel.last_error
    assert URL not in channel.last_error
    assert "platform.base.vn" not in channel.last_error
    assert "404" in channel.last_error


def test_send_test_maps_http_error_to_a_clean_envelope(monkeypatch):
    # A webhook that answers 404 is a wrong URL, not a server fault: send_test
    # must surface a WEBHOOK_TEST_FAILED AppError (shown localized) rather than
    # letting httpx bubble into the generic 500. The URL is a secret and must
    # not appear in the message or details.
    import httpx
    import pytest

    from app.core.errors import AppError

    async def fake_read_url(channel, session):
        return URL

    async def fake_post(url, body):
        request = httpx.Request("POST", url)
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("404", request=request, response=response)

    monkeypatch.setattr(delivery, "_read_url", fake_read_url)
    monkeypatch.setattr(delivery, "_http_post", fake_post)

    channel = _channel()
    with pytest.raises(AppError) as excinfo:
        asyncio.run(delivery.send_test(_FakeSession([channel], []), channel))
    err = excinfo.value
    assert err.code == "WEBHOOK_TEST_FAILED"
    assert err.status_code == 502
    assert err.details == {"status": 404}
    assert "SECRET-TOKEN" not in err.message
    assert "SECRET-TOKEN" not in json.dumps(err.details)


def test_send_test_records_last_delivery_on_success(monkeypatch):
    # A successful test stamps last_delivery_at and clears any stale last_error,
    # so the channel row shows a persistent "last sent" marker instead of relying
    # on a transient toast. The router commits this on the success path.
    async def fake_read_url(channel, session):
        return URL

    async def fake_post(url, body):
        return None

    monkeypatch.setattr(delivery, "_read_url", fake_read_url)
    monkeypatch.setattr(delivery, "_http_post", fake_post)

    channel = _channel()
    channel.last_error = "earlier failure"
    assert channel.last_delivery_at is None
    asyncio.run(delivery.send_test(_FakeSession([channel], []), channel))
    assert channel.last_delivery_at is not None
    assert channel.last_error is None


def test_send_test_maps_unreachable_endpoint(monkeypatch):
    import httpx
    import pytest

    from app.core.errors import AppError

    async def fake_read_url(channel, session):
        return URL

    async def fake_post(url, body):
        raise httpx.ConnectError("name resolution failed", request=httpx.Request("POST", url))

    monkeypatch.setattr(delivery, "_read_url", fake_read_url)
    monkeypatch.setattr(delivery, "_http_post", fake_post)

    channel = _channel()
    with pytest.raises(AppError) as excinfo:
        asyncio.run(delivery.send_test(_FakeSession([channel], []), channel))
    assert excinfo.value.code == "WEBHOOK_TEST_FAILED"
    assert "SECRET-TOKEN" not in excinfo.value.message
