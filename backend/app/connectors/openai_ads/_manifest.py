"""Compile the OpenAI Advertising source to a declarative manifest.

Read-only by construction: every stream is a GET, and the only paths in this
module are the four list endpoints and account-scoped Insights. Nothing here
can create, edit, pause or archive anything in an ad account.

The contract below is taken from the official OpenAPI document
(https://developers.openai.com/ads/openapi.json) and the Insights reference,
not from how other ad networks behave:

* **Lists** (`/campaigns`, `/ad_groups`, `/ads`) answer
  `{object, data, first_id, last_id, has_more}`; the next page is
  `after=<last_id>` and `limit` is 1..500 with no documented default, so it
  is always sent.
* **Parents are not on the children.** An ad group carries no `campaign_id`
  and an ad no `ad_group_id`. The lists take those as optional filters, so
  the relationship is recovered by listing children once per parent and
  stamping the parent id onto each record.
* **Insights** come from one endpoint, `GET /ad_account/insights`, with
  `aggregation_level` choosing the row entity -- one request stream per level
  instead of one per campaign, ad group or ad. `time_ranges[]` takes one
  JSON-encoded `date_range` whose `since`/`until` are account-local dates with
  `until` inclusive, so the account's timezone is applied by OpenAI and the
  user never enters one. `fields[]` uses canonical names
  (`campaign.impressions`); rows come back with flat keys (`impressions`,
  `campaign_id`, `readable_time`). Pages are `limit` 1..2000, `after=last_id`.
* **Rate limits** are 600 requests/minute per endpoint and 1,200 overall, per
  ad account and IP. No `Retry-After` is documented; it is honoured if sent.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

MANIFEST_VERSION = "6.0.0"

API_BASE = "https://api.ads.openai.com/v1/"

#: Documented maxima: lists 500, Insights 2000. Insights asks for half its
#: maximum so one ad-level page of a busy account stays a modest response.
LIST_PAGE_SIZE = 500
INSIGHTS_PAGE_SIZE = 1000

#: Report windows. 30 days per request, daily rows inside it.
WINDOW = "P30D"

#: When no start date is configured. Days rather than calendar years so the
#: arithmetic has no leap-year edge; the bound is recomputed each run, which is
#: harmless because after the first sync the saved state, not this, decides
#: where reading starts.
DEFAULT_HISTORY_DAYS = 730

#: OpenAI refuses ranges older than five years. 1,824 days back from UTC today
#: stays inside that in every timezone (five years is at least 1,826 days, and
#: an account-local date is at most one day behind UTC's).
MAX_HISTORY_DAYS = 1824

DEFAULT_LOOKBACK_DAYS = 7

#: Well under the documented 1,200/minute so a sync never meets the limit.
RATE_LIMIT = (300, "PT1M")

DATE = "%Y-%m-%d"

#: Fixed by the source; see `_insights_cursor` for why no other column fits.
INSIGHTS_CURSOR = "readable_time"


# ── schemas ────────────────────────────────────────────────────────────────

def _nullable(*kinds: str) -> dict[str, Any]:
    return {"type": ["null", *kinds]}


def _object() -> dict[str, Any]:
    return {"type": ["null", "object"], "additionalProperties": True}


def _array() -> dict[str, Any]:
    return {"type": ["null", "array"], "items": {}}


def _schema(properties: dict[str, Any]) -> dict[str, Any]:
    """Typed where the contract says so, open everywhere else.

    OpenAI adds response fields without notice; a closed schema would drop
    them, so unknown keys pass through. Every declared field is nullable --
    the spec marks most of them optional.
    """
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "additionalProperties": True,
        "properties": properties,
    }


_ENTITY_COMMON = {
    "id": _nullable("string"),
    "name": _nullable("string"),
    "status": _nullable("string"),
    "created_at": _nullable("integer"),
    "updated_at": _nullable("integer"),
    "landing_page_configuration": _object(),
    "geographic_targeting_blocked": _nullable("boolean"),
    "advertiser_phone_verification_required": _nullable("boolean"),
    "serving_issues": _array(),
}

AD_ACCOUNT_SCHEMA = _schema({
    "id": _nullable("string"),
    "name": _nullable("string"),
    "legal_name": _nullable("string"),
    "account_name": _nullable("string"),
    "brand_name": _nullable("string"),
    "url": _nullable("string"),
    "preview_url": _nullable("string"),
    "status": _nullable("string"),
    "timezone": _nullable("string"),
    "currency_code": _nullable("string"),
    "review": _object(),
    "account_integrity_review": _object(),
})

CAMPAIGN_SCHEMA = _schema({
    **_ENTITY_COMMON,
    "description": _nullable("string"),
    "mode": _nullable("string"),
    "product_feed_id": _nullable("string"),
    "business_agent_id": _nullable("string"),
    "start_time": _nullable("integer"),
    "end_time": _nullable("integer"),
    "budget": _object(),
    "bidding_type": _nullable("string"),
    "objective": _nullable("string"),
    "billing_event_type": _nullable("string"),
    "conversion_event_setting_ids": _array(),
    "targeting": _object(),
})

AD_GROUP_SCHEMA = _schema({
    **_ENTITY_COMMON,
    "campaign_id": _nullable("string"),
    "description": _nullable("string"),
    "context_hints": _array(),
    "product_set": _object(),
    "bidding_config": _object(),
})

AD_SCHEMA = _schema({
    **_ENTITY_COMMON,
    "campaign_id": _nullable("string"),
    "ad_group_id": _nullable("string"),
    "creative": _object(),
    "review_status": _nullable("string"),
    "review": _object(),
    "appeal": _object(),
})


# ── stream definitions ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class Parent:
    """List this stream once per record of `stream`, filtered by its id."""

    stream: str
    #: Query parameter the child list filters by, and the field stamped on
    #: each child record so the relationship survives into the warehouse.
    field: str
    #: Fields of the parent record carried down as well (the ad's campaign).
    carry: tuple[str, ...] = ()


@dataclass(frozen=True)
class EntityStream:
    name: str
    path: str
    schema: dict[str, Any]
    #: `False` for the single-object `/ad_account`.
    listed: bool = True
    parent: Parent | None = None


@dataclass(frozen=True)
class InsightsStream:
    name: str
    #: `aggregation_level` value, also the prefix of every canonical field.
    level: str
    #: Ids requested on the row, outermost first; the last is the row entity.
    ids: tuple[str, ...]
    #: Name fields requested on the row.
    names: tuple[str, ...]

    @property
    def entity_id(self) -> str:
        return f"{self.ids[-1]}_id"


ENTITY_STREAMS: tuple[EntityStream, ...] = (
    EntityStream("ad_account", "ad_account", AD_ACCOUNT_SCHEMA, listed=False),
    EntityStream("campaigns", "campaigns", CAMPAIGN_SCHEMA),
    EntityStream("ad_groups", "ad_groups", AD_GROUP_SCHEMA,
                 parent=Parent("campaigns", "campaign_id")),
    EntityStream("ads", "ads", AD_SCHEMA,
                 parent=Parent("ad_groups", "ad_group_id", carry=("campaign_id",))),
)

#: Every `fields[]` value is one the Insights reference documents for that
#: row level: `{level}.id`, `{level}.name`, `{level}.{metric}`, and the
#: `metadata.*` fields. One ancestor id is requested, `campaign.id` on ad rows,
#: because the reference's own ad-level example asks for exactly that. The
#: others (`campaign.id` on ad-group rows, `ad_group.id` on ad rows) follow
#: from the hierarchy rule but appear in no example; a refusal would fail the
#: whole sync, so they are not requested. Join through `ad_groups.campaign_id`
#: and `ads.ad_group_id` instead.
INSIGHTS_STREAMS: tuple[InsightsStream, ...] = (
    InsightsStream("account_insights_daily", "ad_account",
                   ids=("ad_account",), names=("ad_account",)),
    InsightsStream("campaign_insights_daily", "campaign",
                   ids=("campaign",), names=("campaign",)),
    InsightsStream("ad_group_insights_daily", "ad_group",
                   ids=("ad_group",), names=("ad_group",)),
    InsightsStream("ad_insights_daily", "ad",
                   ids=("campaign", "ad"), names=("ad",)),
)

#: Phase 1 delivery metrics. Values are passed through as OpenAI returns
#: them -- no currency or percentage conversion.
METRICS = ("impressions", "clicks", "spend", "ctr", "cpc", "cpm")


def insights_fields(stream: InsightsStream) -> list[str]:
    """The canonical `fields[]` values one Insights request asks for."""
    fields = ["metadata.readable_time", "metadata.timezone"]
    fields += [f"{entity}.id" for entity in stream.ids]
    fields += [f"{entity}.name" for entity in stream.names]
    fields += [f"{stream.level}.{metric}" for metric in METRICS]
    return fields


def insights_schema(stream: InsightsStream) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "id": _nullable("string"),
        "start_time": _nullable("integer"),
        "end_time": _nullable("integer"),
        "readable_time": _nullable("string"),
        "timezone": _nullable("string"),
        "data_status": _nullable("string"),
    }
    for entity in stream.ids:
        properties[f"{entity}_id"] = _nullable("string")
    for entity in stream.names:
        properties[f"{entity}_name"] = _nullable("string")
    for metric in METRICS:
        counted = metric in ("impressions", "clicks")
        properties[metric] = _nullable("integer" if counted else "number")
    return _schema(properties)


# ── components ─────────────────────────────────────────────────────────────

def _authenticator() -> dict[str, Any]:
    return {"type": "BearerAuthenticator", "api_token": "{{ config['api_key'] }}"}


def _error_handler() -> dict[str, Any]:
    """Bounded retries for what is transient, an immediate stop for the rest.

    Messages are static text: nothing from the request -- and so nothing of
    the key -- is interpolated into them.
    """
    def fail(codes: list[int], message: str, failure: str = "config_error") -> dict[str, Any]:
        return {"type": "HttpResponseFilter", "action": "FAIL", "failure_type": failure,
                "http_codes": codes, "error_message": message}

    return {
        "type": "DefaultErrorHandler",
        "max_retries": 5,
        "response_filters": [
            fail([401], "OpenAI Ads rejected the API key (401). Check that it is an "
                        "Advertiser API key from Ads Manager -- an OpenAI Platform key "
                        "will not work -- and that it has not been revoked."),
            fail([403], "OpenAI Ads refused access (403). The key may lack permission "
                        "for this ad account, or the Advertiser API is not enabled for it."),
            fail([404], "OpenAI Ads answered 404: the ad account or this part of the "
                        "Advertiser API is not available to this key."),
            fail([400], "OpenAI Ads rejected the request (400). This is not retried; "
                        "the request or date range is not accepted by the API.",
                 "system_error"),
            {"type": "HttpResponseFilter", "action": "RATE_LIMITED", "http_codes": [429],
             "error_message": "OpenAI Ads rate limit reached; retrying after a pause."},
            {"type": "HttpResponseFilter", "action": "RETRY",
             "http_codes": [500, 502, 503, 504],
             "error_message": "OpenAI Ads is temporarily unavailable; retrying."},
            # A list page that says there is more but gives no way to get it
            # would otherwise end the stream quietly, short of its data.
            {"type": "HttpResponseFilter", "action": "FAIL", "failure_type": "system_error",
             "predicate": (
                 "{{ response is mapping and 'data' in response and ("
                 "'has_more' not in response or (response.has_more and ("
                 "not response.last_id or not response.data))) }}"),
             "error_message": (
                 "OpenAI Ads returned an inconsistent page (more pages announced but "
                 "no cursor or no rows). The sync stopped instead of returning "
                 "partial data.")},
        ],
        "backoff_strategies": [
            {"type": "WaitTimeFromHeader", "header": "Retry-After",
             "max_waiting_time_in_seconds": 120},
            {"type": "ExponentialBackoffStrategy", "factor": 2},
        ],
    }


def _paginator() -> dict[str, Any]:
    """`after=last_id`, with `limit` sent as a fixed request parameter.

    Deliberately no `page_size` on the strategy: the product rewrites every
    declared `page_size` from a source's or the deployment's page-size
    setting (`protocol.with_page_size`), and OpenAI refuses `limit` above 500
    on lists and 2,000 on Insights. A fixed parameter is out of its reach.
    Nothing here compares a page's length with `limit`; the end of the data
    is `has_more`, never a short page.
    """
    return {
        "type": "DefaultPaginator",
        "page_token_option": {"type": "RequestOption", "field_name": "after",
                              "inject_into": "request_parameter"},
        "pagination_strategy": {
            "type": "CursorPagination",
            "cursor_value": "{{ response.get('last_id') }}",
            "stop_condition": (
                "{{ not response.get('has_more') or not response.get('last_id') "
                "or not response.get('data') }}"),
        },
    }


#: Most records one request sequence may return before it is treated as a
#: pagination loop: per parent for the lists, per 30-day window for Insights.
#:
#: Why a ceiling rather than a repeat check: runner 7.28.2 has no way to
#: compare a cursor with the previous one -- the stop condition never sees the
#: previous token and the record filter is always handed `next_page_token=None`
#: (`simple_retriever._parse_records`). A cursor that stops moving is also
#: answered from the runner's HTTP cache, so it spins without reaching the API.
#: `PaginationReset` with `RESET` counts records per slice; on the first
#: overflow it restarts the slice, on the second it raises, so a loop ends the
#: sync as a failure after at most twice this many records. A real slice this
#: large fails the same way rather than being cut short.
LIST_RECORD_CEILING = 100_000
INSIGHTS_RECORD_CEILING = 500_000


def _record_selector() -> dict[str, Any]:
    return {
        "type": "RecordSelector",
        "extractor": {"type": "DpathExtractor", "field_path": ["data"]},
    }


def _loop_ceiling(records: int) -> dict[str, Any]:
    return {"type": "PaginationReset", "action": "RESET",
            "limits": {"type": "PaginationResetLimits", "number_of_records": records}}


def _requester(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    requester: dict[str, Any] = {
        "type": "HttpRequester",
        "url_base": API_BASE,
        "path": path,
        "http_method": "GET",
        "authenticator": _authenticator(),
        "error_handler": _error_handler(),
    }
    if params:
        requester["request_parameters"] = params
    return requester


def _entity_stream(stream: EntityStream) -> dict[str, Any]:
    if not stream.listed:
        retriever: dict[str, Any] = {
            "type": "SimpleRetriever",
            "requester": _requester(stream.path),
            "record_selector": {"type": "RecordSelector",
                                "extractor": {"type": "DpathExtractor", "field_path": []}},
            "paginator": {"type": "NoPagination"},
        }
    else:
        retriever = {
            "type": "SimpleRetriever",
            "requester": _requester(stream.path,
                                    {"order": "asc", "limit": str(LIST_PAGE_SIZE)}),
            "record_selector": _record_selector(),
            "paginator": _paginator(),
            "pagination_reset": _loop_ceiling(LIST_RECORD_CEILING),
        }
    compiled: dict[str, Any] = {
        "type": "DeclarativeStream",
        "name": stream.name,
        "primary_key": ["id"],
        "retriever": retriever,
        "schema_loader": {"type": "InlineSchemaLoader", "schema": stream.schema},
    }
    if stream.parent:
        parent = stream.parent
        config: dict[str, Any] = {
            "type": "ParentStreamConfig",
            "stream": {"$ref": f"#/definitions/streams/{parent.stream}"},
            "parent_key": "id",
            "partition_field": parent.field,
            "request_option": {"type": "RequestOption", "field_name": parent.field,
                               "inject_into": "request_parameter"},
        }
        if parent.carry:
            config["extra_fields"] = [[name] for name in parent.carry]
        retriever["partition_router"] = {"type": "SubstreamPartitionRouter",
                                         "parent_stream_configs": [config]}
        added = [{"path": [parent.field],
                  "value": "{{ stream_partition." + parent.field + " }}",
                  "value_type": "string"}]
        added += [{"path": [name],
                   "value": "{{ stream_slice.extra_fields['" + name + "'] }}",
                   "value_type": "string"} for name in parent.carry]
        compiled["transformations"] = [{"type": "AddFields", "fields": added}]
    return compiled


def _fail(sentence: str) -> str:
    """A Jinja expression that raises, carrying `sentence` as the message.

    `duration` on prose raises isodate's ISO8601Error, a ValueError the
    interpolation does not swallow and whose text quotes the input, so the
    run fails with the sentence in its error.
    """
    return "duration('" + sentence.replace("'", "") + "')"


def _insights_key(stream: InsightsStream) -> list[dict[str, Any]]:
    """Make both halves of the dedup key present on every emitted row.

    The spec marks `{level}_id` nullable. The row `id` is documented as
    `start=<unix>:end=<unix>:entity_id=<id>[:sort...]`, so a missing entity id
    is recovered from it. A row with neither, or with no `readable_time`,
    fails the sync instead of landing with a null key -- a null key either
    collapses unrelated rows under dedup or can never be replaced.
    """
    field = stream.entity_id
    entity = (
        "{% set rid = record.get('id') or '' %}"
        "{{ record.get('" + field + "') or "
        "(rid.split('entity_id=')[1].split(':')[0] if 'entity_id=' in rid else '') or "
        + _fail(f"OpenAI Ads returned a {stream.level} insights row with no "
                f"{field} and no entity id in its row id; the sync stopped rather "
                "than write a row without its key") + " }}")
    day = ("{{ record.get('readable_time') or "
           + _fail(f"OpenAI Ads returned a {stream.level} insights row with no "
                   "readable_time; the sync stopped rather than write a row "
                   "without its date") + " }}")
    return [
        {"path": [field], "value": entity, "value_type": "string"},
        {"path": [INSIGHTS_CURSOR], "value": day, "value_type": "string"},
    ]


def _insights_cursor() -> dict[str, Any]:
    """Daily rows read in 30-day windows of account-local dates.

    * Windows are `[since, until]` with `until` inclusive, which is what
      `cursor_granularity: P1D` produces: the next window starts the day
      after the previous one ends, so no date is skipped or read twice.
    * The last window ends at **UTC yesterday**. OpenAI rejects future dates
      and reads them in the account's timezone; UTC yesterday is never in the
      future anywhere, at the cost of the current day arriving one sync late.
    * The cursor is `readable_time`, fixed by the source. It is the only
      column in the unit the windows are cut in -- an account-local date.
      `start_time` is the same day as a UTC instant and reads as the day
      before for any account east of UTC; `end_time` reads as the day after,
      which would skip a day on resume; a metric parsed as epoch seconds
      would put state anywhere. So the choice is not offered. State only
      moves across windows that completed, so an interrupted run resumes
      where the unfinished window began.
    * `lookback_days` re-reads recent days on every run so late revisions to
      a day's numbers replace the earlier copy (Append + Deduped on
      `entity_id + readable_time`).
    """
    return {
        "type": "DatetimeBasedCursor",
        "cursor_field": INSIGHTS_CURSOR,
        "datetime_format": DATE,
        "cursor_datetime_formats": [DATE],
        "step": WINDOW,
        "cursor_granularity": "P1D",
        "lookback_window": (
            "P{{ config.get('lookback_days') if config.get('lookback_days') is not none "
            f"else {DEFAULT_LOOKBACK_DAYS} }}}}D"),
        "start_datetime": {
            "type": "MinMaxDatetime",
            "datetime": (
                "{{ config.get('start_date') or "
                f"day_delta(-{DEFAULT_HISTORY_DAYS}, '{DATE}') }}}}"),
            "datetime_format": DATE,
            "min_datetime": f"{{{{ day_delta(-{MAX_HISTORY_DAYS}, '{DATE}') }}}}",
        },
        "end_datetime": {
            "type": "MinMaxDatetime",
            "datetime": f"{{{{ day_delta(-1, '{DATE}') }}}}",
            "datetime_format": DATE,
        },
    }


def _insights_stream(stream: InsightsStream) -> dict[str, Any]:
    params: dict[str, Any] = {
        "aggregation_level": stream.level,
        "time_granularity": "daily",
        # One JSON-encoded object, the documented shape. Kept a single-object
        # string: a value rendered as `[...]` would be parsed into a Python
        # list by the runner and serialised wrongly.
        "time_ranges[]": (
            '{"type": "date_range", "since": "{{ stream_interval.start_time }}", '
            '"until": "{{ stream_interval.end_time }}"}'),
        # The manifest schema only takes strings here; a list literal is
        # evaluated back to a list and sent as repeated `fields[]=` params.
        "fields[]": repr(insights_fields(stream)),
        "limit": str(INSIGHTS_PAGE_SIZE),
    }
    return {
        "type": "DeclarativeStream",
        "name": stream.name,
        "primary_key": [stream.entity_id, "readable_time"],
        "retriever": {
            "type": "SimpleRetriever",
            "requester": _requester("ad_account/insights", params),
            "record_selector": _record_selector(),
            "paginator": _paginator(),
            "pagination_reset": _loop_ceiling(INSIGHTS_RECORD_CEILING),
        },
        "transformations": [{"type": "AddFields", "fields": _insights_key(stream)}],
        "incremental_sync": _insights_cursor(),
        "schema_loader": {"type": "InlineSchemaLoader", "schema": insights_schema(stream)},
    }


# ── spec and manifest ──────────────────────────────────────────────────────

def connection_specification() -> dict[str, Any]:
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "title": "OpenAI Advertising Spec",
        "required": ["api_key"],
        "additionalProperties": True,
        "properties": {
            "api_key": {
                "type": "string",
                "title": "OpenAI Ads API Key",
                "title_vi": "Khóa API OpenAI Ads",
                "description": (
                    "An Advertiser API key created in OpenAI Ads Manager. Each key "
                    "reads one ad account. A normal OpenAI Platform API key (used "
                    "for GPT models) is a different credential and will be refused."),
                "description_vi": (
                    "Khóa Advertiser API tạo trong OpenAI Ads Manager. Mỗi khóa đọc "
                    "một tài khoản quảng cáo. Khóa API OpenAI Platform thông thường "
                    "(dùng cho mô hình GPT) là loại khác và sẽ bị từ chối."),
                "airbyte_secret": True,
                "minLength": 1,
                "order": 0,
            },
            "start_date": {
                "type": "string",
                "title": "Start date",
                "title_vi": "Ngày bắt đầu",
                "description": (
                    "First reporting day the first sync reads, as YYYY-MM-DD. Leave "
                    "empty for the last two years. OpenAI keeps at most five years."),
                "description_vi": (
                    "Ngày báo cáo đầu tiên mà lần đồng bộ đầu đọc, dạng YYYY-MM-DD. "
                    "Bỏ trống để lấy hai năm gần nhất. OpenAI lưu tối đa năm năm."),
                "pattern": r"^$|^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$",
                "format": "date",
                "order": 1,
            },
            "lookback_days": {
                "type": "integer",
                "title": "Re-read recent days",
                "title_vi": "Đọc lại số ngày gần nhất",
                "description": (
                    "Each sync reads this many days again before where the last "
                    "one stopped, so figures OpenAI revises after the fact are "
                    "picked up. Default 7."),
                "description_vi": (
                    "Mỗi lần đồng bộ đọc lại chừng này ngày trước điểm dừng lần "
                    "trước, để lấy số liệu OpenAI cập nhật lại. Mặc định 7."),
                "minimum": 0,
                "maximum": 30,
                "default": DEFAULT_LOOKBACK_DAYS,
                "order": 2,
            },
        },
    }


def _as_parent(streams: dict[str, dict[str, Any]], name: str) -> dict[str, Any]:
    """A parent as its child reads it: every record, its own parents inlined."""
    parent = copy.deepcopy(streams[name])
    router = parent["retriever"].get("partition_router")
    if router:
        for config in router["parent_stream_configs"]:
            ref = config["stream"]["$ref"].rsplit("/", 1)[-1]
            config["stream"] = _as_parent(streams, ref)
    return parent


def compile_manifest() -> dict[str, Any]:
    streams: dict[str, dict[str, Any]] = {}
    for entity in ENTITY_STREAMS:
        streams[entity.name] = _entity_stream(entity)
    for insights in INSIGHTS_STREAMS:
        streams[insights.name] = _insights_stream(insights)

    original = copy.deepcopy(streams)
    for stream in streams.values():
        router = stream["retriever"].get("partition_router")
        if router:
            for config in router["parent_stream_configs"]:
                ref = config["stream"]["$ref"].rsplit("/", 1)[-1]
                config["stream"] = _as_parent(original, ref)

    return {
        "version": MANIFEST_VERSION,
        "type": "DeclarativeSource",
        # `GET /ad_account`: confirms the key reads an ad account and nothing more.
        "check": {"type": "CheckStream", "stream_names": ["ad_account"]},
        "definitions": {"streams": streams},
        "streams": [{"$ref": f"#/definitions/streams/{name}"} for name in streams],
        "spec": {"type": "Spec", "connection_specification": connection_specification()},
        "concurrency_level": {"type": "ConcurrencyLevel", "default_concurrency": 1,
                              "max_concurrency": 1},
        "api_budget": {
            "type": "HTTPAPIBudget",
            "policies": [{
                "type": "MovingWindowCallRatePolicy",
                "rates": [{"type": "Rate", "limit": RATE_LIMIT[0],
                           "interval": RATE_LIMIT[1]}],
                "matchers": [],
            }],
        },
    }
