"""The Base.vn API, expressed once.

Every Base application — Account, HRM, Workflow, Hiring, Income and the rest —
speaks the same dialect. Encoding that dialect here, rather than repeating it in
ten YAML files, is the whole point of this package: when Base changes something
about how their APIs behave, it changes in one place and every connector and
every workspace gets it.

What the dialect is
-------------------

* `POST`, form-encoded, to `https://<app>.base.vn/extapi/v1/<path>`
* the credential travels in the body as `access_token_v2`
* the payload is `{"<collection>": [...]}`, or `{"code":…, "data": {…}}` for the
  newer applications
* pagination is zero-based with a `limit`; most apps call the page field
  `page`, while Workflow calls it `page_id`
* incremental filtering is `updated_from`, epoch seconds, in the query string

Two things this fixes about the previous YAML
--------------------------------------------

**Failure looks like success.** Base answers `HTTP 200` with `{"code": 0,
"message": "access_token_v2_invalid_3"}` when it rejects a token. Nothing in the
old manifests looked at `code`, so an expired token produced a sync that
completed, wrote zero rows, and reported success — silently replacing a
customer's table with nothing. Every stream built here fails on `code: 0`.

**The credential had the wrong name.** The old manifests send `access_token`.
Base's own error taxonomy distinguishes them: `access_token_invalid_2` for that
name, `access_token_v2_invalid_1` for a malformed v2 token, and
`access_token_v2_invalid_3` for one it will not accept. The current tokens are
v2, so those manifests could not have authenticated at all.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

#: The runner image. A Base connector is a manifest, not an image of its own —
#: which is what makes "update the code once and every workspace has it" true.
RUNNER_REPOSITORY = "airbyte/source-declarative-manifest"
RUNNER_VERSION = "7.28.2"
MANIFEST_VERSION = "6.0.2"

#: The credential field. Named here once so no connector can spell it wrong.
TOKEN_FIELD = "access_token_v2"

#: Base caps a page well below this, but asking for more than the server allows
#: is answered with the server's own maximum rather than an error.
DEFAULT_PAGE_SIZE = 500

#: A browser-ish agent. Some Base endpoints return an HTML error page to
#: unrecognised clients, which is indistinguishable from a broken endpoint.
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

JsonSchema = dict[str, Any]

def _load_schemas() -> dict[str, dict[str, JsonSchema]]:
    """The field contracts, one file per Base application.

    These are checked in and shipped inside the image. They used to be
    generated at build time from eleven reviewed YAML contracts, which
    made a documentation folder a build input: deleting it -- or forgetting to
    push it -- made the generator write an empty registry over a working one,
    silently replacing the schema of all ten connectors. That happened.

    So the schemas live here now, next to the connectors that use them, split
    per application and formatted so a change is readable in a diff. The YAML
    remains useful as reference, and `scripts/import-base-schemas.py` can
    re-derive these from it, but nothing at build or run time needs it.
    """
    directory = Path(__file__).with_name("schemas")
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(directory.glob("*.json"))
    }


_SCHEMA_REGISTRY: dict[str, dict[str, JsonSchema]] = _load_schemas()


@dataclass(frozen=True)
class Scope:
    """Lets a workspace narrow a stream to a few parents instead of all of them.

    Base's largest tables are read one parent at a time: every ticket belongs
    to a service desk, every task to a project. Reading them all is the right
    default and it is also the expensive one -- one request per parent, every
    sync, whether or not anybody looks at the result.

    A workspace that only cares about two service desks out of forty should be
    able to say so. Left empty this changes nothing.

    Measured against a live tenant before this was built, because the obvious
    design does not work: `ticket/get.all` without `service_id` answers
    INVALID_SERVICE_ID, and `task/project` without a project answers
    "Invalid data". So "all" cannot be one unfiltered call for those two -- it
    stays one call per parent. `jobs/get` is the exception: it already reads
    every workflow in one call, and accepts `workflow_id` to narrow it.
    """

    #: The config key holding the chosen ids, e.g. `service_ids`.
    config_key: str
    #: The request field each id travels in, e.g. `service_id`. For a stream
    #: that already has a parent this is the same field the substream router
    #: injects, so narrowing is a straight swap of one router for another.
    field: str
    title: str
    title_vi: str
    description: str = ""
    description_vi: str = ""
    examples: tuple[str, ...] = ()
    #: Whether the workspace *must* name ids, rather than merely being allowed
    #: to. Off for every scope that narrows an otherwise complete stream.
    #:
    #: On for Base Table, which is the one application with no "read all"
    #: route: `table/records` without a `table_id` answers `INVALID_DATA`, and
    #: there is no endpoint that lists the tables an account can see -- eleven
    #: plausible spellings all return `File Not Found`. So the ids cannot be
    #: discovered and cannot be defaulted; the only honest thing is to refuse
    #: the configuration until they are supplied, instead of accepting it and
    #: failing once per sync.
    required: bool = False


@dataclass(frozen=True)
class Parent:
    """This stream is read once per record of another stream.

    Base has no "list all stages" endpoint; there is "list the stages of this
    workflow". So the child is driven by the parent's ids.

    `inject` says how the parent id reaches the request. Base is not consistent
    about the field name — `id` for workflow stages, `cycle_id` for payroll
    records — so it is named per stream rather than assumed.
    Why a substream reads every parent id, every sync
    -------------------------------------------------

    An incremental parent narrows what it *emits*, not what the partition
    router *iterates*: the child still issues one request per parent record.
    Measured on Base CRM, whose 270 sales pipelines make the gap obvious:

        run 1, no state    5,582 deals emitted, 270 child requests
        run 2, with state    263 deals emitted, 270 child requests

    The CDK does offer `incremental_dependency` on `ParentStreamConfig` for
    exactly this, and it is deliberately not set. Two reasons, both measured
    rather than argued:

    * **It does not help on these APIs.** Turning it on for CRM changed
      nothing -- 263 records and 270 child requests either way -- because
      `pipeline/all` ignores `last_update_stime` and returns all 270 records
      regardless, so there is nothing narrower for the router to iterate.
    * **It would lose data where it did work.** It is only safe when a parent
      is touched whenever one of its children changes, and Base does not do
      that. Of 234 CRM pipelines holding deals, 234 have a deal newer than the
      pipeline itself, some by over a year; WeWork is the same, 41 of 42
      projects. With the flag on, those parents would drop out of the
      partition list after the first sync and their children would silently
      stop arriving, while every run still reported success.

    `workflow.workflow -> workflow.stage` is the one pair whose parent is
    incremental, and it is safe for the opposite reason: 20 of 20 workflows
    are at least as new as their newest stage. It still reads all 20
    partitions each sync, and that is the behaviour to keep.
    """

    stream: str
    inject: str = "id"
    parent_key: str = "id"


@dataclass(frozen=True)
class Incremental:
    """Filter server-side on a timestamp, and remember where we got to.

    `field` is the record's own cursor field; `param` is the request field Base
    filters on. They are rarely the same word: records carry `last_update`
    while the filter is `updated_from`.
    """

    field: str = "last_update"
    param: str = "updated_from"
    #: Drop records at or below the cursor after they arrive, as well as asking
    #: the server for them.
    #:
    #: For an endpoint that filters properly this is pure waste, so it is off
    #: by default and set only where the server was measured not to. Two were:
    #: `ticket/get.all` and `jobs/get` round the filter down to the start of
    #: its day in +07, so a cursor of 14:41 is read as 00:00 and every sync
    #: re-reads the whole of today until midnight. Reported from a customer
    #: deployment as the same ~136 tickets arriving hourly for four hours while
    #: nothing had changed.
    #:
    #: It does not save a request or a byte -- the day still crosses the wire.
    #: What it saves is writing those rows to the destination every hour, and
    #: on a plain Append destination that is the difference between a correct
    #: table and one that grows by a day of duplicates every hour.
    client_side: bool = False
    #: Epoch seconds is what Base emits and accepts. Kept configurable because
    #: two of the newer applications use ISO-8601.
    fmt: str = "%s"
    #: The closing bound, when the application insists on a closed range.
    #: `publicapi/v2` treats the filter as open-ended and needs no end; Income
    #: is on the older `extapi/v1`, which answers `Updated to param is
    #: required` until it gets one.
    end_param: str | None = None
    #: How far back to re-read on every sync, as an ISO-8601 duration.
    #:
    #: A cursor window of `[state, now]` with no overlap loses any record whose
    #: `last_update` lands before the high-water mark but arrives after the
    #: sync that would have collected it -- clock skew between Base and this
    #: host is enough, and incremental never looks back to notice.
    #:
    #: Empty means the stream's own default is `PT0S`, and the reason it is off
    #: rather than a few safe minutes is that the destination write mode is the
    #: workspace's choice, not this connector's. Re-reading an overlap is free
    #: under `append_dedup`, which deduplicates on the primary key every stream
    #: here declares; under plain `append` it writes the overlap again. So the
    #: value is offered per source through the `lookback_window` config field
    #: and defaults to off, rather than being decided here for everybody.
    lookback: str = ""
    #: Where the bounds go. Every `publicapi/v2` application reads them from
    #: the query string. Income does not: with `?updated_from=0` it answers
    #: `Updated from param is required`, and the same value in the form body
    #: is accepted. The parameter was being sent all along -- to a place that
    #: application does not read.
    inject_into: str = "request_parameter"
    #: Whether to put the bounds on the request at all.
    #:
    #: Off means "track a cursor, filter on the way out, send nothing". That is
    #: the honest shape for an endpoint whose documented parameters do not
    #: include a time filter -- `deal/get.activities` takes an id and nothing
    #: else. Inventing `last_update_stime` there is noise today and a hazard
    #: later: if Base ever implements that name with different semantics, the
    #: connector changes behaviour without anybody editing it.
    #:
    #: Distinct from an endpoint that documents the filter and applies it --
    #: `pipeline/deals`, `account/list` and `contact/list` all do, provided they
    #: are sent the *closed pair*. A lone `last_update_stime` is ignored there,
    #: which is what made them look like they filtered nothing.
    send_request_options: bool = True
    #: Also drop records older than the cursor before emitting them.
    #:
    #: For an endpoint that returns everything no matter what it is sent, the
    #: cursor can still earn its keep: the CDK compares each record against the
    #: high-water mark and only the changed ones reach the destination. It saves
    #: warehouse writes, never API calls -- every record is still fetched.
    #:
    #: Leave it off where the server filters. Declaring it there would re-check
    #: on the client what the server already applied, and any disagreement
    #: between the two -- a clock skew, an inclusive versus exclusive bound --
    #: would silently drop rows the server was willing to give us.
    client_side: bool = False


@dataclass(frozen=True)
class FieldDoc:
    """The connector's own definition of what a field holds -- the data
    dictionary's default layer.

    Bilingual like every other authored string here: `description` is English,
    which an Airbyte spec would carry and the UI falls back to, and
    `description_vi` the Vietnamese beside it. Written into the field's
    JSON-schema property, so it reaches the schema view through discover and a
    workspace's own override sits on top of it.
    """

    description: str = ""
    description_vi: str = ""


#: Base-wide field conventions, defined once and applied to every stream as the
#: dictionary's base layer. Base reuses the same names for the same thing across
#: all its applications -- `id`, `since` (created), `last_update` (modified),
#: `creator_id`, `hid` -- so defining them per stream would be ~90 copies of the
#: same sentence. A stream that means something more specific by a name overrides
#: it through its own `field_docs` (which win, see `_schema`), and a workspace's
#: USER override wins over both. Kept deliberately to names whose meaning is the
#: same in every application; anything app-specific belongs on the stream.
COMMON_FIELD_DOCS: dict[str, FieldDoc] = {
    "id": FieldDoc(
        description="The record's unique identifier in Base.",
        description_vi="Định danh duy nhất của bản ghi trong Base."),
    "hid": FieldDoc(
        description="The human-readable code shown for this record in the Base interface.",
        description_vi="Mã dạng người đọc được, hiển thị cho bản ghi này trên giao diện Base."),
    "name": FieldDoc(
        description="The record's display name.",
        description_vi="Tên hiển thị của bản ghi."),
    "since": FieldDoc(
        description="When the record was created, as a Unix timestamp in seconds.",
        description_vi="Thời điểm bản ghi được tạo, dạng Unix timestamp tính bằng giây."),
    "last_update": FieldDoc(
        description="When the record was last changed, as a Unix timestamp in seconds.",
        description_vi="Thời điểm bản ghi được cập nhật lần cuối, dạng Unix timestamp tính bằng giây."),
    "creator_id": FieldDoc(
        description="The id of the user who created the record.",
        description_vi="Id của người dùng đã tạo bản ghi."),
    "creator_username": FieldDoc(
        description="The username of the user who created the record.",
        description_vi="Tên đăng nhập của người dùng đã tạo bản ghi."),
    "user_id": FieldDoc(
        description="The id of the Base user account this record refers to.",
        description_vi="Id tài khoản người dùng Base mà bản ghi này tham chiếu tới."),
    "username": FieldDoc(
        description="The login name of the related Base user.",
        description_vi="Tên đăng nhập của người dùng Base liên quan."),
    "status": FieldDoc(
        description="The record's current state within its application.",
        description_vi="Trạng thái hiện tại của bản ghi trong ứng dụng của nó."),
    "content": FieldDoc(
        description="The record's main text body.",
        description_vi="Nội dung văn bản chính của bản ghi."),
    "code": FieldDoc(
        description="A short reference code for the record.",
        description_vi="Mã tham chiếu ngắn của bản ghi."),
    "color": FieldDoc(
        description="The display colour used for the record in the interface.",
        description_vi="Màu hiển thị dùng cho bản ghi trên giao diện."),
    "email": FieldDoc(
        description="An email address.",
        description_vi="Địa chỉ email."),
    "phone": FieldDoc(
        description="A phone number.",
        description_vi="Số điện thoại."),
    "address": FieldDoc(
        description="A postal address.",
        description_vi="Địa chỉ liên hệ."),
    "link": FieldDoc(
        description="The URL that opens this record in Base.",
        description_vi="Đường dẫn URL mở bản ghi này trong Base."),
    "token": FieldDoc(
        description="An opaque internal token for the record.",
        description_vi="Token nội bộ dạng mờ của bản ghi."),
    "system_id": FieldDoc(
        description="An internal system identifier for the record.",
        description_vi="Định danh hệ thống nội bộ của bản ghi."),
    "metatype": FieldDoc(
        description="The record's subtype within its application.",
        description_vi="Phân loại con của bản ghi trong ứng dụng của nó."),
    "owner_id": FieldDoc(
        description="The id of the user responsible for the record.",
        description_vi="Id của người dùng phụ trách bản ghi."),
    "followers": FieldDoc(
        description="Ids of the users following this record.",
        description_vi="Danh sách id người dùng đang theo dõi bản ghi này."),
    "files": FieldDoc(
        description="Files attached to the record.",
        description_vi="Các tệp đính kèm của bản ghi."),
    "form": FieldDoc(
        description="Values of the custom fields defined on this record's form.",
        description_vi="Giá trị các trường tùy biến được định nghĩa trên biểu mẫu của bản ghi này."),
    "type": FieldDoc(
        description="The record's type within its application.",
        description_vi="Kiểu của bản ghi trong ứng dụng của nó."),
    "gtype": FieldDoc(
        description="The record's general type.",
        description_vi="Kiểu tổng quát của bản ghi."),
    "stats": FieldDoc(
        description="Aggregated counters and statistics for the record.",
        description_vi="Các số liệu thống kê tổng hợp của bản ghi."),
    "data": FieldDoc(
        description="Additional structured data attached to the record.",
        description_vi="Dữ liệu có cấu trúc bổ sung gắn với bản ghi."),
    "acl": FieldDoc(
        description="Access-control settings for the record.",
        description_vi="Thiết lập phân quyền truy cập của bản ghi."),
    "owners": FieldDoc(
        description="Ids of the users who own the record.",
        description_vi="Danh sách id người dùng sở hữu bản ghi."),
    "watchers": FieldDoc(
        description="Ids of the users watching the record.",
        description_vi="Danh sách id người dùng đang theo dõi bản ghi."),
    "collaborators": FieldDoc(
        description="Ids of the users collaborating on the record.",
        description_vi="Danh sách id người dùng cùng cộng tác trên bản ghi."),
    "assignees": FieldDoc(
        description="Ids of the users the record is assigned to.",
        description_vi="Danh sách id người dùng được giao bản ghi."),
    "assignee_id": FieldDoc(
        description="Id of the user the record is assigned to.",
        description_vi="Id người dùng được giao bản ghi."),
    "managers": FieldDoc(
        description="Ids of the users managing the record.",
        description_vi="Danh sách id người dùng quản lý bản ghi."),
    "webhooks": FieldDoc(
        description="Webhook configuration for the record.",
        description_vi="Cấu hình webhook của bản ghi."),
    "incoming_webhook": FieldDoc(
        description="Incoming-webhook configuration for the record.",
        description_vi="Cấu hình webhook gửi đến của bản ghi."),
    "icon": FieldDoc(
        description="The record's icon.",
        description_vi="Biểu tượng của bản ghi."),
    "image": FieldDoc(
        description="An image for the record.",
        description_vi="Hình ảnh của bản ghi."),
    "keywords": FieldDoc(
        description="Search keywords indexed for the record.",
        description_vi="Từ khóa tìm kiếm được lập chỉ mục cho bản ghi."),
    "tags": FieldDoc(
        description="Tags applied to the record.",
        description_vi="Các thẻ gắn cho bản ghi."),
    "labels": FieldDoc(
        description="Labels applied to the record.",
        description_vi="Các nhãn gắn cho bản ghi."),
    "path": FieldDoc(
        description="The record's path within its hierarchy.",
        description_vi="Đường dẫn của bản ghi trong cây phân cấp."),
    "parent_id": FieldDoc(
        description="Id of the parent record.",
        description_vi="Id của bản ghi cha."),
    "group_id": FieldDoc(
        description="Id of the group the record belongs to.",
        description_vi="Id nhóm mà bản ghi thuộc về."),
    "dept_id": FieldDoc(
        description="Id of the department the record belongs to.",
        description_vi="Id phòng ban mà bản ghi thuộc về."),
    "team_id": FieldDoc(
        description="Id of the team the record belongs to.",
        description_vi="Id nhóm/phòng mà bản ghi thuộc về."),
    "area_id": FieldDoc(
        description="Id of the work area the record belongs to.",
        description_vi="Id khu vực làm việc mà bản ghi thuộc về."),
    "office_id": FieldDoc(
        description="Id of the office the record belongs to.",
        description_vi="Id văn phòng mà bản ghi thuộc về."),
    "employee_id": FieldDoc(
        description="Id of the employee the record is about.",
        description_vi="Id nhân viên mà bản ghi liên quan."),
    "cycle_id": FieldDoc(
        description="Id of the cycle the record belongs to.",
        description_vi="Id kỳ/chu kỳ mà bản ghi thuộc về."),
    "stage_id": FieldDoc(
        description="Id of the record's current stage.",
        description_vi="Id giai đoạn hiện tại của bản ghi."),
    "deadline": FieldDoc(
        description="The record's deadline, as a Unix timestamp.",
        description_vi="Hạn chót của bản ghi, dạng Unix timestamp."),
    "start_date": FieldDoc(
        description="The record's start date.",
        description_vi="Ngày bắt đầu của bản ghi."),
    "end_date": FieldDoc(
        description="The record's end date.",
        description_vi="Ngày kết thúc của bản ghi."),
    "embed_link": FieldDoc(
        description="An embeddable link to the record.",
        description_vi="Đường dẫn nhúng tới bản ghi."),
    "comments": FieldDoc(
        description="Comments on the record.",
        description_vi="Các bình luận trên bản ghi."),
    "likes": FieldDoc(
        description="Likes on the record.",
        description_vi="Lượt thích trên bản ghi."),
    "views": FieldDoc(
        description="View count for the record.",
        description_vi="Số lượt xem của bản ghi."),
    "first_name": FieldDoc(
        description="The person's given name.",
        description_vi="Tên của người."),
    "last_name": FieldDoc(
        description="The person's family name.",
        description_vi="Họ của người."),
    "gender": FieldDoc(
        description="The person's gender.",
        description_vi="Giới tính của người."),
}


@dataclass(frozen=True)
class Stream:
    """One collection of records, and how to get all of them exactly once."""

    name: str
    path: str
    #: Where the records live in the response. `("data", "incomes")` for the
    #: applications that wrap everything in `data`.
    collection: tuple[str, ...]
    primary_key: tuple[str, ...] = ("id",)
    incremental: Incremental | None = None
    parent: Parent | None = None
    #: Offered to the workspace as "read all of these, or only the ids I name".
    scope: Scope | None = None
    paginate: bool = True
    page_size: int = DEFAULT_PAGE_SIZE
    #: Base's APIs do not agree on the page parameter. Most use `page`; the
    #: Workflow API uses `page_id`. Treating this as a platform-wide constant
    #: repeats page zero forever as soon as a collection exceeds one page.
    page_field: str = "page"
    #: The page-size parameter is just as inconsistent as the page parameter.
    #: Hiring calls it `num_per_page`; WeWork uses three different names.
    #: Sending the generic `limit` can be ignored silently, which makes the
    #: paginator stop after the server's first short default page.
    #:
    #: `None` means the endpoint pages but takes no size at all -- Base CRM
    #: Leads documents `page` and nothing else. Sending an invented `limit`
    #: there is the same hazard as inventing a time filter: noise today, and a
    #: silent change of behaviour the day Base implements that name.
    page_size_field: str | None = "limit"
    #: Where page numbering starts. Base's older APIs count from 0; the CRM
    #: (`apis.base.vn/sales`) counts from 1, and starting at 0 there returns
    #: the first page twice before the paginator believes it is done.
    first_page: int = 0
    #: Whether the page number rides on the first request too. Off by default,
    #: because most Base endpoints treat an explicit page on the first call as
    #: a filter rather than an offset.
    page_on_first_request: bool = False
    #: Keyset paging instead of page numbers: these top-level response fields
    #: are sent back as body fields of the same name, until `is_remain` is
    #: false. WeWork `task/list` answers `last_id` / `last_update`; empty
    #: values on the first request are accepted (measured).
    keyset: tuple[str, ...] = ()
    #: Extra body fields this endpoint requires.
    body: dict[str, str] = field(default_factory=dict)
    #: A one-line note on why this stream exists, shown in the catalogue and in
    #: the handover document.
    note: str = ""
    #: Field types worth pinning. Everything else is left open, because Base
    #: adds fields without warning and a closed schema would drop them.
    fields: dict[str, str] = field(default_factory=dict)
    #: The connector's own definition of what a field holds -- the data
    #: dictionary's default layer, keyed by the dotted path `field_tree` emits
    #: (`form.code` -- object and array children alike, no `[]`). Left empty, a
    #: field simply has no default. See `FieldDoc`.
    field_docs: dict[str, FieldDoc] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # A substream *may* be incremental: Airbyte keeps cursor state per
        # partition, so "tickets of service 7 changed since X" is a coherent
        # question and each service desk advances independently. It is only
        # worth it where the child is large and the endpoint really accepts the
        # filter, so it stays opt-in per stream rather than on by default.
        if not self.collection:
            raise ValueError(f"{self.name}: no collection path")


@dataclass(frozen=True)
class ConfigField:
    """A per-workspace setting beyond the token."""

    name: str
    #: English, because that is what an Airbyte spec carries and what the form
    #: falls back to. `*_vi` is optional beside it.
    title: str
    description: str = ""
    title_vi: str = ""
    description_vi: str = ""
    required: bool = False
    kind: Literal["string", "integer"] = "string"
    secret: bool = False
    default: Any = None
    #: Send this field in the body of every request, not merely collect it.
    #:
    #: Most Base applications authenticate with a token alone. Base CRM wants a
    #: token *and* an account password on each call, and a credential that is
    #: asked for but never sent is the worst of both: the form demands it and
    #: every request is still refused.
    send_in_body: bool = False


#: Where Base is hosted. Not a cosmetic setting: `base.vn` and `base.com.vn`
#: are separate installations with separate accounts, and a token issued on one
#: is refused by the other with `access_token_v2_invalid_3` — which reads like
#: an expired token and is not.
#:
#: This was briefly removed on the grounds that the host belongs to the product.
#: That was wrong. The *path* belongs to the product; the host is which Base a
#: customer is on, and only they know it.
DEFAULT_DOMAIN = "base.com.vn"
#: The two Base installations. Both are always offered; the first is merely
#: what the form pre-selects.
#
# Order is not cosmetic -- `domains[0]` is the pre-selected value *and* the
# fallback the manifest interpolates when a config carries no domain -- but it
# is also not a claim about which installation is "correct". Measured on two
# real accounts: ten tokens from one were refused on `base.vn` and accepted on
# `base.com.vn`, while a token from another was accepted on `base.vn`. Both are
# in live use, so whichever leads, some customers change the dropdown.
#
# What actually matters, and what this list guarantees, is that **both are
# selectable on every connector**. They were not: the two CRM connectors
# offered `basecrm.vn` and `base.vn` only, so a customer on the second
# installation had no way to reach it at all. Picking the wrong one is a
# thirty-second fix once you know to look; having no option is not.
#
# Getting it wrong is expensive to diagnose, which is why the field's
# description says so plainly: Base answers a token from the other
# installation with a message indistinguishable from an expired token.
DOMAIN_PATTERN = r"^(?!localhost$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$"

KNOWN_DOMAINS = ("base.vn", "base.com.vn")


@dataclass(frozen=True)
class BaseConnector:
    """One Base application, as a connector this product ships."""

    app: str
    title: str
    #: The path after the host, with its leading subdomain. Most applications
    #: are `<app>.{domain}/extapi/v1/`, but Hiring is `/publicapi/v2/` and
    #: WeWork is `/extapi/v3/`, so it is stated rather than derived.
    #: `{domain}` is substituted from config at request time.
    url_base: str
    streams: tuple[Stream, ...]
    #: English, matching what an Airbyte image supplies and what the UI falls
    #: back to. `summary_vi` is optional beside it.
    summary: str = ""
    summary_vi: str = ""
    docs_url: str = ""
    config: tuple[ConfigField, ...] = ()
    #: The request field the token travels in. Every application on
    #: `publicapi/v2` and `extapi/v1` reads `access_token_v2`; Base CRM reads
    #: plain `access_token` and refuses the other name.
    token_field: str = TOKEN_FIELD
    #: Hosts this application is reachable on. The CRM lives on
    #: `apis.base.vn` / `apis.basecrm.vn`, which are the same backend under two
    #: names, and not on the per-app subdomains the others use.
    domains: tuple[str, ...] = KNOWN_DOMAINS
    #: Requests per interval this application allows, as (limit, ISO-8601).
    #:
    #: Declared so the CDK paces itself with a moving window, instead of running
    #: flat out and learning the cap from a refusal. `lead_feed` issues one
    #: request per lead -- 546 of them here -- and without this it exceeded Base
    #: CRM Leads' 100/minute after about a hundred, failed the stream, and then
    #: took the whole job down through an Airbyte bug (see the module docstring
    #: in `crm_leads.py`).
    #:
    #: Left unset elsewhere on purpose: the Sales API sustained 5,582 requests
    #: in one sync at roughly 220/minute with no refusal, so the two
    #: applications do not share a limit and guessing one for the others would
    #: slow every sync to protect against a cap nobody has observed.
    rate_limit: tuple[int, str] | None = None
    #: What the catalogue claims about this connector.
    #:
    #: `SUPPORTED` means "this product wrote it, tested it against the live API
    #: and stands behind it". A connector built from documentation but not yet
    #: run against a real tenant is `BETA` -- it is honest to ship the shape and
    #: dishonest to call it certified. Promote it when the measurements exist,
    #: not when the code is finished.
    #
    #: The default was `SUPPORTED`, which made that policy unenforceable: every
    #: connector claimed the strongest statement in the vocabulary by doing
    #: nothing, and no connector in this package had ever set it. `BETA` is the
    #: honest default -- a connector arrives unmeasured and earns the promotion.
    #
    #: This is safe to flip only because the launch scope no longer reads it for
    #: bundled connectors. It used to gate them: `SUPPORTED_ONLY` (the shipped
    #: default) offers `certification == "SUPPORTED"` and nothing else, so a
    #: truthful `BETA` here would have removed all twelve from the create
    #: wizard. `Settings.connector_is_offered` now exempts BUNDLED for the same
    #: reason it already exempted BUILDER: the launch scope exists to fence off
    #: the hundreds of *upstream* connectors nobody here has tested, and a
    #: connector this product wrote is not upstream.
    certification: str = "BETA"
    #: Key to look this application's field contracts up under in
    #: `schemas.json`. Defaults to `app`; set it where the reviewed YAML is
    #: filed under a different name -- `base_crm_sale.yaml` yields `crm_sale`
    #: while the connector ships as `crm`. Renaming either to match the other
    #: would mean either an awkward `source-base-crm_sale` in the catalogue or
    #: a source document that no longer matches what Base calls it.
    schema_app: str | None = None

    @property
    def connector_key(self) -> str:
        return f"source-base-{self.app}"

    def stream(self, name: str) -> Stream:
        for candidate in self.streams:
            if candidate.name == name:
                return candidate
        raise KeyError(f"{self.app}: no stream {name!r}")

    def validate(self) -> None:
        """Structural checks, run at import time by the package __init__.

        A connector that ships broken is worse than one that fails to load: the
        first shows up in the catalogue and fails at sync time for a customer.
        """
        names = [s.name for s in self.streams]
        duplicates = {n for n in names if names.count(n) > 1}
        if duplicates:
            raise ValueError(f"{self.app}: duplicate stream names {sorted(duplicates)}")
        for candidate in self.streams:
            if candidate.parent and candidate.parent.stream not in names:
                raise ValueError(
                    f"{self.app}.{candidate.name}: parent "
                    f"{candidate.parent.stream!r} is not a stream here")
            if not candidate.primary_key:
                raise ValueError(
                    f"{self.app}.{candidate.name}: no primary key, so a "
                    "re-sync cannot deduplicate")


# ── manifest compilation ─────────────────────────────────────────────────────

# Refusals that are about one resource rather than about the request.
#
# Base answers 200 with `code: 0` for both "your token is not accepted" and
# "you may not see this particular opening", and only the message tells them
# apart. Failing on the second kills an entire sync over a single record that
# the workspace was never allowed to read: observed on Hiring, where
# `stage/list` is partitioned by `opening_id` and opening 386 is private. The
# stream failed, the sync failed, and every retry failed identically.
#
# Deliberately a narrow allowlist, matched on a lowercased message. Anything
# not named here still fails, so a refusal nobody has seen before cannot
# quietly turn into an empty table -- which is the failure the FAIL rule below
# exists to prevent, and is worse than a loud stop.
PARTITION_REFUSALS = (
    "is private",
)

#: Refusals that mean "too fast", said in the body rather than the status line.
#:
#: Base CRM Leads caps at 100 requests a minute and says so with HTTP 400 and
#: `{"code": 0, "message": "Quota exceeded: 100 req/min"}` -- no 429, no
#: `Retry-After`. Read by the catch-all FAIL rule below, that is a dead sync:
#: `lead_feed` makes one request per lead, hit the cap after about a hundred, and
#: the stream failed 37 seconds in. Matched before FAIL so it becomes a wait.
#:
#: The client-side budget (`BaseConnector.rate_limit`) is the real control; this
#: is the safety net for when something else is spending the same quota.
RATE_LIMIT_REFUSALS = (
    "quota exceeded",
    "too many request",
)


def _api_budget(connector: BaseConnector) -> dict[str, Any]:
    """A moving-window rate limit over every request this connector makes.

    One policy with no matchers, so it covers the whole connector: the quota
    Base enforces is per token, not per endpoint, and a substream firing one
    request per parent is exactly the stream that would exhaust it.
    """
    limit, interval = connector.rate_limit  # type: ignore[misc]
    return {
        "type": "HTTPAPIBudget",
        "policies": [{
            "type": "MovingWindowCallRatePolicy",
            "rates": [{"type": "Rate", "limit": limit, "interval": interval}],
            "matchers": [],
        }],
    }


def _error_handler() -> dict[str, Any]:
    """Turn Base's 200-with-`code:0` into a failure, except where it is not one.

    This is the single most important thing in this file. Base signals refusal
    in the body, not the status line, so the default "2xx is success" rule
    reads a rejected token as an empty collection. A full-refresh sync then
    replaces the customer's table with nothing and reports success.

    `response_filters` inspect the body, so the failure surfaces as a failure.
    The one exception is a refusal naming a single inaccessible resource; see
    `PARTITION_REFUSALS`. Order matters -- IGNORE has to be evaluated before
    the catch-all FAIL.
    """
    private = " or ".join(
        f"{phrase!r} in message" for phrase in PARTITION_REFUSALS)
    throttled = " or ".join(
        f"{phrase!r} in message" for phrase in RATE_LIMIT_REFUSALS)
    return {
        "type": "DefaultErrorHandler",
        "response_filters": [
            # Before FAIL: a quota refusal is a wait, not a broken request.
            {
                "type": "HttpResponseFilter",
                "action": "RATE_LIMITED",
                "predicate": (
                    "{% set message = (response.get('message') or '')|lower %}"
                    "{{ " + throttled + " }}"
                ),
                "error_message": (
                    "Base is rate limiting this connector "
                    "({{ response.get('message', 'unknown') }}); waiting and "
                    "retrying."
                ),
            },
            {
                "type": "HttpResponseFilter",
                "action": "IGNORE",
                "predicate": (
                    "{% set message = (response.get('message') or '')|lower %}"
                    "{{ response.get('code') == 0 and (" + private + ") }}"
                ),
                "error_message": (
                    "Base will not show this resource to the current token "
                    "({{ response.get('message', 'unknown') }}); skipping it "
                    "and continuing the sync."
                ),
            },
            {
                "type": "HttpResponseFilter",
                "action": "FAIL",
                "predicate": "{{ 'message' in response and response.get('code') == 0 }}",
                # The advice is conditional, and it has to be, for a reason
                # that is not about tone. `adapters/error_mapper.py` classifies
                # a failure by grepping its text for `access_token_v2_invalid`
                # -- and this sentence used to contain that string
                # unconditionally, so it matched its own advice. Every `code: 0`
                # refusal came back as SOURCE_AUTHENTICATION_FAILED with
                # "update your credentials", including `INVALID_DATA`, which is
                # a wrong or missing id and has nothing to do with the token.
                # On Base Table, where naming the wrong table is the likeliest
                # mistake a reader can make, the product answered it by telling
                # them to replace a token that was working.
                "error_message": (
                    "Base rejected this request: "
                    "{{ response.get('message', 'unknown') }}."
                    "{% if 'access_token' in (response.get('message') or '') %}"
                    " The token is not accepted for this application — issue a "
                    "new one in the Base admin console."
                    "{% endif %}"
                ),
            },
            # Rate limiting, when Base signals it at all, is a 429.
            {
                "type": "HttpResponseFilter",
                "action": "RATE_LIMITED",
                "http_codes": [429],
            },
        ],
        "backoff_strategies": [
            {"type": "ExponentialBackoffStrategy", "factor": 2},
        ],
    }


def _paginator(stream: Stream) -> dict[str, Any]:
    if not stream.paginate:
        return {"type": "NoPagination"}
    if stream.keyset:
        # The page token is the object of keyset values; `_keyset_body`
        # spreads it into the form body.
        token = ", ".join(f"'{k}': response.get('{k}')" for k in stream.keyset)
        return {
            "type": "DefaultPaginator",
            "page_size_option": {
                "type": "RequestOption",
                "field_name": stream.page_size_field or "limit",
                "inject_into": "body_data",
            },
            "pagination_strategy": {
                "type": "CursorPagination",
                "page_size": stream.page_size,
                "cursor_value": "{{ {" + token + "} }}",
                "stop_condition": (
                    "{{ not response.get('is_remain') or not last_page_size }}"
                ),
            },
        }
    return {
        "type": "DefaultPaginator",
        **({"page_size_option": {
            "type": "RequestOption",
            "field_name": stream.page_size_field,
            "inject_into": "body_data",
        }} if stream.page_size_field else {}),
        "page_token_option": {
            "type": "RequestOption",
            "field_name": stream.page_field,
            "inject_into": "body_data",
        },
        "pagination_strategy": {
            "type": "PageIncrement",
            # Declared only when we control it. `page_size` is what the CDK
            # compares a short page against to decide it has reached the end, so
            # asserting a size the server was never told about means guessing:
            # too high and it stops on the server's first default-sized page,
            # too low and it pages past the end forever. With no size declared
            # it stops on an empty page, which is true whatever the server does.
            **({"page_size": stream.page_size} if stream.page_size_field else {}),
            "start_from_page": stream.first_page,
            "inject_on_first_request": stream.page_on_first_request,
        },
    }


def _incremental(inc: Incremental) -> dict[str, Any]:
    """A cursor Base can actually filter on.

    `step: P1000Y` is not a mistake. Base takes a single "changed since" value
    rather than a range, so slicing the window would issue N identical requests
    and read the same records N times. One slice, one request, one high-water
    mark.
    """
    return {
        "type": "DatetimeBasedCursor",
        "cursor_field": inc.field,
        "datetime_format": inc.fmt,
        "cursor_datetime_formats": [inc.fmt, "%s", "%Y-%m-%dT%H:%M:%SZ"],
        "cursor_granularity": "PT1S",
        "step": "P1000Y",
        # Only where the server was measured to filter badly; see
        # `Incremental.client_side`.
        **({"is_client_side_incremental": True} if inc.client_side else {}),
        # Interpolated rather than baked, so an operator who sees records going
        # missing can widen the overlap on one source without a code change.
        "lookback_window": (
            "{{ config.get('lookback_window') or '" + (inc.lookback or "PT0S") + "' }}"
        ),
        "start_datetime": {
            "type": "MinMaxDatetime",
            "datetime": "{{ config.get('updated_from') or 0 }}",
            "datetime_format": "%s",
        },
        "end_datetime": {
            "type": "MinMaxDatetime",
            "datetime": "{{ now_utc().strftime('%s') }}",
            "datetime_format": "%s",
        },
        **({
            "start_time_option": {
                "type": "RequestOption",
                "field_name": inc.param,
                "inject_into": inc.inject_into,
            },
        } if inc.send_request_options else {}),
        **({
            "end_time_option": {
                "type": "RequestOption",
                "field_name": inc.end_param,
                "inject_into": inc.inject_into,
            },
        } if inc.end_param and inc.send_request_options else {}),
        **({"is_client_side_incremental": True} if inc.client_side else {}),
    }


def _schema(connector: BaseConnector, stream: Stream) -> JsonSchema:
    """Open by default, typed where it matters.

    Base adds response fields without announcing it, and a closed schema turns
    each addition into dropped data. The primary key and cursor are pinned
    because a wrong type there breaks deduplication and state rather than just
    losing a column.
    """
    schema = copy.deepcopy(
        _SCHEMA_REGISTRY.get(connector.schema_app or connector.app, {})
        .get(stream.name, {})
    )
    schema["$schema"] = "http://json-schema.org/draft-07/schema#"
    schema["type"] = "object"
    schema["additionalProperties"] = True
    properties: dict[str, Any] = schema.setdefault("properties", {})
    for key in stream.primary_key:
        properties.setdefault(key, {"type": ["null", "string", "integer"]})
    if stream.incremental:
        properties.setdefault(
            stream.incremental.field,
            {"type": ["null", "string", "integer"]},
        )
    for name, kind in stream.fields.items():
        properties.setdefault(name, {"type": ["null", kind]})
    # The dictionary's base layer, cheapest first: Base-wide field conventions,
    # then the stream's own definitions on top (they win), then -- later, at the
    # resolution layer -- a workspace's USER override on top of both. A schema
    # that already carries its own `description` keeps it. Applied at every depth
    # because Base reuses the same names nested (`creator.id`, `assignees.name`)
    # for the same thing, and `field_tree` emits those rows too.
    _apply_common_docs(properties)
    for path, doc in stream.field_docs.items():
        _annotate(properties, path, doc.description, doc.description_vi)
    return schema


def _apply_common_docs(properties: dict[str, Any]) -> None:
    """Write the common glossary onto every field it names, at any depth.

    Descends the same way `field_tree` and `_annotate` do -- into an object's
    `properties` and into an array's `items.properties` -- so a name nested in
    either gets the same default a top-level one would. A property that already
    carries its own `description` is left alone; a stream's `field_docs` run
    afterwards and win.
    """
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            continue
        common = COMMON_FIELD_DOCS.get(name)
        if common is not None and "description" not in prop:
            prop["description"] = common.description
            prop["description_vi"] = common.description_vi
        nested = prop.get("properties")
        if nested is None and prop.get("type") == "array":
            items = prop.get("items")
            nested = items.get("properties") if isinstance(items, dict) else None
        if isinstance(nested, dict):
            _apply_common_docs(nested)


def _annotate(properties: dict[str, Any], path: str, english: str, vietnamese: str) -> None:
    """Attach a connector-authored definition to the field `field_tree` emits.

    The path is the dotted route `field_tree` reports, where a field nested in
    an object *or* in an array's items is `parent.child` (no `[]`). So the walk
    descends through `properties`, stepping into an array's `items.properties`
    the same way the tree does, and a leaf missing from a declared schema is
    created so a default can be pinned without first typing the field.
    """
    node = properties
    segments = path.split(".")
    for seg in segments[:-1]:
        prop = node.get(seg)
        if not isinstance(prop, dict):
            return
        nested = prop.get("properties")
        if nested is None and prop.get("type") == "array":
            items = prop.get("items")
            nested = items.get("properties") if isinstance(items, dict) else None
        if not isinstance(nested, dict):
            return
        node = nested
    leaf = node.setdefault(segments[-1], {})
    if not isinstance(leaf, dict):
        return
    leaf["description"] = english
    leaf["description_vi"] = vietnamese


def _stream_manifest(connector: BaseConnector, stream: Stream) -> dict[str, Any]:
    token = connector.token_field
    body: dict[str, str] = {token: "{{ config['" + token + "'] }}"}
    # Credentials that have to accompany every call, not just be collected.
    for extra in connector.config:
        if extra.send_in_body:
            body[extra.name] = "{{ config['" + extra.name + "'] }}"
    body.update(stream.body)
    for key in stream.keyset:
        body[key] = ("{{ (next_page_token.get('next_page_token') or {}).get('" + key
                     + "', '') if next_page_token else '' }}")

    retriever: dict[str, Any] = {
        "type": "SimpleRetriever",
        "requester": {
            "type": "HttpRequester",
            "url_base": connector.url_base.replace(
                "{domain}",
                "{{ config['domain'] or '" + connector.domains[0] + "' }}"),
            "path": stream.path,
            "http_method": "POST",
            "request_headers": {
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT,
            },
            "request_body_data": body,
            "error_handler": _error_handler(),
        },
        "record_selector": {
            "type": "RecordSelector",
            "extractor": {
                "type": "DpathExtractor",
                "field_path": list(stream.collection),
            },
        },
        "paginator": _paginator(stream),
    }

    if stream.parent:
        body[stream.parent.inject] = "{{ stream_partition.parent_id }}"
        retriever["partition_router"] = {
            "type": "SubstreamPartitionRouter",
            "parent_stream_configs": [{
                "type": "ParentStreamConfig",
                "stream": {"$ref": f"#/definitions/streams/{stream.parent.stream}"},
                "parent_key": stream.parent.parent_key,
                "partition_field": "parent_id",
            }],
        }

    manifest: dict[str, Any] = {
        "type": "DeclarativeStream",
        "name": stream.name,
        "primary_key": list(stream.primary_key),
        "retriever": retriever,
        "schema_loader": {
            "type": "InlineSchemaLoader",
            "schema": _schema(connector, stream),
        },
    }
    if stream.incremental:
        manifest["incremental_sync"] = _incremental(stream.incremental)
    return manifest


def connection_specification(connector: BaseConnector) -> JsonSchema:
    """What a workspace has to supply. The token, and almost never anything else.

    Deliberately minimal. The previous HRM manifest required `domain` and
    `version` and templated them into the URL, so every workspace had to know
    Base's hosting layout to connect to it — and a typo produced a connector
    that pointed somewhere else entirely. The host belongs to the connector,
    which ships with the product; the token belongs to the workspace.
    """
    # Both languages travel in the spec. The form reads `title_vi` /
    # `description_vi` when the reader has chosen Vietnamese and falls back to
    # `title` / `description`, which is what an Airbyte image supplies and is
    # therefore English.
    #
    # This used to be Vietnamese only, and the result was a form in two
    # languages at once: the chrome followed the setting, the fields did not,
    # so an English reader had to switch language mid-field to find out what
    # to type.
    #
    # No backticks in either language: the form renders help as plain text, so
    # markdown arrives on screen as punctuation.
    properties: dict[str, Any] = {
        connector.token_field: {
            "type": "string",
            "title": "Access token",
            "title_vi": "Access token",
            "description": (
                f"The API token for {connector.title}, found in that "
                "application's admin area in Base. Each application has its "
                "own: a Workflow token cannot read HRM."
            ),
            "description_vi": (
                f"Token API của {connector.title}, lấy trong phần quản trị "
                "của Base. Mỗi ứng dụng một token riêng: token của Workflow "
                "không đọc được HRM."
            ),
            "airbyte_secret": True,
            "order": 0,
        },
    }
    required = [connector.token_field, "domain"]

    properties["domain"] = {
        "type": "string",
        "title": "Base domain",
        "title_vi": "Tên miền Base",
        # Free text, filled in by the user: tenants live on more installations
        # than we know of (base.vn, base.com.vn, basevn.tech, ...). The
        # pattern only admits a public-looking hostname -- no IP, no
        # localhost, no port or path -- so the field cannot point the
        # connector at an internal address.
        "pattern": DOMAIN_PATTERN,
        "examples": list(connector.domains),
        "description": (
            "Which Base installation this account lives on. base.vn is the "
            "main one; base.com.vn is a separate installation with separate "
            "accounts. A token from one is refused by the other, and that "
            "refusal reads exactly like an expired token — so if a token you "
            "know is correct is still refused, check this field first."
        ),
        "description_vi": (
            "Tài khoản này nằm trên bản Base nào. base.vn là bản chính; "
            "base.com.vn là một bản cài riêng, tài khoản tách biệt. Token của "
            "bản này bị bản kia từ chối, và báo lỗi trông y hệt token hết hạn "
            "— nên nếu token đúng mà vẫn bị từ chối, kiểm tra mục này trước."
        ),
        "order": 1,
    }

    if any(s.incremental for s in connector.streams):
        properties["updated_from"] = {
            "type": "string",
            "title": "Only read records changed since",
            "title_vi": "Chỉ lấy bản ghi thay đổi từ",
            "description": (
                "A moment in epoch seconds. Leave it at 0 to read everything "
                "on the first sync; later syncs continue from where the last "
                "one stopped."
            ),
            "description_vi": (
                "Thời điểm dạng epoch seconds. Để 0 để lần đồng bộ đầu lấy "
                "toàn bộ; các lần sau tự tiếp tục từ chỗ lần trước dừng."
            ),
            "default": "0",
            "examples": ["0"],
            "order": 2,
        }
        properties["lookback_window"] = {
            "type": "string",
            "title": "Re-read this far back each sync",
            "title_vi": "Đọc lùi lại mỗi lần đồng bộ",
            "description": (
                "How far to overlap, as an ISO-8601 duration: PT10M is ten "
                "minutes, PT1H is one hour. PT0S turns it off. "
                "Use it when records go missing even though they were edited: "
                "the sync window runs from the last mark to now, so a record "
                "whose update time falls before that mark but which arrives "
                "late — clock skew between Base's servers and this host is "
                "enough — is never read again. "
                "Only turn it on where the destination writes with Append + "
                "deduplicate: with plain Append the overlap is written a "
                "second time as a duplicate row."
            ),
            "description_vi": (
                "Khoảng thời gian đọc chồng lại, dạng ISO-8601: PT10M là mười "
                "phút, PT1H là một giờ. Để PT0S là tắt. "
                "Dùng khi thấy bản ghi bị thiếu dù đã sửa: cửa sổ đồng bộ chạy "
                "từ mốc lần trước tới hiện tại, nên một bản ghi có thời điểm "
                "cập nhật nằm trước mốc đó nhưng về muộn — lệch giờ giữa máy "
                "chủ Base và máy chạy đồng bộ là đủ — sẽ không bao giờ được "
                "đọc lại. "
                "Chỉ bật khi đích ghi theo chế độ Append + khử trùng lặp: với "
                "Append thuần, phần đọc chồng được ghi thêm một lần nữa thành "
                "bản ghi trùng."
            ),
            "default": "PT0S",
            "examples": ["PT0S", "PT10M", "PT1H"],
            "order": 3,
        }

    # Offered on every Base source, incremental or not: page size decides peak
    # memory in the source container, which is what actually stops a sync on a
    # small host. A deployment used to have no way to change it but to edit the
    # connector's source and carry that patch across every update.
    properties["page_size"] = {
        "type": "string",
        "title": "Records per request",
        "title_vi": "Số bản ghi mỗi lần gọi",
        "description": (
            "Leave it empty to use the connector's own default (500). Lower it "
            "when a sync is killed for running out of memory: one page is held "
            "whole in memory before it is written out, so the larger the "
            "records the smaller the page has to be. "
            "Measured: a Base Work ticket averages about 326 KB, so a page of "
            "500 is about 163 MB — at 100 the memory drops roughly fivefold "
            "and the number of API calls rises fivefold. It only affects "
            "streams whose page size the connector controls."
        ),
        "description_vi": (
            "Để trống là dùng mặc định của connector (500). Hạ xuống khi đồng "
            "bộ bị dừng vì hết bộ nhớ: một trang được giữ nguyên trong bộ nhớ "
            "trước khi ghi ra, nên bản ghi càng to thì trang càng phải nhỏ. "
            "Ví dụ ticket của Base Work trung bình ~326 KB, một trang 500 bản "
            "ghi là ~163 MB — hạ xuống 100 thì bộ nhớ giảm khoảng năm lần, đổi "
            "lại số lần gọi API tăng năm lần. Chỉ có tác dụng với những luồng "
            "mà connector tự điều khiển được cỡ trang."
        ),
        "examples": ["100", "250"],
        "order": 4,
    }

    # One per stream that can be narrowed. An array rather than a
    # comma-separated string: the form renders it as chips, and a list of ids
    # typed into one box is exactly where a stray space or a full-width comma
    # goes unnoticed until a sync reads nothing.
    for offset, stream in enumerate(s for s in connector.streams if s.scope):
        scope = stream.scope
        properties[scope.config_key] = {
            "type": "array",
            "items": {"type": "string"},
            "title": scope.title,
            "title_vi": scope.title_vi,
            "description": scope.description,
            "description_vi": scope.description_vi,
            "order": 5 + offset,
        }
        if scope.examples:
            properties[scope.config_key]["examples"] = list(scope.examples)
        if scope.required:
            # `required` alone would be satisfied by `[]`, which is exactly the
            # value the form sends for a field nobody filled in -- and an empty
            # list is the configuration that syncs nothing.
            properties[scope.config_key]["minItems"] = 1
            required.append(scope.config_key)
        else:
            properties[scope.config_key]["default"] = []

    scope_count = sum(1 for s in connector.streams if s.scope)
    for index, extra in enumerate(connector.config, start=5 + scope_count):
        properties[extra.name] = {
            "type": extra.kind,
            "title": extra.title,
            "description": extra.description,
            "order": index,
        }
        # Only when the connector supplied one. An absent Vietnamese label
        # falls back to the English, which reads better than an empty field.
        if extra.title_vi:
            properties[extra.name]["title_vi"] = extra.title_vi
        if extra.description_vi:
            properties[extra.name]["description_vi"] = extra.description_vi
        if extra.secret:
            properties[extra.name]["airbyte_secret"] = True
        if extra.default is not None:
            properties[extra.name]["default"] = extra.default
        if extra.required:
            required.append(extra.name)

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "title": f"{connector.title} source",
        "required": required,
        "properties": properties,
        "additionalProperties": True,
    }


def _scopes(connector: BaseConnector) -> dict[str, dict[str, str]]:
    """Which config key narrows which stream, and through which request field.

    Travels in the manifest so the engine can apply it without knowing
    anything about Base: the same mechanism works for any declarative
    connector that grows the same option.
    """
    return {
        stream.name: {
            "config_key": stream.scope.config_key,
            "field": stream.scope.field,
        }
        for stream in connector.streams if stream.scope
    }


def compile_manifest(connector: BaseConnector) -> dict[str, Any]:
    """The Airbyte declarative manifest for one Base application.

    Compiled from the Python definition rather than stored as YAML, so the
    definition can be reviewed as code, checked at import time, and shipped
    inside the product with nothing for an operator to copy.
    """
    connector.validate()
    streams = {s.name: _stream_manifest(connector, s) for s in connector.streams}

    # The cheapest stream with no parent — `check` should confirm the token, not
    # crawl the largest table in the account.
    checkable = next(
        (s.name for s in connector.streams if not s.parent and not s.paginate),
        next((s.name for s in connector.streams if not s.parent),
             connector.streams[0].name),
    )

    return {
        "version": MANIFEST_VERSION,
        "type": "DeclarativeSource",
        "check": {"type": "CheckStream", "stream_names": [checkable]},
        "definitions": {"streams": streams},
        "streams": [{"$ref": f"#/definitions/streams/{name}"} for name in streams],
        # Only where a cap has actually been observed; see `rate_limit`.
        **({"api_budget": _api_budget(connector)} if connector.rate_limit else {}),
        # Read by the engine before a sync, which swaps the partition router
        # for the ids a workspace named. Kept under `metadata`, which the
        # Airbyte schema carries as free-form and the CDK ignores.
        **({"metadata": {"appbi_scopes": _scopes(connector)}}
           if any(s.scope for s in connector.streams) else {}),
        "spec": {
            "type": "Spec",
            "connection_specification": connection_specification(connector),
            "documentation_url": connector.docs_url or "https://base.vn",
        },
    }
