"""The data dictionary of a pipeline: every field of every stream, and what it
means.

The structure (path, type) is the stream's schema; the meaning resolves, per
display locale, from the first source that has one:

1. ``USER``      -- a person's override, scoped to the pipeline's *source* and
                    one locale (``source_field_definitions``).
2. ``CONNECTOR`` -- the ``description`` / ``description_vi`` the connector ships
                    in the field's JSON-schema property, surfaced by
                    ``schema_service.field_tree``.
3. none          -- nothing defines the field yet.

A USER override replaces the default for its own locale only; the other locale
keeps the connector default. Nothing here is on the sync path: a failure in
this module costs the field-meaning cell, never a run.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import RequestContext
from app.core.db import utcnow
from app.core.errors import ValidationError
from app.models.dictionary import ORIGIN_CONNECTOR, ORIGIN_USER, SourceFieldDefinition
from app.models.integration import Pipeline, Source
from app.services import audit, schema_service

#: Longest definition accepted from a person.
MAX_DESCRIPTION = 2000

#: The two locales a definition can be written in. English backs `description`,
#: Vietnamese backs `description_vi` -- the same split the field tree uses.
LOCALE_EN = "en"
LOCALE_VI = "vi"
LOCALES = (LOCALE_EN, LOCALE_VI)


async def _overrides(session: AsyncSession, source_id: uuid.UUID,
                     ) -> dict[tuple[str, str, str], str]:
    """A source's overrides, keyed by (stream, field path, locale)."""
    rows = (await session.scalars(
        select(SourceFieldDefinition).where(
            SourceFieldDefinition.source_id == source_id)
    )).all()
    return {(r.stream_name, r.field_path, r.locale): r.description for r in rows}


def _overlay_field(field: dict[str, Any], stream_name: str,
                   overrides: dict[tuple[str, str, str], str]) -> None:
    """Resolve one field row in place: overlay the override, tag the origin.

    `description` carries English and `description_vi` Vietnamese; each resolves
    on its own, because an override is written in one language and the other
    keeps the connector default. `definition_origin` / `definition_origin_vi`
    tell the reader which layer the shown meaning came from.
    """
    path = field.get("path", "")
    en = overrides.get((stream_name, path, LOCALE_EN))
    vi = overrides.get((stream_name, path, LOCALE_VI))
    if en is not None:
        field["description"] = en
    if vi is not None:
        field["description_vi"] = vi
    field["definition_origin"] = (
        ORIGIN_USER if en is not None
        else ORIGIN_CONNECTOR if field.get("description") else None)
    field["definition_origin_vi"] = (
        ORIGIN_USER if vi is not None
        else ORIGIN_CONNECTOR if field.get("description_vi") else None)


async def apply_overrides(session: AsyncSession, source_id: uuid.UUID,
                          streams: list[Any]) -> None:
    """Overlay a source's overrides onto already-presented stream field trees.

    `streams` are `PipelineStreamView`s whose `fields` are plain dicts; each
    field gains its resolved meaning and origin. One query, then pure work.
    """
    overrides = await _overrides(session, source_id)
    for stream in streams:
        for field in stream.fields:
            _overlay_field(field, stream.name, overrides)


# ── edit ─────────────────────────────────────────────────────────────────────

async def set_description(session: AsyncSession, ctx: RequestContext, pipeline: Pipeline,
                          stream_name: str, path: str, locale: str, description: str) -> None:
    """Record a person's definition of one field, in one locale. Empty reverts.

    Only the meaning is editable. The path and type are the schema's, so an edit
    addressed to a stream or field the pipeline does not have is refused rather
    than stored against nothing. The override is the source's, not the
    pipeline's: every pipeline on the source reads it.
    """
    if locale not in LOCALES:
        raise ValidationError("Unknown language for a definition.",
                              code="DICTIONARY_UNKNOWN_LOCALE")
    stream = next((s for s in pipeline.streams if s.stream_name == stream_name), None)
    if stream is None:
        raise ValidationError("That stream is not part of this pipeline.",
                              code="DICTIONARY_UNKNOWN_STREAM")
    known = {f["path"] for f in schema_service.field_tree(stream.json_schema or {})}
    if path not in known:
        raise ValidationError("That field is not in the stream's schema.",
                              code="DICTIONARY_UNKNOWN_FIELD")
    text = (description or "").strip()
    if len(text) > MAX_DESCRIPTION:
        raise ValidationError(f"Keep the definition under {MAX_DESCRIPTION} characters.",
                              code="DICTIONARY_TOO_LONG")

    source = await session.get(Source, pipeline.source_id)
    existing = await session.scalar(select(SourceFieldDefinition).where(
        SourceFieldDefinition.source_id == source.id,
        SourceFieldDefinition.stream_name == stream_name,
        SourceFieldDefinition.field_path == path,
        SourceFieldDefinition.locale == locale,
    ))
    before = existing.description if existing else None
    now = utcnow()
    if not text:
        if existing:
            await session.delete(existing)
    elif existing:
        existing.description = text
        existing.updated_by = ctx.user_id
        existing.updated_at = now
    else:
        session.add(SourceFieldDefinition(
            workspace_id=pipeline.workspace_id, source_id=source.id,
            connector_key=source.connector_key, stream_name=stream_name,
            field_path=path, locale=locale, description=text,
            updated_by=ctx.user_id, created_at=now, updated_at=now,
        ))
    await audit.record(
        session, ctx, "pipeline.dictionary_edited",
        resource_type="PIPELINE", resource_id=pipeline.id, resource_name=pipeline.name,
        before={"stream": stream_name, "path": path, "locale": locale, "description": before},
        after={"stream": stream_name, "path": path, "locale": locale, "description": text or None},
    )
