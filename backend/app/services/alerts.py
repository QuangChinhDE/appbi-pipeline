"""Alert rules, dedup and the in-app notification centre (section 19)."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import RequestContext
from app.core.db import utcnow
from app.core.errors import ErrorCategory, NotFoundError, ValidationError
from app.core.params import as_enum
from app.core.permissions import Action, Module
from app.models.enums import (
    AlertChannel, AlertClass, AlertEventType, DeliveryMode, NotificationStatus,
    ProductResourceType, RunStatus, Severity,
)
from app.models.integration import Pipeline
from app.core.secrets import secret_store
from app.models.enums import NotificationChannelKind
from app.models.ops import AlertRule, Notification, NotificationChannel, NotificationPolicy
from app.models.run import PipelineRun
from app.services import audit, resource_access

logger = logging.getLogger(__name__)

DEFAULT_RULES = [
    ("Sync failed", AlertEventType.RUN_FAILED, 1, 900),
    ("Failing repeatedly", AlertEventType.CONSECUTIVE_FAILURES, 3, 3600),
    ("Source authentication error", AlertEventType.SOURCE_AUTH_ERROR, 1, 3600),
    ("Data structure changed", AlertEventType.SCHEMA_BREAKING_CHANGE, 1, 3600),
    ("Data is past its refresh deadline", AlertEventType.FRESHNESS_BREACH, 1, 7200),
]

# How many consecutive failures a CONFIRM policy waits for before it alerts.
# Two means "the run after the first one also failed" -- the first failure is
# treated as a blip until a second run confirms it, which is exactly the
# midnight-fails / morning-succeeds case the policy exists to silence.
_CONFIRM_AFTER = 2

# One class per error category. Unknown / unset is treated as TRANSIENT so a
# mystery failure is held for confirmation rather than paged immediately.
_CATEGORY_CLASS = {
    ErrorCategory.AUTHENTICATION: AlertClass.CREDENTIAL,
    ErrorCategory.PERMISSION: AlertClass.CONFIG,
    ErrorCategory.CONFIGURATION: AlertClass.CONFIG,
    ErrorCategory.VALIDATION: AlertClass.CONFIG,
    ErrorCategory.NOT_FOUND: AlertClass.CONFIG,
    ErrorCategory.CONFLICT: AlertClass.CONFIG,
    ErrorCategory.SCHEMA: AlertClass.SCHEMA,
    ErrorCategory.DESTINATION_WRITE: AlertClass.DESTINATION,
    ErrorCategory.QUOTA: AlertClass.QUOTA,
    ErrorCategory.NETWORK: AlertClass.TRANSIENT,
    ErrorCategory.RATE_LIMIT: AlertClass.TRANSIENT,
    ErrorCategory.TIMEOUT: AlertClass.TRANSIENT,
    ErrorCategory.SOURCE_READ: AlertClass.TRANSIENT,
    ErrorCategory.ENGINE: AlertClass.TRANSIENT,
    ErrorCategory.UNKNOWN: AlertClass.TRANSIENT,
}

# The default mechanism for each class. Deterministic failures (a human has to
# act anyway) page at once; transient and destination-write failures wait for a
# second run so a one-off upstream blip stays quiet.
_DEFAULT_POLICY = {
    AlertClass.TRANSIENT: DeliveryMode.CONFIRM,
    AlertClass.CREDENTIAL: DeliveryMode.IMMEDIATE,
    AlertClass.CONFIG: DeliveryMode.IMMEDIATE,
    AlertClass.SCHEMA: DeliveryMode.IMMEDIATE,
    AlertClass.DESTINATION: DeliveryMode.CONFIRM,
    AlertClass.QUOTA: DeliveryMode.IMMEDIATE,
}


def classify(category: ErrorCategory | None) -> AlertClass:
    """Map a run's error category to its user-facing alert class."""
    if category is None:
        return AlertClass.TRANSIENT
    return _CATEGORY_CLASS.get(category, AlertClass.TRANSIENT)


