# Siêu Trợ Lý Trạm Y Tế

Hệ thống **Siêu Trợ Lý AI chạy cục bộ / mạng nội bộ** được thiết kế riêng cho **Trạm Y tế tuyến cơ sở tại Việt Nam**: học tài liệu đa định dạng một lần duy nhất, tra cứu tốc độ cao không đọc lại toàn bộ tài nguyên (tiết kiệm tối đa token), xác thực độ chính xác 2 mức (**Tích Xanh 100%** / **Tích Vàng cần kiểm chứng**) và soạn thảo công văn, kế hoạch, báo cáo chuẩn **Nghị định 30/2020/NĐ-CP** xuất thẳng file Word (`.docx`).

## Tính năng cốt lõi

1. **Chuẩn hóa mọi tài liệu sang Markdown (`.md`) bằng `datalab-to/marker` — Học 1 lần, không đọc lại**
   - Hỗ trợ đa định dạng: **PDF** (chuyển đổi bằng [`datalab-to/marker`](https://github.com/datalab-to/marker) chế độ CPU ONNX `fast` — giữ nguyên bảng biểu, thứ tự đọc nhiều cột, tự OCR bản scan/lỗi font), **Word (`.docx`)** (bảo toàn bảng gộp, hộp chữ textbox, header/footer), **Excel (`.xlsx`, `.xlsm`, `.csv`)** (giải toàn bộ ô gộp `merged_cells`, gộp tiêu đề bảng nhiều tầng), **PowerPoint (`.pptx`)**, **HTML**, **Ảnh**, **Video**, **Âm thanh**, **TXT/MD**.
   - Mọi tệp đều được chuyển thành tệp **Markdown (`.md`) chuẩn hóa** lưu trong `data/markdown/` để bạn có thể **Xem định dạng bảng / Chỉnh sửa trực tiếp / Tải `.md` / Học lại chỉ mục** ngay trên giao diện.
   - Bộ chia đoạn tri thức thông minh (Table-Safe Markdown Chunking) không bao giờ cắt đôi bảng mà làm mất dòng tiêu đề cột; mỗi câu hỏi chỉ lọc 5–6 đoạn liên quan nhất trong vài mili-giây, tiết kiệm **90–99% token**.
   - Tự động nhận diện trùng lặp bằng mã băm SHA-256 (không học lặp cùng một tệp).

2. **Cơ chế xác thực 2 mức minh bạch (Tích Xanh vs Tích Vàng)**
   - **Tích Xanh (Chính xác 100%):** Chỉ được gắn khi mọi thông tin đều có căn cứ trực tiếp trong tài liệu Trạm đã học, kèm trích dẫn nguồn nguyên văn (tên tệp, trang/sheet, đoạn trích) và vượt qua lớp kiểm định tự động chống ảo giác (anti-hallucination guardrail).
   - **Tích Vàng (Tin cậy cao • Cần kiểm tra thêm):** Tự động gắn khi câu trả lời có phần tổng hợp ngoài tài liệu gốc, thiếu trích dẫn trực tiếp hoặc còn thông tin chưa có trong kho tài liệu — kèm ghi chú rõ phần nào cần cán bộ y tế kiểm tra lại.

3. **Soạn thảo Văn bản Trạm Y tế chuẩn Nghị định 30/2020/NĐ-CP**
   - Hỗ trợ 7 nhóm văn bản thực tế: **Công văn**, **Kế hoạch triển khai**, **Báo cáo**, **Tờ trình**, **Thông báo**, **Quyết định**, **Biên bản họp / giao ban**.
   - Tự động gắn thông tin từ **Hồ sơ Trạm Y tế** (Cơ quan chủ quản, Tên Trạm, Ký hiệu văn bản, Địa danh, Chức danh & Họ tên Trưởng Trạm) và đối chiếu số liệu từ Kho Kiến thức.
   - Xem trước trực tiếp trên trang **A4 chuẩn Times New Roman**, chỉnh sửa trực tiếp và **xuất file Word (`.docx`)** đúng lề chuẩn (Trái 3cm, Phải 1.5cm, Trên/Dưới 2cm).

4. **Tự động phân luồng & Xoay vòng đa Model (Tối ưu tối đa hạn mức miễn phí)**
   - Toàn bộ tài liệu, cơ sở dữ liệu tri thức (`data/knowledge.db`) và lịch sử hội thoại lưu cục bộ ngay trên máy tính Trạm Y tế.
   - Mặc định dùng **Google Gemini** kết hợp bộ **Smart Auto-Router**: tự động phân bổ các model hạn mức cao (`Gemini 3.5/3.1 Flash Lite`, `Gemma 4 31B/26B`) cho hỏi đáp & tóm tắt, ưu tiên model chuyên sâu cho soạn Công văn, và **tự động xoay vòng sang model kế tiếp khi gặp lỗi 429/404/503**.
   - Tích hợp nút **Quét Model từ API Key** để dò chính xác mã model đang mở trên tài khoản của bạn, **Bộ nhớ đệm Q&A** (tốn 0 lượt API cho câu hỏi lặp lại, tự làm mới khi có tài liệu mới) và **Bảng theo dõi hạn mức API hôm nay**.
   - Hỗ trợ chuyển sang **OpenAI**, **Groq** hoặc máy chủ nội bộ **Ollama** ngay trong mục Cài đặt.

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
3. Dán **Google Gemini API Key** (tạo tại [Google AI Studio](https://aistudio.google.com/apikey)), bấm **Quét Model từ API Key** để hệ thống tự dò và điền đúng chuỗi model đang mở cho tài khoản của bạn, sau đó bấm **Kiểm tra kết nối**.

## Chạy kiểm thử tự động

```bash
.venv/bin/pytest -v
```