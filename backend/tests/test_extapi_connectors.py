"""The Base connectors on the extapis gateway (`base_vn/_extapi.py`), checked as data.

Like `test_base_connectors.py`: no Docker, no network, no tenant. What is
pinned here are the rules every extapis connector has to keep, so a new one
cannot quietly break them.
"""

from __future__ import annotations

import pytest

from app.connectors.base_vn import BY_KEY, EXTAPI_CONNECTORS, catalogue_entries, manifests
from app.connectors.base_vn._extapi import USER_PICKED_CURSOR, compile_manifest

ALL = list(EXTAPI_CONNECTORS)
IDS = [c.app for c in ALL]


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_registered_like_every_other_base_connector(connector) -> None:
    """In the group, not wired in on the side: the same lookups that find
    the other Base connectors find these."""
    assert BY_KEY[connector.connector_key] is connector
    assert connector.connector_key in manifests()
    entry = next(e for e in catalogue_entries() if e["connector_key"] == connector.connector_key)
    assert entry["category"] == "Base 3.0"
    assert entry["stream_count"] == len(connector.streams)


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_the_workspace_picks_the_cursor(connector) -> None:
    """No connector decides the cursor: none is named, and the catalogue's
    choice is honoured."""
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        inc = stream.get("incremental_sync")
        if not inc:
            continue
        assert inc["cursor_field"] == USER_PICKED_CURSOR, f"{connector.app}.{name}"
        assert inc["allow_catalog_defined_cursor_field"] is True, f"{connector.app}.{name}"


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_cursor_candidates_are_real_columns(connector) -> None:
    for stream in connector.streams:
        if stream.incremental:
            for column in stream.incremental.candidates:
                assert column in stream.properties, f"{connector.app}.{stream.name}.{column}"


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_nothing_is_stamped_as_a_cursor(connector) -> None:
    """The only fields added to a record are its parent id and a declared fold
    of its own values; a cursor column is never manufactured."""
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        declared = connector.stream(name)
        for transformation in stream.get("transformations", []):
            if transformation["type"] == "RemoveFields":
                assert declared.fold, f"{connector.app}.{name}: removes fields without a fold"
                continue
            for added in transformation["fields"]:
                if declared.fold and added["path"] == [declared.fold.into]:
                    # Built from the record's own keys -- by the fold and
                    # nothing else -- and never a cursor.
                    assert added["value"] == declared.fold.template(), name
                    assert not declared.incremental or (
                        declared.fold.into not in declared.incremental.candidates), name
                    continue
                assert "stream_partition." in added["value"], f"{connector.app}.{name}"


def _undescribed(properties: dict, prefix: str = "") -> list[str]:
    missing = []
    for name, prop in properties.items():
        path = f"{prefix}{name}"
        if not prop.get("description") or not prop.get("description_vi"):
            missing.append(path)
        missing += _undescribed(prop.get("properties") or {}, f"{path}.")
        items = prop.get("items") or {}
        missing += _undescribed(items.get("properties") or {}, f"{path}[].")
    return missing


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_every_field_says_what_it_means(connector) -> None:
    """The Dictionary tab shows the connector's own meaning first; a field
    this product wrote the schema for has no excuse to leave it to a guess."""
    for stream in connector.streams:
        assert not _undescribed(stream.properties), (
            f"{connector.app}.{stream.name}: {_undescribed(stream.properties)}")


def _parents(stream: dict) -> list[dict]:
    router = stream["retriever"].get("partition_router") or []
    routers = router if isinstance(router, list) else [router]
    return [c["stream"] for r in routers for c in r.get("parent_stream_configs", [])]


def _reads_changed_parents(stream: dict) -> bool:
    router = stream["retriever"].get("partition_router") or []
    routers = router if isinstance(router, list) else [router]
    return any(c.get("incremental_dependency") for r in routers for c in r.get("parent_stream_configs", []))


