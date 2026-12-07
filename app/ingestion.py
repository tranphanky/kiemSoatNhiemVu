"""Markdown-First learn-once ingestion pipeline with table-safe chunking and re-indexing."""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Any

from app.ai_provider import AIProvider, serialize_embedding
from app.config import (
    MARKDOWN_DIR,
    MIME_BY_EXT,
    UPLOAD_DIR,
    detect_file_kind,
    estimate_tokens,
    strip_vietnamese_accents,
)
from app.database import Database
from app.markdown_converter import convert_file_to_markdown
from app.visual_assets import (
    append_assets_appendix_to_markdown,
    extract_docx_embedded_images,
    extract_pdf_embedded_images,
)

_LOCATION_HEADING_RE = re.compile(
    r"^(Trang\s+\d+|Sheet:\s*.+|Bảng\s+CSV.*|Slide\s+\d+.*|Mốc\s+\d.*|Phần\s+\d.*)",
    re.IGNORECASE,
)


def _is_md_table_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 2


def _is_md_table_sep(line: str) -> bool:
    s = line.strip()
    return bool(re.fullmatch(r"\|[\s:\-|]+\|", s)) and "-" in s


def _split_markdown_table(
    table_lines: list[str],
    *,
    location: str,
    section_title: str,
    chunk_size: int,
) -> list[dict[str, str]]:
    """Split a Markdown table cleanly by rows while ALWAYS repeating its header row in every chunk."""
    if len(table_lines) <= 2:
        return [
            {
                "location": location,
                "section_title": section_title,
                "content": "\n".join(table_lines).strip(),
            }
        ]

    # Identify header + separator lines
    if _is_md_table_sep(table_lines[1]):
        header_block = table_lines[:2]
        data_lines = table_lines[2:]
    else:
        header_block = [table_lines[0]]
        data_lines = table_lines[1:]

    header_str = "\n".join(header_block)
    if not data_lines:
        return [
            {
                "location": location,
                "section_title": section_title,
                "content": header_str,
            }
        ]

    chunks: list[dict[str, str]] = []
    cur_rows: list[str] = []
    cur_len = len(header_str)
    row_start = 1

    for idx, row_line in enumerate(data_lines, start=1):
        add_len = len(row_line) + 1
        if cur_rows and cur_len + add_len > chunk_size:
            row_end = idx - 1
            loc_suffix = f" (dòng {row_start}-{row_end})" if len(data_lines) > len(cur_rows) else ""
            chunks.append(
                {
                    "location": f"{location}{loc_suffix}",
                    "section_title": section_title,
                    "content": header_str + "\n" + "\n".join(cur_rows),
                }
            )
            cur_rows = [row_line]
            cur_len = len(header_str) + add_len
            row_start = idx
        else:
            cur_rows.append(row_line)
            cur_len += add_len

    if cur_rows:
        loc_suffix = f" (dòng {row_start}-{len(data_lines)})" if chunks else ""
        chunks.append(
            {
                "location": f"{location}{loc_suffix}",
                "section_title": section_title,
                "content": header_str + "\n" + "\n".join(cur_rows),
            }
        )
    return chunks


