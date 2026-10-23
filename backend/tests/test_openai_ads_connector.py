"""OpenAI Advertising source: the definition as data, then the real runner.

The first half needs nothing but Python: spec, catalogue row, secrets, the
compiled requests. The second half runs the compiled manifest on the pinned
`source-declarative-manifest` image against a local mock of the Ads API
(`_openai_ads_runner.py`) and opts in with RUN_CONNECTOR_RUNNER_TESTS=1, like
the transform integration suite does. No test can reach the real API.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import jsonschema
import pytest

from app.connectors import catalogue_entries
from app.connectors.openai_ads import CONNECTOR_KEY, compile_manifest, connection_specification
from app.connectors.openai_ads._manifest import (
    INSIGHTS_STREAMS, LIST_PAGE_SIZE, METRICS, insights_fields,
)
from app.services.catalog import SECRET_MASK, configured_secret_fields, secret_paths, split_configuration

from tests import _openai_ads_runner as R

ENTITY = ["ad_account", "campaigns", "ad_groups", "ads"]
INSIGHTS = [s.name for s in INSIGHTS_STREAMS]


# ── definition ─────────────────────────────────────────────────────────────

def _entry() -> dict:
    return next(e for e in catalogue_entries() if e["connector_key"] == CONNECTOR_KEY)


def test_catalogue_row() -> None:
    entry = _entry()
    assert entry["display_name"] == "OpenAI Advertising"
    assert entry["category"] == "OpenAI"
    assert entry["supports_incremental"] is True
    assert entry["description_vi"]
    assert entry["stream_count"] == 8


def test_config_valid_and_invalid() -> None:
    spec = connection_specification()
    jsonschema.validate({"api_key": "k"}, spec)
    jsonschema.validate({"api_key": "k", "start_date": "2025-01-31", "lookback_days": 3}, spec)
    jsonschema.validate({"api_key": "k", "start_date": ""}, spec)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"start_date": "2025-01-01"}, spec)
    for bad in ("2025/01/01", "01-02-2025", "2025-13-01", "2025-01-32", "yesterday"):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"api_key": "k", "start_date": bad}, spec)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"api_key": "k", "lookback_days": 31}, spec)


def test_api_key_is_the_only_secret_and_is_masked() -> None:
    spec = connection_specification()
    assert secret_paths(spec) == ["api_key"]
    public, secrets = split_configuration(spec, {"api_key": R.FAKE_KEY, "start_date": "2025-01-01"})
    assert R.FAKE_KEY not in json.dumps(public)
    assert R.FAKE_KEY in json.dumps(secrets)
    masked = configured_secret_fields(spec, secrets)
    assert R.FAKE_KEY not in json.dumps(masked)
    assert SECRET_MASK in json.dumps(masked)


def test_manifest_only_reads() -> None:
    """Every request is a GET to one of five read endpoints."""
    allowed = {"ad_account", "campaigns", "ad_groups", "ads", "ad_account/insights"}
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "HttpRequester":
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(compile_manifest())
    assert found
    for requester in found:
        assert requester["http_method"] == "GET"
        assert requester["path"] in allowed


def test_insights_request_fields_use_canonical_names() -> None:
    by_name = {s.name: s for s in INSIGHTS_STREAMS}
    ad = insights_fields(by_name["ad_insights_daily"])
    assert {"campaign.id", "ad.id", "ad.name"} <= set(ad)
    assert [f"ad.{m}" for m in METRICS] == [f for f in ad if f.split(".")[1] in METRICS]
    account = insights_fields(by_name["account_insights_daily"])
    assert "ad_account.id" in account and "ad_account.spend" in account


def test_insights_request_only_documented_fields() -> None:
    """Each level asks for its own id, name, metrics and the metadata fields;
    the only ancestor is `campaign.id` on ad rows, the reference's example."""
    documented_ancestors = {"ad": {"campaign.id"}}
    for stream in INSIGHTS_STREAMS:
        own = {f"{stream.level}.id", f"{stream.level}.name"}
        own |= {f"{stream.level}.{m}" for m in METRICS}
        own |= {"metadata.readable_time", "metadata.timezone"}
        extra = set(insights_fields(stream)) - own
        assert extra == documented_ancestors.get(stream.level, set()), stream.name


