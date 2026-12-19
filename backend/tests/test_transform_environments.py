"""Where a new project's developers build, and whether they can.

Locks two onboarding properties:

* a new project gives every developer their own development schema, while
  production stays one schema and existing rows keep what they had;
* the writability verdict shown when a project opens is derived from
  privileges, never from a write, and says UNKNOWN rather than guessing.

Pure: no database, no warehouse.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

from app.transforms import environments, executor
from app.transforms.runtime.commands import build_argv, validate_command, wants_defer
from app.transforms.models import TransformEnvironment
from app.transforms.schemas import ProjectCreate
from app.transforms.warehouse import (
    NOT_WRITABLE, UNKNOWN, WRITABLE, check_writable, writability_from_privileges,
)


class _Session:
    def __init__(self) -> None:
        self.added: list = []

    def add_all(self, rows) -> None:
        self.added.extend(rows)

    async def flush(self) -> None:
        return None


def _create(**kwargs):
    project = SimpleNamespace(id=uuid.uuid4(), default_environment_id=None,
                              production_environment_id=None)
    return asyncio.run(environments.create_defaults(
        _Session(), project, connection_id=uuid.uuid4(),
        development_schema="shop_dev", production_schema="shop", **kwargs,
    ))


def test_new_project_defaults_per_user() -> None:
    assert ProjectCreate(name="Shop", connection_id=uuid.uuid4()).per_user_schemas is True
    development, production = _create()
    assert development.schema_strategy == "PER_USER"
    assert production.schema_strategy == "STATIC"


def test_per_user_can_still_be_declined() -> None:
    development, _ = _create(per_user_schemas=False)
    assert development.schema_strategy == "STATIC"


def test_existing_projects_keep_static() -> None:
    """No migration: the column default is what an existing row was given."""
    column = TransformEnvironment.__table__.c.schema_strategy
    assert column.default.arg == "STATIC"


def test_two_developers_get_two_schemas() -> None:
    development, _ = _create()
    first = environments.effective_schema(development, user_id=uuid.uuid4())
    second = environments.effective_schema(development, user_id=uuid.uuid4())
    assert first != second
    assert first.startswith("shop_dev_") and second.startswith("shop_dev_")


def test_dev_schema_write_preflight() -> None:
    verdict = writability_from_privileges
    assert verdict(schema_exists=True, can_create_in_schema=True,
                   can_create_schema=False) == (WRITABLE, None)
    assert verdict(schema_exists=True, can_create_in_schema=False,
                   can_create_schema=True) == (NOT_WRITABLE, "TRANSFORM_SCHEMA_NO_CREATE")
    # A per-person schema nobody has built yet: dbt will create it.
    assert verdict(schema_exists=False, can_create_in_schema=False,
                   can_create_schema=True) == (WRITABLE, None)
    assert verdict(schema_exists=False, can_create_in_schema=False,
                   can_create_schema=False) == (
        NOT_WRITABLE, "TRANSFORM_DATABASE_NO_CREATE_SCHEMA")


def test_bigquery_writability_is_unknown_not_guessed() -> None:
    result = asyncio.run(check_writable(
        "destination-bigquery", {}, schema_name="shop_dev_u1234",
    ))
    assert result.status == UNKNOWN
    assert result.reason == "TRANSFORM_WRITABILITY_UNCHECKED"


def test_unreachable_postgres_is_unknown_and_quotes_no_driver_text() -> None:
    result = asyncio.run(check_writable(
        "destination-postgres",
        {"host": "127.0.0.1", "port": 1, "database": "x",
         "username": "u", "password": "secret-value-123"},
        schema_name="shop_dev",
    ))
    assert result.status == UNKNOWN
    assert result.reason == "TRANSFORM_WAREHOUSE_UNREACHABLE"
    assert "secret-value-123" not in repr(result)


# ── an empty sandbox reads its missing parents from production ─────────────

def test_defer_only_in_development_and_only_with_state() -> None:
    assert wants_defer("show", protected=False, has_production_state=True)
    assert wants_defer("build", protected=False, has_production_state=True)
    assert not wants_defer("show", protected=True, has_production_state=True)
    assert not wants_defer("show", protected=False, has_production_state=False)
    # Commands that resolve no ref have nothing to defer.
    assert not wants_defer("parse", protected=False, has_production_state=True)
    assert not wants_defer("seed", protected=False, has_production_state=True)


def test_deferred_argv_points_state_away_from_target() -> None:
    command = replace(validate_command("show", selector="orders"), defer_state=True)
    argv = build_argv(command, target="dev", profiles_dir="/w/p", project_dir="/w/j",
                      target_path="/w/target", state_path="/w/defer-state")
    assert argv[argv.index("--state") + 1] == "/w/defer-state"
    assert "--defer" in argv


@dataclass
class _Workspace:
    root: Path


class _Store:
    def __init__(self, blob: bytes | None) -> None:
        self.blob = blob

    async def get(self, key: str) -> bytes:
        if self.blob is None:
            raise FileNotFoundError(key)
        return self.blob


def _prepared(key: str | None):
    return SimpleNamespace(
        invocation_id=uuid.uuid4(), defer_manifest_key=key,
        command=validate_command("show", selector="orders"),
    )


def test_defer_state_is_written_beside_target(tmp_path: Path) -> None:
    command, state = asyncio.run(executor._with_defer_state(
        _prepared("k"), _Workspace(tmp_path), _Store(b'{"nodes": {}}'),
    ))
    assert command.defer_state is True
    assert Path(state) == tmp_path / "defer-state"
    assert (Path(state) / "manifest.json").read_bytes() == b'{"nodes": {}}'


def test_missing_production_manifest_runs_without_defer(tmp_path: Path) -> None:
    command, state = asyncio.run(executor._with_defer_state(
        _prepared("k"), _Workspace(tmp_path), _Store(None),
    ))
    assert state is None and command.defer_state is False


def test_no_production_build_means_no_defer(tmp_path: Path) -> None:
    command, state = asyncio.run(executor._with_defer_state(
        _prepared(None), _Workspace(tmp_path), _Store(b"{}"),
    ))
    assert state is None and command.defer_state is False
