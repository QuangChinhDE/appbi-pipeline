"""Booking 3.0: the tenant's bookings from the extapis gateway.

`POST https://extapis.<domain>/booking/v1/booking/list` (scope
`booking.read`), measured 2026-11-17 against base.vn with the BOOKING key:

* tenant-wide: the token names a tenant, not a person, so there is no
  username and no viewer filter -- hidden resources and others' pendings
  are included;
* page-number paging, `page` from 0 and `per_page` at most 100 (101 is
  `invalid_data`), with `has_more`; 21 bookings walked in one page, each
  once;
* `updated_from` (Unix seconds) filters on the server exactly: 11 of 11
  rows at or after the midpoint came back, none before;
* sorted here by `updated_at` ascending (`id` breaks ties) so pages are
  stable while an incremental read walks them;
* rows carry every column but `token` and `access_keys`; `form`, `results`,
  `approvals` and `data` are nested and kept as JSON.

The gateway has no `booking/v1/ping`: a connection check reads one page.
"""

from __future__ import annotations

from ._extapi import ExtapiConnector, ExtapiStream, Incremental, PageNumber, nullable

_TIME = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)  # noqa: E731

BOOKING_V3 = ExtapiConnector(
    app="booking", connector_id="booking-v3", title="Booking 3.0",
    icon_url="https://basev3-static-public.base.vn/fav/booking?color=9B59B6%2C2980B9%2C1ABC9C&angle=160",
    summary="Bookings of rooms, equipment and other resources from Base Booking.",
    summary_vi="Lịch đặt phòng, thiết bị và tài nguyên khác từ Base Booking.",
    docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for the Booking application as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho ứng dụng Booking trong header X-API-TOKEN.",
    scopes="booking.read",
    streams=(
        ExtapiStream(
            "booking", "booking/list", ("bookings",), ("id",),
            pages=PageNumber(size=100, size_param="per_page"),
            body={"sort_by": "updated_at", "sort_order": "asc"},
            incremental=Incremental(candidates=("updated_at", "created_at"),
                                    request_param="updated_from"),
            properties={
                "id": nullable("string", en="Booking id.", description_vi="Định danh lượt đặt."),
                "name": nullable("string", en="Booking title.", description_vi="Tiêu đề lượt đặt."),
                "content": nullable("string", en="Description.", description_vi="Nội dung mô tả."),
                "note": nullable("string", en="Note.", description_vi="Ghi chú."),
                "started_time": _TIME("Start of the booked slot, Unix seconds.",
                                      description_vi="Thời điểm bắt đầu, Unix timestamp (giây)."),
                "ended_time": _TIME("End of the booked slot, Unix seconds.",
                                    description_vi="Thời điểm kết thúc, Unix timestamp (giây)."),
                "date_index": nullable("integer", en="Day index of the slot.", description_vi="Chỉ số ngày của lượt đặt."),
                "status": nullable("integer", en="Status: pending, approved, rejected, cancelled or expired (stored number).",
                                   description_vi="Trạng thái: chờ duyệt, đã duyệt, từ chối, đã hủy hoặc hết hạn (giá trị số)."),
                "check_in_status": nullable("integer", en="Check-in status (stored number).",
                                            description_vi="Trạng thái check-in (giá trị số)."),
                "resource_id": nullable("string", en="Main resource id.", description_vi="Định danh tài nguyên chính."),
                "resource_ids": nullable("array", items={"type": "string"}, en="All booked resource ids.",
                                         description_vi="Các tài nguyên được đặt."),
                "service_id": nullable("string", en="Booking service id.", description_vi="Định danh dịch vụ đặt chỗ."),
                "service_header": nullable("object", en="Service snapshot (id, name, model).",
                                           description_vi="Thông tin dịch vụ (id, tên, model)."),
                "parent_id": nullable("string", en="Parent booking id.", description_vi="Định danh lượt đặt cha."),
                "repeated_booking_id": nullable("string", en="Recurring series id.",
                                                description_vi="Định danh chuỗi đặt lặp lại."),
                "assign_to": nullable("integer", en="Assignee user id.", description_vi="User được giao."),
                "user_id": nullable("integer", en="Booker user id.", description_vi="User đặt chỗ."),
                "followers": nullable("array", items={"type": "integer"}, en="Follower user ids.",
                                      description_vi="Các user theo dõi."),
                "approvals": nullable("object", en="Approval flow and stages.", description_vi="Luồng và các bước duyệt."),
                "results": nullable("array", en="Actions taken (at, action, user_id).",
                                    description_vi="Các thao tác đã thực hiện (thời điểm, hành động, user)."),
                "form": nullable("array", en="Custom field values.", description_vi="Giá trị các trường tùy chỉnh."),
                "deadline": _TIME("Approval deadline, Unix seconds.", description_vi="Hạn duyệt, Unix timestamp (giây)."),
                "data": nullable("object", en="Extra data (approval request, comments).",
                                 description_vi="Dữ liệu bổ sung (yêu cầu duyệt, bình luận)."),
                "resource_exports": nullable("array", en="Resource snapshots (id, name, color, service).",
                                             description_vi="Thông tin các tài nguyên (id, tên, màu, dịch vụ)."),
                "system_id": nullable("integer", en="Tenant id.", description_vi="Định danh tenant."),
                "link": nullable("string", en="Link to the booking in Base.", description_vi="Đường dẫn tới lượt đặt trong Base."),
                "created_at": _TIME("Creation time, Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
                "updated_at": _TIME("Update time, Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
            }),
    ),
)
