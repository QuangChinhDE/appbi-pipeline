"""Base CRM - Deals, which speaks a different dialect from every other app.

Ported from the reviewed `base_crm_sale` contract and the published Postman
collection, then checked endpoint by endpoint against the live API. Every
claim below is a measurement, not a reading of the YAML -- which turned out to
be wrong in several places.

Four dialect differences
------------------------

* **The token field is `access_token`,** not `access_token_v2`; the other name
  is refused.
* **A password travels with every request.** Base CRM authenticates with a
  token *and* an account password on each call. A second secret, not a login.
* **The host is shared, not per-app.** Everything else lives at
  `<app>.base.com.vn`; the CRM is `apis.basecrm.vn/sales/v1/`, also answering
  as `apis.base.vn` -- the same backend under two names. `basecrmdemo.base.vn`
  is the web UI and returns an HTML login page.
* **Paging starts at 1 and must be sent on the first request.** Starting at 0
  returns page one twice.

Incremental works server-side, but only on a closed range
---------------------------------------------------------

`last_update_stime` / `last_update_etime` on `pipeline/deals`, `account/list`
and `contact/list` are applied -- **when both bounds arrive together**. A lone
`last_update_stime` set to the year 2030 returns all 65 deals of a pipeline;
the same value paired with an `etime` returns 0. That single-parameter probe is
what made these endpoints look like they ignored the filter, and the mistake
was visible in the runs: the streams reduced 5,583 -> 263, 957 -> 36 and
1,317 -> 27 on the second sync while the connector had no client-side filtering
compiled in at all. Server-side was the only thing that could have done it.

`pipeline/get.logs` is the same shape under different names, `stime`/`etime`.
Its timestamp field is `since`, not `last_update`, and its records carry no
`last_update` at all -- so the cursor field differs from every other stream.

`deal/get.activities` is the one true exception: no time filter under any name,
paired or not. It keeps a cursor, sends nothing, and filters on the way out.
See `_INC_FEED`.

What the YAML got wrong, and what is left out
---------------------------------------------

The source YAML hardcoded one tenant's ids -- `service_id: '248'` for contacts
and `['680', '211']` for accounts -- which fail for anybody else with
`INVALID_CONTACT_SERVICE`. They are not needed: `account/service/all` and
`contact/service/all` list them from the token alone (29 and 22 here), so the
services are a stream and everything under them is a substream.

Three documented endpoints are deliberately not shipped:

* `pipeline/get.stages` returns exactly what `pipeline.cached_stages` already
  carries. Compared field by field across twenty pipelines: the only
  difference is `token`, which is a per-response value and not data. A
  separate stream would be 270 extra requests per sync for rows the reader
  already has.
* `pipeline/get.segments` is the same story against `pipeline.cached_segments`
  -- identical on all fifteen pipelines checked, once `token` is ignored.
* `account/get.activities` and `contact/get.activities` answer with the plain
  string `Function 1 is deprecated`. Not JSON, not an error code: retired.

`deal_activity` replaces the webhook
------------------------------------

The YAML routed deal feeds through `https://n8n.base-datateam.com/webhook/...`
with a hardcoded `user_id`, because the substream could not be expressed. It
can: `deal/get.activities` takes a deal id and returns `feeds`, and `user_id`
turns out to be optional -- the same six records come back with and without
it. So the third-party hop is gone.

It is the expensive stream. One request per deal, measured at 0.35s, and this
tenant has 5,582 deals: roughly half an hour of API calls per sync, every
sync, because a substream iterates every parent id regardless of the parent's
cursor (see `Parent`). Enabling `incremental_dependency` would cut that
twentyfold and is **not safe here**: of 121 deals carrying feeds, 46 have a
feed newer than the deal itself, by up to two days. Those deals would drop out
of the partition list and their newest activity would stop arriving. Leave the
stream selectable and let a workspace decide whether it wants the cost.
"""

from __future__ import annotations

