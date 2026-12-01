"""Per-resource grants: who may do what on one pipeline, source or destination.

A grant's principal is a person or a team; its resource is one row or a
project. A grant on a PROJECT applies to every source, destination and
pipeline filed in that project (see `app.services.resource_access`).

One table for every resource type, so a second shareable type is a new value in
`resource_type`, not a second permission system.

`principal_type` + `principal_id` rather than a `user_id` column: a grant to a
team is a new principal type and a resolver branch, with no change to this
table. There is deliberately no foreign key on `principal_id` -- it points at
`users` today and would point at a teams table later -- so removing a person
from a workspace deletes their grants explicitly (`resource_access.revoke_all`).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin

RESOURCE_TYPES = ("PIPELINE", "SOURCE", "DESTINATION", "TRANSFORM", "PROJECT")
PRINCIPAL_TYPES = ("user", "team")


class Team(Base, TimestampMixin):
    """A named set of workspace members a grant can be given to at once."""

    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_team_ws_name"),)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (Index("ix_team_members_user", "workspace_id", "user_id"),)

    team_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    #: Denormalised from the team so "my teams here" is one indexed lookup.
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


class Project(Base, TimestampMixin):
    """A folder of sources, destinations and pipelines whose grants they inherit."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_project_ws_name"),)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class ResourceGrant(Base, TimestampMixin):
    __tablename__ = "resource_grants"
    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "principal_type", "principal_id",
                         name="uq_resource_grant_principal"),
        CheckConstraint(
            "resource_type IN ('PIPELINE','SOURCE','DESTINATION','TRANSFORM','PROJECT')",
            name="ck_resource_grant_type"),
        CheckConstraint("principal_type IN ('user','team')", name="ck_resource_grant_principal"),
        Index("ix_resource_grants_principal", "workspace_id", "principal_type",
              "principal_id", "resource_type"),
        Index("ix_resource_grants_resource", "resource_type", "resource_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(16), nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    principal_type: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    principal_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    #: Module actions on this one resource, e.g. ["view", "operate"].
    actions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
