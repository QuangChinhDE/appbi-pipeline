"""Read-only Workflow v3 public API connector, measured on extapis.base.vn."""
from __future__ import annotations

from ._extapi import ExtapiConnector, ExtapiStream, Incremental, PageNumber, Parent, nullable

_PAGE = PageNumber(size=100, page_param="page_id")
_TIME = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)
_USER_IDS = {"type": "integer"}

WORKFLOW_V3 = ExtapiConnector(
    app="workflow",
    connector_id="workflow-v3",
    icon_url="https://basev3-static-public.base.vn/fav/workflow?color=1ABC9C%2C3498DB%2C2980B9&angle=225",
    title="Workflow 3.0",
    summary="Workflows from the Base Workflow public API.",
    summary_vi="Danh sách workflow từ Public API của Base Workflow.",
    docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for the Workflow application as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho ứng dụng Workflow trong header X-API-TOKEN.",
    scopes="read access to the workflow application",
    password=True,
    streams=(
        ExtapiStream(
        name="workflow", path="workflows/get", extract=("workflows",), primary_key=("id",), pages=_PAGE,
        incremental=Incremental(candidates=("since", "last_update"), request_param="updated_from"),
        properties={
            "id": nullable("string", en="Workflow identifier.", description_vi="Định danh workflow."),
            "legacy_id": nullable("integer", en="Legacy numeric identifier.", description_vi="Định danh số của hệ thống cũ."),
            "name": nullable("string", en="Workflow name.", description_vi="Tên workflow."),
            "content": nullable("string", en="Workflow description.", description_vi="Mô tả workflow."),
            "status": nullable("string", "integer", en="Workflow status.", description_vi="Trạng thái workflow."),
            "owners": nullable("array", items=_USER_IDS, en="Owner user ids.", description_vi="Các user sở hữu."),
            "followers": nullable("array", items=_USER_IDS, en="Follower user ids.", description_vi="Các user theo dõi."),
            "group_id": nullable("string", en="Owning group identifier.", description_vi="Định danh nhóm sở hữu."),
            "icon": nullable("string", en="Display icon.", description_vi="Biểu tượng hiển thị."),
            "color": nullable("string", en="Display colour.", description_vi="Màu hiển thị."),
            "since": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "last_update": _TIME("Last update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
        },
        ),
        ExtapiStream(
            name="job", path="jobs/get", extract=("jobs",), primary_key=("id",), pages=_PAGE,
            # `updated_from` was measured as a server filter for `last_update`.
            incremental=Incremental(candidates=("since", "last_update"), request_param="updated_from"),
            properties={
                # Measured 2026-11-21 on base.com.vn (779 jobs): returned by
                # jobs/get but missing from the schema, so no column was made.
                "owner_id": nullable("integer", en="User id of the job owner.", description_vi="User id người phụ trách job."),
                "username": nullable("string", en="Username of the job owner.", description_vi="Username người phụ trách job."),
                "creator_username": nullable("string", en="Username of who created the job.", description_vi="Username người tạo job."),
                "tags": nullable("array", items={"type": "string"}, en="Tag ids on the job.", description_vi="Id các tag gắn với job."),
                "stage_start": _TIME("When the job entered its current stage, Unix seconds.", description_vi="Thời điểm job vào giai đoạn hiện tại, Unix timestamp (giây)."),
                "stage_deadline": _TIME("Deadline of the current stage, Unix seconds.", description_vi="Hạn chót của giai đoạn hiện tại, Unix timestamp (giây)."),
                "stage_export": nullable("object", en="Current stage: id, name, metatype, workflow_id.", description_vi="Giai đoạn hiện tại: id, tên, metatype, workflow_id."),
                "workflow_export": nullable("object", en="Workflow of the job: id and name.", description_vi="Workflow chứa job: id và tên."),
                "on_failed": nullable("object", en="Failure details: stage, failed reason id and name.", description_vi="Thông tin thất bại: giai đoạn, id và tên lý do thất bại."),
                "moves": nullable("array", en="Stage moves of the job (action, stage, time).", description_vi="Lịch sử chuyển giai đoạn của job (hành động, giai đoạn, thời điểm)."),
                "form": nullable("array", en="Custom field values: id, code, name, type, value.", description_vi="Giá trị trường tùy chỉnh: id, code, tên, kiểu, giá trị."),
                "id": nullable("string", en="Job identifier.", description_vi="Định danh job."),
                "legacy_id": nullable("integer", en="Legacy numeric identifier.", description_vi="Định danh số của hệ thống cũ."),
                "name": nullable("string", en="Job title.", description_vi="Tiêu đề job."),
                "content": nullable("string", en="Job content.", description_vi="Nội dung job."),
                "status": nullable("integer", "string", en="Job status.", description_vi="Trạng thái job."),
                "state": nullable("string", en="Lifecycle state.", description_vi="Trạng thái vòng đời."),
                "is_archive": nullable("integer", "boolean", en="Whether archived.", description_vi="Cho biết job đã lưu trữ."),
                "owners": nullable("array", items=_USER_IDS, en="Owner user ids.", description_vi="Các user sở hữu."),
                "followers": nullable("array", items=_USER_IDS, en="Follower user ids.", description_vi="Các user theo dõi."),
                "collaborators": nullable("array", items=_USER_IDS, en="Collaborator user ids.", description_vi="Các user cộng tác."),
                "workflow_id": nullable("string", en="Parent workflow identifier.", description_vi="Định danh workflow cha."),
                "stage_id": nullable("string", en="Current stage identifier.", description_vi="Định danh giai đoạn hiện tại."),
                "user_id": nullable("integer", en="Assigned user id.", description_vi="User được giao."),
                "creator_id": nullable("integer", en="Creator user id.", description_vi="User tạo."),
                "counter_value": nullable("integer", "number", en="Job counter value.", description_vi="Giá trị bộ đếm job."),
                "counter_keywords": nullable("string", en="Job counter code.", description_vi="Mã bộ đếm job."),
                "finish_at": _TIME("Finished time in Unix seconds.", description_vi="Thời điểm hoàn thành, Unix timestamp (giây)."),
                "deadline": _TIME("Deadline in Unix seconds.", description_vi="Hạn xử lý, Unix timestamp (giây)."),
                "since": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
                "last_update": _TIME("Last update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
                "link": nullable("string", en="Base link for the job.", description_vi="Liên kết Base của job."),
            },
        ),
        ExtapiStream(
            name="stage", path="workflow/stages", extract=("stages",), primary_key=("workflow_id", "id"),
            body={"id": "{{ stream_partition.workflow_id }}"},
            parent=Parent(stream="workflow", partition_field="workflow_id"),
            # The endpoint has no observed time filter; filtering occurs client-side.
            incremental=Incremental(candidates=("since", "last_update")),
            properties={
                # Measured 2026-11-21 on base.com.vn (419 stages): returned by
                # workflow/stages but missing from the schema.
                "backward": nullable("object", en="Whether and to which stages a job may move back.", description_vi="Cho phép quay lại giai đoạn trước và các giai đoạn được quay lại."),
                "deadline_adjustable": nullable("integer", en="1 if the stage deadline may be changed.", description_vi="1 nếu được chỉnh hạn chót của giai đoạn."),
                "default_followers": nullable("array", items=_USER_IDS, en="User ids following jobs in this stage by default.", description_vi="User id mặc định theo dõi job ở giai đoạn này."),
                "skip_holidays": nullable("integer", en="1 if holidays are skipped when counting the deadline.", description_vi="1 nếu bỏ qua ngày nghỉ khi tính hạn chót."),
                "todos": nullable("array", en="Checklist items of the stage.", description_vi="Danh sách việc cần làm của giai đoạn."),
                "form": nullable("array", en="Field definitions of the stage: id, code, name, type, required.", description_vi="Định nghĩa trường của giai đoạn: id, code, tên, kiểu, bắt buộc."),
                "id": nullable("string", en="Stage identifier.", description_vi="Định danh giai đoạn."),
                "legacy_id": nullable("integer", en="Legacy numeric identifier.", description_vi="Định danh số của hệ thống cũ."),
                "workflow_id": nullable("string", en="Parent workflow identifier.", description_vi="Định danh workflow cha."),
                "name": nullable("string", en="Stage name.", description_vi="Tên giai đoạn."),
                "content": nullable("string", en="Stage description.", description_vi="Mô tả giai đoạn."),
                "metatype": nullable("string", en="Stage lifecycle type.", description_vi="Loại vòng đời giai đoạn."),
                "model": nullable("string", en="Stage model.", description_vi="Mô hình giai đoạn."),
                "parent_id": nullable("string", en="Parent stage identifier.", description_vi="Định danh giai đoạn cha."),
                "real_order": nullable("integer", en="Stage display order.", description_vi="Thứ tự hiển thị giai đoạn."),
                "owners": nullable("array", items=_USER_IDS, en="Owner user ids.", description_vi="Các user sở hữu."),
                "followers": nullable("array", items=_USER_IDS, en="Follower user ids.", description_vi="Các user theo dõi."),
                "duration": nullable("integer", en="Configured duration.", description_vi="Thời lượng được cấu hình."),
                "required_todos": nullable("integer", "boolean", en="Whether todos are required.", description_vi="Cho biết todo có bắt buộc."),
                "assignment_type": nullable("string", en="Assignee assignment rule.", description_vi="Quy tắc phân công."),
                "since": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
                "last_update": _TIME("Last update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
            },
        ),
    ),
)