def chunk_markdown(
    markdown_text: str,
    *,
    chunk_size: int = 1100,
    overlap: int = 180,
    default_location: str = "Toàn văn",
) -> list[dict[str, str]]:
    """
    Structure-preserving Markdown chunker:
    - Maintains heading breadcrumb hierarchy (# > ## > ###)
    - Preserves page/sheet/slide/timestamp locations
    - Never splits a Markdown table without repeating its header row
    - Guarantees zero dropped text
    """
    text = (markdown_text or "").strip()
    if not text:
        return []

    lines = text.splitlines()
    chunks: list[dict[str, str]] = []

    heading_stack: dict[int, str] = {}
    current_location = default_location
    prose_buffer: list[str] = []

    def current_section_title() -> str:
        if not heading_stack:
            return "Nội dung chính"
        ordered = [heading_stack[lvl] for lvl in sorted(heading_stack)]
        return " > ".join(ordered)[:180]

    def flush_prose() -> None:
        nonlocal prose_buffer
        raw = "\n".join(prose_buffer).strip()
        prose_buffer = []
        if not raw:
            return

        sec_title = current_section_title()
        loc = current_location

        if len(raw) <= chunk_size:
            chunks.append({"location": loc, "section_title": sec_title, "content": raw})
            return

        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
        current = ""
        for para in paragraphs:
            if len(para) > chunk_size:
                if current:
                    chunks.append({"location": loc, "section_title": sec_title, "content": current.strip()})
                    current = ""
                step = max(250, chunk_size - overlap)
                for pos in range(0, len(para), step):
                    piece = para[pos : pos + chunk_size].strip()
                    if piece:
                        chunks.append({"location": loc, "section_title": sec_title, "content": piece})
                continue

            candidate = f"{current}\n\n{para}".strip() if current else para
            if len(candidate) <= chunk_size:
                current = candidate
            else:
                if current:
                    chunks.append({"location": loc, "section_title": sec_title, "content": current.strip()})
                tail = current[-overlap:].strip() if overlap > 0 and current else ""
                current = f"{tail}\n\n{para}".strip() if tail else para

        if current.strip():
            chunks.append({"location": loc, "section_title": sec_title, "content": current.strip()})

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        # Heading boundary
        h_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if h_match:
            flush_prose()
            level = len(h_match.group(1))
            title = h_match.group(2).strip()
            # Clear deeper heading levels
            for k in list(heading_stack.keys()):
                if k >= level:
                    del heading_stack[k]
            heading_stack[level] = title
            if _LOCATION_HEADING_RE.match(title):
                current_location = title
            prose_buffer.append(stripped)
            i += 1
            continue

        # Markdown table block
        if _is_md_table_line(stripped):
            # Capture contiguous table lines
            table_lines: list[str] = []
            while i < n and _is_md_table_line(lines[i]):
                table_lines.append(lines[i].strip())
                i += 1

            sec_title = current_section_title()
            table_str = "\n".join(table_lines)

            # If small enough to sit cleanly together with preceding short heading/context, merge it
            prose_str = "\n".join(prose_buffer).strip()
            if prose_str and len(prose_str) + len(table_str) + 2 <= chunk_size:
                prose_buffer.append(table_str)
            else:
                flush_prose()
                chunks.extend(
                    _split_markdown_table(
                        table_lines,
                        location=current_location,
                        section_title=sec_title,
                        chunk_size=chunk_size,
                    )
                )
            continue

        # Horizontal rule between sheets/sections
        if stripped == "---":
            flush_prose()
            i += 1
            continue

        prose_buffer.append(line)
        i += 1

    flush_prose()

    # Safety net: never return empty if input had text
    if not chunks and text:
        chunks.append(
            {
                "location": default_location,
                "section_title": "Toàn văn",
                "content": text,
            }
        )
    return chunks