def test_deal_activity_reads_only_deals_changed_since_the_last_sync() -> None:
    """One call per deal is the cost; a sync pays it only for deals whose
    `updated_at` moved. The parent's cursor is fixed (not left empty for the
    catalogue), filtered server-side, and its mark lives in the child state."""
    sales = BY_KEY["source-base-sales"]
    stream = compile_manifest(sales)["definitions"]["streams"]["deal_activity"]
    (config,) = stream["retriever"]["partition_router"]["parent_stream_configs"]
    assert config["incremental_dependency"] is True
    deal = config["stream"]
    assert deal["name"] == "deal"
    assert deal["incremental_sync"]["cursor_field"] == "updated_at"
    assert deal["incremental_sync"]["allow_catalog_defined_cursor_field"] is False
    assert deal["incremental_sync"]["start_time_option"]["field_name"] == "last_update_stime"
    assert deal["incremental_sync"]["end_time_option"]["field_name"] == "last_update_etime"
    # Only the direct parent keeps a cursor: pipelines are still read whole.
    assert all("incremental_sync" not in p for p in _parents(deal))
    # A global mark: per-deal marks would re-admit every entry.
    assert stream["incremental_sync"]["global_substream_cursor"] is True


def test_changed_since_must_name_a_parent_cursor_candidate() -> None:
    from dataclasses import replace

    from app.connectors.base_vn._extapi import Parent

    sales = BY_KEY["source-base-sales"]
    bad = tuple(
        replace(s, parent=Parent(stream="deal", partition_field="deal_id", stamp=True,
                                 changed_since="name"))
        if s.name == "deal_activity" else s
        for s in sales.streams)
    with pytest.raises(ValueError, match="changed_since"):
        replace(sales, streams=bad).validate()


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_a_parent_is_read_without_a_cursor(connector) -> None:
    """A child reads its parent for the ids; a parent carrying the empty
    user-picked cursor warned once per record (86 lines in one run)."""
    def walk(stream: dict, path: str) -> None:
        for parent in _parents(stream):
            assert "$ref" not in parent, f"{path}: parent still referenced, not inlined"
            if not _reads_changed_parents(stream):
                assert "incremental_sync" not in parent, f"{path} -> {parent['name']}: parent has a cursor"
            walk(parent, f"{path} -> {parent['name']}")

    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        walk(stream, f"{connector.app}.{name}")


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_a_refusal_in_the_body_fails_the_sync(connector) -> None:
    """`status: 0` on a 200 is a refusal; read as success it would replace a
    table with nothing."""
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        filters = stream["retriever"]["requester"]["error_handler"]["response_filters"]
        assert any(
            f["action"] == "FAIL" and "response.get('status') == 0" in f.get("predicate", "")
            for f in filters
        ), f"{connector.app}.{name}"


def test_record_offset_paging_counts_records_not_pages() -> None:
    """eOffice `offset` counts records; sending 0, 1, 2… as PageIncrement does
    would re-read all but one record of every page."""
    stream = compile_manifest(BY_KEY["source-base-office-v3"])["definitions"]["streams"]["document"]
    paginator = stream["retriever"]["paginator"]
    assert paginator["pagination_strategy"]["type"] == "OffsetIncrement"
    assert paginator["page_token_option"]["field_name"] == "offset"
    assert paginator["page_token_option"]["inject_into"] == "body_json"
    assert paginator["page_size_option"]["field_name"] == "limit"


def test_hiring_contacts_are_read_per_talent_pool() -> None:
    """contact/list refuses a read without pool_id, and filters by
    updated_from on the server."""
    stream = compile_manifest(BY_KEY["source-base-hiring-v3"])["definitions"]["streams"]["contact"]
    retriever = stream["retriever"]
    assert retriever["requester"]["request_body_json"]["pool_id"] == "{{ stream_partition.pool_id }}"
    assert retriever["partition_router"]["parent_stream_configs"][0]["stream"]["name"] == "pool"
    assert stream["incremental_sync"]["start_time_option"]["field_name"] == "updated_from"


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_every_connector_ships_its_logo(connector) -> None:
    """The source list, the source page and the pipeline header ask for
    `/connectors/<key>/icon.svg` and never see `icon_url`; without the
    vendored file they fall back to a blank glyph."""
    from pathlib import Path
    icons = Path(__file__).resolve().parents[1] / "app" / "resources" / "connector_icons"
    assert (icons / f"{connector.connector_key}.svg").is_file(), connector.connector_key


