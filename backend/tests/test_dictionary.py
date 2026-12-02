"""The data dictionary: what each field of a stream means.

Three layers resolve a field's meaning, per locale: a person's source-scoped
USER override, the connector's shipped default, or nothing. These tests pin the
resolution and the edit rules. Offline, in the house style: the pure resolver is
tested directly, and the edit path against a minimal fake session -- the suite
has no database.
"""

from __future__ import annotations

import asyncio
import pathlib
import uuid

import pytest

from app.connectors.base_vn._shared import COMMON_FIELD_DOCS, _apply_common_docs, _schema
from app.connectors.base_vn.core import ACCOUNT
from app.core.errors import ValidationError
from app.models.dictionary import ORIGIN_CONNECTOR, ORIGIN_USER
from app.services import dictionary, schema_service


# ── connector default (AC 1) and field_tree passthrough (AC 2) ────────────────

def test_field_tree_passes_description() -> None:
    """A property's `description` / `description_vi` reach the field row."""
    schema = {
        "type": "object",
        "properties": {
            "code": {"type": ["null", "string"], "description": "A code.",
                     "description_vi": "Một mã."},
            "bare": {"type": ["null", "string"]},
        },
    }
    rows = {r["path"]: r for r in schema_service.field_tree(schema)}
    assert rows["code"]["description"] == "A code."
    assert rows["code"]["description_vi"] == "Một mã."
    # An undescribed field carries None, not a missing key.
    assert rows["bare"]["description"] is None
    assert rows["bare"]["description_vi"] is None


def test_connector_default_surfaces() -> None:
    """A definition authored in `Stream.field_docs` reaches the field tree in
    both languages, through the connector's schema."""
    user = next(s for s in ACCOUNT.streams if s.name == "user")
    rows = {r["path"]: r for r in schema_service.field_tree(_schema(ACCOUNT, user))}
    assert rows["username"]["description"]
    assert rows["username"]["description_vi"]
    # The Vietnamese is its own text, not an echo of the English.
    assert rows["username"]["description"] != rows["username"]["description_vi"]


def test_common_glossary_applies_to_unauthored_fields() -> None:
    """A Base-wide field a stream does not author itself still gets the common
    default. `account.user` authors no definition for `since`, so the glossary
    supplies one, in both languages."""
    user = next(s for s in ACCOUNT.streams if s.name == "user")
    assert "since" not in user.field_docs
    rows = {r["path"]: r for r in schema_service.field_tree(_schema(ACCOUNT, user))}
    assert rows["since"]["description"] == COMMON_FIELD_DOCS["since"].description
    assert rows["since"]["description_vi"] == COMMON_FIELD_DOCS["since"].description_vi


def test_stream_field_doc_overrides_common_glossary() -> None:
    """A stream's own definition wins over the common glossary. `account.user`
    authors `id`, so the field tree shows that, not the generic default."""
    user = next(s for s in ACCOUNT.streams if s.name == "user")
    rows = {r["path"]: r for r in schema_service.field_tree(_schema(ACCOUNT, user))}
    assert rows["id"]["description"] == user.field_docs["id"].description
    assert rows["id"]["description"] != COMMON_FIELD_DOCS["id"].description


def test_common_glossary_applies_to_nested_fields() -> None:
    """The glossary reaches a field nested in an object or an array's items, the
    same way `field_tree` descends -- Base reuses `id`/`name` nested."""
    props = {
        "leader": {"type": "object", "properties": {"id": {"type": ["null", "string"]}}},
        "members": {"type": "array",
                    "items": {"properties": {"name": {"type": ["null", "string"]}}}},
    }
    _apply_common_docs(props)
    assert props["leader"]["properties"]["id"]["description"] == COMMON_FIELD_DOCS["id"].description
    assert props["members"]["items"]["properties"]["name"]["description"] == COMMON_FIELD_DOCS["name"].description


# ── resolution precedence (AC 5), overlay and revert view (AC 3) ──────────────

def _field(path: str, en: str | None, vi: str | None) -> dict:
    return {"path": path, "description": en, "description_vi": vi}


def test_resolution_precedence() -> None:
    """USER override wins over the connector default; the default stands where
    there is no override; neither leaves origin None."""
    overrides = {("user", "username", "en"): "Our login name."}
    field = _field("username", "The login name.", "Tên đăng nhập.")
    dictionary._overlay_field(field, "user", overrides)
    # English: overridden.
    assert field["description"] == "Our login name."
    assert field["definition_origin"] == ORIGIN_USER
    # Vietnamese: no override, keeps the connector default.
    assert field["description_vi"] == "Tên đăng nhập."
    assert field["definition_origin_vi"] == ORIGIN_CONNECTOR


def test_undefined_field_has_no_origin() -> None:
    field = _field("mystery", None, None)
    dictionary._overlay_field(field, "user", {})
    assert field["description"] is None
    assert field["definition_origin"] is None
    assert field["definition_origin_vi"] is None


