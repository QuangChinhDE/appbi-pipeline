"""Base BPM 3.0 — services, and the jobs of every service, or of one.

Shaped after `docs/base-api/base_bpm.yaml`: two streams, `service` (`services`)
and `job` (`job/list`). `job/list` answers for one service at a time, so jobs
are read once per service; `service_id` in the source settings, when filled
in, narrows that to the one service named.

Measured on 2026-10-19 against `extapis.base.vn/bpm`:

* `services` returns every active service in one response; no pagination
* `job/list` without `status` returns every status; `per_page` caps at 100;
  `next_cursor` is sent back verbatim as `cursor` and is null on the last page
* a key without a scope is refused 403 `scope_required`

Measured on 2026-12-29 on base.vn: `job/list` has no "every service" form.
`service_id` absent, null or empty is 400 `service_id_required`, and an id the
key cannot see (`0` included) is 404 `not_found`. `services` lists active
services only, so jobs of a deactivated service are not read.

Kept from the measured connector rather than the YAML, because the YAML's
choices lose data:

* `sort_by` is `updated`, not `newest`: page one in creation order and later
  pages in update order skipped jobs (29 of 30 read at per_page 3)
* the incremental cursor is a real column (`updated_at`, `created_at`,
  `finished_at` or `id`, the workspace picks), sent as `updated_at_from`,
  which filters on `updated_at`; the YAML's cursor was
  "now minus 60 seconds" stamped on every record, which records when the sync
  ran rather than what it read

Custom field values (`data`) appear only for fields a service manager has
allowlisted under Service settings -> Public API.
"""

from __future__ import annotations

from ._extapi import BodyField, ExtapiConnector, ExtapiStream, Incremental, Parent, nullable

#: The largest page `job/list` accepts.
JOB_PAGE_SIZE = 100

#: The real columns of a job a cursor may be. `updated_at` is the one
#: `updated_at_from` filters on (measured 2026-11-21 on base.com.vn: a mark at
#: the median returned exactly the 28 of 56 jobs at or after it).
JOB_CURSORS = ("updated_at", "created_at", "finished_at", "id")

#: What `job/list` and `job/get` both return for a job.
JOB_PROPERTIES = {
    "id": nullable("integer", en="Job id, increasing with creation.", description_vi="Id job, tăng dần theo thời gian tạo."),
    "name": nullable("string", en="Job title.", description_vi="Tiêu đề job."),
    "counter": nullable("integer", en="Sequence number within the service; 0 when unnumbered.",
                        description_vi="Số thứ tự trong service; 0 nếu service không đánh số."),
    "counter_display": nullable("string", en="Formatted job number, e.g. REQ-2026-0002.",
                                description_vi="Mã job hiển thị, ví dụ REQ-2026-0002."),
    "status": nullable("integer", en="Status code: 0 active, 120 failed; see status_label.",
                       description_vi="Mã trạng thái: 0 đang chạy, 120 lỗi; xem status_label."),
    "status_label": nullable("string", en="Status: active, done, failed or cancelled.",
                             description_vi="Trạng thái: active, done, failed hoặc cancelled."),
    "service_id": nullable("string", en="Service the job was filed in.", description_vi="Service chứa job."),
    "created_by": nullable("integer", "string", en="User id of who created the job.",
                           description_vi="User id người tạo job."),
    "created_at": nullable("integer", en="When the job was created, Unix seconds.",
                           description_vi="Thời điểm tạo job, Unix timestamp (giây)."),
    "updated_at": nullable("integer", en="When the job was last changed, Unix seconds.",
                           description_vi="Thời điểm job được cập nhật gần nhất, Unix timestamp (giây)."),
    "finished_at": nullable("integer", en="When the job finished, Unix seconds; 0 while running.",
                            description_vi="Thời điểm job kết thúc, Unix timestamp (giây); 0 khi chưa xong."),
    "url": nullable("string", en="Link to the job in BPM.", description_vi="Đường dẫn tới job trên BPM."),
    "data": nullable("object", en="Custom field values the service allows the API to return.",
                     description_vi="Giá trị trường tùy chỉnh mà service cho phép API trả về."),
}

BPM = ExtapiConnector(
    app="bpm",
    title="BPM 3.0",
    summary="Services and their jobs from Base BPM, for every service or one you choose.",
    summary_vi="Service và job từ Base BPM, của mọi service hoặc một service được chọn.",
    docs_url="https://bpm.base.vn/",
    key_help=(
        "The BPM API key (X-API-TOKEN), issued in the platform Settings app. "
        "It needs the services:read and job:read scopes."
    ),
    key_help_vi=(
        "API key của BPM (X-API-TOKEN), tạo trong ứng dụng Settings của hệ "
        "thống. Key cần có scope services:read và job:read."
    ),
    scopes="the services:read and job:read scopes",
    password=True,
    body_fields=(
        BodyField(
            name="service_id",
            title="Service ID",
            title_vi="ID service",
            description=(
                "Optional. Leave it empty to read the jobs of every active service, "
                "one or more requests per service. Fill in one id, from Service "
                "settings -> Public API, to read only that service. If a pipeline "
                "has already synced jobs incrementally, clear its cursor after "
                "changing this, or older jobs of the other services are skipped."
            ),
            description_vi=(
                "Không bắt buộc. Để trống để đọc job của mọi service đang hoạt "
                "động, mỗi service ít nhất một request. Điền một id, lấy ở Service "
                "settings -> Public API, để chỉ đọc service đó. Nếu pipeline đã "
                "từng đồng bộ job kiểu incremental, hãy xóa cursor sau khi đổi ô "
                "này, nếu không job cũ của các service khác sẽ bị bỏ qua."
            ),
            required=False,
        ),
    ),
    streams=(
        ExtapiStream(
            name="service",
            path="services",
            extract=("services",),
            primary_key=("id",),
            properties={
                "id": nullable("string", en="Service id.", description_vi="Id service (quy trình)."),
                "name": nullable("string", en="Service name.", description_vi="Tên service."),
                "status": nullable("integer", en="1 active.", description_vi="1 đang hoạt động."),
            },
        ),
        ExtapiStream(
            name="job",
            path="job/list",
            extract=("jobs",),
            primary_key=("id",),
            parent=Parent(stream="service", partition_field="parent_id",
                          narrowed_by="service_id"),
            body={
                "service_id": "{{ stream_partition.parent_id }}",
                "per_page": JOB_PAGE_SIZE,
                # Not cosmetic. The first page defaults to `newest` (creation
                # order) while every cursor page walks last-update order, so a
                # job created early but edited recently fell between the two
                # and was never read: measured, 29 of 30 jobs at per_page 3.
                # `updated` makes page one agree with the cursor.
                "sort_by": "updated",
            },
            paginate=True,
            incremental=Incremental(candidates=JOB_CURSORS,
                                    request_param="updated_at_from"),
            properties=JOB_PROPERTIES,
        ),
    ),
)
