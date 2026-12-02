"""Income — revenue, and the documents that record it.

Measured 2026-11-23 against `income.base.vn/extapi/v1` (28,580 incomes,
28,486 inflows, 7,546 customers, 186 inflow codes).

How the two document endpoints answer
-------------------------------------

`incomes/last.update` and `inflows/last.update` page their *documents* and
return, beside each page, sibling arrays for just those documents:

    incomes/last.update   incomes, income_item_lines, inflows, payments,
                          estimates, customers, num_items
    inflows/last.update   inflows, inflow_item_lines, incomes, payments,
                          customers, num_items

* `limit` is honoured up to 500; 1000 still returns 500.
* No `page`, `page=0` and `page=1` all return the same first page. Page 2 is
  the second. So numbering starts at 1: starting the paginator at 0 read the
  first page twice on every sync.
* The sibling arrays are not page-sized -- 500 incomes came with 315 payments
  -- so stopping on a short page of payments ended `income_payment` after
  page one. A sibling stream declares no page size and stops on the first
  page that yields nothing; the CDK gives a paginator no way to see the page
  number or the document count, so this is the only stop it can express.
* `updated_from` / `updated_to` filter the documents and their siblings, but
  **not `customers`**: every page of every window returns all 7,546. Read
  per page and appended, that is how a 7,545-customer table reached 62 million
  rows. Customers are therefore read with one call over an empty window and
  `limit=1`, and replaced on every sync.
* `inflowcodes/get` and `inflowcodegroups/get` ignore the time filter (186
  and 7 rows for any window), so they are replaced on every sync too.
* `payments` carry `since` and no `last_update`; their cursor is `since`.

Not read, on purpose: `incomes` inside `inflows/last.update` and `inflows`
inside `incomes/last.update` (the old `inflow_income` / `income_inflow`). They
are the same entities as `income` / `inflow` -- the same schema, no column
linking one side to the other -- reached through the other endpoint.
The links themselves are on the payments (`income_id`, `inflow_id`).

The token travels as `access_token_v2` in the form body. A key needs no
password here.
"""

from __future__ import annotations

from ._shared import BaseConnector, FieldDoc, Incremental, Stream

# Income runs on `extapi/v1`, not `publicapi/v2`. The bounds go in the form
# body and the range has to be closed: `?updated_from=0` is answered
# "Updated from param is required", a lone body `updated_from` "Updated to
# param is required".
_INC = Incremental(end_param="updated_to", inject_into="body_data")
_BY_SINCE = Incremental(field="since", end_param="updated_to", inject_into="body_data")

#: The window both document endpoints require, closed and empty: no document
#: falls in it, while `customers` still comes back whole.
_EMPTY_WINDOW = {
    "updated_from": "{{ now_utc().strftime('%s') }}",
    "updated_to": "{{ now_utc().strftime('%s') }}",
    "limit": "1",
}


#: The money columns both documents share, named once.
_AMOUNT_DOCS = {
    "total": FieldDoc(
        description="The document's total amount.",
        description_vi="Tổng số tiền của chứng từ."),
    "amount_incl": FieldDoc(
        description="The amount including tax.",
        description_vi="Số tiền đã bao gồm thuế."),
    "amount_excl": FieldDoc(
        description="The amount excluding tax.",
        description_vi="Số tiền chưa bao gồm thuế."),
    "amount_tax": FieldDoc(
        description="The tax amount.",
        description_vi="Số tiền thuế."),
    "amount_received": FieldDoc(
        description="The amount received so far.",
        description_vi="Số tiền đã thu được đến hiện tại."),
    "tax": FieldDoc(
        description="Tax applied to the document.",
        description_vi="Thuế áp dụng cho chứng từ."),
    "customer_id": FieldDoc(
        description="Id of the customer the document is for.",
        description_vi="Id khách hàng của chứng từ."),
    "reference": FieldDoc(
        description="An external reference for the document.",
        description_vi="Mã tham chiếu bên ngoài của chứng từ."),
}


def _document(name: str, collection: str, *, source: str,
              incremental: Incremental = _INC,
              fields: dict[str, str] | None = None,
              field_docs: dict[str, FieldDoc] | None = None,
              note: str = "") -> Stream:
    """An array of a document endpoint.

    The documents themselves page normally: a short page is the last. A
    sibling array is not page-sized, so for it no page size is declared and
    `limit` rides in the body as a plain field: the CDK then stops on the
    first page that yields nothing, which is only past the last document.
    """
    if collection == source:
        paging: dict = {"first_page": 1}
    else:
        paging = {"first_page": 1, "page_size_field": None, "body": {"limit": "500"}}
    return Stream(
        name=name, path=f"{source}/last.update",
        collection=("data", collection),
        primary_key=("id",), incremental=incremental,
        fields=fields or {}, field_docs=field_docs or {}, note=note, **paging,
    )


