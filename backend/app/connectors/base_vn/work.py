"""WeWork, Service, Payroll — the applications built on parent/child endpoints.

All three share a shape: a small list of containers, then per-container calls
for the rows inside them. Getting the parent right matters more here than
anywhere else, because the parent decides how much of the account is visible at
all.
"""

from __future__ import annotations

from ._shared import BaseConnector, FieldDoc, Incremental, Parent, Scope, Stream

# ── WeWork ───────────────────────────────────────────────────────────────────
#
# The old manifest had a hardcoded project id in the request body:
#
#     "project": { "path": "project/get.full", "body": {"id": "131471"} }
#
# So the `project` stream returned exactly one project -- somebody's test
# project, baked into the connector -- and `task`, `topic`, `tasklist` and
# `milestone` all hung off it. Every WeWork sync, for every customer, read one
# project's worth of data and reported success. The spec even declared a
# `project_id` config field that the body ignored.
#
# `project/list` exists (confirmed by probe) and the old manifest never used it.
# It is the parent this connector should always have had: list the projects,
# then read each one.

WEWORK = BaseConnector(
    app="wework",
    title="Base WeWork",
    summary="Projects, tasks, and the structures around them.",
    summary_vi="Dự án, công việc, và các cấu trúc quanh chúng.",
    url_base="https://wework.{domain}/extapi/v3/",
    docs_url="https://documenter.getpostman.com/view/1345096/SztA68Az",
    streams=(
        Stream(
            # Full refresh, and the reason is that incremental would buy
            # nothing here rather than that it would break something.
            #
            # `project/list` does honour `updated_from` and every project
            # carries `last_update`, so this could filter server-side. But
            # `project` is also the partition parent of `task`, `topic`,
            # `tasklist` and `milestone`, and `SubstreamPartitionRouter` reads
            # the parent independently of the parent's own cursor -- measured
            # on `workflow`, where the parent stream is incremental and emits
            # one record per sync while the child still receives all twenty
            # partitions and reads all 103 stages. So the full list is fetched
            # for partitioning either way; making this stream incremental would
            # save 55 emitted rows and not one API call.
            name="project", path="project/list", collection=("projects",),
            page_size_field="items_per_page",
            fields={"name": "string"},
            field_docs={
                "dept_id": FieldDoc(
                    description="Id of the department the project belongs to.",
                    description_vi="Id phòng ban mà dự án thuộc về."),
                "category": FieldDoc(
                    description="The project's category.",
                    description_vi="Phân loại của dự án."),
                "percent_completion": FieldDoc(
                    description="The project's completion percentage.",
                    description_vi="Phần trăm hoàn thành của dự án."),
                "stage": FieldDoc(
                    description="The project's current stage.",
                    description_vi="Giai đoạn hiện tại của dự án."),
                "privacy": FieldDoc(
                    description="The project's privacy setting.",
                    description_vi="Thiết lập riêng tư của dự án."),
                "task_duration": FieldDoc(
                    description="Total planned duration of the project's tasks.",
                    description_vi="Tổng thời lượng dự kiến của các công việc trong dự án."),
                "tags": FieldDoc(
                    description="Tags applied to the project.",
                    description_vi="Các thẻ gắn cho dự án."),
                "keywords": FieldDoc(
                    description="Search keywords indexed for the project.",
                    description_vi="Từ khóa tìm kiếm được lập chỉ mục cho dự án."),
            },
            note="Every project in the account. Replaces a stream that read "
                 "one hardcoded project id.",
        ),
        Stream(
            name="dept", path="dept/list", collection=("depts",),
            paginate=False,
            fields={"name": "string"},
            note="Departments.",
        ),
        Stream(
            # `task/list` (extapi/v3) reads every task in the workspace in one
            # walk, ordered by `last_update` ascending, and pages by keyset:
            # each response carries `last_id` / `last_update`, sent back for
            # the next page until `is_remain` is false. It replaced one
            # `task/project` call per project. It takes no project filter
            # (project_id / id / project / pid ignored, measured 2026-11-11),
            # so "only these projects" no longer applies; `project_id` is on
            # every record. `limit` is capped at 500 by the server.
            name="task", path="task/list", collection=("tasks",),
            keyset=("last_id", "last_update"),
            body={"sort": "last_update"},
            incremental=Incremental(field="last_update", param="updated_from", client_side=True),
            fields={"name": "string", "project_id": "string",
                    "status": "string", "assignee_id": "string"},
            field_docs={
                "project_id": FieldDoc(
                    description="Id of the project the task belongs to.",
                    description_vi="Id dự án mà công việc thuộc về."),
                "assignee_id": FieldDoc(
                    description="Id of the user the task is assigned to.",
                    description_vi="Id người dùng được giao công việc."),
                "parent_id": FieldDoc(
                    description="Id of the parent task, when this is a subtask.",
                    description_vi="Id công việc cha, khi đây là công việc con."),
                "milestone_id": FieldDoc(
                    description="Id of the milestone the task is attached to.",
                    description_vi="Id cột mốc mà công việc gắn vào."),
                "tasklist_id": FieldDoc(
                    description="Id of the tasklist the task belongs to.",
                    description_vi="Id danh sách công việc mà công việc thuộc về."),
                "deadline": FieldDoc(
                    description="The task's deadline, as a Unix timestamp.",
                    description_vi="Hạn chót của công việc, dạng Unix timestamp."),
                "start_time": FieldDoc(
                    description="When the task is scheduled to start, as a Unix timestamp.",
                    description_vi="Thời điểm công việc dự kiến bắt đầu, dạng Unix timestamp."),
                "completed_time": FieldDoc(
                    description="When the task was completed, as a Unix timestamp.",
                    description_vi="Thời điểm công việc được hoàn thành, dạng Unix timestamp."),
                "complete": FieldDoc(
                    description="Whether the task is complete.",
                    description_vi="Công việc đã hoàn thành hay chưa."),
                "started": FieldDoc(
                    description="Whether the task has started.",
                    description_vi="Công việc đã bắt đầu hay chưa."),
                "important": FieldDoc(
                    description="Whether the task is flagged important.",
                    description_vi="Công việc có được đánh dấu quan trọng hay không."),
                "urgent": FieldDoc(
                    description="Whether the task is flagged urgent.",
                    description_vi="Công việc có được đánh dấu khẩn cấp hay không."),
                "content_short": FieldDoc(
                    description="A shortened form of the task's content.",
                    description_vi="Dạng rút gọn của nội dung công việc."),
                "score": FieldDoc(
                    description="The task's score.",
                    description_vi="Điểm số của công việc."),
                "duration": FieldDoc(
                    description="The task's planned duration.",
                    description_vi="Thời lượng dự kiến của công việc."),
                "logged_duration": FieldDoc(
                    description="The duration logged against the task.",
                    description_vi="Thời lượng đã ghi nhận cho công việc."),
                "tags": FieldDoc(
                    description="Tags applied to the task.",
                    description_vi="Các thẻ gắn cho công việc."),
                "keywords": FieldDoc(
                    description="Search keywords indexed for the task.",
                    description_vi="Từ khóa tìm kiếm được lập chỉ mục cho công việc."),
            },
            note="Tasks across the workspace, keyset-paged. The fact table.",
        ),
        Stream(
            name="topic", path="topic/list", collection=("topics",),
            parent=Parent(stream="project", inject="id"),
            page_size_field="per_page",
            fields={"name": "string", "project_id": "string"},
            note="Discussion topics attached to a project.",
        ),
        Stream(
            name="tasklist", path="project/get.full", collection=("tasklists",),
            parent=Parent(stream="project", inject="id"),
            paginate=False,
            fields={"name": "string", "project_id": "string"},
            note="`project/get.full` returns the project with its tasklists "
                 "and milestones nested; both are extracted from the same "
                 "call per project.",
        ),
        Stream(
            name="milestone", path="project/get.full", collection=("milestones",),
            parent=Parent(stream="project", inject="id"),
            primary_key=("id",), paginate=False,
            fields={"name": "string", "project_id": "string"},
            note="Milestones. Had no primary key before.",
        ),
    ),
)


