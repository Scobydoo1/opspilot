# OpsPilot – Project brief

Source: `OpsPilot roadmap.pdf` (20/12/2026). Updated whenever a point changes.

## Mục tiêu
AI agent chẩn đoán sự cố trên hệ thống microservices nhỏ chạy Kubernetes, đề
xuất cách sửa và chỉ hành động khi người vận hành duyệt. Dùng cho CV và phỏng
vấn (DevOps / SRE / AI tooling). Thành công = demo chạy được trong 5 phút và có
số liệu đo thật (độ chính xác chẩn đoán trên 30 sự cố, thời gian chẩn đoán,
0 hành động chưa duyệt, chi phí mỗi lần chẩn đoán, p95 latency).

## Quy mô
1 người dùng (người vận hành), 1 cluster local, 3 service + 1 PostgreSQL, dữ
liệu demo nhỏ. Bộ eval 30 sự cố × 3 lần chạy.

## Stack & chạy ở đâu
- Laptop 16 GB RAM (đã kiểm tra: 16,9 GB). Windows 11; cluster chạy trong WSL2
  (kind), không dùng cloud trả phí.
- FastAPI (Python 3.12) cho gateway + orders, Spring Boot 4 (Java 21) cho
  payments, PostgreSQL 16, Helm, Argo CD, GitHub Actions → GHCR, Terraform.
- Prometheus + Alertmanager, Grafana, Loki + Promtail, OpenTelemetry → Tempo.
- Agent Python + MCP SDK + Claude: `claude-haiku-5-5` cho cả demo lẫn eval để
  rẻ nhất (đổi 23/12/2026; trước đó demo dùng Sonnet 5.5). Đổi model qua `.env`.
- Backend `sim` (cluster mô phỏng trong repo) để test và chạy offline khi chưa
  có Docker/kind (đã chọn 20/12/2026).

## Ràng buộc
- Thời gian: 21/12/2026 – 31/1/2027, 2–3 giờ/ngày.
- Ngân sách: chỉ token LLM, dự kiến < 10 USD cho cả dự án.
- Bắt buộc: mọi hành động restart/rollback/scale phải qua bước duyệt y/n;
  không bao giờ xóa dữ liệu; không commit secret, `.env`, `logs/`; không bịa
  số liệu eval.
- Không làm trong MVP: web UI riêng, nhiều cluster, multi-tenant, tự sửa không
  cần duyệt, deploy cloud trả phí.
- Máy hiện chưa có Docker, WSL, kind, kubectl, helm, make, k6 (kiểm tra
  20/12/2026). Lệnh cài nằm trong `docs/setup.md`.

## Đầu ra
- Code monorepo theo cấu trúc trong roadmap (+ `simcluster/`).
- README (vấn đề, kiến trúc, cách chạy, bảng kết quả sinh từ CSV, giới hạn).
- Sơ đồ kiến trúc draw.io + PNG trong `docs/`.
- Dòng CV sinh từ `evals/results/` bằng script (chỉ số đã đo).
- Video demo 3–5 phút và luyện kể STAR: người dùng tự làm.

## Xong khi
- Tuần 1: `make up` → mọi pod Running/Ready; POST `/orders` qua gateway trả
  `payment_status: APPROVED`; `make smoke` thấy cùng `request_id` ở 3 pod.
- Tuần 2: scale PostgreSQL về 0 → cảnh báo trong Alertmanager vài phút sau,
  dashboard thấy lỗi.
- Tuần 3: `chaos run <id>` / `chaos restore <id>` chạy được, có đáp án cho 30
  sự cố.
- Tuần 4: gây INC-02, agent chẩn đoán đúng, đề xuất rollback, duyệt, hệ thống
  hồi phục.
- Tuần 5: có bảng kết quả đủ số liệu trong phần "Số liệu cần đo".
- Tuần 6: người lạ clone repo chạy được theo README; CV có dòng OpsPilot với số
  liệu đã đo.
- Phần làm được trên máy hiện tại (không cluster): `pytest` và `mvn test` xanh,
  chaos + agent + eval chạy end-to-end trên backend `sim`.
