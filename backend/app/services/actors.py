"""Source and destination lifecycle (sections 12, 13, 25).

Sources and destinations differ only in which engine operation they call and
what "in use" means, so one module drives both and the API layer picks a side.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.dto import ConnectionCheckResult, EngineActorRequest
from app.adapters.registry import get_adapter
from app.core.config import settings
from app.core.context import RequestContext
from app.core.db import utcnow
from app.core.errors import (
    AppError, ErrorCategory, ForbiddenError, NotFoundError, ResourceInUseError, ResourceModifiedError,
    ValidationError, error_from_matrix,
)
from app.core.logging import log_event
from app.core.params import as_enum
from app.core.permissions import Action, Module
from app.core.secrets import secret_store
from app.models.engine import ConnectorDefinition, EngineMapping
from app.models.enums import (
    ConnectorType, EngineResourceType, HealthLevel, PipelineStatus, ProductResourceType,
    ResourceStatus, TestResult,
)
from app.models.identity import User
from app.models.integration import Destination, Pipeline, SchemaSnapshot, Source
from app.transforms.models import (
    TransformConnection, TransformEnvironment, TransformProject,
)
from app.services import audit, catalog, oauth, outbox

logger = logging.getLogger(__name__)

Side = Literal["SOURCE", "DESTINATION"]

# A successful "Test connection" is worth something: re-running the same
# connector check at save time can cost minutes of container startup for no new
# information. `/test` therefore returns a short-lived, server-signed token
# bound to the exact configuration that passed; save accepts it in place of a
# second check. The token proves *this server* saw *this config* succeed
# recently, so it cannot be forged or replayed against different credentials.
CHECK_TOKEN_TTL_SECONDS = 900


def _config_digest(side: Side, connector_key: str, configuration: dict[str, Any]) -> str:
    material = json.dumps(
        {"side": side, "connector": connector_key, "config": configuration},
        sort_keys=True, separators=(",", ":"), default=str,
    )
    return hashlib.sha256(material.encode()).hexdigest()


def issue_check_token(side: Side, connector_key: str, configuration: dict[str, Any]) -> str:
    expiry = int(time.time()) + CHECK_TOKEN_TTL_SECONDS
    digest = _config_digest(side, connector_key, configuration)
    signature = hmac.new(
        settings.jwt_secret.encode(), f"{digest}.{expiry}".encode(), hashlib.sha256
    ).hexdigest()[:32]
    return f"{expiry}.{signature}"


def verify_check_token(
    token: str | None, side: Side, connector_key: str, configuration: dict[str, Any]
) -> bool:
    if not token or "." not in token:
        return False
    raw_expiry, _, signature = token.partition(".")
    try:
        expiry = int(raw_expiry)
    except ValueError:
        return False
    if expiry < time.time():
        return False
    # Recompute against the caller's own expiry so the digest, not the clock,
    # is what has to match.
    digest = _config_digest(side, connector_key, configuration)
    expected = hmac.new(
        settings.jwt_secret.encode(), f"{digest}.{expiry}".encode(), hashlib.sha256
    ).hexdigest()[:32]
    return hmac.compare_digest(expected, signature)


@dataclass(frozen=True, slots=True)
class ActorKind:
    side: Side
    model: type
    module: Module
    connector_type: ConnectorType
    engine_resource: EngineResourceType
    product_resource: ProductResourceType
    audit_prefix: str


SOURCE = ActorKind("SOURCE", Source, Module.SOURCES, ConnectorType.SOURCE,
                   EngineResourceType.SOURCE, ProductResourceType.SOURCE, "source")
DESTINATION = ActorKind("DESTINATION", Destination, Module.DESTINATIONS, ConnectorType.DESTINATION,
                        EngineResourceType.DESTINATION, ProductResourceType.DESTINATION, "destination")


# ── reads ──────────────────────────────────────────────────────────────────

def _rkind(kind: ActorKind):
    from app.services import resource_access
    return resource_access.KINDS[kind.side]


async def get(session: AsyncSession, ctx: RequestContext, kind: ActorKind, actor_id: uuid.UUID,
              *, enforce: bool = True):
    """Always scoped by workspace; a cross-tenant id is a 404, not a 403.

    `enforce` also hides a restricted row the caller holds no grant on, the
    same 404. Pass False only for a lookup made on behalf of something the
    caller already may act on -- the source of a pipeline they hold a grant
    on -- where the row is used, never returned.
    """
    row = await session.scalar(
        select(kind.model).where(
            kind.model.id == actor_id,
            kind.model.workspace_id == ctx.workspace_id,
            kind.model.deleted_at.is_(None),
        )
    )
    if row is None:
        raise NotFoundError(
            "No connection like that in this workspace.",
            code="ACTOR_NOT_IN_WORKSPACE",
        )
    if enforce:
        from app.services import resource_access

        held = await resource_access.actions_on(session, ctx, _rkind(kind), row)
        if Action.VIEW not in held:
            raise NotFoundError(
                "No connection like that in this workspace.",
                code="ACTOR_NOT_IN_WORKSPACE",
            )
        row.my_actions = held
    return row


async def _hidden_pipelines(session: AsyncSession, ctx: RequestContext) -> set[uuid.UUID]:
    from app.services import resource_access

    return await resource_access.hidden_ids(session, ctx, resource_access.KINDS["PIPELINE"])


def _pipeline_constraint(pipeline, hidden: set[uuid.UUID]) -> dict:
    """A dependent pipeline as a 409 names it -- or doesn't, when the caller
    may not know it exists."""
    if pipeline.id in hidden:
        return {"type": "PIPELINE", "id": None, "name": "Restricted pipeline"}
    return {"type": "PIPELINE", "id": str(pipeline.id), "name": pipeline.name}


def _require_on(ctx: RequestContext, kind: ActorKind, actor, action: Action) -> None:
    # Fail closed: a row that did not come through `get(enforce=True)` has
    # no resolved actions, and "unknown" must never read as "allowed".
    held = getattr(actor, "my_actions", None)
    if held is None or action not in held:
        raise ForbiddenError(
            f"This account does not carry {action.value} on this {kind.side.lower()}.",
            code="RESOURCE_ACTION_DENIED",
            details={"resource_type": kind.side, "action": action.value},
        )


async def list_actors(
    session: AsyncSession,
    ctx: RequestContext,
    kind: ActorKind,
    *,
    query: str | None = None,
    connector_key: str | None = None,
    health: str | None = None,
    status: str | None = None,
    usage: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Any], int, dict[str, int]]:
    from app.services import resource_access

    base = select(kind.model).where(
        kind.model.workspace_id == ctx.workspace_id,
        kind.model.deleted_at.is_(None),
        resource_access.visible(ctx, _rkind(kind)),
    )
    if query:
        needle = f"%{query.lower()}%"
        base = base.where(or_(
            func.lower(kind.model.name).like(needle),
            func.lower(kind.model.connector_key).like(needle),
        ))
    if connector_key:
        base = base.where(kind.model.connector_key == connector_key)
    if health:
        base = base.where(kind.model.health_status == as_enum(health, HealthLevel, field="health"))
    if status:
        base = base.where(kind.model.status == as_enum(status, ResourceStatus, field="status"))

    rows = list((await session.scalars(base.order_by(kind.model.updated_at.desc()))).all())
    usage_map = await pipeline_usage(session, ctx.workspace_id, kind,
                                     await _hidden_pipelines(session, ctx))
    if usage == "used":
        rows = [r for r in rows if usage_map.get(r.id)]
    elif usage == "unused":
        rows = [r for r in rows if not usage_map.get(r.id)]

    summary = {
        "total": len(rows),
        "healthy": sum(1 for r in rows if r.health_status is HealthLevel.HEALTHY),
        "error": sum(1 for r in rows if r.health_status is HealthLevel.ERROR),
        "warning": sum(1 for r in rows if r.health_status is HealthLevel.WARNING),
        "not_tested": sum(1 for r in rows if r.last_test_result is TestResult.NOT_TESTED),
    }
    page = rows[offset: offset + limit]
    held = await resource_access.actions_map(session, ctx, _rkind(kind), page)
    for row in page:
        row.my_actions = held.get(row.id, set())
    return page, len(rows), summary


async def pipeline_usage(
    session: AsyncSession, workspace_id: uuid.UUID, kind: ActorKind,
    hidden: set[uuid.UUID] | None = None,
) -> dict[uuid.UUID, int]:
    """Pipelines using each connection, counting only those the caller may see."""
    from app.services import resource_access

    column = Pipeline.source_id if kind.side == "SOURCE" else Pipeline.destination_id
    rows = await session.execute(
        select(column, func.count(Pipeline.id))
        .where(Pipeline.workspace_id == workspace_id, Pipeline.deleted_at.is_(None),
               resource_access.excluding(Pipeline.id, hidden or set()))
        .group_by(column)
    )
    return {actor_id: count for actor_id, count in rows.all()}


async def dependent_pipelines(
    session: AsyncSession, workspace_id: uuid.UUID, kind: ActorKind, actor_id: uuid.UUID
) -> list[Pipeline]:
    column = Pipeline.source_id if kind.side == "SOURCE" else Pipeline.destination_id
    return list((await session.scalars(
        select(Pipeline).where(
            Pipeline.workspace_id == workspace_id,
            column == actor_id,
            Pipeline.deleted_at.is_(None),
        )
    )).all())


async def dependent_transforms(
    session: AsyncSession, workspace_id: uuid.UUID, destination_id: uuid.UUID,
) -> list[TransformProject]:
    """Transform projects that run on this Destination's warehouse.

    The link is no longer a column on the project. A project runs in an
    environment, an environment names a connection, and a connection may have
    come from a Destination -- so the join walks that chain. A connection
    somebody created by pasting a key has no Destination and correctly matches
    nothing here.
    """
    return list((await session.scalars(
        select(TransformProject)
        .join(TransformEnvironment,
              TransformEnvironment.project_id == TransformProject.id)
        .join(TransformConnection,
              TransformConnection.id == TransformEnvironment.connection_id)
        .where(
            TransformProject.workspace_id == workspace_id,
            TransformConnection.destination_id == destination_id,
            TransformConnection.deleted_at.is_(None),
            TransformEnvironment.deleted_at.is_(None),
            TransformProject.deleted_at.is_(None),
        )
        .order_by(TransformProject.name)
        .distinct()
    )).all())


async def owner_of(session: AsyncSession, user_id: uuid.UUID | None) -> User | None:
    if user_id is None:
        return None
    return await session.get(User, user_id)


# ── engine plumbing ────────────────────────────────────────────────────────

async def resolve_configuration(session: AsyncSession, actor) -> dict[str, Any]:
    """Non-secret config + decrypted credentials, assembled at the last moment."""
    secrets = await secret_store.read(session, actor.secret_ref) if actor.secret_ref else {}
    return catalog.merge_configuration(actor.configuration_json, secrets)


async def engine_ref(session: AsyncSession, kind: ActorKind, actor_id: uuid.UUID) -> str | None:
    mapping = await session.scalar(
        select(EngineMapping).where(
            EngineMapping.product_resource_type == kind.product_resource,
            EngineMapping.product_resource_id == actor_id,
            EngineMapping.engine_resource_type == kind.engine_resource,
        )
    )
    return mapping.engine_resource_ref if mapping else None


async def _upsert_mapping(
    session: AsyncSession, ctx: RequestContext, kind: ActorKind, actor_id: uuid.UUID, ref, version: str | None
) -> None:
    existing = await session.scalar(
        select(EngineMapping).where(
            EngineMapping.product_resource_type == kind.product_resource,
            EngineMapping.product_resource_id == actor_id,
            EngineMapping.engine_resource_type == kind.engine_resource,
        )
    )
    if existing is None:
        session.add(EngineMapping(
            workspace_id=ctx.workspace_id,
            product_resource_type=kind.product_resource,
            product_resource_id=actor_id,
            engine_type=ref.engine_type,
            engine_resource_type=kind.engine_resource,
            engine_resource_ref=ref.ref,
            engine_version=version,
        ))
    else:
        existing.engine_resource_ref = ref.ref
        existing.engine_version = version
    await session.flush()


async def _check(kind: ActorKind, connector: ConnectorDefinition, configuration: dict
                 ) -> ConnectionCheckResult:
    adapter = get_adapter()
    descriptor = catalog.descriptor(connector)
    if kind.side == "SOURCE":
        return await adapter.check_source(descriptor, configuration)
    return await adapter.check_destination(descriptor, configuration)


def _apply_check_result(actor, result: ConnectionCheckResult) -> None:
    actor.last_test_at = utcnow()
    actor.last_test_result = TestResult.PASSED if result.succeeded else TestResult.FAILED
    if result.succeeded:
        actor.health_status = HealthLevel.HEALTHY
        actor.health_code = None
        actor.health_message = None
    else:
        actor.health_status = HealthLevel.ERROR
        actor.health_code = result.error_code
        actor.health_message = result.message


# ── mutations ──────────────────────────────────────────────────────────────

async def test_payload(
    session: AsyncSession,
    ctx: RequestContext,
    kind: ActorKind,
    connector_key: str,
    configuration: dict,
    credentials: dict,
) -> tuple[ConnectionCheckResult, str | None]:
    """Test an unsaved form -- nothing is persisted, nothing is written to the
    engine, and the credentials never leave this call. On success we hand back a
    signed token so the follow-up save does not have to pay for the check twice."""
    ctx.require(kind.module, Action.MANAGE_CREDENTIALS)
    connector = await catalog.require_usable(session, connector_key, kind.connector_type)
    merged = catalog.apply_spec_defaults(
        connector.spec_schema, catalog.merge_configuration(configuration, credentials)
    )
    catalog.validate_against_spec(connector.spec_schema, merged)
    result = await _check(kind, connector, merged)
    token = (
        issue_check_token(kind.side, connector.connector_key, merged)
        if result.succeeded else None
    )
    return result, token


#: A trailing " (3)" that this product added when copying, not part of a name
#: somebody chose. Matched only at the very end, so "Kho (Hà Nội) 2024" keeps
#: every character it has.
_COPY_SUFFIX = re.compile(r"\s*\((\d+)\)\s*$")

#: Same bound as `ActorCreate.name`, so a long name plus a suffix cannot be
#: rejected by validation after the user has already pressed the button.
_NAME_LIMIT = 200


def next_copy_name(base: str, taken: set[str]) -> str:
    """`Kho dữ liệu` beside an existing one becomes `Kho dữ liệu (1)`.

    Copying a copy continues the sequence rather than nesting it: duplicating
    `Kho dữ liệu (1)` gives `(2)`, not `Kho dữ liệu (1) (1)`.

    `taken` is compared case-insensitively because the uniqueness check in the
    database is, so returning a name that differs only in case would produce a
    clash error from a name this function had just declared free.
    """
    lowered = {name.strip().lower() for name in taken}
    stem = (_COPY_SUFFIX.sub("", base) or base).strip() or base
    stem = stem[:_NAME_LIMIT].strip()

    if stem.lower() not in lowered:
        return stem
    index = 1
    while True:
        suffix = f" ({index})"
        candidate = f"{stem[:_NAME_LIMIT - len(suffix)].strip()}{suffix}"
        if candidate.lower() not in lowered:
            return candidate
        index += 1


async def _names_in_use(session: AsyncSession, ctx: RequestContext, kind: ActorKind) -> set[str]:
    rows = await session.scalars(
        select(kind.model.name).where(
            kind.model.workspace_id == ctx.workspace_id,
            kind.model.deleted_at.is_(None),
        )
    )
    return set(rows.all())


async def duplicate(
    session: AsyncSession, ctx: RequestContext, kind: ActorKind,
    actor_id: uuid.UUID, *, name: str | None = None,
) -> Any:
    """Copy a source or destination, credentials and all.

    Goes through `create` rather than cloning the row: a connection is not just
    a database record, it is an engine resource and a secret, and the create
    saga is what keeps those three in step. The copy therefore gets its own
    engine resource and its own encrypted secret -- deleting either connection
    later cannot take the other's credentials with it.

    Credentials are read and handed back in as plain configuration, which
    `create` splits and encrypts exactly as it would a form submission. There
    is no path here that returns a secret to the caller.

    Whether the copy is connection-checked before saving follows the same
    workspace setting as the wizard. Copying a connection that is currently
    broken therefore fails the same way creating it by hand would, rather than
    quietly producing a second broken connection.
    """
    ctx.require(kind.module, Action.VIEW)
    ctx.require(kind.module, Action.CREATE)
    ctx.require(kind.module, Action.MANAGE_CREDENTIALS)

    # Imported here rather than at module scope: everything else in this
    # service is duck-typed on the payload, and `create` stays that way.
    from app.schemas.domain import ActorCreate

    original = await get(session, ctx, kind, actor_id)
    _require_on(ctx, kind, original, Action.MANAGE_CREDENTIALS)
    secrets = (
        await secret_store.read(session, original.secret_ref)
        if original.secret_ref else {}
    )
    chosen = (name or "").strip() or next_copy_name(
        original.name, await _names_in_use(session, ctx, kind)
    )
    copy = await create(session, ctx, kind, ActorCreate(
        name=chosen,
        connector_key=original.connector_key,
        description=original.description,
        configuration=catalog.merge_configuration(original.configuration_json or {}, secrets),
        test_before_save=False,
    ))
    await audit.record(
        session, ctx, f"{kind.audit_prefix}.duplicated",
        resource_type=kind.side, resource_id=copy.id, resource_name=copy.name,
        after={"copied_from": str(original.id), "copied_from_name": original.name},
    )
    return copy


async def create(
    session: AsyncSession, ctx: RequestContext, kind: ActorKind, payload
) -> Any:
    """Create saga (section 25.1): secret -> engine -> product row -> audit."""
    ctx.require(kind.module, Action.CREATE)
    ctx.require(kind.module, Action.MANAGE_CREDENTIALS)
    connector = await catalog.require_usable(session, payload.connector_key, kind.connector_type)

    clash = await session.scalar(
        select(kind.model).where(
            kind.model.workspace_id == ctx.workspace_id,
            func.lower(kind.model.name) == payload.name.lower(),
            kind.model.deleted_at.is_(None),
        )
    )
    if clash is not None:
        raise ValidationError(
            f"There is already a connection called '{payload.name}' in this "
            f"workspace.",
            code="ACTOR_NAME_TAKEN",
            details={"name": payload.name},
        )

    config, spec_secrets = catalog.split_configuration(connector.spec_schema, payload.configuration)
    secrets = {**spec_secrets, **(payload.credentials or {})}
    # A completed OAuth consent, resolved here rather than in the browser. The
    # grant is single-use and scoped to this workspace and this connector, so a
    # handle leaked from one form cannot attach somebody else's account to a
    # different resource.
    grant_id = getattr(payload, "oauth_grant_id", None)
    if grant_id is not None:
        secrets = {**secrets, **await oauth.consume_grant(
            session, grant_id, workspace_id=ctx.workspace_id,
            connector_key=connector.connector_key)}
    merged = catalog.apply_spec_defaults(
        connector.spec_schema, catalog.merge_configuration(config, secrets)
    )
    catalog.validate_against_spec(connector.spec_schema, merged)

    allow_untested = bool(ctx.workspace_settings.get("allow_save_without_test"))
    prechecked = verify_check_token(
        getattr(payload, "check_token", None), kind.side, connector.connector_key, merged
    )
    check: ConnectionCheckResult | None = (
        ConnectionCheckResult(
            succeeded=True, message="Already checked at the previous step.",
        )
        if prechecked else None
    )
    if check is None and (payload.test_before_save or not allow_untested):
        check = await _check(kind, connector, merged)
        if not check.succeeded:
            raise error_from_matrix(
                check.error_code or f"{kind.side}_CONFIGURATION_INVALID",
                message=check.message,
                technical_message=check.technical_message,
            )

    actor_id = uuid.uuid4()
    secret_ref = (
        await secret_store.write(session, ctx.workspace_id, secrets) if secrets else None
    )

    adapter = get_adapter()
    request = EngineActorRequest(
        workspace_id=ctx.workspace_id, product_resource_id=actor_id, name=payload.name,
        connector=catalog.descriptor(connector), configuration=merged,
    )
    # Durable intent, committed on its own connection *before* the engine is
    # touched. Everything below this line can die -- the process, the
    # transaction, the database connection -- and the ledger still knows an
    # engine resource may exist holding this customer's credentials. Without it
    # a rollback after a successful engine call left that resource invisible:
    # in no list, deletable by nobody, known to nothing.
    operation_id, is_retry = await outbox.begin(
        ctx.workspace_id, kind.side, "CREATE", actor_id,
        {"connector_key": connector.connector_key, "name": payload.name})
    try:
        # On a retry, the previous attempt may already have created the engine
        # resource before dying. The engine has no idempotency key -- calling
        # create again would simply make a second one, and the first would be
        # the orphan this whole mechanism exists to prevent.
        ref = None
        if is_retry:
            finder = getattr(adapter, "find_by_product_id", None)
            if finder is not None:
                existing_ref = await finder(kind.side, str(actor_id))
                if existing_ref:
                    ref = existing_ref
        if ref is None:
            ref = (await adapter.create_source(request) if kind.side == "SOURCE"
                   else await adapter.create_destination(request))
    except AppError as exc:
        # The engine call itself failed, so there is nothing on the engine to
        # compensate. The secret is the only thing written so far.
        await outbox.failed(operation_id, str(exc))
        if secret_ref:
            await secret_store.delete(session, secret_ref)
        raise
    await outbox.engine_created(operation_id, ref)

    actor = kind.model(
        id=actor_id,
        workspace_id=ctx.workspace_id,
        name=payload.name,
        description=payload.description,
        connector_key=connector.connector_key,
        connector_version=connector.version,
        configuration_json=config,
        secret_ref=secret_ref,
        status=ResourceStatus.ACTIVE,
        created_by=ctx.user_id,
        updated_by=ctx.user_id,
    )
    if check is not None:
        _apply_check_result(actor, check)
    session.add(actor)
    connector.usage_count += 1
    await session.flush()
    from app.services import resource_access
    await resource_access.on_create(session, ctx, _rkind(kind), actor)

    await _upsert_mapping(session, ctx, kind, actor_id, ref, connector.version)
    await audit.record(
        session, ctx, f"{kind.audit_prefix}.created",
        resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
        after={"connector_key": connector.connector_key, "configuration": config,
               "tested": check.succeeded if check else False},
    )
    log_event(logger, logging.INFO, "actor.created", side=kind.side,
              resource_id=str(actor.id), connector=connector.connector_key)
    # Closed only once the route's transaction lands. If it never does, the row
    # stays ENGINE_CREATED and the sweeper removes the engine resource.
    outbox.close_on_commit(session, operation_id)
    return actor


async def update(session: AsyncSession, ctx: RequestContext, kind: ActorKind,
                 actor_id: uuid.UUID, payload) -> Any:
    ctx.require(kind.module, Action.EDIT)
    if getattr(payload, "credentials", None):
        ctx.require(kind.module, Action.MANAGE_CREDENTIALS)
    actor = await get(session, ctx, kind, actor_id)
    _require_on(ctx, kind, actor, Action.EDIT)
    if getattr(payload, "credentials", None):
        _require_on(ctx, kind, actor, Action.MANAGE_CREDENTIALS)
    if payload.version is not None and payload.version != actor.version:
        raise ResourceModifiedError()

    connector = await catalog.get_connector(session, actor.connector_key)
    before = {"name": actor.name, "configuration": actor.configuration_json}

    if payload.name and payload.name != actor.name:
        clash = await session.scalar(
            select(kind.model).where(
                kind.model.workspace_id == ctx.workspace_id,
                func.lower(kind.model.name) == payload.name.lower(),
                kind.model.id != actor.id,
                kind.model.deleted_at.is_(None),
            )
        )
        if clash is not None:
            raise ValidationError(
                f"There is already a connection called '{payload.name}' in "
                f"this workspace.",
                code="ACTOR_NAME_TAKEN",
                details={"name": payload.name},
            )
        actor.name = payload.name
    if payload.description is not None:
        actor.description = payload.description

    config = actor.configuration_json
    inline_secrets: dict[str, Any] = {}
    if payload.configuration is not None:
        config, inline_secrets = catalog.split_configuration(
            connector.spec_schema, payload.configuration
        )

    # Omitted credentials mean "unchanged"; a present-but-masked value is also
    # treated as unchanged so re-submitting the loaded form is safe. Both
    # readings have to hold at any depth -- Google Sheets keeps every secret
    # under one `credentials` key, so filtering and merging only the top level
    # let a resubmitted mask overwrite a real key, and let re-entering one
    # OAuth field drop the two beside it.
    incoming = catalog.strip_unchanged_secrets(
        {**(payload.credentials or {}), **inline_secrets}
    )

    stored = await secret_store.read(session, actor.secret_ref) if actor.secret_ref else {}
    secrets = catalog.apply_secret_updates(stored, incoming)
    merged = catalog.apply_spec_defaults(
        connector.spec_schema, catalog.merge_configuration(config, secrets)
    )
    catalog.validate_against_spec(connector.spec_schema, merged)

    prechecked = verify_check_token(
        getattr(payload, "check_token", None), kind.side, connector.connector_key, merged
    )
    check: ConnectionCheckResult | None = (
        ConnectionCheckResult(
            succeeded=True, message="Already checked at the previous step.",
        )
        if prechecked else None
    )
    if check is None and (payload.test_before_save or incoming):
        check = await _check(kind, connector, merged)
        if not check.succeeded and payload.test_before_save:
            raise error_from_matrix(
                check.error_code or f"{kind.side}_CONFIGURATION_INVALID",
                message=check.message, technical_message=check.technical_message,
            )

    actor.configuration_json = config
    if incoming:
        actor.secret_ref = await secret_store.write(
            session, ctx.workspace_id, secrets, ref=actor.secret_ref
        )
    if check is not None:
        _apply_check_result(actor, check)
    elif incoming and actor.health_status is HealthLevel.ERROR:
        # Credentials changed but no test ran (test_before_save=false and no
        # prechecked token).  The old health_status was set by a previous
        # failure — which may well have been caused by the old credentials.
        # Keeping ERROR would display "cannot sign in" until the next
        # scheduled run succeeds, even though the user just fixed the creds.
        # Reset to UNKNOWN so the health page no longer claims a known fault.
        actor.health_status = HealthLevel.UNKNOWN
        actor.health_code = None
        actor.health_message = None
    actor.updated_by = ctx.user_id
    actor.version += 1
    await session.flush()

    if kind.side == "DESTINATION" and (payload.configuration is not None or incoming):
        for transform in await dependent_transforms(session, ctx.workspace_id, actor.id):
            transform.health_status = HealthLevel.UNKNOWN
            transform.health_message = (
                "Destination settings changed. Check the warehouse connection "
                "before the next build."
            )

    ref = await engine_ref(session, kind, actor.id)
    if ref:
        adapter = get_adapter()
        request = EngineActorRequest(
            workspace_id=ctx.workspace_id, product_resource_id=actor.id, name=actor.name,
            connector=catalog.descriptor(connector), configuration=merged,
        )
        updated = (await adapter.update_source(ref, request) if kind.side == "SOURCE"
                   else await adapter.update_destination(ref, request))
        await _upsert_mapping(session, ctx, kind, actor.id, updated, connector.version)

    await audit.record(
        session, ctx,
        f"{kind.audit_prefix}.credentials.updated" if incoming else f"{kind.audit_prefix}.updated",
        resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
        before=before, after={"name": actor.name, "configuration": config},
    )
    return actor


async def republish_manifests(
    session: AsyncSession, connector_keys: frozenset[str] | set[str]
) -> int:
    """Carry a rebuilt connector manifest to the resources already built on it.

    A declarative connector does not live in the engine as a definition with
    logic in it; the logic travels inside each source's configuration, injected
    once when that source is created. Airbyte then keeps its own copy forever.
    So re-seeding `connector_definitions` on deploy updates the catalogue, the
    Builder preview, and every source created *from now on* -- and changes
    nothing about the sources that already exist.

    That is not a corner case. `deal_activity` was fixed in code, re-seeded,
    redeployed and re-synced, and emitted the same unfiltered 3,970 rows three
    runs in a row, because the pipeline pointed at a source built an hour
    earlier. The only thing that moved it was editing the source by hand, which
    is not a thing a workspace should have to know to do.

    Failures here are logged and skipped, never raised. This runs at boot: an
    engine that is briefly unreachable must not stop the product from starting,
    and the next deploy will try again because the catalogue comparison is
    against stored state, not against a "done" flag.
    """
    if not connector_keys:
        return 0

    republished = 0
    for kind in (SOURCE, DESTINATION):
        actors = (await session.scalars(
            select(kind.model).where(
                kind.model.connector_key.in_(connector_keys),
                kind.model.deleted_at.is_(None),
            )
        )).all()
        for actor in actors:
            ref = await engine_ref(session, kind, actor.id)
            if ref is None:
                continue          # never reached the engine; nothing to update
            try:
                connector = await catalog.get_connector(session, actor.connector_key)
                configuration = catalog.apply_spec_defaults(
                    connector.spec_schema, await resolve_configuration(session, actor)
                )
                request = EngineActorRequest(
                    workspace_id=actor.workspace_id, product_resource_id=actor.id,
                    name=actor.name, connector=catalog.descriptor(connector),
                    configuration=configuration,
                )
                adapter = get_adapter()
                updated = (await adapter.update_source(ref, request)
                           if kind.side == "SOURCE"
                           else await adapter.update_destination(ref, request))
            except Exception as exc:                     # noqa: BLE001 -- see docstring
                log_event(logger, logging.WARNING, "catalog.manifest_republish_failed",
                          side=kind.side, resource_id=str(actor.id),
                          connector_key=actor.connector_key, error=str(exc))
                continue

            mapping = await session.scalar(
                select(EngineMapping).where(
                    EngineMapping.product_resource_type == kind.product_resource,
                    EngineMapping.product_resource_id == actor.id,
                    EngineMapping.engine_resource_type == kind.engine_resource,
                )
            )
            if mapping is not None:
                mapping.engine_resource_ref = updated.ref
                mapping.engine_version = connector.version
            republished += 1
            log_event(logger, logging.INFO, "catalog.manifest_republished",
                      side=kind.side, resource_id=str(actor.id),
                      connector_key=actor.connector_key)

    await session.flush()
    return republished


async def test_existing(session: AsyncSession, ctx: RequestContext, kind: ActorKind,
                        actor_id: uuid.UUID) -> tuple[Any, ConnectionCheckResult]:
    ctx.require(kind.module, Action.OPERATE)
    actor = await get(session, ctx, kind, actor_id)
    _require_on(ctx, kind, actor, Action.OPERATE)
    connector = await catalog.get_connector(session, actor.connector_key)
    configuration = catalog.apply_spec_defaults(
        connector.spec_schema, await resolve_configuration(session, actor)
    )
    result = await _check(kind, connector, configuration)
    _apply_check_result(actor, result)
    await session.flush()
    await audit.record(
        session, ctx,
        f"{kind.audit_prefix}.test.{'succeeded' if result.succeeded else 'failed'}",
        resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
        after={"error_code": result.error_code} if not result.succeeded else None,
    )
    return actor, result


async def set_enabled(session: AsyncSession, ctx: RequestContext, kind: ActorKind,
                      actor_id: uuid.UUID, enabled: bool) -> Any:
    ctx.require(kind.module, Action.EDIT)
    actor = await get(session, ctx, kind, actor_id)
    _require_on(ctx, kind, actor, Action.EDIT)
    if not enabled:
        transform_dependents = (
            await dependent_transforms(session, ctx.workspace_id, actor_id)
            if kind.side == "DESTINATION" else []
        )
        if transform_dependents:
            raise ResourceInUseError(
                "Destination is used by active Transforms and cannot be disabled.",
                constraints=[
                    {"type": "TRANSFORM", "id": str(item.id), "name": item.name}
                    for item in transform_dependents
                ],
                code="DESTINATION_USED_BY_ACTIVE_TRANSFORM",
            )
        active = [p for p in await dependent_pipelines(session, ctx.workspace_id, kind, actor_id)
                  if p.status is PipelineStatus.ACTIVE]
        if active:
            hidden = await _hidden_pipelines(session, ctx)
            raise ResourceInUseError(
                f"The connection is used by {len(active)} enabled pipelines.",
                code="ACTOR_IN_USE_ENABLED",
                details={"count": len(active)},
                constraints=[_pipeline_constraint(p, hidden) for p in active],
            )
    actor.status = ResourceStatus.ACTIVE if enabled else ResourceStatus.DISABLED
    actor.updated_by = ctx.user_id
    await session.flush()
    await audit.record(
        session, ctx, f"{kind.audit_prefix}.{'enabled' if enabled else 'disabled'}",
        resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
    )
    return actor


async def delete(session: AsyncSession, ctx: RequestContext, kind: ActorKind,
                 actor_id: uuid.UUID, *, force: bool = False) -> None:
    """Delete saga (section 25.2). Dependencies block with a 409 carrying the
    exact list the FE's DeleteConstraintModal renders."""
    ctx.require(kind.module, Action.DELETE)
    actor = await get(session, ctx, kind, actor_id)
    _require_on(ctx, kind, actor, Action.DELETE)
    dependents = await dependent_pipelines(session, ctx.workspace_id, kind, actor_id)
    from app.services import resource_access
    hidden = await resource_access.hidden_ids(session, ctx, resource_access.KINDS["PIPELINE"])
    transform_dependents = (
        await dependent_transforms(session, ctx.workspace_id, actor_id)
        if kind.side == "DESTINATION" else []
    )
    if transform_dependents:
        raise ResourceInUseError(
            "Destination is used by one or more Transforms and cannot be deleted.",
            constraints=[
                {"type": "TRANSFORM", "id": str(item.id), "name": item.name}
                for item in transform_dependents
            ] + [_pipeline_constraint(item, hidden) for item in dependents],
            code="DESTINATION_USED_BY_TRANSFORM",
        )
    if dependents and not force:
        raise ResourceInUseError(
            f"{'Source' if kind.side == 'SOURCE' else 'Destination'} is used "
            f"by {len(dependents)} pipelines.",
            code="ACTOR_IN_USE",
            details={
                "name": "Source" if kind.side == "SOURCE" else "Destination",
                "count": len(dependents),
            },
            constraints=[_pipeline_constraint(p, hidden) for p in dependents],
        )
    if dependents and force and not ctx.can(Module.PIPELINES, Action.DELETE):
        raise ResourceInUseError(
            "Force-deleting needs the permission to delete pipelines.",
            code="ACTOR_FORCE_DELETE_DENIED",
        )
    if dependents and force:
        # Force-deleting takes every dependent pipeline with it, so it needs
        # `delete` on each one -- a restricted pipeline the caller cannot see,
        # or holds no delete on, must not be destroyed through its source.
        held = await resource_access.actions_map(
            session, ctx, resource_access.KINDS["PIPELINE"], dependents)
        if any(Action.DELETE not in held.get(p.id, set()) for p in dependents):
            raise ResourceInUseError(
                "Some pipelines using this connection are not yours to delete.",
                code="ACTOR_FORCE_DELETE_DENIED",
                constraints=[_pipeline_constraint(p, hidden) for p in dependents
                             if Action.DELETE not in held.get(p.id, set())],
            )

    actor.status = ResourceStatus.DELETE_PENDING
    await session.flush()

    ref = await engine_ref(session, kind, actor.id)
    adapter = get_adapter()
    try:
        if ref:
            if kind.side == "SOURCE":
                await adapter.delete_source(ref)
            else:
                await adapter.delete_destination(ref)
    except AppError as exc:
        # Stay DELETE_PENDING and let the cleanup worker retry; never pretend.
        log_event(logger, logging.WARNING, "actor.engine_delete_failed",
                  resource_id=str(actor.id), error=str(exc))
        await audit.record(
            session, ctx, f"{kind.audit_prefix}.delete.pending",
            resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
        )
        return

    if actor.secret_ref:
        await secret_store.delete(session, actor.secret_ref)
        actor.secret_ref = None
    actor.status = ResourceStatus.DELETED
    actor.deleted_at = utcnow()
    await session.flush()
    await audit.record(
        session, ctx, f"{kind.audit_prefix}.deleted",
        resource_type=kind.side, resource_id=actor.id, resource_name=actor.name,
        before={"name": actor.name, "connector_key": actor.connector_key},
    )