# ── Service ──────────────────────────────────────────────────────────────────

SERVICE = BaseConnector(
    app="service",
    title="Base Service",
    summary="Service desks, their handling stages, and every ticket raised against them.",
    summary_vi="Các hàng dịch vụ, giai đoạn xử lý, và toàn bộ ticket gửi tới.",
    url_base="https://service.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/24787730/2sB2cYcfdo",
    streams=(
        Stream(
            name="service", path="service/get.all", collection=("services",),
            paginate=False, body={"limit": "500"},
            fields={"name": "string"},
            note="The service desks. Parent of stages and tickets.",
        ),
        Stream(
            name="group", path="group/get.all", collection=("groups",),
            paginate=False, body={"limit": "500"},
            fields={"name": "string"},
            note="Service groups.",
        ),
        Stream(
            name="compound", path="compound/get.all",
            collection=("compound_blocks",), paginate=False,
            fields={"name": "string"},
            note="Compound blocks.",
        ),
        Stream(
            name="stage", path="service/get.stages", collection=("stages",),
            parent=Parent(stream="service", inject="service_id"),
            paginate=False,
            fields={"name": "string", "service_id": "string"},
            note="Stages of each service desk.",
        ),
        # The old manifest had this stream twice: once as `ticket` and once as
        # `test`, identical in path, extractor, parent and cursor. Every sync
        # crawled every ticket in the account twice and wrote them to two
        # tables. `test` is gone.
        Stream(
            name="ticket", path="ticket/get.all", collection=("tickets",),
            parent=Parent(stream="service", inject="service_id"),
            # Left empty this reads every service desk, which is what the
            # parent router above does. Measured: `ticket/get.all` without a
            # `service_id` answers INVALID_SERVICE_ID, so "all" cannot be one
            # unfiltered call -- it is one call per desk either way. Naming
            # two desks out of forty therefore replaces forty requests with
            # two, and the memory that came with them.
            scope=Scope(
                config_key="service_ids",
                field="service_id",
                title="Only these service desks",
                title_vi="Chỉ những hàng dịch vụ này",
                description=(
                    "Leave it empty to read tickets from every service desk. "
                    "Add the id of a desk to read only that one — the ids are "
                    "in the `service` table this connector also syncs."
                ),
                description_vi=(
                    "Để trống là lấy ticket của tất cả hàng dịch vụ. Thêm id "
                    "của hàng nào thì chỉ lấy hàng đó — id nằm trong bảng "
                    "`service` mà chính connector này cũng đồng bộ."
                ),
            ),
            primary_key=("id",),
            # `last_update_from` rather than `updated_from`: Service is the
            # one application that spells the filter differently.
            #
            # The server rounds that filter down to the start of its day in
            # +07. Measured against a live tenant: with max(last_update) at
            # 2026-09-09 14:41:52 +07, every threshold up to 23:59:59 that day
            # returned the same eight records, and 00:00:00 the next day
            # returned none. So a cursor saved mid-afternoon reads as midnight,
            # and each sync re-reads everything updated today.
            #
            # A customer deployment saw the consequence: the same ~136 tickets
            # arriving hourly for four hours while nothing had changed. The
            # comment here used to say "verified working", which it was -- the
            # filter is applied, just not to the second.
            incremental=Incremental(field="last_update", param="last_update_from",
                                    client_side=True),
            fields={"name": "string", "service_id": "string",
                    "stage_id": "string", "status": "string"},
            field_docs={
                "service_id": FieldDoc(
                    description="Id of the service desk the ticket was raised against.",
                    description_vi="Id hàng dịch vụ mà ticket được gửi tới."),
                "stage_id": FieldDoc(
                    description="Id of the ticket's current handling stage.",
                    description_vi="Id giai đoạn xử lý hiện tại của ticket."),
                "group_id": FieldDoc(
                    description="Id of the service group handling the ticket.",
                    description_vi="Id nhóm dịch vụ đang xử lý ticket."),
                "branch_id": FieldDoc(
                    description="Id of the branch the ticket belongs to.",
                    description_vi="Id chi nhánh mà ticket thuộc về."),
                "parent_id": FieldDoc(
                    description="Id of the parent ticket, when this is a child.",
                    description_vi="Id ticket cha, khi đây là ticket con."),
                "assignees": FieldDoc(
                    description="Ids of the users the ticket is assigned to.",
                    description_vi="Danh sách id người dùng được giao xử lý ticket."),
                "managers": FieldDoc(
                    description="Ids of the users managing the ticket.",
                    description_vi="Danh sách id người dùng quản lý ticket."),
                "deadline": FieldDoc(
                    description="The ticket's deadline, as a Unix timestamp.",
                    description_vi="Hạn chót của ticket, dạng Unix timestamp."),
                "start_ticket_at": FieldDoc(
                    description="When handling of the ticket started, as a Unix timestamp.",
                    description_vi="Thời điểm bắt đầu xử lý ticket, dạng Unix timestamp."),
                "keywords": FieldDoc(
                    description="Search keywords indexed for the ticket.",
                    description_vi="Từ khóa tìm kiếm được lập chỉ mục cho ticket."),
            },
            # Measured on two live tenants: a ticket averages ~326 KB, so a
            # page of 500 is ~163 MB in the source's memory before the CDK's
            # own overhead. On one tenant that killed a 1 GB container at
            # record 820; the same sync completed under 2 GB, which is why
            # CONNECTOR_MEMORY_LIMIT defaults to 2 GB.
            #
            # Dropping page_size to ~100 would cut peak memory about fivefold
            # for fivefold the requests, and on records this size that is
            # probably the better trade. Left alone deliberately: one tenant's
            # record size is not enough to change the request pattern for
            # every deployment, and `page_size` is also what the CDK compares
            # a short page against to decide a stream is finished. Measure a
            # few tenants first, then pick the number.
            note="Tickets, per service desk. Had no primary key, so a "
                 "re-sync could not deduplicate the largest table here.",
        ),
    ),
)


