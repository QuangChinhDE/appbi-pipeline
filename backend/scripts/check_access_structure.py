"""Live check of teams, projects and closed-by-default workspaces, on a real database.

Run inside the api container against a migrated database:

    docker compose exec -T api python - < backend/scripts/check_access_structure.py

Everything happens inside one transaction that is rolled back at the end: an
organisation, a workspace, four people and their rows are made, every rule is
asserted through the same service functions the API uses, and nothing is left
behind. Exits non-zero on the first failed rule.
"""

from __future__ import annotations

import asyncio
import sys
import uuid

from sqlalchemy import select

from app.core.context import RequestContext
from app.core.db import SessionLocal
from app.core.errors import NotFoundError
from app.core.permissions import Action
from app.models.identity import Membership, Organization, User, Workspace
from app.models.integration import Destination, Pipeline, Source
from app.services import actors
from app.services import resource_access as ra

ROW_MODULES = ("sources", "destinations", "pipelines")
FULL = {
    "sources": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate", "view"],
    "destinations": ["create", "delete", "edit", "manage_access", "manage_credentials", "operate",
                     "view"],
    "pipelines": ["create", "delete", "edit", "manage_access", "operate", "reset", "view",
                  "view_data"],
}
ADMIN = {**FULL, "members": ["create", "delete", "edit", "view"], "settings": ["edit", "view"]}
VIEWER = {m: ["view"] for m in ROW_MODULES}

passed = 0


def check(label: str, ok: bool) -> None:
    global passed
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        raise SystemExit(1)
    passed += 1


