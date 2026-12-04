"""Learn-once multimodal document ingestion and semantic chunking pipeline."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from docx.document import Document as _DocxDocType
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pypdf import PdfReader

from app.ai_provider import AIProvider, serialize_embedding
from app.config import (
    MIME_BY_EXT,
    UPLOAD_DIR,
    detect_file_kind,
    estimate_tokens,
    strip_vietnamese_accents,
)
from app.database import Database


@dataclass
class ExtractedSection:
    location: str
    section_title: str
    text: str


IMAGE_OCR_PROMPT = """Bạn là chuyên gia số hóa tài liệu cho Trạm Y tế tại Việt Nam.
Hãy trích xuất TOÀN BỘ nội dung trong hình ảnh này một cách CHÍNH XÁC 100%, không bỏ sót số liệu:
1. Chép nguyên văn tất cả chữ, tiêu đề, số hiệu công văn, ngày ban hành, cơ quan ban hành, người ký, con dấu (nếu có).
2. Nếu có bảng biểu, chuyển thành bảng Markdown giữ nguyên chính xác hàng và cột.
3. Nếu là ảnh chụp hướng dẫn chuyên môn, đơn thuốc, phác đồ, lịch tiêm chủng, sơ đồ, thiết bị y tế: ghi rõ mọi thông số, liều lượng, mốc thời gian, lưu ý.
4. Chia rõ các mục bằng tiêu đề Markdown (## Tên mục). Không suy diễn thông tin không có trong ảnh."""

PDF_OCR_PROMPT = """Bạn là chuyên gia số hóa văn bản hành chính & y tế Việt Nam.
Tệp PDF này là bản quét (scan). Hãy đọc và trích xuất NGUYÊN VĂN nội dung từng trang theo định dạng:
## Trang 1
[Nội dung đầy đủ trang 1, bảng biểu viết dạng bảng Markdown]
## Trang 2
[Nội dung đầy đủ trang 2...]
Giữ nguyên 100% số văn bản, ngày tháng, chỉ tiêu, số liệu, tên đơn vị và chữ ký."""

AUDIO_VIDEO_PROMPT = """Bạn là trợ lý ghi chép chuyên môn cho Trạm Y tế Việt Nam.
Hãy phân tích và chuyển hóa toàn bộ nội dung tệp âm thanh / video này thành tài liệu tri thức có cấu trúc để lưu vào kho kiến thức (không cần xem lại video khi tra cứu):
1. Tóm tắt tổng quan nội dung, bối cảnh, người phát biểu/hướng dẫn.
2. Ghi chép chi tiết từng phần theo mốc thời gian (ví dụ: ## Mốc 00:00 - 02:30 | Chủ đề...).
3. Liệt kê đầy đủ mọi số liệu, quy định, chỉ đạo, liều lượng, quy trình chuyên môn, thời hạn thực hiện và phân công nhiệm vụ được nhắc tới.
4. Nếu là video có chữ trên màn hình/slide/bảng biểu, chép lại đầy đủ nội dung chữ và số liệu hiển thị."""


def _iter_docx_blocks(parent: _DocxDocType):
    """Yield paragraphs and tables from a DOCX file in true document reading order."""
    body = parent.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, parent)
        elif isinstance(child, CT_Tbl):
            yield Table(child, parent)