def test_hiring_stages_and_interviews_are_read_per_parent() -> None:
    """stage/list needs an opening (or pipeline) id, interview/list a
    candidate id; neither answers without one."""
    streams = compile_manifest(BY_KEY["source-base-hiring-v3"])["definitions"]["streams"]
    stage, interview = streams["stage"]["retriever"], streams["interview"]["retriever"]
    assert stage["requester"]["request_body_json"]["opening_id"] == "{{ stream_partition.opening_id }}"
    assert stage["partition_router"]["parent_stream_configs"][0]["stream"]["name"] == "opening"
    assert interview["requester"]["request_body_json"]["candidate_id"] == "{{ stream_partition.candidate_id }}"
    assert interview["partition_router"]["parent_stream_configs"][0]["stream"]["name"] == "candidate"


def test_booking_pages_at_the_server_maximum_in_update_order() -> None:
    """booking/list takes `page` from 0 and `per_page` up to 100 (101 is
    `invalid_data`), and is walked in `updated_at` order so a booking changed
    mid-walk is re-read rather than skipped. The key names the tenant: no
    username in the body."""
    stream = compile_manifest(BY_KEY["source-base-booking-v3"])["definitions"]["streams"]["booking"]
    retriever = stream["retriever"]
    paginator = retriever["paginator"]
    assert paginator["page_size_option"]["field_name"] == "per_page"
    assert paginator["page_token_option"]["field_name"] == "page"
    assert paginator["pagination_strategy"]["page_size"] == 100
    assert paginator["pagination_strategy"]["start_from_page"] == 0
    assert retriever["requester"]["url_base"].endswith("/booking/v1/")
    assert retriever["requester"]["request_body_json"] == {"sort_by": "updated_at", "sort_order": "asc"}
    assert stream["incremental_sync"]["start_time_option"]["field_name"] == "updated_from"


def test_base_generations_are_separate_catalogue_headings() -> None:
    """Base 3.0 (extapis gateway, Dataset included) apart from Base 1.0."""
    from app.connectors.base_vn import CONNECTORS, EXTAPI_CONNECTORS, catalogue_entries
    by_key = {e["connector_key"]: e["category"] for e in catalogue_entries()}
    v3 = {c.connector_key for c in EXTAPI_CONNECTORS}
    assert {"source-base-dataset", "source-base-bpm", "source-base-sales",
            "source-base-booking-v3"} <= v3
    assert all(by_key[k] == "Base 3.0" for k in v3)
    assert all(by_key[c.connector_key] == "Base 1.0" for c in CONNECTORS)


def test_one_provider_may_own_both_base_headings() -> None:
    from app.connectors import providers
    base = next(p for p in providers() if p.key == "base_vn")
    assert base.categories == ("Base 1.0", "Base 3.0")


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_a_throttled_call_waits_for_the_quota_window(connector) -> None:
    """The gateway's 429 says when the quota resets; per-parent streams spend
    one call per record and must wait for it rather than give up mid-window."""
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        handler = stream["retriever"]["requester"]["error_handler"]
        first = handler["backoff_strategies"][0]
        assert first["type"] == "WaitTimeFromHeader" and first["header"] == "Retry-After", (
            f"{connector.app}.{name}")
        assert any(f.get("action") == "RATE_LIMITED" and 429 in f.get("http_codes", [])
                   for f in handler["response_filters"]), f"{connector.app}.{name}"


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_a_missing_scope_is_named(connector) -> None:
    """The gateway answers `insufficient_scope` with the missing scopes in
    `scopes`; the bare code told the reader nothing to fix."""
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        filters = stream["retriever"]["requester"]["error_handler"]["response_filters"]
        message = next(f["error_message"] for f in filters
                       if "response.get('status') == 0" in f.get("predicate", ""))
        assert "insufficient_scope" in message and "response.get('scopes')" in message, (
            f"{connector.app}.{name}")


def test_deal_activity_cursor_is_never_when_the_work_happened() -> None:
    """`since` can be backdated past the mark and silently dropped."""
    stream = BY_KEY["source-base-sales"].stream("deal_activity")
    assert stream.incremental.candidates == ("last_update",)