def test_page_size_settings_cannot_change_limit() -> None:
    """The product's page-size rewrite has nothing to rewrite here."""
    from app.adapters.airbyte_protocol.protocol import with_page_size
    manifest = compile_manifest()
    assert with_page_size(manifest, 5000) == manifest
    streams = manifest["definitions"]["streams"]
    assert streams["campaigns"]["retriever"]["requester"]["request_parameters"]["limit"] == "500"
    assert streams["ad_insights_daily"]["retriever"]["requester"]["request_parameters"]["limit"] == "1000"


def test_insights_cursor_is_fixed_to_the_report_date() -> None:
    for name in INSIGHTS:
        cursor = compile_manifest()["definitions"]["streams"][name]["incremental_sync"]
        assert cursor["cursor_field"] == "readable_time"
        assert not cursor.get("allow_catalog_defined_cursor_field")
        assert cursor["cursor_datetime_formats"] == ["%Y-%m-%d"]


def test_insights_primary_key_is_entity_and_day() -> None:
    streams = compile_manifest()["definitions"]["streams"]
    assert streams["account_insights_daily"]["primary_key"] == ["ad_account_id", "readable_time"]
    assert streams["campaign_insights_daily"]["primary_key"] == ["campaign_id", "readable_time"]
    assert streams["ad_group_insights_daily"]["primary_key"] == ["ad_group_id", "readable_time"]
    assert streams["ad_insights_daily"]["primary_key"] == ["ad_id", "readable_time"]


def test_error_messages_never_interpolate_the_request() -> None:
    handler = compile_manifest()["definitions"]["streams"]["campaigns"]["retriever"]["requester"]["error_handler"]
    for rule in handler["response_filters"]:
        assert "config" not in rule.get("error_message", "")
    assert handler["max_retries"] == 5


# ── mock Ads API ───────────────────────────────────────────────────────────

CAMPAIGNS = ["cmpn_1", "cmpn_2", "cmpn_3"]
AD_GROUPS = {"cmpn_1": ["adg_1", "adg_2", "adg_3"], "cmpn_2": ["adg_4"], "cmpn_3": []}
ADS = {"adg_1": ["ad_1", "ad_2", "ad_3"], "adg_2": [], "adg_3": ["ad_4"], "adg_4": ["ad_5"]}
ACCOUNT = {
    "id": "acct_1", "name": "Test account", "url": "https://ads.example/acct_1",
    "preview_url": "https://ads.example/p", "timezone": "America/Los_Angeles",
    "currency_code": "USD", "status": "active", "review": {"status": "approved"},
    "legal_name": None, "brand_name": None, "something_new": {"nested": [1, 2]},
}
#: The mock pages smaller than the client asks, so multi-page is exercised.
MOCK_PAGE = 2
INSIGHTS_MOCK_PAGE = 7


def _page(items: list[dict], query: dict) -> tuple[int, dict, dict]:
    limit = int(query.get("limit", ["20"])[0])
    after = query.get("after", [None])[0]
    ids = [i.get("id") for i in items]
    start = ids.index(after) + 1 if after else 0
    chunk = items[start:start + min(limit, MOCK_PAGE if items and "start_time" not in items[0]
                                    else INSIGHTS_MOCK_PAGE)]
    return 200, {
        "object": "list", "data": chunk,
        "first_id": chunk[0].get("id") if chunk else None,
        "last_id": chunk[-1].get("id") if chunk else None,
        "has_more": start + len(chunk) < len(items),
    }, {}


def _entity(id_: str, **extra) -> dict:
    return {"id": id_, "name": f"name {id_}", "status": "active", "created_at": 1767225600,
            "updated_at": 1767312000, "serving_issues": [], **extra}


def _local_today(tz: str) -> date:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(tz)).date()


