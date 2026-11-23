"""The Base connector definitions, checked as data.

A Base connector is not code that runs: it is a declarative manifest handed to
Airbyte's `source-declarative-manifest` runner through the
`__injected_declarative_manifest` config key. So the definition is data, and
data is what these tests read -- no Docker, no network, no tenant.

The properties pinned here are the ones whose breakage is silent. A wrong
cursor field fails loudly on the first sync; a wrong *default domain* sends
every request to a separate Base installation that answers a valid token with a
message indistinguishable from an expired one, and the reader has no reason to
suspect the dropdown they never touched.
"""

from __future__ import annotations

import pytest

from app.connectors.base_vn import CONNECTORS, catalogue_entries, manifests
from app.connectors.base_vn._shared import (
    KNOWN_DOMAINS,
    RUNNER_REPOSITORY,
    compile_manifest,
    connection_specification,
)

#: The installation most customers are on. Documented as "bản chính" in the
#: field's own description, so it has to be what the form pre-selects.
PRIMARY_DOMAIN = "base.vn"
SECOND_DOMAIN = "base.com.vn"

ALL = list(CONNECTORS)
IDS = [c.app for c in ALL]


# ── domain ─────────────────────────────────────────────────────────────────

def test_primary_domain_leads_the_known_list() -> None:
    """`domains[0]` is both the form default and the manifest's fallback, so
    the order is behaviour rather than presentation."""
    assert KNOWN_DOMAINS[0] == PRIMARY_DOMAIN
    assert SECOND_DOMAIN in KNOWN_DOMAINS


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_domain_is_free_text_and_required(connector) -> None:
    spec = connection_specification(connector)
    domain = spec["properties"]["domain"]
    assert "enum" not in domain and "default" not in domain, connector.app
    assert "domain" in spec["required"], connector.app
    assert PRIMARY_DOMAIN in domain["examples"]


@pytest.mark.parametrize("host,ok", [
    ("base.vn", True), ("base.com.vn", True), ("basevn.tech", True),
    ("localhost", False), ("127.0.0.1", False), ("10.0.0.5", False), ("intranet", False),
    ("base.vn:8080", False), ("base.vn/x", False), ("evil.com@base.vn", False), ("BASE.VN", False),
])
def test_domain_pattern_rejects_internal_hosts(host, ok) -> None:
    import re
    from app.connectors.base_vn._shared import DOMAIN_PATTERN
    assert bool(re.match(DOMAIN_PATTERN, host)) is ok


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_domain_is_interpolated_not_baked(connector) -> None:
    """The host has to come from the config at request time. Substituting it
    when the manifest is compiled would bake one installation into a connector
    that ships to customers on both, and the dropdown would do nothing."""
    manifest = compile_manifest(connector)
    for name, stream in manifest["definitions"]["streams"].items():
        url = stream["retriever"]["requester"]["url_base"]
        assert "{domain}" not in url, f"{connector.app}.{name} still has a literal placeholder"
        assert "config['domain']" in url, f"{connector.app}.{name} does not read config"
        # The fallback inside the interpolation is the same default the form
        # shows; a disagreement there is a source created with no domain
        # silently talking to the other installation.
        assert connector.domains[0] in url, f"{connector.app}.{name} falls back elsewhere"


@pytest.mark.parametrize("domain", [PRIMARY_DOMAIN, SECOND_DOMAIN])
@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_both_domains_resolve_to_a_plausible_host(connector, domain: str) -> None:
    """What the interpolation would produce, rendered by hand.

    Not a network call -- it checks the shape, which is where a typo hides: a
    missing dot yields `servicebase.vn`, which resolves to somebody else's
    domain rather than failing.
    """
    template = connector.url_base
    rendered = template.replace("{domain}", domain)
    assert rendered.startswith("https://")
    host = rendered.split("//", 1)[1].split("/", 1)[0]
    assert host.endswith("." + domain) or host == domain, host
    assert ".." not in host and not host.startswith(".")


# ── certification, and what it is allowed to claim ─────────────────────────

@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_certification_is_earned_not_defaulted(connector) -> None:
    """`SUPPORTED` means measured against a live tenant. It was the dataclass
    default, so every connector claimed it by doing nothing -- which made the
    strongest word in the vocabulary carry no information."""
    assert connector.certification in ("SUPPORTED", "BETA"), connector.certification


