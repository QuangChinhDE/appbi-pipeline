"""Transform analyst onboarding, end to end against a real database.

What the pure tests cannot show: that the HTTP surface, the stored membership,
the secret store, the warehouse and the SQL behind each rule agree. Every check
here goes through the real API -- real session token, real membership row,
real Postgres -- except where the point is a query (manifest selection) or a
state no request can produce on its own (a finished Preview).

Opt-in, like the rest of the Transform integration suite:

    RUN_TRANSFORM_INTEGRATION_TESTS=1
    DATABASE_URL=postgresql+asyncpg://USER:PASS@HOST:PORT/<name containing "test">
    DATABASE_URL_SYNC=postgresql+psycopg://USER:PASS@HOST:PORT/<same database>

The database must be disposable and already at `alembic upgrade head`. Its
connecting role doubles as the warehouse and must be able to create roles: the
NOT_WRITABLE cases make a role that cannot create anything, and drop it after.
A database whose name does not contain "test" is refused outright.
"""

from __future__ import annotations

import base64
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_TRANSFORM_INTEGRATION_TESTS") != "1",
        reason="needs RUN_TRANSFORM_INTEGRATION_TESTS=1 and a migrated disposable database",
    ),
    pytest.mark.asyncio(loop_scope="module"),
]

if os.environ.get("RUN_TRANSFORM_INTEGRATION_TESTS") == "1":
    import httpx
    import psycopg
    from sqlalchemy import select, update
    from sqlalchemy.engine import make_url

    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.core.permissions import Role, template
    from app.core.security import issue_session_token
    from app.main import app
    from app.models.enums import RunStatus
    from app.models.identity import Membership, Organization, User, Workspace
    from app.transforms import executor
    from app.transforms.models import (
        TransformArtifactBundle, TransformEnvironment, TransformInvocation,
    )
    from app.transforms.storage import object_store
    from app.transforms.warehouse import NOT_WRITABLE, WRITABLE, check_writable

    _URL = make_url(settings.database_url_sync)
    if "test" not in (_URL.database or ""):
        raise RuntimeError(
            f"Refusing to run against database {_URL.database!r}: the name must "
            "contain 'test', because this suite creates and drops roles in it."
        )


SUFFIX = uuid.uuid4().hex[:8]
ROW_TEXT = f"secret-row-{SUFFIX}"


def _warehouse(username: str | None = None, password: str | None = None) -> dict:
    return {
        "connector_key": "destination-postgres",
        "auth_method": "password",
        "host": _URL.host, "port": _URL.port or 5432, "database": _URL.database,
        "username": username or _URL.username,
        "password": password or _URL.password,
    }


def _admin_sql(statements: list[str]) -> None:
    with psycopg.connect(
        host=_URL.host, port=_URL.port or 5432, dbname=_URL.database,
        user=_URL.username, password=_URL.password, autocommit=True,
    ) as connection:
        for statement in statements:
            connection.execute(statement)


