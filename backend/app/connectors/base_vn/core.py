"""Account, Workflow, Request, Timeoff — the small, sharply-scoped applications.

Endpoint existence in this file was established by probing: a path that does not
exist on a Base host answers with an HTML error page, while a real one answers
with JSON even when the token is refused. So "this endpoint exists" is a
measurement here, not an assumption from the old YAML.
"""

from __future__ import annotations

from ._shared import BaseConnector, FieldDoc, Incremental, Parent, Scope, Stream

# ── Account ──────────────────────────────────────────────────────────────────
# Two endpoints, and the probe confirmed there are only two: `user/get`,
# `office/list`, `role/list` and the rest all 404.

ACCOUNT = BaseConnector(
    app="account",
    title="Base Account",
    summary="People and organisational units. The directory every other Base application refers to.",
    summary_vi="Người dùng và đơn vị tổ chức. Danh bạ mà mọi ứng dụng Base khác tham chiếu tới.",
    url_base="https://account.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/1623302/T1Dv6u6m",
    streams=(
        Stream(
            name="user", path="users", collection=("users",),
            primary_key=("id",), paginate=False,
            fields={"username": "string", "email": "string", "name": "string"},
            note="Every user in the account.",
            field_docs={
                "id": FieldDoc(
                    description="The user's unique identifier in Base.",
                    description_vi="Định danh duy nhất của người dùng trong Base."),
                "username": FieldDoc(
                    description="The login name the person signs in with.",
                    description_vi="Tên đăng nhập người dùng dùng để vào hệ thống."),
                "email": FieldDoc(
                    description="The user's email address.",
                    description_vi="Địa chỉ email của người dùng."),
                "name": FieldDoc(
                    description="The person's display name.",
                    description_vi="Tên hiển thị của người dùng."),
                "first_name": FieldDoc(
                    description="The person's given name.",
                    description_vi="Tên của người dùng."),
                "last_name": FieldDoc(
                    description="The person's family name.",
                    description_vi="Họ của người dùng."),
                "title": FieldDoc(
                    description="The person's job title.",
                    description_vi="Chức danh công việc của người dùng."),
                "role": FieldDoc(
                    description="The user's role in the account.",
                    description_vi="Vai trò của người dùng trong tài khoản."),
                "lang": FieldDoc(
                    description="The user's interface language.",
                    description_vi="Ngôn ngữ giao diện của người dùng."),
                "timezone": FieldDoc(
                    description="The user's timezone offset.",
                    description_vi="Độ lệch múi giờ của người dùng."),
                "manager": FieldDoc(
                    description="The user's manager(s).",
                    description_vi="Quản lý của người dùng."),
                "direct_reports": FieldDoc(
                    description="Users who report directly to this person.",
                    description_vi="Những người dùng báo cáo trực tiếp cho người này."),
                "last_time_password_changed": FieldDoc(
                    description="When the user last changed their password, as a Unix timestamp.",
                    description_vi="Thời điểm người dùng đổi mật khẩu lần cuối, dạng Unix timestamp."),
            },
        ),
        Stream(
            name="group", path="units", collection=("units",),
            primary_key=("id",), paginate=False,
            fields={"name": "string"},
            note="Organisational units. Base calls them units; the product "
                 "has always surfaced them as groups.",
            field_docs={
                "id": FieldDoc(
                    description="The unit's unique identifier in Base.",
                    description_vi="Định danh duy nhất của đơn vị trong Base."),
                "name": FieldDoc(
                    description="The organisational unit's name.",
                    description_vi="Tên của đơn vị tổ chức."),
                "about": FieldDoc(
                    description="A description of the organisational unit.",
                    description_vi="Mô tả về đơn vị tổ chức."),
                "parent_id": FieldDoc(
                    description="Id of the parent unit in the org hierarchy.",
                    description_vi="Id đơn vị cha trong cây tổ chức."),
                "path": FieldDoc(
                    description="The unit's path in the org hierarchy.",
                    description_vi="Đường dẫn của đơn vị trong cây tổ chức."),
                "num_people": FieldDoc(
                    description="Number of people in the unit.",
                    description_vi="Số người trong đơn vị."),
                "leader": FieldDoc(
                    description="The unit's leader.",
                    description_vi="Người lãnh đạo của đơn vị."),
                "official": FieldDoc(
                    description="Whether the unit is an official organisational unit.",
                    description_vi="Đơn vị có phải là đơn vị tổ chức chính thức hay không."),
            },
        ),
    ),
)


