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