async def ensure_default_policies(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    """Seed one policy per class, lazily, the way default rules are seeded."""
    existing = set((await session.scalars(
        select(NotificationPolicy.alert_class).where(
            NotificationPolicy.workspace_id == workspace_id
        )
    )).all())
    for alert_class, mode in _DEFAULT_POLICY.items():
        if alert_class in existing:
            continue
        session.add(NotificationPolicy(
            workspace_id=workspace_id, alert_class=alert_class, delivery_mode=mode,
        ))
    await session.flush()


async def _delivery_mode(
    session: AsyncSession, workspace_id: uuid.UUID, alert_class: AlertClass
) -> DeliveryMode:
    """The effective mechanism for a class. An unseeded class falls back to its
    default; a disabled policy means OFF."""
    policy = await session.scalar(
        select(NotificationPolicy).where(
            NotificationPolicy.workspace_id == workspace_id,
            NotificationPolicy.alert_class == alert_class,
        )
    )
    if policy is None:
        return _DEFAULT_POLICY[alert_class]
    if not policy.enabled:
        return DeliveryMode.OFF
    return policy.delivery_mode


def _held(mode: DeliveryMode, consecutive_failures: int) -> bool:
    """True when this failure should NOT raise a notification yet."""
    if mode is DeliveryMode.OFF:
        return True
    if mode is DeliveryMode.CONFIRM and consecutive_failures < _CONFIRM_AFTER:
        return True
    return False


async def ensure_default_rules(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    existing = set((await session.scalars(
        select(AlertRule.event_type).where(AlertRule.workspace_id == workspace_id)
    )).all())
    for name, event_type, threshold, cooldown in DEFAULT_RULES:
        if event_type in existing:
            continue
        session.add(AlertRule(
            workspace_id=workspace_id, name=name, event_type=event_type,
            threshold=threshold, channel=AlertChannel.IN_APP, cooldown_seconds=cooldown,
        ))
    await session.flush()


async def list_rules(session: AsyncSession, ctx: RequestContext) -> list[AlertRule]:
    ctx.require(Module.ALERTS, Action.VIEW)
    return list((await session.scalars(
        select(AlertRule).where(AlertRule.workspace_id == ctx.workspace_id)
        .order_by(AlertRule.created_at)
    )).all())


async def upsert_rule(
    session: AsyncSession, ctx: RequestContext, payload, rule_id: uuid.UUID | None = None
) -> AlertRule:
    ctx.require(Module.ALERTS, Action.EDIT if rule_id else Action.CREATE)
    if rule_id:
        rule = await session.scalar(
            select(AlertRule).where(
                AlertRule.id == rule_id, AlertRule.workspace_id == ctx.workspace_id
            )
        )
        if rule is None:
            raise NotFoundError(
                "No such alert rule.", code="ALERT_RULE_NOT_FOUND",
            )
    else:
        rule = AlertRule(workspace_id=ctx.workspace_id, created_by=ctx.user_id,
                         event_type=AlertEventType(payload.event_type))
        session.add(rule)

    rule.name = payload.name
    rule.event_type = AlertEventType(payload.event_type)
    rule.resource_id = payload.resource_id
    rule.threshold = payload.threshold
    rule.channel = AlertChannel(payload.channel)
    rule.channel_config = payload.channel_config
    rule.cooldown_seconds = payload.cooldown_seconds
    rule.enabled = payload.enabled
    await session.flush()
    await audit.record(
        session, ctx, "alert.rule.updated" if rule_id else "alert.rule.created",
        resource_type="ALERT_RULE", resource_id=rule.id, resource_name=rule.name,
        after={"event_type": rule.event_type.value, "enabled": rule.enabled},
    )
    return rule


async def delete_rule(session: AsyncSession, ctx: RequestContext, rule_id: uuid.UUID) -> None:
    ctx.require(Module.ALERTS, Action.DELETE)
    rule = await session.scalar(
        select(AlertRule).where(AlertRule.id == rule_id, AlertRule.workspace_id == ctx.workspace_id)
    )
    if rule is None:
        raise NotFoundError(
                "No such alert rule.", code="ALERT_RULE_NOT_FOUND",
            )
    await session.delete(rule)
    await audit.record(session, ctx, "alert.rule.deleted",
                       resource_type="ALERT_RULE", resource_id=rule_id, resource_name=rule.name)


_ACTIVE_STATUSES = {NotificationStatus.NEW, NotificationStatus.ACKNOWLEDGED}


async def list_notifications(
    session: AsyncSession, ctx: RequestContext, *, status: str | None = None, limit: int = 50
) -> list[Notification]:
    """Return notifications visible to the caller.

    When *status* is omitted the API returns only **active** alerts
    (NEW + ACKNOWLEDGED) so that resolved incidents do not clutter the
    default view.  Pass ``status=ALL`` to include resolved notifications,
    or any single status name to filter to that status only.
    """
    ctx.require(Module.ALERTS, Action.VIEW)
    stmt = select(Notification).where(
        Notification.workspace_id == ctx.workspace_id,
        # An alert about a restricted pipeline names it; hide it from anyone
        # who may not see that pipeline.
        resource_access.excluding(Notification.resource_id, await _hidden(session, ctx)),
    )
    if status and status.upper() == "ALL":
        pass  # no status filter — return everything
    elif status:
        stmt = stmt.where(
            Notification.status == as_enum(status, NotificationStatus, field="status")
        )
    else:
        # Default: only active (non-resolved) notifications
        stmt = stmt.where(Notification.status.in_(_ACTIVE_STATUSES))
    return list((await session.scalars(
        stmt.order_by(Notification.created_at.desc()).limit(limit)
    )).all())


async def _hidden(session: AsyncSession, ctx: RequestContext) -> set[uuid.UUID]:
    return set().union(*(await resource_access.hidden_all(session, ctx)).values())


async def unread_count(session: AsyncSession, workspace_id: uuid.UUID,
                       ctx: RequestContext | None = None) -> int:
    hidden = await _hidden(session, ctx) if ctx is not None else set()
    return await session.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.workspace_id == workspace_id,
            Notification.status == NotificationStatus.NEW,
            resource_access.excluding(Notification.resource_id, hidden),
        )
    ) or 0


