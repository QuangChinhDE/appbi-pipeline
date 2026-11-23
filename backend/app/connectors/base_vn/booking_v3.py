"""Base Booking 3.0 bookings, measured on extapis.base.vn (2026-11-17).

`booking/list` is the only endpoint the gateway exposes for Booking; service,
resource and user lists answer 404. The key names a tenant, not a person, so
no username rides in the body, and the list is tenant-wide: hidden resources
and other people's pending bookings are included.

Measured against 313 bookings: 100 a page is the server's maximum (101 is
`invalid_data`), and both 100 and 37 a page walked all 313 with no repeat.
`updated_from` is inclusive and exact (157 of 157). The walk is sorted by
`updated_at` so a booking changed mid-walk moves to the end and is read again,
rather than shifting the pages under the reader and being skipped.
"""
from __future__ import annotations

from ._extapi import ExtapiConnector, ExtapiStream, Incremental, PageNumber, nullable, obj

_ID = nullable("string", en="Base identifier.", description_vi="Định danh Base.")
_TIME = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)
_USER = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)
_USERS = lambda en, description_vi: nullable(
    "array", items={"type": "integer"}, en=en, description_vi=description_vi)
_RESOURCE = obj({
    "id": nullable("string", en="Resource identifier.", description_vi="Định danh tài nguyên."),
    "name": nullable("string", en="Resource name.", description_vi="Tên tài nguyên."),
    "color": nullable("string", en="Display colour.", description_vi="Màu hiển thị."),
    "service_id": nullable("string", en="Service owning the resource.", description_vi="Service sở hữu tài nguyên."),
})

