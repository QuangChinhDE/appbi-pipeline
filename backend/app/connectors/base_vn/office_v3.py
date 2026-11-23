"""Verified eOffice catalogue and document streams."""
from __future__ import annotations

from ._extapi import BodyField, ExtapiConnector, ExtapiStream, Incremental, Offset, nullable

_TIME = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)
_REF = lambda en, description_vi: nullable("object", en=en, description_vi=description_vi)

OFFICE_V3 = ExtapiConnector(
    app="office", connector_id="office-v3", title="E-Office 3.0",
    icon_url="https://basev3-static-public.base.vn/fav/office?color=06B6D4%2C3B82F6%2C3B82F6%2C8B5CF6&angle=90&isolated=1",
    summary="Document services and vocabulary catalogues from Base eOffice.",
    summary_vi="Service văn bản và danh mục từ Base eOffice.", docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for eOffice as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho eOffice trong header X-API-TOKEN.", scopes="read access to eOffice",
    # Keys on base.com.vn are issued with a password: without X-API-PASSWORD
    # Dataset and Workflow 3.0 answered 401 (measured 2026-11-23). Offered here
    # by analogy -- same gateway -- not measured on this application.
    password=True,
    body_fields=(BodyField("username", "Read as username", title_vi="Đọc theo username",
                           description="Active Base username used for eOffice reads, for example mytest01.",
                           description_vi="Username Base đang hoạt động dùng để đọc dữ liệu eOffice, ví dụ mytest01."),),
    streams=(
        ExtapiStream("service", "service/all", ("services",), ("id",), properties={
            "id": nullable("string", en="Service identifier.", description_vi="Định danh service."),
            "name": nullable("string", en="Service name.", description_vi="Tên service."),
            "kind": nullable("string", en="Document service kind.", description_vi="Loại service văn bản."),
            "active": nullable("integer", "boolean", en="Whether active.", description_vi="Cho biết đang hoạt động.")}),
        ExtapiStream("spec", "spec/list", ("specs",), ("family", "code"), properties={
            "family": nullable("string", en="Vocabulary family.", description_vi="Nhóm danh mục."),
            "code": nullable("string", en="Vocabulary code.", description_vi="Mã danh mục."),
            "name": nullable("string", en="Vocabulary label.", description_vi="Tên danh mục."),
            "std_code": nullable("string", en="Standard code.", description_vi="Mã chuẩn."),
            "enabled": nullable("integer", "boolean", en="Whether enabled.", description_vi="Cho biết đang sử dụng.")}),
        # doc/list ignores updated_from / since (measured: 107 of 107 either
        # way), so incremental filters on the records.
        ExtapiStream("document", "doc/list", ("docs",), ("id",), offset=Offset(size=100),
                     incremental=Incremental(candidates=("registered_at", "updated_at")), properties={
            "id": nullable("string", en="Document identifier.", description_vi="Định danh văn bản."),
            "scode": nullable("string", en="Register code.", description_vi="Mã sổ."),
            "counter": nullable("integer", en="Register counter.", description_vi="Số thứ tự trong sổ."),
            "sender_ref": nullable("string", en="Sender reference number.", description_vi="Số hiệu của nơi gửi."),
            "original_ref": nullable("string", en="Original reference number.", description_vi="Số hiệu gốc."),
            "direction": nullable("string", en="Incoming, outgoing or internal.", description_vi="Văn bản đến, đi hoặc nội bộ."),
            "subject": nullable("string", en="Subject.", description_vi="Trích yếu."),
            "summary": nullable("string", en="Summary.", description_vi="Tóm tắt."),
            "note": nullable("string", en="Note.", description_vi="Ghi chú."),
            "doctype": _REF("Document type.", description_vi="Loại văn bản."),
            "urgency": _REF("Urgency level.", description_vi="Độ khẩn."),
            "secrecy": _REF("Secrecy level.", description_vi="Độ mật."),
            "counterparty": _REF("Sender and receivers.", description_vi="Nơi gửi và nơi nhận."),
            "service": _REF("Document service (id, name).", description_vi="Service văn bản (id, tên)."),
            "stage": _REF("Current stage (id, code, name).", description_vi="Giai đoạn hiện tại (id, mã, tên)."),
            "status": _REF("Status (value, code).", description_vi="Trạng thái (giá trị, mã)."),
            "completed": nullable("integer", en="Whether completed.", description_vi="Cho biết đã hoàn thành."),
            "archived": nullable("integer", en="Whether archived.", description_vi="Cho biết đã lưu trữ."),
            "registered_at": _TIME("Registration time in Unix seconds.", description_vi="Thời điểm vào sổ, Unix timestamp (giây)."),
            "issued_at": _TIME("Issue date in Unix seconds; 0 when unset.", description_vi="Ngày ban hành, Unix timestamp (giây); 0 nếu chưa có."),
            "effective_at": _TIME("Effective date in Unix seconds; 0 when unset.", description_vi="Ngày hiệu lực, Unix timestamp (giây); 0 nếu chưa có."),
            "expired_at": _TIME("Expiry date in Unix seconds; 0 when unset.", description_vi="Ngày hết hiệu lực, Unix timestamp (giây); 0 nếu chưa có."),
            "due_at": _TIME("Due date in Unix seconds; 0 when unset.", description_vi="Hạn xử lý, Unix timestamp (giây); 0 nếu chưa có."),
            "updated_at": _TIME("Last update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
            "handler": _REF("Current handler (id, name).", description_vi="Người xử lý hiện tại (id, tên)."),
            "files_count": nullable("integer", en="Number of attached files.", description_vi="Số file đính kèm.")}),
    ),
)
