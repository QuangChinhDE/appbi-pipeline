"""A successful run retracts the alert its pipeline was still showing.

The pilot's complaint: a pipeline fails at midnight, succeeds at 07:00, and the
operator still has to go and clear a stale alert by hand. `evaluate_recovery`
resolves open notifications on success, and sends a "recovered" follow-up only
when the original alert actually went out to a channel.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from app.models.enums import (
    AlertEventType, NotificationStatus, ProductResourceType, RunStatus, Severity,
)
from app.models.integration import Pipeline
from app.models.ops import Notification
from app.models.run import PipelineRun
from app.services import alerts

WS = uuid.uuid4()
NOW = datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)


class _Scalars:
    def __init__(self, rows): self._rows = rows
    def all(self): return self._rows


class _FakeSession:
    def __init__(self, pipeline, open_notes):
        self.pipeline = pipeline
        self.open_notes = open_notes
        self.added = []

    async def get(self, model, pk):
        return self.pipeline if model is Pipeline else None

    async def scalar(self, stmt):
        return None  # no existing recovery notification to dedup

    async def scalars(self, stmt):
        s = str(stmt)
        if "notifications" in s:
            return _Scalars(self.open_notes)
        return _Scalars([])

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def _pipeline():
    return Pipeline(
        id=uuid.uuid4(), workspace_id=WS, name="Orders", source_id=uuid.uuid4(),
        destination_id=uuid.uuid4(), consecutive_failures=0,
    )


def _success_run(pipeline):
    return PipelineRun(
        id=uuid.uuid4(), workspace_id=WS, pipeline_id=pipeline.id,
        status=RunStatus.SUCCEEDED, ended_at=NOW,
    )


def _open_note(pipeline, *, delivered):
    return Notification(
        id=uuid.uuid4(), workspace_id=WS, event_type=AlertEventType.RUN_FAILED,
        severity=Severity.ERROR, title="Orders failed", dedup_key="k",
        resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id,
        status=NotificationStatus.NEW,
        delivered_at=NOW if delivered else None,
    )


def test_success_resolves_open_notifications():
    pipe = _pipeline()
    note = _open_note(pipe, delivered=False)
    sess = _FakeSession(pipe, [note])
    result = asyncio.run(alerts.evaluate_recovery(sess, _success_run(pipe)))
    assert note.status is NotificationStatus.RESOLVED
    # Never delivered anywhere, so no recovery message and nothing new added.
    assert result is None
    assert sess.added == []


def test_recovery_event_only_after_prior_alert():
    pipe = _pipeline()
    note = _open_note(pipe, delivered=True)
    sess = _FakeSession(pipe, [note])
    result = asyncio.run(alerts.evaluate_recovery(sess, _success_run(pipe)))
    assert note.status is NotificationStatus.RESOLVED
    assert result is not None
    assert result.event_type is AlertEventType.RECOVERED
    assert result.severity is Severity.INFO


def test_recovery_is_a_noop_when_nothing_is_open():
    pipe = _pipeline()
    sess = _FakeSession(pipe, [])
    result = asyncio.run(alerts.evaluate_recovery(sess, _success_run(pipe)))
    assert result is None
    assert sess.added == []


def test_recovery_ignores_a_non_success_run():
    pipe = _pipeline()
    run = PipelineRun(id=uuid.uuid4(), workspace_id=WS, pipeline_id=pipe.id,
                      status=RunStatus.FAILED, ended_at=NOW)
    sess = _FakeSession(pipe, [_open_note(pipe, delivered=True)])
    result = asyncio.run(alerts.evaluate_recovery(sess, run))
    assert result is None