def _customers(name: str, source: str) -> Stream:
    return Stream(
        name=name, path=f"{source}/last.update",
        collection=("data", "customers"),
        paginate=False, body=dict(_EMPTY_WINDOW),
        fields={"name": "string"},
        note="Every customer, in one call. The time filter does not apply "
             "to customers, so this is a full read on every sync.",
    )


INCOME = BaseConnector(
    app="income",
    title="Base Income",
    summary="Revenue documents, money received, and the reference data around them.",
    summary_vi="Chứng từ doanh thu, tiền đã thu, và dữ liệu danh mục đi kèm.",
    url_base="https://income.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/26402107/2s9YsGiYxE",
    streams=(
        # ── the two documents ───────────────────────────────────────────────
        _document("income", "incomes", source="incomes",
                  fields={"name": "string", "customer_id": "string",
                          "total": "number", "status": "string"},
                  field_docs={
                      **_AMOUNT_DOCS,
                      "income_type_id": FieldDoc(
                          description="Id of the income type.",
                          description_vi="Id loại doanh thu."),
                      "income_value": FieldDoc(
                          description="The income value of the document.",
                          description_vi="Giá trị doanh thu của chứng từ."),
                      "inflow_code_id": FieldDoc(
                          description="Id of the inflow code the document is classified under.",
                          description_vi="Id mã dòng tiền mà chứng từ được phân loại."),
                      "revenue_unit_id": FieldDoc(
                          description="Id of the revenue unit the document belongs to.",
                          description_vi="Id đơn vị doanh thu mà chứng từ thuộc về."),
                      "due_date": FieldDoc(
                          description="The document's due date.",
                          description_vi="Ngày đến hạn của chứng từ."),
                      "record_date": FieldDoc(
                          description="The date the document was recorded.",
                          description_vi="Ngày ghi nhận chứng từ."),
                      "to_be_received": FieldDoc(
                          description="The amount still to be received.",
                          description_vi="Số tiền còn phải thu."),
                      "salesperson": FieldDoc(
                          description="The salesperson credited with the document.",
                          description_vi="Nhân viên kinh doanh được ghi nhận cho chứng từ."),
                      "sale_type": FieldDoc(
                          description="The sale type of the document.",
                          description_vi="Loại bán hàng của chứng từ."),
                  },
                  note="Revenue documents."),
        _document("inflow", "inflows", source="inflows",
                  fields={"name": "string", "customer_id": "string",
                          "total": "number", "status": "string"},
                  field_docs={
                      **_AMOUNT_DOCS,
                      "inflow_type_id": FieldDoc(
                          description="Id of the inflow type.",
                          description_vi="Id loại dòng tiền."),
                      "inflow_code_id": FieldDoc(
                          description="Id of the inflow code the document is classified under.",
                          description_vi="Id mã dòng tiền mà chứng từ được phân loại."),
                      "receive_date": FieldDoc(
                          description="The date the money was received.",
                          description_vi="Ngày nhận được tiền."),
                      "amount_unused": FieldDoc(
                          description="The received amount not yet allocated.",
                          description_vi="Số tiền đã nhận nhưng chưa phân bổ."),
                      "revenue_amount": FieldDoc(
                          description="The portion recognised as revenue.",
                          description_vi="Phần được ghi nhận là doanh thu."),
                  },
                  note="Cash inflows."),

        # ── their line-level detail ─────────────────────────────────────────
        _document("income_item_line", "income_item_lines", source="incomes",
                  fields={"income_id": "string", "amount": "number"},
                  note="Line items. The grain most revenue reporting needs."),
        _document("inflow_item_line", "inflow_item_lines", source="inflows",
                  fields={"inflow_id": "string", "amount": "number"}),
        _document("income_payment", "payments", source="incomes", incremental=_BY_SINCE,
                  fields={"income_id": "string", "amount": "number"},
                  note="Payments against an income document; they link an "
                       "income to the inflow that paid it."),
        _document("inflow_payment", "payments", source="inflows", incremental=_BY_SINCE,
                  fields={"inflow_id": "string", "amount": "number"}),
        _document("income_estimate", "estimates", source="incomes",
                  fields={"income_id": "string", "amount": "number"}),

        # ── parties ─────────────────────────────────────────────────────────
        # Both endpoints return the same customers; each stream is kept so a
        # pipeline that selected either keeps working.
        _customers("income_customer", "incomes"),
        _customers("inflow_customer", "inflows"),

        # ── reference data: short, unfiltered, replaced on every sync ──────
        Stream(
            name="inflow_code", path="inflowcodes/get",
            collection=("data", "inflow_codes"),
            paginate=False, fields={"name": "string", "code": "string"},
        ),
        Stream(
            name="inflow_code_group", path="inflowcodegroups/get",
            collection=("data", "inflow_code_groups"),
            paginate=False, fields={"name": "string"},
        ),
        Stream(
            name="revenue_unit", path="revenueunits/get",
            collection=("data", "revenue_units"),
            paginate=False, fields={"name": "string"},
        ),
        Stream(
            name="revenue_center", path="revenuecenters/get",
            collection=("data", "revenue_centers"),
            paginate=False, fields={"name": "string"},
        ),
    ),
)
