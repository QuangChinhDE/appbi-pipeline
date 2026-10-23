# OpenAI Advertising source (`source-openai-ads`)

Read-only connector for the OpenAI Ads Advertiser API
(`https://api.ads.openai.com/v1`). Code: `backend/app/connectors/openai_ads/`.
Status: **BETA**, verified against the runner with a mock of the published API; not yet run against a real ad account.

## Setup

1. You need an OpenAI Advertising account with access to Ads Manager.
2. In OpenAI Ads Manager, create an **Advertiser API key**. Each key reads exactly one ad account.
3. A normal OpenAI Platform API key (the kind used for GPT models) is a **different credential** and will be refused with a 401.
4. In AppBI: Sources → New source → **OpenAI Advertising**. Paste the key into **OpenAI Ads API Key**. It is stored encrypted and never shown again.
5. Optionally set **Start date** (YYYY-MM-DD). Leave it empty to load the last two years. OpenAI keeps at most five years, and older dates are moved forward automatically.
6. Optionally set **Re-read recent days** (0–30, default 7).
7. Click **Test connection**. This calls `GET /ad_account`.
8. Create a pipeline and select the streams you want. For the `*_insights_daily` streams, choose Incremental. The cursor is fixed to `readable_time` by the source.
9. Run the first sync.

## Streams (Phase 1)

| Stream | Endpoint | Sync mode | Primary key | Cursor |
|---|---|---|---|---|
| ad_account | GET /ad_account | Full refresh | id | – |
| campaigns | GET /campaigns | Full refresh | id | – |
| ad_groups | GET /ad_groups?campaign_id= (once per campaign) | Full refresh | id | – |
| ads | GET /ads?ad_group_id= (once per ad group) | Full refresh | id | – |
| account_insights_daily | GET /ad_account/insights, aggregation_level=ad_account | Incremental | ad_account_id, readable_time | readable_time (source-defined) |
| campaign_insights_daily | … aggregation_level=campaign | Incremental | campaign_id, readable_time | readable_time |
| ad_group_insights_daily | … aggregation_level=ad_group | Incremental | ad_group_id, readable_time | readable_time |
| ad_insights_daily | … aggregation_level=ad | Incremental | ad_id, readable_time | readable_time |

- **Parent ids.** `ad_groups` gets `campaign_id`, and `ads` gets `ad_group_id` and `campaign_id`. These are stamped by the connector because the API objects do not carry them.
- **Insight columns:** `id`, `start_time`, `end_time` (unix seconds), `readable_time` (account-local date), `timezone`, the row entity's id and name, and `impressions`, `clicks`, `spend`, `ctr`, `cpc`, `cpm`. Ad rows also carry `campaign_id`.
- **Only documented `fields[]` values are requested.** Each level asks for `{level}.id`, `{level}.name`, `{level}.{metric}`, `metadata.readable_time` and `metadata.timezone`. The one ancestor field is `campaign.id` on ad rows, which the reference's own ad-level example uses.
  - `campaign.id` on ad-group rows and `ad_group.id` on ad rows follow from the documented hierarchy rule but appear in no example, so they are not requested. A refusal would fail the whole sync.
  - To get those relationships, join through `ad_groups.campaign_id` and `ads.ad_group_id`.
- **The key is always present.** The entity id is nullable in the spec. When it is missing, it is recovered from the documented row id (`start=…:end=…:entity_id=<id>`). A row with neither the entity id nor a `readable_time` **fails the sync** and is never written with a null key.
- **Why the cursor is fixed to `readable_time`:** it is the only column in the unit the windows use, the account-local date.
  - `start_time` is a UTC instant that reads as the previous day for accounts east of UTC.
  - `end_time` reads as the next day, which would skip a day on resume.
  - A metric would be parsed as a date and corrupt state.
  - Discover therefore reports `source_defined_cursor=true`, and AppBI does not offer a choice.
- **Values are passed through as OpenAI returns them.** The units are not documented: spend appears to be in account currency, not micros.
- **Currency** is not on insight rows. Join to `ad_account.currency_code`.

## Reporting windows, latency and duplicates

- **Request windows.** Reports are requested in 30-day `date_range` windows of account-local dates; `until` is inclusive. OpenAI applies the account's timezone, so there is no timezone setting.
- **Reporting latency.** The last day requested is **UTC yesterday**, so the current reporting day is never loaded. It arrives on the next sync after it ends, and the following syncs re-read it within the lookback.
- **Start and history bounds.**
  - With no start date, the first day is UTC today − 730 days.
  - Every start, from config or from state minus lookback, is clamped to no earlier than UTC today − 1,824 days. That is inside OpenAI's five-year limit in every timezone.
  - A start date in the future, or today, issues **no** Insights request and loads nothing until that day has passed.