def test_dataset_records_page_through_a_form_body() -> None:
    """`dataset/records` reads `page` / `page_size` only from a form body; in
    JSON page 2 came back empty and every dataset stopped at 50 records."""
    stream = compile_manifest(BY_KEY["source-base-dataset"])["definitions"]["streams"]["record"]
    retriever = stream["retriever"]
    assert "request_body_json" not in retriever["requester"]
    assert retriever["requester"]["request_body_data"]["dataset_id"] == (
        "{{ stream_partition.dataset_id }}")
    paginator = retriever["paginator"]
    assert paginator["page_size_option"] == {
        "type": "RequestOption", "field_name": "page_size", "inject_into": "body_data"}
    assert paginator["page_token_option"]["inject_into"] == "body_data"
    assert paginator["page_token_option"]["field_name"] == "page"
    strategy = paginator["pagination_strategy"]
    assert (strategy["page_size"], strategy["start_from_page"],
            strategy["inject_on_first_request"]) == (50, 1, False)


def _json_injected():
    from app.connectors.base_vn._extapi import Before, Incremental, Keyset, Offset

    return {
        "incremental": Incremental(candidates=("id",)),
        "paginate": True,
        "before": Before(field="since", param="before", size=50),
        "keyset": Keyset(keys=("before",), size=50),
        "offset": Offset(size=50),
    }


@pytest.mark.parametrize("option", ["incremental", "paginate", "before", "keyset", "offset"])
def test_a_form_body_refuses_what_would_inject_into_json(option) -> None:
    from dataclasses import replace

    dataset = BY_KEY["source-base-dataset"]
    value = _json_injected()[option]
    bad = tuple(replace(s, pages=None, **{option: value}) if s.name == "record" else s
                for s in dataset.streams)
    with pytest.raises(ValueError, match="form body"):
        replace(dataset, streams=bad).validate()


#: Fields the API returned with no column for them, measured on 2026-11-21
#: against base.com.vn. Each now has a column; none may quietly go again.
MEASURED_COLUMNS = {
    ("source-base-workflow-v3", "job"): {
        "owner_id", "username", "creator_username", "tags", "stage_start", "stage_deadline",
        "stage_export", "workflow_export", "on_failed", "moves", "form"},
    ("source-base-workflow-v3", "stage"): {
        "backward", "deadline_adjustable", "default_followers", "skip_holidays", "todos", "form"},
    ("source-base-bpm", "job"): {"updated_at"},
    ("source-base-sales", "deal"): {
        "access_keys", "account_export", "cached_contacts", "color", "computed_stats", "config",
        "contact_export", "content", "counter_code", "counter_keywords", "counter_value", "data",
        "expected_deadline", "failed_info", "failed_reason_id", "files", "forwarded_from",
        "fs_export", "fs_pipeline_id", "image", "metadata", "overview", "product_ids",
        "real_order", "stage_deadline", "starred", "todos"},
    ("source-base-sales", "account"): {
        "access_keys", "collaborators", "computed_stats", "config", "content", "data", "files",
        "starred"},
    ("source-base-sales", "contact"): {
        "access_keys", "account_export", "collaborators", "computed_stats", "config", "data",
        "description", "files", "starred"},
}


@pytest.mark.parametrize("key,stream", sorted(MEASURED_COLUMNS), ids=lambda v: str(v))
def test_every_measured_field_has_a_column(key, stream) -> None:
    declared = set(BY_KEY[key].stream(stream).properties)
    assert MEASURED_COLUMNS[(key, stream)] <= declared, MEASURED_COLUMNS[(key, stream)] - declared


def test_workflow_v3_asks_for_the_key_password() -> None:
    from app.connectors.base_vn._extapi import connection_specification

    assert "api_password" in connection_specification(BY_KEY["source-base-workflow-v3"])["properties"]


def test_bpm_offers_the_column_its_filter_reads() -> None:
    """`updated_at_from` filters on `updated_at`; it is the natural cursor."""
    assert "updated_at" in BY_KEY["source-base-bpm"].stream("job").incremental.candidates