def test_catalogue_status_fields_agree() -> None:
    """Three fields described the same thing and disagreed on screen:
    `certification=SUPPORTED` beside `release_stage=beta` beside
    `support_level=certified`. A reader had no way to know which to believe."""
    for entry in catalogue_entries():
        supported = entry["certification"] == "SUPPORTED"
        assert entry["release_stage"] == ("generally_available" if supported else "beta")
        assert entry["support_level"] == ("certified" if supported else "community")


def test_bundled_connectors_stay_offered_under_the_default_launch_scope() -> None:
    """The regression this had to avoid.

    `SUPPORTED_ONLY` is the shipped launch scope and it offered
    `certification == "SUPPORTED"` and nothing else, so telling the truth here
    would have removed all twelve Base connectors from the create wizard. They
    are exempt as BUNDLED for the same reason BUILDER already was: the scope
    exists to fence off upstream connectors nobody here has tested, and these
    are not upstream.
    """
    from app.core.config import Settings

    settings = Settings(connector_launch_scope="SUPPORTED_ONLY", connector_beta_allowlist="")
    for entry in catalogue_entries():
        assert settings.connector_is_offered(
            entry["connector_key"], entry["certification"], "BUNDLED"
        ), entry["connector_key"]


# ── the cursor's overlap ───────────────────────────────────────────────────

def test_incremental_streams_carry_a_lookback_window() -> None:
    """Without an overlap the window is `[state, now]` and a record that
    arrives after the sync that should have collected it is never read again --
    clock skew between Base and this host is enough."""
    seen = 0
    for name, manifest in manifests().items():
        for stream_name, stream in manifest["definitions"]["streams"].items():
            cursor = stream.get("incremental_sync")
            if not cursor:
                continue
            seen += 1
            assert "lookback_window" in cursor, f"{name}.{stream_name}"
            assert "config.get('lookback_window')" in cursor["lookback_window"], (
                f"{name}.{stream_name} bakes the overlap instead of reading config"
            )
    assert seen > 0, "no incremental stream found; the test is not proving anything"


def test_lookback_defaults_to_off() -> None:
    """Off by default, and the reason is that the destination write mode is the
    workspace's choice: re-reading an overlap is free under append_dedup and
    duplicates rows under plain append. So it is offered per source rather than
    decided here for everybody."""
    for connector in ALL:
        properties = connection_specification(connector)["properties"]
        if not any(s.incremental for s in connector.streams):
            assert "lookback_window" not in properties, connector.app
            continue
        assert properties["lookback_window"]["default"] == "PT0S", connector.app


# ── things that were already right and must stay that way ──────────────────

@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_every_stream_can_deduplicate(connector) -> None:
    """A re-sync with no primary key appends instead of replacing. `validate()`
    enforces this at import; pinning it here says it is a rule, not an
    accident."""
    for stream in connector.streams:
        assert stream.primary_key, f"{connector.app}.{stream.name}"


@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_substream_parents_exist(connector) -> None:
    names = {s.name for s in connector.streams}
    for stream in connector.streams:
        if stream.parent:
            assert stream.parent.stream in names, f"{connector.app}.{stream.name}"


def test_all_connectors_run_on_the_stock_airbyte_runner() -> None:
    """No fork, no patched image: the manifest is the connector and Airbyte's
    published runner executes it."""
    for entry in catalogue_entries():
        assert entry["docker_repository"] == RUNNER_REPOSITORY
        assert entry["declarative_manifest"]["type"] == "DeclarativeSource"


# ── a scope that is the only way in ────────────────────────────────────────

@pytest.mark.parametrize("connector", ALL, ids=IDS)
def test_a_required_scope_cannot_be_satisfied_by_an_empty_list(connector) -> None:
    """Base Table has no "read everything" route and no endpoint that lists the
    tables an account can see, so its ids are supplied by the workspace or the
    stream cannot run at all.

    `required` alone does not say that: JSON Schema is satisfied by the `[]`
    the form sends for a field nobody filled in, and that configuration is
    accepted and then syncs nothing, once per schedule, reporting a failure
    that names a missing parameter rather than a missing answer. `minItems`
    is what turns it into a refusal at configuration time.
    """
    spec = connection_specification(connector)
    for stream in connector.streams:
        if not (stream.scope and stream.scope.required):
            continue
        key = stream.scope.config_key
        assert key in spec["required"], f"{connector.app}.{stream.name}"
        assert spec["properties"][key].get("minItems") == 1, key
        assert "default" not in spec["properties"][key], key