async def acknowledge(
    session: AsyncSession, ctx: RequestContext, notification_id: uuid.UUID | None = None
) -> int:
    ctx.require(Module.ALERTS, Action.OPERATE)
    stmt = select(Notification).where(
        Notification.workspace_id == ctx.workspace_id,
        Notification.status == NotificationStatus.NEW,
    )
    if notification_id:
        stmt = stmt.where(Notification.id == notification_id)
    rows = list((await session.scalars(stmt)).all())
    for row in rows:
        row.status = NotificationStatus.ACKNOWLEDGED
        row.acknowledged_at = utcnow()
        row.acknowledged_by = ctx.user_id
    await session.flush()
    return len(rows)


# ── delivery policy ────────────────────────────────────────────────────────

async def list_policies(session: AsyncSession, ctx: RequestContext) -> list[NotificationPolicy]:
    """One policy per class. A class with no stored row is returned as its
    default so the UI always shows the full, editable set without a seed write
    on a read."""
    ctx.require(Module.ALERTS, Action.VIEW)
    existing = {
        p.alert_class: p for p in (await session.scalars(
            select(NotificationPolicy).where(
                NotificationPolicy.workspace_id == ctx.workspace_id
            )
        )).all()
    }
    out: list[NotificationPolicy] = []
    for alert_class in AlertClass:
        row = existing.get(alert_class)
        if row is None:
            row = NotificationPolicy(
                workspace_id=ctx.workspace_id, alert_class=alert_class,
                delivery_mode=_DEFAULT_POLICY[alert_class], enabled=True,
            )
        out.append(row)
    return out


