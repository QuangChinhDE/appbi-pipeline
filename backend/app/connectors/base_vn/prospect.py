"""Base Prospect public API streams measured on extapis.base.vn.

Only collection endpoints with a usable response contract are exposed.  The
message and recipient reads require a selected conversation/broadcast and are
kept out until their parent contract is clarified by the API team.
"""
from __future__ import annotations

from ._extapi import ExtapiConnector, ExtapiStream, PageNumber, nullable

_ID = nullable("string", en="Base identifier.", description_vi="Định danh Base.")
_SERVICE = nullable("string", en="Related service identifier.", description_vi="Định danh service liên quan.")
_NAME = nullable("string", en="Display name.", description_vi="Tên hiển thị.")
_STATUS = nullable("string", "integer", en="Application status.", description_vi="Trạng thái trong ứng dụng.")
_CREATED = nullable("integer", en="Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây).")
_UPDATED = nullable("integer", en="Last update time in Unix seconds.", description_vi="Thời điểm cập nhật gần nhất, Unix timestamp (giây).")
_PAGE = PageNumber(size=100)

PROSPECT = ExtapiConnector(
    app="prospect",
    icon_url="https://basev3-static-public.base.vn/fav/prospect?color=3B82F6%2C8B5CF6%2C06B6D4%2C3B82F6&angle=90&isolated=1",
    title="Prospect 3.0",
    summary="Prospect services, fields, labels, stages, conversations and broadcasts from Base Prospect.",
    summary_vi="Service, trường, nhãn, giai đoạn, hội thoại và broadcast từ Base Prospect.",
    docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for the Prospect application as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho ứng dụng Prospect trong header X-API-TOKEN.",
    scopes="read access to the prospect application",
    # Keys on base.com.vn are issued with a password: without X-API-PASSWORD
    # Dataset and Workflow 3.0 answered 401 (measured 2026-11-23). Offered here
    # by analogy -- same gateway -- not measured on this application.
    password=True,
    streams=(
        ExtapiStream("field", "field/list", ("fields",), ("id",), {
            "id": _ID, "code": nullable("string", en="Field code.", description_vi="Mã trường."),
            "name": _NAME, "type": nullable("string", en="Field type.", description_vi="Kiểu trường."),
            "vtype": nullable("string", en="Stored value type.", description_vi="Kiểu giá trị lưu."),
            "entity": nullable("string", en="Entity owning the field.", description_vi="Đối tượng sở hữu trường."), "service_id": _SERVICE}),
        ExtapiStream("label", "label/list", ("labels",), ("id",), {
            "id": _ID, "service_id": _SERVICE, "name": _NAME,
            "color": nullable("string", en="Display colour.", description_vi="Màu hiển thị."), "status": _STATUS}),
        ExtapiStream("service", "service/list", ("services",), ("id",), {
            "id": _ID, "name": _NAME, "kind": nullable("string", en="Service kind.", description_vi="Loại service."),
            "status": _STATUS, "created_at": _CREATED, "updated_at": _UPDATED}),
        ExtapiStream("stage", "stage/list", ("stages",), ("id",), {
            "id": _ID, "service_id": _SERVICE, "name": _NAME,
            "sort_order": nullable("integer", en="Display order.", description_vi="Thứ tự hiển thị.")}),
        ExtapiStream("profile", "profile/list", ("profiles",), ("id",), {
            "id": _ID, "service_id": _SERVICE, "name": _NAME, "created_at": _CREATED, "updated_at": _UPDATED}, paginate=True),
        ExtapiStream("conversation", "conversation/list", ("conversations",), ("id",), {
            "id": _ID, "service_id": _SERVICE, "channel_id": nullable("string", en="Channel identifier.", description_vi="Định danh kênh."),
            "profile_id": nullable("string", en="Profile identifier.", description_vi="Định danh hồ sơ."),
            "prospect_id": nullable("string", en="Prospect identifier.", description_vi="Định danh prospect."),
            "provider": nullable("string", en="Messaging provider.", description_vi="Nhà cung cấp nhắn tin."), "name": _NAME,
            "status": _STATUS, "stage_id": nullable("string", en="Stage identifier.", description_vi="Định danh giai đoạn."),
            "created_at": _CREATED, "updated_at": _UPDATED}, paginate=True),
        ExtapiStream("broadcast", "broadcast/list", ("broadcasts",), ("id",), {
            "id": _ID, "service_id": _SERVICE, "channel_id": nullable("string", en="Channel identifier.", description_vi="Định danh kênh."),
            "provider": nullable("string", en="Messaging provider.", description_vi="Nhà cung cấp nhắn tin."), "name": _NAME,
            "status": _STATUS, "scheduled_at": nullable("integer", en="Scheduled time in Unix seconds.", description_vi="Thời điểm dự kiến, Unix timestamp (giây)."),
            "sent_at": nullable("integer", en="Sent time in Unix seconds.", description_vi="Thời điểm gửi, Unix timestamp (giây)."),
            "created_at": _CREATED, "updated_at": _UPDATED}, paginate=True),
    ),
)