class World:
    """Who exists, what they were given, and the objects the tests act on."""

    clients: dict[str, httpx.AsyncClient]
    workspace_id: uuid.UUID
    connection_id: str
    project_id: str
    dev: dict
    prod: dict
    restricted_role: str


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world(tmp_path_factory):
    # Artifacts and logs land in a throwaway directory, not the container path.
    settings.transform_storage_local_dir = str(tmp_path_factory.mktemp("objects"))
    settings.transform_runtime_available = True
    object_store.cache_clear()
    # Keys made for this run only. The database is disposable, so nothing
    # encrypted here has to outlive the process -- and no real key is read.
    settings.secret_encryption_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    settings.jwt_secret = secrets.token_urlsafe(48)

    w = World()
    people = {
        "data_admin": template(Role.DATA_ADMIN),
        "analyst": template(Role.ANALYST),
        "auditor": template(Role.AUDITOR),
        # The `edit` level as the dropdown sets it: no "view data" box.
        "edit_level": {"transforms": "edit"},
    }
    async with SessionLocal() as session:
        org = Organization(name=f"IT {SUFFIX}", slug=f"it-{SUFFIX}")
        session.add(org)
        await session.flush()
        ws = Workspace(name=f"IT {SUFFIX}", slug=f"it-{SUFFIX}", organization_id=org.id)
        session.add(ws)
        await session.flush()
        users = {}
        for key, permissions in people.items():
            user = User(email=f"{key}-{SUFFIX}@it.local", full_name=key)
            session.add(user)
            await session.flush()
            session.add(Membership(workspace_id=ws.id, user_id=user.id,
                                   permissions=permissions))
            users[key] = user
        await session.commit()
        w.workspace_id = ws.id

    transport = httpx.ASGITransport(app=app)
    w.clients = {
        key: httpx.AsyncClient(
            transport=transport, base_url="http://it/api/v1",
            headers={
                "Authorization": f"Bearer {issue_session_token(user.id, ws.id, 0)}",
                "X-Workspace-Id": str(ws.id),
            },
            timeout=60,
        )
        for key, user in users.items()
    }
    admin = w.clients["data_admin"]

    r = await admin.post("/transforms/connections",
                         json={**_warehouse(), "name": f"Warehouse {SUFFIX}"})
    assert r.status_code == 201, r.text
    w.connection_id = r.json()["id"]

    r = await admin.post("/transforms", json={
        "name": f"Shop {SUFFIX}", "connection_id": w.connection_id,
    })
    assert r.status_code == 201, r.text
    w.project_id = r.json()["id"]
    environments = {e["type"]: e for e in r.json()["environments"]}
    w.dev, w.prod = environments["DEVELOPMENT"], environments["PRODUCTION"]

    w.restricted_role = f"it_ro_{SUFFIX}"
    _admin_sql([
        f"create role {w.restricted_role} login password '{w.restricted_role}'",
        f"grant connect on database {_URL.database} to {w.restricted_role}",
        f"create schema it_locked_{SUFFIX}",
    ])

    yield w

    for client in w.clients.values():
        await client.aclose()
    _admin_sql([
        f"drop schema if exists it_locked_{SUFFIX} cascade",
        f"drop owned by {w.restricted_role}",
        f"drop role if exists {w.restricted_role}",
    ])


async def _finish(invocation_id: str, status: RunStatus, **values) -> None:
    async with SessionLocal() as session:
        await session.execute(
            update(TransformInvocation)
            .where(TransformInvocation.id == uuid.UUID(invocation_id))
            .values(status=status, **values)
        )
        await session.commit()


# ── per-user development by default ────────────────────────────────────────

async def test_new_project_isolates_development_per_person(world: World) -> None:
    assert world.dev["schema_strategy"] == "PER_USER"
    assert world.prod["schema_strategy"] == "STATIC"
    # Two people, two schemas, from the same environment.
    mine = (await world.clients["data_admin"].get(
        f"/transforms/{world.project_id}/environments")).json()
    theirs = (await world.clients["analyst"].get(
        f"/transforms/{world.project_id}/environments")).json()
    dev_mine = next(e for e in mine if e["type"] == "DEVELOPMENT")["effective_schema"]
    dev_theirs = next(e for e in theirs if e["type"] == "DEVELOPMENT")["effective_schema"]
    assert dev_mine != dev_theirs


async def test_per_user_can_be_declined_at_creation(world: World) -> None:
    r = await world.clients["data_admin"].post("/transforms", json={
        "name": f"Shared {SUFFIX}", "connection_id": world.connection_id,
        "per_user_schemas": False,
    })
    assert r.status_code == 201, r.text
    dev = next(e for e in r.json()["environments"] if e["type"] == "DEVELOPMENT")
    assert dev["schema_strategy"] == "STATIC"


# ── readiness: answered by the catalogue, never by a write ─────────────────

async def test_readiness_on_a_key_that_can_create(world: World) -> None:
    r = await world.clients["analyst"].get(
        f"/transforms/{world.project_id}/environments/{world.dev['id']}/readiness")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == WRITABLE
    # The per-person schema it judged does not exist, and asking did not make it.
    _schemas = []
    with psycopg.connect(host=_URL.host, port=_URL.port or 5432, dbname=_URL.database,
                         user=_URL.username, password=_URL.password) as connection:
        _schemas = [row[0] for row in connection.execute(
            "select nspname from pg_namespace where nspname = %s", (body["schema_name"],))]
    assert _schemas == []