def _table_to_markdown(table: Table) -> str:
    rows_text: list[list[str]] = []
    for row in table.rows:
        cells = [re.sub(r"\s+", " ", c.text).strip() for c in row.cells]
        if any(cells):
            rows_text.append(cells)
    if not rows_text:
        return ""
    col_count = max(len(r) for r in rows_text)
    normalized = [r + [""] * (col_count - len(r)) for r in rows_text]
    header = "| " + " | ".join(normalized[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body_lines = ["| " + " | ".join(r) + " |" for r in normalized[1:]]
    return "\n".join([header, sep] + body_lines)


def _parse_markdown_sections(text: str, default_location: str) -> list[ExtractedSection]:
    """Split markdown-structured extracted text into labeled sections."""
    sections: list[ExtractedSection] = []
    current_title = "Nội dung chính"
    current_location = default_location
    buffer: list[str] = []

    for line in text.splitlines():
        heading_match = re.match(r"^(#{1,3})\s+(.+)$", line.strip())
        if heading_match:
            if buffer:
                content = "\n".join(buffer).strip()
                if content:
                    sections.append(ExtractedSection(current_location, current_title, content))
                buffer = []
            heading = heading_match.group(2).strip()
            if re.match(r"^(Trang\s+\d+|Mốc\s+\d|Phần\s+\d)", heading, re.IGNORECASE):
                current_location = heading
            current_title = heading
        else:
            buffer.append(line)

    if buffer:
        content = "\n".join(buffer).strip()
        if content:
            sections.append(ExtractedSection(current_location, current_title, content))

    if not sections and text.strip():
        sections.append(ExtractedSection(default_location, "Toàn văn", text.strip()))
    return sections


def _extract_text_file(file_path: Path) -> tuple[list[ExtractedSection], str]:
    raw = file_path.read_bytes()
    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "latin-1"):
        try:
            decoded = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return _parse_markdown_sections(decoded, "Toàn văn"), "Trích xuất văn bản trực tiếp"


def _extract_docx_file(file_path: Path) -> tuple[list[ExtractedSection], str]:
    doc = DocxDocument(str(file_path))
    sections: list[ExtractedSection] = []
    current_title = "Mở đầu"
    buffer: list[str] = []
    section_idx = 1

    for block in _iter_docx_blocks(doc):
        if isinstance(block, Paragraph):
            txt = block.text.strip()
            if not txt:
                continue
            style_name = (block.style.name or "").lower() if block.style else ""
            is_heading = style_name.startswith("heading") or bool(
                re.match(r"^(I|II|III|IV|V|VI|VII|VIII|IX|X|\d+)\.\s+[A-ZĐÀ-Ỹ]", txt)
            )
            if is_heading and buffer:
                sections.append(
                    ExtractedSection(f"Mục {section_idx}", current_title, "\n".join(buffer).strip())
                )
                section_idx += 1
                buffer = []
                current_title = txt[:140]
            elif is_heading:
                current_title = txt[:140]
            buffer.append(txt)
        elif isinstance(block, Table):
            md_table = _table_to_markdown(block)
            if md_table:
                buffer.append(md_table)

    if buffer:
        sections.append(
            ExtractedSection(f"Mục {section_idx}", current_title, "\n".join(buffer).strip())
        )

    return sections, "Trích xuất Word (python-docx + bảng biểu)"


def _extract_excel_or_csv(file_path: Path) -> tuple[list[ExtractedSection], str]:
    ext = file_path.suffix.lower()
    sections: list[ExtractedSection] = []

    if ext == ".csv":
        raw = file_path.read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
        if rows:
            sections.extend(_rows_to_sections(rows, "Bảng CSV"))
        return sections, "Trích xuất bảng CSV"

    wb = load_workbook(filename=str(file_path), read_only=True, data_only=True)
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows: list[list[str]] = []
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v).strip() for v in row]
                if any(vals):
                    rows.append(vals)
            if rows:
                sections.extend(_rows_to_sections(rows, f"Sheet: {sheet_name}"))
    finally:
        wb.close()

    return sections, "Trích xuất Excel (openpyxl, bảo toàn tiêu đề cột)"


def _rows_to_sections(rows: list[list[str]], sheet_label: str, rows_per_block: int = 18) -> list[ExtractedSection]:
    """Serialize tabular data into self-contained blocks that repeat column headers."""
    # Find the richest header row among first 5 rows
    header_idx = 0
    best_non_empty = 0
    for idx, row in enumerate(rows[:5]):
        non_empty = sum(1 for c in row if c)
        if non_empty > best_non_empty:
            best_non_empty = non_empty
            header_idx = idx

    preamble = rows[:header_idx]
    headers = rows[header_idx]
    data_rows = rows[header_idx + 1 :]
    col_count = max(len(headers), max((len(r) for r in data_rows), default=0))
    headers_norm = headers + [f"Cột {i+1}" for i in range(len(headers), col_count)]
    headers_norm = [h if h else f"Cột {i+1}" for i, h in enumerate(headers_norm)]

    preamble_text = "\n".join(" | ".join(c for c in r if c) for r in preamble).strip()
    sections: list[ExtractedSection] = []

    if not data_rows:
        content = (preamble_text + "\n" if preamble_text else "") + " | ".join(headers_norm)
        sections.append(ExtractedSection(sheet_label, sheet_label, content.strip()))
        return sections

    for start in range(0, len(data_rows), rows_per_block):
        batch = data_rows[start : start + rows_per_block]
        row_start_num = header_idx + 2 + start
        row_end_num = row_start_num + len(batch) - 1
        lines: list[str] = []
        if preamble_text and start == 0:
            lines.append(preamble_text)
        lines.append("| " + " | ".join(headers_norm) + " |")
        lines.append("| " + " | ".join(["---"] * col_count) + " |")
        for r in batch:
            padded = r + [""] * (col_count - len(r))
            lines.append("| " + " | ".join(padded[:col_count]) + " |")
        sections.append(
            ExtractedSection(
                location=f"{sheet_label} (dòng {row_start_num}-{row_end_num})",
                section_title=sheet_label,
                text="\n".join(lines),
            )
        )
    return sections