MEASURED_COLUMNS.update({
    ("source-base-lead", "lead"): {
        "priority_band", "content", "anonymous_id", "source_gid", "collections", "process_ids"},
    ("source-base-lead", "lead_feed"): {
        "data", "date_index", "linked_gids", "source_header", "attachment", "ext_service_id",
        "ext_service_header", "form", "updates"},
    ("source-base-lead", "service_field"): {"code", "label", "options", "scope"},
    ("source-base-lead", "service_system_field"): {"data", "generated", "lead_type"},
})


@pytest.mark.parametrize("key,stream", [k for k in sorted(MEASURED_COLUMNS) if k[0] == "source-base-lead"],
                         ids=lambda v: str(v))
def test_every_measured_lead_field_has_a_column(key, stream) -> None:
    declared = set(BY_KEY[key].stream(stream).properties)
    assert MEASURED_COLUMNS[(key, stream)] <= declared, MEASURED_COLUMNS[(key, stream)] - declared


def test_lead_username_is_optional_and_never_looked_up_bare() -> None:
    """Every Lead endpoint returned the same rows with `username` set, empty or
    absent (measured 2026-11-21); a source without it must compile to a body
    that does not fail on the missing key."""
    from app.connectors.base_vn._extapi import connection_specification

    lead = BY_KEY["source-base-lead"]
    assert "username" not in connection_specification(lead)["required"]
    for name, stream in compile_manifest(lead)["definitions"]["streams"].items():
        assert stream["retriever"]["requester"]["request_body_json"]["username"] == (
            "{{ config.get('username') or None }}"), name


def test_bpm_reads_every_service_when_none_is_named() -> None:
    """`job/list` refuses a missing service_id (400 `service_id_required`,
    measured 2026-12-29), so an empty setting walks `services` instead of
    sending a request without one."""
    from app.adapters.airbyte_protocol.protocol import with_scoped_partitions
    from app.connectors.base_vn._extapi import connection_specification

    bpm = BY_KEY["source-base-bpm"]
    assert "service_id" not in connection_specification(bpm)["required"]
    manifest = compile_manifest(bpm)
    for empty in ({}, {"service_id": ""}, {"service_id": None}):
        assert with_scoped_partitions(manifest, empty) == manifest
    retriever = manifest["definitions"]["streams"]["job"]["retriever"]
    assert retriever["requester"]["request_body_json"]["service_id"] == (
        "{{ stream_partition.parent_id }}")
    parent = retriever["partition_router"]["parent_stream_configs"][0]
    assert (parent["stream"]["name"], parent["partition_field"]) == ("service", "parent_id")
    service = manifest["definitions"]["streams"]["service"]["retriever"]["requester"]
    assert "service_id" not in service["request_body_json"]


def test_bpm_reads_only_the_service_that_is_named() -> None:
    from app.adapters.airbyte_protocol.protocol import with_scoped_partitions

    manifest = compile_manifest(BY_KEY["source-base-bpm"])
    job = with_scoped_partitions(manifest, {"service_id": "Ab12"})[
        "definitions"]["streams"]["job"]["retriever"]
    assert job["partition_router"] == {
        "type": "ListPartitionRouter", "values": ["Ab12"], "cursor_field": "parent_id"}
    assert "request_body_data" not in job["requester"]


def test_a_narrowing_setting_must_be_optional_and_declared() -> None:
    from dataclasses import replace

    bpm = BY_KEY["source-base-bpm"]
    required = tuple(replace(f, required=True) for f in bpm.body_fields)
    for fields in ((), required):
        with pytest.raises(ValueError, match="narrowed_by"):
            replace(bpm, body_fields=fields).validate()
    wrong = tuple(replace(s, parent=replace(s.parent, partition_field="service_id"))
                  if s.parent else s for s in bpm.streams)
    with pytest.raises(ValueError, match="partition_field"):
        replace(bpm, streams=wrong).validate()


def test_a_required_body_field_still_compiles_as_before() -> None:
    """Only an optional field changes form; Project's required `user_id` must
    still be looked up directly so a missing value fails loudly."""
    for connector in ALL:
        for field in connector.body_fields:
            if not field.required:
                continue
            for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
                body = stream["retriever"]["requester"].get("request_body_json") or \
                    stream["retriever"]["requester"].get("request_body_data")
                assert body[field.name] == "{{ config['" + field.name + "'] }}", (connector.app, name)


