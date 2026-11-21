"""What one person may do on one pipeline, source or destination.

THE resource half of the permission model; `app.core.permissions` is the scope
half. Every read path that can reveal a resource and every gate that acts on
one goes through here, so a list, a detail page, an aggregate and an endpoint
cannot answer the same question differently.

    actions(R) = module actions,               R inherit            (as always)
               | module actions,               caller is a workspace admin
               | module actions ∩ grant(R),    R restricted, unexpired grant
               | ∅                             otherwise -> R is invisible: 404

* The module ceiling always applies: a grant never gives more than the
  person's module actions in that workspace.
* A workspace admin is whoever holds `members: edit` -- an action, not a role.
  They could already rewrite everybody's permissions; hiding a resource from
  them would only make it unmanageable.
* The background worker's context is a platform admin, so a restricted
  pipeline still syncs on its schedule.
* `created_by` confers nothing. Authority is granted, not remembered.

Tenant isolation: every query here filters by `ctx.workspace_id`, and a grant
can only be written for a person who has a seat in that workspace.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import RequestContext
from app.core.db import utcnow
from app.core.errors import ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import MODULE_ACTIONS, Action, Module, workspace_actions
from app.models.access import ResourceGrant
from app.models.identity import Membership, User
from app.models.integration import Destination, Pipeline, Source
from app.services import audit

INHERIT = "inherit"
RESTRICTED = "restricted"


@dataclass(frozen=True, slots=True)
class Kind:
    type: str
    model: type
    module: Module
    not_found_code: str


KINDS: dict[str, Kind] = {
    "PIPELINE": Kind("PIPELINE", Pipeline, Module.PIPELINES, "PIPELINE_NOT_IN_WORKSPACE"),
    "SOURCE": Kind("SOURCE", Source, Module.SOURCES, "SOURCE_NOT_IN_WORKSPACE"),
    "DESTINATION": Kind("DESTINATION", Destination, Module.DESTINATIONS,
                        "DESTINATION_NOT_IN_WORKSPACE"),
}

#: Actions that only make sense on the collection, never on one row.
_COLLECTION_ONLY = {Action.CREATE}


def kind_of(resource_type: str) -> Kind:
    kind = KINDS.get(resource_type.upper())
    if kind is None:
        # TRANSFORM is accepted by the table but its read paths are not yet
        # filtered, so restricting one would promise isolation that does not
        # exist. Refuse rather than pretend.
        raise ValidationError(f"{resource_type} cannot be shared yet.",
                              code="RESOURCE_TYPE_NOT_SHAREABLE")
    return kind


def grantable(kind: Kind) -> set[Action]:
    return set(MODULE_ACTIONS[kind.module]) - _COLLECTION_ONLY


# ── the pure rule ────────────────────────────────────────────────────────────

def resolve(
    module_actions: set[Action], *, admin: bool, mode: str, grant: set[Action] | None,
) -> set[Action]:
    """The truth table. Pure, so it is tested exhaustively without a database."""
    ceiling = set(module_actions) - _COLLECTION_ONLY
    if Action.VIEW not in ceiling:
        return set()
    if mode != RESTRICTED or admin:
        return ceiling
    if not grant or Action.VIEW not in grant:
        return set()
    return ceiling & set(grant)


def _live(now: datetime):
    return or_(ResourceGrant.expires_at.is_(None), ResourceGrant.expires_at > now)


def _as_actions(raw) -> set[Action]:
    out: set[Action] = set()
    for item in raw or ():
        try:
            out.add(Action(str(item)))
        except ValueError:
            continue
    return out


async def _grant(session: AsyncSession, ctx: RequestContext, kind: Kind,
                 resource_id: uuid.UUID) -> set[Action] | None:
    if ctx.user_id is None:
        return None
    row = await session.scalar(select(ResourceGrant.actions).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type,
        ResourceGrant.resource_id == resource_id,
        ResourceGrant.principal_type == "user",
        ResourceGrant.principal_id == ctx.user_id,
        _live(utcnow()),
    ))
    return _as_actions(row) if row is not None else None


async def actions_on(session: AsyncSession, ctx: RequestContext, kind: Kind,
                     resource) -> set[Action]:
    mode = getattr(resource, "access_mode", INHERIT) or INHERIT
    grant = None
    if mode == RESTRICTED and not ctx.is_workspace_admin:
        grant = await _grant(session, ctx, kind, resource.id)
    return resolve(ctx.permissions.get(kind.module, set()),
                   admin=ctx.is_workspace_admin, mode=mode, grant=grant)


async def require_on(session: AsyncSession, ctx: RequestContext, kind: Kind,
                     resource, action: Action) -> set[Action]:
    """404 when the caller may not know the resource exists; 403 when they may
    see it but not do this."""
    held = await actions_on(session, ctx, kind, resource)
    if Action.VIEW not in held:
        raise NotFoundError("No such resource in this workspace.", code=kind.not_found_code)
    if action not in held:
        raise ForbiddenError(
            f"This account does not carry {action.value} on this {kind.type.lower()}.",
            code="RESOURCE_ACTION_DENIED",
            details={"resource_type": kind.type, "action": action.value},
        )
    return held


async def actions_map(session: AsyncSession, ctx: RequestContext, kind: Kind,
                      resources) -> dict[uuid.UUID, set[Action]]:
    """`actions_on` for a page of rows, with one grant query instead of one per row."""
    resources = list(resources)
    if not resources:
        return {}
    grants: dict[uuid.UUID, set[Action]] = {}
    restricted = [r.id for r in resources if getattr(r, "access_mode", INHERIT) == RESTRICTED]
    if restricted and not ctx.is_workspace_admin and ctx.user_id is not None:
        for rid, raw in (await session.execute(select(
                ResourceGrant.resource_id, ResourceGrant.actions).where(
            ResourceGrant.workspace_id == ctx.workspace_id,
            ResourceGrant.resource_type == kind.type,
            ResourceGrant.resource_id.in_(restricted),
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == ctx.user_id,
            _live(utcnow()),
        ))).all():
            grants[rid] = _as_actions(raw)
    module = ctx.permissions.get(kind.module, set())
    return {
        r.id: resolve(module, admin=ctx.is_workspace_admin,
                      mode=getattr(r, "access_mode", INHERIT) or INHERIT, grant=grants.get(r.id))
        for r in resources
    }


def visible(ctx: RequestContext, kind: Kind):
    """A WHERE clause keeping only rows of `kind` the caller may see.

    Inherit rows are visible to anyone holding the module's VIEW (the route
    already checked that); restricted rows need a live grant carrying VIEW.
    """
    model = kind.model
    if Action.VIEW not in ctx.permissions.get(kind.module, set()):
        return false()
    if ctx.is_workspace_admin:
        return true()
    if ctx.user_id is None:
        return model.access_mode != RESTRICTED
    granted = select(ResourceGrant.resource_id).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type,
        ResourceGrant.principal_type == "user",
        ResourceGrant.principal_id == ctx.user_id,
        ResourceGrant.actions.contains([Action.VIEW.value]),
        _live(utcnow()),
    )
    return or_(model.access_mode != RESTRICTED, model.id.in_(granted))


async def hidden_ids(session: AsyncSession, ctx: RequestContext, kind: Kind) -> set[uuid.UUID]:
    """Ids of `kind` in this workspace the caller must not learn about.

    For aggregates keyed by a resource id (runs, alerts, audit rows): filtering
    with `~col.in_(hidden)` keeps every row whose resource the caller may see.
    Usually empty -- restricted resources are the exception -- so cheap.
    """
    if ctx.is_workspace_admin and Action.VIEW in ctx.permissions.get(kind.module, set()):
        return set()
    model = kind.model
    rows = await session.scalars(select(model.id).where(
        model.workspace_id == ctx.workspace_id, ~visible(ctx, kind)))
    return set(rows.all())


def excluding(column, ids: set[uuid.UUID]):
    """`column NOT IN ids`, true when nothing is hidden and for NULL columns
    (a bare NOT IN would silently drop every row whose column is NULL)."""
    if not ids:
        return true()
    return or_(column.is_(None), ~column.in_(ids))


async def hidden_all(session: AsyncSession, ctx: RequestContext) -> dict[str, set[uuid.UUID]]:
    return {t: await hidden_ids(session, ctx, k) for t, k in KINDS.items()}


def serialise_actions(actions: set[Action]) -> list[str]:
    return sorted(a.value for a in actions)


# ── managing access ──────────────────────────────────────────────────────────

async def load(session: AsyncSession, ctx: RequestContext, kind: Kind,
               resource_id: uuid.UUID):
    model = kind.model
    row = await session.scalar(select(model).where(
        model.id == resource_id, model.workspace_id == ctx.workspace_id,
        model.deleted_at.is_(None)))
    if row is None:
        raise NotFoundError("No such resource in this workspace.", code=kind.not_found_code)
    return row


async def _seat_actions(session: AsyncSession, workspace_id: uuid.UUID,
                        user_id: uuid.UUID) -> dict[Module, set[Action]] | None:
    stored = await session.scalar(select(Membership.permissions).where(
        Membership.workspace_id == workspace_id, Membership.user_id == user_id))
    return None if stored is None else workspace_actions(stored)


async def access_list(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> dict:
    """Who can reach this resource, and why. Needs manage_access."""
    await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)
    grants = (await session.scalars(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type,
        ResourceGrant.resource_id == resource.id,
    ))).all()
    users = {u.id: u for u in (await session.scalars(select(User).where(
        User.id.in_([g.principal_id for g in grants])))).all()} if grants else {}
    now = utcnow()
    entries = []
    for g in grants:
        seat = await _seat_actions(session, ctx.workspace_id, g.principal_id)
        ceiling = (seat or {}).get(kind.module, set())
        wanted = _as_actions(g.actions)
        expired = g.expires_at is not None and g.expires_at <= now
        effective = set() if expired else resolve(
            ceiling, admin=False, mode=RESTRICTED, grant=wanted)
        user = users.get(g.principal_id)
        entries.append({
            "id": str(g.id), "user_id": str(g.principal_id),
            "email": user.email if user else None,
            "full_name": user.full_name if user else None,
            "actions": serialise_actions(wanted),
            "effective_actions": serialise_actions(effective),
            # Granted but cut by the module ceiling: the dialog says why.
            "capped_actions": serialise_actions(wanted - effective) if not expired else [],
            "expires_at": g.expires_at.isoformat() if g.expires_at else None,
            "expired": expired,
            "granted_by": str(g.granted_by) if g.granted_by else None,
            "updated_at": g.updated_at.isoformat() if g.updated_at else None,
        })
    entries.sort(key=lambda e: (e["full_name"] or e["email"] or "").lower())
    return {
        "resource_type": kind.type, "resource_id": str(resource.id),
        "access_mode": resource.access_mode,
        "grantable_actions": serialise_actions(grantable(kind)),
        "my_actions": serialise_actions(await actions_on(session, ctx, kind, resource)),
        "grants": entries,
    }


async def candidates(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> list[dict]:
    """Workspace members a sharer may pick, with the module ceiling each holds
    -- so the dialog can say "Minh can only ever view this" before granting.
    Needs manage_access on the row, not `members: view`: choosing who to share
    a pipeline with must not require seeing everybody's permissions."""
    await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)
    rows = (await session.execute(select(Membership, User).join(
        User, User.id == Membership.user_id).where(
        Membership.workspace_id == ctx.workspace_id, User.is_active.is_(True)))).all()
    out = []
    for membership, user in rows:
        perms = workspace_actions(membership.permissions)
        out.append({
            "user_id": str(user.id), "email": user.email, "full_name": user.full_name,
            "ceiling": serialise_actions(perms.get(kind.module, set()) & grantable(kind)),
            "workspace_admin": Action.EDIT in perms.get(Module.MEMBERS, set()),
            "is_me": user.id == ctx.user_id,
        })
    out.sort(key=lambda e: (e["full_name"] or e["email"]).lower())
    return out


