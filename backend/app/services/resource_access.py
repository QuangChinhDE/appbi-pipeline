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
* `created_by` confers nothing. Authority is granted, not remembered -- which
  is why a workspace that restricts new resources *grants* the creator access
  when the row is made (`on_create`), rather than reading `created_by` later.
* A grant reaches a person directly or through a team of theirs, and reaches a
  row directly or through the project it is filed in. They add up: the
  person's grant on a row is the union of all of them.

Tenant isolation: every query here filters by `ctx.workspace_id`, and a grant
can only be written for a person who has a seat in that workspace.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, delete, false, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import RequestContext
from app.core.db import utcnow
from app.core.errors import ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import MODULE_ACTIONS, Action, Module, workspace_actions
from app.models.access import Project, ResourceGrant, Team, TeamMember
from app.models.identity import Membership, User
from app.models.integration import Destination, Pipeline, Source
from app.services import audit

INHERIT = "inherit"
RESTRICTED = "restricted"
#: A grant on a project reaches every source, destination and pipeline filed in it.
PROJECT = "PROJECT"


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
    if resource_type.upper() == PROJECT:
        return PROJECT_KIND
    kind = KINDS.get(resource_type.upper())
    if kind is None:
        # TRANSFORM is accepted by the table but its read paths are not yet
        # filtered, so restricting one would promise isolation that does not
        # exist. Refuse rather than pretend.
        raise ValidationError(f"{resource_type} cannot be shared yet.",
                              code="RESOURCE_TYPE_NOT_SHAREABLE")
    return kind


def grantable(kind: Kind) -> set[Action]:
    if kind.type == PROJECT:
        return set(PROJECT_ACTIONS)
    return set(MODULE_ACTIONS[kind.module]) - _COLLECTION_ONLY


#: A project grant is applied to each filed row as that row's grant, then cut
#: by the person's ceiling on the row's own module -- so it may carry any
#: action a source, destination or pipeline grant can.
PROJECT_ACTIONS = frozenset().union(*(
    set(MODULE_ACTIONS[k.module]) - _COLLECTION_ONLY for k in KINDS.values()))

#: Projects and teams are workspace structure: an administrator (`members:
#: edit`) makes them and decides who reaches them. The module here is the one
#: that gates the project itself, not one its rows belong to.
PROJECT_KIND = Kind(PROJECT, Project, Module.MEMBERS, "PROJECT_NOT_IN_WORKSPACE")


def require_admin(ctx: RequestContext) -> None:
    if not ctx.is_workspace_admin:
        raise ForbiddenError("Only a workspace administrator can manage teams and projects.",
                             code="WORKSPACE_ADMIN_ONLY")