def test_base_table_reads_records_per_named_table() -> None:
    """The reviewed builder manifest hardcoded `table.base.vn` and its recorded
    success came from that installation. A `base.com.vn` token probed against
    it answers `access_token_v2_invalid_3` -- which reads as an expired token
    and is not -- while the same token on `base.com.vn` is accepted. So the
    host has to stay templated, like every other connector here."""
    from app.connectors.base_vn import TABLE

    manifest = compile_manifest(TABLE)
    stream = manifest["definitions"]["streams"]["record"]
    requester = stream["retriever"]["requester"]
    assert "{{ config['domain']" in requester["url_base"]
    assert requester["url_base"].startswith("https://table.")
    assert requester["path"] == "records"
    # `page`, which every other older Base app uses, is accepted here and
    # ignored: the paginator would then re-read page zero until the sync is
    # stopped rather than finishing.
    paginator = stream["retriever"]["paginator"]
    assert paginator["page_token_option"]["field_name"] == "page_id"
    assert stream["retriever"]["record_selector"]["extractor"]["field_path"] == ["data"]
    assert manifest["metadata"]["appbi_scopes"]["record"] == {
        "config_key": "table_ids", "field": "table_id",
    }


def test_base_table_deduplicates_per_table_not_per_installation() -> None:
    """Every named table lands in one destination table, so the key has to
    survive two sheets that number their rows independently.

    Measured on base.com.vn tables 307, 295 and 294: 129 rows, 129 distinct
    ids, no overlap -- Base draws them from one installation-wide sequence. But
    that is an observation about three tables, not a promise, and a bare `id`
    that turns out to be per-table deduplicates one sheet's rows away using
    another's. `table_id` is on every row and constant within a partition, so
    the composite costs nothing."""
    from app.connectors.base_vn import TABLE

    stream = TABLE.stream("record")
    assert stream.primary_key == ("table_id", "id")
    schema = compile_manifest(TABLE)["definitions"]["streams"]["record"]
    properties = schema["schema_loader"]["schema"]["properties"]
    for key in ("table_id", "id", "last_update"):
        assert key in properties, key
    # Open, because `vals` and `form` hold user-defined columns that differ per
    # sheet -- 14 keys on one of the measured tables, 11 on another.
    assert schema["schema_loader"]["schema"]["additionalProperties"] is True


def test_the_token_advice_cannot_classify_a_non_token_failure() -> None:
    """`adapters/error_mapper.py` reads a failure's text to categorise it, and
    the pattern it looks for is `access_token_v2_invalid`. The FAIL handler used
    to print that string as advice on every `code: 0` refusal, so it matched
    itself: `INVALID_DATA` -- a wrong or missing id -- came back as
    SOURCE_AUTHENTICATION_FAILED, telling the reader to replace a token that
    was working. On Base Table, naming the wrong table is the likeliest mistake
    there is, so that was the answer to the most common question."""
    import re

    from app.adapters.error_mapper import classify
    from app.connectors.base_vn._shared import _error_handler

    fail = next(f for f in _error_handler()["response_filters"]
                if f.get("action") == "FAIL")
    message = fail["error_message"]
    # The trigger word may appear, but only inside a conditional that tests the
    # response's own message -- never as unconditional prose.
    assert "{% if" in message and "access_token" in message
    unconditional = re.sub(r"\{%\s*if.*?\{%\s*endif\s*%\}", "", message, flags=re.S)
    assert "access_token" not in unconditional, unconditional

    # And the rendered result still classifies a real token refusal correctly.
    assert classify("Base rejected this request: access_token_v2_invalid_3."
                    " The token is not accepted for this application.").code == (
        "SOURCE_AUTHENTICATION_FAILED")
    assert classify(
        "Base rejected this request: INVALID_DATA."
    ).code != "SOURCE_AUTHENTICATION_FAILED"


def test_wework_tasks_page_by_keyset_not_by_page_number() -> None:
    """`task/list` answers `last_id` / `last_update` and `is_remain`; the next
    page is asked for with those two values, not with a page number."""
    from app.connectors.base_vn import WEWORK
    stream = compile_manifest(WEWORK)["definitions"]["streams"]["task"]
    retriever = stream["retriever"]
    body = retriever["requester"]["request_body_data"]
    assert retriever["requester"]["path"] == "task/list"
    assert body["sort"] == "last_update"
    assert "next_page_token" in body["last_id"] and "next_page_token" in body["last_update"]
    strategy = retriever["paginator"]["pagination_strategy"]
    assert strategy["type"] == "CursorPagination"
    assert "is_remain" in strategy["stop_condition"]
    assert "page_token_option" not in retriever["paginator"]
    assert "partition_router" not in retriever