# ── Workflow ─────────────────────────────────────────────────────────────────

WORKFLOW = BaseConnector(
    app="workflow",
    title="Base Workflow",
    summary="Workflows, their stages, and every job running through them.",
    summary_vi="Quy trình, các giai đoạn, và mọi công việc đang chạy trong đó.",
    url_base="https://workflow.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/1345096/SWE84Hd1",
    streams=(
        Stream(
            name="workflow", path="workflows/get", collection=("workflows",),
            page_field="page_id",
            # `workflows/get` ignores every page-size name (limit,
            # items_per_page, num_per_page, per_page, page_size) and always
            # answers 20. Declaring 500 stopped after the first page: 20 of
            # 1,479 workflows on basevn.tech. With no size declared the walk
            # ends on the empty page: 74 pages, 1,479 unique (2026-11-11).
            page_size_field=None,
            incremental=Incremental(),
            fields={"name": "string"},
            note="The workflow definitions.",
        ),
        Stream(
            name="job", path="jobs/get", collection=("jobs",),
            page_field="page_id",
            # The one stream of the three where "all" really is one call:
            # `jobs/get` with no `workflow_id` returns jobs across every
            # workflow, and with one returns only that workflow's. Both
            # verified against a live tenant.
            #
            # Its `updated_from` is rounded to the day the same way
            # `ticket/get.all` is, measured the same way, so it filters the
            # overlap out on this side too. `workflows/get` on the same host
            # does honour the second, which is why only this one is marked.
            scope=Scope(
                config_key="workflow_ids",
                field="workflow_id",
                title="Only these workflows",
                title_vi="Chỉ những quy trình này",
                description=(
                    "Leave it empty to read jobs from every workflow. Add a "
                    "workflow id to read only that one — the ids are in the "
                    "`workflow` table this connector also syncs."
                ),
                description_vi=(
                    "Để trống là lấy job của tất cả quy trình. Thêm id quy "
                    "trình nào thì chỉ lấy quy trình đó — id nằm trong bảng "
                    "`workflow` mà chính connector này cũng đồng bộ."
                ),
            ),
            incremental=Incremental(client_side=True),
            fields={"name": "string", "workflow_id": "string",
                    "stage_id": "string"},
            field_docs={
                "workflow_id": FieldDoc(
                    description="Id of the workflow the job runs through.",
                    description_vi="Id quy trình mà job đang chạy qua."),
                "stage_id": FieldDoc(
                    description="Id of the job's current stage in its workflow.",
                    description_vi="Id giai đoạn hiện tại của job trong quy trình."),
                "stage_start": FieldDoc(
                    description="When the job entered its current stage, as a Unix timestamp.",
                    description_vi="Thời điểm job vào giai đoạn hiện tại, dạng Unix timestamp."),
                "stage_deadline": FieldDoc(
                    description="Deadline of the job's current stage, as a Unix timestamp.",
                    description_vi="Hạn chót của giai đoạn hiện tại của job, dạng Unix timestamp."),
                "deadline_assign": FieldDoc(
                    description="When the job's deadline was assigned, as a Unix timestamp.",
                    description_vi="Thời điểm gán hạn chót cho job, dạng Unix timestamp."),
                "finish_at": FieldDoc(
                    description="When the job finished, as a Unix timestamp.",
                    description_vi="Thời điểm job hoàn thành, dạng Unix timestamp."),
                "first_assignee": FieldDoc(
                    description="Id of the user first assigned to the job.",
                    description_vi="Id người dùng được giao job đầu tiên."),
                "state": FieldDoc(
                    description="The job's current state.",
                    description_vi="Trạng thái hiện tại của job."),
                "title": FieldDoc(
                    description="The job's title.",
                    description_vi="Tiêu đề của job."),
                "is_archive": FieldDoc(
                    description="Whether the job has been archived.",
                    description_vi="Job đã được lưu trữ hay chưa."),
                "content_short": FieldDoc(
                    description="A shortened form of the job's content.",
                    description_vi="Dạng rút gọn của nội dung job."),
                "starred": FieldDoc(
                    description="Whether the job is starred.",
                    description_vi="Job có được đánh dấu sao hay không."),
                "todos": FieldDoc(
                    description="The job's checklist items.",
                    description_vi="Các mục việc cần làm (checklist) của job."),
                "results": FieldDoc(
                    description="The job's recorded results.",
                    description_vi="Kết quả đã ghi nhận của job."),
            },
            note="Jobs are the fact table here; everything else is a dimension.",
        ),
        Stream(
            name="stage", path="workflow/stages", collection=("stages",),
            parent=Parent(stream="workflow", inject="id"),
            paginate=False,
            fields={"name": "string"},
            note="Stages belong to a workflow; Base has no endpoint that lists "
                 "them all, so this is read once per workflow.",
        ),
    ),
)