async def _manage(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> set[Action]:
    """The actions the caller may hand out on this resource, after checking
    they may manage its access at all."""
    if kind.type == PROJECT:
        require_admin(ctx)
        return set(PROJECT_ACTIONS)
    return await require_on(session, ctx, kind, resource, Action.MANAGE_ACCESS)


async def _require_principal(session: AsyncSession, workspace_id: uuid.UUID,
                             principal_type: str, principal_id: uuid.UUID) -> None:
    if principal_type == "user":
        if await _seat_actions(session, workspace_id, principal_id) is None:
            raise ValidationError("That person has no seat in this workspace.",
                                  code="GRANTEE_NOT_MEMBER")
    elif principal_type == "team":
        if await session.scalar(select(Team.id).where(
                Team.id == principal_id, Team.workspace_id == workspace_id)) is None:
            raise ValidationError("No such team in this workspace.", code="TEAM_NOT_IN_WORKSPACE")
    else:
        raise ValidationError("A grant goes to a user or a team.", code="PRINCIPAL_TYPE_INVALID")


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


def _held_by(workspace_id: uuid.UUID, user_id: uuid.UUID):
    """Grants whose principal is this person, or a team of theirs here.

    One person's grant on a row is the union of everything addressed to them:
    their own grant and each of their teams' grants. A team is scoped to one
    workspace, so a team grant can never reach across the tenancy wall.
    """
    teams = select(TeamMember.team_id).where(
        TeamMember.workspace_id == workspace_id, TeamMember.user_id == user_id)
    return or_(
        and_(ResourceGrant.principal_type == "user", ResourceGrant.principal_id == user_id),
        and_(ResourceGrant.principal_type == "team", ResourceGrant.principal_id.in_(teams)),
    )


def _union(rows) -> set[Action]:
    out: set[Action] = set()
    for raw in rows:
        out |= _as_actions(raw)
    return out


async def _grant(session: AsyncSession, ctx: RequestContext, kind: Kind,
                 resource) -> set[Action] | None:
    """Every live grant reaching this caller on this row: direct, through a
    team, or through the project the row is filed in. None when there is none."""
    if ctx.user_id is None:
        return None
    targets = [and_(ResourceGrant.resource_type == kind.type,
                    ResourceGrant.resource_id == resource.id)]
    project_id = getattr(resource, "project_id", None)
    if project_id is not None:
        targets.append(and_(ResourceGrant.resource_type == PROJECT,
                            ResourceGrant.resource_id == project_id))
    rows = (await session.scalars(select(ResourceGrant.actions).where(
        ResourceGrant.workspace_id == ctx.workspace_id, or_(*targets),
        _held_by(ctx.workspace_id, ctx.user_id), _live(utcnow()),
    ))).all()
    return _union(rows) if rows else None


async def actions_on(session: AsyncSession, ctx: RequestContext, kind: Kind,
                     resource) -> set[Action]:
    mode = getattr(resource, "access_mode", INHERIT) or INHERIT
    grant = None
    if mode == RESTRICTED and not ctx.is_workspace_admin:
        grant = await _grant(session, ctx, kind, resource)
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
    restricted = [r for r in resources if getattr(r, "access_mode", INHERIT) == RESTRICTED]
    if restricted and not ctx.is_workspace_admin and ctx.user_id is not None:
        ids = [r.id for r in restricted]
        projects = {r.project_id for r in restricted if getattr(r, "project_id", None)}
        targets = [and_(ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id.in_(ids))]
        if projects:
            targets.append(and_(ResourceGrant.resource_type == PROJECT,
                                ResourceGrant.resource_id.in_(projects)))
        by_target: dict[tuple[str, uuid.UUID], set[Action]] = {}
        for rtype, rid, raw in (await session.execute(select(
                ResourceGrant.resource_type, ResourceGrant.resource_id, ResourceGrant.actions).where(
            ResourceGrant.workspace_id == ctx.workspace_id, or_(*targets),
            _held_by(ctx.workspace_id, ctx.user_id), _live(utcnow()),
        ))).all():
            by_target.setdefault((rtype, rid), set()).update(_as_actions(raw))
        for r in restricted:
            direct = by_target.get((kind.type, r.id))
            filed = by_target.get((PROJECT, getattr(r, "project_id", None)))
            if direct is not None or filed is not None:
                grants[r.id] = (direct or set()) | (filed or set())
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
    return or_(model.access_mode != RESTRICTED,
               *granted_view(kind, ctx.user_id, ctx.workspace_id))


def granted_view(kind: Kind, user_id: uuid.UUID, workspace_id: uuid.UUID | None = None):
    """Clauses true for rows of `kind` this person holds a live VIEW grant on:
    directly or through a team, on the row or on its project.

    `workspace_id` None is for the organisation view, which looks across the
    person's workspaces; team membership is still per workspace, because the
    team subquery is matched on the grant's own workspace.
    """
    model = kind.model
    teams = select(TeamMember.team_id).where(
        TeamMember.user_id == user_id, TeamMember.workspace_id == ResourceGrant.workspace_id)
    mine = or_(
        and_(ResourceGrant.principal_type == "user", ResourceGrant.principal_id == user_id),
        and_(ResourceGrant.principal_type == "team", ResourceGrant.principal_id.in_(teams)),
    )
    scope = [ResourceGrant.workspace_id == workspace_id] if workspace_id is not None else []
    base = [*scope, mine, ResourceGrant.actions.contains([Action.VIEW.value]), _live(utcnow())]
    direct = select(ResourceGrant.resource_id).where(ResourceGrant.resource_type == kind.type, *base)
    filed = select(ResourceGrant.resource_id).where(ResourceGrant.resource_type == PROJECT, *base)
    # `project_id IN (...)` is NULL, not false, on an unfiled row, and under
    # NOT (hidden_ids, the organisation view) a NULL would hide nothing --
    # a restricted row would leak. Spelled so it is false instead.
    return model.id.in_(direct), and_(model.project_id.is_not(None), model.project_id.in_(filed))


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
    where = [model.id == resource_id, model.workspace_id == ctx.workspace_id]
    if hasattr(model, "deleted_at"):
        where.append(model.deleted_at.is_(None))
    row = await session.scalar(select(model).where(*where))
    if row is None:
        raise NotFoundError("No such resource in this workspace.", code=kind.not_found_code)
    return row


async def _seat_actions(session: AsyncSession, workspace_id: uuid.UUID,
                        user_id: uuid.UUID) -> dict[Module, set[Action]] | None:
    stored = await session.scalar(select(Membership.permissions).where(
        Membership.workspace_id == workspace_id, Membership.user_id == user_id))
    return None if stored is None else workspace_actions(stored)


async def access_list(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> dict:
    """Who can reach this resource, and why. Needs manage_access (an
    administrator, for a project)."""
    mine = await _manage(session, ctx, kind, resource)
    grants = (await session.scalars(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type,
        ResourceGrant.resource_id == resource.id,
    ))).all()
    user_ids = [g.principal_id for g in grants if g.principal_type == "user"]
    team_ids = [g.principal_id for g in grants if g.principal_type == "team"]
    users = {u.id: u for u in (await session.scalars(select(User).where(
        User.id.in_(user_ids)))).all()} if user_ids else {}
    teams = {t.id: t for t in (await session.scalars(select(Team).where(
        Team.workspace_id == ctx.workspace_id, Team.id.in_(team_ids)))).all()} if team_ids else {}
    now = utcnow()
    entries = []
    for g in grants:
        wanted = _as_actions(g.actions)
        expired = g.expires_at is not None and g.expires_at <= now
        if g.principal_type == "team" or kind.type == PROJECT:
            # A team's members, and a project's rows, are each cut by their
            # own module ceiling when the grant is applied; the row here shows
            # what was granted.
            effective = set() if expired else wanted
        else:
            seat = await _seat_actions(session, ctx.workspace_id, g.principal_id)
            effective = set() if expired else resolve(
                (seat or {}).get(kind.module, set()), admin=False, mode=RESTRICTED, grant=wanted)
        if g.principal_type == "team":
            team = teams.get(g.principal_id)
            name, email = (team.name if team else None), None
        else:
            user = users.get(g.principal_id)
            name, email = (user.full_name if user else None), (user.email if user else None)
        entries.append({
            "id": str(g.id), "principal_type": g.principal_type,
            "principal_id": str(g.principal_id),
            "user_id": str(g.principal_id) if g.principal_type == "user" else None,
            "team_id": str(g.principal_id) if g.principal_type == "team" else None,
            "email": email, "full_name": name,
            "actions": serialise_actions(wanted),
            "effective_actions": serialise_actions(effective),
            # Granted but cut by the module ceiling: the dialog says why.
            "capped_actions": serialise_actions(wanted - effective) if not expired else [],
            "expires_at": g.expires_at.isoformat() if g.expires_at else None,
            "expired": expired,
            "granted_by": str(g.granted_by) if g.granted_by else None,
            "updated_at": g.updated_at.isoformat() if g.updated_at else None,
        })
    entries.sort(key=lambda e: (e["principal_type"] != "team",
                                (e["full_name"] or e["email"] or "").lower()))
    project = None
    project_id = getattr(resource, "project_id", None)
    if project_id is not None:
        row = await session.scalar(select(Project).where(
            Project.id == project_id, Project.workspace_id == ctx.workspace_id))
        if row is not None:
            project = {"id": str(row.id), "name": row.name}
    return {
        "resource_type": kind.type, "resource_id": str(resource.id),
        "access_mode": getattr(resource, "access_mode", RESTRICTED),
        "project": project,
        "grantable_actions": serialise_actions(grantable(kind)),
        "my_actions": serialise_actions(mine),
        "grants": entries,
    }


async def candidates(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> list[dict]:
    """Workspace members a sharer may pick, with the module ceiling each holds
    -- so the dialog can say "Minh can only ever view this" before granting.
    Needs manage_access on the row, not `members: view`: choosing who to share
    a pipeline with must not require seeing everybody's permissions."""
    await _manage(session, ctx, kind, resource)
    rows = (await session.execute(select(Membership, User).join(
        User, User.id == Membership.user_id).where(
        Membership.workspace_id == ctx.workspace_id, User.is_active.is_(True)))).all()
    out = []
    for membership, user in rows:
        perms = workspace_actions(membership.permissions)
        ceiling = (set(PROJECT_ACTIONS) if kind.type == PROJECT
                   else perms.get(kind.module, set()) & grantable(kind))
        out.append({
            "user_id": str(user.id), "email": user.email, "full_name": user.full_name,
            "ceiling": serialise_actions(ceiling),
            "workspace_admin": Action.EDIT in perms.get(Module.MEMBERS, set()),
            "is_me": user.id == ctx.user_id,
        })
    out.sort(key=lambda e: (e["full_name"] or e["email"]).lower())
    return out


async def team_candidates(session: AsyncSession, ctx: RequestContext, kind: Kind,
                          resource) -> list[dict]:
    """Teams a sharer may pick. Same gate as `candidates`."""
    await _manage(session, ctx, kind, resource)
    return await list_teams(session, ctx.workspace_id)


def _audit_name(resource) -> str | None:
    return getattr(resource, "name", None)


async def set_mode(session: AsyncSession, ctx: RequestContext, kind: Kind, resource,
                   mode: str) -> None:
    if mode not in (INHERIT, RESTRICTED):
        raise ValidationError("access_mode must be inherit or restricted.",
                              code="ACCESS_MODE_INVALID")
    if kind.type == PROJECT:
        raise ValidationError("A project is reached only through its grants.",
                              code="ACCESS_MODE_INVALID")
    if mode == INHERIT and getattr(resource, "project_id", None) is not None:
        # Opening a filed row to its whole module would make the project's
        # grants meaningless for it without anybody noticing.
        raise ValidationError("Take the row out of its project before opening it to everyone.",
                              code="FILED_ROW_STAYS_RESTRICTED")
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
    principal_type: str = "user",
) -> None:
    """Create or replace one person's -- or one team's -- grant on one resource.

    `user_id` is the principal's id: a user, or a team when `principal_type`
    is `team`. Granting a team you belong to cannot raise you above what you
    hold, because the grant itself is capped by your own actions."""
    mine = await _manage(session, ctx, kind, resource)
    if principal_type == "user" and ctx.user_id is not None and user_id == ctx.user_id:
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
    await _require_principal(session, ctx.workspace_id, principal_type, user_id)

    grant = await session.scalar(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id == resource.id,
        ResourceGrant.principal_type == principal_type, ResourceGrant.principal_id == user_id))
    _assert_may_touch(ctx, grant, mine)
    before = None
    if grant is None:
        grant = ResourceGrant(workspace_id=ctx.workspace_id, resource_type=kind.type,
                              resource_id=resource.id, principal_type=principal_type,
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
        after={"principal_type": principal_type, "principal_id": str(user_id),
               "user_id": str(user_id), "actions": grant.actions,
               "expires_at": expires_at.isoformat() if expires_at else None})