BOOKING_V3 = ExtapiConnector(
    app="booking", connector_id="booking-v3", title="Booking 3.0",
    icon_url="https://basev3-static-public.base.vn/fav/booking?isolated=1",
    summary="Bookings of rooms, cars and other resources from Base Booking.",
    summary_vi="Lượt đặt phòng, xe và các tài nguyên khác từ Base Booking.",
    docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for the Booking application as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho ứng dụng Booking trong header X-API-TOKEN.",
    scopes="the booking.read scope",
    # Keys on base.com.vn are issued with a password: without X-API-PASSWORD
    # Dataset and Workflow 3.0 answered 401 (measured 2026-11-23). Offered here
    # by analogy -- same gateway -- not measured on this application.
    password=True,
    streams=(
        ExtapiStream(
            "booking", "booking/list", ("bookings",), ("id",),
            pages=PageNumber(size=100, size_param="per_page"),
            body={"sort_by": "updated_at", "sort_order": "asc"},
            incremental=Incremental(candidates=("updated_at", "created_at"), request_param="updated_from"),
            properties={
                "id": _ID,
                "name": nullable("string", en="Booking title.", description_vi="Tiêu đề lượt đặt."),
                "content": nullable("string", en="Description.", description_vi="Nội dung."),
                "note": nullable("string", en="Note.", description_vi="Ghi chú."),
                "started_time": _TIME("Start time in Unix seconds.", description_vi="Thời điểm bắt đầu, Unix timestamp (giây)."),
                "ended_time": _TIME("End time in Unix seconds.", description_vi="Thời điểm kết thúc, Unix timestamp (giây)."),
                "date_index": nullable("integer", en="Start date as YYYYMMDD.", description_vi="Ngày bắt đầu dạng YYYYMMDD."),
                "deadline": _TIME("Deadline in Unix seconds; 0 when unset.", description_vi="Hạn chót, Unix timestamp (giây); 0 nếu không có."),
                "status": nullable("integer", en="0 pending, 10 approved, -10 rejected, -50 cancelled; expired is its own code.",
                                   description_vi="0 chờ duyệt, 10 đã duyệt, -10 bị từ chối, -50 đã hủy; hết hạn có mã riêng."),
                "check_in_status": nullable("integer", en="Check-in status code; 0 when check-in is not required.",
                                            description_vi="Mã trạng thái check-in; 0 khi không yêu cầu check-in."),
                "service_id": nullable("string", en="Booking service identifier.", description_vi="Định danh service đặt chỗ."),
                "service_header": nullable("object", en="Service (id, name, model).", description_vi="Service (id, tên, model).",
                                           properties={"id": nullable("string", en="Service identifier.", description_vi="Định danh service."),
                                                       "name": nullable("string", en="Service name.", description_vi="Tên service."),
                                                       "model": nullable("string", en="Service model.", description_vi="Model của service.")}),
                "resource_id": nullable("string", en="Primary booked resource.", description_vi="Tài nguyên chính được đặt."),
                "resource_ids": nullable("array", items={"type": "string"}, en="Every booked resource.",
                                         description_vi="Tất cả tài nguyên được đặt."),
                "resource_export": nullable("object", en="Primary resource snapshot (id, name, color, service).",
                                            description_vi="Bản chụp tài nguyên chính (id, tên, màu, service).",
                                            properties=_RESOURCE["properties"]),
                "resource_exports": nullable("array", items=_RESOURCE, en="Snapshot of every booked resource.",
                                             description_vi="Bản chụp từng tài nguyên được đặt."),
                "parent_id": nullable("string", en="Parent booking, if any.", description_vi="Lượt đặt cha, nếu có."),
                "parent_header": nullable("object", en="Parent booking summary.", description_vi="Tóm tắt lượt đặt cha."),
                "repeated_booking_id": nullable("string", en="Recurring series this booking belongs to.",
                                                description_vi="Chuỗi lặp lại mà lượt đặt thuộc về."),
                "user_id": _USER("Booker user id.", description_vi="User đặt chỗ."),
                "assign_to": _USER("Assigned user id; 0 when none.", description_vi="User được giao; 0 nếu không có."),
                "followers": _USERS("Follower user ids.", description_vi="Các user theo dõi."),
                "resource_followers": _USERS("Resource follower user ids.", description_vi="Các user theo dõi tài nguyên."),
                "form": nullable("array", en="Custom fields (code, name, type, value, display).",
                                 description_vi="Trường tùy chỉnh (mã, tên, kiểu, giá trị, hiển thị).",
                                 items=obj({"id": nullable("string", en="Field identifier.", description_vi="Định danh trường."),
                                            "code": nullable("string", en="Field code.", description_vi="Mã trường."),
                                            "name": nullable("string", en="Field label.", description_vi="Tên trường."),
                                            "type": nullable("string", en="Input type.", description_vi="Kiểu nhập."),
                                            "vtype": nullable("string", en="Stored value type.", description_vi="Kiểu giá trị lưu."),
                                            "display": nullable("string", en="Value as displayed.", description_vi="Giá trị hiển thị."),
                                            "value": {"description": "Raw value; its shape follows the input type.",
                                                      "description_vi": "Giá trị gốc; dạng tùy theo kiểu nhập."}})),
                "approvals": nullable("object", en="Approval flow (type, stages).", description_vi="Luồng duyệt (loại, các bước)."),
                "results": nullable("array", en="Activity log (action, user_id, at).",
                                    description_vi="Lịch sử thao tác (hành động, user, thời điểm).",
                                    items=obj({"action": nullable("string", en="Action taken.", description_vi="Hành động."),
                                               "user_id": nullable("integer", en="Acting user id.", description_vi="User thực hiện."),
                                               "at": nullable("integer", en="Time in Unix seconds.", description_vi="Thời điểm, Unix timestamp (giây).")})),
                "data": nullable("object", en="Approval and check-out details.", description_vi="Chi tiết duyệt và trả tài nguyên."),
                "link": nullable("string", en="Path of the booking in Base.", description_vi="Đường dẫn lượt đặt trong Base."),
                "system_id": nullable("integer", en="Base tenant id.", description_vi="Định danh tenant Base."),
                "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
                "updated_at": _TIME("Last update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
            }),
    ),
)