async def test_readiness_on_a_key_that_cannot_create(world: World) -> None:
    admin = world.clients["data_admin"]
    r = await admin.post("/transforms/connections", json={
        **_warehouse(world.restricted_role, world.restricted_role),
        "name": f"Read only {SUFFIX}",
    })
    assert r.status_code == 201, r.text
    r = await admin.post("/transforms", json={
        "name": f"Locked {SUFFIX}", "connection_id": r.json()["id"],
    })
    assert r.status_code == 201, r.text
    project = r.json()
    dev = next(e for e in project["environments"] if e["type"] == "DEVELOPMENT")

    r = await admin.get(f"/transforms/{project['id']}/environments/{dev['id']}/readiness")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == NOT_WRITABLE
    assert r.json()["reason"] == "TRANSFORM_DATABASE_NO_CREATE_SCHEMA"
    assert world.restricted_role not in r.text  # no credential echoed back


async def test_existing_schema_without_create_privilege() -> None:
    locked = f"it_locked_{SUFFIX}"
    role = f"it_ro_{SUFFIX}"
    verdict = await check_writable("destination-postgres", {
        "host": _URL.host, "port": _URL.port, "database": _URL.database,
        "username": role, "password": role,
    }, schema_name=locked)
    assert (verdict.status, verdict.reason) == (NOT_WRITABLE, "TRANSFORM_SCHEMA_NO_CREATE")
    owner = await check_writable("destination-postgres", {
        "host": _URL.host, "port": _URL.port, "database": _URL.database,
        "username": _URL.username, "password": _URL.password,
    }, schema_name=locked)
    assert owner.status == WRITABLE


# ── who may Preview, and who may read what it returned ─────────────────────

@pytest.mark.parametrize("who, expected", [
    ("analyst", 202), ("data_admin", 202), ("auditor", 403), ("edit_level", 403),
])
async def test_starting_a_preview_needs_view_data(world: World, who: str, expected: int) -> None:
    r = await world.clients[who].post(
        f"/transforms/{world.project_id}/invocations",
        json={"command": "show", "selector": "orders"},
    )
    assert r.status_code == expected, r.text
    if expected == 403:
        assert r.json()["error"]["details"]["action"] == "view_data"
    else:
        await _finish(r.json()["id"], RunStatus.CANCELLED)


async def test_preview_rows_reach_only_view_data(world: World) -> None:
    r = await world.clients["analyst"].post(
        f"/transforms/{world.project_id}/invocations",
        json={"command": "show", "selector": "orders"},
    )
    assert r.status_code == 202, r.text
    invocation_id = r.json()["id"]

    # What the worker would have recorded: rows in the preview, and the same
    # rows in the log, because `dbt show --output json` prints them there.
    log_key = await object_store().put_content(
        f'{{"show": [{{"customer": "{ROW_TEXT}"}}]}}\n'.encode())
    async with SessionLocal() as session:
        invocation = await session.get(TransformInvocation, uuid.UUID(invocation_id))
        bundle = TransformArtifactBundle(
            project_id=invocation.project_id, invocation_id=invocation.id,
            revision_id=invocation.revision_id, scope="DRAFT",
            log_storage_key=log_key, created_at=datetime.now(timezone.utc),
        )
        session.add(bundle)
        await session.flush()
        invocation.artifact_bundle_id = bundle.id
        invocation.status = RunStatus.SUCCEEDED
        invocation.technical_metadata = {"preview": {"show": [{"customer": ROW_TEXT}]}}
        await session.commit()

    for who in ("analyst", "data_admin"):
        client = world.clients[who]
        detail = (await client.get(f"/transform-invocations/{invocation_id}")).json()
        assert ROW_TEXT in str(detail["preview"]), who
        assert detail["actions"]["can_view_logs"] is True, who
        logs = await client.get(f"/transform-invocations/{invocation_id}/logs")
        assert logs.status_code == 200 and ROW_TEXT in logs.text, who

    for who in ("auditor", "edit_level"):
        client = world.clients[who]
        detail = await client.get(f"/transform-invocations/{invocation_id}")
        assert detail.status_code == 200, who
        assert detail.json()["preview"] is None, who
        assert detail.json()["actions"]["can_view_logs"] is False, who
        assert ROW_TEXT not in detail.text, who
        logs = await client.get(f"/transform-invocations/{invocation_id}/logs")
        assert logs.status_code == 403, who
        assert ROW_TEXT not in logs.text, who
        listing = await client.get(f"/transforms/{world.project_id}/invocations")
        assert listing.status_code == 200 and ROW_TEXT not in listing.text, who