# ── Payroll ──────────────────────────────────────────────────────────────────

PAYROLL = BaseConnector(
    app="payroll",
    title="Base Payroll",
    summary="Payroll cycles, the payrolls inside each, and one pay record per employee.",
    summary_vi="Kỳ lương, các bảng lương trong kỳ, và bản ghi lương từng nhân viên.",
    url_base="https://payroll.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/12068719/2s8YRmGrgf",
    streams=(
        # The old manifest also had a `test` stream: `GET /test`, with an empty
        # extractor. It produced no records and existed only as somebody's
        # connectivity check. Gone -- `check` does that job properly now.
        Stream(
            name="cycle", path="cycle/list", collection=("cycles",),
            fields={"name": "string"},
            note="Payroll cycles. The root of the chain.",
        ),
        Stream(
            name="payroll", path="payroll/list", collection=("payrolls",),
            parent=Parent(stream="cycle", inject="cycle_id"),
            fields={"name": "string", "cycle_id": "string"},
            note="Payrolls within a cycle. The old manifest declared a "
                 "`last_update` cursor on this stream with no request "
                 "parameter to filter on, so it re-read everything every sync "
                 "and only pretended to be incremental. It is a substream: "
                 "Base offers no way to ask for changed payrolls across "
                 "cycles, so a full read of the cycles in scope is the "
                 "honest behaviour.",
        ),
        Stream(
            name="record", path="record/list", collection=("records",),
            parent=Parent(stream="payroll", inject="payroll_id"),
            fields={"payroll_id": "string", "employee_id": "string"},
            field_docs={
                "payroll_id": FieldDoc(
                    description="Id of the payroll this record belongs to.",
                    description_vi="Id bảng lương mà bản ghi này thuộc về."),
                "employee_code": FieldDoc(
                    description="The employee's code.",
                    description_vi="Mã nhân viên."),
                "take_home": FieldDoc(
                    description="The employee's take-home pay.",
                    description_vi="Lương thực nhận của nhân viên."),
                "total_income": FieldDoc(
                    description="Total income in the pay record.",
                    description_vi="Tổng thu nhập trong bản ghi lương."),
                "total_salaries": FieldDoc(
                    description="Total salary amount in the pay record.",
                    description_vi="Tổng tiền lương trong bản ghi."),
                "total_tax": FieldDoc(
                    description="Total tax deducted in the pay record.",
                    description_vi="Tổng thuế khấu trừ trong bản ghi."),
                "total_insurance": FieldDoc(
                    description="Total insurance deducted in the pay record.",
                    description_vi="Tổng bảo hiểm khấu trừ trong bản ghi."),
                "total_benefits": FieldDoc(
                    description="Total benefits in the pay record.",
                    description_vi="Tổng phúc lợi trong bản ghi."),
                "total_company": FieldDoc(
                    description="Total company-paid amount in the pay record.",
                    description_vi="Tổng chi phí công ty chi trả trong bản ghi."),
                "total_other_incomes": FieldDoc(
                    description="Total other income in the pay record.",
                    description_vi="Tổng thu nhập khác trong bản ghi."),
                "report_month": FieldDoc(
                    description="The month the pay record reports on.",
                    description_vi="Tháng mà bản ghi lương báo cáo."),
                "report_year": FieldDoc(
                    description="The year the pay record reports on.",
                    description_vi="Năm mà bản ghi lương báo cáo."),
                "confirm_status": FieldDoc(
                    description="The record's confirmation status.",
                    description_vi="Trạng thái xác nhận của bản ghi."),
                "is_main": FieldDoc(
                    description="Whether this is the employee's main pay record for the payroll.",
                    description_vi="Đây có phải bản ghi lương chính của nhân viên trong bảng lương hay không."),
            },
            note="Per-employee payroll records. Grandchild of cycle.",
        ),
    ),
)