async def set_policy(
    session: AsyncSession, ctx: RequestContext, alert_class: str, payload
) -> NotificationPolicy:
    ctx.require(Module.ALERTS, Action.EDIT)
    cls = as_enum(alert_class, AlertClass, field="alert_class")
    row = await session.scalar(
        select(NotificationPolicy).where(
            NotificationPolicy.workspace_id == ctx.workspace_id,
            NotificationPolicy.alert_class == cls,
        )
    )
    if row is None:
        row = NotificationPolicy(workspace_id=ctx.workspace_id, alert_class=cls)
        session.add(row)
    row.delivery_mode = as_enum(payload.delivery_mode, DeliveryMode, field="delivery_mode")
    row.enabled = payload.enabled
    await session.flush()
    await audit.record(
        session, ctx, "alert.policy.updated",
        resource_type="ALERT_POLICY", resource_name=cls.value,
        after={"delivery_mode": row.delivery_mode.value, "enabled": row.enabled},
    )
    return row


# ── outbound channels ──────────────────────────────────────────────────────

async def list_channels(session: AsyncSession, ctx: RequestContext) -> list[NotificationChannel]:
    ctx.require(Module.ALERTS, Action.VIEW)
    return list((await session.scalars(
        select(NotificationChannel)
        .where(NotificationChannel.workspace_id == ctx.workspace_id)
        .order_by(NotificationChannel.created_at)
    )).all())


async def _get_channel(
    session: AsyncSession, ctx: RequestContext, channel_id: uuid.UUID
) -> NotificationChannel:
    channel = await session.scalar(
        select(NotificationChannel).where(
            NotificationChannel.id == channel_id,
            NotificationChannel.workspace_id == ctx.workspace_id,
        )
    )
    if channel is None:
        raise NotFoundError("No such channel.", code="NOTIFICATION_CHANNEL_NOT_FOUND")
    return channel


async def _remember_base_url(session: AsyncSession, ctx: RequestContext) -> None:
    """Store the host the operator is using, so delivery deep-links back to it.

    Captured here -- at the moment someone sets up or edits a webhook from the
    browser -- rather than configured, so a deployment reached on localhost, a
    LAN IP or a forwarded domain all just work and keep working if the host
    changes.
    """
    from app.models.identity import Workspace

    if not ctx.base_url:
        return
    workspace = await session.get(Workspace, ctx.workspace_id)
    if workspace is not None and workspace.app_base_url != ctx.base_url:
        workspace.app_base_url = ctx.base_url


