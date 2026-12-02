"""The data dictionary: a source's own wording of its fields.

WHY. A pipeline's schema view lists every field but says nothing about what a
field means. The default meaning ships with the connector (authored at the
`Stream` layer, read from each stream's JSON schema, stored in no table). This
revision adds the one place a person's *override* lives: scoped to a source, so
every pipeline on that source sees it, and to a locale, so an edit stays in the
language it was written in. The other locale falls back to the connector
default. See `app/models/dictionary.py`.

Additive only -- one new table, nothing existing is altered, and nothing on the
sync path reads it.

Revision ID: b1f4c7d02e95
Revises: a7c3e91f5b24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b1f4c7d02e95"
down_revision: str | None = "a7c3e91f5b24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "source_field_definitions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_key", sa.String(length=120), nullable=False),
        sa.Column("stream_name", sa.String(length=255), nullable=False),
        sa.Column("field_path", sa.String(length=500), nullable=False),
        sa.Column("locale", sa.String(length=8), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_source_field_definition", "source_field_definitions",
        ["source_id", "stream_name", "field_path", "locale"], unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_source_field_definition", table_name="source_field_definitions")
    op.drop_table("source_field_definitions")