class AdsApi:
    """The published contract, as plain Python."""

    def __init__(self, tz: str = "America/Los_Angeles", empty_days: set[str] = frozenset(),
                 fail_window_since: str | None = None,
                 shape_row: "Callable[[dict], dict] | None" = None) -> None:
        self.tz = tz
        self.empty_days = empty_days
        self.fail_window_since = fail_window_since
        #: Rewrites each Insights row, to serve rows the contract allows but
        #: the happy path does not show (nullable ids, missing dates).
        self.shape_row = shape_row or (lambda row: row)

    def __call__(self, path: str, query: dict) -> tuple[int, dict, dict]:
        if path == "/v1/ad_account":
            return 200, {**ACCOUNT, "timezone": self.tz}, {}
        if path == "/v1/campaigns":
            return _page([_entity(c, budget={"daily_spend_limit_micros": 1}, targeting=None)
                          for c in CAMPAIGNS], query)
        if path == "/v1/ad_groups":
            parent = query.get("campaign_id", [None])[0]
            groups = AD_GROUPS[parent] if parent else [g for gs in AD_GROUPS.values() for g in gs]
            return _page([_entity(g, bidding_config={}) for g in groups], query)
        if path == "/v1/ads":
            parent = query.get("ad_group_id", [None])[0]
            ads = ADS[parent] if parent else [a for ad in ADS.values() for a in ad]
            return _page([_entity(a, creative={"type": "x", "title": "t", "body": "b",
                                               "target_url": "https://e.x"},
                                  review_status="approved", review={}) for a in ads], query)
        if path == "/v1/ad_account/insights":
            return self.insights(query)
        return 404, {"error": {"message": "not found"}}, {}

    def insights(self, query: dict) -> tuple[int, dict, dict]:
        ranges = query.get("time_ranges[]", [])
        if len(ranges) != 1:
            return 400, {"error": {"message": "exactly one time range"}}, {}
        window = json.loads(ranges[0])
        if window.get("type") != "date_range":
            return 400, {"error": {"message": "bad type"}}, {}
        since = date.fromisoformat(window["since"])
        until = date.fromisoformat(window["until"])
        if until > _local_today(self.tz) or since > until:
            return 400, {"error": {"message": "time range in the future"}}, {}
        if since < _local_today(self.tz) - timedelta(days=5 * 365):
            return 400, {"error": {"message": "older than five years"}}, {}
        if self.fail_window_since == window["since"]:
            return 400, {"error": {"message": "induced failure"}}, {}
        level = query["aggregation_level"][0]
        entities = {"ad_account": ["acct_1"], "campaign": CAMPAIGNS,
                    "ad_group": [g for gs in AD_GROUPS.values() for g in gs],
                    "ad": [a for ad in ADS.values() for a in ad]}[level]
        rows = []
        day = since
        while day <= until:
            if day.isoformat() not in self.empty_days:
                start = int(datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(self.tz)).timestamp())
                for entity in entities:
                    row = {"id": f"start={start}:end={start + 86400}:entity_id={entity}",
                           "start_time": start, "end_time": start + 86400,
                           "readable_time": day.isoformat(), "timezone": self.tz,
                           f"{level}_id": entity, f"{level}_name": f"name {entity}",
                           "impressions": 100, "clicks": 3, "spend": 1.25, "ctr": 0.03,
                           "cpc": 0.4167, "cpm": 12.5}
                    rows.append(self.shape_row(row))
            day += timedelta(days=1)
        return _page(rows, query)


runner = pytest.mark.skipif(not R.runner_available(),
                            reason="set RUN_CONNECTOR_RUNNER_TESTS=1 with Docker and the runner image")


def _catalog(port: int, names: list[str]) -> dict:
    discovered = R.run("discover", port).of("CATALOG")[0]["catalog"]["streams"]
    return R.configured_catalog(discovered, names)


def _windows(mock: R.MockAds, level: str) -> list[tuple[str, str]]:
    out = []
    for seen in mock.requests_to("/v1/ad_account/insights"):
        if seen.query["aggregation_level"][0] == level and "after" not in seen.query:
            window = json.loads(seen.query["time_ranges[]"][0])
            out.append((window["since"], window["until"]))
    return out


UTC_YESTERDAY = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


