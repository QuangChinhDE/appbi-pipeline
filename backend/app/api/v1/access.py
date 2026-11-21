"""Per-resource access: restrict a pipeline, source or destination, and grant
named people specific actions on it.

The router authorises nothing itself beyond what the service enforces --
`resource_access` checks `manage_access` on the row, the module ceiling, the
no-self-grant rule and grantee membership -- and owns the commit, as every
router here does.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from app.api.deps import CtxDep, SessionDep
from app.core.permissions import Action, Module
from app.services import resource_access

router = APIRouter(prefix="/resources", tags=["access"])


class AccessModeUpdate(BaseModel):
    access_mode: str = Field(pattern="^(inherit|restricted)$")


class GrantUpdate(BaseModel):
    actions: list[str]
    expires_at: datetime | None = None


async def _resource(session, ctx, resource_type: str, resource_id: uuid.UUID):
    kind = resource_access.kind_of(resource_type)
    resource = await resource_access.load(session, ctx, kind, resource_id)
    return kind, resource


@router.get("/{resource_type}/{resource_id}/access")
async def get_access(resource_type: str, resource_id: uuid.UUID,
                     session: SessionDep, ctx: CtxDep) -> dict:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    return await resource_access.access_list(session, ctx, kind, resource)


@router.get("/{resource_type}/{resource_id}/access/candidates")
async def access_candidates(resource_type: str, resource_id: uuid.UUID,
                            session: SessionDep, ctx: CtxDep) -> list[dict]:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    return await resource_access.candidates(session, ctx, kind, resource)


@router.put("/{resource_type}/{resource_id}/access/mode")
async def set_access_mode(resource_type: str, resource_id: uuid.UUID, payload: AccessModeUpdate,
                          session: SessionDep, ctx: CtxDep) -> dict:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    await resource_access.set_mode(session, ctx, kind, resource, payload.access_mode)
    await session.commit()
    return await resource_access.access_list(session, ctx, kind, resource)


@router.put("/{resource_type}/{resource_id}/access/grants/{user_id}")
async def put_grant(resource_type: str, resource_id: uuid.UUID, user_id: uuid.UUID,
                    payload: GrantUpdate, session: SessionDep, ctx: CtxDep) -> dict:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    await resource_access.put_grant(session, ctx, kind, resource, user_id=user_id,
                                    actions=payload.actions, expires_at=payload.expires_at)
    await session.commit()
    return await resource_access.access_list(session, ctx, kind, resource)


@router.delete("/{resource_type}/{resource_id}/access/grants/{user_id}", status_code=204)
async def revoke_grant(resource_type: str, resource_id: uuid.UUID, user_id: uuid.UUID,
                       session: SessionDep, ctx: CtxDep) -> Response:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    await resource_access.revoke_grant(session, ctx, kind, resource, user_id)
    await session.commit()
    return Response(status_code=204)


@router.get("/grants/{user_id}")
async def grants_of(user_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> list[dict]:
    """One person's per-resource grants in the current workspace.

    `members: edit`, not `view`: the rows name restricted resources, and only
    a workspace administrator may see every one of those."""
    ctx.require(Module.MEMBERS, Action.EDIT)
    return await resource_access.grants_of_user(session, ctx, ctx.workspace_id, user_id)
