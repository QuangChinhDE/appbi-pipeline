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