def _assert_contiguous(windows: list[tuple[str, str]], first: str, last: str) -> None:
    assert windows[0][0] == first and windows[-1][1] == last
    for (_, until), (since, _) in zip(windows, windows[1:]):
        assert date.fromisoformat(since) == date.fromisoformat(until) + timedelta(days=1)


def _no_key_leaked(result: R.Result) -> None:
    assert R.FAKE_KEY not in result.text()


# ── check ──────────────────────────────────────────────────────────────────

@runner
def test_check_success_calls_ad_account() -> None:
    with R.MockAds(AdsApi()) as mock:
        result = R.run("check", mock.port)
    assert result.of("CONNECTION_STATUS")[0]["connectionStatus"]["status"] == "SUCCEEDED"
    assert [s.path for s in mock.seen] == ["/v1/ad_account"]
    assert mock.seen[0].auth == f"Bearer {R.FAKE_KEY}"
    _no_key_leaked(result)


@runner
@pytest.mark.parametrize("status,phrase", [(401, "rejected the API key"),
                                           (403, "refused access"), (404, "404")])
def test_check_permanent_failures_are_not_retried(status, phrase) -> None:
    with R.MockAds(lambda p, q: (status, {"error": {"message": "no"}}, {})) as mock:
        result = R.run("check", mock.port)
    connection = result.of("CONNECTION_STATUS")[0]["connectionStatus"]
    assert connection["status"] == "FAILED"
    assert phrase in connection["message"]
    assert len(mock.seen) == 1
    _no_key_leaked(result)


@runner
@pytest.mark.parametrize("status", [429, 503])
def test_check_transient_failures_retry_then_succeed(status) -> None:
    calls = []

    def route(path, query):
        calls.append(path)
        if len(calls) == 1:
            return status, {"error": {"message": "busy"}}, {"Retry-After": "1"}
        return AdsApi()(path, query)

    with R.MockAds(route) as mock:
        result = R.run("check", mock.port)
    assert result.of("CONNECTION_STATUS")[0]["connectionStatus"]["status"] == "SUCCEEDED"
    assert len(mock.seen) == 2


@runner
@pytest.mark.parametrize("status", [429, 500])
def test_check_retries_are_bounded(status) -> None:
    with R.MockAds(lambda p, q: (status, {}, {"Retry-After": "1"})) as mock:
        result = R.run("check", mock.port)
    assert result.of("CONNECTION_STATUS")[0]["connectionStatus"]["status"] == "FAILED"
    assert len(mock.seen) == 6  # the request and five retries
    _no_key_leaked(result)


@runner
def test_check_network_failure_fails() -> None:
    # A name that cannot resolve (`.invalid` is reserved for exactly this):
    # the failure is immediate on every attempt, so only the bounded retries
    # decide how long the check takes.
    result = R.run("check", 0, base_url="http://openai-ads-unreachable.invalid/v1/",
                   timeout=600)
    assert result.of("CONNECTION_STATUS")[0]["connectionStatus"]["status"] == "FAILED"
    _no_key_leaked(result)


# ── discover ───────────────────────────────────────────────────────────────

@runner
def test_discover_lists_every_stream() -> None:
    with R.MockAds(AdsApi()) as mock:
        streams = R.run("discover", mock.port).of("CATALOG")[0]["catalog"]["streams"]
    by_name = {s["name"]: s for s in streams}
    assert list(by_name) == ENTITY + INSIGHTS
    for name in ENTITY:
        assert by_name[name]["supported_sync_modes"] == ["full_refresh"]
        assert by_name[name]["source_defined_primary_key"] == [["id"]]
    for name in INSIGHTS:
        assert "incremental" in by_name[name]["supported_sync_modes"]
        # Fixed by the source: the windows are cut in report dates.
        assert by_name[name]["source_defined_cursor"] is True
        assert by_name[name]["default_cursor_field"] == ["readable_time"]


# ── entities, relationships, pagination ────────────────────────────────────

