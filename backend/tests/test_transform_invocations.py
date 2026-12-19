"""Who may run what, and who may read what a run returned.

Preview (`dbt show`) is the one command whose output is warehouse rows. These
lock that it is gated on VIEW_DATA on the way in (enqueue) and on the way out
(the preview payload and the log), that it never writes, and that the roles a
workspace is built from land on the right side of each gate.

Pure: no database. `_authorise` and `output_is_data` take a context and a row.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.context import RequestContext
from app.core.errors import ForbiddenError
from app.core.permissions import Action, Module, Role, template
from app.transforms import connections, environments, git, projects
from app.transforms.invocations import _authorise, output_is_data
from app.transforms.runtime.commands import COMMANDS, validate_command


def ctx_for(stored: dict) -> RequestContext:
    return RequestContext(
        user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), trace_id="test",
        permission_overrides=stored,
    )


def env(*, protected: bool) -> SimpleNamespace:
    return SimpleNamespace(protected=protected)


DEV, PROD = env(protected=False), env(protected=True)


def test_preview_is_the_only_command_that_reads_data() -> None:
    assert {name for name, spec in COMMANDS.items() if spec.reads_data} == {"show"}


def test_preview_never_writes() -> None:
    spec = COMMANDS["show"]
    assert not spec.writes
    assert not spec.privileged
    assert not spec.produces_run_results


def test_preview_requires_view_data() -> None:
    ctx = ctx_for({"transforms": ["view"]})
    with pytest.raises(ForbiddenError) as caught:
        _authorise(ctx, DEV, validate_command("show", selector="orders"))
    assert caught.value.details == {"module": "transforms", "action": "view_data"}


def test_preview_with_view_data_is_allowed() -> None:
    _authorise(
        ctx_for({"transforms": ["view", "view_data"]}), DEV,
        validate_command("show", selector="orders"),
    )


def test_compile_still_needs_only_view() -> None:
    """Opening a project must not start needing the data grant."""
    _authorise(ctx_for({"transforms": ["view"]}), DEV, validate_command("compile"))


def test_auditor_cannot_preview() -> None:
    with pytest.raises(ForbiddenError):
        _authorise(
            ctx_for(template(Role.AUDITOR)), DEV,
            validate_command("show", selector="orders"),
        )


def test_analyst_previews_and_builds_in_development() -> None:
    ctx = ctx_for(template(Role.ANALYST))
    _authorise(ctx, DEV, validate_command("show", selector="orders"))
    _authorise(ctx, DEV, validate_command("build", selector="orders"))


def test_analyst_cannot_build_in_production() -> None:
    with pytest.raises(ForbiddenError) as caught:
        _authorise(
            ctx_for(template(Role.ANALYST)), PROD,
            validate_command("build", selector="orders"),
        )
    assert caught.value.details["action"] == "operate"


@pytest.mark.parametrize("command, expected", [
    ("show", True), ("compile", False), ("build", False), ("parse", False),
    ("not-a-command", False),
])
def test_output_is_data_follows_the_catalogue(command: str, expected: bool) -> None:
    assert output_is_data(SimpleNamespace(command=command)) is expected


def test_the_view_data_box_is_meaningful_on_transforms() -> None:
    """A box an administrator can tick must be read by some gate."""
    assert Action.VIEW_DATA in template(Role.ANALYST)[Module.TRANSFORMS.value]
    assert any(spec.reads_data for spec in COMMANDS.values())


# ── EDIT writes models; it does not decide where they land ─────────────────
#
# The Analyst is the first template holding Transform EDIT without OPERATE, so
# every gate that used to read EDIT alone was reviewed for what it unlocks.
# These are the ones that steer production; each must refuse before touching
# the database, which is why `session=None` is enough to exercise them.

_PROJECT = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), name="Shop")


def _refuses_operate(coroutine) -> None:
    with pytest.raises(ForbiddenError) as caught:
        asyncio.run(coroutine)
    assert caught.value.details["action"] == "operate"


def test_analyst_cannot_repoint_an_environment() -> None:
    """Dev's schema set to prod's would make every dev build a prod write."""
    _refuses_operate(environments.update(
        None, ctx_for(template(Role.ANALYST)), _PROJECT, uuid.uuid4(),
        schema_name="shop",
    ))


def test_analyst_cannot_change_a_connection() -> None:
    _refuses_operate(connections.update(
        None, ctx_for(template(Role.ANALYST)), uuid.uuid4(), name="other",
    ))


def test_analyst_cannot_configure_the_git_remote() -> None:
    _refuses_operate(git.configure(
        None, ctx_for(template(Role.ANALYST)), _PROJECT, token="ghp_x",
    ))


@pytest.mark.parametrize("field", [
    {"schedule_type": "INTERVAL"}, {"schedule_config": {}},
    {"schedule_command": {"command": "build"}}, {"timezone": "UTC"},
])
def test_analyst_cannot_schedule(field: dict) -> None:
    _refuses_operate(projects.update(
        None, ctx_for(template(Role.ANALYST)), _PROJECT, **field,
    ))


# ── Preview keeps the query's column order ─────────────────────────────────
# The payload is stored as JSONB, which re-sorts object keys by length; the
# grid then showed `device, events, channel, ...` for a SELECT that started
# with `channel`. The order now travels as a list, which JSONB leaves alone.

def test_preview_records_the_selects_column_order() -> None:
    from app.transforms.runtime.dbt import _preview

    out = (
        "12:00:01  Running with dbt=1.9\n"
        '{"node": "mart", "show": ['
        '{"channel": "direct", "device": "tablet", "sessions": 3, "conversion_rate": 79.1},'
        '{"channel": "seo", "device": "mobile", "sessions": 4, "conversion_rate": 80}'
        "]}\n"
    )
    preview = _preview(out)
    assert preview is not None
    assert preview["columns"] == ["channel", "device", "sessions", "conversion_rate"]
    # The rows themselves are untouched.
    assert preview["show"][1]["channel"] == "seo"


def test_preview_with_no_rows_claims_no_columns() -> None:
    from app.transforms.runtime.dbt import _preview

    preview = _preview('{"node": "mart", "show": []}')
    assert preview is not None and "columns" not in preview