async def last_discovery(session: AsyncSession, source_id: uuid.UUID) -> datetime | None:
    return await session.scalar(
        select(func.max(SchemaSnapshot.discovered_at)).where(SchemaSnapshot.source_id == source_id)
    )


def available_actions(ctx: RequestContext, kind: ActorKind, actor) -> list[str]:
    """Backend-computed action list (section 76) so the FE never re-derives it."""
    actions: list[str] = []
    held = getattr(actor, "my_actions", None)
    if held is None:
        held = set(ctx.permissions.get(kind.module, set()))

    def can(action: Action) -> bool:
        return action in held

    if can(Action.OPERATE):
        actions.append("TEST")
    if can(Action.EDIT):
        actions.append("EDIT")
        actions.append("DISABLE" if actor.status is ResourceStatus.ACTIVE else "ENABLE")
    if can(Action.MANAGE_CREDENTIALS):
        actions.append("UPDATE_CREDENTIALS")
        # Copying carries the credentials across, so it takes the same
        # authority as changing them -- not merely the right to create.
        if ctx.can(kind.module, Action.CREATE):
            actions.append("DUPLICATE")
    if can(Action.DELETE):
        actions.append("DELETE")
    if kind.side == "SOURCE" and can(Action.OPERATE):
        actions.append("DISCOVER")
    if can(Action.MANAGE_ACCESS):
        actions.append("MANAGE_ACCESS")
    return actions


def health_block(actor) -> dict[str, Any]:
    labels = {
        HealthLevel.HEALTHY: "Healthy",
        HealthLevel.WARNING: "Needs a look",
        HealthLevel.ERROR: "Needs attention",
        HealthLevel.UNKNOWN: "Not checked",
    }
    level = actor.health_status
    if actor.status is ResourceStatus.DISABLED:
        return {"level": "UNKNOWN", "code": "DISABLED", "label": "Turned off",
                "last_checked_at": actor.last_test_at, "message": None}
    return {
        "level": level.value,
        "code": actor.health_code,
        "label": labels.get(level, "Unknown"),
        "last_checked_at": actor.last_test_at,
        "message": actor.health_message,
    }


def category_of(result: ConnectionCheckResult) -> str | None:
    return result.category.value if isinstance(result.category, ErrorCategory) else None