def _audit_name(resource) -> str | None:
    return getattr(resource, "name", None)


async def set_mode(session: AsyncSession, ctx: RequestContext, kind: Kind, resource,
                   mode: str) -> None:
    if mode not in (INHERIT, RESTRICTED):
        raise ValidationError("access_mode must be inherit or restricted.",
                              code="ACCESS_MODE_INVALID")
    mine = await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)
    before = resource.access_mode
    if before == mode:
        return
    resource.access_mode = mode
    kept = None
    if mode == RESTRICTED and not ctx.is_workspace_admin and ctx.user_id is not None:
        # Restricting a resource must not lock its restrictor out of it.
        existing = await session.scalar(select(ResourceGrant).where(
            ResourceGrant.workspace_id == ctx.workspace_id,
            ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id == resource.id,
            ResourceGrant.principal_type == "user", ResourceGrant.principal_id == ctx.user_id))
        kept = serialise_actions(mine)
        if existing is None:
            session.add(ResourceGrant(
                workspace_id=ctx.workspace_id, resource_type=kind.type,
                resource_id=resource.id, principal_type="user", principal_id=ctx.user_id,
                actions=kept, granted_by=ctx.user_id))
        else:
            existing.actions = sorted(set(existing.actions or []) | set(kept))
            existing.expires_at = None
    await audit.record(
        session, ctx, "resource.access_mode.changed", resource_type=kind.type,
        resource_id=resource.id, resource_name=_audit_name(resource),
        before={"access_mode": before},
        after={"access_mode": mode, **({"kept_for_actor": kept} if kept else {})})


