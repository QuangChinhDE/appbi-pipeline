"""Teams, projects, and closed-by-default workspaces.

WHY. A pilot team needs each person to see only what they were given: their
own pipelines, plus the sources and destinations shared with them. With every
new row starting `inherit`, the only way to get there was restricting each row
by hand -- and every row created afterwards leaked back out. This revision
adds the three pieces that make "closed by default, opened by grant" workable:

1. `workspaces.restrict_new_resources` (default false): new sources,
   destinations and pipelines start restricted, granted to their creator.
2. `teams` + `team_members`, and `team` as a grant principal, so access is
   given to a group once instead of to each person.
3. `projects` + `project_id` on sources, destinations and pipelines, and
   `PROJECT` as a grant resource: a grant on a project applies to every row
   filed in it.

Additive only. Every existing row keeps `inherit`, no project and no team, so
nobody's access changes until an administrator turns something on.

The downgrade refuses while any team or project grant exists or any row is
filed in a project: dropping them would silently remove access people rely on,
or make filed rows lose the grants that let their owners see them.

Revision ID: a7c3e91f5b24
Revises: d4e8a2b61f07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c3e91f5b24"
down_revision: str | None = "d4e8a2b61f07"
branch_labels = None
depends_on = None

FILED = ("sources", "destinations", "pipelines")


def upgrade() -> None:
    op.add_column("workspaces", sa.Column(
        "restrict_new_resources", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_table(
        "teams",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "name", name="uq_team_ws_name"),
    )
    op.create_index("ix_teams_workspace_id", "teams", ["workspace_id"])
    op.create_table(
        "team_members",
        sa.Column("team_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_team_members_user", "team_members", ["workspace_id", "user_id"])

    op.create_table(
        "projects",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "name", name="uq_project_ws_name"),
    )
    op.create_index("ix_projects_workspace_id", "projects", ["workspace_id"])
    for table in FILED:
        op.add_column(table, sa.Column(
            "project_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True))
        op.create_index(f"ix_{table}_project_id", table, ["project_id"])

    op.drop_constraint("ck_resource_grant_type", "resource_grants", type_="check")
    op.create_check_constraint(
        "ck_resource_grant_type", "resource_grants",
        "resource_type IN ('PIPELINE','SOURCE','DESTINATION','TRANSFORM','PROJECT')")
    op.drop_constraint("ck_resource_grant_principal", "resource_grants", type_="check")
    op.create_check_constraint(
        "ck_resource_grant_principal", "resource_grants", "principal_type IN ('user','team')")


def downgrade() -> None:
    bind = op.get_bind()
    in_use = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM resource_grants "
        "        WHERE principal_type = 'team' OR resource_type = 'PROJECT')"
        " + (SELECT count(*) FROM sources WHERE project_id IS NOT NULL)"
        " + (SELECT count(*) FROM destinations WHERE project_id IS NOT NULL)"
        " + (SELECT count(*) FROM pipelines WHERE project_id IS NOT NULL)")).scalar()
    if in_use:
        raise RuntimeError(
            f"{in_use} team/project grants or filed rows exist; remove them before "
            "downgrading, or the access they carry is lost silently.")

    op.drop_constraint("ck_resource_grant_principal", "resource_grants", type_="check")
    op.create_check_constraint(
        "ck_resource_grant_principal", "resource_grants", "principal_type IN ('user')")
    op.drop_constraint("ck_resource_grant_type", "resource_grants", type_="check")
    op.create_check_constraint(
        "ck_resource_grant_type", "resource_grants",
        "resource_type IN ('PIPELINE','SOURCE','DESTINATION','TRANSFORM')")
    for table in FILED:
        op.drop_index(f"ix_{table}_project_id", table_name=table)
        op.drop_column(table, "project_id")
    op.drop_index("ix_projects_workspace_id", table_name="projects")
    op.drop_table("projects")
    op.drop_index("ix_team_members_user", table_name="team_members")
    op.drop_table("team_members")
    op.drop_index("ix_teams_workspace_id", table_name="teams")
    op.drop_table("teams")
    op.drop_column("workspaces", "restrict_new_resources")