from ._shared import BaseConnector, ConfigField, FieldDoc, Incremental, Parent, Stream

#: The CRM hosts, primary first.
#
# `basecrm.vn` and `base.vn` answer identically -- measured -- so which of the
# two leads is a matter of the default being the one most customers are on.
#
# `base.com.vn` is here because leaving it out meant a customer on that
# installation could not select it at all: the field is an enum, so the two
# CRM connectors were the only ones in the package with no route to the second
# installation. The host follows the same `apis.{domain}` shape as the other
# two and is the one value in this tuple nobody has confirmed against a live
# account -- it is offered rather than defaulted, so selecting it is a
# deliberate act by somebody who knows their installation.
DOMAINS = ("base.vn", "basecrm.vn", "base.com.vn")

#: A closed range in the body, like Income and unlike the older applications.
#: Both bounds are required for the server to filter at all -- see the module
#: docstring.
_INC = Incremental(param="last_update_stime", end_param="last_update_etime",
                   inject_into="body_data")

#: Same server-side filtering, different parameter names and a different field.
#:
#: `pipeline/get.logs` takes `stime`/`etime` rather than the `last_update_*`
#: pair, and its records carry no `last_update` at all -- the timestamp is
#: `since`, epoch seconds -- so the cursor field differs from every other
#: stream here. It matters most of any stream: an audit log only ever grows,
#: and this one dropped from 1,389 rows to 0 on an unchanged second sync.
_INC_LOG = Incremental(field="since", param="stime", end_param="etime",
                       inject_into="body_data")

#: Track a cursor, filter on the way out, send nothing.
#:
#: `deal/get.activities` documents exactly two parameters, `id` and `user_id`.
#: It has no time filter: `last_update_stime`, `stime` and `since_stime` were
#: each probed alone and as a closed pair, and all six probes returned the full
#: 16 records. Sending an invented parameter name would be noise now and a trap
#: later, so nothing is sent.
#:
#: `client_side=True` is what makes the cursor mean something anyway. Without
#: it a declared cursor is a label with nothing behind it -- the stream saved
#: 5,583 partitions of state and re-emitted the identical 3,970 rows on the
#: next sync, because the CDK only filters records when this flag is set.
_INC_FEED = Incremental(param="last_update_stime", end_param="last_update_etime",
                        inject_into="body_data", send_request_options=False,
                        client_side=True)

