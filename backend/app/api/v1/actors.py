"""Source and destination endpoints (sections 23.3, 23.4).

One router factory builds both surfaces: the domain difference lives in
`services.actors`, so /sources and /destinations cannot drift apart.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import select

from app.api.deps import CtxDep, SessionDep
from app.api.v1.presenters import actor_detail, actor_view
from app.core.db import utcnow
from app.core.errors import ValidationError
from app.core.permissions import Action
from app.core.secrets import secret_store
from app.models.engine import ConnectorDefinition
from app.models.identity import User
from app.schemas.common import Paginated, PageInfo
from app.schemas.domain import (
    ActorCreate, ActorDetail, ActorDuplicate, ActorTestRequest, ActorTestResult,
    ActorUpdate, ActorView,
)
from app.services import actors as actor_service, catalog


def build_router(kind, *, prefix: str, tag: str) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[tag])

    @router.get("", response_model=Paginated[ActorView])
    async def list_all(
        session: SessionDep,
        ctx: CtxDep,
        q: Annotated[str | None, Query()] = None,
        connector_key: Annotated[str | None, Query()] = None,
        health: Annotated[str | None, Query()] = None,
        status: Annotated[str | None, Query()] = None,
        usage: Annotated[str | None, Query(pattern="^(used|unused)$")] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> Paginated[ActorView]:
        ctx.require(kind.module, Action.VIEW)
        rows, total, summary = await actor_service.list_actors(
            session, ctx, kind, query=q, connector_key=connector_key, health=health,
            status=status, usage=usage, limit=limit, offset=offset,
        )
        usage_map = await actor_service.pipeline_usage(
            session, ctx.workspace_id, kind,
            await actor_service._hidden_pipelines(session, ctx))

        # Two queries for the page instead of two per row. At the 200-row
        # ceiling this endpoint allows, the per-row version issued 400 extra
        # round trips to render one screen -- invisible on a laptop with six
        # sources and the first thing to break under load.
        connector_keys = {row.connector_key for row in rows}
        connectors = {
            definition.connector_key: definition
            for definition in (await session.scalars(
                select(ConnectorDefinition).where(
                    ConnectorDefinition.connector_key.in_(connector_keys)))).all()
        } if connector_keys else {}
        owner_ids = {row.created_by for row in rows if row.created_by}
        owners = {
            user.id: user
            for user in (await session.scalars(
                select(User).where(User.id.in_(owner_ids)))).all()
        } if owner_ids else {}

        items = []
        for row in rows:
            items.append(actor_view(
                ctx, kind, row,
                connector=connectors.get(row.connector_key),
                pipeline_count=usage_map.get(row.id, 0),
                owner=owners.get(row.created_by) if row.created_by else None))
        return Paginated[ActorView](
            items=items,
            page=PageInfo(has_more=offset + len(items) < total, total=total,
                          limit=limit, offset=offset),
            summary=summary,
        )

    @router.post("", response_model=ActorDetail, status_code=201)
    async def create(payload: ActorCreate, session: SessionDep, ctx: CtxDep) -> ActorDetail:
        actor = await actor_service.create(session, ctx, kind, payload)
        await session.commit()
        await session.refresh(actor)
        return await _detail(session, ctx, actor)

    @router.post("/test", response_model=ActorTestResult)
    async def test_unsaved(
        payload: ActorTestRequest, session: SessionDep, ctx: CtxDep
    ) -> ActorTestResult:
        if not payload.connector_key:
            raise ValidationError(
                "connector_key is missing.", code="CONNECTOR_KEY_MISSING",
            )
        result, check_token = await actor_service.test_payload(
            session, ctx, kind, payload.connector_key,
            payload.configuration or {}, payload.credentials or {},
        )
        return ActorTestResult(
            succeeded=result.succeeded, check_token=check_token,
            message=result.message, error_code=result.error_code,
            category=actor_service.category_of(result),
            technical_message=result.technical_message,
            duration_ms=result.duration_ms, tested_at=utcnow(),
        )

    @router.get("/{actor_id}", response_model=ActorDetail)
    async def detail(actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> ActorDetail:
        ctx.require(kind.module, Action.VIEW)
        actor = await actor_service.get(session, ctx, kind, actor_id)
        return await _detail(session, ctx, actor)

    @router.patch("/{actor_id}", response_model=ActorDetail)
    async def update(
        actor_id: uuid.UUID, payload: ActorUpdate, session: SessionDep, ctx: CtxDep
    ) -> ActorDetail:
        actor = await actor_service.update(session, ctx, kind, actor_id, payload)
        await session.commit()
        await session.refresh(actor)
        return await _detail(session, ctx, actor)

    @router.post("/{actor_id}/duplicate", response_model=ActorDetail, status_code=201)
    async def duplicate(
        actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep,
        payload: ActorDuplicate | None = None,
    ) -> ActorDetail:
        copy = await actor_service.duplicate(
            session, ctx, kind, actor_id, name=payload.name if payload else None
        )
        await session.commit()
        await session.refresh(copy)
        return await _detail(session, ctx, copy)

    @router.post("/{actor_id}/test", response_model=ActorTestResult)
    async def test_existing(
        actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep
    ) -> ActorTestResult:
        _, result = await actor_service.test_existing(session, ctx, kind, actor_id)
        await session.commit()
        return ActorTestResult(
            succeeded=result.succeeded, message=result.message, error_code=result.error_code,
            category=actor_service.category_of(result),
            technical_message=result.technical_message,
            duration_ms=result.duration_ms, tested_at=utcnow(),
        )

    @router.post("/{actor_id}/enable", response_model=ActorDetail)
    async def enable(actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> ActorDetail:
        actor = await actor_service.set_enabled(session, ctx, kind, actor_id, True)
        await session.commit()
        await session.refresh(actor)
        return await _detail(session, ctx, actor)

    @router.post("/{actor_id}/disable", response_model=ActorDetail)
    async def disable(actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> ActorDetail:
        actor = await actor_service.set_enabled(session, ctx, kind, actor_id, False)
        await session.commit()
        await session.refresh(actor)
        return await _detail(session, ctx, actor)

    @router.delete("/{actor_id}", status_code=204)
    async def delete(
        actor_id: uuid.UUID,
        session: SessionDep,
        ctx: CtxDep,
        force: Annotated[bool, Query()] = False,
    ) -> Response:
        await actor_service.delete(session, ctx, kind, actor_id, force=force)
        await session.commit()
        return Response(status_code=204)

    @router.get("/{actor_id}/pipelines")
    async def dependents(actor_id: uuid.UUID, session: SessionDep, ctx: CtxDep) -> list[dict]:
        ctx.require(kind.module, Action.VIEW)
        await actor_service.get(session, ctx, kind, actor_id)
        rows = await actor_service.dependent_pipelines(session, ctx.workspace_id, kind, actor_id)
        from app.services import resource_access

        hidden = await resource_access.hidden_ids(
            session, ctx, resource_access.KINDS["PIPELINE"])
        rows = [p for p in rows if p.id not in hidden]
        return [
            {"id": str(p.id), "name": p.name, "status": p.status.value,
             "next_run_at": p.next_run_at.isoformat() if p.next_run_at else None}
            for p in rows
        ]

    async def _connector(session, connector_key: str):
        from sqlalchemy import select

        from app.models.engine import ConnectorDefinition

        return await session.scalar(
            select(ConnectorDefinition).where(ConnectorDefinition.connector_key == connector_key)
        )

    async def _detail(session, ctx, actor) -> ActorDetail:
        connector = await _connector(session, actor.connector_key)
        usage_map = await actor_service.pipeline_usage(
            session, ctx.workspace_id, kind,
            await actor_service._hidden_pipelines(session, ctx))
        owner = await actor_service.owner_of(session, actor.created_by)
        credentials = await secret_store.describe(session, actor.secret_ref)
        # Reported per spec-declared path. `describe` names what the record
        # holds; the spec says where the form draws a box for it, and the two
        # have to be matched or a stored nested key looks like an empty field.
        if connector is not None:
            credentials["fields"] = catalog.configured_secret_fields(
                connector.spec_schema or {}, list(credentials.get("fields") or {})
            )
        last_discovered = (
            await actor_service.last_discovery(session, actor.id)
            if kind.side == "SOURCE" else None
        )
        return actor_detail(
            ctx, kind, actor, connector=connector,
            pipeline_count=usage_map.get(actor.id, 0), owner=owner,
            credentials=credentials, last_discovered_at=last_discovered,
        )

    return router


sources_router = build_router(actor_service.SOURCE, prefix="/sources", tag="sources")
destinations_router = build_router(
    actor_service.DESTINATION, prefix="/destinations", tag="destinations"
)
