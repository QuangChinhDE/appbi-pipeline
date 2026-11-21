"""User x Scope x Resource x Action: the pure rules, exhaustively.

No database. What these lock:

* the resource truth table -- inherit, restricted, admin, grant, ceiling;
* a role is no longer read: workspace authority is the stored map, nothing
  fills a module it does not mention;
* the migration's frozen copy of the old resolver and the code's
  `materialise` agree for every template x override shape, so nobody's
  effective permissions move on upgrade;
* manage_access is handed only to people who already managed members;
* organisation actions parse narrowly and escalate nothing.
"""

from __future__ import annotations

import importlib.util
import itertools
from pathlib import Path

import pytest

from app.core.permissions import (
    MODULE_ACTIONS, ORG_ACTIONS, RESOURCE_MODULES, Action, Module, OrgRole, Role,
    ValidationErrorLike, effective, exceeding, is_workspace_admin, legacy_org_role,
    legacy_role, materialise, materialise_org, org_actions_from, parse_org_actions,
    serialise, template, workspace_actions,
)
from app.services.resource_access import INHERIT, RESTRICTED, resolve

V, VD, C, E, O, R, D, M = (Action.VIEW, Action.VIEW_DATA, Action.CREATE, Action.EDIT,
                           Action.OPERATE, Action.RESET, Action.DELETE, Action.MANAGE_ACCESS)
ALL_PIPELINE = set(MODULE_ACTIONS[Module.PIPELINES])

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / \
    "d4e8a2b61f07_actions_not_roles_and_resource_grants.py"