async def revoke_grant(session: AsyncSession, ctx: RequestContext, kind: Kind, resource,
                       user_id: uuid.UUID, principal_type: str = "user") -> None:
    mine = await _manage(session, ctx, kind, resource)
    if principal_type == "user" and ctx.user_id is not None and user_id == ctx.user_id:
        raise ForbiddenError("You cannot change your own access.", code="SELF_GRANT")
    grant = await session.scalar(select(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == kind.type, ResourceGrant.resource_id == resource.id,
        ResourceGrant.principal_type == principal_type, ResourceGrant.principal_id == user_id))
    if grant is None:
        return
    _assert_may_touch(ctx, grant, mine)
    await audit.record(
        session, ctx, "resource.grant.revoked", resource_type=kind.type,
        resource_id=resource.id, resource_name=_audit_name(resource),
        before={"principal_type": principal_type, "principal_id": str(user_id),
                "user_id": str(user_id), "actions": list(grant.actions or [])})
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


# ── closed by default ────────────────────────────────────────────────────────

async def on_create(session: AsyncSession, ctx: RequestContext, kind: Kind, resource) -> None:
    """Called once, when a source, destination or pipeline is made.

    In a workspace that restricts new resources, the row starts restricted
    and its creator is granted everything a grant can carry on it -- capped,
    as every grant is, by their module ceiling when read. Elsewhere, nothing:
    the row starts `inherit`, as it always has.
    """
    if not ctx.workspace_settings.get("restrict_new_resources"):
        return
    resource.access_mode = RESTRICTED
    if ctx.user_id is None:
        return
    if resource.id is None:
        await session.flush()
    session.add(ResourceGrant(
        workspace_id=ctx.workspace_id, resource_type=kind.type, resource_id=resource.id,
        principal_type="user", principal_id=ctx.user_id,
        actions=serialise_actions(grantable(kind)), granted_by=ctx.user_id))


