"""Default notification listing hides resolved alerts.

The pilot complaint: a midnight transient failure self-recovers by morning,
but the resolved notification still clutters the alert page alongside active
ones.  After the fix, ``list_notifications`` defaults to active-only
(NEW + ACKNOWLEDGED) unless the caller explicitly passes ``status=ALL``.

Tested by building real ``Notification`` rows and routing queries through a
lightweight fake session that answers the two queries the function makes
(``_hidden`` and the notification listing itself).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from app.models.enums import NotificationStatus
from app.models.ops import Notification
from app.services.alerts import _ACTIVE_STATUSES, list_notifications

WS = uuid.uuid4()
NOW = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
USER = uuid.uuid4()


def _note(status: NotificationStatus, **kw) -> Notification:
    return Notification(
        id=kw.get("id", uuid.uuid4()),
        workspace_id=WS,
        event_type="RUN_FAILED",
        severity="WARNING",
        title="Orders sync failed",
        body="upstream timed out",
        resource_type="PIPELINE",
        resource_id=uuid.uuid4(),
        occurrence_count=1,
        status=status,
        created_at=NOW,
        **{k: v for k, v in kw.items() if k != "id"},
    )


# ---------------------------------------------------------------------------
# Constant sanity
# ---------------------------------------------------------------------------

def test_active_statuses_excludes_resolved():
    """RESOLVED must not be in the default active set."""
    assert NotificationStatus.RESOLVED not in _ACTIVE_STATUSES
    assert NotificationStatus.NEW in _ACTIVE_STATUSES
    assert NotificationStatus.ACKNOWLEDGED in _ACTIVE_STATUSES


# ---------------------------------------------------------------------------
# Fake session that answers the two queries list_notifications makes
# ---------------------------------------------------------------------------

class _Scalars:
    def __init__(self, rows):
        self._rows = rows
    def all(self):
        return self._rows


class _Ctx:
    """Minimal request context stub."""
    def __init__(self):
        self.workspace_id = WS
        self.user_id = USER
        self.permissions = {}
    def require(self, *a, **kw):
        pass  # skip permission check in test


class _ListSession:
    """Fake session that stores all notifications and filters by compiled SQL."""

    def __init__(self, notes: list[Notification]):
        self._notes = notes

    async def scalar(self, stmt):
        # _hidden helper calls resource_access.hidden_all which returns a dict;
        # we just need the excluding() clause to pass through — returning an
        # empty set is fine because all our test notes have resource_ids.
        return 0

    async def scalars(self, stmt):
        s = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        result = list(self._notes)

        # Filter by workspace
        result = [n for n in result if n.workspace_id == WS]

        # Simulate status filter from the WHERE clause
        if "IN ('NEW', 'ACKNOWLEDGED')" in s or "IN ('ACKNOWLEDGED', 'NEW')" in s:
            result = [n for n in result if n.status in _ACTIVE_STATUSES]
        elif "'RESOLVED'" in s and "IN" not in s:
            result = [n for n in result if n.status == NotificationStatus.RESOLVED]
        elif "'NEW'" in s and "IN" not in s:
            result = [n for n in result if n.status == NotificationStatus.NEW]
        elif "'ACKNOWLEDGED'" in s and "IN" not in s:
            result = [n for n in result if n.status == NotificationStatus.ACKNOWLEDGED]

        # Sort by created_at desc (all same in test, so no-op)
        return _Scalars(result)


# Monkeypatch resource_access._hidden to return empty set
import app.services.alerts as _alerts_mod

_original_hidden = _alerts_mod._hidden


async def _no_hidden(session, ctx):
    return set()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_default_returns_only_active():
    """Without status param, list_notifications excludes RESOLVED."""
    notes = [
        _note(NotificationStatus.NEW),
        _note(NotificationStatus.ACKNOWLEDGED),
        _note(NotificationStatus.RESOLVED),
    ]
    session = _ListSession(notes)
    ctx = _Ctx()

    _alerts_mod._hidden = _no_hidden
    try:
        result = asyncio.run(list_notifications(session, ctx))
    finally:
        _alerts_mod._hidden = _original_hidden

    statuses = {n.status for n in result}
    assert NotificationStatus.RESOLVED not in statuses
    assert NotificationStatus.NEW in statuses
    assert NotificationStatus.ACKNOWLEDGED in statuses
    assert len(result) == 2


def test_status_all_returns_everything():
    """status=ALL includes resolved notifications."""
    notes = [
        _note(NotificationStatus.NEW),
        _note(NotificationStatus.ACKNOWLEDGED),
        _note(NotificationStatus.RESOLVED),
    ]
    session = _ListSession(notes)
    ctx = _Ctx()

    _alerts_mod._hidden = _no_hidden
    try:
        result = asyncio.run(list_notifications(session, ctx, status="ALL"))
    finally:
        _alerts_mod._hidden = _original_hidden

    assert len(result) == 3


def test_status_resolved_returns_only_resolved():
    """Explicit status=RESOLVED filters to resolved only."""
    notes = [
        _note(NotificationStatus.NEW),
        _note(NotificationStatus.RESOLVED),
    ]
    session = _ListSession(notes)
    ctx = _Ctx()

    _alerts_mod._hidden = _no_hidden
    try:
        result = asyncio.run(list_notifications(session, ctx, status="RESOLVED"))
    finally:
        _alerts_mod._hidden = _original_hidden

    assert len(result) == 1
    assert result[0].status == NotificationStatus.RESOLVED