def test_workflow_list_declares_no_page_size() -> None:
    """`workflows/get` ignores every size parameter and answers 20; a declared
    500 ended the walk after the first page (20 of 1,479)."""
    from app.connectors.base_vn import WORKFLOW
    paginator = compile_manifest(WORKFLOW)["definitions"]["streams"]["workflow"]["retriever"]["paginator"]
    assert "page_size_option" not in paginator
    assert "page_size" not in paginator["pagination_strategy"]


def test_goal_reads_each_cycle_by_path_without_a_username() -> None:
    """`cycle/get.full` answers by the cycle's `path` (by `id` it is empty),
    and the key names the tenant: the reference YAML's hard-coded username is
    not needed, and an unknown one turns the answer into an HTML page."""
    from app.connectors.base_vn import GOAL
    streams = compile_manifest(GOAL)["definitions"]["streams"]
    for name in ("target", "goal", "kr", "checkin", "review"):
        retriever = streams[name]["retriever"]
        assert retriever["requester"]["path"] == "cycle/get.full"
        assert retriever["requester"]["request_body_data"]["path"] == "{{ stream_partition.parent_id }}"
        assert retriever["partition_router"]["parent_stream_configs"][0]["parent_key"] == "path"
    for stream in streams.values():
        body = stream["retriever"]["requester"]["request_body_data"]
        assert "username" not in body
        assert set(body) >= {"access_token_v2"}


# ── Income ─────────────────────────────────────────────────────────────────
# Measured 2026-11-23 on income.base.vn: see `finance.py`.

def _income_streams() -> dict:
    from app.connectors.base_vn.finance import INCOME
    return compile_manifest(INCOME)["definitions"]["streams"]


def test_income_pages_from_one() -> None:
    """No page, `page=0` and `page=1` all answer the first page; starting at 0
    read it twice on every sync."""
    for name in ("income", "inflow", "income_item_line", "income_payment",
                 "inflow_payment", "income_estimate", "inflow_item_line"):
        strategy = _income_streams()[name]["retriever"]["paginator"]["pagination_strategy"]
        assert strategy["start_from_page"] == 1, name
        assert strategy["inject_on_first_request"] is False, name


@pytest.mark.parametrize("name", ["income_item_line", "inflow_item_line", "income_payment",
                                  "inflow_payment", "income_estimate"])
def test_income_sibling_arrays_stop_on_an_empty_page(name: str) -> None:
    """500 incomes came with 315 payments: a declared page size ended the
    sibling streams after page one. They declare none and send `limit` as a
    plain body field."""
    retriever = _income_streams()[name]["retriever"]
    assert "page_size" not in retriever["paginator"]["pagination_strategy"]
    assert "page_size_option" not in retriever["paginator"]
    assert retriever["requester"]["request_body_data"]["limit"] == "500"


def test_income_documents_page_by_their_size() -> None:
    for name in ("income", "inflow"):
        paginator = _income_streams()[name]["retriever"]["paginator"]
        assert paginator["pagination_strategy"]["page_size"] == 500
        assert paginator["page_size_option"]["field_name"] == "limit"


@pytest.mark.parametrize("name", ["income_customer", "inflow_customer"])
def test_income_customers_are_one_full_read(name: str) -> None:
    """Every page of every window returned all 7,546 customers; read per page
    and appended, the table reached 62 million rows."""
    stream = _income_streams()[name]
    retriever = stream["retriever"]
    assert "incremental_sync" not in stream
    assert retriever["paginator"] == {"type": "NoPagination"}
    body = retriever["requester"]["request_body_data"]
    assert body["limit"] == "1"
    assert body["updated_from"] == body["updated_to"]


@pytest.mark.parametrize("name", ["inflow_code", "inflow_code_group", "revenue_unit", "revenue_center"])
def test_income_reference_data_is_full_refresh(name: str) -> None:
    """These endpoints ignore the time filter."""
    stream = _income_streams()[name]
    assert "incremental_sync" not in stream
    assert stream["retriever"]["paginator"] == {"type": "NoPagination"}


def test_income_payments_cursor_on_since() -> None:
    """Payments carry `since` and no `last_update`."""
    for name in ("income_payment", "inflow_payment"):
        assert _income_streams()[name]["incremental_sync"]["cursor_field"] == "since"


def test_income_sends_the_v2_token() -> None:
    body = _income_streams()["income"]["retriever"]["requester"]["request_body_data"]
    assert "access_token_v2" in body and "access_token" not in body
