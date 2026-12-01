"""Seed, or remove, the people and rows `frontend/e2e/access-live.spec.ts` drives.

    docker compose exec -T -e E2E_PASSWORD=... api python - seed  < backend/scripts/e2e_access_seed.py
    docker compose exec -T api python - clean < backend/scripts/e2e_access_seed.py

`seed` makes one organisation and workspace of its own (never the demo one),
an administrator, Alice and Bob with the given password, and a source and a
destination Alice created while the workspace keeps new rows private. It
prints the ids as one JSON line. `clean` deletes every organisation it made,
and everything inside them, so a run leaves nothing behind.

The password comes from the environment and is never written anywhere.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

from sqlalchemy import delete, select

from app.core.context import RequestContext
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models.access import Project, ResourceGrant, Team
from app.models.identity import Membership, Organization, OrganizationMembership, User, Workspace
from app.models.integration import Destination, Pipeline, Source
from app.services import resource_access as ra

PREFIX = "e2e-access-"
EMAIL_DOMAIN = "e2e-access.example.com"
ROWS = {
    "sources": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate", "view"],
    "destinations": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate",
                     "view"],
    "pipelines": ["create", "delete", "edit", "manage_access", "operate", "reset", "view",
                  "view_data"],
    "monitoring": ["view"],
    # Can read settings, so the private-by-default switch is seen but locked.
    "settings": ["view"],
}
ADMIN = {**ROWS, "members": ["create", "delete", "edit", "view"], "settings": ["edit", "view"]}


async def seed() -> None:
    password = os.environ["E2E_PASSWORD"]
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as session:
        org = Organization(name=f"E2E access {tag}", slug=f"{PREFIX}{tag}")
        session.add(org)
        await session.flush()
        ws = Workspace(organization_id=org.id, name=f"E2E access {tag}", slug=f"{PREFIX}{tag}",
                       restrict_new_resources=True)
        session.add(ws)
        await session.flush()
        out = {"workspace_id": str(ws.id), "tag": tag}
        people = {}
        for name, perms in (("admin", ADMIN), ("alice", ROWS), ("bob", ROWS)):
            user = User(email=f"{name}.{tag}@{EMAIL_DOMAIN}", full_name=f"{name.title()} {tag}",
                        password_hash=hash_password(password), password_change_required=False)
            session.add(user)
            await session.flush()
            session.add(OrganizationMembership(organization_id=org.id, user_id=user.id,
                                               actions=["view"]))
            session.add(Membership(workspace_id=ws.id, user_id=user.id, permissions=perms))
            people[name] = (user, perms)
            out[f"{name}_email"] = user.email
        await session.flush()

        alice, perms = people["alice"]
        ctx = RequestContext(user_id=alice.id, workspace_id=ws.id, trace_id="e2e-seed",
                             organization_id=org.id,
                             workspace_settings={"restrict_new_resources": True},
                             permission_overrides=perms)
        for model, kind, name in ((Source, "SOURCE", "Alice source"),
                                  (Destination, "DESTINATION", "Alice destination")):
            row = model(workspace_id=ws.id, name=f"{name} {tag}", created_by=alice.id,
                        connector_key="source-faker" if model is Source else "destination-postgres")
            session.add(row)
            await session.flush()
            await ra.on_create(session, ctx, ra.KINDS[kind], row)
            out[kind.lower() + "_id"] = str(row.id)
            out[kind.lower() + "_name"] = row.name
        await session.commit()
    print(json.dumps(out))


async def clean() -> None:
    async with SessionLocal() as session:
        orgs = (await session.scalars(select(Organization).where(
            Organization.slug.like(f"{PREFIX}%")))).all()
        for org in orgs:
            ws_ids = list((await session.scalars(select(Workspace.id).where(
                Workspace.organization_id == org.id))).all())
            for model in (ResourceGrant, Team, Project, Pipeline, Source, Destination, Membership):
                await session.execute(delete(model).where(model.workspace_id.in_(ws_ids)))
            await session.execute(delete(Workspace).where(Workspace.id.in_(ws_ids)))
            await session.execute(delete(OrganizationMembership).where(
                OrganizationMembership.organization_id == org.id))
            await session.delete(org)
        await session.execute(delete(User).where(User.email.like(f"%@{EMAIL_DOMAIN}")))
        await session.commit()
    print(json.dumps({"removed_organisations": len(orgs)}))


if __name__ == "__main__":
    asyncio.run(seed() if sys.argv[1:] == ["seed"] else clean())
