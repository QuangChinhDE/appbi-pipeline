"""Authority becomes actions granted to a person; roles are dropped.

WHY. A role used to decide what somebody may do. The product now grants
actions directly -- User x Scope x Resource x Action -- so this revision:

1. stores a complete action map on every workspace membership and an action
   list on every organisation membership;
2. drops the `role` columns and their enum types: nothing reads a role;
3. adds `access_mode` (default `inherit`) to pipelines, sources and
   destinations, and the `resource_grants` table.

No installation had real users when this shipped, so existing rows are not
carried over action for action: a workspace OWNER/PLATFORM_ADMIN seat becomes a
full seat, every other seat becomes view-only, and an ORG_OWNER/ORG_ADMIN
becomes an organisation holder of every action. An administrator re-grants
anything else from the People screens.

The downgrade refuses while any resource is restricted or any grant exists:
dropping them would make a restricted resource visible to its whole workspace.

Revision ID: d4e8a2b61f07
Revises: c3a58f1d97e4
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4e8a2b61f07"
down_revision: str | None = "c3a58f1d97e4"
branch_labels = None
depends_on = None

FULL_SEAT = {
    "alerts": ["create", "delete", "edit", "operate", "view"],
    "audit": ["view"],
    "connectors": ["create", "delete", "edit", "manage_credentials", "operate", "view"],
    "destinations": ["create", "delete", "edit", "manage_access", "manage_credentials",
                     "operate", "view"],
    "members": ["create", "delete", "edit", "view"],
    "monitoring": ["operate", "view", "view_data"],
    "pipelines": ["create", "delete", "edit", "manage_access", "operate", "reset", "view",
                  "view_data"],
    "settings": ["edit", "view"],
    "sources": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate",
                "view"],
    "transforms": ["create", "delete", "edit", "manage_access", "operate", "reset", "view",
                   "view_data"],
}
VIEW_SEAT = {module: ["view"] for module in FULL_SEAT}
ORG_FULL = ["access_all_workspaces", "admin", "create", "delete", "edit", "view"]

ROLES = ("OWNER", "PLATFORM_ADMIN", "DATA_ADMIN", "CONNECTOR_DEV", "OPERATOR", "ANALYST",
         "AUDITOR")
ORG_ROLES = ("ORG_OWNER", "ORG_ADMIN", "ORG_MEMBER")


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column("organization_memberships", sa.Column(
        "actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
        server_default=sa.text("'[]'::jsonb")))
    bind.execute(sa.text(
        "UPDATE organization_memberships SET actions = CAST(:a AS jsonb) "
        "WHERE role::text IN ('ORG_OWNER', 'ORG_ADMIN')"), {"a": json.dumps(ORG_FULL)})
    bind.execute(sa.text(
        "UPDATE organization_memberships SET actions = '[\"view\"]'::jsonb "
        "WHERE role::text NOT IN ('ORG_OWNER', 'ORG_ADMIN')"))
    op.drop_column("organization_memberships", "role")
    op.execute("DROP TYPE IF EXISTS org_role")

    bind.execute(sa.text(
        "UPDATE memberships SET permissions = CAST(:p AS jsonb) "
        "WHERE role::text IN ('OWNER', 'PLATFORM_ADMIN')"), {"p": json.dumps(FULL_SEAT)})
    bind.execute(sa.text(
        "UPDATE memberships SET permissions = CAST(:p AS jsonb) "
        "WHERE role::text NOT IN ('OWNER', 'PLATFORM_ADMIN')"), {"p": json.dumps(VIEW_SEAT)})
    op.alter_column("memberships", "permissions", nullable=False,
                    server_default=sa.text("'{}'::jsonb"))
    op.drop_column("memberships", "role")
    op.execute("DROP TYPE IF EXISTS member_role")

    for table in ("pipelines", "sources", "destinations"):
        op.add_column(table, sa.Column("access_mode", sa.String(16), nullable=False,
                                       server_default="inherit"))

    op.create_table(
        "resource_grants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_type", sa.String(16), nullable=False),
        sa.Column("resource_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("principal_type", sa.String(16), nullable=False),
        sa.Column("principal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("granted_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.UniqueConstraint("resource_type", "resource_id", "principal_type", "principal_id",
                            name="uq_resource_grant_principal"),
        sa.CheckConstraint(
            "resource_type IN ('PIPELINE','SOURCE','DESTINATION','TRANSFORM')",
            name="ck_resource_grant_type"),
        sa.CheckConstraint("principal_type IN ('user')", name="ck_resource_grant_principal"),
    )
    op.create_index("ix_resource_grants_principal", "resource_grants",
                    ["workspace_id", "principal_type", "principal_id", "resource_type"])
    op.create_index("ix_resource_grants_resource", "resource_grants",
                    ["resource_type", "resource_id"])


def downgrade() -> None:
    bind = op.get_bind()
    restricted = sum(
        bind.execute(sa.text(f"SELECT count(*) FROM {t} WHERE access_mode <> 'inherit'")).scalar()
        for t in ("pipelines", "sources", "destinations"))
    grants = bind.execute(sa.text("SELECT count(*) FROM resource_grants")).scalar()
    if restricted or grants:
        raise RuntimeError(
            f"Refusing to downgrade: {restricted} restricted resource(s) and {grants} "
            "grant(s) exist. Dropping them would make restricted resources visible to the "
            "whole workspace. Set them back to inherit and revoke the grants first.")

    op.drop_index("ix_resource_grants_resource", table_name="resource_grants")
    op.drop_index("ix_resource_grants_principal", table_name="resource_grants")
    op.drop_table("resource_grants")
    for table in ("pipelines", "sources", "destinations"):
        op.drop_column(table, "access_mode")

    # The previous release resolves a stored map over its role's preset, so a
    # narrow role plus the stored map keeps everybody at what they held.
    member_role = postgresql.ENUM(*ROLES, name="member_role")
    member_role.create(bind)
    op.add_column("memberships", sa.Column("role", member_role, nullable=True))
    bind.execute(sa.text(
        "UPDATE memberships SET role = CASE WHEN permissions->'members' ? 'edit' "
        "THEN 'OWNER'::member_role ELSE 'AUDITOR'::member_role END"))
    op.alter_column("memberships", "role", nullable=False)
    op.alter_column("memberships", "permissions", nullable=True, server_default=None)

    org_role = postgresql.ENUM(*ORG_ROLES, name="org_role")
    org_role.create(bind)
    op.add_column("organization_memberships", sa.Column("role", org_role, nullable=True))
    # Never widen: only someone already reaching every workspace comes back as
    # an administrator role.
    bind.execute(sa.text(
        "UPDATE organization_memberships SET role = CASE "
        "WHEN NOT actions ? 'access_all_workspaces' THEN 'ORG_MEMBER'::org_role "
        "WHEN actions ? 'delete' AND actions ? 'admin' THEN 'ORG_OWNER'::org_role "
        "ELSE 'ORG_ADMIN'::org_role END"))
    op.alter_column("organization_memberships", "role", nullable=False)
    op.drop_column("organization_memberships", "actions")