@runner
def test_entities_relationships_and_pages() -> None:
    with R.MockAds(AdsApi()) as mock:
        catalog = _catalog(mock.port, ENTITY)
        result = R.run("read", mock.port, catalog=catalog)
    assert result.returncode == 0, result.errors()

    account = result.records("ad_account")
    assert [a["id"] for a in account] == ["acct_1"]
    assert account[0]["something_new"] == {"nested": [1, 2]}  # unknown fields kept

    assert [c["id"] for c in result.records("campaigns")] == CAMPAIGNS
    groups = {g["id"]: g["campaign_id"] for g in result.records("ad_groups")}
    assert groups == {g: c for c, gs in AD_GROUPS.items() for g in gs}
    ads = {a["id"]: (a["ad_group_id"], a["campaign_id"]) for a in result.records("ads")}
    expected = {}
    for campaign, gs in AD_GROUPS.items():
        for group in gs:
            for ad in ADS[group]:
                expected[ad] = (group, campaign)
    assert ads == expected

    # Paged: three campaigns at two per page is two requests, the second after cursor.
    campaign_calls = [s for s in mock.requests_to("/v1/campaigns")
                      if s.query.get("after") == ["cmpn_2"]]
    assert campaign_calls
    for seen in mock.seen:
        assert seen.method == "GET"
        if seen.path != "/v1/ad_account":
            assert seen.query["limit"] == [str(LIST_PAGE_SIZE)]
    _no_key_leaked(result)


@runner
def test_failed_parent_fails_the_sync() -> None:
    api = AdsApi()

    def route(path, query):
        if path == "/v1/ad_groups" and query.get("campaign_id") == ["cmpn_2"]:
            return 404, {"error": {"message": "gone"}}, {}
        return api(path, query)

    with R.MockAds(route) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["ad_groups"]))
    assert result.returncode != 0 or result.errors()
    assert any("404" in e for e in result.errors())


def _list_route(pages):
    """Serve `/v1/campaigns` from a scripted list of pages."""
    def route(path, query):
        if path != "/v1/campaigns":
            return AdsApi()(path, query)
        index = len([1 for _ in route.calls])
        route.calls.append(query)
        return 200, pages[min(index, len(pages) - 1)], {}
    route.calls = []
    return route


def _list_page(ids, has_more, last_id="__last__"):
    data = [_entity(i) for i in ids]
    return {"object": "list", "data": data, "first_id": ids[0] if ids else None,
            "last_id": (ids[-1] if ids else None) if last_id == "__last__" else last_id,
            "has_more": has_more}


@runner
@pytest.mark.parametrize("pages,expected", [
    ([_list_page(["c1"], False)], ["c1"]),
    ([_list_page(["c1", "c2"], True), _list_page(["c3"], True), _list_page(["c4"], False)],
     ["c1", "c2", "c3", "c4"]),
    ([_list_page([], False)], []),
], ids=["one-page", "three-pages", "empty"])
def test_pagination_completes(pages, expected) -> None:
    route = _list_route(pages)
    with R.MockAds(route) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["campaigns"]))
    assert result.returncode == 0, result.errors()
    assert [c["id"] for c in result.records("campaigns")] == expected
    afters = [q.get("after", [None])[0] for q in route.calls]
    assert afters == [None] + [p["last_id"] for p in pages[:-1]]


def test_every_paginated_retriever_has_a_loop_ceiling() -> None:
    from app.connectors.openai_ads._manifest import (
        INSIGHTS_RECORD_CEILING, LIST_RECORD_CEILING,
    )
    streams = compile_manifest()["definitions"]["streams"]
    for name, stream in streams.items():
        retriever = stream["retriever"]
        if retriever["paginator"]["type"] == "NoPagination":
            continue
        limit = retriever["pagination_reset"]["limits"]["number_of_records"]
        assert retriever["pagination_reset"]["action"] == "RESET"
        assert limit == (INSIGHTS_RECORD_CEILING if name in INSIGHTS else LIST_RECORD_CEILING)


