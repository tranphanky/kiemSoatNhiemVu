# Siêu Trợ Lý Trạm Y Tế

Hệ thống **Siêu Trợ Lý AI chạy cục bộ / mạng nội bộ** được thiết kế riêng cho **Trạm Y tế tuyến cơ sở tại Việt Nam**: học tài liệu đa định dạng một lần duy nhất, tra cứu tốc độ cao không đọc lại toàn bộ tài nguyên (tiết kiệm tối đa token), xác thực độ chính xác 2 mức (**Tích Xanh 100%** / **Tích Vàng cần kiểm chứng**) và soạn thảo công văn, kế hoạch, báo cáo chuẩn **Nghị định 30/2020/NĐ-CP** xuất thẳng file Word (`.docx`).

## Tính năng cốt lõi

1. **Học một lần — Không bao giờ đọc lại toàn bộ tệp (Zero-Re-Read Hybrid RAG)**
   - Hỗ trợ đa định dạng: **PDF** (cả bản chữ & bản quét/scan tự động OCR), **Word (`.docx`)**, **Excel (`.xlsx`, `.csv`)**, **Ảnh (`.jpg`, `.png`, `.webp`)**, **Video (`.mp4`, `.mov`, `.webm`)**, **Âm thanh (`.mp3`, `.wav`, `.m4a`)**, **Văn bản (`.txt`, `.md`)**.
   - Khi tải lên, hệ thống trích xuất nội dung (giữ nguyên số trang, tên sheet, tiêu đề cột, bảng biểu, mốc thời gian), chia đoạn tri thức, tạo vector ngữ nghĩa + lập chỉ mục toàn văn SQLite FTS5 (hỗ trợ cả tiếng Việt có dấu và không dấu).
   - Khi đặt câu hỏi, hệ thống chỉ lọc đúng 5–6 đoạn liên quan nhất trong vài mili-giây thay vì đọc lại cả kho tài liệu — giúp phản hồi siêu nhanh và tiết kiệm **90–99% token**.
   - Tự động nhận diện trùng lặp bằng mã băm SHA-256 (không học lặp cùng một tệp).

2. **Cơ chế xác thực 2 mức minh bạch (Tích Xanh vs Tích Vàng)**
   - **Tích Xanh (Chính xác 100%):** Chỉ được gắn khi mọi thông tin đều có căn cứ trực tiếp trong tài liệu Trạm đã học, kèm trích dẫn nguồn nguyên văn (tên tệp, trang/sheet, đoạn trích) và vượt qua lớp kiểm định tự động chống ảo giác (anti-hallucination guardrail).
   - **Tích Vàng (Tin cậy cao • Cần kiểm tra thêm):** Tự động gắn khi câu trả lời có phần tổng hợp ngoài tài liệu gốc, thiếu trích dẫn trực tiếp hoặc còn thông tin chưa có trong kho tài liệu — kèm ghi chú rõ phần nào cần cán bộ y tế kiểm tra lại.

3. **Soạn thảo Văn bản Trạm Y tế chuẩn Nghị định 30/2020/NĐ-CP**
   - Hỗ trợ 7 nhóm văn bản thực tế: **Công văn**, **Kế hoạch triển khai**, **Báo cáo**, **Tờ trình**, **Thông báo**, **Quyết định**, **Biên bản họp / giao ban**.
   - Tự động gắn thông tin từ **Hồ sơ Trạm Y tế** (Cơ quan chủ quản, Tên Trạm, Ký hiệu văn bản, Địa danh, Chức danh & Họ tên Trưởng Trạm) và đối chiếu số liệu từ Kho Kiến thức.
   - Xem trước trực tiếp trên trang **A4 chuẩn Times New Roman**, chỉnh sửa trực tiếp và **xuất file Word (`.docx`)** đúng lề chuẩn (Trái 3cm, Phải 1.5cm, Trên/Dưới 2cm).

4. **Linh hoạt nền tảng AI & Bảo mật dữ liệu tại Trạm**
   - Toàn bộ tài liệu, cơ sở dữ liệu tri thức (`data/knowledge.db`) và lịch sử hội thoại lưu cục bộ ngay trên máy tính Trạm Y tế.
   - Mặc định hỗ trợ **Google Gemini** (mạnh tiếng Việt & xử lý đa phương tiện Ảnh/Video/PDF scan), đồng thời cho phép chuyển sang **OpenAI** hoặc máy chủ cục bộ tương thích (**Ollama**) ngay trong mục Cài đặt.

## Cài đặt & Khởi chạy nhanh

Yêu cầu: **Python 3.10 trở lên**.

### Trên Windows (máy tính Trạm Y tế)
Chỉ cần nhấp đúp vào tệp `start.bat`. Hệ thống sẽ tự tạo môi trường, cài thư viện và mở trình duyệt tại `http://localhost:8000`.

### Trên Linux / macOS
```bash
chmod +x start.sh
./start.sh
```

Truy cập trên trình duyệt: `http://localhost:8000` (các máy khác trong cùng mạng LAN của Trạm có thể truy cập qua `http://<IP-máy-chủ>:8000`).

## Cấu hình API Key AI

1. Mở mục **Hồ sơ & Cài đặt** trên giao diện web.
2. Điền thông tin **Hồ sơ Trạm Y tế** của bạn và bấm **Lưu Hồ sơ Trạm Y tế**.
3. Dán **Google Gemini API Key** (có thể tạo miễn phí tại [Google AI Studio](https://aistudio.google.com)) hoặc chuyển sang **OpenAI / Ollama**, sau đó bấm **Lưu cấu hình AI** và **Kiểm tra kết nối**.

## Chạy kiểm thử tự động

```bash
.venv/bin/pytest -v
```