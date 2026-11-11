# Base.vn connectors — API chưa kiểm chứng được hoặc đang lỗi

Cập nhật: 2026-11-11. Người đọc: owner repo `appbi-pipeline`.

Mỗi mục ghi: API, hiện trạng đo được, ảnh hưởng tới connector, việc cần làm. Chi tiết từng lần gọi nằm trong `D:\Test case\API_Test_Cases.xlsx` (mã test case ở cột cuối). Ghi chú riêng theo app nằm ở `backend/app/resources/connector_docs/source-base-<app>.txt`.

## 1. Chặn hoàn toàn — chưa có connector

| App | API | Hiện trạng (2026-11-11) | Việc cần làm | Test case |
|---|---|---|---|---|
| Task 3.0 | Mọi route `/task/v1/*`, kể cả `ping` | `extapis.base.vn` trả 404 `fault filter abort`; `api-v3.rework.com` (host theo tài liệu) trả 500 cùng thông báo. Cùng gateway, Workflow/Hiring/Project trả PONG. | Team API xác nhận prefix gateway của Task v3. Khi có: build connector với field `username` (gợi ý `mytest01`), logo `https://basev3-static-public.base.vn/fav/task?color=3B82F6%2C6366F1%2C8B5CF6&angle=315`. | TK-001…005 |
| Request 3.0 | `/request/v1/ping`, `service/all`, `request/list` | 404 `{"status":0,"error":"not_found"}` | Team API xác nhận Request đã deploy trên `extapis.base.vn` chưa, và đường dẫn đúng. | RQ-001 |

## 2. Có connector, nhưng còn API chưa dùng được

| App | API | Hiện trạng | Ảnh hưởng | Việc cần làm |
|---|---|---|---|---|
| Lead 3.0 | `service/get.segments`, `service/get.statuses` | HTTP 200, status 1, mảng rỗng ở cả 2 service | Chưa có mẫu để xác định khóa chính và schema, nên chưa làm stream | Tạo segment/status trong workspace test rồi đo lại (LD-001) |
| Sales | `pipeline/get.forecasts` | Bắt buộc `forecast_service_id`, tài liệu không nói lấy ở đâu | Chưa làm stream | Team Sales cho biết nguồn của `forecast_service_id` |
| Sales | `deal/get.forecasts` | Trả rỗng với mọi deal đã thử; phải gọi từng deal (~1.500 request/lần sync) | Chưa làm stream | Có dữ liệu mẫu thì đo lại |
| Hiring 3.0 | `opening/list`, `candidate/list` | Chưa thử `updated_from` | Hai stream đang full refresh | Đo bộ lọc thời gian; nếu có thì thêm incremental (quy tắc của repo) |

## 3. Lỗi phía API làm connector có thể mất hoặc đọc thừa dữ liệu

| App | API | Lỗi | Connector đang xử lý thế nào | Đề nghị gửi team API |
|---|---|---|---|---|
| Sales | `pipeline/deals`, `account/list`, `contact/list` | Phân trang theo page làm mất bản ghi (996/999 ở 100/trang) | Dùng `limit=1000` để ít trang nhất. Danh sách >1.000 bản ghi vẫn có thể thiếu. Hiện có 1.698 deal, 1.044 account, 1.072 contact → **đã vượt 1.000, chưa đo lại** | Cursor theo id |
| Sales | `pipeline/get.logs` | Tối đa 200 log/lần dù tài liệu ghi 1.000; `before` loại hẳn giây làm mốc | Đọc lại giây cuối (cần Append + Deduped); >200 log trong cùng 1 giây bị bỏ | Cursor theo id |
| Lead 3.0 | `lead/list` | Phân trang theo page làm mất bản ghi (103/111 ở 7/trang) | `limit=200`; service >200 lead có thể thiếu. Chưa đo lại | Cursor theo id |
| Dataset | `dataset/records` | Tối đa 50 record mỗi dataset, không có tham số phân trang nào có tác dụng (đo: 50/5.505) | **Đang mất dữ liệu** ở dataset >50 record | Bổ sung phân trang và bộ lọc `last_update` |
| BPM | `job/list`, `job/get` | Record không có `last_update` | Không cursor nào bắt được job cũ vừa sửa | Thêm `last_update` vào record |
| Project 3.0 | `task/list` | Không lọc được theo thời gian cập nhật | Incremental lọc phía client, mỗi lần sync vẫn gọi mọi project | Bổ sung `updated_from` |
| Project 3.0 | `task/get.activity` | Event không có id | Khóa ghép `(task_id, at, action, user_id)` | Bổ sung id |
| E-Office 3.0 | `doc/list` | Bỏ qua `updated_from` / `updated_at_from` / `since` | Incremental lọc phía client, mỗi lần sync đọc toàn bộ | Bổ sung bộ lọc thời gian |
| Project 3.0 | `task/get.comments` | Bỏ qua bộ lọc thời gian | Incremental lọc phía client, mỗi task 1 request | Bổ sung bộ lọc thời gian |
| Workflow (v1) | `workflows/get` | Bỏ qua mọi tham số kích thước trang, luôn 20/trang | Đã sửa: không gửi `limit`, dừng khi gặp trang rỗng | Tài liệu nên ghi rõ |
| WeWork | `task/list` (extapi/v3) | (a) Không lọc được theo dự án. (b) 256/6.969 task có `last_update` ở tương lai (tới ~14/12/2026) | (a) Bỏ tùy chọn "Only these projects" cho stream `task`. (b) Lọc phía client: task có ngày tương lai chỉ được lấy khi tới ngày đó | (a) Thêm bộ lọc `project_id`. (b) Xác nhận ý nghĩa `last_update` tương lai (task hẹn giờ?) |

## 4. Chưa kiểm chứng lại trong đợt này

- **BPM, Dataset**: file `BASE V3 CREDENTIAL.txt` không có key của hai app này, nên mọi hạn chế ở mục 3 là số đo cũ (2026-10-20…22).
- **Sales, Lead — mất bản ghi khi phân trang**: chưa đo lại; dữ liệu Sales nay đã vượt ngưỡng 1.000.
- **WeWork `task/list` đọc toàn workspace từ đầu**: đã dừng sau hơn 25 phút; mới kiểm chứng trên 6.969 task (từ `updated_from=1790000000`). Lần sync đầu trên workspace lớn sẽ rất lâu.
- **Domain `basevn.tech`**: connector chỉ cho chọn `base.vn` / `base.com.vn` (giữ nguyên theo quyết định 2026-11-11). Các test trên basevn.tech chỉ chạy được bằng script, không chạy được qua app.

## 5. Ghi chú chung

- Gateway thực tế là `https://extapis.<domain>/<app>/v1/` với header `X-API-TOKEN`; host `api-v3.{domain}` trong tài liệu không dùng được trên base.vn.
- Các app v3 đọc "với tư cách một người": cần `username` đang hoạt động trong workspace (đã test với `mytest01`). Dữ liệu trả về phụ thuộc quyền của user đó.
- Kiểm tra kiểu dữ liệu bằng `scripts/check-extapi-types.py` (2026-11-11): Sales, Project, Lead — 0 field lệch.