@runner
@pytest.mark.parametrize("pages", [
    # The API repeats the page it was asked to move past.
    [_list_page(["c1", "c2"], True), _list_page(["c1", "c2"], True)],
    # The cursor comes back unchanged on a page that only holds it.
    [_list_page(["c1", "c2"], True), _list_page(["c2"], True)],
], ids=["repeated-page", "repeated-last-id"])
def test_pagination_loop_fails_bounded(pages) -> None:
    route = _list_route(pages)
    with R.MockAds(route) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["campaigns"]),
                       ceiling=50, timeout=120)
    assert result.returncode != 0 or result.errors()
    assert any("attempts with the same slice" in e or "same slice" in e
               for e in result.errors() + [result.stderr]), result.errors()
    # Bounded: the ceiling twice over at most, never an endless stream.
    assert len(result.records("campaigns")) <= 2 * 50 + len(pages[0]["data"])


@runner
@pytest.mark.parametrize("pages,phrase", [
    ([_list_page(["c1"], True, last_id=None)], "inconsistent page"),
    ([_list_page(["c1"], True), _list_page([], True)], "inconsistent page"),
    ([{"object": "list", "data": [_entity("c1")], "first_id": "c1", "last_id": "c1"}],
     "inconsistent page"),
], ids=["missing-last-id", "more-but-empty", "missing-has-more"])
def test_pagination_inconsistency_fails_safely(pages, phrase) -> None:
    route = _list_route(pages)
    with R.MockAds(route) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["campaigns"]))
    assert result.returncode != 0 or result.errors()
    assert any(phrase in e for e in result.errors()), result.errors()
    assert len(route.calls) <= len(pages) + 1  # bounded, no loop


# ── insights ───────────────────────────────────────────────────────────────

@runner
def test_insights_request_and_records() -> None:
    start = (datetime.now(timezone.utc).date() - timedelta(days=45)).isoformat()
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, INSIGHTS))
    assert result.returncode == 0, result.errors()

    sample = mock.requests_to("/v1/ad_account/insights")[0]
    assert sample.query["time_granularity"] == ["daily"]
    window = json.loads(sample.query["time_ranges[]"][0])
    assert set(window) == {"type", "since", "until"} and window["type"] == "date_range"
    level = sample.query["aggregation_level"][0]
    assert sample.query["fields[]"] == insights_fields(
        next(s for s in INSIGHTS_STREAMS if s.level == level))

    for stream in INSIGHTS_STREAMS:
        windows = _windows(mock, stream.level)
        _assert_contiguous(windows, start, UTC_YESTERDAY)
        assert len(windows) == 2  # 45 days in 30-day windows
        rows = result.records(stream.name)
        days = (date.fromisoformat(UTC_YESTERDAY) - date.fromisoformat(start)).days + 1
        assert len({(r[stream.entity_id], r["readable_time"]) for r in rows}) == len(rows)
        assert len(rows) % days == 0 and rows
        for row in rows:
            assert row[stream.entity_id] and row["readable_time"]
            assert row["spend"] == 1.25 and row["ctr"] == 0.03  # passed through untouched


@runner
@pytest.mark.parametrize("tz", ["Pacific/Pago_Pago", "Pacific/Kiritimati", "UTC"])
def test_insights_never_ask_for_the_future(tz) -> None:
    start = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
    with R.MockAds(AdsApi(tz=tz)) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, ["campaign_insights_daily"]))
    assert result.returncode == 0, result.errors()
    assert _windows(mock, "campaign")[-1][1] == UTC_YESTERDAY


@runner
def test_start_date_clamped_to_five_years() -> None:
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, config={"start_date": "2015-01-01"},
                       catalog=_catalog(mock.port, ["account_insights_daily"]))
    assert result.returncode == 0, result.errors()
    first = date.fromisoformat(_windows(mock, "ad_account")[0][0])
    assert first > datetime.now(timezone.utc).date() - timedelta(days=5 * 365)


@runner
def test_start_date_in_the_future_reads_nothing() -> None:
    start = (datetime.now(timezone.utc).date() + timedelta(days=5)).isoformat()
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, ["account_insights_daily"]))
    assert result.returncode == 0, result.errors()
    assert not mock.requests_to("/v1/ad_account/insights")
    assert not result.records("account_insights_daily")


# ── incremental ────────────────────────────────────────────────────────────