# ── Request ──────────────────────────────────────────────────────────────────
# No YAML existed for this application. The endpoint surface below was found by
# probing: `request/list`, `request/get` and `group/list` exist, and the twenty
# other paths tried -- `forms/get`, `type/list`, `stage/list`, `requests/get`
# and so on -- all 404. So this is the whole API, not a subset of it.

REQUEST = BaseConnector(
    app="request",
    title="Base Request",
    summary="Requests staff submit, and the groups that receive them.",
    summary_vi="Đề xuất nhân viên gửi lên, và các nhóm tiếp nhận.",
    url_base="https://request.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/1345096/SzzheyWQ",
    streams=(
        Stream(
            name="request", path="request/list", collection=("requests",),
            incremental=Incremental(),
            fields={"name": "string", "status": "string", "group_id": "string"},
            note="The fact table. `request/get` also exists but returns a "
                 "single record, so it is not a stream -- it would be one "
                 "HTTP call per row for data this endpoint already returns.",
        ),
        Stream(
            name="group", path="group/list", collection=("groups",),
            paginate=False,
            fields={"name": "string"},
            note="Request groups.",
        ),
    ),
)


# ── Timeoff ──────────────────────────────────────────────────────────────────

TIMEOFF = BaseConnector(
    app="timeoff",
    title="Base Timeoff",
    summary="Time-off requests and the policy groups they fall under.",
    summary_vi="Đơn nghỉ phép và nhóm chính sách áp dụng.",
    url_base="https://timeoff.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/1345096/UyrHftXj",
    streams=(
        Stream(
            name="group", path="group/list", collection=("groups",),
            primary_key=("id",), paginate=False,
            fields={"name": "string"},
            note="Timeoff policy groups. Had no primary key before, so a "
                 "re-sync could not deduplicate them.",
        ),
        Stream(
            name="timeoff", path="timeoff/list", collection=("timeoffs",),
            # The old manifest tracked `last_update` as the cursor but asked
            # the server for `start_date_from` -- filtering on when the leave
            # *starts* while remembering when the record last *changed*. A
            # leave request booked last year and approved today has a
            # `last_update` inside the window and a start date outside it, so
            # incremental syncs skipped it silently. `updated_from` is Base's
            # convention across every other application; if this endpoint
            # ignores it the sync degrades to a full read, which is slower but
            # never wrong.
            incremental=Incremental(field="last_update", param="updated_from"),
            fields={"user_id": "string", "status": "string",
                    "start_date": "string", "end_date": "string"},
            field_docs={
                "paid_timeoff": FieldDoc(
                    description="Whether the leave is paid.",
                    description_vi="Kỳ nghỉ có được trả lương hay không."),
                "approvals": FieldDoc(
                    description="The approvals recorded on the leave request.",
                    description_vi="Các phê duyệt đã ghi nhận trên đơn nghỉ."),
                "rejections": FieldDoc(
                    description="The rejections recorded on the leave request.",
                    description_vi="Các lần từ chối đã ghi nhận trên đơn nghỉ."),
                "reviewers": FieldDoc(
                    description="Ids of the users who review the leave request.",
                    description_vi="Danh sách id người dùng duyệt đơn nghỉ."),
                "confirm": FieldDoc(
                    description="Whether the leave has been confirmed.",
                    description_vi="Đơn nghỉ đã được xác nhận hay chưa."),
                "state": FieldDoc(
                    description="The leave request's current state.",
                    description_vi="Trạng thái hiện tại của đơn nghỉ."),
                "locked": FieldDoc(
                    description="Whether the leave request is locked from further changes.",
                    description_vi="Đơn nghỉ có bị khóa không cho sửa tiếp hay không."),
                "shifts": FieldDoc(
                    description="The shifts the leave covers.",
                    description_vi="Các ca làm việc mà kỳ nghỉ bao phủ."),
                "results": FieldDoc(
                    description="The outcome of the leave request.",
                    description_vi="Kết quả của đơn nghỉ."),
                "workflow": FieldDoc(
                    description="The approval workflow applied to the leave request.",
                    description_vi="Quy trình phê duyệt áp dụng cho đơn nghỉ."),
            },
            note="Leave requests.",
        ),
    ),
)