async def main() -> None:
    async with SessionLocal() as session:
        tag = uuid.uuid4().hex[:8]
        org = Organization(name=f"access-check {tag}", slug=f"access-check-{tag}")
        session.add(org)
        await session.flush()
        ws = Workspace(organization_id=org.id, name=f"access-check {tag}",
                       slug=f"access-check-{tag}", restrict_new_resources=True)
        session.add(ws)
        await session.flush()

        people = {}
        for name, perms in (("admin", ADMIN), ("alice", FULL), ("bob", FULL), ("carol", VIEWER)):
            user = User(email=f"{name}.{tag}@access-check.invalid", full_name=name.title())
            session.add(user)
            await session.flush()
            session.add(Membership(workspace_id=ws.id, user_id=user.id, permissions=perms))
            people[name] = (user, perms)
        await session.flush()

        def ctx(name: str, restrict: bool = True) -> RequestContext:
            user, perms = people[name]
            return RequestContext(user_id=user.id, workspace_id=ws.id, trace_id="access-check",
                                  organization_id=org.id, email=user.email,
                                  workspace_settings={"restrict_new_resources": restrict},
                                  permission_overrides=perms)

        admin, alice, bob, carol = ctx("admin"), ctx("alice"), ctx("bob"), ctx("carol")
        check("admin is a workspace admin; alice is not",
              admin.is_workspace_admin and not alice.is_workspace_admin)

        async def make(model, c, name, **extra):
            row = model(workspace_id=ws.id, name=f"{name} {tag}", created_by=c.user_id, **extra)
            if model is not Pipeline:
                row.connector_key = "source-faker" if model is Source else "destination-postgres"
            session.add(row)
            await session.flush()
            await ra.on_create(session, c, ra.KINDS[{Source: "SOURCE", Destination: "DESTINATION",
                                                     Pipeline: "PIPELINE"}[model]], row)
            await session.flush()
            return row

        s_a = await make(Source, alice, "S_A")
        d_a = await make(Destination, alice, "D_A")
        s_b = await make(Source, bob, "S_B")
        d_b = await make(Destination, bob, "D_B")
        p_b = await make(Pipeline, bob, "P_B", source_id=s_b.id, destination_id=d_b.id)

        async def sees(c, kind_name, row) -> bool:
            kind = ra.KINDS[kind_name]
            return await session.scalar(select(kind.model.id).where(
                kind.model.id == row.id, ra.visible(c, kind))) is not None

        check("a new row in a closed workspace starts restricted",
              all(r.access_mode == ra.RESTRICTED for r in (s_a, d_a, s_b, d_b, p_b)))
        check("the creator sees their own row", await sees(alice, "SOURCE", s_a)
              and await sees(bob, "PIPELINE", p_b))
        check("another member does not see it", not await sees(alice, "PIPELINE", p_b)
              and not await sees(bob, "SOURCE", s_a) and not await sees(carol, "SOURCE", s_a))
        check("an administrator sees everything", await sees(admin, "PIPELINE", p_b)
              and await sees(admin, "SOURCE", s_a))
        check("the creator holds manage_access on their row",
              Action.MANAGE_ACCESS in await ra.actions_on(session, alice, ra.KINDS["SOURCE"], s_a))

        try:
            await actors.get(session, bob, actors.SOURCE, s_a.id)
            refused = False
        except NotFoundError:
            refused = True
        check("a pipeline cannot be built from a source one cannot see (404)", refused)

        hidden = await ra.hidden_ids(session, carol, ra.KINDS["PIPELINE"])
        check("hidden_ids hides an unfiled restricted pipeline (NULL-safe)", p_b.id in hidden)

        # ── teams ──
        team = await ra.create_team(session, admin, f"Pilot {tag}", None)
        await ra.set_team_members(session, admin, team.id, [people["carol"][0].id])
        await session.flush()
        await ra.put_grant(session, alice, ra.KINDS["SOURCE"], s_a, user_id=team.id,
                           actions=["view"], expires_at=None, principal_type="team")
        await session.flush()
        check("a team member sees what the team was given", await sees(carol, "SOURCE", s_a))
        check("...and nothing else", not await sees(carol, "DESTINATION", d_a))
        check("a team grant is still cut by the member's module ceiling",
              await ra.actions_on(session, carol, ra.KINDS["SOURCE"], s_a) == {Action.VIEW})
        listing = await ra.access_list(session, alice, ra.KINDS["SOURCE"], s_a)
        check("the access list names the team",
              any(g["principal_type"] == "team" and g["full_name"] == team.name
                  for g in listing["grants"]))
        try:
            await ra.create_team(session, alice, "not allowed", None)
            blocked = False
        except Exception as exc:  # ForbiddenError
            blocked = getattr(exc, "code", "") == "WORKSPACE_ADMIN_ONLY"
        check("only an administrator makes teams", blocked)

        # ── projects ──
        project = await ra.create_project(session, admin, f"Finance {tag}", None)
        try:
            await ra.set_project(session, alice, ra.KINDS["DESTINATION"], d_a, project.id)
            refused = False
        except Exception as exc:  # ForbiddenError
            refused = getattr(exc, "code", "") == "WORKSPACE_ADMIN_ONLY"
        check("only an administrator files a row (no escalation through a project)", refused)
        await ra.set_project(session, admin, ra.KINDS["DESTINATION"], d_a, project.id)
        await session.flush()
        check("filing a row keeps its owner in", await sees(alice, "DESTINATION", d_a))
        await ra.put_grant(session, admin, ra.PROJECT_KIND, project,
                           user_id=people["bob"][0].id, actions=["view", "operate"],
                           expires_at=None)
        await session.flush()
        check("a project grant reaches a row filed in it", await sees(bob, "DESTINATION", d_a))
        check("...with the project's actions",
              await ra.actions_on(session, bob, ra.KINDS["DESTINATION"], d_a)
              == {Action.VIEW, Action.OPERATE})
        check("...and not rows outside it", not await sees(bob, "SOURCE", s_a))
        projects = await ra.list_projects(session, bob)
        check("a member lists the project they reach", [p["name"] for p in projects] == [project.name])
        check("a member who reaches no project lists none", await ra.list_projects(session, carol) == [])
        actions = await ra.actions_map(session, bob, ra.KINDS["DESTINATION"], [d_a, d_b])
        check("the batch path agrees with the single path",
              actions[d_a.id] == {Action.VIEW, Action.OPERATE} and Action.MANAGE_ACCESS in actions[d_b.id])

        # ── taking access away ──
        await ra.delete_team(session, admin, team.id)
        await session.flush()
        check("deleting a team takes its grants", not await sees(carol, "SOURCE", s_a))
        await ra.delete_project(session, admin, project.id)
        await session.flush()
        await session.refresh(d_a)
        check("deleting a project takes its grants", not await sees(bob, "DESTINATION", d_a))
        check("...and leaves its rows restricted and unfiled",
              d_a.project_id is None and d_a.access_mode == ra.RESTRICTED)
        check("...still reachable by their owner", await sees(alice, "DESTINATION", d_a))

        # ── the switch off ──
        open_row = await make(Source, ctx("alice", restrict=False), "S_open")
        check("with the switch off a new row is open, as before",
              open_row.access_mode == ra.INHERIT and await sees(carol, "SOURCE", open_row))

        await session.rollback()
    print(f"{passed} checks passed; everything rolled back")


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