async def set_project(session: AsyncSession, ctx: RequestContext, kind: Kind, resource,
                      project_id: uuid.UUID | None) -> None:
    """File a row in a project, or take it out of one.

    Filing restricts the row: a project is a statement about who reaches what,
    and a row everybody can see anyway would make that statement false. Taking
    it out leaves it restricted -- the grants it had directly still stand.

    Administrators only. Filing hands the row to everyone the project's grants
    reach, with the project's actions -- which may exceed what the filer holds
    on the row, the very thing `put_grant` refuses (GRANT_EXCEEDS_OWN). A
    non-administrator filing would also lose any access they had only through
    the old project. Both go away when only the people who decide the
    project's grants decide what is filed in it.
    """
    require_admin(ctx)
    await require_on(session, ctx, kind, resource, Action.VIEW)
    before = resource.project_id
    if project_id is not None:
        if await session.scalar(select(Project.id).where(
                Project.id == project_id, Project.workspace_id == ctx.workspace_id)) is None:
            raise NotFoundError("No such project in this workspace.",
                                code="PROJECT_NOT_IN_WORKSPACE")
        resource.access_mode = RESTRICTED
    if before == project_id:
        return
    resource.project_id = project_id
    await audit.record(
        session, ctx, "resource.project.changed", resource_type=kind.type,
        resource_id=resource.id, resource_name=_audit_name(resource),
        before={"project_id": str(before) if before else None},
        after={"project_id": str(project_id) if project_id else None})