# ── an analyst writes models; production is somebody else's ───────────────

async def test_analyst_builds_in_development_not_production(world: World) -> None:
    analyst = world.clients["analyst"]
    r = await analyst.post(f"/transforms/{world.project_id}/invocations",
                           json={"command": "build", "selector": "orders"})
    assert r.status_code == 202, r.text
    await _finish(r.json()["id"], RunStatus.CANCELLED)

    r = await analyst.post(f"/transforms/{world.project_id}/invocations", json={
        "command": "build", "environment_id": world.prod["id"],
    })
    assert r.status_code == 403
    assert r.json()["error"]["details"]["action"] == "operate"


async def test_analyst_can_describe_the_project(world: World) -> None:
    r = await world.clients["analyst"].patch(
        f"/transforms/{world.project_id}", json={"description": "orders by channel"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("method, path, body", [
    # Development pointed at production's schema: every dev build a prod write.
    ("patch", "/transforms/{p}/environments/{dev}", {"schema_name": "{prod_schema}"}),
    ("patch", "/transforms/{p}", {"schedule_type": "INTERVAL",
                                   "schedule_config": {"interval_seconds": 3600}}),
    ("patch", "/transforms/{p}", {"timezone": "UTC"}),
    ("patch", "/transforms/connections/{c}", {"name": "renamed"}),
    ("post", "/transforms", {"name": "Mine", "connection_id": "{c}"}),
])
async def test_analyst_cannot_steer_production(world: World, method, path, body) -> None:
    fill = {"p": world.project_id, "dev": world.dev["id"], "c": world.connection_id,
            "prod_schema": world.prod["schema_name"]}
    url = path.format(**fill)
    payload = {k: (v.format(**fill) if isinstance(v, str) else v) for k, v in body.items()}
    r = await getattr(world.clients["analyst"], method)(url, json=payload)
    assert r.status_code == 403, r.text
    assert r.json()["error"]["details"]["action"] in ("operate", "create")

    async with SessionLocal() as session:
        dev = await session.get(TransformEnvironment, uuid.UUID(world.dev["id"]))
        assert dev.schema_name != world.prod["schema_name"]


async def test_data_admin_still_configures_environments(world: World) -> None:
    r = await world.clients["data_admin"].patch(
        f"/transforms/{world.project_id}/environments/{world.dev['id']}",
        json={"threads": 2})
    assert r.status_code == 200, r.text


# ── which production manifest a development run defers to ─────────────────

async def test_defer_picks_productions_last_successful_build(world: World) -> None:
    admin = world.clients["data_admin"]
    base = datetime.now(timezone.utc) - timedelta(hours=1)

    async def run(command: str, environment: dict, status: RunStatus, key: str, minute: int):
        r = await admin.post(f"/transforms/{world.project_id}/invocations",
                             json={"command": command, "environment_id": environment["id"]})
        assert r.status_code == 202, r.text
        invocation_id = r.json()["id"]
        await _finish(invocation_id, status)
        async with SessionLocal() as session:
            invocation = await session.get(TransformInvocation, uuid.UUID(invocation_id))
            session.add(TransformArtifactBundle(
                project_id=invocation.project_id, invocation_id=invocation.id,
                revision_id=invocation.revision_id, scope="DRAFT",
                manifest_storage_key=key, created_at=base + timedelta(minutes=minute),
            ))
            await session.commit()

    await run("build", world.prod, RunStatus.SUCCEEDED, f"old-build-{SUFFIX}", 1)
    await run("run", world.prod, RunStatus.SUCCEEDED, f"chosen-{SUFFIX}", 2)
    await run("build", world.prod, RunStatus.FAILED, f"failed-{SUFFIX}", 3)
    await run("build", world.dev, RunStatus.SUCCEEDED, f"dev-{SUFFIX}", 4)
    await run("parse", world.prod, RunStatus.SUCCEEDED, f"parse-{SUFFIX}", 5)

    # A development Preview defers to it...
    r = await world.clients["analyst"].post(
        f"/transforms/{world.project_id}/invocations",
        json={"command": "show", "selector": "orders"})
    assert r.status_code == 202, r.text
    async with SessionLocal() as session:
        invocation = await session.get(TransformInvocation, uuid.UUID(r.json()["id"]))
        prepared = await executor.prepare(session, invocation)
    assert prepared.defer_manifest_key == f"chosen-{SUFFIX}"
    await _finish(r.json()["id"], RunStatus.CANCELLED)

    # ...a production build never defers, to itself or anything else.
    r = await admin.post(f"/transforms/{world.project_id}/invocations",
                         json={"command": "build", "environment_id": world.prod["id"]})
    assert r.status_code == 202, r.text
    async with SessionLocal() as session:
        invocation = await session.get(TransformInvocation, uuid.UUID(r.json()["id"]))
        prepared = await executor.prepare(session, invocation)
    assert prepared.defer_manifest_key is None
    await _finish(r.json()["id"], RunStatus.CANCELLED)


async def test_defer_never_reads_another_projects_production(world: World) -> None:
    """The newest successful production build in the workspace belongs to a
    different project; this project has none of its own, so nothing defers."""
    admin = world.clients["data_admin"]
    r = await admin.post("/transforms", json={
        "name": f"Fresh {SUFFIX}", "connection_id": world.connection_id})
    fresh = r.json()
    r = await world.clients["analyst"].post(
        f"/transforms/{fresh['id']}/invocations",
        json={"command": "show", "selector": "orders"})
    assert r.status_code == 202, r.text
    async with SessionLocal() as session:
        invocation = await session.get(TransformInvocation, uuid.UUID(r.json()["id"]))
        prepared = await executor.prepare(session, invocation)
        bundles = (await session.scalars(select(TransformArtifactBundle.manifest_storage_key)
                   .where(TransformArtifactBundle.manifest_storage_key.like(f"%{SUFFIX}")))).all()
    assert bundles, "the other project's bundles should exist for this to mean anything"
    assert prepared.defer_manifest_key is None


# ── saving: two at once must take turns, not collide ───────────────────────
# Found by hand: Ctrl+S in the editor fired two saves, the second lost the
# race for the next revision number and the person read "That name already
# exists in this workspace".

async def _two_saves_at_once(world: World, path: str, expected: str | None):
    import asyncio

    analyst = world.clients["analyst"]
    body = lambda text: {"path": path, "content": text, "expected_revision_id": expected}  # noqa: E731
    return await asyncio.gather(
        analyst.put(f"/transforms/{world.project_id}/files/content", json=body("select 1 as a")),
        analyst.put(f"/transforms/{world.project_id}/files/content", json=body("select 2 as b")),
    )


async def test_concurrent_saves_both_land_as_successive_revisions(world: World) -> None:
    first, second = await _two_saves_at_once(world, "models/race_a.sql", None)
    assert (first.status_code, second.status_code) == (200, 200), (first.text, second.text)
    numbers = sorted([first.json()["revision_number"], second.json()["revision_number"]])
    assert numbers[1] == numbers[0] + 1


async def test_concurrent_saves_from_one_revision_one_is_told_it_is_stale(world: World) -> None:
    analyst = world.clients["analyst"]
    r = await analyst.put(f"/transforms/{world.project_id}/files/content",
                          json={"path": "models/race_b.sql", "content": "select 0 as z"})
    assert r.status_code == 200, r.text
    base = r.json()["revision_id"]

    first, second = await _two_saves_at_once(world, "models/race_b.sql", base)
    codes = sorted([first.status_code, second.status_code])
    assert codes == [200, 409], (first.text, second.text)
    loser = first if first.status_code == 409 else second
    # The conflict the editor knows how to show, not a database constraint.
    assert loser.json()["error"]["code"] == "TRANSFORM_REVISION_STALE", loser.text
