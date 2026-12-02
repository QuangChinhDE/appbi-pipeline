"""Running a pipeline and watching it are separate modules -- keep them honest.

From the pilot: four seats were saved with `pipelines:operate` and no
`monitoring:view_data`. They could press Run; the run page then offered a Logs
tab, because `can_view_logs` was True for everyone, and the tab answered 403.
Separately, `/runs/{id}/logs` checked nothing at all for a dbt run.

These hold three lines: the log flag and the log gate read one definition, the
transform branch of the log route asks what the pipeline branch asks, and the
companion rules the permission editor warns from are well-formed.
"""

from __future__ import annotations

import inspect
import uuid
from types import SimpleNamespace

from app.api.v1 import runs as runs_api
from app.core.context import RequestContext
from app.core.permissions import (
    COMPANIONS, MODULE_ACTIONS, PRESETS, Action, Module, catalogue, companion_gaps,
)
from app.models.enums import RunStatus
from app.services import runs as run_service


def _ctx(monitoring: list[str], pipelines: list[str] | None = None) -> RequestContext:
    return RequestContext(
        user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), trace_id="t",
        permission_overrides={"monitoring": monitoring,
                              "pipelines": pipelines or ["view", "operate"]},
    )


def _run(*, restricted: bool, held: set[Action] | None = None):
    run = SimpleNamespace(status=RunStatus.FAILED, pipeline_restricted=restricted)
    if held is not None:
        run.pipeline_actions = held
    return run


def test_no_monitoring_view_data_means_no_logs_and_says_so() -> None:
    ctx, run = _ctx(["view"]), _run(restricted=False)
    assert run_service.log_denial(ctx, run) == "MONITORING"
    assert run_service.actions_for(ctx, run)["can_view_logs"] is False


def test_an_inherit_pipeline_needs_only_the_module() -> None:
    ctx, run = _ctx(["view", "view_data"]), _run(restricted=False)
    assert run_service.log_denial(ctx, run) is None
    assert run_service.actions_for(ctx, run)["can_view_logs"] is True


def test_a_restricted_pipeline_needs_view_data_on_its_grant_too() -> None:
    ctx = _ctx(["view", "view_data"])
    blind = _run(restricted=True, held={Action.VIEW, Action.OPERATE})
    assert run_service.log_denial(ctx, blind) == "RESOURCE"
    assert run_service.actions_for(ctx, blind) == {
        "can_cancel": False, "can_retry": True, "can_view_logs": False}
    seeing = _run(restricted=True, held={Action.VIEW, Action.VIEW_DATA})
    assert run_service.actions_for(ctx, seeing)["can_view_logs"] is True


def test_the_log_gate_reads_the_same_definition_as_the_flag() -> None:
    assert "log_denial(" in inspect.getsource(run_service.fetch_logs)


def test_the_transform_branch_of_the_log_route_is_gated() -> None:
    source = inspect.getsource(runs_api.logs)
    transform_branch = source.split("else:", 1)[1]
    # The same gate as the transform's own log route, not a second policy.
    assert "ctx.require(Module.TRANSFORMS, Action.VIEW)" in transform_branch


def test_companion_rules_name_real_actions() -> None:
    for rule in COMPANIONS:
        module, any_of = rule["when"]
        assert set(any_of) <= set(MODULE_ACTIONS[module]), rule["code"]
        needs_module, needs_action = rule["needs"]
        assert needs_action in MODULE_ACTIONS[needs_module], rule["code"]
    shipped = {r["code"] for r in catalogue()["companions"]}
    assert shipped == {r["code"] for r in COMPANIONS}


def test_companion_gaps_find_the_pilot_seat() -> None:
    pilot = {Module.PIPELINES: {Action.VIEW, Action.OPERATE}, Module.MONITORING: set()}
    assert companion_gaps(pilot) == ["RUNS_NEED_MONITORING", "OPERATE_NEEDS_LOGS"]
    fixed = {Module.PIPELINES: {Action.VIEW, Action.OPERATE},
             Module.MONITORING: {Action.VIEW, Action.VIEW_DATA}}
    assert companion_gaps(fixed) == []
    viewer = {Module.PIPELINES: {Action.VIEW}, Module.MONITORING: {Action.VIEW}}
    assert companion_gaps(viewer) == []


def test_no_preset_builds_a_blind_seat() -> None:
    for role, perms in PRESETS.items():
        assert companion_gaps(perms) == [], role
