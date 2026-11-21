"""Per-resource grants: who may do what on one pipeline, source or destination.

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

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin

RESOURCE_TYPES = ("PIPELINE", "SOURCE", "DESTINATION", "TRANSFORM")
PRINCIPAL_TYPES = ("user",)


class ResourceGrant(Base, TimestampMixin):
    __tablename__ = "resource_grants"
    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "principal_type", "principal_id",
                         name="uq_resource_grant_principal"),
        CheckConstraint(
            "resource_type IN ('PIPELINE','SOURCE','DESTINATION','TRANSFORM')",
            name="ck_resource_grant_type"),
        CheckConstraint("principal_type IN ('user')", name="ck_resource_grant_principal"),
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