# ── teams ────────────────────────────────────────────────────────────────────

def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 100:
        raise ValidationError("A name is 1 to 100 characters.", code="NAME_INVALID")
    return name


async def list_teams(session: AsyncSession, workspace_id: uuid.UUID) -> list[dict]:
    teams = (await session.scalars(select(Team).where(
        Team.workspace_id == workspace_id).order_by(Team.name))).all()
    members: dict[uuid.UUID, list[dict]] = {t.id: [] for t in teams}
    if teams:
        for team_id, user in (await session.execute(select(TeamMember.team_id, User).join(
                User, User.id == TeamMember.user_id).where(
                TeamMember.team_id.in_(list(members))))).all():
            members[team_id].append({"user_id": str(user.id), "email": user.email,
                                     "full_name": user.full_name})
    return [{
        "id": str(t.id), "name": t.name, "description": t.description,
        "members": sorted(members[t.id], key=lambda m: (m["full_name"] or m["email"]).lower()),
    } for t in teams]


async def _team(session: AsyncSession, ctx: RequestContext, team_id: uuid.UUID) -> Team:
    team = await session.scalar(select(Team).where(
        Team.id == team_id, Team.workspace_id == ctx.workspace_id))
    if team is None:
        raise NotFoundError("No such team in this workspace.", code="TEAM_NOT_IN_WORKSPACE")
    return team