def _validate_webhook_url(url: str) -> None:
    """Reject a webhook URL that is not a plain http(s) endpoint.

    The worker POSTs this URL server-side, so it is a server-side request
    primitive handed to an ALERTS operator. We do not block private/link-local
    hosts -- a self-hosted Base Chat is a legitimate internal target -- but we do
    confine the scheme to http/https so it can never be a file://, gopher:// or
    other non-HTTP scheme, and require a host so it is a real endpoint.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValidationError(
            "A webhook URL must be an http or https endpoint.",
            code="NOTIFICATION_CHANNEL_URL_INVALID",
        )


async def create_channel(
    session: AsyncSession, ctx: RequestContext, payload
) -> NotificationChannel:
    ctx.require(Module.ALERTS, Action.CREATE)
    if not payload.url:
        raise ValidationError("A webhook URL is required.", code="NOTIFICATION_CHANNEL_URL_REQUIRED")
    _validate_webhook_url(payload.url)
    ref = await secret_store.write(session, ctx.workspace_id, {"url": payload.url})
    channel = NotificationChannel(
        workspace_id=ctx.workspace_id, name=payload.name,
        kind=NotificationChannelKind.WEBHOOK, secret_ref=ref,
        min_severity=as_enum(payload.min_severity, Severity, field="min_severity"),
        send_recovery=payload.send_recovery, enabled=payload.enabled,
        created_by=ctx.user_id,
    )
    session.add(channel)
    await _remember_base_url(session, ctx)
    await session.flush()
    await audit.record(
        session, ctx, "alert.channel.created",
        resource_type="NOTIFICATION_CHANNEL", resource_id=channel.id,
        resource_name=channel.name,
    )
    return channel


async def update_channel(
    session: AsyncSession, ctx: RequestContext, channel_id: uuid.UUID, payload
) -> NotificationChannel:
    ctx.require(Module.ALERTS, Action.EDIT)
    channel = await _get_channel(session, ctx, channel_id)
    # The URL is only present when the operator is changing it; absent means
    # keep the stored one, so the form never has to echo a secret back.
    if payload.url:
        _validate_webhook_url(payload.url)
        await secret_store.write(session, ctx.workspace_id, {"url": payload.url},
                                 ref=channel.secret_ref)
    channel.name = payload.name
    channel.min_severity = as_enum(payload.min_severity, Severity, field="min_severity")
    channel.send_recovery = payload.send_recovery
    channel.enabled = payload.enabled
    await _remember_base_url(session, ctx)
    await session.flush()
    await audit.record(
        session, ctx, "alert.channel.updated",
        resource_type="NOTIFICATION_CHANNEL", resource_id=channel.id,
        resource_name=channel.name,
    )
    return channel


async def delete_channel(
    session: AsyncSession, ctx: RequestContext, channel_id: uuid.UUID
) -> None:
    ctx.require(Module.ALERTS, Action.DELETE)
    channel = await _get_channel(session, ctx, channel_id)
    await secret_store.delete(session, channel.secret_ref)
    await session.delete(channel)
    await audit.record(
        session, ctx, "alert.channel.deleted",
        resource_type="NOTIFICATION_CHANNEL", resource_id=channel_id,
        resource_name=channel.name,
    )


async def test_channel(
    session: AsyncSession, ctx: RequestContext, channel_id: uuid.UUID
) -> None:
    ctx.require(Module.ALERTS, Action.OPERATE)
    from app.services import notification_delivery

    channel = await _get_channel(session, ctx, channel_id)
    await notification_delivery.send_test(session, channel)


# ── evaluation (worker) ────────────────────────────────────────────────────

async def _emit(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    rule: AlertRule | None,
    *,
    event_type: AlertEventType,
    severity: Severity,
    title: str,
    body: str | None,
    dedup_key: str,
    cooldown_seconds: int,
    resource_type: ProductResourceType | None = None,
    resource_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    remediation_action: str | None = None,
) -> Notification | None:
    """Dedup inside the cooldown window: one alert, a bumped counter, not 50."""
    window_start = utcnow() - timedelta(seconds=cooldown_seconds)
    existing = await session.scalar(
        select(Notification).where(
            Notification.workspace_id == workspace_id,
            Notification.dedup_key == dedup_key,
            Notification.created_at >= window_start,
        ).order_by(Notification.created_at.desc()).limit(1)
    )
    if existing is not None:
        existing.occurrence_count += 1
        existing.last_seen_at = utcnow()
        await session.flush()
        return None

    notification = Notification(
        workspace_id=workspace_id,
        rule_id=rule.id if rule else None,
        event_type=event_type,
        severity=severity,
        title=title,
        body=body,
        resource_type=resource_type,
        resource_id=resource_id,
        run_id=run_id,
        remediation_action=remediation_action,
        dedup_key=dedup_key,
        last_seen_at=utcnow(),
    )
    session.add(notification)
    await session.flush()
    return notification


async def _rules_for(
    session: AsyncSession, workspace_id: uuid.UUID, event_type: AlertEventType,
    resource_id: uuid.UUID | None,
) -> list[AlertRule]:
    rows = list((await session.scalars(
        select(AlertRule).where(
            AlertRule.workspace_id == workspace_id,
            AlertRule.event_type == event_type,
            AlertRule.enabled.is_(True),
        )
    )).all())
    return [r for r in rows if r.resource_id is None or r.resource_id == resource_id]


async def evaluate_run(session: AsyncSession, run: PipelineRun) -> list[Notification]:
    """Called by the worker once a run reaches a terminal state."""
    if run.status not in (RunStatus.FAILED, RunStatus.FAILED_TO_START, RunStatus.TIMED_OUT):
        return []
    pipeline = await session.get(Pipeline, run.pipeline_id)
    if pipeline is None:
        return []

    created: list[Notification] = []
    fingerprint = run.error_fingerprint or run.error_code or "unknown"

    # The delivery policy for this run's error class decides whether a failure
    # surfaces now, waits for a second consecutive failure, or is suppressed.
    # It gates the failure alerts below -- but NOT the CONSECUTIVE_FAILURES
    # alert, which is a confirmation signal in its own right and must still fire
    # once its threshold is reached regardless of class policy.
    alert_class = classify(run.error_category)
    mode = await _delivery_mode(session, run.workspace_id, alert_class)
    held = _held(mode, pipeline.consecutive_failures)

    if not held:
        for rule in await _rules_for(
            session, run.workspace_id, AlertEventType.RUN_FAILED, pipeline.id
        ):
            note = await _emit(
                session, run.workspace_id, rule,
                event_type=AlertEventType.RUN_FAILED, severity=Severity.ERROR,
                title=f"Pipeline '{pipeline.name}' failed to sync",
                body=run.error_summary,
                dedup_key=f"{run.workspace_id}:{pipeline.id}:RUN_FAILED:{fingerprint}",
                cooldown_seconds=rule.cooldown_seconds,
                resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id, run_id=run.id,
                remediation_action=run.remediation_action,
            )
            if note:
                created.append(note)

    if pipeline.consecutive_failures >= 2:
        for rule in await _rules_for(
            session, run.workspace_id, AlertEventType.CONSECUTIVE_FAILURES, pipeline.id
        ):
            if pipeline.consecutive_failures < rule.threshold:
                continue
            note = await _emit(
                session, run.workspace_id, rule,
                event_type=AlertEventType.CONSECUTIVE_FAILURES, severity=Severity.CRITICAL,
                title=f"Pipeline '{pipeline.name}' has failed "
              f"{pipeline.consecutive_failures} times in a row",
                body=run.error_summary,
                dedup_key=f"{run.workspace_id}:{pipeline.id}:CONSECUTIVE:{pipeline.consecutive_failures // rule.threshold}",
                cooldown_seconds=rule.cooldown_seconds,
                resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id, run_id=run.id,
                remediation_action=run.remediation_action,
            )
            if note:
                created.append(note)

    if not held and run.error_category is ErrorCategory.AUTHENTICATION:
        for rule in await _rules_for(
            session, run.workspace_id, AlertEventType.SOURCE_AUTH_ERROR, pipeline.source_id
        ):
            note = await _emit(
                session, run.workspace_id, rule,
                event_type=AlertEventType.SOURCE_AUTH_ERROR, severity=Severity.CRITICAL,
                title="The source credentials are no longer valid",
                body=f"Pipeline '{pipeline.name}' could not authenticate with the "
             f"source.",
                dedup_key=f"{run.workspace_id}:{pipeline.source_id}:AUTH",
                cooldown_seconds=rule.cooldown_seconds,
                resource_type=ProductResourceType.SOURCE, resource_id=pipeline.source_id,
                run_id=run.id, remediation_action="UPDATE_CREDENTIALS",
            )
            if note:
                created.append(note)

    if not held and run.error_category is ErrorCategory.DESTINATION_WRITE:
        for rule in await _rules_for(
            session, run.workspace_id, AlertEventType.DESTINATION_ERROR, pipeline.destination_id
        ):
            note = await _emit(
                session, run.workspace_id, rule,
                event_type=AlertEventType.DESTINATION_ERROR, severity=Severity.ERROR,
                title="The data could not be written to the destination",
                body=run.error_summary,
                dedup_key=f"{run.workspace_id}:{pipeline.destination_id}:DEST_WRITE",
                cooldown_seconds=rule.cooldown_seconds,
                resource_type=ProductResourceType.DESTINATION, resource_id=pipeline.destination_id,
                run_id=run.id, remediation_action="UPDATE_DESTINATION",
            )
            if note:
                created.append(note)

    if not held and run.error_category is ErrorCategory.SCHEMA:
        for rule in await _rules_for(
            session, run.workspace_id, AlertEventType.SCHEMA_BREAKING_CHANGE, pipeline.id
        ):
            note = await _emit(
                session, run.workspace_id, rule,
                event_type=AlertEventType.SCHEMA_BREAKING_CHANGE, severity=Severity.WARNING,
                title=f"The source structure of '{pipeline.name}' has changed",
                body=run.error_summary,
                dedup_key=f"{run.workspace_id}:{pipeline.id}:SCHEMA:{fingerprint}",
                cooldown_seconds=rule.cooldown_seconds,
                resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id, run_id=run.id,
                remediation_action="REDISCOVER_SCHEMA",
            )
            if note:
                created.append(note)

    await session.flush()
    return created


async def _resources_with_failing_siblings(
    session: AsyncSession, workspace_id: uuid.UUID, pipeline: Pipeline
) -> set[uuid.UUID]:
    """Source/destination ids that another pipeline is still alerting on.

    A shared resource is "still broken" if a *different* pipeline that uses the
    same source or destination currently has an open (NEW/ACKNOWLEDGED) alert of
    its own. Those resources' alerts must not be resolved by this pipeline's
    success.
    """
    conds = []
    if pipeline.source_id is not None:
        conds.append(Pipeline.source_id == pipeline.source_id)
    if pipeline.destination_id is not None:
        conds.append(Pipeline.destination_id == pipeline.destination_id)
    if not conds:
        return set()
    siblings = list((await session.scalars(
        select(Pipeline).where(
            Pipeline.workspace_id == workspace_id,
            Pipeline.id != pipeline.id,
            or_(*conds),
        )
    )).all())
    if not siblings:
        return set()
    failing_pipeline_ids = set((await session.scalars(
        select(Notification.resource_id).where(
            Notification.workspace_id == workspace_id,
            Notification.status.in_((NotificationStatus.NEW, NotificationStatus.ACKNOWLEDGED)),
            Notification.event_type != AlertEventType.RECOVERED,
            Notification.resource_type == ProductResourceType.PIPELINE,
            Notification.resource_id.in_([p.id for p in siblings]),
        )
    )).all())
    still_broken: set[uuid.UUID] = set()
    for sibling in siblings:
        if sibling.id in failing_pipeline_ids:
            if sibling.source_id is not None:
                still_broken.add(sibling.source_id)
            if sibling.destination_id is not None:
                still_broken.add(sibling.destination_id)
    return still_broken


async def evaluate_recovery(session: AsyncSession, run: PipelineRun) -> Notification | None:
    """Called by the worker when a run succeeds: close the loop on a prior alert.

    A notification is a statement about *now*, so a resource that has recovered
    should not leave an open alert sitting until a human acknowledges it. Open
    notifications naming this pipeline are resolved; a shared source/destination
    alert is resolved too, unless a sibling pipeline on that same resource is
    still failing (see `_resources_with_failing_siblings`). If any resolved
    alert had actually been delivered to an external channel, one RECOVERED
    notification is emitted so the channel gets a "✅ recovered" follow-up; an
    alert that only ever lived in-app resolves silently, because there is no
    outside reader to reassure.
    """
    if run.status is not RunStatus.SUCCEEDED:
        return None
    pipeline = await session.get(Pipeline, run.pipeline_id)
    if pipeline is None:
        return None

    resource_ids = {pipeline.id, pipeline.source_id, pipeline.destination_id}
    resource_ids.discard(None)
    open_notes = list((await session.scalars(
        select(Notification).where(
            Notification.workspace_id == run.workspace_id,
            Notification.status.in_((NotificationStatus.NEW, NotificationStatus.ACKNOWLEDGED)),
            Notification.event_type != AlertEventType.RECOVERED,
            Notification.resource_id.in_(resource_ids),
        )
    )).all())
    if not open_notes:
        return None

    # A source/destination is shared across pipelines, and a SOURCE_AUTH_ERROR /
    # DESTINATION_ERROR alert is keyed by that shared resource id. So this run
    # succeeding does not by itself mean the resource is healthy for everyone --
    # a sibling pipeline on the same source/destination may still be failing.
    # Resolving (and "recovered"-webhooking) the shared alert then would tell the
    # operator a still-true problem is over. Hold back a shared-resource alert
    # while any sibling that uses that resource still has an open alert; the
    # pipeline's own alerts always resolve.
    still_broken = await _resources_with_failing_siblings(session, run.workspace_id, pipeline)
    to_resolve = [
        note for note in open_notes
        if note.resource_id == pipeline.id or note.resource_id not in still_broken
    ]
    if not to_resolve:
        return None

    any_delivered = any(note.delivered_at is not None for note in to_resolve)
    for note in to_resolve:
        note.status = NotificationStatus.RESOLVED
    await session.flush()

    if not any_delivered:
        return None

    recovered_at = run.ended_at or utcnow()
    return await _emit(
        session, run.workspace_id, None,
        event_type=AlertEventType.RECOVERED, severity=Severity.INFO,
        title=f"Pipeline '{pipeline.name}' has recovered",
        body=f"A sync succeeded at {recovered_at:%Y-%m-%d %H:%M} UTC.",
        dedup_key=f"{run.workspace_id}:{pipeline.id}:RECOVERED:{run.id}",
        cooldown_seconds=0,
        resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id, run_id=run.id,
        remediation_action=None,
    )


async def evaluate_freshness(session: AsyncSession, pipeline: Pipeline) -> Notification | None:
    from app.services import scheduling

    deadline = scheduling.freshness_deadline(
        pipeline.schedule_type, pipeline.schedule_config, pipeline.last_success_at
    )
    if deadline is None or utcnow() <= deadline:
        return None
    rules = await _rules_for(
        session, pipeline.workspace_id, AlertEventType.FRESHNESS_BREACH, pipeline.id
    )
    for rule in rules:
        note = await _emit(
            session, pipeline.workspace_id, rule,
            event_type=AlertEventType.FRESHNESS_BREACH, severity=Severity.WARNING,
            title=f"Pipeline '{pipeline.name}' has not synced successfully in time",
            # Not isoformat(). A notification body is prose somebody reads, and
            # `2026-09-14T22:44:17.953898+00:00` in the middle of a sentence is a
            # serialisation format, not a time. The stamp stays absolute and UTC
            # because a notification is written by a worker that has no request
            # and therefore no reader's timezone.
            body=f"The refresh deadline passed at {deadline:%Y-%m-%d %H:%M} UTC.",
            dedup_key=f"{pipeline.workspace_id}:{pipeline.id}:FRESHNESS:{deadline.date()}",
            cooldown_seconds=rule.cooldown_seconds,
            resource_type=ProductResourceType.PIPELINE, resource_id=pipeline.id,
            remediation_action="VIEW_PIPELINE",
        )
        if note:
            return note
    return None
