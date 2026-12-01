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
from app.core.errors import ValidationError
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


# ── team grants and filing ───────────────────────────────────────────────────

class ProjectFiling(BaseModel):
    project_id: uuid.UUID | None = None


@router.get("/{resource_type}/{resource_id}/access/team-candidates")
async def team_candidates(resource_type: str, resource_id: uuid.UUID,
                          session: SessionDep, ctx: CtxDep) -> list[dict]:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    return await resource_access.team_candidates(session, ctx, kind, resource)


@router.put("/{resource_type}/{resource_id}/access/team-grants/{team_id}")
async def put_team_grant(resource_type: str, resource_id: uuid.UUID, team_id: uuid.UUID,
                         payload: GrantUpdate, session: SessionDep, ctx: CtxDep) -> dict:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    await resource_access.put_grant(session, ctx, kind, resource, user_id=team_id,
                                    actions=payload.actions, expires_at=payload.expires_at,
                                    principal_type="team")
    await session.commit()
    return await resource_access.access_list(session, ctx, kind, resource)


@router.delete("/{resource_type}/{resource_id}/access/team-grants/{team_id}", status_code=204)
async def revoke_team_grant(resource_type: str, resource_id: uuid.UUID, team_id: uuid.UUID,
                            session: SessionDep, ctx: CtxDep) -> Response:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    await resource_access.revoke_grant(session, ctx, kind, resource, team_id, principal_type="team")
    await session.commit()
    return Response(status_code=204)


@router.put("/{resource_type}/{resource_id}/project")
async def file_in_project(resource_type: str, resource_id: uuid.UUID, payload: ProjectFiling,
                          session: SessionDep, ctx: CtxDep) -> dict:
    kind, resource = await _resource(session, ctx, resource_type, resource_id)
    if kind.type == resource_access.PROJECT:
        raise ValidationError("A project is not filed in a project.", code="PROJECT_NOT_FILEABLE")
    await resource_access.set_project(session, ctx, kind, resource, payload.project_id)
    await session.commit()
    return await resource_access.access_list(session, ctx, kind, resource)


# ── teams and projects ───────────────────────────────────────────────────────
# Workspace structure, managed by a workspace administrator (`members: edit`);
# the service enforces that. Listing projects is open to every member, cut to
# the projects they can reach.

structure_router = APIRouter(tags=["access"])


class NamedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None


class NamedUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None


class TeamMembers(BaseModel):
    user_ids: list[uuid.UUID]


async def _one_team(session, ctx, team_id: uuid.UUID) -> dict:
    """The team as listed: one shape for every response that returns a team."""
    return next(t for t in await resource_access.list_teams(session, ctx.workspace_id)
                if t["id"] == str(team_id))


@structure_router.get("/teams")
async def list_teams(session: SessionDep, ctx: CtxDep) -> list[dict]:
    ctx.require(Module.MEMBERS, Action.VIEW)
    return await resource_access.list_teams(session, ctx.workspace_id)


@structure_router.post("/teams", status_code=201)
async def create_team(payload: NamedCreate, session: SessionDep, ctx: CtxDep) -> dict:
    team = await resource_access.create_team(session, ctx, payload.name, payload.description)
    await session.commit()
    return {"id": str(team.id), "name": team.name, "description": team.description, "members": []}


@structure_router.patch("/teams/{team_id}")
async def update_team(team_id: uuid.UUID, payload: NamedUpdate,
                      session: SessionDep, ctx: CtxDep) -> dict:
    await resource_access.update_team(session, ctx, team_id, name=payload.name,
                                      description=payload.description)
    await session.commit()
    return await _one_team(session, ctx, team_id)


@structure_router.put("/teams/{team_id}/members")
async def set_team_members(team_id: uuid.UUID, payload: TeamMembers,
                           session: SessionDep, ctx: CtxDep) -> dict:
    await resource_access.set_team_members(session, ctx, team_id, payload.user_ids)
    await session.commit()
    return await _one_team(session, ctx, team_id)


@structure_router.delete("/teams/{team_id}", status_code=204)
async def delete_team(team_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> Response:
    await resource_access.delete_team(session, ctx, team_id)
    await session.commit()
    return Response(status_code=204)


@structure_router.get("/projects")
async def list_projects(session: SessionDep, ctx: CtxDep) -> list[dict]:
    return await resource_access.list_projects(session, ctx)


@structure_router.post("/projects", status_code=201)
async def create_project(payload: NamedCreate, session: SessionDep, ctx: CtxDep) -> dict:
    project = await resource_access.create_project(session, ctx, payload.name, payload.description)
    await session.commit()
    return {"id": str(project.id), "name": project.name, "description": project.description,
            "counts": {}}


@structure_router.patch("/projects/{project_id}")
async def update_project(project_id: uuid.UUID, payload: NamedUpdate,
                         session: SessionDep, ctx: CtxDep) -> dict:
    await resource_access.update_project(session, ctx, project_id, name=payload.name,
                                         description=payload.description)
    await session.commit()
    return next(p for p in await resource_access.list_projects(session, ctx)
                if p["id"] == str(project_id))


@structure_router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> Response:
    await resource_access.delete_project(session, ctx, project_id)
    await session.commit()
    return Response(status_code=204)