def test_lead_names_its_labels_and_statuses() -> None:
    lead = BY_KEY["source-base-lead"]
    assert lead.stream("service_label").path == "service/get.labels"
    assert lead.stream("service_status").path == "service/get.statuses"
    assert {"id", "name"} <= set(lead.stream("service_label").properties)
    assert {"key", "label"} <= set(lead.stream("service_status").properties)


def test_dataset_record_folds_every_form_key_into_one_column() -> None:
    """Each record stays one row: `form_<id>` objects become `form` =
    [{id, code, name, type, value}], added before the source keys are removed."""
    stream = compile_manifest(BY_KEY["source-base-dataset"])["definitions"]["streams"]["record"]
    add, remove = stream["transformations"]
    assert add["type"] == "AddFields" and add["fields"][0]["path"] == ["form"]
    assert "k.startswith('form_')" in add["fields"][0]["value"]
    assert remove == {"type": "RemoveFields", "field_pointers": [["form_*"]]}
    schema = stream["schema_loader"]["schema"]["properties"]["form"]
    assert set(schema["items"]["properties"]) == {"id", "code", "name", "type", "value"}


def test_a_fold_must_land_in_a_declared_column() -> None:
    from dataclasses import replace

    from app.connectors.base_vn._extapi import Fold

    dataset = BY_KEY["source-base-dataset"]
    bad = tuple(replace(s, fold=Fold(prefix="form_", into="undeclared")) if s.name == "record" else s
                for s in dataset.streams)
    with pytest.raises(ValueError, match="fold"):
        replace(dataset, streams=bad).validate()


def test_fold_template_names_by_code_then_id_and_keeps_odd_values() -> None:
    """Rendered with plain Jinja (the CDK uses Jinja too, then reads the
    output back as a Python literal).

    The name predates 2026-11-27, when each item was `{field, value}` with
    `field` the code, else the id. Items now carry the whole field object --
    code *and* id, plus name and type -- so both names survive on every item;
    the id from the key is still the fallback for a value that is not an
    object. Every key of a field object survives, including one Base might
    add later."""
    import ast

    from jinja2 import Environment

    from app.connectors.base_vn._extapi import Fold

    a = {"id": "a", "code": "ngay", "name": "Ngày phát sinh", "type": "date", "value": 1786665600}
    b = {"id": "b", "code": "", "name": "Tên", "type": "text", "value": "O'Neil \"q\"\nDòng 2"}
    c = {"id": "c", "code": "lnk", "name": "L", "type": "internal-link-record",
         "value": [{"id": "z"}], "added_later": True}
    e = {"id": "e", "code": "f", "name": "F", "type": "float", "value": None}
    record = {
        "id": "r", "form": ["a", "b", "c", "e"],
        "form_a": a, "form_b": b, "form_c": c, "form_e": e,
        "form_d": "not an object",
        "form_x": {"code": "no_id", "value": 1},
        "formula": 1,
    }
    rendered = Environment().from_string(Fold(prefix="form_", into="form").template()).render(record=record)
    assert ast.literal_eval(rendered) == [
        a, b, c, e,
        {"id": "d", "value": "not an object"},
        {"id": "x", "value": {"code": "no_id", "value": 1}},
    ]


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_every_extapi_connector_offers_the_key_password(connector) -> None:
    """Keys issued with a password answer 401 without X-API-PASSWORD
    (measured 2026-11-23 on Dataset and Workflow 3.0). A form that cannot
    take the password makes such a key unusable, however correct it is."""
    from app.connectors.base_vn._extapi import connection_specification

    spec = connection_specification(connector)
    assert "api_password" in spec["properties"], connector.app
    assert spec["properties"]["api_password"].get("airbyte_secret") is True
    assert "api_password" not in spec["required"], connector.app
    # And it is actually sent: a field nobody reads would pass the checks above.
    for name, stream in compile_manifest(connector)["definitions"]["streams"].items():
        headers = stream["retriever"]["requester"]["request_headers"]
        assert headers["X-API-PASSWORD"] == "{{ config.get('api_password') or '' }}", (connector.app, name)
