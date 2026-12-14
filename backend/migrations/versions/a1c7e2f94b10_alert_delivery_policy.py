"""Alert delivery policy, outbound channels and a delivered-at stamp.

Alerts were raised in-app only, immediately on the first failure, and never
retracted when a pipeline healed. This adds three things the delivery policy
needs: a per-workspace mechanism per class of error (immediate vs confirm vs
off), a workspace-scoped outbound destination whose URL lives in the secret
store, and a `delivered_at` stamp on a notification so recovery can tell an
alert that went out from one that only ever lived in-app.

All additive. Existing notifications keep working; `delivered_at` is nullable;
policies and channels are seeded lazily per workspace the way alert rules
already are, so an installed database upgrades without a data backfill.

Revision ID: a1c7e2f94b10
Revises: b1f4c7d02e95
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1c7e2f94b10"
down_revision: str | None = "b1f4c7d02e95"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    # create_type=False: the types are created explicitly below, so the
    # columns that reference them must not also emit CREATE TYPE (that is a
    # DuplicateObject error on a fresh database).
    alert_class = postgresql.ENUM(
        "TRANSIENT", "CREDENTIAL", "CONFIG", "SCHEMA", "DESTINATION", "QUOTA",
        name="alert_class", create_type=False,
    )
    delivery_mode = postgresql.ENUM(
        "IMMEDIATE", "CONFIRM", "OFF", name="delivery_mode", create_type=False,
    )
    channel_kind = postgresql.ENUM(
        "WEBHOOK", name="notification_channel_kind", create_type=False,
    )
    postgresql.ENUM(
        "TRANSIENT", "CREDENTIAL", "CONFIG", "SCHEMA", "DESTINATION", "QUOTA",
        name="alert_class",
    ).create(bind, checkfirst=True)
    postgresql.ENUM(
        "IMMEDIATE", "CONFIRM", "OFF", name="delivery_mode",
    ).create(bind, checkfirst=True)
    postgresql.ENUM(
        "WEBHOOK", name="notification_channel_kind",
    ).create(bind, checkfirst=True)

    # `severity` already exists (used by notifications); reference it, do not
    # recreate it.
    severity = postgresql.ENUM(name="severity", create_type=False)

    op.add_column(
        "notifications",
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "notification_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("alert_class", alert_class, nullable=False),
        sa.Column(
            "delivery_mode", delivery_mode, nullable=False,
            server_default="IMMEDIATE",
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index(
        "ix_notification_policies_ws_class", "notification_policies",
        ["workspace_id", "alert_class"], unique=True,
    )

    op.create_table(
        "notification_channels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("kind", channel_kind, nullable=False, server_default="WEBHOOK"),
        sa.Column("secret_ref", sa.String(length=255), nullable=False),
        sa.Column("min_severity", severity, nullable=False, server_default="ERROR"),
        sa.Column("send_recovery", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_delivery_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index(
        "ix_notification_channels_ws", "notification_channels", ["workspace_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index("ix_notification_channels_ws", table_name="notification_channels")
    op.drop_table("notification_channels")
    op.drop_index("ix_notification_policies_ws_class", table_name="notification_policies")
    op.drop_table("notification_policies")
    op.drop_column("notifications", "delivered_at")

    for name in ("notification_channel_kind", "delivery_mode", "alert_class"):
        postgresql.ENUM(name=name).drop(bind, checkfirst=True)