async def _extract_pdf_file(
    file_path: Path, ai: AIProvider
) -> tuple[list[ExtractedSection], str]:
    reader = PdfReader(str(file_path))
    sections: list[ExtractedSection] = []
    total_extracted_chars = 0

    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        txt = re.sub(r"\n{3,}", "\n\n", txt)
        if txt:
            total_extracted_chars += len(txt)
            first_line = txt.splitlines()[0][:120]
            sections.append(ExtractedSection(f"Trang {idx}", first_line, txt))

    page_count = max(1, len(reader.pages))
    # Detect scanned PDF (image-only PDF with negligible selectable text)
    if total_extracted_chars / page_count < 35:
        if ai.has_api_key and ai.provider == "gemini":
            ocr_text, method = await ai.extract_from_media(
                file_path=file_path,
                mime_type="application/pdf",
                file_kind="pdf",
                prompt=PDF_OCR_PROMPT,
            )
            return _parse_markdown_sections(ocr_text, "PDF Scan"), f"{method} (OCR PDF bản quét)"
        if not sections:
            raise ValueError(
                "Tệp PDF này là bản quét dạng ảnh (không có lớp chữ). "
                "Vui lòng nhập Google Gemini API Key trong mục Cài đặt để hệ thống tự động OCR và học nội dung."
            )

    return sections, f"Trích xuất PDF trực tiếp ({page_count} trang)"


def chunk_sections(
    sections: list[ExtractedSection],
    *,
    chunk_size: int = 900,
    overlap: int = 150,
) -> list[dict[str, str]]:
    """Split extracted sections into overlapping semantic chunks preserving location metadata."""
    result: list[dict[str, str]] = []
    for sec in sections:
        text = sec.text.strip()
        if not text:
            continue
        if len(text) <= chunk_size:
            result.append(
                {
                    "location": sec.location,
                    "section_title": sec.section_title,
                    "content": text,
                }
            )
            continue

        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        current = ""
        for para in paragraphs:
            if len(para) > chunk_size:
                # Flush current first
                if current:
                    result.append(
                        {
                            "location": sec.location,
                            "section_title": sec.section_title,
                            "content": current.strip(),
                        }
                    )
                    current = ""
                # Hard-split very long paragraph on sentence boundaries
                step = max(200, chunk_size - overlap)
                for pos in range(0, len(para), step):
                    piece = para[pos : pos + chunk_size].strip()
                    if piece:
                        result.append(
                            {
                                "location": sec.location,
                                "section_title": sec.section_title,
                                "content": piece,
                            }
                        )
                continue

            candidate = f"{current}\n\n{para}".strip() if current else para
            if len(candidate) <= chunk_size:
                current = candidate
            else:
                if current:
                    result.append(
                        {
                            "location": sec.location,
                            "section_title": sec.section_title,
                            "content": current.strip(),
                        }
                    )
                tail = current[-overlap:].strip() if overlap > 0 and current else ""
                current = f"{tail}\n\n{para}".strip() if tail else para

        if current.strip():
            result.append(
                {
                    "location": sec.location,
                    "section_title": sec.section_title,
                    "content": current.strip(),
                }
            )
    return result


async def _generate_summary_and_topics(
    filename: str, full_text: str, ai: AIProvider
) -> tuple[str, list[str]]:
    """Generate a concise Vietnamese summary & topic tags ONCE during ingestion."""
    sample = full_text[:5000]
    if ai.has_api_key:
        try:
            res = await ai.generate_json(
                system_prompt=(
                    "Bạn là chuyên gia phân loại hồ sơ Trạm Y tế Việt Nam. "
                    "Hãy trả về JSON gồm: "
                    '{"summary": "Tóm tắt súc tích 2-3 câu về nội dung cốt lõi của tài liệu", '
                    '"key_topics": ["Từ khóa 1", "Từ khóa 2", "Từ khóa 3", "Từ khóa 4"]}.'
                ),
                user_prompt=f"Tên tệp: {filename}\n\nNội dung trích đoạn:\n{sample}",
                temperature=0.1,
                max_tokens=512,
                task="summary",
            )
            summary = str(res.get("summary") or "").strip()
            topics = [str(t).strip() for t in (res.get("key_topics") or []) if str(t).strip()][:6]
            if summary:
                return summary, topics
        except Exception:
            pass

    # Deterministic local summary fallback
    compact = re.sub(r"\s+", " ", full_text).strip()
    summary = compact[:240] + ("..." if len(compact) > 240 else "")
    words = re.findall(r"[A-Za-zÀ-ỹĐđ0-9/_-]{4,}", filename.rsplit(".", 1)[0])
    topics = list(dict.fromkeys(words))[:5]
    return summary, topics


