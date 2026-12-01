"""Live check of the teams / projects / private-by-default HTTP surface.

Run inside the api container against a migrated database:

    docker compose exec -T api python - < backend/scripts/check_access_http.py

Drives the real routes (validation, router, service, commit) in-process. The
session is bound to one outer transaction with savepoints, so every router
`commit()` lands in a savepoint and the outer rollback at the end leaves
nothing behind. Authentication is replaced by a fixed context per caller --
this checks authorisation, not sign-in.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.context import RequestContext
from app.core.db import get_engine
from app.main import app
from app.models.identity import Membership, Organization, User, Workspace
from app.models.integration import Destination, Source
from app.services import resource_access as ra

ROWS = {
    "sources": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate", "view"],
    "destinations": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate",
                     "view"],
    "pipelines": ["create", "delete", "edit", "manage_access", "operate", "reset", "view",
                  "view_data"],
}
ADMIN = {**ROWS, "members": ["create", "delete", "edit", "view"], "settings": ["edit", "view"]}
passed = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global passed
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if not ok and detail else ""))
    if not ok:
        raise SystemExit(1)
    passed += 1


async def main() -> None:
    engine = get_engine()
    async with engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False,
                               join_transaction_mode="create_savepoint")
        tag = uuid.uuid4().hex[:8]
        org = Organization(name=f"http-check {tag}", slug=f"http-check-{tag}")
        session.add(org)
        await session.flush()
        ws = Workspace(organization_id=org.id, name=f"http-check {tag}", slug=f"http-check-{tag}")
        session.add(ws)
        await session.flush()
        people = {}
        for name, perms in (("admin", ADMIN), ("alice", ROWS), ("bob", ROWS)):
            user = User(email=f"{name}.{tag}@access-check.invalid", full_name=name.title())
            session.add(user)
            await session.flush()
            session.add(Membership(workspace_id=ws.id, user_id=user.id, permissions=perms))
            people[name] = (user, perms)
        await session.flush()

        caller = {"name": "admin"}

        async def ctx_override() -> RequestContext:
            user, perms = people[caller["name"]]
            await session.refresh(ws)
            return RequestContext(user_id=user.id, workspace_id=ws.id, trace_id="http-check",
                                  organization_id=org.id, email=user.email,
                                  workspace_settings={
                                      "restrict_new_resources": ws.restrict_new_resources},
                                  permission_overrides=perms)

        async def session_override():
            yield session

        app.dependency_overrides[deps.request_context] = ctx_override
        app.dependency_overrides[deps.get_session] = session_override
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                   base_url="http://check/api/v1")
        try:
            def as_(name):
                caller["name"] = name
                return client

            r = await as_("alice").patch("/workspace/settings", json={"restrict_new_resources": True})
            check("a non-admin cannot turn on private-by-default", r.status_code == 403, r.status_code)
            r = await as_("admin").patch("/workspace/settings", json={"restrict_new_resources": True})
            check("an admin turns it on", r.status_code == 200 and r.json()["restrict_new_resources"],
                  r.text[:200])

            async def make(model, who, name):
                user, _ = people[who]
                row = model(workspace_id=ws.id, name=f"{name} {tag}", created_by=user.id,
                            connector_key="x")
                session.add(row)
                await session.flush()
                caller["name"] = who
                await ra.on_create(session, await ctx_override(), ra.KINDS[
                    "SOURCE" if model is Source else "DESTINATION"], row)
                await session.flush()
                return row

            s_a = await make(Source, "alice", "S_A")
            d_a = await make(Destination, "alice", "D_A")

            r = await as_("bob").get(f"/sources/{s_a.id}")
            check("another member gets 404 on a private source", r.status_code == 404, r.status_code)
            r = await as_("alice").get(f"/sources/{s_a.id}")
            check("its creator reads it", r.status_code == 200, r.status_code)
            names = [s["name"] for s in (await as_("bob").get("/sources")).json().get("items", [])]
            check("it is not in another member's list", f"S_A {tag}" not in names, names)

            # teams
            r = await as_("alice").post("/teams", json={"name": "nope"})
            check("a non-admin cannot create a team", r.status_code == 403, r.status_code)
            r = await as_("admin").post("/teams", json={"name": f"Pilot {tag}"})
            check("an admin creates a team", r.status_code == 201, r.text[:200])
            team_id = r.json()["id"]
            r = await as_("admin").patch(f"/teams/{team_id}", json={"name": f"Pilot2 {tag}"})
            check("renaming a team returns that one team",
                  r.status_code == 200 and r.json().get("id") == team_id
                  and r.json()["name"] == f"Pilot2 {tag}", r.text[:200])
            r = await as_("admin").put(f"/teams/{team_id}/members",
                                       json={"user_ids": [str(people["bob"][0].id)]})
            check("setting members returns that one team with them",
                  r.status_code == 200 and r.json().get("id") == team_id
                  and [m["email"] for m in r.json()["members"]] == [people["bob"][0].email],
                  r.text[:200])
            r = await as_("admin").post("/teams", json={"name": f"Pilot2 {tag}"})
            check("a duplicate team name is a 409", r.status_code == 409, r.status_code)

            r = await as_("alice").get(f"/resources/SOURCE/{s_a.id}/access/team-candidates")
            check("the creator can pick teams to share with",
                  r.status_code == 200 and any(t["id"] == team_id for t in r.json()), r.text[:200])
            r = await as_("alice").put(f"/resources/SOURCE/{s_a.id}/access/team-grants/{team_id}",
                                       json={"actions": ["view"]})
            check("the creator grants the team view",
                  r.status_code == 200 and any(g["team_id"] == team_id for g in r.json()["grants"]),
                  r.text[:200])
            r = await as_("bob").get(f"/sources/{s_a.id}")
            check("a team member now reads it", r.status_code == 200, r.status_code)
            r = await as_("bob").put(f"/resources/SOURCE/{s_a.id}/access/team-grants/{team_id}",
                                     json={"actions": ["view", "edit"]})
            check("a team member without manage_access cannot widen it",
                  r.status_code in (403, 404), r.status_code)
            r = await as_("alice").delete(f"/resources/SOURCE/{s_a.id}/access/team-grants/{team_id}")
            check("the creator revokes the team grant", r.status_code == 204, r.status_code)
            r = await as_("bob").get(f"/sources/{s_a.id}")
            check("...and the member loses it", r.status_code == 404, r.status_code)

            # projects
            r = await as_("admin").post("/projects", json={"name": f"Finance {tag}"})
            check("an admin creates a project", r.status_code == 201, r.text[:200])
            project_id = r.json()["id"]
            r = await as_("alice").put(f"/resources/DESTINATION/{d_a.id}/project",
                                       json={"project_id": project_id})
            check("a non-admin cannot file a row", r.status_code == 403, r.status_code)
            r = await as_("admin").put(f"/resources/DESTINATION/{d_a.id}/project",
                                       json={"project_id": project_id})
            check("an admin files it",
                  r.status_code == 200 and (r.json()["project"] or {}).get("id") == project_id,
                  r.text[:200])
            r = await as_("admin").put(
                f"/resources/PROJECT/{project_id}/access/team-grants/{team_id}",
                json={"actions": ["view", "operate"]})
            check("an admin grants the team on the project", r.status_code == 200, r.text[:200])
            r = await as_("bob").get(f"/destinations/{d_a.id}")
            check("a team member reads a row filed in the project", r.status_code == 200, r.status_code)
            check("...and sees its project id",
                  r.json().get("project_id") == project_id, r.json().get("project_id"))
            r = await as_("bob").get("/projects")
            check("a member lists the project they reach",
                  [p["id"] for p in r.json()] == [project_id], r.text[:200])
            r = await as_("admin").patch(f"/projects/{project_id}", json={"name": f"Fin2 {tag}"})
            check("renaming a project returns that one project",
                  r.status_code == 200 and r.json().get("id") == project_id, r.text[:200])
            r = await as_("admin").put(f"/resources/DESTINATION/{d_a.id}/access/mode",
                                       json={"access_mode": "inherit"})
            check("a filed row cannot be opened to everyone", r.status_code == 422, r.status_code)
            r = await as_("alice").get(f"/resources/PROJECT/{project_id}/access")
            check("a non-admin cannot manage a project's access", r.status_code == 403, r.status_code)

            r = await as_("admin").delete(f"/teams/{team_id}")
            check("an admin deletes the team", r.status_code == 204, r.status_code)
            r = await as_("bob").get(f"/destinations/{d_a.id}")
            check("...and access through it is gone", r.status_code == 404, r.status_code)
            r = await as_("admin").delete(f"/projects/{project_id}")
            check("an admin deletes the project", r.status_code == 204, r.status_code)
            r = await as_("alice").get(f"/destinations/{d_a.id}")
            check("the creator still reads the unfiled row",
                  r.status_code == 200 and r.json().get("project_id") is None, r.text[:200])
        finally:
            await client.aclose()
            app.dependency_overrides.clear()
            await session.close()
            await outer.rollback()
    print(f"{passed} HTTP checks passed; everything rolled back")


if __name__ == "__main__":
    asyncio.run(main())
