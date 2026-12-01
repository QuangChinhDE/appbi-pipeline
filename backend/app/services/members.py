"""Who belongs to a workspace, and which module actions they hold there.

ONE IMPLEMENTATION, TWO DOORS. The same person is managed from inside the
workspace they are a member of, and from the organisation screen that lists
every workspace the organisation holds. Every function here takes the
workspace explicitly, because the organisation door operates on a workspace the
caller is not currently in.

ACTIONS, NOT ROLES. A seat stores the complete map of module actions the person
holds. A template (the old role presets) may be named to fill that map in one
step, but only the map is stored and only the map is enforced.

THREE RULES keep this from being an escalation path:

* nobody edits their own seat (`SELF_GRANT`);
* nobody grants a module action they do not hold in that workspace
  (`GRANT_EXCEEDS_OWN`);
* somebody always keeps `members: edit` (`LAST_MEMBER_ADMIN`).
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.context import RequestContext
from app.core.errors import ForbiddenError, ValidationError
from app.core.permissions import (
    TEMPLATES, Action, Module, Role, ValidationErrorLike, exceeding, full_workspace,
    is_workspace_admin, level_of, parse_overrides, serialise, template, workspace_actions,
)
from app.core.security import hash_password, password_problems
from app.models.access import ResourceGrant, TeamMember
from app.models.identity import Membership, User
from app.schemas.domain import MemberInvite, MemberRoleUpdate, MemberView
from app.services import audit


def parse_template(raw: str) -> Role:
    try:
        role = Role(raw)
    except ValueError:
        raise ValidationError(f"{raw} is not a permission template.",
                              code="TEMPLATE_UNKNOWN") from None
    if role not in TEMPLATES:
        raise ValidationError(f"{role.value} is not a permission template.",
                              code="TEMPLATE_UNKNOWN")
    return role


def complete_map(raw: dict | None) -> dict[str, list[str]]:
    """Validate a submitted map and store every module, absent ones as []."""
    try:
        parsed = parse_overrides(raw or {})
    except ValidationErrorLike as exc:
        raise ValidationError(exc.message, code=exc.code) from None
    return {m.value: parsed.get(m.value, []) for m in Module}


def seat_map(template_name: str | None, permissions: dict | None) -> dict[str, list[str]]:
    """What a seat should store: the explicit map if sent, else the template."""
    if permissions is not None:
        return complete_map(permissions)
    if template_name:
        return template(parse_template(template_name))
    raise ValidationError("Send the permissions, or a template to start from.",
                          code="NOTHING_TO_CHANGE")


async def authority_in(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
) -> dict[Module, set[Action]]:
    """What the caller may do in `workspace_id`, which need not be the
    workspace of the current request (the organisation door)."""
    if ctx.is_platform_admin or Action.ACCESS_ALL_WORKSPACES in ctx.org_actions:
        return full_workspace()
    if workspace_id == ctx.workspace_id:
        return ctx.permissions
    stored = await session.scalar(
        select(Membership.permissions).where(
            Membership.workspace_id == workspace_id, Membership.user_id == ctx.user_id)
    )
    return workspace_actions(stored)


async def assert_may_grant(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
    target_user_id: uuid.UUID | None, wanted: dict[str, list[str]],
) -> None:
    if ctx.user_id is not None and target_user_id == ctx.user_id:
        raise ForbiddenError("You cannot change your own permissions.", code="SELF_GRANT")
    mine = await authority_in(session, ctx, workspace_id)
    over = exceeding(mine, workspace_actions(wanted))
    if over:
        raise ForbiddenError(
            "You cannot grant permissions you do not hold yourself.",
            code="GRANT_EXCEEDS_OWN", details={"actions": over})


def view(membership: Membership, user: User) -> MemberView:
    """One row of a members list, with the stored actions resolved."""
    perms = workspace_actions(membership.permissions)
    return MemberView(
        id=membership.id, user_id=user.id, email=user.email,
        full_name=user.full_name,
        created_at=membership.created_at,
        permissions=serialise(perms),
        levels={m.value: level_of(m, perms.get(m, set())) for m in Module},
        auth_provider=user.auth_provider,
    )


async def assert_someone_can_administer(
    session: AsyncSession, workspace_id: uuid.UUID, *,
    changing: uuid.UUID | None = None, prospective: dict | None = None,
    removing: uuid.UUID | None = None,
) -> None:
    """Refuse a change that leaves nobody able to manage members.

    Platform administrators and organisation-wide administrators are not
    counted: a workspace keeps an administrator of its own.
    """
    rows = (await session.scalars(
        select(Membership).where(Membership.workspace_id == workspace_id)
    )).all()
    for membership in rows:
        if removing is not None and membership.id == removing:
            continue
        stored = (
            prospective if changing is not None and membership.id == changing
            else membership.permissions
        )
        if is_workspace_admin(workspace_actions(stored)):
            return
    raise ValidationError(
        "Somebody in this workspace has to keep permission to manage members. "
        "Grant it to another person first.",
        code="LAST_MEMBER_ADMIN",
    )


async def ensure_user(
    session: AsyncSession, *, email: str, full_name: str, password: str | None,
) -> User:
    """The account for this address, creating it if there is none.

    Whether a password is wanted at all depends on whether an account is being
    created. Adding a colleague who already works here to a second workspace
    used to demand one anyway -- which was then thrown away, because their real
    credential already exists.
    """
    email = email.strip().lower()
    user = await session.scalar(select(User).where(User.email == email))
    if user is not None:
        return user

    if password is None and not settings.google_login_ready:
        raise ValidationError(
            "Set a password for this account, or configure Google sign-in first.",
            code="NO_SIGN_IN_METHOD",
        )
    if password is not None:
        problems = password_problems(password)
        if problems:
            raise ValidationError(" ".join(problems), code="PASSWORD_REQUIREMENTS_UNMET")

    user = User(
        email=email, full_name=full_name.strip() or email.split("@")[0],
        password_hash=hash_password(password) if password else None,
        auth_provider="password" if password else "google",
        # A handover secret, not a credential: it stops working once used.
        password_change_required=bool(password),
    )
    session.add(user)
    await session.flush()
    return user


async def grant_seat(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
    user: User, permissions: dict[str, list[str]],
) -> Membership:
    """A seat in one workspace for an account that already exists."""
    existing = await session.scalar(
        select(Membership).where(
            Membership.workspace_id == workspace_id, Membership.user_id == user.id
        )
    )
    if existing is not None:
        raise ValidationError(
            "That person is already a member of the workspace.",
            code="ALREADY_WORKSPACE_MEMBER",
        )
    await assert_may_grant(session, ctx, workspace_id, user.id, permissions)

    membership = Membership(workspace_id=workspace_id, user_id=user.id,
                            permissions=permissions)
    session.add(membership)
    await session.flush()
    await audit.record(
        session, ctx, "member.invited", resource_type="MEMBER",
        resource_id=user.id, resource_name=user.email,
        workspace_id=workspace_id,
        after={"permissions": permissions},
    )
    return membership


async def invite(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
    payload: MemberInvite,
) -> tuple[Membership, User]:
    """Put somebody in a workspace, creating the account if it is new."""
    permissions = seat_map(payload.template, payload.permissions)
    user = await ensure_user(
        session, email=payload.email, full_name=payload.full_name,
        password=payload.password,
    )
    membership = await grant_seat(session, ctx, workspace_id, user, permissions)
    return membership, user


async def update(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
    membership: Membership, payload: MemberRoleUpdate,
) -> tuple[Membership, User | None]:
    """Replace a seat's actions -- explicitly, or from a template."""
    after = seat_map(payload.template, payload.permissions)
    await assert_may_grant(session, ctx, workspace_id, membership.user_id, after)
    await assert_someone_can_administer(
        session, workspace_id, changing=membership.id, prospective=after,
    )

    before = serialise(workspace_actions(membership.permissions))
    membership.permissions = after

    user = await session.get(User, membership.user_id)
    # The diff, not just the new state: "who granted this, and what did they
    # change it from" is what an investigation asks.
    moved = {
        module: {"from": before.get(module, []), "to": after.get(module, [])}
        for module in set(before) | set(after)
        if before.get(module, []) != after.get(module, [])
    }
    await audit.record(
        session, ctx, "member.permissions.changed", resource_type="MEMBER",
        resource_id=membership.user_id,
        resource_name=user.email if user else None,
        workspace_id=workspace_id,
        before={"permissions": before},
        after={"permissions": after, "changed": moved},
    )
    return membership, user


async def revoke_resource_grants(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID,
) -> None:
    """A person leaving a workspace takes no per-resource access with them."""
    await session.execute(delete(ResourceGrant).where(
        ResourceGrant.workspace_id == workspace_id,
        ResourceGrant.principal_type == "user",
        ResourceGrant.principal_id == user_id,
    ))
    # Nor any team seat: a team grant would otherwise keep reaching them if
    # they were ever given a seat here again.
    await session.execute(delete(TeamMember).where(
        TeamMember.workspace_id == workspace_id, TeamMember.user_id == user_id))


async def remove(
    session: AsyncSession, ctx: RequestContext, workspace_id: uuid.UUID,
    membership: Membership,
) -> None:
    if membership.user_id == ctx.user_id:
        raise ValidationError(
            "You cannot remove yourself from the workspace.",
            code="CANNOT_REMOVE_SELF",
        )
    await assert_someone_can_administer(session, workspace_id, removing=membership.id)
    await revoke_resource_grants(session, workspace_id, membership.user_id)
    await audit.record(
        session, ctx, "member.removed", resource_type="MEMBER",
        resource_id=membership.user_id, workspace_id=workspace_id,
        before={"permissions": serialise(workspace_actions(membership.permissions))},
    )
    await session.delete(membership)
