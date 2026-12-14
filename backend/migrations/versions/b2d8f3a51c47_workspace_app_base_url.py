"""Remember the external base URL a workspace is reached on.

A worker that sends a notification has no HTTP request, so it cannot know which
host an operator uses to reach the app -- localhost in dev, a forwarded domain
in production. Rather than make someone configure that by hand, the base URL is
learned from requests and stored here; delivery deep-links back to it.

Additive and nullable: existing workspaces upgrade without a backfill and fall
back to `frontend_base_url` until a request fills this in.

Revision ID: b2d8f3a51c47
Revises: a1c7e2f94b10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b2d8f3a51c47"
down_revision: str | None = "a1c7e2f94b10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("app_base_url", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "app_base_url")