def _assert_may_touch(ctx: RequestContext, grant: ResourceGrant | None,
                      mine: set[Action]) -> None:
    """Changing or revoking somebody's grant is acting on everything it holds:
    a sharer may not cut down a peer who holds more than they do. Workspace
    administrators may."""
    if grant is None or ctx.is_workspace_admin:
        return
    beyond = _as_actions(grant.actions) - mine
    if beyond:
        raise ForbiddenError(
            "This person holds access you do not have; only a workspace "
            "administrator can change it.",
            code="GRANT_EXCEEDS_OWN", details={"actions": serialise_actions(beyond)})


async def put_grant(
    session: AsyncSession, ctx: RequestContext, kind: Kind, resource, *,
    user_id: uuid.UUID, actions: list[str], expires_at: datetime | None,
) -> None:
    """Create or replace one person's grant on one resource."""
    mine = await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)
    if ctx.user_id is not None and user_id == ctx.user_id:
        raise ForbiddenError("You cannot change your own access.", code="SELF_GRANT")

    wanted: set[Action] = set()
    for item in actions:
        try:
            action = Action(str(item))
        except ValueError:
            raise ValidationError(f"Unknown action: {item}", code="ACTION_UNKNOWN") from None
        if action not in grantable(kind):
            raise ValidationError(f"{action.value} cannot be granted on a {kind.type.lower()}.",
                                  code="ACTION_NOT_ON_RESOURCE")
        wanted.add(action)
    if not wanted:
        raise ValidationError("Grant at least one action, or revoke the grant.",
                              code="GRANT_EMPTY")
    wanted.add(Action.VIEW)
    over = wanted - mine
    if over:
        raise ForbiddenError("You cannot grant actions you do not hold on this resource.",
                             code="GRANT_EXCEEDS_OWN",
                             details={"actions": serialise_actions(over)})
    if expires_at is not None and expires_at.tzinfo is None:
        # A date without a zone is read as UTC rather than crashing the
        # comparison with an aware clock.
        from datetime import timezone

        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is not None and expires_at <= utcnow():
        raise ValidationError("The expiry must be in the future.", code="EXPIRY_IN_PAST")
    if await _seat_actions(session, ctx.workspace_id, user_id) is None:
        raise ValidationError("That person has no seat in this workspace.",
                              code="GRANTEE_NOT_MEMBER")

    grant = await session.scalar(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id == resource.id,
        ResourceGrant.principal_type == "user", ResourceGrant.principal_id == user_id))
    _assert_may_touch(ctx, grant, mine)
    before = None
    if grant is None:
        grant = ResourceGrant(workspace_id=ctx.workspace_id, resource_type=kind.type,
                              resource_id=resource.id, principal_type="user",
                              principal_id=user_id)
        session.add(grant)
    else:
        before = {"actions": list(grant.actions or []),
                  "expires_at": grant.expires_at.isoformat() if grant.expires_at else None}
    grant.actions = serialise_actions(wanted)
    grant.expires_at = expires_at
    grant.granted_by = ctx.user_id
    await audit.record(
        session, ctx, "resource.grant.changed" if before else "resource.grant.created",
        resource_type=kind.type, resource_id=resource.id, resource_name=_audit_name(resource),
        before=before,
        after={"user_id": str(user_id), "actions": grant.actions,
               "expires_at": expires_at.isoformat() if expires_at else None})