def test_override_is_source_scoped() -> None:
    """An override is keyed by stream: it never bleeds onto a field of the same
    path in another stream (the query itself scopes by source)."""
    overrides = {("user", "name", "en"): "A person's name."}
    other = _field("name", "The unit's name.", "Tên đơn vị.")
    dictionary._overlay_field(other, "group", overrides)  # different stream
    assert other["description"] == "The unit's name."
    assert other["definition_origin"] == ORIGIN_CONNECTOR


# ── the edit path (AC 3, 4, 7) against a fake session ─────────────────────────

class _Stream:
    def __init__(self, name: str, schema: dict) -> None:
        self.stream_name = name
        self.json_schema = schema


class _Pipeline:
    def __init__(self, streams: list[_Stream]) -> None:
        self.id = uuid.uuid4()
        self.name = "pl"
        self.workspace_id = uuid.uuid4()
        self.source_id = uuid.uuid4()
        self.streams = streams


class _Source:
    def __init__(self, source_id: uuid.UUID) -> None:
        self.id = source_id
        self.connector_key = "base-account"


class _Ctx:
    user_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    email = "t@e.st"
    full_name = "T"
    ip_address = None
    user_agent = None
    trace_id = "trace"


class _FakeSession:
    """Just enough of AsyncSession for `set_description` and `audit.record`."""

    def __init__(self, source: _Source, existing=None) -> None:
        self._source = source
        self._existing = existing
        self.added: list = []
        self.deleted: list = []

    async def get(self, model, ident):  # Source lookup
        return self._source

    async def scalar(self, _stmt):  # existing override lookup
        return self._existing

    def add(self, obj) -> None:
        self.added.append(obj)

    async def delete(self, obj) -> None:
        self.deleted.append(obj)

    async def flush(self) -> None:
        return None


_SCHEMA = {"type": "object", "properties": {"username": {"type": ["null", "string"]}}}


def _run(coro):
    return asyncio.run(coro)


def test_edit_unknown_stream_refused() -> None:
    pipe = _Pipeline([_Stream("user", _SCHEMA)])
    sess = _FakeSession(_Source(pipe.source_id))
    with pytest.raises(ValidationError) as err:
        _run(dictionary.set_description(sess, _Ctx(), pipe, "ghost", "username", "en", "x"))
    assert err.value.code == "DICTIONARY_UNKNOWN_STREAM"


def test_edit_unknown_field_refused() -> None:
    pipe = _Pipeline([_Stream("user", _SCHEMA)])
    sess = _FakeSession(_Source(pipe.source_id))
    with pytest.raises(ValidationError) as err:
        _run(dictionary.set_description(sess, _Ctx(), pipe, "user", "nope", "en", "x"))
    assert err.value.code == "DICTIONARY_UNKNOWN_FIELD"


def test_edit_bad_locale_refused() -> None:
    pipe = _Pipeline([_Stream("user", _SCHEMA)])
    sess = _FakeSession(_Source(pipe.source_id))
    with pytest.raises(ValidationError) as err:
        _run(dictionary.set_description(sess, _Ctx(), pipe, "user", "username", "fr", "x"))
    assert err.value.code == "DICTIONARY_UNKNOWN_LOCALE"


def test_edit_too_long_refused() -> None:
    pipe = _Pipeline([_Stream("user", _SCHEMA)])
    sess = _FakeSession(_Source(pipe.source_id))
    with pytest.raises(ValidationError) as err:
        _run(dictionary.set_description(
            sess, _Ctx(), pipe, "user", "username", "en", "x" * 2001))
    assert err.value.code == "DICTIONARY_TOO_LONG"


def test_edit_writes_override_against_the_source() -> None:
    """A new definition is stored against the pipeline's source and locale --
    not the pipeline -- so every pipeline on that source reads it."""
    pipe = _Pipeline([_Stream("user", _SCHEMA)])
    source = _Source(pipe.source_id)
    sess = _FakeSession(source, existing=None)
    _run(dictionary.set_description(sess, _Ctx(), pipe, "user", "username", "vi", "Tên."))
    row = next(o for o in sess.added if getattr(o, "field_path", None) == "username")
    assert row.source_id == source.id
    assert row.connector_key == source.connector_key
    assert row.locale == "vi"
    assert row.description == "Tên."


def test_edit_empty_reverts() -> None:
    """Empty text deletes the existing override (reverts to the default)."""
    pipe = _Pipeline([_Stream("user", _SCHEMA)])

    class _Row:
        field_path = "username"
        description = "old"
    existing = _Row()
    sess = _FakeSession(_Source(pipe.source_id), existing=existing)
    _run(dictionary.set_description(sess, _Ctx(), pipe, "user", "username", "en", "   "))
    assert existing in sess.deleted


# ── permission gate (AC 6): structural, since the suite has no HTTP client ────

def test_edit_requires_pipelines_edit() -> None:
    """The dictionary edit endpoint authorizes with PIPELINES.EDIT before it
    touches anything -- the same gate every pipeline mutation uses."""
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "app" / "api" / "v1" / "pipelines.py").read_text(encoding="utf-8")
    block = src.split("async def edit_dictionary", 1)[1].split("async def ", 1)[0]
    assert "ctx.require(Module.PIPELINES, Action.EDIT)" in block
