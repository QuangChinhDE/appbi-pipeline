"""The delivery policy decides when a failure becomes an alert.

A transient failure (network, rate-limit, upstream nightly job) should not page
anyone on its first occurrence -- only if the next run also fails. A
deterministic failure (bad credentials) should page at once, because waiting
only delays a human who has to act. These are the invariants behind the pilot's
"midnight fails, morning succeeds, I still got dragged in" complaint.

Exercised against a fake session -- `evaluate_run` makes a handful of queries,
answered here by table name -- so the suite stays offline.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from app.core.errors import ErrorCategory
from app.models.enums import (
    AlertChannel, AlertClass, AlertEventType, DeliveryMode, RunStatus,
)
from app.models.integration import Pipeline
from app.models.ops import AlertRule, NotificationPolicy
from app.models.run import PipelineRun
from app.services import alerts

WS = uuid.uuid4()
NOW = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)


class _Scalars:
    def __init__(self, rows): self._rows = rows
    def all(self): return self._rows


class _FakeSession:
    """Answers the few queries evaluate_run makes, routed by table name."""

    def __init__(self, pipeline, policy, rules):
        self.pipeline = pipeline
        self.policy = policy
        self.rules = rules
        self.added = []

    async def get(self, model, pk):
        return self.pipeline if model is Pipeline else None

    async def scalar(self, stmt):
        s = str(stmt)
        if "notification_policies" in s:
            return self.policy
        return None  # no existing notification to dedup against

    async def scalars(self, stmt):
        s = str(stmt)
        if "alert_rules" in s:
            # Honour the event_type filter the query carries, so a RUN_FAILED
            # rule is not handed to the CONSECUTIVE_FAILURES lookup.
            try:
                values = set(stmt.compile().params.values())
            except Exception:  # pragma: no cover - defensive
                values = set()
            return _Scalars([
                r for r in self.rules
                if r.event_type in values or r.event_type.value in values
            ])
        return _Scalars([])

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def _pipeline(consecutive_failures):
    return Pipeline(
        id=uuid.uuid4(), workspace_id=WS, name="Orders", source_id=uuid.uuid4(),
        destination_id=uuid.uuid4(), consecutive_failures=consecutive_failures,
    )


def _run(pipeline, category):
    return PipelineRun(
        id=uuid.uuid4(), workspace_id=WS, pipeline_id=pipeline.id,
        status=RunStatus.FAILED, error_category=category,
        error_summary="upstream timed out", error_code="ETIMEDOUT",
        error_fingerprint="fp1", remediation_action=None,
    )


def _run_failed_rule():
    return AlertRule(
        id=uuid.uuid4(), workspace_id=WS, name="Sync failed",
        event_type=AlertEventType.RUN_FAILED, resource_id=None, threshold=1,
        channel=AlertChannel.IN_APP, cooldown_seconds=900, enabled=True,
    )


def _policy(alert_class, mode):
    return NotificationPolicy(
        id=uuid.uuid4(), workspace_id=WS, alert_class=alert_class,
        delivery_mode=mode, enabled=True,
    )


def test_first_transient_failure_is_held():
    # CONFIRM policy, first failure of a run: nothing is raised.
    pipe = _pipeline(consecutive_failures=1)
    run = _run(pipe, ErrorCategory.NETWORK)
    sess = _FakeSession(pipe, _policy(AlertClass.TRANSIENT, DeliveryMode.CONFIRM),
                        [_run_failed_rule()])
    created = asyncio.run(alerts.evaluate_run(sess, run))
    assert created == []
    assert sess.added == []


def test_confirmed_transient_failure_emits():
    # The run after the first one also failed: now it is raised, exactly once.
    pipe = _pipeline(consecutive_failures=2)
    run = _run(pipe, ErrorCategory.NETWORK)
    sess = _FakeSession(pipe, _policy(AlertClass.TRANSIENT, DeliveryMode.CONFIRM),
                        [_run_failed_rule()])
    created = asyncio.run(alerts.evaluate_run(sess, run))
    assert len(created) == 1
    assert created[0].event_type is AlertEventType.RUN_FAILED


def test_deterministic_failure_emits_immediately():
    # An authentication failure defaults to IMMEDIATE: raised on the first run.
    pipe = _pipeline(consecutive_failures=1)
    run = _run(pipe, ErrorCategory.AUTHENTICATION)
    sess = _FakeSession(pipe, None, [_run_failed_rule()])  # None => class default
    created = asyncio.run(alerts.evaluate_run(sess, run))
    assert any(n.event_type is AlertEventType.RUN_FAILED for n in created)


def test_off_policy_holds_every_failure():
    pipe = _pipeline(consecutive_failures=5)
    run = _run(pipe, ErrorCategory.NETWORK)
    sess = _FakeSession(pipe, _policy(AlertClass.TRANSIENT, DeliveryMode.OFF),
                        [_run_failed_rule()])
    created = asyncio.run(alerts.evaluate_run(sess, run))
    assert created == []


def test_classify_maps_categories_to_classes():
    assert alerts.classify(ErrorCategory.AUTHENTICATION) is AlertClass.CREDENTIAL
    assert alerts.classify(ErrorCategory.SCHEMA) is AlertClass.SCHEMA
    assert alerts.classify(ErrorCategory.RATE_LIMIT) is AlertClass.TRANSIENT
    assert alerts.classify(None) is AlertClass.TRANSIENT


def test_webhook_url_must_be_http_or_https():
    # The worker POSTs this URL server-side, so a non-HTTP scheme would be a
    # server-side request primitive. Confine it to http/https with a host.
    import pytest

    from app.core.errors import ValidationError

    alerts._validate_webhook_url("https://platform.base.vn/webhook/incoming/t/send")
    alerts._validate_webhook_url("http://base-chat.internal:8080/hook")  # self-hosted
    for bad in ("file:///etc/passwd", "gopher://x/1", "ftp://host/f", "notaurl", ""):
        with pytest.raises(ValidationError):
            alerts._validate_webhook_url(bad)
