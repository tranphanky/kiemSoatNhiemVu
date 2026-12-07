"""Automated tests for Siêu Trợ Lý Trạm Y Tế."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from openpyxl import Workbook

import app.main as main_module
from app.database import Database
from app.document_studio import build_nd30_docx_bytes, generate_official_document
from app.ingestion import ingest_uploaded_file
from app.retrieval import hybrid_search
from app.verification import enforce_verification_guardrails


@pytest.fixture()
def temp_db(tmp_path: Path):
    return Database(tmp_path / "test_knowledge.db")


def _make_sample_docx_bytes() -> bytes:
    doc = DocxDocument()
    doc.add_heading("I. QUY ĐỊNH KHÁM BỆNH BHYT", level=1)
    doc.add_paragraph("Trạm Y tế tiếp nhận khám chữa bệnh BHYT từ thứ Hai đến thứ Sáu, bắt đầu lúc 07h30.")
    table = doc.add_table(rows=2, cols=3)
    table.rows[0].cells[0].text = "Mã thuốc"
    table.rows[0].cells[1].text = "Tên thuốc"
    table.rows[0].cells[2].text = "Tồn kho tối thiểu"
    table.rows[1].cells[0].text = "ADR-01"
    table.rows[1].cells[1].text = "Adrenalin 1mg/1ml"
    table.rows[1].cells[2].text = "20 ống"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_sample_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "ChiTieu2026"
    ws.append(["STT", "Chỉ tiêu chuyên môn", "Mục tiêu năm 2026", "Đơn vị phụ trách"])
    ws.append([1, "Tỷ lệ tiêm chủng đầy đủ trẻ dưới 1 tuổi", "96%", "Tổ Tiêm chủng"])
    ws.append([2, "Quản lý điều trị tăng huyết áp tại Trạm", "420 bệnh nhân", "Phòng Khám"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_multiformat_learn_once_and_duplicate_detection(temp_db: Database):
    docx_bytes = _make_sample_docx_bytes()
    xlsx_bytes = _make_sample_xlsx_bytes()

    r1 = asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Quy_dinh_KCB.docx",
            file_bytes=docx_bytes,
            category="Chuyên môn y tế",
        )
    )
    assert r1["duplicate"] is False
    assert r1["document"]["status"] == "ready"
    assert r1["document"]["chunk_count"] >= 1

    # Uploading identical content must be detected as duplicate (Learn Once!)
    r1_dup = asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Quy_dinh_KCB_copy.docx",
            file_bytes=docx_bytes,
            category="Chuyên môn y tế",
        )
    )
    assert r1_dup["duplicate"] is True

    # Excel ingestion preserves sheet name & headers
    r2 = asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Chi_tieu_TYT_2026.xlsx",
            file_bytes=xlsx_bytes,
            category="Báo cáo & Số liệu",
        )
    )
    assert r2["duplicate"] is False
    chunks = temp_db.get_document_chunks(r2["document"]["id"])
    assert any("ChiTieu2026" in c["location"] and "96%" in c["content"] for c in chunks)


def test_zero_reread_hybrid_search_accent_and_non_accent(temp_db: Database):
    asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Chi_tieu_TYT_2026.xlsx",
            file_bytes=_make_sample_xlsx_bytes(),
            category="Báo cáo & Số liệu",
        )
    )
    asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Quy_dinh_KCB.docx",
            file_bytes=_make_sample_docx_bytes(),
            category="Chuyên môn y tế",
        )
    )

    # Search WITHOUT Vietnamese accents must still hit accurately
    res = asyncio.run(
        hybrid_search(db=temp_db, query="ty le tiem chung day du nam 2026", top_k=3)
    )
    assert len(res["chunks"]) >= 1
    assert "96%" in res["chunks"][0]["content"]
    assert res["stats"]["elapsed_ms"] < 2000


def test_verification_guardrails_prevent_false_green():
    retrieved = [
        {
            "id": 101,
            "document_id": 1,
            "document_name": "Lich_tiem.pdf",
            "location": "Trang 1",
            "section_title": "Lịch tiêm",
            "content": "Lịch tiêm chủng mở rộng cố định ngày 25 và 26 hàng tháng.",
            "relevance": 0.85,
        }
    ]

    # Case 1: Genuine green answer with valid citation & high confidence
    ok_green = enforce_verification_guardrails(
        {
            "answer": "Lịch tiêm cố định ngày 25 và 26 hàng tháng.",
            "verification": "green",
            "confidence_percent": 100,
            "verification_reason": "Khớp trực tiếp tài liệu.",
            "citations": [{"chunk_id": 101, "quote": "ngày 25 và 26 hàng tháng"}],
            "missing_info": "",
        },
        retrieved,
        top_score=0.85,
    )
    assert ok_green["verification"] == "green"
    assert len(ok_green["citations"]) == 1
    assert ok_green["citations"][0]["document_name"] == "Lich_tiem.pdf"

    # Case 2: Model claims green but hallucinates non-existent chunk_id -> MUST downgrade to yellow!
    fake_green = enforce_verification_guardrails(
        {
            "answer": "Lịch tiêm là ngày 10.",
            "verification": "green",
            "confidence_percent": 100,
            "citations": [{"chunk_id": 9999, "quote": "ngày 10"}],
            "missing_info": "",
        },
        retrieved,
        top_score=0.85,
    )
    assert fake_green["verification"] == "yellow"
    assert fake_green["citations"] == []

    # Case 3: No retrieved chunks -> MUST downgrade to yellow!
    empty_kb = enforce_verification_guardrails(
        {
            "answer": "Phác đồ điều trị...",
            "verification": "green",
            "confidence_percent": 99,
            "citations": [{"chunk_id": 101, "quote": "..."}],
            "missing_info": "",
        },
        [],
        top_score=0.0,
    )
    assert empty_kb["verification"] == "yellow"


def test_nd30_document_draft_and_docx_export(temp_db: Database):
    temp_db.update_station_profile(
        {
            "parent_agency": "TRUNG TÂM Y TẾ HUYỆN BA VÌ",
            "station_name": "TRẠM Y TẾ XÃ MINH QUANG",
            "station_code": "TYT",
            "locality": "Minh Quang",
            "head_title": "TRƯỞNG TRẠM",
            "head_name": "BS. Trần Thị Lan",
        }
    )

    draft = asyncio.run(
        generate_official_document(
            db=temp_db,
            doc_type="ke_hoach",
            prompt="Triển khai chiến dịch tiêm chủng mở rộng tháng 12/2026 tại Trạm Y tế",
            recipient="Ủy ban nhân dân xã Minh Quang",
        )
    )
    assert draft["doc_type"] == "ke_hoach"

    docx_bytes = build_nd30_docx_bytes(draft, temp_db.get_station_profile())
    assert len(docx_bytes) > 5000

    # Verify generated DOCX structure using python-docx
    parsed = DocxDocument(io.BytesIO(docx_bytes))
    all_text = "\n".join(p.text for p in parsed.paragraphs)
    for tbl in parsed.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_text += "\n" + cell.text

    assert "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" in all_text
    assert "TRẠM Y TẾ XÃ MINH QUANG" in all_text
    assert "BS. Trần Thị Lan" in all_text
    assert "Nơi nhận:" in all_text


def test_fastapi_end_to_end_api(tmp_path: Path, monkeypatch):
    test_db = Database(tmp_path / "api_test.db")
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    # 1. Health & SPA root
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"

    # 2. Load sample Trạm Y tế docs
    res = client.post("/api/documents/load-samples")
    assert res.status_code == 200
    assert res.json()["added_count"] == 3

    # 3. Ask a question covered by sample docs -> should return verified answer with citations
    chat_res = client.post(
        "/api/chat",
        json={"question": "Lịch tiêm chủng mở rộng hàng tháng tại Trạm Y tế vào ngày nào?"},
    )
    assert chat_res.status_code == 200
    body = chat_res.json()
    msg = body["assistant_message"]
    assert msg["verification"] in ("green", "yellow")
    assert len(msg["citations"]) >= 1
    assert "25" in msg["content"]
    assert msg["retrieval_stats"]["total_chunks"] >= 3

    # 4. Generate official Công văn & download DOCX
    draft_res = client.post(
        "/api/drafts/generate",
        json={
            "doc_type": "cong_van",
            "prompt": "Đề nghị UBND xã phối hợp tổng vệ sinh môi trường diệt lăng quăng phòng chống sốt xuất huyết",
            "recipient": "Ủy ban nhân dân xã An Bình",
        },
    )
    assert draft_res.status_code == 200
    draft_id = draft_res.json()["draft"]["id"]

    export_res = client.get(f"/api/drafts/{draft_id}/export-docx")
    assert export_res.status_code == 200
    assert "wordprocessingml.document" in export_res.headers["content-type"]
    assert len(export_res.content) > 5000

    # 5. Daily usage & cache clear endpoints
    usage_res = client.get("/api/usage/daily")
    assert usage_res.status_code == 200
    assert "daily_usage" in usage_res.json()
    clear_res = client.post("/api/cache/clear")
    assert clear_res.status_code == 200


def test_gemini_smart_routing_and_auto_fallback(temp_db: Database, monkeypatch):
    from app.ai_provider import AIProvider, _FallbackableModelError

    temp_db.update_settings(
        {
            "provider": "gemini",
            "gemini_api_key": "AIza-test-dummy-key",
            "gemini_auto_route": "true",
            "gemini_qa_chain": "gemini-3.5-flash-lite, gemma-4-31b-it",
        }
    )
    ai = AIProvider(temp_db.get_settings(), db=temp_db)

    attempted: list[str] = []

    async def fake_single(self, *, model, **kwargs):
        attempted.append(model)
        if model == "gemini-3.5-flash-lite":
            raise _FallbackableModelError(model, 429, "Quota exceeded")
        return '{"answer": "OK từ Gemma 4", "verification": "green"}'

    monkeypatch.setattr(AIProvider, "_gemini_chat_single", fake_single)

    result = asyncio.run(
        ai.generate_json(
            system_prompt="sys",
            user_prompt="user",
            task="qa",
        )
    )
    assert result["answer"] == "OK từ Gemma 4"
    assert attempted == ["gemini-3.5-flash-lite", "gemma-4-31b-it"]
    assert ai.last_used_model == "gemma-4-31b-it"
    assert len(ai.last_fallback_events) == 1

    usage = temp_db.get_daily_usage()
    assert usage["total_calls"] == 1
    assert usage["models"][0]["model"] == "gemma-4-31b-it"
    assert usage["models"][0]["rpd_limit"] == 14400


def test_recommended_chains_from_discovered_models():
    from app.ai_provider import build_recommended_chains_from_discovered

    gen_models = [
        "models/gemini-4-hydrogen",
        "models/gemini-3.8-flash",
        "models/gemini-3.5-flash-lite",
        "models/gemini-3.1-flash-lite",
        "models/gemma-4-31b-it",
        "models/gemma-4-26b-it",
        "models/gemini-3.8-flash-tts",
        "models/gemini-3-flash-live",
    ]
    embed_models = ["models/gemini-embedding-001", "models/gemini-embedding-2"]

    rec = build_recommended_chains_from_discovered(gen_models, embed_models)
    assert rec["gemini_qa_chain"].startswith("gemini-3.5-flash-lite, gemini-3.1-flash-lite")
    assert "gemma-4-31b-it" in rec["gemini_qa_chain"]
    assert rec["gemini_draft_chain"].startswith("gemini-4-hydrogen, gemini-3.8-flash")
    assert "gemma-4-31b-it" not in rec["gemini_media_chain"]
    assert "tts" not in rec["gemini_qa_chain"]
    assert rec["gemini_summary_chain"].startswith("gemma-4-31b-it")
    assert rec["gemini_embedding_model"] == "gemini-embedding-2"


def test_qa_cache_hit_and_auto_invalidation(temp_db: Database):
    sig1 = temp_db.get_kb_signature()
    sample_resp = {
        "answer": "Lịch tiêm ngày 25 và 26 hàng tháng.",
        "verification": "green",
        "confidence_percent": 100,
        "verification_reason": "Khớp tài liệu.",
        "missing_info": "",
        "citations": [],
    }
    temp_db.set_cached_qa(
        cache_key="k1",
        question="Lịch tiêm?",
        category_filter="all",
        kb_signature=sig1,
        response=sample_resp,
    )

    hit = temp_db.get_cached_qa("k1", sig1)
    assert hit is not None
    assert hit["answer"] == sample_resp["answer"]
    assert temp_db.get_cache_stats()["hits"] == 1

    # Adding a new document changes KB signature -> old cache entry automatically invalidated!
    asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="New_doc.txt",
            file_bytes="Quy định mới bổ sung lịch tiêm sáng 07h30.".encode("utf-8"),
        )
    )
    sig2 = temp_db.get_kb_signature()
    assert sig2 != sig1
    assert temp_db.get_cached_qa("k1", sig2) is None


def test_excel_merged_cells_lossless_markdown(tmp_path: Path):
    from app.markdown_converter import excel_to_markdown

    wb = Workbook()
    ws = wb.active
    ws.title = "TiemChung"
    # Multi-row Vietnamese report preamble
    ws["A1"] = "TRẠM Y TẾ XÃ AN BÌNH"
    ws.merge_cells("A1:D1")
    ws["A2"] = "BÁO CÁO KẾT QUẢ TIÊM CHỦNG THÁNG 12"
    ws.merge_cells("A2:D2")

    # Stacked merged group header (rows 4-5)
    ws["A4"] = "Thôn"
    ws.merge_cells("A4:A5")
    ws["B4"] = "Loại vắc xin"
    ws.merge_cells("B4:B5")
    ws["C4"] = "Kết quả tiêm"
    ws.merge_cells("C4:D4")
    ws["C5"] = "Chỉ tiêu"
    ws["D5"] = "Đã tiêm"

    # Vertically merged row group label ("Thôn 1" spans rows 6-7)
    ws["A6"] = "Thôn 1"
    ws.merge_cells("A6:A7")
    ws["B6"] = "5 trong 1"
    ws["C6"] = 30
    ws["D6"] = 29
    ws["B7"] = "Sởi"
    ws["C7"] = 25
    ws["D7"] = 25

    xlsx_path = tmp_path / "merged_report.xlsx"
    wb.save(xlsx_path)

    md, method = excel_to_markdown(xlsx_path)
    assert "Sheet: TiemChung" in md
    assert "TRẠM Y TẾ XÃ AN BÌNH" in md
    assert "Kết quả tiêm - Chỉ tiêu" in md
    assert "Kết quả tiêm - Đã tiêm" in md
    # Both rows under merged "Thôn 1" must explicitly carry "Thôn 1"
    assert md.count("| Thôn 1 |") == 2
    assert "| Thôn 1 | Sởi | 25 | 25 |" in md


def test_markdown_table_safe_chunking_repeats_header():
    from app.ingestion import chunk_markdown

    rows = [
        "# Sheet: DanhMucThuoc",
        "",
        "| STT | Tên thuốc | Liều dùng | Tồn kho |",
        "| --- | --- | --- | --- |",
    ]
    for i in range(1, 31):
        rows.append(f"| {i} | Thuốc thiết yếu số {i:02d} dùng tại Trạm | 1 viên x 2 lần/ngày | {i * 10} hộp |")
    md_text = "\n".join(rows)

    chunks = chunk_markdown(md_text, chunk_size=480, overlap=80)
    assert len(chunks) >= 3
    table_chunks = [c for c in chunks if "Thuốc thiết yếu số" in c["content"]]
    assert len(table_chunks) >= 3
    # Every split chunk containing table rows MUST retain the header row!
    for ch in table_chunks:
        assert "| STT | Tên thuốc | Liều dùng | Tồn kho |" in ch["content"]
        assert "| --- | --- | --- | --- |" in ch["content"]
    # Zero dropped rows: all 30 drugs must exist across chunks
    combined = "\n".join(c["content"] for c in chunks)
    for i in range(1, 31):
        assert f"Thuốc thiết yếu số {i:02d}" in combined


def test_marker_availability_and_pagination_normalizer():
    from app.markdown_converter import _normalize_marker_markdown, is_marker_available

    status = is_marker_available()
    assert status["available"] is True

    raw = "{0}\n" + ("-" * 48) + "\n\nNội dung trang một\n\n{1}\n" + ("-" * 48) + "\n\nNội dung trang hai"
    norm = _normalize_marker_markdown(raw)
    assert "## Trang 1" in norm
    assert "## Trang 2" in norm
    assert "Nội dung trang một" in norm
    assert "Nội dung trang hai" in norm


def test_document_markdown_view_edit_download_and_reindex(tmp_path: Path, monkeypatch):
    test_db = Database(tmp_path / "md_api_test.db")
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    # Upload an Excel file -> auto-converted to Markdown (.md)
    files = {
        "files": (
            "Bao_cao_ton_kho.xlsx",
            _make_sample_xlsx_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }
    up = client.post("/api/documents/upload", files=files, data={"category": "Báo cáo & Số liệu"})
    assert up.status_code == 200
    doc = up.json()["results"][0]["document"]
    doc_id = doc["id"]
    assert doc["has_markdown"] is True

    # GET Markdown
    md_res = client.get(f"/api/documents/{doc_id}/markdown")
    assert md_res.status_code == 200
    md_text = md_res.json()["markdown"]
    assert "96%" in md_text
    assert "| STT |" in md_text

    # Download .md file
    dl_res = client.get(f"/api/documents/{doc_id}/download-markdown")
    assert dl_res.status_code == 200
    assert "text/markdown" in dl_res.headers["content-type"]
    assert b"96%" in dl_res.content

    # Edit Markdown & Re-index -> new figure immediately searchable
    edited_md = md_text.replace("96%", "98.5%")
    put_res = client.put(f"/api/documents/{doc_id}/markdown", json={"markdown": edited_md})
    assert put_res.status_code == 200

    search_res = client.post("/api/knowledge/search", json={"query": "98.5% tiêm chủng"})
    assert search_res.status_code == 200
    assert any("98.5%" in ch["content"] for ch in search_res.json()["chunks"])


def test_realtime_date_question_and_system_fact_green(tmp_path: Path, monkeypatch):
    from datetime import datetime
    from app.verification import enforce_verification_guardrails

    test_db = Database(tmp_path / "rt_test.db")
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    # Even with EMPTY knowledge base and NO API key, "Nay là ngày bao nhiêu?" returns accurate date + Green Tick!
    chat_res = client.post("/api/chat", json={"question": "Nay là ngày bao nhiêu?"})
    assert chat_res.status_code == 200
    msg = chat_res.json()["assistant_message"]
    today_str = datetime.now().strftime("%d/%m/%Y")
    assert today_str in msg["content"]
    assert msg["verification"] == "green"

    # Guardrail allows Green Tick for system_fact (date/time/catalog), while forcing Yellow for hybrid_ai
    sys_green = enforce_verification_guardrails(
        {
            "answer": f"Hôm nay là ngày {today_str}.",
            "verification": "green",
            "answer_source": "system_fact",
            "confidence_percent": 100,
            "verification_reason": "Từ đồng hồ thời gian thực.",
            "citations": [],
            "missing_info": "",
        },
        [],
        top_score=0.0,
    )
    assert sys_green["verification"] == "green"

    hybrid_yellow = enforce_verification_guardrails(
        {
            "answer": "Phân tích kết hợp kiến thức y tế mở rộng...",
            "verification": "green",
            "answer_source": "hybrid_ai",
            "confidence_percent": 96,
            "verification_reason": "Kết hợp AI.",
            "citations": [],
            "missing_info": "",
        },
        [],
        top_score=0.0,
    )
    assert hybrid_yellow["verification"] == "yellow"


def test_broad_analytical_retrieval_covers_multiple_documents(temp_db: Database):
    asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Bao_cao_tiem_chung.txt",
            file_bytes="Kết quả tiêm chủng tháng 11 đạt 94% trên tổng số 150 trẻ.".encode("utf-8"),
        )
    )
    asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Ke_hoach_chong_dich.txt",
            file_bytes="Chiến dịch diệt lăng quăng triển khai vào Chủ nhật hàng tuần tại 6 thôn.".encode("utf-8"),
        )
    )

    # Broad overview query with NO specific keywords like "tiêm chủng" or "lăng quăng" must still retrieve across BOTH docs!
    res = asyncio.run(
        hybrid_search(
            db=temp_db,
            query="Hãy phân tích tổng quan và rà soát toàn bộ các tài liệu hiện có của tôi",
            top_k=6,
        )
    )
    doc_names = {ch["document_name"] for ch in res["chunks"]}
    assert "Bao_cao_tiem_chung.txt" in doc_names
    assert "Ke_hoach_chong_dich.txt" in doc_names


def test_streaming_upload_emits_live_progress(tmp_path: Path, monkeypatch):
    import json

    test_db = Database(tmp_path / "stream_test.db")
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    resp = client.post(
        "/api/documents/upload-stream",
        files={"file": ("Danh_sach_thuoc.xlsx", _make_sample_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"category": "Báo cáo & Số liệu"},
    )
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
    stages = [e.get("stage") for e in events if e.get("type") == "progress"]
    assert "received" in stages
    assert "converting" in stages
    assert "embedding" in stages
    assert "done" in stages
    results = [e for e in events if e.get("type") == "result"]
    assert len(results) == 1
    assert results[0]["result"]["document"]["filename"] == "Danh_sach_thuoc.xlsx"


def _make_docx_with_embedded_png_bytes() -> bytes:
    """Create a real .docx containing both text and a >5KB embedded PNG chart/table image."""
    import random
    from PIL import Image

    # Generate a noisy PNG so compressed size cleanly exceeds the 4KB icon threshold
    rng = random.Random(42)
    img = Image.new("RGB", (260, 180))
    img.putdata([(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)) for _ in range(260 * 180)])
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_buf.seek(0)
    assert len(img_buf.getvalue()) > 5000

    doc = DocxDocument()
    doc.add_heading("Báo cáo biểu đồ tiêm chủng tháng 12", level=1)
    doc.add_paragraph("Chi tiết số liệu phân bổ vắc xin theo thôn được đính kèm trong biểu đồ hình ảnh bên dưới.")
    doc.add_picture(img_buf)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def test_zero_quota_local_embedding_and_fast_summary_defaults(temp_db: Database, monkeypatch):
    from app.ai_provider import AIProvider

    # Configure a Gemini API key, but keep default embedding_mode="local" & ingestion_ai_summary="false"
    temp_db.update_settings({"provider": "gemini", "gemini_api_key": "AIzaFakeKeyForZeroQuotaTest"})

    async def _fail_if_network_called(*args, **kwargs):
        raise AssertionError("Không được gọi Gemini API khi đang ở chế độ tải tệp 0 lượt API!")

    monkeypatch.setattr(AIProvider, "_gemini_embed", _fail_if_network_called)
    monkeypatch.setattr(AIProvider, "generate_json", _fail_if_network_called)

    res = asyncio.run(
        ingest_uploaded_file(
            db=temp_db,
            filename="Ke_hoach_tiem_chung.docx",
            file_bytes=_make_sample_docx_bytes(),
            category="Kế hoạch & Phòng dịch",
        )
    )
    assert res["duplicate"] is False
    assert res["document"]["embedding_model"] == "local-hash-384"
    assert temp_db.get_daily_usage()["total_calls"] == 0


def test_docx_embedded_image_extraction_and_asset_serving(tmp_path: Path, monkeypatch):
    test_db = Database(tmp_path / "assets_test.db")
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    docx_bytes = _make_docx_with_embedded_png_bytes()
    up = client.post(
        "/api/documents/upload",
        files={
            "files": (
                "Bao_cao_co_anh.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"category": "Báo cáo & Số liệu"},
    )
    assert up.status_code == 200
    payload = up.json()["results"][0]
    doc_id = payload["document"]["id"]
    assert payload["assets_count"] == 1

    # Check assets API
    assets_res = client.get(f"/api/documents/{doc_id}/assets")
    assert assets_res.status_code == 200
    assets = assets_res.json()["assets"]
    assert len(assets) == 1
    rel_path = assets[0]["rel_path"]
    disk_path = Path(assets[0]["file_path"])
    assert disk_path.exists()

    # Check Markdown links the extracted image
    md_res = client.get(f"/api/documents/{doc_id}/markdown")
    assert md_res.status_code == 200
    assert f"/api/assets/file/{rel_path}" in md_res.json()["markdown"]

    # Serve the extracted PNG via HTTP
    img_res = client.get(f"/api/assets/file/{rel_path}")
    assert img_res.status_code == 200
    assert img_res.content.startswith(b"\x89PNG")

    # Block path traversal
    bad_res = client.get("/api/assets/file/..%2F..%2Fapp%2Fconfig.py")
    assert bad_res.status_code == 404

    # Deleting document cleans up extracted image file on disk
    del_res = client.delete(f"/api/documents/{doc_id}")
    assert del_res.status_code == 200
    assert not disk_path.exists()


def test_visual_rag_collects_embedded_images_and_passes_to_ai(tmp_path: Path, monkeypatch):
    from app.ai_provider import AIProvider

    test_db = Database(tmp_path / "visual_rag_test.db")
    test_db.update_settings({"provider": "gemini", "gemini_api_key": "AIzaFakeKeyForVisualRag"})
    monkeypatch.setattr(main_module, "db", test_db)
    client = TestClient(main_module.app)

    up = client.post(
        "/api/documents/upload",
        files={
            "files": (
                "Bieu_do_vac_xin.docx",
                _make_docx_with_embedded_png_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"category": "Báo cáo & Số liệu"},
    )
    assert up.status_code == 200
    doc_id = up.json()["results"][0]["document"]["id"]
    chunks = test_db.get_document_chunks(doc_id)
    assert chunks

    captured: dict[str, object] = {}

    async def _fake_generate_json(self, **kwargs):
        captured["images"] = kwargs.get("images")
        captured["user_prompt"] = kwargs.get("user_prompt", "")
        self.last_used_model = "gemini-3.5-flash-lite"
        return {
            "answer": "Đã soi trực tiếp biểu đồ nhúng trong tài liệu Bieu_do_vac_xin.docx.",
            "verification": "green",
            "answer_source": "kb_document",
            "confidence_percent": 99,
            "verification_reason": "Đối chiếu trực tiếp từ hình ảnh nhúng & nội dung tài liệu.",
            "citations": [{"chunk_id": chunks[0]["id"], "quote": "biểu đồ hình ảnh bên dưới"}],
            "missing_info": "",
        }

    monkeypatch.setattr(AIProvider, "generate_json", _fake_generate_json)

    chat_res = client.post(
        "/api/chat",
        json={
            "question": "Hãy đọc biểu đồ tiêm chủng phân bổ vắc xin trong tài liệu",
            "visual_verify": True,
        },
    )
    assert chat_res.status_code == 200
    msg = chat_res.json()["assistant_message"]
    assert captured.get("images") and len(captured["images"]) == 1  # type: ignore[arg-type]
    assert "HÌNH ẢNH / TRANG TÀI LIỆU GỐC ĐÍNH KÈM" in str(captured.get("user_prompt"))
    assert len(msg["retrieval_stats"].get("visual_inspected", [])) == 1
    assert msg["verification"] == "green"

    # Cleanup disk asset
    client.delete(f"/api/documents/{doc_id}")
