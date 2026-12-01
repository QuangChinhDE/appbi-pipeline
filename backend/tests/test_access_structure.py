"""Teams, projects and closed-by-default workspaces: the rules that need no database.

What these lock:

* a new row in a workspace that restricts new resources starts restricted and
  its creator holds every grantable action on it; elsewhere nothing changes;
* a project grant can carry what any filed row's grant can, never `create`;
* "visible through a project" is false, not NULL, on an unfiled row -- under
  NOT a NULL hides nothing, which is how a restricted row would leak;
* the model and the migration agree on who a grant can go to and what it can
  be on.

The database half (a team member sees what the team was given, a project grant
reaches its rows, the creator sees their row and nobody else does) is the live
check described in `docs/features/access-teams-projects/spec.md`.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.errors import ValidationError
from app.core.permissions import MODULE_ACTIONS, Action
from app.models.access import PRINCIPAL_TYPES, RESOURCE_TYPES, ResourceGrant
from app.services import resource_access as ra

MIGRATION = next((Path(__file__).resolve().parents[1] / "migrations" / "versions")
                 .glob("a7c3e91f5b24_*.py"))


class _Session:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, row) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        return None


def _ctx(restrict: bool, user_id: uuid.UUID | None = None):
    return SimpleNamespace(workspace_settings={"restrict_new_resources": restrict},
                           user_id=user_id or uuid.uuid4(), workspace_id=uuid.uuid4())


@pytest.mark.parametrize("kind", list(ra.KINDS.values()), ids=list(ra.KINDS))
def test_a_closed_workspace_restricts_a_new_row_and_grants_its_creator(kind) -> None:
    session, ctx = _Session(), _ctx(True)
    row = SimpleNamespace(id=uuid.uuid4(), access_mode=ra.INHERIT)
    asyncio.run(ra.on_create(session, ctx, kind, row))
    assert row.access_mode == ra.RESTRICTED
    [grant] = session.added
    assert isinstance(grant, ResourceGrant)
    assert (grant.principal_type, grant.principal_id) == ("user", ctx.user_id)
    assert (grant.resource_type, grant.resource_id) == (kind.type, row.id)
    assert set(grant.actions) == {a.value for a in ra.grantable(kind)}
    assert Action.MANAGE_ACCESS.value in grant.actions


def test_an_open_workspace_changes_nothing_on_create() -> None:
    session, ctx = _Session(), _ctx(False)
    row = SimpleNamespace(id=uuid.uuid4(), access_mode=ra.INHERIT)
    asyncio.run(ra.on_create(session, ctx, ra.KINDS["PIPELINE"], row))
    assert row.access_mode == ra.INHERIT and session.added == []


def test_a_project_grant_carries_any_row_action_but_never_create() -> None:
    every_row_action = set().union(*(set(MODULE_ACTIONS[k.module]) for k in ra.KINDS.values()))
    assert ra.PROJECT_ACTIONS == every_row_action - {Action.CREATE}
    assert ra.grantable(ra.kind_of("project")) == set(ra.PROJECT_ACTIONS)


def test_transforms_are_still_refused() -> None:
    """Their read paths are not filtered; nothing here changes that."""
    with pytest.raises(ValidationError):
        ra.kind_of("TRANSFORM")


def test_a_project_has_no_open_mode() -> None:
    ctx = SimpleNamespace(is_workspace_admin=True)
    with pytest.raises(ValidationError):
        asyncio.run(ra.set_mode(None, ctx, ra.PROJECT_KIND, SimpleNamespace(), ra.INHERIT))


def test_a_filed_row_cannot_be_opened_to_everyone() -> None:
    row = SimpleNamespace(project_id=uuid.uuid4(), access_mode=ra.RESTRICTED)
    with pytest.raises(ValidationError, match="project"):
        asyncio.run(ra.set_mode(None, SimpleNamespace(), ra.KINDS["PIPELINE"], row, ra.INHERIT))


def test_visible_through_a_project_is_false_not_null_on_an_unfiled_row() -> None:
    direct, filed = ra.granted_view(ra.KINDS["PIPELINE"], uuid.uuid4(), uuid.uuid4())
    sql = str(filed.compile(dialect=postgresql.dialect()))
    assert "project_id IS NOT NULL" in sql
    # Team grants count, and only teams of this person in the grant's workspace.
    assert "team_members" in str(direct.compile(dialect=postgresql.dialect()))


def test_model_and_migration_agree_on_principals_and_targets() -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    assert PRINCIPAL_TYPES == ("user", "team")
    assert "principal_type IN ('user','team')" in text
    assert "'PROJECT'" in text and "PROJECT" in RESOURCE_TYPES
    for table in ("sources", "destinations", "pipelines"):
        assert f'"{table}"' in text


def test_only_an_administrator_files_a_row_in_a_project() -> None:
    """Filing hands the row to the project's grants, which may exceed what the
    filer holds -- the escalation put_grant refuses. So only admins file."""
    from app.core.errors import ForbiddenError

    ctx = SimpleNamespace(is_workspace_admin=False)
    row = SimpleNamespace(project_id=None, access_mode=ra.RESTRICTED)
    with pytest.raises(ForbiddenError):
        asyncio.run(ra.set_project(None, ctx, ra.KINDS["SOURCE"], row, uuid.uuid4()))