def _state(stream: str, value: str) -> list[dict]:
    return [{"type": "STREAM", "stream": {"stream_descriptor": {"name": stream},
                                          "stream_state": {"readable_time": value}}}]


def _final_value(result: R.Result, stream: str) -> str:
    return result.states(stream)[-1]["stream"]["stream_state"]["readable_time"]


@runner
def test_incremental_initial_then_resume_with_lookback() -> None:
    today = datetime.now(timezone.utc).date()
    start = (today - timedelta(days=40)).isoformat()
    name = "campaign_insights_daily"
    with R.MockAds(AdsApi()) as mock:
        catalog = _catalog(mock.port, [name])
        first = R.run("read", mock.port, config={"start_date": start, "lookback_days": 3},
                      catalog=catalog)
    assert first.returncode == 0, first.errors()
    assert _final_value(first, name) == UTC_YESTERDAY

    # Second run: state says the last day read; three days are read again and
    # nothing older is requested.
    with R.MockAds(AdsApi()) as mock:
        second = R.run("read", mock.port, config={"start_date": start, "lookback_days": 3},
                       catalog=catalog, state=_state(name, _final_value(first, name)))
        windows = _windows(mock, "campaign")
    expected_start = (date.fromisoformat(UTC_YESTERDAY) - timedelta(days=3)).isoformat()
    assert windows == [(expected_start, UTC_YESTERDAY)]
    assert {r["readable_time"] for r in second.records(name)} == {
        (date.fromisoformat(expected_start) + timedelta(days=i)).isoformat() for i in range(4)}


@runner
def test_incremental_resumes_from_a_saved_date() -> None:
    """State at 2026-10-10 with a 7-day lookback reads from 2026-10-03, no earlier."""
    name = "ad_insights_daily"
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, config={"start_date": "2026-09-01"},
                       catalog=_catalog(mock.port, [name]), state=_state(name, "2026-10-10"))
        windows = _windows(mock, "ad")
    assert result.returncode == 0, result.errors()
    assert windows[0][0] == "2026-10-03"
    _assert_contiguous(windows, "2026-10-03", UTC_YESTERDAY)
    assert min(r["readable_time"] for r in result.records(name)) == "2026-10-03"


@runner
def test_interrupted_sync_keeps_only_completed_windows() -> None:
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=75)
    second_window = (start + timedelta(days=30)).isoformat()
    name = "account_insights_daily"
    with R.MockAds(AdsApi(fail_window_since=second_window)) as mock:
        catalog = _catalog(mock.port, [name])
        broken = R.run("read", mock.port, config={"start_date": start.isoformat(),
                                                   "lookback_days": 2}, catalog=catalog)
    assert broken.errors()
    saved = _final_value(broken, name)
    # Never past what was read: the first window's last day at most.
    assert saved <= (start + timedelta(days=29)).isoformat()

    with R.MockAds(AdsApi()) as mock:
        resumed = R.run("read", mock.port, config={"start_date": start.isoformat(),
                                                    "lookback_days": 2},
                        catalog=catalog, state=_state(name, saved))
        windows = _windows(mock, "ad_account")
    assert resumed.returncode == 0, resumed.errors()
    restart = (date.fromisoformat(saved) - timedelta(days=2)).isoformat()
    _assert_contiguous(windows, restart, UTC_YESTERDAY)
    days = {r["readable_time"] for r in broken.records(name) + resumed.records(name)}
    assert days == {(start + timedelta(days=i)).isoformat()
                    for i in range((date.fromisoformat(UTC_YESTERDAY) - start).days + 1)}


@runner
def test_empty_days_and_windows() -> None:
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=10)
    empty = {(start + timedelta(days=i)).isoformat() for i in range(11)}
    name = "campaign_insights_daily"
    with R.MockAds(AdsApi(empty_days=empty)) as mock:
        result = R.run("read", mock.port, config={"start_date": start.isoformat()},
                       catalog=_catalog(mock.port, [name]))
    assert result.returncode == 0, result.errors()
    assert result.records(name) == []


# ── C.1: keys, boundaries, loop ceiling ────────────────────────────────────