CRM = BaseConnector(
    app="crm",
    # Named for the half of Base CRM it covers. Leads is a separate
    # application with its own token, its own password and its own path root,
    # and ships as `source-base-crm-leads`. The key stays `source-base-crm`:
    # renaming it would orphan every source already built on it.
    title="Base CRM - Deals",
    summary="Sales pipelines, deals, accounts and contacts, per service. Leads live in the Base CRM - Leads connector.",
    summary_vi="Pipeline bán hàng, deal, khách hàng và liên hệ theo từng dịch "
                "vụ. Phần Lead nằm ở connector Base CRM - Leads.",
    url_base="https://apis.{domain}/sales/v1/",
    docs_url="https://basecrm-standard.apidocs.rework.site/",
    token_field="access_token",
    # The reviewed contract is filed as `base_crm_sale.yaml`.
    schema_app="crm_sale",
    domains=DOMAINS,
    config=(
        ConfigField(
            name="password",
            title="Account password",
            title_vi="Mật khẩu tài khoản",
            description=(
                "Base CRM wants both the token and the account password on "
                "every call. This is a second secret, not a login step."
            ),
            description_vi=(
                "Base CRM yêu cầu cả token lẫn mật khẩu tài khoản trong mỗi "
                "lần gọi. Đây là bí mật thứ hai, không phải bước đăng nhập."
            ),
            required=True, secret=True, send_in_body=True,
        ),
    ),
    streams=(
        # ── roots ────────────────────────────────────────────────────────
        Stream(
            # `pipeline/all` ignores `page`/`limit` and every time filter: it
            # returned all 270 records for this tenant whatever it was sent.
            # Declaring pagination here would describe a filter the server does
            # not apply, which reads as a product bug the first time somebody
            # counts rows.
            name="pipeline", path="pipeline/all", collection=("pipelines",),
            paginate=False,
            fields={"name": "string", "last_update": "string"},
            note="Every sales pipeline, with its stages and segments already in "
                 "cached_stages / cached_segments.",
        ),
        Stream(
            name="account_service", path="account/service/all",
            collection=("account_services",), paginate=False,
            fields={"name": "string"},
            note="The customer-service catalogue. Parent of account and "
                 "account_segment -- thay cho service_id hardcode.",
        ),
        Stream(
            name="contact_service", path="contact/service/all",
            collection=("contact_services",), paginate=False,
            fields={"name": "string"},
            note="The contact-service catalogue. Parent of contact and "
                 "contact_segment.",
        ),

        # ── under a pipeline ─────────────────────────────────────────────
        Stream(
            name="deal", path="pipeline/deals", collection=("deals",),
            parent=Parent(stream="pipeline", inject="id"),
            incremental=_INC, page_size=1000,
            first_page=1, page_on_first_request=True,
            fields={"name": "string", "account_id": "string",
                    "contact_id": "string", "value": "number",
                    "stage_id": "string", "status": "string",
                    "last_update": "string"},
            field_docs={
                "value": FieldDoc(
                    description="The monetary value of the deal.",
                    description_vi="Giá trị tiền của cơ hội bán hàng (deal)."),
                "currency_id": FieldDoc(
                    description="Id of the currency the deal's value is in.",
                    description_vi="Id loại tiền tệ của giá trị deal."),
                "pipeline_id": FieldDoc(
                    description="Id of the pipeline the deal belongs to.",
                    description_vi="Id pipeline mà deal thuộc về."),
                "stage_id": FieldDoc(
                    description="Id of the deal's current stage in its pipeline.",
                    description_vi="Id giai đoạn hiện tại của deal trong pipeline."),
                "stage_start": FieldDoc(
                    description="When the deal entered its current stage, as a Unix timestamp.",
                    description_vi="Thời điểm deal vào giai đoạn hiện tại, dạng Unix timestamp."),
                "account_id": FieldDoc(
                    description="Id of the customer account the deal is with.",
                    description_vi="Id khách hàng (account) của deal."),
                "account_name": FieldDoc(
                    description="Name of the customer account the deal is with.",
                    description_vi="Tên khách hàng (account) của deal."),
                "contact_id": FieldDoc(
                    description="Id of the primary contact on the deal.",
                    description_vi="Id người liên hệ chính của deal."),
                "contact_name": FieldDoc(
                    description="Name of the primary contact on the deal.",
                    description_vi="Tên người liên hệ chính của deal."),
                "expected_close": FieldDoc(
                    description="Expected close date of the deal, as a Unix timestamp.",
                    description_vi="Ngày dự kiến chốt deal, dạng Unix timestamp."),
                "expected_deadline": FieldDoc(
                    description="Expected deadline for the deal, as a Unix timestamp.",
                    description_vi="Hạn chót dự kiến của deal, dạng Unix timestamp."),
                "closed_at": FieldDoc(
                    description="When the deal was closed, as a Unix timestamp.",
                    description_vi="Thời điểm deal được chốt, dạng Unix timestamp."),
                "prob": FieldDoc(
                    description="The deal's win probability.",
                    description_vi="Xác suất thắng của deal."),
                "failed_reason_id": FieldDoc(
                    description="Id of the reason the deal was lost, if it was.",
                    description_vi="Id lý do deal thất bại, nếu có."),
                "overview": FieldDoc(
                    description="A short overview of the deal.",
                    description_vi="Mô tả tổng quan ngắn về deal."),
                "product_ids": FieldDoc(
                    description="Ids of the products attached to the deal.",
                    description_vi="Danh sách id sản phẩm gắn với deal."),
                "market_id": FieldDoc(
                    description="Id of the market the deal belongs to.",
                    description_vi="Id thị trường mà deal thuộc về."),
                "starred": FieldDoc(
                    description="Whether the deal is starred.",
                    description_vi="Deal có được đánh dấu sao hay không."),
                "num_calls": FieldDoc(
                    description="Number of calls logged against the deal.",
                    description_vi="Số cuộc gọi đã ghi nhận cho deal."),
                "num_mails": FieldDoc(
                    description="Number of emails logged against the deal.",
                    description_vi="Số email đã ghi nhận cho deal."),
                "num_meetings": FieldDoc(
                    description="Number of meetings logged against the deal.",
                    description_vi="Số cuộc họp đã ghi nhận cho deal."),
                "num_notes": FieldDoc(
                    description="Number of notes logged against the deal.",
                    description_vi="Số ghi chú đã ghi nhận cho deal."),
            },
            note="Deals, read per pipeline.",
        ),
        Stream(
            name="pipeline_log", path="pipeline/get.logs", collection=("logs",),
            parent=Parent(stream="pipeline", inject="id"),
            incremental=_INC_LOG,
            page_size=1000, first_page=1, page_on_first_request=True,
            fields={"action": "string", "user_id": "string", "since": "integer"},
            note="A pipeline's change log: who changed what, and when. "
                 "Filtered incrementally by `since` on the server -- the one CRM "
                 "stream where incremental saves API calls.",
        ),

        # ── under a deal ─────────────────────────────────────────────────
        Stream(
            # A grandchild: deal is itself a substream of pipeline. `user_id`
            # is documented but optional -- verified, same records without it
            # -- so it is not asked of the workspace.
            name="deal_activity", path="deal/get.activities",
            collection=("feeds",),
            parent=Parent(stream="deal", inject="id"),
            incremental=_INC_FEED,
            paginate=False,
            fields={"content": "string", "metatype": "string",
                    "last_update": "string"},
            note="The activity feed of each deal. Expensive: one call per "
                 "deal, about 30 minutes a sync at 5,500 deals.",
        ),

        # ── under an account service ─────────────────────────────────────
        Stream(
            name="account", path="account/list", collection=("accounts",),
            parent=Parent(stream="account_service", inject="service_id"),
            incremental=_INC, page_size=1000,
            first_page=1, page_on_first_request=True,
            fields={"name": "string", "service_id": "string",
                    "status": "string", "last_update": "string"},
            field_docs={
                "service_id": FieldDoc(
                    description="Id of the customer service this account belongs to.",
                    description_vi="Id dịch vụ khách hàng mà account này thuộc về."),
                "stage_id": FieldDoc(
                    description="Id of the account's current stage.",
                    description_vi="Id giai đoạn hiện tại của account."),
                "value": FieldDoc(
                    description="The account's value.",
                    description_vi="Giá trị của account."),
                "currency_id": FieldDoc(
                    description="Id of the currency the account's value is in.",
                    description_vi="Id loại tiền tệ của giá trị account."),
                "segments": FieldDoc(
                    description="Ids of the segments the account belongs to.",
                    description_vi="Danh sách id phân khúc mà account thuộc về."),
                "market_id": FieldDoc(
                    description="Id of the market the account belongs to.",
                    description_vi="Id thị trường mà account thuộc về."),
                "labels": FieldDoc(
                    description="Labels applied to the account.",
                    description_vi="Các nhãn gắn cho account."),
                "num_calls": FieldDoc(
                    description="Number of calls logged against the account.",
                    description_vi="Số cuộc gọi đã ghi nhận cho account."),
                "num_mails": FieldDoc(
                    description="Number of emails logged against the account.",
                    description_vi="Số email đã ghi nhận cho account."),
                "num_meetings": FieldDoc(
                    description="Number of meetings logged against the account.",
                    description_vi="Số cuộc họp đã ghi nhận cho account."),
                "num_notes": FieldDoc(
                    description="Number of notes logged against the account.",
                    description_vi="Số ghi chú đã ghi nhận cho account."),
            },
            note="Customers, read per service. service_id is required, "
                 "whatever the documentation says.",
        ),
        Stream(
            name="account_segment", path="account/service/get.segments",
            collection=("account_segments",),
            parent=Parent(stream="account_service", inject="service_id"),
            paginate=False,
            fields={"name": "string", "service_id": "string"},
            note="Segments within one customer service.",
        ),

        # ── under a contact service ──────────────────────────────────────
        Stream(
            name="contact", path="contact/list", collection=("contacts",),
            parent=Parent(stream="contact_service", inject="service_id"),
            incremental=_INC, page_size=1000,
            first_page=1, page_on_first_request=True,
            fields={"name": "string", "service_id": "string",
                    "last_update": "string"},
            field_docs={
                "first_name": FieldDoc(
                    description="The contact's given name.",
                    description_vi="Tên của người liên hệ."),
                "last_name": FieldDoc(
                    description="The contact's family name.",
                    description_vi="Họ của người liên hệ."),
                "prefix": FieldDoc(
                    description="The contact's name prefix (title of address).",
                    description_vi="Tiền tố tên/xưng hô của người liên hệ."),
                "title": FieldDoc(
                    description="The contact's job title.",
                    description_vi="Chức danh công việc của người liên hệ."),
                "service_id": FieldDoc(
                    description="Id of the contact service this contact belongs to.",
                    description_vi="Id dịch vụ liên hệ mà người này thuộc về."),
                "account_id": FieldDoc(
                    description="Id of the customer account the contact belongs to.",
                    description_vi="Id khách hàng (account) mà người liên hệ thuộc về."),
                "account_name": FieldDoc(
                    description="Name of the customer account the contact belongs to.",
                    description_vi="Tên khách hàng (account) mà người liên hệ thuộc về."),
                "stage_id": FieldDoc(
                    description="Id of the contact's current stage.",
                    description_vi="Id giai đoạn hiện tại của người liên hệ."),
                "segments": FieldDoc(
                    description="Ids of the segments the contact belongs to.",
                    description_vi="Danh sách id phân khúc mà người liên hệ thuộc về."),
                "emails": FieldDoc(
                    description="All email addresses recorded for the contact.",
                    description_vi="Tất cả địa chỉ email đã ghi nhận của người liên hệ."),
                "phones": FieldDoc(
                    description="All phone numbers recorded for the contact.",
                    description_vi="Tất cả số điện thoại đã ghi nhận của người liên hệ."),
                "labels": FieldDoc(
                    description="Labels applied to the contact.",
                    description_vi="Các nhãn gắn cho người liên hệ."),
                "num_calls": FieldDoc(
                    description="Number of calls logged against the contact.",
                    description_vi="Số cuộc gọi đã ghi nhận cho người liên hệ."),
                "num_mails": FieldDoc(
                    description="Number of emails logged against the contact.",
                    description_vi="Số email đã ghi nhận cho người liên hệ."),
                "num_meetings": FieldDoc(
                    description="Number of meetings logged against the contact.",
                    description_vi="Số cuộc họp đã ghi nhận cho người liên hệ."),
                "num_notes": FieldDoc(
                    description="Number of notes logged against the contact.",
                    description_vi="Số ghi chú đã ghi nhận cho người liên hệ."),
            },
            note="Contacts, read per service.",
        ),
        Stream(
            name="contact_segment", path="contact/service/get.segments",
            collection=("contact_segments",),
            parent=Parent(stream="contact_service", inject="service_id"),
            paginate=False,
            fields={"name": "string", "service_id": "string"},
            note="Segments within one contact service.",
        ),
    ),
)
