"""What each field of a stream means -- the data dictionary overrides.

A field's meaning resolves from the first source that has one, per display
locale:

1. ``USER``      -- a person's override, stored here. Scoped to one *source*,
                    because a workspace's wording of its own business data is
                    not another workspace's to read, and in one *locale*,
                    because an edit is written in whatever language the person
                    was reading.
2. ``CONNECTOR`` -- the ``description`` / ``description_vi`` the connector ships
                    in the field's JSON-schema property. Authored once at the
                    ``Stream`` layer, shared by every workspace, stored in no
                    table: a connector update corrects it everywhere at once.
3. none          -- nothing defines the field yet.

Only the USER layer lives here. Nothing on the sync path reads this table: no
run, schedule, discover or engine call touches it, so a fault here costs the
field-meaning cell and nothing else.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

ORIGIN_USER = "USER"
ORIGIN_CONNECTOR = "CONNECTOR"


class SourceFieldDefinition(Base):
    __tablename__ = "source_field_definitions"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    #: Denormalised from the source, so a later workspace-wide catalogue can
    #: read every override of a connector without joining through sources.
    connector_key: Mapped[str] = mapped_column(String(120), nullable=False)
    stream_name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Dotted route as `schema_service.field_tree` emits it.
    field_path: Mapped[str] = mapped_column(String(500), nullable=False)
    #: `en` or `vi`. The other locale falls back to the connector default.
    locale: Mapped[str] = mapped_column(String(8), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        # One override per source field and locale.
        Index("uq_source_field_definition", "source_id", "stream_name",
              "field_path", "locale", unique=True),
    )