async def ingest_uploaded_file(
    *,
    db: Database,
    filename: str,
    file_bytes: bytes,
    category: str = "Tài liệu chung",
    force: bool = False,
) -> dict[str, Any]:
    """Learn a document ONCE: extract -> chunk -> embed -> index into SQLite + FTS5."""
    file_kind = detect_file_kind(filename)
    if file_kind == "unknown":
        raise ValueError(
            f"Định dạng tệp '{Path(filename).suffix}' chưa được hỗ trợ. "
            "Hệ thống hỗ trợ: PDF, Word (.docx), Excel (.xlsx/.csv), Văn bản (.txt/.md), Ảnh, Âm thanh và Video."
        )

    content_hash = hashlib.sha256(file_bytes).hexdigest()
    if not force:
        existing = db.find_document_by_hash(content_hash)
        if existing:
            return {
                "duplicate": True,
                "document": existing,
                "message": f"Tài liệu '{existing['filename']}' đã được học trước đó (không cần học lại).",
            }

    safe_name = re.sub(r"[^\w.\-\sÀ-ỹĐđ]", "_", Path(filename).name).strip() or "document"
    stored_path = UPLOAD_DIR / f"{content_hash[:12]}_{safe_name}"
    stored_path.write_bytes(file_bytes)

    doc_id = db.create_document(
        filename=filename,
        stored_path=str(stored_path),
        file_kind=file_kind,
        category=category or "Tài liệu chung",
        file_size=len(file_bytes),
        content_hash=content_hash,
    )

    settings = db.get_settings()
    ai = AIProvider(settings, db=db)
    mime_type = MIME_BY_EXT.get(Path(filename).suffix.lower(), "application/octet-stream")

    try:
        if file_kind == "text":
            sections, method = _extract_text_file(stored_path)
        elif file_kind == "word":
            sections, method = _extract_docx_file(stored_path)
        elif file_kind == "excel":
            sections, method = _extract_excel_or_csv(stored_path)
        elif file_kind == "pdf":
            sections, method = await _extract_pdf_file(stored_path, ai)
        elif file_kind == "image":
            extracted_text, method = await ai.extract_from_media(
                file_path=stored_path,
                mime_type=mime_type,
                file_kind="image",
                prompt=IMAGE_OCR_PROMPT,
            )
            sections = _parse_markdown_sections(extracted_text, "Nội dung ảnh (OCR)")
        elif file_kind in ("audio", "video"):
            extracted_text, method = await ai.extract_from_media(
                file_path=stored_path,
                mime_type=mime_type,
                file_kind=file_kind,
                prompt=AUDIO_VIDEO_PROMPT,
            )
            sections = _parse_markdown_sections(
                extracted_text, "Bản ghi Video/Audio"
            )
        else:
            raise ValueError(f"Không hỗ trợ loại tệp: {file_kind}")

        chunk_size = int(settings.get("chunk_size", "900") or 900)
        chunk_overlap = int(settings.get("chunk_overlap", "150") or 150)
        raw_chunks = chunk_sections(sections, chunk_size=chunk_size, overlap=chunk_overlap)
        if not raw_chunks:
            raise ValueError("Không trích xuất được nội dung tri thức nào từ tệp này.")

        # Embed all chunks ONCE
        texts_to_embed = [
            f"{filename} | {c['location']} | {c['section_title']}\n{c['content']}"
            for c in raw_chunks
        ]
        vectors, emb_model = await ai.embed_texts(texts_to_embed)

        chunk_records: list[dict[str, Any]] = []
        for idx, (chunk, vec) in enumerate(zip(raw_chunks, vectors)):
            emb_bytes, emb_dim = serialize_embedding(vec)
            chunk_records.append(
                {
                    "chunk_index": idx,
                    "location": chunk["location"],
                    "section_title": chunk["section_title"],
                    "content": chunk["content"],
                    "content_folded": strip_vietnamese_accents(chunk["content"]),
                    "embedding_bytes": emb_bytes,
                    "embedding_dim": emb_dim,
                }
            )

        db.insert_chunks(doc_id, filename, chunk_records)

        full_text = "\n\n".join(c["content"] for c in raw_chunks)
        summary, key_topics = await _generate_summary_and_topics(filename, full_text, ai)

        db.complete_document(
            doc_id,
            summary=summary,
            key_topics=key_topics,
            chunk_count=len(chunk_records),
            total_chars=len(full_text),
            estimated_tokens=estimate_tokens(full_text),
            extraction_method=method,
            embedding_model=emb_model,
        )

        doc = db.get_document(doc_id)
        return {
            "duplicate": False,
            "document": doc,
            "message": f"Đã học xong '{filename}' ({len(chunk_records)} đoạn tri thức). Từ nay hệ thống sẽ tra cứu trực tiếp mà không cần đọc lại tệp gốc.",
        }
    except Exception as exc:
        db.fail_document(doc_id, str(exc))
        raise
