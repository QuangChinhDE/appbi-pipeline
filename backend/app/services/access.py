"""Which workspaces a person can reach, and with what authority.

One module because two callers need the same answer and used to derive it
separately: `api/deps.py` builds the request context, `api/v1/auth.py` builds
the workspace list the UI shows. When those two disagree the symptom is a
workspace that appears in the switcher and 403s when opened, or the reverse --
a workspace somebody can use but cannot see.

Two sources of authority, and the order matters:

1. An organisation grant carrying `access_all_workspaces` reaches every
   workspace the organisation holds, with every module action. This is what
   makes a workspace created today administrable today.
2. A row in `memberships` reaches exactly that workspace, with exactly the
   module actions stored on it.

A person can have both. The organisation grant wins, because it is the broader
statement and demoting it silently would make an administrator less able to act
in one workspace than in its siblings for no visible reason.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Action, Role, org_actions_from
from app.models.enums import WorkspaceStatus
from app.models.identity import Membership, Organization, OrganizationMembership, User, Workspace


@dataclass(slots=True, frozen=True)
class WorkspaceAccess:
    """A workspace the user can open, and how they got there."""

    workspace: Workspace
    #: LEGACY, display only; never decides anything.
    role: Role | None
    #: Set when the reach came from the organisation rather than a membership.
    #: The UI says "through the organisation" instead of implying somebody was
    #: added to this workspace by hand.
    via_organization: bool
    #: What the membership stores on top of its preset, or None when it stores
    #: nothing. Carried here because the request context needs it in the same
    #: breath as the role, and fetching it separately is how the two come to
    #: describe different memberships.
    #:
    #: Always None when the reach came through the organisation: that grant is
    #: OWNER over a workspace the person may have no membership row in, so
    #: there is nothing to depart from.
    permissions: dict | None = None


async def org_actions_of(
    session: AsyncSession, user: User, organization_id: uuid.UUID
) -> list[str]:
    """The organisation actions stored for this person, or [] if none."""
    row = await session.scalar(
        select(OrganizationMembership.actions).where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.organization_id == organization_id,
        )
    )
    return list(row or [])


async def organizations_of(session: AsyncSession, user: User) -> dict[uuid.UUID, list[str]]:
    rows = await session.execute(
        select(OrganizationMembership.organization_id, OrganizationMembership.actions)
        .where(OrganizationMembership.user_id == user.id)
    )
    return {org_id: list(actions or []) for org_id, actions in rows.all()}


async def primary_organization(
    session: AsyncSession, user: User
) -> tuple[Organization | None, list[str]]:
    """The organisation this account belongs to, and the actions held in it.

    The data model already allows several; the product surfaces one at a time.
    Callers that know the workspace should prefer `org_actions_of`.
    """
    membership = await session.scalar(
        select(OrganizationMembership)
        .where(OrganizationMembership.user_id == user.id)
        .order_by(OrganizationMembership.created_at)
        .limit(1)
    )
    if membership is None:
        return None, []
    organization = await session.get(Organization, membership.organization_id)
    return organization, list(membership.actions or [])


def reaches_all(actions) -> bool:
    return Action.ACCESS_ALL_WORKSPACES in org_actions_from(actions)


async def reachable(session: AsyncSession, user: User) -> list[WorkspaceAccess]:
    """Every workspace the user can open, ordered so the list is stable.

    Includes suspended workspaces: the caller decides what to do with them, and
    hiding one here made a workspace vanish from the switcher with no
    explanation the moment somebody suspended it.
    """
    memberships = {
        m.workspace_id: m
        for m in (await session.scalars(
            select(Membership).where(Membership.user_id == user.id)
        )).all()
    }
    org_grants = await organizations_of(session, user)
    admin_orgs = [org_id for org_id, actions in org_grants.items() if reaches_all(actions)]

    workspaces: dict[uuid.UUID, Workspace] = {}
    if memberships:
        for workspace in (await session.scalars(
            select(Workspace).where(Workspace.id.in_(memberships.keys()))
        )).all():
            workspaces[workspace.id] = workspace
    if admin_orgs:
        for workspace in (await session.scalars(
            select(Workspace).where(Workspace.organization_id.in_(admin_orgs))
        )).all():
            workspaces[workspace.id] = workspace

    out: list[WorkspaceAccess] = []
    for workspace in workspaces.values():
        via_org = reaches_all(org_grants.get(workspace.organization_id))
        membership = memberships.get(workspace.id)
        if membership is None and not via_org:                 # pragma: no cover
            continue
        # Reaching through the organisation or as a platform administrator is
        # holding the workspace outright; a seat stored with fewer actions must
        # not narrow that.
        stored = (
            membership.permissions
            if membership is not None and not via_org and not user.is_platform_admin
            else None
        )
        out.append(WorkspaceAccess(
            workspace=workspace,
            role=membership.role if membership is not None else None,
            via_organization=via_org,
            permissions=stored,
        ))

    # Active first, then by name: the switcher should open on something usable.
    out.sort(key=lambda a: (a.workspace.status is not WorkspaceStatus.ACTIVE,
                            a.workspace.name.lower()))
    return out
