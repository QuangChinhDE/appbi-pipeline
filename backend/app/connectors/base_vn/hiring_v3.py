"""Read-only Hiring public API streams verified against extapis.base.vn."""
from __future__ import annotations

from ._extapi import BodyField, ExtapiConnector, ExtapiStream, Incremental, PageNumber, Parent, nullable

_PAGE = PageNumber(size=100)
_ID = nullable("string", en="Base identifier.", description_vi="Định danh Base.")
_NAME = nullable("string", en="Display name.", description_vi="Tên hiển thị.")
_TIME = lambda en, description_vi: nullable("integer", en=en, description_vi=description_vi)
_USERS = {"type": "integer"}

HIRING_V3 = ExtapiConnector(
    app="hiring", connector_id="hiring-v3", title="Hiring 3.0",
    icon_url="https://basev3-static-public.base.vn/fav/hiring?color=6366F1%2C8B5CF6%2CEC4899&angle=50",
    summary="Talent pools, openings, candidates and the blocklist from Base Hiring.",
    summary_vi="Kho ứng viên, tin tuyển dụng, ứng viên và danh sách chặn từ Base Hiring.",
    docs_url="https://data-service-api.vercel.app/",
    key_help="Use an API key issued for the Hiring application as X-API-TOKEN.",
    key_help_vi="Dùng API key được cấp cho ứng dụng Hiring trong header X-API-TOKEN.",
    scopes="read access to the hiring application",
    # Keys on base.com.vn are issued with a password: without X-API-PASSWORD
    # Dataset and Workflow 3.0 answered 401 (measured 2026-11-23). Offered here
    # by analogy -- same gateway -- not measured on this application.
    password=True,
    body_fields=(BodyField("username", "Read as username", title_vi="Đọc theo username",
                           description="Active Base username used for Hiring reads, for example mytest01.",
                           description_vi="Username Base đang hoạt động dùng để đọc dữ liệu Hiring, ví dụ mytest01."),),
    streams=(
        ExtapiStream("pool", "pool/list", ("pools",), ("id",), {
            "id": _ID, "name": _NAME, "code": nullable("string", en="Pool code.", description_vi="Mã kho ứng viên."),
            "access": nullable("string", en="Visibility level.", description_vi="Mức hiển thị."),
            "owners": nullable("array", items=_USERS, en="Owner user ids.", description_vi="Các user sở hữu."),
            "followers": nullable("array", items=_USERS, en="Follower user ids.", description_vi="Các user theo dõi."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây).")}),
        ExtapiStream("opening", "opening/list", ("openings",), ("id",), pages=_PAGE, properties={
            "id": _ID, "name": _NAME, "metatype": nullable("string", en="Record kind.", description_vi="Loại bản ghi."),
            "codename": nullable("string", en="Opening code.", description_vi="Mã vị trí tuyển dụng."),
            "status": nullable("integer", "string", en="Opening status.", description_vi="Trạng thái vị trí tuyển dụng."),
            "service_id": nullable("string", en="Hiring service id.", description_vi="Định danh service tuyển dụng."),
            "pool_id": nullable("string", en="Talent pool id.", description_vi="Định danh kho ứng viên."),
            "owners": nullable("array", items=_USERS, en="Owner user ids.", description_vi="Các user sở hữu."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây).")}),
        ExtapiStream("candidate", "candidate/list", ("candidates",), ("id",), pages=_PAGE, properties={
            "id": _ID, "name": _NAME, "email": nullable("string", en="Email address.", description_vi="Địa chỉ email."),
            "phone": nullable("string", en="Phone number.", description_vi="Số điện thoại."),
            "status": nullable("integer", "string", en="Candidate status.", description_vi="Trạng thái ứng viên."),
            "service_id": nullable("string", en="Hiring service id.", description_vi="Định danh service tuyển dụng."),
            "opening_id": nullable("string", en="Opening id.", description_vi="Định danh vị trí tuyển dụng."),
            "stage_id": nullable("string", en="Current stage id.", description_vi="Định danh giai đoạn hiện tại."),
            "owner_id": nullable("integer", en="Owner user id.", description_vi="User phụ trách."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây).")}),
        # contact/list needs pool_id ("this workspace has no default talent
        # pool"); `updated_from` filters on the server (measured 4 of 5).
        ExtapiStream("contact", "contact/list", ("contacts",), ("id",), pages=_PAGE,
                     body={"pool_id": "{{ stream_partition.pool_id }}"},
                     parent=Parent(stream="pool", partition_field="pool_id"),
                     incremental=Incremental(candidates=("created_at", "updated_at"), request_param="updated_from"),
                     properties={
            "id": _ID, "name": _NAME,
            "first_name": nullable("string", en="First name.", description_vi="Tên."),
            "last_name": nullable("string", en="Last name.", description_vi="Họ."),
            "email": nullable("string", en="Email address.", description_vi="Địa chỉ email."),
            "phone": nullable("string", en="Phone number.", description_vi="Số điện thoại."),
            "title": nullable("string", en="Job title.", description_vi="Chức danh."),
            "status": nullable("integer", en="Contact status.", description_vi="Trạng thái liên hệ."),
            "starred": nullable("integer", en="Whether starred.", description_vi="Cho biết được gắn sao."),
            "score": nullable("integer", en="Score.", description_vi="Điểm."),
            "labels": nullable("array", en="Labels.", description_vi="Nhãn."),
            "sources": nullable("array", en="Sources.", description_vi="Nguồn."),
            "pool_id": nullable("string", en="Talent pool id.", description_vi="Định danh kho ứng viên."),
            "user_id": nullable("integer", en="Owner user id.", description_vi="User phụ trách."),
            "owners": nullable("array", items=_USERS, en="Owner user ids.", description_vi="Các user sở hữu."),
            "followers": nullable("array", items=_USERS, en="Follower user ids.", description_vi="Các user theo dõi."),
            "candidates_count": nullable("integer", en="Number of applications.", description_vi="Số lần ứng tuyển."),
            "apply_time": _TIME("Last application time in Unix seconds; 0 when none.", description_vi="Thời điểm ứng tuyển gần nhất, Unix timestamp (giây); 0 nếu chưa có."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây)."),
            "fields": nullable("array", en="Custom field values.", description_vi="Giá trị trường tùy chỉnh.")}),
        ExtapiStream("blocklist", "contact/blacklist", ("blacklist",), ("id",), pages=_PAGE, properties={
            "id": _ID, "name": _NAME, "email": nullable("string", en="Blocked email.", description_vi="Email bị chặn."),
            "phone": nullable("string", en="Blocked phone number.", description_vi="Số điện thoại bị chặn."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây).")}),
        # stage/list needs service_id or opening_id; there is no pipeline
        # list, so it is read per opening. Openings of one pipeline return the
        # same stages: deduplicate on id.
        ExtapiStream("stage", "stage/list", ("stages",), ("id",),
                     body={"opening_id": "{{ stream_partition.opening_id }}"},
                     parent=Parent(stream="opening", partition_field="opening_id"),
                     properties={
            "id": _ID, "name": _NAME,
            "service_id": nullable("string", en="Hiring pipeline id.", description_vi="Định danh pipeline tuyển dụng."),
            "report_key": nullable("string", en="Reporting key of the stage.", description_vi="Khóa báo cáo của giai đoạn."),
            "order_index": nullable("integer", en="Position in the pipeline.", description_vi="Thứ tự trong pipeline."),
            "created_at": _TIME("Creation time in Unix seconds.", description_vi="Thời điểm tạo, Unix timestamp (giây)."),
            "updated_at": _TIME("Update time in Unix seconds.", description_vi="Thời điểm cập nhật, Unix timestamp (giây).")}),
        # interview/list needs candidate_id and answers unpaged. No change
        # timestamp (`time` is when it takes place), so full refresh only.
        ExtapiStream("interview", "interview/list", ("interviews",), ("id",),
                     body={"candidate_id": "{{ stream_partition.candidate_id }}"},
                     parent=Parent(stream="candidate", partition_field="candidate_id"),
                     properties={
            "id": _ID, "name": _NAME,
            "candidate_id": nullable("string", en="Candidate id.", description_vi="Định danh ứng viên."),
            "opening_id": nullable("string", en="Opening id.", description_vi="Định danh vị trí tuyển dụng."),
            "service_id": nullable("string", en="Hiring pipeline id.", description_vi="Định danh pipeline tuyển dụng."),
            "interview_service_id": nullable("string", en="Interview service id.", description_vi="Định danh service phỏng vấn."),
            "type": nullable("string", en="Interview type, e.g. video.", description_vi="Hình thức phỏng vấn, ví dụ video."),
            "time": _TIME("Scheduled start in Unix seconds.", description_vi="Thời điểm bắt đầu, Unix timestamp (giây)."),
            "duration": nullable("integer", en="Duration in minutes.", description_vi="Thời lượng (phút)."),
            "status": nullable("string", en="Interview status.", description_vi="Trạng thái buổi phỏng vấn."),
            "confirmed": nullable("string", en="Candidate confirmation.", description_vi="Xác nhận của ứng viên."),
            "starred": nullable("integer", en="Whether starred.", description_vi="Cho biết được gắn sao."),
            "score": nullable("number", en="Score.", description_vi="Điểm."),
            "location": nullable("string", en="Location or meeting link.", description_vi="Địa điểm hoặc link họp."),
            "interviewers": nullable("array", items={"type": "string"}, en="Interviewer user ids.", description_vi="Các user phỏng vấn."),
            "user_id": nullable("integer", en="Owner user id.", description_vi="User phụ trách.")}),
    ),
)
