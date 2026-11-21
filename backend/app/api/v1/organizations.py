"""The organisation: its members, and the workspaces it owns.

Scoped to `ctx.organization_id`, which comes from the workspace the session is
using -- never from the request body. That is the same tenant-isolation rule the
rest of the API follows, one level up: an organisation admin administers their
own organisation, and there is no request shape that reaches another one.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Response
from sqlalchemy import func, or_, select

from app.api.deps import CtxDep, SessionDep
from app.core.errors import ForbiddenError, ResourceInUseError, ValidationError
from app.core.permissions import (
    Action, Module, ValidationErrorLike, catalogue, full_workspace, materialise_org,
    org_actions_from, parse_org_actions, serialise, workspace_actions,
)
from app.core.security import hash_password, password_problems
from app.models.enums import PipelineStatus, ResourceStatus, RunStatus, WorkspaceStatus
from app.models.integration import Destination, Pipeline, Source
from app.models.run import PipelineRun
from app.models.identity import Membership, Organization, OrganizationMembership, User, Workspace
from app.transforms.models import TransformProject
from app.schemas.domain import (
    MemberInvite, MemberRoleUpdate, MemberView,
    AccessChange, AccessChangeReport, CopyAccessRequest, OrgPersonCreate,
    OrganizationOverview, OrganizationPeople, PersonAcrossWorkspaces,
    WorkspaceHealth, WorkspaceSeat,
    OrganizationSummary, OrganizationUpdate, OrgMemberInvite, OrgMemberRoleUpdate, OrgMemberView,
    WorkspaceCreate, WorkspaceSummary,
)
from app.services import audit, members as member_service, resource_access

router = APIRouter(tags=["organization"])


def _org_id(ctx) -> uuid.UUID:
    if ctx.organization_id is None:
        raise ForbiddenError(
            "This session is not attached to an organization.",
            code="SESSION_WITHOUT_ORG",
        )
    return ctx.organization_id


def _org_actions(actions, legacy_role: str | None = None) -> list[str]:
    """What an organisation grant should store: the explicit list if sent,
    else the actions an old organisation role name meant (a template)."""
    if actions is not None:
        try:
            return parse_org_actions(actions)
        except ValidationErrorLike as exc:
            raise ValidationError(exc.message, code=exc.code) from None
    if legacy_role:
        try:
            return materialise_org(legacy_role.upper())
        except ValueError as exc:
            raise ValidationError(
                f"'{legacy_role}' is not an organization template.",
                code="ORG_ROLE_INVALID", details={"role": legacy_role},
            ) from exc
    return ["view"]


def _assert_may_grant_org(ctx, target_user_id, before: list[str], after: list[str]) -> None:
    """No self-grant; nothing beyond what the granter holds; and only a holder
    of `delete` may give or take `delete` -- the line between running the
    organisation and owning it."""
    if ctx.user_id is not None and str(target_user_id) == str(ctx.user_id):
        raise ForbiddenError("You cannot change your own organization access.",
                             code="SELF_GRANT")
    mine = ctx.org_actions
    added = org_actions_from(after) - org_actions_from(before)
    over = sorted(a.value for a in added if a not in mine)
    if over:
        raise ForbiddenError("You cannot grant organization actions you do not hold.",
                             code="GRANT_EXCEEDS_OWN", details={"actions": over})
    touched = org_actions_from(after) ^ org_actions_from(before)
    if Action.DELETE in touched and Action.DELETE not in mine:
        raise ForbiddenError("Only someone holding delete on the organization can "
                             "grant or revoke it.", code="ORG_DELETE_RESTRICTED")


async def _assert_org_keeps_admin(
    session, organization_id, membership_id: uuid.UUID, prospective: list[str] | None,
) -> None:
    """Somebody must keep `admin` and `access_all_workspaces`.

    Losing the last of them is not recoverable from inside the product: nobody
    could admit a member, create access, or reach a new workspace. The platform
    administrator account is the audited break-glass path, and is not counted.
    """
    rows = (await session.scalars(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id)
    )).all()
    for row in rows:
        held = prospective if row.id == membership_id else row.actions
        if prospective is None and row.id == membership_id:
            continue
        actions = org_actions_from(held)
        if {Action.ADMIN, Action.ACCESS_ALL_WORKSPACES} <= actions:
            return
    raise ValidationError(
        "An organization has to keep at least one person who can administer it "
        "and reach every workspace. Grant that to somebody else first.",
        code="LAST_ORG_ADMIN",
    )


@router.get("/organization", response_model=OrganizationSummary)
async def get_organization(session: SessionDep, ctx: CtxDep) -> OrganizationSummary:
    ctx.require_org(Action.VIEW)
    organization = await session.get(Organization, _org_id(ctx))
    if organization is None:
        raise ValidationError("No such organization.", code="ORG_NOT_FOUND")
    count = await session.scalar(
        select(func.count()).select_from(Workspace)
        .where(Workspace.organization_id == organization.id)
    )
    return OrganizationSummary(
        id=organization.id, name=organization.name, slug=organization.slug,
        role=None, actions=sorted(a.value for a in ctx.org_actions),
        status=organization.status.value, workspace_count=count or 0,
    )


@router.patch("/organization", response_model=OrganizationSummary)
async def update_organization(
    payload: OrganizationUpdate, session: SessionDep, ctx: CtxDep
) -> OrganizationSummary:
    ctx.require_org(Action.EDIT)
    organization = await session.get(Organization, _org_id(ctx))
    if organization is None:
        raise ValidationError("No such organization.", code="ORG_NOT_FOUND")
    before = organization.name
    organization.name = payload.name.strip()
    await audit.record(session, ctx, "organization.renamed", resource_type="ORGANIZATION",
                       resource_id=organization.id, resource_name=organization.name,
                       before={"name": before}, after={"name": organization.name})
    await session.commit()
    return OrganizationSummary(
        id=organization.id, name=organization.name, slug=organization.slug,
        role=None, actions=sorted(a.value for a in ctx.org_actions),
        status=organization.status.value,
    )


#: A run in one of these states is the pipeline's problem, not a transient.
_BAD_RUN = (RunStatus.FAILED, RunStatus.FAILED_TO_START, RunStatus.TIMED_OUT)
_LIVE_RUN = (RunStatus.QUEUED, RunStatus.STARTING, RunStatus.RUNNING)


@router.get("/organization/permission-catalog")
async def org_permission_catalog(session: SessionDep, ctx: CtxDep) -> dict:
    """Modules, actions and presets, for the console's permission editor.

    The workspace-scoped copy of this answers for whichever workspace the
    session happens to be in, which is the wrong question here: the console
    edits permissions in workspaces the caller may not be standing in. The
    catalogue itself does not vary -- it is the product's vocabulary -- so this
    is the same document behind a gate that fits the caller.
    """
    if not await _administrable(session, ctx):
        raise ForbiddenError(
            "You do not manage members in any workspace.",
            code="NO_MEMBER_ADMIN",
        )
    return catalogue()


async def _hidden_pipelines_across(session, ctx, workspace_ids) -> set[uuid.UUID]:
    """Restricted pipelines, across these workspaces, the caller may not see.

    Visible when the caller reaches every workspace, administers members in
    that workspace, or holds a live grant with `view` on it.
    """
    from app.core.db import utcnow
    from app.models.access import ResourceGrant

    if not workspace_ids or ctx.can_org(Action.ACCESS_ALL_WORKSPACES):
        return set()
    seats = await _my_memberships(session, ctx)
    admin_ws = {ws for ws, m in seats.items()
                if Action.EDIT in workspace_actions(m.permissions).get(Module.MEMBERS, set())}
    granted = select(ResourceGrant.resource_id).where(
        ResourceGrant.resource_type == "PIPELINE",
        ResourceGrant.principal_type == "user",
        ResourceGrant.principal_id == ctx.user_id,
        ResourceGrant.actions.contains(["view"]),
        or_(ResourceGrant.expires_at.is_(None), ResourceGrant.expires_at > utcnow()),
    )
    rows = await session.scalars(select(Pipeline.id).where(
        Pipeline.workspace_id.in_([w for w in workspace_ids if w not in admin_ws]),
        Pipeline.access_mode == "restricted",
        ~Pipeline.id.in_(granted),
    ))
    return set(rows.all())


@router.get("/organization/overview", response_model=OrganizationOverview)
async def organization_overview(session: SessionDep, ctx: CtxDep) -> OrganizationOverview:
    """Which workspace needs somebody today.

    A workspace is a wall: nothing inside one is visible from another, which is
    the tenancy guarantee and also the reason an administrator of eight of them
    had no way to learn that one was failing without opening all eight. This is
    the one place that looks across, and it is gated on administering the
    organisation rather than on any workspace permission.
    """
    organization_id = _org_id(ctx)
    workspaces = await _reachable_workspaces(session, ctx)
    ids = [w.id for w in workspaces]
    if not ids:
        return OrganizationOverview()

    # Grouped aggregates rather than a handful of queries per workspace: this
    # page exists because opening eight workspaces was the old way to answer
    # it, and doing eight round trips server-side would be the same mistake
    # indoors.
    seats = dict((await session.execute(
        select(Membership.workspace_id, func.count())
        .where(Membership.workspace_id.in_(ids))
        .group_by(Membership.workspace_id)
    )).all())

    live_pipeline = Pipeline.status.notin_(
        (PipelineStatus.DELETED, PipelineStatus.DELETE_PENDING)
    )
    # Restricted pipelines the caller may not see contribute to no count.
    hidden = await _hidden_pipelines_across(session, ctx, ids)
    pipelines = dict((await session.execute(
        select(Pipeline.workspace_id, func.count())
        .where(Pipeline.workspace_id.in_(ids), live_pipeline,
               resource_access.excluding(Pipeline.id, hidden))
        .group_by(Pipeline.workspace_id)
    )).all())

    # The latest run per pipeline, then counted by outcome. A pipeline that
    # failed last night and succeeded this morning is not failing.
    latest = (
        select(
            PipelineRun.pipeline_id,
            func.max(PipelineRun.created_at).label("at"),
        )
        .where(PipelineRun.workspace_id.in_(ids),
               resource_access.excluding(PipelineRun.pipeline_id, hidden))
        .group_by(PipelineRun.pipeline_id)
        .subquery()
    )
    newest = (
        select(PipelineRun.workspace_id, PipelineRun.status)
        .join(
            latest,
            (PipelineRun.pipeline_id == latest.c.pipeline_id)
            & (PipelineRun.created_at == latest.c.at),
        )
        .subquery()
    )
    failing: dict = {}
    running: dict = {}
    for workspace_id, status, count in (await session.execute(
        select(newest.c.workspace_id, newest.c.status, func.count())
        .group_by(newest.c.workspace_id, newest.c.status)
    )).all():
        if status in _BAD_RUN:
            failing[workspace_id] = failing.get(workspace_id, 0) + count
        elif status in _LIVE_RUN:
            running[workspace_id] = running.get(workspace_id, 0) + count

    last_run = dict((await session.execute(
        select(PipelineRun.workspace_id, func.max(PipelineRun.created_at))
        .where(PipelineRun.workspace_id.in_(ids),
               resource_access.excluding(PipelineRun.pipeline_id, hidden))
        .group_by(PipelineRun.workspace_id)
    )).all())

    mine = await _my_memberships(session, ctx)
    administers_org = ctx.can_org(Action.ADMIN)
    reaches_all = ctx.can_org(Action.ACCESS_ALL_WORKSPACES)
    people = await session.scalar(
        select(func.count()).select_from(OrganizationMembership)
        .where(OrganizationMembership.organization_id == organization_id)
    ) if administers_org else 0

    def may_see_pipelines(workspace_id: uuid.UUID) -> bool:
        """Counts are the workspace's data, not the organisation's.

        Somebody with no `pipelines` grant inside a workspace must not learn
        how many it has by reading the home page -- the home page is new, and a
        new page is not a reason for a permission to stop applying.
        """
        if reaches_all:
            return True
        membership = mine.get(workspace_id)
        if membership is None:
            return False
        perms = workspace_actions(membership.permissions)
        return Action.VIEW in perms.get(Module.PIPELINES, set())

    def may_see_members(workspace_id: uuid.UUID) -> bool:
        if reaches_all:
            return True
        membership = mine.get(workspace_id)
        if membership is None:
            return False
        perms = workspace_actions(membership.permissions)
        return Action.VIEW in perms.get(Module.MEMBERS, set())

    rows = [
        WorkspaceHealth(
            id=w.id, name=w.name, slug=w.slug, status=w.status.value,
            member_count=seats.get(w.id, 0) if may_see_members(w.id) else None,
            pipeline_count=pipelines.get(w.id, 0) if may_see_pipelines(w.id) else None,
            failing_count=failing.get(w.id, 0) if may_see_pipelines(w.id) else None,
            running_count=running.get(w.id, 0) if may_see_pipelines(w.id) else None,
            last_run_at=last_run.get(w.id) if may_see_pipelines(w.id) else None,
            via_organization=w.id not in mine,
        )
        for w in workspaces
    ]
    return OrganizationOverview(
        workspaces=rows,
        total_workspaces=len(rows),
        total_pipelines=sum(r.pipeline_count or 0 for r in rows),
        total_failing=sum(r.failing_count or 0 for r in rows),
        total_people=people or 0,
        administers_organization=administers_org,
        administers_members=bool(await _administrable(session, ctx)),
    )


@router.get("/organization/people", response_model=OrganizationPeople)
async def organization_people(session: SessionDep, ctx: CtxDep) -> OrganizationPeople:
    """Everybody, and everywhere they can reach.

    A workspace's member list answers "who is in here"; the organisation's
    answers "who is in the organisation". Neither answers "where can this
    person go", which is the question asked when somebody changes team or
    leaves -- and answering it meant opening every workspace in turn.

    Includes people who hold a workspace seat without an organisation row. They
    exist and they can sign in, and leaving them off a page called People would
    make it a list that quietly disagrees with who has access.
    """
    organization_id = _org_id(ctx)
    administrable = await _administrable(session, ctx)
    if not administrable:
        raise ForbiddenError(
            "You do not manage members in any workspace.",
            code="NO_MEMBER_ADMIN",
        )
    workspaces = [w for w in await _org_workspaces(session, ctx) if w.id in administrable]
    ids = [w.id for w in workspaces]
    administers_org = ctx.can_org(Action.ADMIN)

    org_rows = {
        m.user_id: m
        for m in (await session.scalars(
            select(OrganizationMembership)
            .where(OrganizationMembership.organization_id == organization_id)
        )).all()
    } if administers_org else {}
    memberships = list((await session.scalars(
        select(Membership).where(Membership.workspace_id.in_(ids))
    )).all()) if ids else []

    user_ids = set(org_rows) | {m.user_id for m in memberships}
    users = {
        u.id: u
        for u in (await session.scalars(
            select(User).where(User.id.in_(user_ids))
        )).all()
    } if user_ids else {}

    seats: dict = {}
    for membership in memberships:
        seats.setdefault(membership.user_id, []).append(
            _seat(membership)
        )

    people = [
        PersonAcrossWorkspaces(
            user_id=user.id, email=user.email, full_name=user.full_name,
            is_active=user.is_active, auth_provider=user.auth_provider,
            org_actions=list(org_rows[user.id].actions or []) if user.id in org_rows else None,
            org_membership_id=org_rows[user.id].id if user.id in org_rows else None,
            seats=seats.get(user.id, []),
        )
        for user in users.values()
    ]
    people.sort(key=lambda person: (person.full_name or person.email).lower())

    return OrganizationPeople(
        people=people,
        administers_organization=administers_org,
        workspaces=[
            WorkspaceSummary(
                id=w.id, name=w.name, slug=w.slug, timezone=w.timezone,
                status=w.status.value,
            )
            for w in workspaces
        ],
    )


def _seat(membership: Membership) -> WorkspaceSeat:
    return WorkspaceSeat(
        workspace_id=membership.workspace_id,
        membership_id=membership.id,
        role=membership.role.value if membership.role else None,
        permissions=serialise(workspace_actions(membership.permissions)),
        customised=False,
    )


async def _org_workspaces(session, ctx) -> list[Workspace]:
    return list((await session.scalars(
        select(Workspace).where(Workspace.organization_id == _org_id(ctx))
        .order_by(Workspace.name)
    )).all())


async def _my_memberships(session, ctx) -> dict[uuid.UUID, Membership]:
    return {
        m.workspace_id: m
        for m in (await session.scalars(
            select(Membership).where(Membership.user_id == ctx.user_id)
        )).all()
    }


async def _reachable_workspaces(session, ctx) -> list[Workspace]:
    """The workspaces this caller can open, in the organisation's order.

    The console is everybody's home now, so this is the list behind it: an
    organisation administrator holds all of them, and everybody else holds the
    ones they were given a seat in. Same page, different contents -- which is
    how Databricks and Airbyte both scope an account console, rather than
    having a separate screen per kind of administrator.
    """
    workspaces = await _org_workspaces(session, ctx)
    if ctx.can_org(Action.ACCESS_ALL_WORKSPACES):
        return workspaces
    mine = await _my_memberships(session, ctx)
    return [w for w in workspaces if w.id in mine]


async def _administrable(
    session, ctx, action: Action = Action.VIEW,
) -> dict[uuid.UUID, Workspace]:
    """Workspaces whose *members* this caller may see, or change.

    Not the same question as "which can I open". A workspace Analyst reaches
    their workspace and holds nothing on `members` there, so the People page
    must be empty for them rather than showing a workspace they cannot
    administer -- and a workspace Owner who is not an organisation admin must
    see exactly their own.
    """
    workspaces = await _org_workspaces(session, ctx)
    if ctx.can_org(Action.ACCESS_ALL_WORKSPACES):
        return {w.id: w for w in workspaces}

    mine = await _my_memberships(session, ctx)
    out: dict[uuid.UUID, Workspace] = {}
    for workspace in workspaces:
        membership = mine.get(workspace.id)
        if membership is None:
            continue
        perms = workspace_actions(membership.permissions)
        if action in perms.get(Module.MEMBERS, set()):
            out[workspace.id] = workspace
    return out


async def _require_member_admin(
    session, ctx, workspace_id: uuid.UUID, action: Action,
) -> Workspace:
    """Gate for the seat endpoints, now that they are not organisation-only.

    A workspace Owner administering their own workspace comes through here with
    the same authority an organisation admin has over all of them. The refusal
    is a 404-shaped one for a workspace outside the organisation, because
    confirming it exists would make this a probe for other tenants.
    """
    allowed = await _administrable(session, ctx, action)
    workspace = allowed.get(workspace_id)
    if workspace is None:
        # Distinguish "not yours to administer" from "does not exist here" only
        # as far as the caller's own organisation.
        in_org = await session.scalar(
            select(Workspace).where(
                Workspace.id == workspace_id,
                Workspace.organization_id == _org_id(ctx),
            )
        )
        if in_org is None:
            raise ValidationError("No such workspace.", code="WORKSPACE_NOT_FOUND")
        raise ForbiddenError(
            "You do not manage members in that workspace.",
            code="WORKSPACE_MEMBERS_DENIED",
        )
    return workspace


async def _seats_of(session, user_id: uuid.UUID, workspace_ids) -> dict:
    if not workspace_ids:
        return {}
    return {
        m.workspace_id: m
        for m in (await session.scalars(
            select(Membership).where(
                Membership.user_id == user_id,
                Membership.workspace_id.in_(workspace_ids),
            )
        )).all()
    }


@router.post("/organization/people", response_model=PersonAcrossWorkspaces, status_code=201)
async def add_person(
    payload: OrgPersonCreate, session: SessionDep, ctx: CtxDep
) -> PersonAcrossWorkspaces:
    """Somebody joins, and lands everywhere they need to, in one call.

    Onboarding is one decision -- "Minh is on the marketing team, he needs
    these three workspaces" -- and it used to be spelled as one invitation per
    workspace, from inside each workspace in turn. Three screens is how the
    third one gets forgotten.
    """
    ctx.require_org(Action.ADMIN)
    workspaces = {w.id: w for w in await _org_workspaces(session, ctx)}

    wanted: dict[uuid.UUID, dict] = {}
    if payload.like_user_id is not None:
        # "Same as An" -- copy An's stored actions rather than asking somebody
        # to transcribe them.
        for workspace_id, membership in (
            await _seats_of(session, payload.like_user_id, list(workspaces))
        ).items():
            wanted[workspace_id] = member_service.complete_map(membership.permissions)
    for seat in payload.seats:
        if seat.workspace_id not in workspaces:
            raise ValidationError("No such workspace.", code="WORKSPACE_NOT_FOUND")
        wanted[seat.workspace_id] = member_service.seat_map(seat.role, seat.permissions)

    org_actions = _org_actions(payload.org_actions, payload.org_role)
    user = await member_service.ensure_user(
        session, email=payload.email, full_name=payload.full_name,
        password=payload.password,
    )

    existing_org = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == _org_id(ctx),
            OrganizationMembership.user_id == user.id,
        )
    )
    if existing_org is None:
        _assert_may_grant_org(ctx, user.id, [], org_actions)
        session.add(OrganizationMembership(
            organization_id=_org_id(ctx), user_id=user.id, role=None, actions=org_actions,
        ))
    for workspace_id, permissions in wanted.items():
        await member_service.grant_seat(session, ctx, workspace_id, user, permissions)

    await audit.record(
        session, ctx, "org.person.added", resource_type="USER",
        resource_id=user.id, resource_name=user.email,
        after={"org_actions": org_actions,
               "workspaces": [workspaces[i].name for i in wanted]},
    )
    await session.commit()
    return await _person_view(session, ctx, user.id)


@router.get("/organization/people/{user_id}", response_model=PersonAcrossWorkspaces)
async def person_detail(
    user_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> PersonAcrossWorkspaces:
    """One person, through the caller's own window.

    A workspace administrator reaches this page from the grid and must see it,
    but only the seats they administer -- showing somebody's access to a
    workspace the reader has no authority over would leak the shape of the
    organisation to a workspace-level role.
    """
    if not await _administrable(session, ctx):
        raise ForbiddenError(
            "You do not manage members in any workspace.",
            code="NO_MEMBER_ADMIN",
        )
    return await _person_view(session, ctx, user_id)


@router.get("/organization/people/{user_id}/resource-grants")
async def person_resource_grants(
    user_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> list[dict]:
    """Every per-resource grant one person holds, in the workspaces whose
    members the caller administers -- the "Resource" column of the person page."""
    from app.services import resource_access

    # `edit`: these rows name restricted resources, which only a workspace
    # administrator (members: edit) may see.
    administrable = await _administrable(session, ctx, Action.EDIT)
    if not administrable:
        raise ForbiddenError("You do not manage members in any workspace.",
                             code="NO_MEMBER_ADMIN")
    out: list[dict] = []
    for workspace in administrable.values():
        for grant in await resource_access.grants_of_user(session, ctx, workspace.id, user_id):
            out.append({**grant, "workspace_id": str(workspace.id),
                        "workspace_name": workspace.name})
    return out


@router.post(
    "/organization/people/{user_id}/copy-access", response_model=AccessChangeReport,
)
async def copy_access(
    user_id: uuid.UUID, payload: CopyAccessRequest, session: SessionDep, ctx: CtxDep
) -> AccessChangeReport:
    """Make one person's access match another's.

    The sentence an administrator says out loud is "give Minh what An has". It
    was previously eight dropdowns and a memory of what An had.
    """
    ctx.require_org(Action.ADMIN)
    if payload.from_user_id == user_id:
        raise ValidationError(
            "That is the same person.", code="COPY_FROM_SELF",
        )
    workspaces = {w.id: w for w in await _org_workspaces(session, ctx)}
    target = await session.get(User, user_id)
    if target is None:
        raise ValidationError("No such person.", code="PERSON_NOT_FOUND")

    source_seats = await _seats_of(session, payload.from_user_id, list(workspaces))
    target_seats = await _seats_of(session, user_id, list(workspaces))
    changes: list[AccessChange] = []

    for workspace_id, source in source_seats.items():
        current = target_seats.get(workspace_id)
        wanted = member_service.complete_map(source.permissions)
        if current is None:
            await member_service.grant_seat(session, ctx, workspace_id, target, wanted)
            changes.append(AccessChange(
                workspace_id=workspace_id, workspace_name=workspaces[workspace_id].name,
                action="granted",
            ))
        elif member_service.complete_map(current.permissions) != wanted:
            await member_service.update(
                session, ctx, workspace_id, current, MemberRoleUpdate(permissions=wanted))
            changes.append(AccessChange(
                workspace_id=workspace_id, workspace_name=workspaces[workspace_id].name,
                action="changed",
            ))

    if payload.mode == "match":
        for workspace_id, membership in target_seats.items():
            if workspace_id in source_seats:
                continue
            await member_service.remove(session, ctx, workspace_id, membership)
            changes.append(AccessChange(
                workspace_id=workspace_id, workspace_name=workspaces[workspace_id].name,
                action="removed",
            ))

    await audit.record(
        session, ctx, "org.person.access_copied", resource_type="USER",
        resource_id=target.id, resource_name=target.email,
        after={"from": str(payload.from_user_id), "mode": payload.mode,
               "changes": [c.model_dump(mode="json") for c in changes]},
    )
    await session.commit()
    return AccessChangeReport(changes=changes)


@router.delete("/organization/people/{user_id}", response_model=AccessChangeReport)
async def offboard_person(
    user_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> AccessChangeReport:
    """Somebody leaves: every seat, and the organisation row, in one action.

    Doing it seat by seat is how one gets missed, and a missed seat is an
    account that still opens a warehouse after its owner has left. The report
    says what actually went, because "removed" and "removed from the two places
    I remembered" look identical otherwise.
    """
    ctx.require_org(Action.ADMIN)
    if str(user_id) == str(ctx.user_id):
        raise ValidationError(
            "You cannot remove your own access.", code="CANNOT_REMOVE_SELF",
        )
    target = await session.get(User, user_id)
    if target is None:
        raise ValidationError("No such person.", code="PERSON_NOT_FOUND")

    workspaces = {w.id: w for w in await _org_workspaces(session, ctx)}
    seats = await _seats_of(session, user_id, list(workspaces))
    changes: list[AccessChange] = []
    for workspace_id, membership in seats.items():
        await member_service.remove(session, ctx, workspace_id, membership)
        changes.append(AccessChange(
            workspace_id=workspace_id, workspace_name=workspaces[workspace_id].name,
            action="removed",
        ))

    org_membership = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == _org_id(ctx),
            OrganizationMembership.user_id == user_id,
        )
    )
    if org_membership is not None:
        _assert_may_grant_org(ctx, user_id, list(org_membership.actions or []), [])
        await _assert_org_keeps_admin(session, _org_id(ctx), org_membership.id, None)
        await session.delete(org_membership)

    # Only when this was their last organisation. An account that still belongs
    # somewhere else must keep working -- disabling it here would reach outside
    # the tenant this call is scoped to.
    elsewhere = await session.scalar(
        select(func.count()).select_from(OrganizationMembership).where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id != _org_id(ctx),
        )
    )
    deactivated = False
    if not elsewhere:
        target.is_active = False
        # Sessions already open stop authenticating, which is the half of
        # "removed" that a row deletion alone does not deliver.
        target.session_version = (target.session_version or 0) + 1
        deactivated = True

    await audit.record(
        session, ctx, "org.person.offboarded", resource_type="USER",
        resource_id=target.id, resource_name=target.email,
        after={"removed_from": [c.workspace_name for c in changes],
               "account_deactivated": deactivated},
    )
    await session.commit()
    return AccessChangeReport(changes=changes, account_deactivated=deactivated)


async def _person_view(session, ctx, user_id: uuid.UUID) -> PersonAcrossWorkspaces:
    user = await session.get(User, user_id)
    if user is None:
        raise ValidationError("No such person.", code="PERSON_NOT_FOUND")
    administrable = await _administrable(session, ctx)
    seats = await _seats_of(session, user_id, list(administrable))
    org_membership = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == _org_id(ctx),
            OrganizationMembership.user_id == user_id,
        )
    )
    return PersonAcrossWorkspaces(
        user_id=user.id, email=user.email, full_name=user.full_name,
        is_active=user.is_active, auth_provider=user.auth_provider,
        org_actions=list(org_membership.actions or []) if org_membership else None,
        org_membership_id=org_membership.id if org_membership else None,
        seats=[_seat(membership) for membership in seats.values()],
    )


@router.get("/organization/workspaces", response_model=list[WorkspaceSummary])
async def list_workspaces(session: SessionDep, ctx: CtxDep) -> list[WorkspaceSummary]:
    """Every workspace the organisation holds.

    Not the same list as `/auth/me`.`workspaces`, which is what the caller may
    open. An ORG_MEMBER sees the organisation has six workspaces here and can
    open the two they were added to -- that difference is the point.
    """
    ctx.require_org(Action.VIEW)
    workspaces = (await session.scalars(
        select(Workspace).where(Workspace.organization_id == _org_id(ctx))
        .order_by(Workspace.name)
    )).all()
    mine = {
        m.workspace_id: m
        for m in (await session.scalars(
            select(Membership).where(Membership.user_id == ctx.user_id)
        )).all()
    }
    reaches_all = ctx.can_org(Action.ACCESS_ALL_WORKSPACES)
    # One query for every workspace rather than one per row: the number is the
    # first thing somebody looks at on this screen, and fetching it per row is
    # how a list of eight workspaces becomes nine round trips.
    counts = dict((await session.execute(
        select(Membership.workspace_id, func.count())
        .where(Membership.workspace_id.in_([w.id for w in workspaces]))
        .group_by(Membership.workspace_id)
    )).all()) if workspaces else {}
    return [
        WorkspaceSummary(
            id=w.id, name=w.name, slug=w.slug,
            role=None,
            timezone=w.timezone, status=w.status.value,
            member_count=counts.get(w.id, 0),
            via_organization=reaches_all and w.id not in mine,
        )
        for w in workspaces
    ]


@router.post("/organization/workspaces", response_model=WorkspaceSummary, status_code=201)
async def create_workspace(
    payload: WorkspaceCreate, session: SessionDep, ctx: CtxDep
) -> WorkspaceSummary:
    ctx.require_org(Action.CREATE)
    slug = payload.slug.strip().lower()
    clash = await session.scalar(select(Workspace).where(Workspace.slug == slug))
    if clash is not None:
        raise ValidationError(
            f"The slug '{slug}' is already in use.",
            code="ORG_SLUG_TAKEN", details={"slug": slug},
        )

    workspace = Workspace(
        organization_id=_org_id(ctx), name=payload.name.strip(), slug=slug,
        timezone=payload.timezone, status=WorkspaceStatus.ACTIVE,
    )
    session.add(workspace)
    await session.flush()

    # The creator gets an explicit membership as well as their organisation
    # grant. Without it, handing the organisation to somebody else later would
    # silently take this workspace away from the person who built it.
    session.add(Membership(workspace_id=workspace.id, user_id=ctx.user_id, role=None,
                           permissions=serialise(full_workspace())))
    await audit.record(session, ctx, "workspace.created", resource_type="WORKSPACE",
                       resource_id=workspace.id, resource_name=workspace.name,
                       after={"slug": slug})
    await session.commit()
    return WorkspaceSummary(
        id=workspace.id, name=workspace.name, slug=workspace.slug,
        role=None, timezone=workspace.timezone, status=workspace.status.value,
    )


async def _blocking_contents(session, workspace_id: uuid.UUID) -> list[dict]:
    """What still lives in this workspace and owns state outside the database.

    Every table cascades on `workspaces.id`, so deleting the row would take
    sources, destinations, pipelines and dbt projects with it -- silently, and
    without the teardown each of them needs. An Airbyte connection nobody
    deleted keeps running against a customer's warehouse, and a secret nobody
    revoked stays in the credential store with nothing left pointing at it.

    So the workspace refuses while any of them remain, and names them. Deleting
    a source already tears down its engine resource and its secret; this simply
    insists that path is used rather than bypassed. It is the same contract a
    source uses when a pipeline still depends on it, and the FE already renders
    these constraints.
    """
    blocking: list[dict] = []
    for model, kind, live in (
        (Pipeline, "PIPELINE", Pipeline.status != PipelineStatus.DELETED),
        (Source, "SOURCE", Source.status != ResourceStatus.DELETED),
        (Destination, "DESTINATION", Destination.status != ResourceStatus.DELETED),
        (TransformProject, "TRANSFORM", TransformProject.deleted_at.is_(None)),
    ):
        rows = (await session.scalars(
            select(model).where(model.workspace_id == workspace_id, live).limit(25)
        )).all()
        blocking += [{"type": kind, "id": str(r.id), "name": r.name} for r in rows]
    return blocking


async def _workspace_in_org(session, ctx, workspace_id: uuid.UUID) -> Workspace:
    """The workspace, or a refusal -- never another organisation's.

    The organisation scope is what makes these routes safe to address by id. A
    workspace id from somewhere else answers 404 rather than 403, because
    confirming it exists would make this a probe for other tenants.
    """
    workspace = await session.scalar(
        select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.organization_id == _org_id(ctx),
        )
    )
    if workspace is None:
        raise ValidationError("No such workspace.", code="WORKSPACE_NOT_FOUND")
    return workspace


@router.get(
    "/organization/workspaces/{workspace_id}/members",
    response_model=list[MemberView],
)
async def list_workspace_members(
    workspace_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> list[MemberView]:
    """Who is in one workspace, asked from outside it.

    The same question `/workspace/members` answers, addressed by id instead of
    by whichever workspace the session happens to be using. Without it, putting
    somebody into a second workspace meant switching into that workspace first
    -- so an administrator with eight of them did eight round trips to answer
    "who has access to what", and there was no screen that could show the
    answer side by side.
    """
    await _require_member_admin(session, ctx, workspace_id, Action.VIEW)
    memberships = (await session.scalars(
        select(Membership).where(Membership.workspace_id == workspace_id)
    )).all()
    out: list[MemberView] = []
    for membership in memberships:
        user = await session.get(User, membership.user_id)
        if user is not None:
            out.append(member_service.view(membership, user))
    out.sort(key=lambda m: m.full_name.lower())
    return out


@router.post(
    "/organization/workspaces/{workspace_id}/members",
    response_model=MemberView, status_code=201,
)
async def add_workspace_member(
    workspace_id: uuid.UUID, payload: MemberInvite, session: SessionDep, ctx: CtxDep
) -> MemberView:
    """Give somebody a seat in a workspace without being in it yourself."""
    await _require_member_admin(session, ctx, workspace_id, Action.CREATE)
    membership, user = await member_service.invite(session, ctx, workspace_id, payload)
    await session.commit()
    return member_service.view(membership, user)


@router.patch(
    "/organization/workspaces/{workspace_id}/members/{member_id}",
    response_model=MemberView,
)
async def update_workspace_member(
    workspace_id: uuid.UUID, member_id: uuid.UUID, payload: MemberRoleUpdate,
    session: SessionDep, ctx: CtxDep,
) -> MemberView:
    await _require_member_admin(session, ctx, workspace_id, Action.EDIT)
    membership = await session.scalar(
        select(Membership).where(
            Membership.id == member_id, Membership.workspace_id == workspace_id
        )
    )
    if membership is None:
        raise ValidationError("No such member.", code="MEMBER_NOT_FOUND")
    membership, user = await member_service.update(
        session, ctx, workspace_id, membership, payload,
    )
    await session.commit()
    return member_service.view(membership, user)


@router.delete(
    "/organization/workspaces/{workspace_id}/members/{member_id}", status_code=204,
)
async def remove_workspace_member(
    workspace_id: uuid.UUID, member_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> Response:
    await _require_member_admin(session, ctx, workspace_id, Action.DELETE)
    membership = await session.scalar(
        select(Membership).where(
            Membership.id == member_id, Membership.workspace_id == workspace_id
        )
    )
    if membership is None:
        return Response(status_code=204)
    await member_service.remove(session, ctx, workspace_id, membership)
    await session.commit()
    return Response(status_code=204)


@router.delete("/organization/workspaces/{workspace_id}", status_code=204)
async def delete_workspace(
    workspace_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> Response:
    """Remove an empty workspace from the organisation.

    `delete` rather than `create`: an ORG_ADMIN may add workspaces all day, but
    removing one destroys run history that belongs to whoever built it. That is
    an owner's decision.
    """
    ctx.require_org(Action.DELETE)
    organization_id = _org_id(ctx)
    workspace = await session.scalar(
        select(Workspace).where(
            Workspace.id == workspace_id, Workspace.organization_id == organization_id
        )
    )
    if workspace is None:
        # Idempotent: deleting something already gone is not an error, and the
        # organisation scope above is what stops this being a probe for other
        # tenants' workspace ids.
        return Response(status_code=204)

    # An organisation with no workspaces is a locked room. Every route builds a
    # request context from a workspace, so the administrator left holding an
    # empty organisation could not reach the screen that creates the next one.
    remaining = await session.scalar(
        select(func.count()).select_from(Workspace).where(
            Workspace.organization_id == organization_id, Workspace.id != workspace.id
        )
    )
    if not remaining:
        raise ValidationError(
            "An organization has to keep at least one workspace. Create "
            "another one first.",
            code="LAST_WORKSPACE",
        )

    blocking = await _blocking_contents(session, workspace.id)
    if blocking:
        raise ResourceInUseError(
            f"The workspace still holds {len(blocking)} resources. Delete "
            f"them first -- deleting each one also clears what it left on the "
            f"engine, and its credentials.",
            code="WORKSPACE_NOT_EMPTY",
            details={"count": len(blocking)},
            constraints=blocking,
        )

    # Audit rows carry no foreign key to the workspace precisely so the record
    # of what happened outlives the thing it happened to.
    await audit.record(session, ctx, "workspace.deleted", resource_type="WORKSPACE",
                       resource_id=workspace.id, resource_name=workspace.name,
                       before={"slug": workspace.slug, "name": workspace.name})
    await session.delete(workspace)
    await session.commit()
    return Response(status_code=204)


def _org_member_view(membership: OrganizationMembership, user: User) -> OrgMemberView:
    return OrgMemberView(
        id=membership.id, user_id=user.id, email=user.email, full_name=user.full_name,
        role=membership.role.value if membership.role else None,
        actions=list(membership.actions or []), created_at=membership.created_at,
    )


@router.get("/organization/members", response_model=list[OrgMemberView])
async def list_org_members(session: SessionDep, ctx: CtxDep) -> list[OrgMemberView]:
    ctx.require_org(Action.VIEW)
    memberships = (await session.scalars(
        select(OrganizationMembership)
        .where(OrganizationMembership.organization_id == _org_id(ctx))
    )).all()
    out = []
    for membership in memberships:
        user = await session.get(User, membership.user_id)
        if user is None:
            continue
        out.append(_org_member_view(membership, user))
    out.sort(key=lambda m: m.full_name.lower())
    return out


@router.post("/organization/members", response_model=OrgMemberView, status_code=201)
async def invite_org_member(
    payload: OrgMemberInvite, session: SessionDep, ctx: CtxDep
) -> OrgMemberView:
    ctx.require_org(Action.ADMIN)
    actions = _org_actions(payload.actions, payload.role)
    problems = password_problems(payload.password)
    if problems:
        raise ValidationError(" ".join(problems), code="PASSWORD_REQUIREMENTS_UNMET")

    email = payload.email.lower()
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, full_name=payload.full_name,
                    password_hash=hash_password(payload.password),
                    # A handover secret, not a credential: whoever typed it is
                    # not the person who will use the account.
                    password_change_required=True)
        session.add(user)
        await session.flush()

    organization_id = _org_id(ctx)
    existing = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user.id,
        )
    )
    if existing is not None:
        raise ValidationError(
            "That person is already a member of the organization.",
            code="ALREADY_ORG_MEMBER",
        )

    _assert_may_grant_org(ctx, user.id, [], actions)
    membership = OrganizationMembership(
        organization_id=organization_id, user_id=user.id, role=None, actions=actions,
    )
    session.add(membership)
    await session.flush()
    await audit.record(session, ctx, "organization.member.invited", resource_type="ORG_MEMBER",
                       resource_id=user.id, resource_name=user.email,
                       after={"actions": actions})
    await session.commit()
    return _org_member_view(membership, user)


@router.patch("/organization/members/{member_id}", response_model=OrgMemberView)
async def update_org_member_role(
    member_id: uuid.UUID, payload: OrgMemberRoleUpdate, session: SessionDep, ctx: CtxDep
) -> OrgMemberView:
    ctx.require_org(Action.ADMIN)
    organization_id = _org_id(ctx)
    membership = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.id == member_id,
            OrganizationMembership.organization_id == organization_id,
        )
    )
    if membership is None:
        raise ValidationError(
            "No such organization member.", code="ORG_MEMBER_NOT_FOUND",
        )
    after = _org_actions(payload.actions, payload.role)
    before = list(membership.actions or [])
    _assert_may_grant_org(ctx, membership.user_id, before, after)
    await _assert_org_keeps_admin(session, organization_id, membership.id, after)

    membership.actions = after
    user = await session.get(User, membership.user_id)
    await audit.record(session, ctx, "organization.member.actions_changed",
                       resource_type="ORG_MEMBER", resource_id=membership.user_id,
                       resource_name=user.email if user else None,
                       before={"actions": before}, after={"actions": after})
    await session.commit()
    return _org_member_view(membership, user)


@router.delete("/organization/members/{member_id}", status_code=204)
async def remove_org_member(
    member_id: uuid.UUID, session: SessionDep, ctx: CtxDep
) -> Response:
    ctx.require_org(Action.ADMIN)
    organization_id = _org_id(ctx)
    membership = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.id == member_id,
            OrganizationMembership.organization_id == organization_id,
        )
    )
    if membership is None:
        return Response(status_code=204)
    if membership.user_id == ctx.user_id:
        raise ValidationError(
            "You cannot remove yourself from the organization.",
            code="CANNOT_REMOVE_SELF_ORG",
        )
    _assert_may_grant_org(ctx, membership.user_id, list(membership.actions or []), [])
    await _assert_org_keeps_admin(session, organization_id, membership.id, None)

    await audit.record(session, ctx, "organization.member.removed", resource_type="ORG_MEMBER",
                       resource_id=membership.user_id,
                       before={"actions": list(membership.actions or [])})
    await session.delete(membership)
    await session.commit()
    return Response(status_code=204)
