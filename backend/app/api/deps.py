"""FastAPI dependencies: session, authentication, tenant context."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Cookie, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.context import RequestContext
from app.core.db import get_session
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.logging import actor_id_var, workspace_id_var
from app.core.security import decode_session_token
from app.models.enums import WorkspaceStatus
from app.models.identity import User
from app.services import access

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def current_user(
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
    appbi_session: Annotated[str | None, Cookie(alias=settings.session_cookie_name)] = None,
) -> User:
    token = _bearer(authorization) or appbi_session
    if not token:
        raise UnauthorizedError("You have to sign in.", code="SIGN_IN_REQUIRED")
    claims = decode_session_token(token)
    user = await session.get(User, uuid.UUID(claims["sub"]))
    if user is None or not user.is_active:
        raise UnauthorizedError(
            "This account is no longer active.", code="ACCOUNT_INACTIVE",
        )
    # A token issued before the last password change is no longer a session.
    # Tokens minted before this field existed carry no `sv`; they are treated
    # as version 0, which is what every untouched account still has.
    if int(claims.get("sv", 0)) != user.session_version:
        raise UnauthorizedError(
            "The session ended because the password was changed.",
            code="SESSION_REVOKED")
    actor_id_var.set(str(user.id))
    return user


UserDep = Annotated[User, Depends(current_user)]


def _external_base_url(request: Request) -> str | None:
    """The scheme + host the browser used, honouring a reverse proxy.

    Behind a proxy that forwards to a public domain, `request.url` is the
    internal address; `X-Forwarded-Proto`/`X-Forwarded-Host` carry the real one.
    Returns e.g. `http://localhost:8080` locally or `https://app.example.com`
    when forwarded -- whatever the operator actually typed in their browser.
    """
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not host:
        return None
    # A forwarded host may list several hops; the first is the client-facing one.
    host = host.split(",")[0].strip()
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    return f"{proto}://{host}"


async def request_context(
    request: Request,
    session: SessionDep,
    user: UserDep,
    authorization: Annotated[str | None, Header()] = None,
    appbi_session: Annotated[str | None, Cookie(alias=settings.session_cookie_name)] = None,
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> RequestContext:
    """Resolve the tenant from the session, or from an explicit header naming a
    workspace the caller can reach. Never from a request body.

    "Can reach" is broader than "is a member of" since organisations arrived:
    an ORG_OWNER or ORG_ADMIN reaches every workspace their organisation holds
    without a membership row in any of them. `access.reachable` is the single
    place that decides it.

    Also the chokepoint for a forced password change. An account created from
    the bootstrap one-time secret can authenticate and change its password;
    everything else refuses until it has. Enforced here rather than per-route
    because "the one route somebody forgot" is how this control fails.
    """
    if user.password_change_required:
        raise ForbiddenError(
            "This account has to change its password before using the "
            "product.",
            code="PASSWORD_CHANGE_REQUIRED",
        )
    token = _bearer(authorization) or appbi_session
    claims = decode_session_token(token) if token else {}

    # Reach comes from a workspace membership *or* from administering the
    # organisation that owns it. Resolving both here is what keeps the switcher
    # and the permission check from disagreeing.
    accesses = await access.reachable(session, user)
    if not accesses:
        raise ForbiddenError(
            "This account does not belong to a workspace yet.",
            code="NO_WORKSPACE",
        )

    # An explicit header and a workspace remembered in the token are not the
    # same request, and must not fail the same way.
    #
    # `X-Workspace-Id` is the caller saying "operate on this one". If they
    # cannot reach it, falling back to another workspace would answer a
    # question nobody asked -- and the caller, believing they addressed the
    # workspace they named, would go on to write into a different tenant's.
    # Refuse instead.
    #
    # The `ws` claim is only a memory of where they were last. Access can be
    # withdrawn between sessions, and treating a stale claim as an error would
    # lock somebody out of a product they still have workspaces in, with no way
    # to clear it but deleting a cookie they cannot see.
    chosen = None
    if x_workspace_id:
        try:
            wanted_id = uuid.UUID(str(x_workspace_id))
        except (ValueError, TypeError):
            raise ForbiddenError(
                "X-Workspace-Id is not a valid value.",
                code="WORKSPACE_HEADER_INVALID",
            ) from None
        chosen = next((a for a in accesses if a.workspace.id == wanted_id), None)
        if chosen is None:
            raise ForbiddenError(
                "Your account cannot reach that workspace.",
                code="WORKSPACE_ACCESS_DENIED",
            )
    elif claims.get("ws"):
        try:
            remembered = uuid.UUID(str(claims["ws"]))
            chosen = next((a for a in accesses if a.workspace.id == remembered), None)
        except (ValueError, TypeError):
            chosen = None
    chosen = chosen or accesses[0]

    workspace = chosen.workspace
    if workspace.status is not WorkspaceStatus.ACTIVE:
        raise ForbiddenError(
            "That workspace is not active.", code="WORKSPACE_INACTIVE",
        )

    org_actions = await access.org_actions_of(session, user, workspace.organization_id)
    workspace_id_var.set(str(workspace.id))
    return RequestContext(
        user_id=user.id,
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
        org_action_list=org_actions,
        trace_id=getattr(request.state, "trace_id", ""),
        email=user.email,
        full_name=user.full_name,
        is_platform_admin=user.is_platform_admin,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        timezone=workspace.timezone,
        base_url=_external_base_url(request),
        workspace_settings={
            "allow_save_without_test": workspace.allow_save_without_test,
            "auto_accept_additive_schema": workspace.auto_accept_additive_schema,
            "restrict_new_resources": workspace.restrict_new_resources,
        },
        permission_overrides=chosen.permissions,
    )


CtxDep = Annotated[RequestContext, Depends(request_context)]


async def platform_admin(ctx: CtxDep) -> RequestContext:
    if not ctx.is_platform_admin:
        raise ForbiddenError(
            "Only a platform administrator can reach this area.",
            code="PLATFORM_ADMIN_ONLY",
        )
    return ctx


AdminDep = Annotated[RequestContext, Depends(platform_admin)]