async def _unique(session: AsyncSession, model, workspace_id: uuid.UUID, name: str,
                  exclude: uuid.UUID | None = None) -> None:
    clash = await session.scalar(select(model.id).where(
        model.workspace_id == workspace_id, model.name == name,
        *([model.id != exclude] if exclude else [])))
    if clash is not None:
        from app.core.errors import ConflictError

        raise ConflictError("That name is already used in this workspace.", code="NAME_TAKEN")


async def create_team(session: AsyncSession, ctx: RequestContext, name: str,
                      description: str | None) -> Team:
    require_admin(ctx)
    name = _clean_name(name)
    await _unique(session, Team, ctx.workspace_id, name)
    team = Team(workspace_id=ctx.workspace_id, name=name, description=description,
                created_by=ctx.user_id)
    session.add(team)
    await session.flush()
    await audit.record(session, ctx, "team.created", resource_type="TEAM", resource_id=team.id,
                       resource_name=team.name, after={"name": name})
    return team


async def update_team(session: AsyncSession, ctx: RequestContext, team_id: uuid.UUID, *,
                      name: str | None, description: str | None) -> Team:
    require_admin(ctx)
    team = await _team(session, ctx, team_id)
    before = {"name": team.name, "description": team.description}
    if name is not None:
        team.name = _clean_name(name)
        await _unique(session, Team, ctx.workspace_id, team.name, exclude=team.id)
    if description is not None:
        team.description = description
    await audit.record(session, ctx, "team.updated", resource_type="TEAM", resource_id=team.id,
                       resource_name=team.name, before=before,
                       after={"name": team.name, "description": team.description})
    return team


async def delete_team(session: AsyncSession, ctx: RequestContext, team_id: uuid.UUID) -> None:
    """Deleting a team takes every grant made to it: its members keep only
    what reaches them some other way."""
    require_admin(ctx)
    team = await _team(session, ctx, team_id)
    await session.execute(delete(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.principal_type == "team", ResourceGrant.principal_id == team.id))
    await audit.record(session, ctx, "team.deleted", resource_type="TEAM", resource_id=team.id,
                       resource_name=team.name, before={"name": team.name})
    await session.delete(team)


async def set_team_members(session: AsyncSession, ctx: RequestContext, team_id: uuid.UUID,
                           user_ids: list[uuid.UUID]) -> None:
    """Replace a team's members. Only people with a seat here may join."""
    require_admin(ctx)
    team = await _team(session, ctx, team_id)
    wanted = set(user_ids)
    seated = set((await session.scalars(select(Membership.user_id).where(
        Membership.workspace_id == ctx.workspace_id, Membership.user_id.in_(wanted)))).all())
    if wanted - seated:
        raise ValidationError("Every member of a team must have a seat in this workspace.",
                              code="GRANTEE_NOT_MEMBER",
                              details={"user_ids": sorted(str(u) for u in wanted - seated)})
    current = set((await session.scalars(select(TeamMember.user_id).where(
        TeamMember.team_id == team.id))).all())
    if current - wanted:
        await session.execute(delete(TeamMember).where(
            TeamMember.team_id == team.id, TeamMember.user_id.in_(current - wanted)))
    for user_id in wanted - current:
        session.add(TeamMember(team_id=team.id, user_id=user_id, workspace_id=ctx.workspace_id))
    await audit.record(session, ctx, "team.members.changed", resource_type="TEAM",
                       resource_id=team.id, resource_name=team.name,
                       before={"user_ids": sorted(str(u) for u in current)},
                       after={"user_ids": sorted(str(u) for u in wanted)})