async def _generate_summary_and_topics(
    filename: str,
    markdown_text: str,
    ai: AIProvider,
    settings: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """
    Generate a concise Vietnamese summary & topic tags ONCE during ingestion.
    By default (ingestion_ai_summary="false"), runs 100% locally with 0 API calls
    to preserve Gemini daily/RPM quotas during bulk uploads.
    """
    use_ai_summary = str((settings or {}).get("ingestion_ai_summary", "false")).lower() == "true"
    sample = markdown_text[:5000]
    if use_ai_summary and ai.has_api_key:
        try:
            res = await ai.generate_json(
                system_prompt=(
                    "Bạn là chuyên gia phân loại hồ sơ Trạm Y tế Việt Nam. "
                    "Hãy trả về JSON gồm: "
                    '{"summary": "Tóm tắt súc tích 2-3 câu về nội dung cốt lõi của tài liệu", '
                    '"key_topics": ["Từ khóa 1", "Từ khóa 2", "Từ khóa 3", "Từ khóa 4"]}.'
                ),
                user_prompt=f"Tên tệp: {filename}\n\nNội dung Markdown trích đoạn:\n{sample}",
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

    # Fast local summary: strip image links, prioritize headings & clean text (0 API calls)
    cleaned_md = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", markdown_text)
    headings = [
        m.group(1).strip()
        for m in re.finditer(r"^#{1,3}\s+(.+)$", cleaned_md, re.MULTILINE)
        if not re.match(r"^(Trang\s+\d+|Hình\s+nhúng|Hình ảnh nhúng)", m.group(1).strip(), re.IGNORECASE)
    ][:4]
    compact = re.sub(r"[#*|`>\-]+", " ", cleaned_md)
    compact = re.sub(r"\s+", " ", compact).strip()
    if headings and len(" • ".join(headings)) >= 20:
        head_prefix = " • ".join(headings)
        summary = f"{head_prefix} — {compact}"[:260]
    else:
        summary = compact[:240]
    if len(compact) > 240:
        summary = summary.rstrip(" .,;") + "..."
    words = re.findall(r"[A-Za-zÀ-ỹĐđ0-9/_-]{4,}", filename.rsplit(".", 1)[0])
    topics = list(dict.fromkeys(words + headings))[:5]
    return summary, topics


async def _emit_progress(
    callback: Any | None,
    stage: str,
    percent: int,
    message: str,
) -> None:
    if callback is None:
        return
    res = callback(stage, percent, message)
    if res is not None and hasattr(res, "__await__"):
        await res


async def _build_indexed_chunk_records(
    *,
    filename: str,
    markdown_text: str,
    settings: dict[str, str],
    ai: AIProvider,
    on_progress: Any | None = None,
) -> tuple[list[dict[str, Any]], str]:
    chunk_size = int(settings.get("chunk_size", "1100") or 1100)
    chunk_overlap = int(settings.get("chunk_overlap", "180") or 180)
    raw_chunks = chunk_markdown(
        markdown_text,
        chunk_size=chunk_size,
        overlap=chunk_overlap,
    )
    if not raw_chunks:
        raise ValueError("Không trích xuất được nội dung tri thức nào từ tệp Markdown này.")

    emb_mode = (settings.get("embedding_mode") or "local").strip().lower()
    emb_msg = (
        f"Đang lập chỉ mục vector cục bộ (0 lượt API) cho {len(raw_chunks)} đoạn tri thức..."
        if emb_mode != "remote"
        else f"Đang tạo vector ngữ nghĩa (giãn nhịp chống đầy hạn mức) cho {len(raw_chunks)} đoạn..."
    )
    await _emit_progress(on_progress, "embedding", 70, emb_msg)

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
    return chunk_records, emb_model


async def ingest_uploaded_file(
    *,
    db: Database,
    filename: str,
    file_bytes: bytes,
    category: str = "Tài liệu chung",
    force: bool = False,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """
    Learn a document ONCE using the Markdown-First + Visual Asset pipeline:
    1. Convert any format -> Canonical Markdown (.md) via datalab-to/marker & lossless parsers
    2. Extract & preserve embedded images from Word/PDF into data/assets/ + link in Markdown
    3. Save .md persistently to data/markdown/ and SQLite
    4. Structure-preserving table-safe chunking -> Local/Hybrid Embed -> Index into SQLite + FTS5
    """
    await _emit_progress(on_progress, "received", 8, "Kiểm tra định dạng & chống trùng lặp...")

    file_kind = detect_file_kind(filename)
    if file_kind == "unknown":
        raise ValueError(
            f"Định dạng tệp '{Path(filename).suffix}' chưa được hỗ trợ. "
            "Hệ thống hỗ trợ: PDF, Word (.docx), Excel (.xlsx/.csv), PowerPoint (.pptx), HTML, Văn bản (.txt/.md), Ảnh, Âm thanh và Video."
        )

    content_hash = hashlib.sha256(file_bytes).hexdigest()
    if not force:
        existing = db.find_document_by_hash(content_hash)
        if existing:
            await _emit_progress(on_progress, "duplicate", 100, "Tệp đã có sẵn trong Kho Kiến thức (bỏ qua).")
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
        kind_hint = {
            "pdf": "Đang chuyển PDF → Markdown (.md) (Marker / pypdf)...",
            "excel": "Đang giải ô gộp Excel → Markdown (.md)...",
            "word": "Đang chuyển Word → Markdown (.md) (bảo toàn bảng, hộp chữ & ảnh nhúng)...",
            "ppt": "Đang chuyển PowerPoint → Markdown (.md)...",
            "image": "Đang OCR hình ảnh → Markdown (.md)...",
            "audio": "Đang bóc băng âm thanh → Markdown (.md)...",
            "video": "Đang phân tích video → Markdown (.md)...",
        }.get(file_kind, "Đang chuyển đổi tài liệu → Markdown (.md)...")
        await _emit_progress(on_progress, "converting", 25, kind_hint)

        # Stage 1: Convert source file to canonical Markdown (.md)
        markdown_text, method = await convert_file_to_markdown(
            file_path=stored_path,
            file_kind=file_kind,
            mime_type=mime_type,
            settings=settings,
            ai=ai,
        )
        if not markdown_text or not markdown_text.strip():
            raise ValueError("Chuyển đổi sang Markdown không thu được nội dung nào.")

        # Stage 1b: Extract & preserve embedded images from Word/PDF so zero visual info is lost
        extracted_assets: list[dict[str, Any]] = []
        extract_imgs = str(settings.get("extract_embedded_images", "true")).lower() == "true"
        if extract_imgs and file_kind in ("word", "pdf"):
            await _emit_progress(
                on_progress,
                "extracting_assets",
                46,
                "Đang tách & bảo toàn hình ảnh nhúng từ tệp gốc...",
            )
            if file_kind == "word":
                extracted_assets = await asyncio.to_thread(
                    extract_docx_embedded_images, stored_path, content_hash
                )
            elif file_kind == "pdf":
                extracted_assets = await asyncio.to_thread(
                    extract_pdf_embedded_images, stored_path, content_hash
                )
            if extracted_assets:
                markdown_text = append_assets_appendix_to_markdown(markdown_text, extracted_assets)
                db.insert_document_assets(doc_id, extracted_assets)
                method = f"{method} + {len(extracted_assets)} ảnh gốc"

        # Save persistent .md file on disk
        safe_stem = Path(safe_name).stem or "document"
        md_file_path = MARKDOWN_DIR / f"{content_hash[:12]}_{safe_stem}.md"
        md_file_path.write_text(markdown_text, encoding="utf-8")

        asset_note = f" + {len(extracted_assets)} ảnh nhúng" if extracted_assets else ""
        await _emit_progress(
            on_progress,
            "chunking",
            58,
            f"Đã tạo Markdown ({len(markdown_text):,} ký tự{asset_note}) • Đang chia đoạn bảo toàn bảng...",
        )

        # Stage 2: Markdown-aware table-safe chunking + embedding + FTS5 indexing
        chunk_records, emb_model = await _build_indexed_chunk_records(
            filename=filename,
            markdown_text=markdown_text,
            settings=settings,
            ai=ai,
            on_progress=on_progress,
        )

        await _emit_progress(
            on_progress,
            "indexing",
            86,
            f"Đang lưu {len(chunk_records)} đoạn vào chỉ mục SQLite/FTS5 & tóm tắt...",
        )
        db.insert_chunks(doc_id, filename, chunk_records)

        summary, key_topics = await _generate_summary_and_topics(
            filename, markdown_text, ai, settings=settings
        )

        db.complete_document(
            doc_id,
            summary=summary,
            key_topics=key_topics,
            chunk_count=len(chunk_records),
            total_chars=len(markdown_text),
            estimated_tokens=estimate_tokens(markdown_text),
            extraction_method=method,
            embedding_model=emb_model,
            markdown_path=str(md_file_path),
            markdown_content=markdown_text,
        )

        doc = db.get_document(doc_id)
        await _emit_progress(
            on_progress,
            "done",
            100,
            f"Hoàn tất • {len(chunk_records)} đoạn tri thức ({method})",
        )
        return {
            "duplicate": False,
            "document": doc,
            "assets_count": len(extracted_assets),
            "message": (
                f"Đã chuyển '{filename}' sang chuẩn Markdown (.md){asset_note} và học xong {len(chunk_records)} đoạn tri thức "
                f"({method})."
            ),
        }
    except Exception as exc:
        db.fail_document(doc_id, str(exc))
        raise


async def update_document_markdown_and_reindex(
    *,
    db: Database,
    doc_id: int,
    new_markdown: str,
) -> dict[str, Any]:
    """Save user-edited Markdown (.md) for a document and atomically re-index chunks + embeddings."""
    doc = db.get_document(doc_id)
    if not doc:
        raise ValueError("Không tìm thấy tài liệu.")

    cleaned_md = new_markdown.strip()
    if not cleaned_md:
        raise ValueError("Nội dung Markdown không được để trống.")

    settings = db.get_settings()
    ai = AIProvider(settings, db=db)

    md_path = Path(doc["markdown_path"]) if doc.get("markdown_path") else (
        MARKDOWN_DIR / f"{doc['content_hash'][:12]}_{Path(doc['filename']).stem}.md"
    )
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(cleaned_md, encoding="utf-8")

    chunk_records, emb_model = await _build_indexed_chunk_records(
        filename=doc["filename"],
        markdown_text=cleaned_md,
        settings=settings,
        ai=ai,
    )
    summary, key_topics = await _generate_summary_and_topics(
        doc["filename"], cleaned_md, ai, settings=settings
    )

    db.replace_document_chunks_and_markdown(
        doc_id=doc_id,
        document_name=doc["filename"],
        markdown_content=cleaned_md,
        markdown_path=str(md_path),
        chunks=chunk_records,
        summary=summary,
        key_topics=key_topics,
        total_chars=len(cleaned_md),
        estimated_tokens=estimate_tokens(cleaned_md),
        embedding_model=emb_model,
    )

    updated_doc = db.get_document(doc_id)
    return {
        "document": updated_doc,
        "markdown": cleaned_md,
        "message": f"Đã lưu bản Markdown (.md) và học lại {len(chunk_records)} đoạn tri thức!",
    }