async def revoke_grant(session: AsyncSession, ctx: RequestContext, kind: Kind, resource,
                       user_id: uuid.UUID) -> None:
    await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)
    if ctx.user_id is not None and user_id == ctx.user_id:
        raise ForbiddenError("You cannot change your own access.", code="SELF_GRANT")
    grant = await session.scalar(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id == resource.id,
        ResourceGrant.principal_type == "user", ResourceGrant.principal_id == user_id))
    if grant is None:
        return
    mine = await actions_on(session, ctx, kind, resource)
    _assert_may_touch(ctx, grant, mine)
    await audit.record(
        session, ctx, "resource.grant.revoked", resource_type=kind.type,
        resource_id=resource.id, resource_name=_audit_name(resource),
        before={"user_id": str(user_id), "actions": list(grant.actions or [])})
    await session.delete(grant)


async def grants_of_user(session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
                         user_id: uuid.UUID) -> list[dict]:
    """Every grant one person holds in one workspace, with resource names --
    for the person page. The caller is authorised by the route."""
    grants = (await session.scalars(select(ResourceGrant).where(
        ResourceGrant.workspace_id == workspace_id,
        ResourceGrant.principal_type == "user", ResourceGrant.principal_id == user_id,
    ))).all()
    seat = await _seat_actions(session, workspace_id, user_id) or {}
    now = utcnow()
    out = []
    for g in grants:
        kind = KINDS.get(g.resource_type)
        if kind is None:
            continue
        resource = await session.scalar(select(kind.model).where(
            and_(kind.model.id == g.resource_id, kind.model.workspace_id == workspace_id)))
        if resource is None:
            continue
        wanted = _as_actions(g.actions)
        expired = g.expires_at is not None and g.expires_at <= now
        effective = set() if expired else resolve(
            seat.get(kind.module, set()), admin=False, mode=RESTRICTED, grant=wanted)
        out.append({
            "resource_type": g.resource_type, "resource_id": str(g.resource_id),
            "resource_name": resource.name, "access_mode": resource.access_mode,
            "actions": serialise_actions(wanted),
            "effective_actions": serialise_actions(effective),
            "expires_at": g.expires_at.isoformat() if g.expires_at else None,
            "expired": expired,
        })
    out.sort(key=lambda e: (e["resource_type"], e["resource_name"].lower()))
    return out