- **Lookback.** Each incremental run restarts `lookback_days` before the last saved date. Re-read days replace earlier copies when the destination is **Append + Deduped** (BigQuery, Postgres) on the composite key above.
- **Append-only destinations** keep the old copy too. Every lookback day appears once per sync, so query the latest row per `(entity id, readable_time)`, by `_airbyte_extracted_at`.

## Errors and limits

- **Not retried:** 401, 403, 404 and 400 fail immediately with a plain message.
- **429:** retried up to 5 times, honouring a numeric `Retry-After`; otherwise exponential backoff.
- **500, 502, 503, 504 and network errors:** retried up to 5 times.
- **Inconsistent pagination fails the sync** rather than truncating:
  - `has_more` without `last_id`
  - `has_more` with an empty page
  - a missing `has_more`
- **A cursor that stops moving** cannot be detected request by request on runner 7.28.2. The runner's stop condition never sees the previous token, and its record filter is given no token. Instead, a record ceiling (`PaginationReset`) applies:
  - 100,000 records per list partition, and 500,000 per 30-day Insights window.
  - When a slice passes the ceiling, the runner restarts it once and then fails. The run shows the runner's generic "Something went wrong in the connector"; the logs say "attempts with the same slice". A loop therefore ends as a failed sync after at most twice the ceiling in records.
  - **Requests before failure** are about 2 × ceiling ÷ rows per looping page. With a ceiling of 20 and 1-row pages, this was measured on the runner at exactly 40 requests.
    - `ads` and the Insights streams are not cached. A loop of full pages costs about 400 requests for ads (500 rows each) and 1,000 for Insights (1,000 rows each).
    - The pathological 1-row page would mean 200,000 or 1,000,000 requests. At the connector's pace of ≤300/min, AppBI's run timeout (`run_timeout_seconds`, 7,200 s) stops it first, at roughly 36,000 requests. The run fails as timed out.
    - `campaigns` and `ad_groups` are also parents of other streams, so the runner caches their responses. A stuck cursor there is replayed from cache: measured at 2 real requests, then CPU only until the ceiling, which takes seconds.
  - **What reaches the destination:** up to twice the ceiling in duplicate records from the looping slice, written by a run that ends **failed**. Under Append + Deduped they collapse onto one key.
  - **A legitimate slice larger than the ceiling** also fails after one restart and is never cut short. A campaign with more than 100,000 ad groups, or an Insights window with more than about 16,600 entity rows per day, cannot sync until the ceiling is raised.
- **Request rate:** requests run one at a time and are paced to ≤300/min. OpenAI's limit is 600/min per endpoint and 1,200/min overall.
- **Page size:** `limit` is fixed at 500 for lists and 1,000 for Insights, sent as a plain request parameter. AppBI's page-size setting only rewrites a declared `page_size`, and this manifest declares none, so the setting cannot push `limit` past the API's maxima.

## Real API verification

**Not yet run against a real ad account (no credential available).** Once a key is available, run a read-only check:

1. Create the source in a dev workspace with the key, then click **Test connection**.
2. Run discover, then a pipeline with all 8 streams into a test Postgres destination, using a start date about 40 days back.
3. Check the following:
   - row counts per stream against Ads Manager
   - `campaign_id` on ad_groups and `ad_group_id`/`campaign_id` on ads
   - no duplicate `(entity id, readable_time)`
   - the second run requests only `last date − lookback`
   - the spend units

## Phase 2 candidates (not implemented)

| Candidate | Endpoint | Analytics value / notes |
|---|---|---|
| conversion_insights_daily | POST /conversions/insights | High. Different semantics: exclusive end, ≤365 days, ≤2,000 rows, no pagination (413 when exceeded). Needs attribution_window_days, view_through_attribution_window_days and attribution_time_basis. A read-only POST. |
| Segmented insights (product, country, device, platform) | GET /ad_account/insights with segments[] (one at a time) | Medium/high. One stream per segment; the key adds the segment value. |
| audit_logs | GET /audit_logs | Medium. Change history with first_id/last_id paging and `ts`. |
| custom_audiences (metadata) | GET /custom_audiences | Low/medium. Read only; never the mutation endpoints. |
| conversion event settings | GET /conversions/event_settings | Low. Configuration reference. |
| serving issues | Embedded `serving_issues` on campaigns, ad groups and ads (`include=serving_issues`) | Medium. No standalone endpoint. |
| feeds / product performance | No feed list endpoint found; product performance comes from segments[]=product | Medium. |
