"""Embedded image extraction (Word/PDF) and On-Demand Visual RAG page renderer."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from app.config import ASSETS_DIR, MIME_BY_EXT
from app.database import Database

WEB_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _guess_image_ext(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext in WEB_IMAGE_EXTS:
        return ext
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    return ""


def extract_docx_embedded_images(
    file_path: Path,
    doc_hash: str,
    *,
    min_bytes: int = 4096,
    max_images: int = 20,
) -> list[dict[str, Any]]:
    """Extract embedded images from a Word (.docx) package while skipping tiny decorative icons."""
    assets: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    out_dir = ASSETS_DIR / f"doc_{doc_hash[:12]}"

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            media_entries = sorted(
                name for name in zf.namelist() if name.startswith("word/media/") and not name.endswith("/")
            )
            idx = 0
            for entry in media_entries:
                if len(assets) >= max_images:
                    break
                data = zf.read(entry)
                if len(data) < min_bytes:
                    continue
                ext = _guess_image_ext(entry, data)
                if not ext:
                    continue
                img_hash = hashlib.sha256(data).hexdigest()[:16]
                if img_hash in seen_hashes:
                    continue
                seen_hashes.add(img_hash)

                idx += 1
                out_dir.mkdir(parents=True, exist_ok=True)
                out_name = f"word_img_{idx:02d}{ext}"
                out_path = out_dir / out_name
                out_path.write_bytes(data)
                rel_path = f"doc_{doc_hash[:12]}/{out_name}"
                assets.append(
                    {
                        "asset_type": "embedded_image",
                        "location": f"Hình nhúng #{idx}",
                        "caption": f"Hình ảnh nhúng #{idx} trong tệp Word ({Path(entry).name})",
                        "file_path": str(out_path),
                        "rel_path": rel_path,
                        "mime_type": MIME_BY_EXT.get(ext, "image/png"),
                        "file_size": len(data),
                    }
                )
    except Exception:
        return assets

    return assets


def extract_pdf_embedded_images(
    file_path: Path,
    doc_hash: str,
    *,
    min_bytes: int = 6144,
    max_images: int = 16,
) -> list[dict[str, Any]]:
    """Extract embedded images from PDF pages (deduplicating repeated headers/logos)."""
    assets: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    out_dir = ASSETS_DIR / f"doc_{doc_hash[:12]}"

    try:
        reader = PdfReader(str(file_path))
        for page_num, page in enumerate(reader.pages, start=1):
            if len(assets) >= max_images:
                break
            try:
                page_images = list(page.images)
            except Exception:
                continue
            img_idx = 0
            for img_obj in page_images:
                if len(assets) >= max_images:
                    break
                data = getattr(img_obj, "data", b"") or b""
                if len(data) < min_bytes:
                    continue
                ext = _guess_image_ext(getattr(img_obj, "name", ""), data)
                if not ext:
                    continue
                img_hash = hashlib.sha256(data).hexdigest()[:16]
                if img_hash in seen_hashes:
                    continue
                seen_hashes.add(img_hash)

                img_idx += 1
                out_dir.mkdir(parents=True, exist_ok=True)
                out_name = f"pdf_p{page_num}_img{img_idx:02d}{ext}"
                out_path = out_dir / out_name
                out_path.write_bytes(data)
                rel_path = f"doc_{doc_hash[:12]}/{out_name}"
                assets.append(
                    {
                        "asset_type": "embedded_image",
                        "location": f"Trang {page_num}",
                        "caption": f"Hình ảnh nhúng trên Trang {page_num} ({out_name})",
                        "file_path": str(out_path),
                        "rel_path": rel_path,
                        "mime_type": MIME_BY_EXT.get(ext, "image/png"),
                        "file_size": len(data),
                    }
                )
    except Exception:
        return assets

    return assets


def append_assets_appendix_to_markdown(markdown_text: str, assets: list[dict[str, Any]]) -> str:
    """Append a clean Markdown visual appendix linking every extracted embedded image."""
    if not assets:
        return markdown_text
    lines = [
        markdown_text.strip(),
        "",
        "---",
        "",
        "## Hình ảnh nhúng trong tài liệu",
        "",
        f"*Hệ thống đã tách và lưu giữ nguyên bản **{len(assets)} hình ảnh nhúng** từ tệp gốc (có thể bật chế độ **Soi trang/ảnh gốc (Vision)** khi hỏi đáp để AI đọc trực tiếp bảng chụp, sơ đồ, dấu đỏ trong ảnh):*",
        "",
    ]
    for a in assets:
        rel = a["rel_path"]
        cap = a.get("caption") or a.get("location") or "Hình ảnh nhúng"
        lines.append(f"### {a.get('location', 'Hình nhúng')}")
        lines.append(f"![{cap}](/api/assets/file/{rel})")
        lines.append("")
    return "\n".join(lines).strip()


def render_pdf_page_to_png(pdf_path: Path, page_number: int, scale: float = 1.8) -> bytes | None:
    """
    On-demand render a single 1-indexed PDF page to PNG using pypdfium2 (with disk cache).
    Returns None gracefully if pypdfium2 is unavailable.
    """
    if not pdf_path.exists() or page_number < 1:
        return None

    cache_dir = ASSETS_DIR / "page_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{pdf_path.resolve()}|{pdf_path.stat().st_mtime_ns}|p{page_number}".encode("utf-8")).hexdigest()[:16]
    cache_file = cache_dir / f"{key}_p{page_number}.png"
    if cache_file.exists():
        return cache_file.read_bytes()

    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(str(pdf_path))
        try:
            if page_number > len(pdf):
                page_number = len(pdf)
            page = pdf[page_number - 1]
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil()
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            cache_file.write_bytes(png_bytes)
            return png_bytes
        finally:
            pdf.close()
    except Exception:
        return None


def _parse_page_number(location: str) -> int:
    m = re.search(r"Trang\s+(\d+)", location or "", re.IGNORECASE)
    if m:
        return max(1, int(m.group(1)))
    return 1


def collect_visual_evidence_for_chunks(
    *,
    db: Database,
    chunks: list[dict[str, Any]],
    force_visual: bool = False,
    auto_visual: bool = True,
    max_images: int = 2,
) -> list[dict[str, Any]]:
    """
    On-Demand Visual RAG selector:
    Picks ONLY the 1-2 most relevant original PDF pages or embedded Word/PDF images
    for the retrieved chunks — NEVER re-reading the entire knowledge base!
    """
    if not chunks:
        return []
    if not force_visual and not auto_visual:
        return []

    doc_ids = list(dict.fromkeys(int(ch["document_id"]) for ch in chunks[:4]))
    docs_by_id = {did: db.get_document(did) for did in doc_ids}
    assets_all = db.get_assets_for_document_ids(doc_ids)
    assets_by_doc: dict[int, list[dict[str, Any]]] = {}
    for a in assets_all:
        assets_by_doc.setdefault(int(a["document_id"]), []).append(a)

    selected: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for ch in chunks[:4]:
        if len(selected) >= max_images:
            break
        did = int(ch["document_id"])
        doc = docs_by_id.get(did)
        if not doc:
            continue

        file_kind = doc.get("file_kind", "")
        stored_path = Path(doc.get("stored_path", ""))
        chunk_mentions_image = "/api/assets/file/" in (ch.get("content") or "") or "Hình ảnh nhúng" in (ch.get("content") or "")

        # 1. Uploaded Image file -> attach original image
        if file_kind == "image" and stored_path.exists() and (force_visual or auto_visual):
            key = f"img:{stored_path}"
            if key not in seen_keys:
                seen_keys.add(key)
                mime = MIME_BY_EXT.get(stored_path.suffix.lower(), "image/png")
                selected.append(
                    {
                        "label": f"{doc['filename']} (Ảnh gốc)",
                        "path": str(stored_path),
                        "mime_type": mime,
                    }
                )
                continue

        # 2. PDF file -> render ONLY the exact matched page when force_visual=True,
        #    or attach embedded image on that page when auto_visual detects an image chunk
        if file_kind == "pdf":
            page_num = _parse_page_number(ch.get("location", ""))
            if force_visual and stored_path.exists():
                key = f"pdf:{did}:p{page_num}"
                if key not in seen_keys:
                    png_bytes = render_pdf_page_to_png(stored_path, page_num)
                    if png_bytes:
                        seen_keys.add(key)
                        selected.append(
                            {
                                "label": f"{doc['filename']} — Trang {page_num} (Ảnh trang PDF gốc)",
                                "bytes": png_bytes,
                                "mime_type": "image/png",
                            }
                        )
                        continue
            # Fallback or auto-trigger: attach extracted embedded image for this page/document
            if force_visual or chunk_mentions_image:
                doc_assets = assets_by_doc.get(did, [])
                # Prefer assets matching the exact page first
                matching = [a for a in doc_assets if a.get("location") == f"Trang {page_num}"] or doc_assets
                for a in matching:
                    if len(selected) >= max_images:
                        break
                    ap = Path(a["file_path"])
                    key = f"asset:{a['id']}"
                    if ap.exists() and key not in seen_keys:
                        seen_keys.add(key)
                        selected.append(
                            {
                                "label": f"{doc['filename']} — {a['location']} ({a['caption']})",
                                "path": str(ap),
                                "mime_type": a.get("mime_type", "image/png"),
                            }
                        )

        # 3. Word (.docx) file -> attach extracted embedded images when force_visual or chunk references them
        if file_kind == "word" and (force_visual or chunk_mentions_image):
            for a in assets_by_doc.get(did, []):
                if len(selected) >= max_images:
                    break
                ap = Path(a["file_path"])
                key = f"asset:{a['id']}"
                if ap.exists() and key not in seen_keys:
                    seen_keys.add(key)
                    selected.append(
                        {
                            "label": f"{doc['filename']} — {a['location']}",
                            "path": str(ap),
                            "mime_type": a.get("mime_type", "image/png"),
                        }
                    )

    return selected
