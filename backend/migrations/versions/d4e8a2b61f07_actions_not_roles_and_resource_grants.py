"""Authority becomes actions granted to a person; per-resource grants.

WHY. A role used to decide what somebody may do: a membership with no stored
map resolved through `PRESETS[role]` on every request, and an organisation role
decided organisation authority. The product now grants actions directly --
User x Scope x Resource x Action -- so this revision:

1. writes into every `memberships.permissions` the complete map that row
   *already* resolved to (the role's preset, with any stored module winning),
   so the role stops being consulted and nobody's authority moves;
2. writes `organization_memberships.actions` from the organisation role, with
   `access_all_workspaces` where ORG_OWNER/ORG_ADMIN already implied it;
3. adds `manage_access` on sources/destinations/pipelines/transforms for
   people holding `members: edit` -- they could already rewrite everybody's
   permissions, so this hands out nothing new -- and to nobody else;
4. adds `access_mode` (default `inherit`, i.e. today's behaviour) to
   pipelines, sources and destinations, and the `resource_grants` table.

The preset table and level ladder are FROZEN below as they stood at this
revision, rather than imported from `app`: a migration must mean the same thing
when it runs a year from now, after the templates have moved on.

`role` columns become nullable and are no longer read. They are kept, and
filled by the downgrade, so the previous release can run again.

DOWNGRADE FAILS CLOSED. Dropping `access_mode` and `resource_grants` would turn
every restricted resource public in its workspace. The downgrade therefore
refuses while any resource is restricted or any grant exists; an administrator
sets those back to inherit first, which is audited.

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

#: `PRESETS` at revision c3a58f1d97e4, role -> module -> actions.
PRESETS: dict[str, dict[str, list[str]]] = json.loads(r"""{
 "ANALYST": {
  "alerts": [
   "view"
  ],
  "audit": [],
  "connectors": [
   "view"
  ],
  "destinations": [
   "view"
  ],
  "members": [],
  "monitoring": [
   "view"
  ],
  "pipelines": [
   "view"
  ],
  "settings": [
   "view"
  ],
  "sources": [
   "view"
  ],
  "transforms": [
   "view",
   "view_data"
  ]
 },
 "AUDITOR": {
  "alerts": [
   "view"
  ],
  "audit": [
   "view"
  ],
  "connectors": [
   "view"
  ],
  "destinations": [
   "view"
  ],
  "members": [
   "view"
  ],
  "monitoring": [
   "view"
  ],
  "pipelines": [
   "view"
  ],
  "settings": [
   "view"
  ],
  "sources": [
   "view"
  ],
  "transforms": [
   "view"
  ]
 },
 "CONNECTOR_DEV": {
  "alerts": [],
  "audit": [],
  "connectors": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "destinations": [
   "view"
  ],
  "members": [],
  "monitoring": [
   "view"
  ],
  "pipelines": [
   "view"
  ],
  "settings": [
   "view"
  ],
  "sources": [
   "view"
  ],
  "transforms": []
 },
 "DATA_ADMIN": {
  "alerts": [
   "create",
   "delete",
   "edit",
   "operate",
   "view"
  ],
  "audit": [
   "view"
  ],
  "connectors": [
   "view"
  ],
  "destinations": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "members": [
   "view"
  ],
  "monitoring": [
   "operate",
   "view",
   "view_data"
  ],
  "pipelines": [
   "create",
   "delete",
   "edit",
   "operate",
   "view",
   "view_data"
  ],
  "settings": [
   "edit",
   "view"
  ],
  "sources": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "transforms": [
   "create",
   "delete",
   "edit",
   "operate",
   "view",
   "view_data"
  ]
 },
 "OPERATOR": {
  "alerts": [
   "operate",
   "view"
  ],
  "audit": [],
  "connectors": [
   "view"
  ],
  "destinations": [
   "operate",
   "view"
  ],
  "members": [],
  "monitoring": [
   "operate",
   "view",
   "view_data"
  ],
  "pipelines": [
   "operate",
   "view"
  ],
  "settings": [
   "view"
  ],
  "sources": [
   "operate",
   "view"
  ],
  "transforms": [
   "operate",
   "view"
  ]
 },
 "OWNER": {
  "alerts": [
   "create",
   "delete",
   "edit",
   "operate",
   "view"
  ],
  "audit": [
   "view"
  ],
  "connectors": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "destinations": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "members": [
   "create",
   "delete",
   "edit",
   "view"
  ],
  "monitoring": [
   "operate",
   "view",
   "view_data"
  ],
  "pipelines": [
   "create",
   "delete",
   "edit",
   "operate",
   "reset",
   "view",
   "view_data"
  ],
  "settings": [
   "edit",
   "view"
  ],
  "sources": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "transforms": [
   "create",
   "delete",
   "edit",
   "operate",
   "reset",
   "view",
   "view_data"
  ]
 },
 "PLATFORM_ADMIN": {
  "alerts": [
   "create",
   "delete",
   "edit",
   "operate",
   "view"
  ],
  "audit": [
   "view"
  ],
  "connectors": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "destinations": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "members": [
   "create",
   "delete",
   "edit",
   "view"
  ],
  "monitoring": [
   "operate",
   "view",
   "view_data"
  ],
  "pipelines": [
   "create",
   "delete",
   "edit",
   "operate",
   "reset",
   "view",
   "view_data"
  ],
  "settings": [
   "edit",
   "view"
  ],
  "sources": [
   "create",
   "delete",
   "edit",
   "manage_credentials",
   "operate",
   "view"
  ],
  "transforms": [
   "create",
   "delete",
   "edit",
   "operate",
   "reset",
   "view",
   "view_data"
  ]
 }
}""")

#: `MODULE_ACTIONS` at revision c3a58f1d97e4 (before `manage_access`).
VOCAB: dict[str, list[str]] = json.loads(r"""{
 "alerts": [
  "create",
  "delete",
  "edit",
  "operate",
  "view"
 ],
 "audit": [
  "view"
 ],
 "connectors": [
  "create",
  "delete",
  "edit",
  "manage_credentials",
  "operate",
  "view"
 ],
 "destinations": [
  "create",
  "delete",
  "edit",
  "manage_credentials",
  "operate",
  "view"
 ],
 "members": [
  "create",
  "delete",
  "edit",
  "view"
 ],
 "monitoring": [
  "operate",
  "view",
  "view_data"
 ],
 "pipelines": [
  "create",
  "delete",
  "edit",
  "operate",
  "reset",
  "view",
  "view_data"
 ],
 "settings": [
  "edit",
  "view"
 ],
 "sources": [
  "create",
  "delete",
  "edit",
  "manage_credentials",
  "operate",
  "view"
 ],
 "transforms": [
  "create",
  "delete",
  "edit",
  "operate",
  "reset",
  "view",
  "view_data"
 ]
}""")

LADDER = {"none": set(), "view": {"view"}, "operate": {"view", "operate"},
          "edit": {"view", "operate", "create", "edit"}}
RESOURCE_MODULES = ("sources", "destinations", "pipelines", "transforms")
ORG = {
    "ORG_OWNER": ["access_all_workspaces", "admin", "create", "delete", "edit", "view"],
    "ORG_ADMIN": ["access_all_workspaces", "admin", "create", "edit", "view"],
    "ORG_MEMBER": ["view"],
}


def _stored_actions(module: str, raw) -> set[str]:
    """The old `_as_actions`: a level name or a list, kept to the vocabulary."""
    vocab = set(VOCAB[module])
    if isinstance(raw, str):
        return vocab if raw == "full" else LADDER.get(raw, set()) & vocab
    if isinstance(raw, list):
        return {str(a) for a in raw} & vocab
    return set()


def materialise(role: str | None, overrides: dict | None) -> dict[str, list[str]]:
    """The old `effective(role, overrides)`, plus manage_access for admins."""
    perms = {m: set(PRESETS.get(role or "", {}).get(m, [])) for m in VOCAB}
    for module, raw in (overrides or {}).items():
        if module in VOCAB:
            perms[module] = _stored_actions(module, raw)
    if "edit" in perms["members"]:
        for module in RESOURCE_MODULES:
            if "view" in perms[module]:
                perms[module].add("manage_access")
    return {m: sorted(a) for m, a in perms.items()}


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column("organization_memberships", sa.Column(
        "actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
        server_default=sa.text("'[]'::jsonb")))
    for row in bind.execute(sa.text("SELECT id, role FROM organization_memberships")).all():
        bind.execute(
            sa.text("UPDATE organization_memberships SET actions = CAST(:a AS jsonb) WHERE id = :i"),
            {"a": json.dumps(ORG.get(row.role, [])), "i": row.id})
    op.alter_column("organization_memberships", "role", nullable=True)

    for row in bind.execute(sa.text("SELECT id, role, permissions FROM memberships")).all():
        bind.execute(
            sa.text("UPDATE memberships SET permissions = CAST(:p AS jsonb) WHERE id = :i"),
            {"p": json.dumps(materialise(row.role, row.permissions)), "i": row.id})
    op.alter_column("memberships", "permissions", nullable=False,
                    server_default=sa.text("'{}'::jsonb"))
    op.alter_column("memberships", "role", nullable=True)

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


def _legacy_role(perms: dict | None) -> str:
    return "OWNER" if "edit" in (perms or {}).get("members", []) else "AUDITOR"


def _legacy_org_role(actions: list | None) -> str:
    held = set(actions or [])
    # The old ORG_ADMIN and ORG_OWNER both reached every workspace, so only
    # someone who already holds `access_all_workspaces` may be written back as
    # one: the downgrade must never widen anybody's reach.
    if "access_all_workspaces" not in held:
        return "ORG_MEMBER"
    if {"delete", "admin"} <= held:
        return "ORG_OWNER"
    return "ORG_ADMIN"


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

    # A complete stored map wins over any preset under the old resolver, so the
    # role written back changes nothing the person can do. `manage_access` is
    # dropped by the old resolver as an unknown action, i.e. it only narrows.
    for row in bind.execute(sa.text("SELECT id, role, permissions FROM memberships")).all():
        if row.role is None:
            bind.execute(sa.text("UPDATE memberships SET role = :r WHERE id = :i"),
                         {"r": _legacy_role(row.permissions), "i": row.id})
    op.alter_column("memberships", "role", nullable=False)
    op.alter_column("memberships", "permissions", nullable=True, server_default=None)

    for row in bind.execute(sa.text("SELECT id, actions FROM organization_memberships")).all():
        bind.execute(sa.text("UPDATE organization_memberships SET role = :r WHERE id = :i"),
                     {"r": _legacy_org_role(row.actions), "i": row.id})
    op.alter_column("organization_memberships", "role", nullable=False)
    op.drop_column("organization_memberships", "actions")