def _migration():
    spec = importlib.util.spec_from_file_location("perm_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── the resource truth table ────────────────────────────────────────────────

def test_inherit_is_exactly_the_module_minus_collection_actions() -> None:
    """Nothing changes for a resource nobody restricted."""
    assert resolve(ALL_PIPELINE, admin=False, mode=INHERIT, grant=None) == ALL_PIPELINE - {C}
    assert resolve({V, O}, admin=False, mode=INHERIT, grant=None) == {V, O}


def test_restricted_without_a_grant_is_invisible() -> None:
    assert resolve(ALL_PIPELINE, admin=False, mode=RESTRICTED, grant=None) == set()
    assert resolve(ALL_PIPELINE, admin=False, mode=RESTRICTED, grant=set()) == set()


def test_a_grant_without_view_is_not_access() -> None:
    assert resolve(ALL_PIPELINE, admin=False, mode=RESTRICTED, grant={O}) == set()


@pytest.mark.parametrize("grant, expected", [
    ({V}, {V}),                           # Minh: view only
    ({V, O}, {V, O}),                     # Lan: view + operate, no edit
    ({V, E}, {V, E}),                     # edit without delete or reset
    ({V, E, O}, {V, E, O}),               # edit, no reset
    ({V, M}, {V, M}),                     # manage access without delete
    ({V, VD}, {V, VD}),
])
def test_each_action_is_independent(grant, expected) -> None:
    assert resolve(ALL_PIPELINE, admin=False, mode=RESTRICTED, grant=grant) == expected


def test_the_module_is_a_ceiling_a_grant_cannot_exceed() -> None:
    """Sharing 'edit' with somebody who holds only `pipelines: view` gives view."""
    assert resolve({V}, admin=False, mode=RESTRICTED, grant={V, E, D, M}) == {V}


def test_no_module_view_means_nothing_whatever_the_grant() -> None:
    assert resolve(set(), admin=False, mode=RESTRICTED, grant={V, O}) == set()
    assert resolve({O}, admin=False, mode=INHERIT, grant=None) == set()


def test_a_workspace_admin_sees_restricted_resources_within_their_module() -> None:
    assert resolve({V, O}, admin=True, mode=RESTRICTED, grant=None) == {V, O}


def test_create_is_never_an_action_on_one_row() -> None:
    assert C not in resolve(ALL_PIPELINE, admin=True, mode=INHERIT, grant=None)
    assert C not in resolve(ALL_PIPELINE, admin=False, mode=RESTRICTED, grant={V, C})


# ── workspace scope: stored actions, no role ────────────────────────────────

def test_a_module_the_map_does_not_mention_is_held_by_nobody() -> None:
    """The preset used to fill gaps; that was the role deciding."""
    perms = workspace_actions({"pipelines": ["view"]})
    assert perms[Module.PIPELINES] == {V}
    for module in Module:
        if module is not Module.PIPELINES:
            assert perms[module] == set(), module


def test_an_empty_or_missing_map_holds_nothing() -> None:
    assert all(not a for a in workspace_actions(None).values())
    assert all(not a for a in workspace_actions({}).values())


def test_access_to_all_workspaces_and_platform_admin_hold_everything() -> None:
    full = {m: set(MODULE_ACTIONS[m]) for m in Module}
    assert workspace_actions(None, is_platform_admin=True) == full
    assert workspace_actions({}, org_actions={Action.ACCESS_ALL_WORKSPACES}) == full


def test_stored_actions_outside_the_vocabulary_only_narrow() -> None:
    perms = workspace_actions({"audit": ["view", "delete", "bogus"], "nope": ["view"]})
    assert perms[Module.AUDIT] == {V}


def test_workspace_admin_is_an_action_not_a_role() -> None:
    assert is_workspace_admin(workspace_actions({"members": ["view", "edit"]}))
    assert not is_workspace_admin(workspace_actions({"members": ["view", "create"]}))


def test_exceeding_names_what_the_granter_lacks() -> None:
    mine = workspace_actions({"pipelines": ["view", "operate"]})
    wanted = workspace_actions({"pipelines": ["view", "edit"], "audit": ["view"]})
    assert exceeding(mine, wanted) == ["audit:view", "pipelines:edit"]
    assert exceeding(mine, workspace_actions({"pipelines": ["view"]})) == []


# ── migration: nobody's authority moves ─────────────────────────────────────

OVERRIDE_SHAPES = [
    None,
    {},
    {"pipelines": "operate"},
    {"pipelines": "full", "members": ["view", "edit"]},
    {"alerts": [], "audit": "view"},
    {"transforms": ["view", "view_data"], "connectors": "none"},
    {"members": "full"},
    {"sources": ["view", "bogus"], "nope": ["view"]},
]


@pytest.mark.parametrize("role, overrides", list(itertools.product(
    [r.value for r in Role], OVERRIDE_SHAPES)))
def test_migration_matches_the_code_for_every_template_and_override(role, overrides) -> None:
    assert _migration().materialise(role, overrides) == materialise(Role(role), overrides)


@pytest.mark.parametrize("role, overrides", list(itertools.product(list(Role), OVERRIDE_SHAPES)))
def test_materialised_map_preserves_every_old_action(role, overrides) -> None:
    """Every action the old resolver granted is in the stored map, and nothing
    else is except manage_access for member administrators."""
    old = effective(role, overrides)
    new = workspace_actions(materialise(role, overrides))
    admin = Action.EDIT in old.get(Module.MEMBERS, set())
    for module in Module:
        before = old.get(module, set()) - {M}
        assert new[module] - {M} == before, (role, overrides, module)
        if M in new[module]:
            assert admin and module in RESOURCE_MODULES and V in before


def test_only_member_administrators_receive_manage_access() -> None:
    for role in Role:
        perms = workspace_actions(template(role))
        has = any(M in perms[m] for m in RESOURCE_MODULES)
        assert has == is_workspace_admin(perms), role


def test_downgrade_role_keeps_a_member_admin_an_owner() -> None:
    assert legacy_role(template(Role.OWNER)) is Role.OWNER
    assert legacy_role(template(Role.ANALYST)) is Role.AUDITOR
    assert _migration()._legacy_role(template(Role.OWNER)) == "OWNER"


# ── organisation scope ──────────────────────────────────────────────────────

@pytest.mark.parametrize("role", list(OrgRole))
def test_org_templates_round_trip(role) -> None:
    actions = materialise_org(role)
    assert actions == sorted(_migration().ORG[role.value])
    assert legacy_org_role(actions) is role
    assert _migration()._legacy_org_role(actions) == role.value


def test_org_owner_and_admin_reach_every_workspace_member_does_not() -> None:
    assert Action.ACCESS_ALL_WORKSPACES in org_actions_from(materialise_org(OrgRole.ORG_OWNER))
    assert Action.ACCESS_ALL_WORKSPACES in org_actions_from(materialise_org(OrgRole.ORG_ADMIN))
    assert Action.ACCESS_ALL_WORKSPACES not in org_actions_from(
        materialise_org(OrgRole.ORG_MEMBER))


def test_org_actions_parse_raises_rather_than_trims() -> None:
    assert parse_org_actions(["create"]) == ["create", "view"]
    assert parse_org_actions([]) == []
    with pytest.raises(ValidationErrorLike):
        parse_org_actions(["reset"])
    with pytest.raises(ValidationErrorLike):
        parse_org_actions(["bogus"])
    with pytest.raises(ValidationErrorLike):
        parse_org_actions("admin")


def test_org_actions_from_reads_narrowly_and_platform_admin_holds_all() -> None:
    assert org_actions_from(["view", "reset", "x"]) == {V}
    assert org_actions_from(None, is_platform_admin=True) == set(ORG_ACTIONS)


def test_serialised_map_is_complete() -> None:
    assert set(serialise(workspace_actions({}))) == {m.value for m in Module}


# ── the background worker ───────────────────────────────────────────────────

def test_the_worker_context_reaches_restricted_pipelines() -> None:
    """Scheduled syncs of a restricted pipeline must keep running: the worker's
    context is a workspace administrator with every module action."""
    import uuid

    from app.core.context import RequestContext

    ctx = RequestContext.system(uuid.uuid4(), "trace")
    assert ctx.is_workspace_admin
    assert ctx.permissions[Module.PIPELINES] == ALL_PIPELINE
    assert resolve(ctx.permissions[Module.PIPELINES], admin=ctx.is_workspace_admin,
                   mode=RESTRICTED, grant=None) == ALL_PIPELINE - {C}


def test_downgrade_never_widens_organization_reach() -> None:
    """Both old administrator roles reached every workspace; someone holding
    `admin` without `access_all_workspaces` must come back as a member."""
    for actions in (["view", "admin"], ["view", "admin", "delete"], ["view", "create"]):
        assert legacy_org_role(actions) is OrgRole.ORG_MEMBER, actions
        assert _migration()._legacy_org_role(actions) == "ORG_MEMBER", actions
    assert legacy_org_role(["view", "access_all_workspaces"]) is OrgRole.ORG_ADMIN