# ── projects ─────────────────────────────────────────────────────────────────

async def list_projects(session: AsyncSession, ctx: RequestContext) -> list[dict]:
    """Every project, for an administrator; otherwise the projects the caller
    can see a row of or holds a grant on -- a project's name says nothing a
    person could not already learn from the rows filed in it."""
    projects = (await session.scalars(select(Project).where(
        Project.workspace_id == ctx.workspace_id).order_by(Project.name))).all()
    counts: dict[uuid.UUID, dict[str, int]] = {p.id: {} for p in projects}
    reachable: set[uuid.UUID] = set()
    for kind in KINDS.values():
        model = kind.model
        rows = (await session.execute(select(model.project_id, model.id).where(
            model.workspace_id == ctx.workspace_id, model.project_id.is_not(None),
            model.deleted_at.is_(None), visible(ctx, kind)))).all()
        for project_id, _ in rows:
            if project_id in counts:
                counts[project_id][kind.type] = counts[project_id].get(kind.type, 0) + 1
                reachable.add(project_id)
    if not ctx.is_workspace_admin and ctx.user_id is not None:
        reachable |= set((await session.scalars(select(ResourceGrant.resource_id).where(
            ResourceGrant.workspace_id == ctx.workspace_id, ResourceGrant.resource_type == PROJECT,
            _held_by(ctx.workspace_id, ctx.user_id), _live(utcnow())))).all())
    return [{
        "id": str(p.id), "name": p.name, "description": p.description,
        "counts": counts[p.id],
    } for p in projects if ctx.is_workspace_admin or p.id in reachable]


async def _project(session: AsyncSession, ctx: RequestContext, project_id: uuid.UUID) -> Project:
    return await load(session, ctx, PROJECT_KIND, project_id)


async def create_project(session: AsyncSession, ctx: RequestContext, name: str,
                         description: str | None) -> Project:
    require_admin(ctx)
    name = _clean_name(name)
    await _unique(session, Project, ctx.workspace_id, name)
    project = Project(workspace_id=ctx.workspace_id, name=name, description=description,
                      created_by=ctx.user_id)
    session.add(project)
    await session.flush()
    await audit.record(session, ctx, "project.created", resource_type=PROJECT,
                       resource_id=project.id, resource_name=project.name, after={"name": name})
    return project


async def update_project(session: AsyncSession, ctx: RequestContext, project_id: uuid.UUID, *,
                         name: str | None, description: str | None) -> Project:
    require_admin(ctx)
    project = await _project(session, ctx, project_id)
    before = {"name": project.name, "description": project.description}
    if name is not None:
        project.name = _clean_name(name)
        await _unique(session, Project, ctx.workspace_id, project.name, exclude=project.id)
    if description is not None:
        project.description = description
    await audit.record(session, ctx, "project.updated", resource_type=PROJECT,
                       resource_id=project.id, resource_name=project.name, before=before,
                       after={"name": project.name, "description": project.description})
    return project


async def delete_project(session: AsyncSession, ctx: RequestContext, project_id: uuid.UUID) -> None:
    """Deleting a project takes its grants; its rows stay, restricted and
    unfiled, reachable through their own grants and by administrators."""
    require_admin(ctx)
    project = await _project(session, ctx, project_id)
    await session.execute(delete(ResourceGrant).where(
        ResourceGrant.workspace_id == ctx.workspace_id,
        ResourceGrant.resource_type == PROJECT, ResourceGrant.resource_id == project.id))
    for kind in KINDS.values():
        await session.execute(update(kind.model).where(
            kind.model.workspace_id == ctx.workspace_id,
            kind.model.project_id == project.id).values(project_id=None))
    await audit.record(session, ctx, "project.deleted", resource_type=PROJECT,
                       resource_id=project.id, resource_name=project.name,
                       before={"name": project.name})
    await session.delete(project)