def _without(*keys):
    def shape(row):
        return {k: v for k, v in row.items() if k not in keys}
    return shape


@runner
@pytest.mark.parametrize("shape", [
    _without("ad_account_id"),
    lambda row: {**row, "ad_account_id": None},
], ids=["missing", "null"])
def test_account_key_recovered_from_row_id(shape) -> None:
    start = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
    name = "account_insights_daily"
    with R.MockAds(AdsApi(shape_row=shape)) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, [name]))
    assert result.returncode == 0, result.errors()
    rows = result.records(name)
    assert rows and all(r["ad_account_id"] == "acct_1" and r["readable_time"] for r in rows)


@runner
@pytest.mark.parametrize("shape,phrase", [
    (_without("ad_account_id", "id"), "no ad_account_id"),
    (lambda row: {**row, "ad_account_id": None, "id": "opaque"}, "no ad_account_id"),
    (_without("readable_time"), "no readable_time"),
], ids=["no-id-at-all", "id-without-entity", "no-date"])
def test_row_without_a_key_fails_instead_of_landing(shape, phrase) -> None:
    start = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
    name = "account_insights_daily"
    with R.MockAds(AdsApi(shape_row=shape)) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, [name]), timeout=120)
    assert result.returncode != 0 or result.errors()
    assert any(phrase in e for e in result.errors() + [result.stderr]), result.errors()
    assert not result.records(name)


@runner
def test_old_state_is_clamped_to_five_years() -> None:
    name = "campaign_insights_daily"
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, [name]),
                       state=_state(name, "2019-01-01"))
        first = date.fromisoformat(_windows(mock, "campaign")[0][0])
    assert result.returncode == 0, result.errors()
    assert first >= datetime.now(timezone.utc).date() - timedelta(days=1824)


@runner
def test_default_start_is_two_years_back() -> None:
    with R.MockAds(AdsApi()) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["account_insights_daily"]))
        windows = _windows(mock, "ad_account")
    assert result.returncode == 0, result.errors()
    expected = (datetime.now(timezone.utc).date() - timedelta(days=730)).isoformat()
    _assert_contiguous(windows, expected, UTC_YESTERDAY)


@runner
def test_loop_on_an_uncached_stream_is_bounded() -> None:
    """Insights are no stream's parent, so the runner does not cache them: a
    stuck cursor reaches the API. The ceiling bounds how often."""
    start = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
    calls = []

    def route(path, query):
        if path != "/v1/ad_account/insights":
            return AdsApi()(path, query)
        calls.append(query)
        row = {"id": "start=1:end=2:entity_id=acct_1", "start_time": 1, "end_time": 2,
               "readable_time": start, "ad_account_id": "acct_1", "impressions": 1}
        return 200, {"object": "list", "data": [row], "first_id": row["id"],
                     "last_id": row["id"], "has_more": True}, {}

    with R.MockAds(route) as mock:
        result = R.run("read", mock.port, config={"start_date": start},
                       catalog=_catalog(mock.port, ["account_insights_daily"]),
                       ceiling=20, timeout=180)
    assert result.errors()
    # One row per page: at most twice the ceiling in requests, then failure.
    assert 2 <= len(calls) <= 2 * 20 + 1, len(calls)


@runner
def test_a_real_slice_over_the_ceiling_fails_not_truncates() -> None:
    """Five campaigns, each distinct, on a ceiling of three: the sync fails."""
    pages = [_list_page(["c1", "c2"], True), _list_page(["c3", "c4"], True),
             _list_page(["c5"], False)]
    route = _list_route(pages)

    def stateless(path, query):
        if path != "/v1/campaigns":
            return AdsApi()(path, query)
        after = query.get("after", [None])[0]
        index = {None: 0, "c2": 1, "c4": 2}[after]
        return 200, pages[index], {}

    with R.MockAds(stateless) as mock:
        result = R.run("read", mock.port, catalog=_catalog(mock.port, ["campaigns"]),
                       ceiling=3, timeout=120)
    assert result.returncode != 0 or result.errors()
    assert any("same slice" in e for e in result.errors() + [result.stderr])
