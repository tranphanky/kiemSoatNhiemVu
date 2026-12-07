"""Canonical Document-to-Markdown (.md) converter powered by datalab-to/marker and lossless Office parsers."""

from __future__ import annotations

import asyncio
import csv
import datetime as dt
import importlib.metadata
import io
import re
import threading
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from docx.document import Document as _DocxDocType
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pypdf import PdfReader

from app.ai_provider import AIProvider

IMAGE_OCR_PROMPT = """Bạn là chuyên gia số hóa tài liệu chuẩn Markdown cho Trạm Y tế tại Việt Nam.
Hãy chuyển đổi TOÀN BỘ nội dung hình ảnh này thành tài liệu **Markdown (.md)** CHÍNH XÁC 100%, không bỏ sót bất kỳ chữ hay số liệu nào:
1. Chép nguyên văn tất cả tiêu đề, số hiệu công văn, ngày ban hành, cơ quan ban hành, người ký, con dấu (nếu có).
2. Mọi bảng biểu PHẢI viết thành bảng Markdown chuẩn (`| Cột 1 | Cột 2 |`) giữ nguyên đầy đủ hàng, cột và giá trị từng ô.
3. Ghi rõ mọi thông số, liều lượng, chỉ tiêu, mốc thời gian, ghi chú chân trang.
4. Chia mục rõ ràng bằng tiêu đề Markdown (`## Tên mục`). Không suy diễn thông tin không có trong ảnh."""

PDF_OCR_PROMPT = """Bạn là chuyên gia số hóa văn bản hành chính & y tế Việt Nam sang chuẩn **Markdown (.md)**.
Hãy đọc và chuyển đổi NGUYÊN VĂN toàn bộ nội dung từng trang theo định dạng:
## Trang 1
[Nội dung đầy đủ trang 1, giữ nguyên mọi bảng biểu dạng bảng Markdown `| ... |`, giữ nguyên mọi tiêu đề, số liệu]
## Trang 2
[Nội dung đầy đủ trang 2...]
Tuyệt đối không tóm tắt, không lược bỏ dòng hay cột số liệu nào."""

AUDIO_VIDEO_PROMPT = """Bạn là trợ lý ghi chép chuyên môn cho Trạm Y tế Việt Nam.
Hãy chuyển hóa toàn bộ nội dung tệp âm thanh / video này thành tài liệu **Markdown (.md)** có cấu trúc đầy đủ để lưu vào Kho Kiến thức:
1. `# Tóm tắt tổng quan` (bối cảnh, người phát biểu/hướng dẫn, nội dung trọng tâm).
2. Chia chi tiết từng phần theo mốc thời gian: `## Mốc 00:00 - 02:30 | Chủ đề...`.
3. Liệt kê đầy đủ mọi số liệu, quy định, chỉ đạo, liều lượng, quy trình chuyên môn, thời hạn và phân công nhiệm vụ.
4. Nếu video có slide/bảng biểu trên màn hình, chuyển toàn bộ thành bảng Markdown chuẩn."""

# Thread-safe singleton cache for Marker ONNX/Surya artifact_dict
_MARKER_LOCK = threading.Lock()
_MARKER_ARTIFACTS: dict[bool, dict[str, Any]] = {}


def is_marker_available() -> dict[str, Any]:
    """Check whether datalab-to/marker (marker-pdf) is installed and importable."""
    try:
        from marker.converters.pdf import PdfConverter  # noqa: F401
        try:
            ver = importlib.metadata.version("marker-pdf")
        except Exception:
            ver = "installed"
        return {
            "available": True,
            "version": ver,
            "message": f"datalab-to/marker ({ver}) đã sẵn sàng (chuyển đổi chuẩn Markdown bảo toàn bảng biểu & OCR cục bộ).",
        }
    except Exception as exc:
        return {
            "available": False,
            "version": "",
            "message": f"Chưa cài marker-pdf ({exc}). Hệ thống đang dùng bộ chuyển đổi Markdown tích hợp.",
        }


def _get_marker_artifacts(no_server: bool) -> dict[str, Any]:
    with _MARKER_LOCK:
        if no_server not in _MARKER_ARTIFACTS:
            from marker.models import create_model_dict

            _MARKER_ARTIFACTS[no_server] = create_model_dict(
                load_indra=True,
                no_server=no_server,
            )
        return _MARKER_ARTIFACTS[no_server]


def _normalize_marker_markdown(raw_md: str) -> str:
    """Convert Marker pagination dividers into clean Vietnamese `## Trang N` headings and tidy whitespace."""
    if not raw_md:
        return ""

    # Marker paginate_output inserts: \n\n{0}\n------------------------------------------------\n\n
    def _page_repl(match: re.Match[str]) -> str:
        page_num = int(match.group(1)) + 1
        return f"\n\n## Trang {page_num}\n\n"

    text = re.sub(
        r"(?:^|\n\n)\{(\d+)\}\n-{10,}\n*",
        _page_repl,
        raw_md,
    )
    # Remove giant inline base64 data URIs if any while keeping alt text
    text = re.sub(r"!\[([^\]]*)\]\(data:image/[^)]+\)", lambda m: f"[Hình ảnh: {m.group(1)}]" if m.group(1).strip() else "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _run_marker_sync(
    file_path: Path,
    *,
    mode: str = "fast",
    force_ocr: bool = False,
    use_llm: bool = False,
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
) -> str:
    """Run datalab-to/marker PdfConverter synchronously (invoked via asyncio.to_thread)."""
    from marker.config.parser import ConfigParser
    from marker.converters.pdf import PdfConverter
    from marker.output import text_from_rendered

    valid_modes = {"no_ocr", "fast", "balanced", "vllm"}
    eff_mode = mode if mode in valid_modes else "fast"
    no_server = eff_mode in ("no_ocr", "fast")

    config: dict[str, Any] = {
        "output_format": "markdown",
        "mode": eff_mode,
        "paginate_output": True,
        "disable_image_extraction": True,
    }
    if force_ocr:
        config["force_ocr"] = True
    if eff_mode == "no_ocr":
        config["disable_ocr"] = True
    if use_llm and gemini_api_key:
        config["use_llm"] = True
        config["gemini_api_key"] = gemini_api_key
        config["gemini_model_name"] = gemini_model.removeprefix("models/")

    config_parser = ConfigParser(config)
    artifacts = _get_marker_artifacts(no_server=no_server)
    converter = PdfConverter(
        config=config_parser.generate_config_dict(),
        artifact_dict=artifacts,
        processor_list=config_parser.get_processors(),
        renderer=config_parser.get_renderer(),
        llm_service=config_parser.get_llm_service(),
    )
    rendered = converter(str(file_path))
    text, _, _ = text_from_rendered(rendered)
    return _normalize_marker_markdown(text)


# ==========================================================================
# Lossless Native Office -> Markdown Converters (Zero Dropped Cells / Boxes)
# ==========================================================================


def _escape_md_cell(val: str) -> str:
    cleaned = re.sub(r"\s*\n+\s*", "; ", val.strip())
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.replace("|", "\\|")


def _format_excel_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "Có" if val else "Không"
    if isinstance(val, dt.datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%d/%m/%Y")
        return val.strftime("%d/%m/%Y %H:%M")
    if isinstance(val, dt.date):
        return val.strftime("%d/%m/%Y")
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.4f}".rstrip("0").rstrip(".")
    return str(val).strip()


def _grid_to_markdown(grid: list[list[str]], sheet_title: str) -> str:
    """
    Convert a 2D spreadsheet grid (with merged cells already expanded) into lossless Markdown.
    Handles Vietnamese multi-row report titles, stacked merged headers, data rows, and trailing notes.
    """
    # Trim completely empty trailing columns and completely empty rows
    non_empty_rows = [r for r in grid if any(c.strip() for c in r)]
    if not non_empty_rows:
        return ""

    max_col = 0
    for r in non_empty_rows:
        for c_idx in range(len(r) - 1, -1, -1):
            if r[c_idx].strip():
                max_col = max(max_col, c_idx + 1)
                break
    if max_col == 0:
        return ""

    rows = [r[:max_col] + [""] * max(0, max_col - len(r)) for r in non_empty_rows]

    # Single-column sheet -> plain prose/list Markdown
    if max_col == 1:
        lines = [f"# {sheet_title}", ""]
        for r in rows:
            lines.append(f"- {r[0]}")
        return "\n".join(lines).strip()

    # Detect where the main table begins:
    # A title/preamble row usually has <= 2 distinct non-empty values when table has >= 3 columns.
    distinct_counts = [len({c.strip() for c in r if c.strip()}) for r in rows]
    max_distinct = max(distinct_counts)

    table_start = 0
    if max_distinct >= 3:
        threshold = max(3, int(max_distinct * 0.5))
        for idx, dc in enumerate(distinct_counts):
            if dc >= threshold:
                table_start = idx
                break

    preamble_rows = rows[:table_start]
    body_rows = rows[table_start:]

    # Detect trailing footnote/signature rows at bottom (only 1-2 distinct non-empty values after data)
    footer_start = len(body_rows)
    if len(body_rows) >= 4 and max_distinct >= 3:
        while footer_start > 2:
            last_row = body_rows[footer_start - 1]
            dc = len({c.strip() for c in last_row if c.strip()})
            has_numeric = any(re.search(r"\d", c) for c in last_row)
            if dc <= 2 and not has_numeric:
                footer_start -= 1
            else:
                break

    table_rows = body_rows[:footer_start]
    footer_rows = body_rows[footer_start:]

    # Detect stacked multi-row headers (common in Vietnamese Excel reports: 2-3 header rows before numeric data)
    def _looks_like_header_row(row: list[str]) -> bool:
        non_empty = [c.strip() for c in row if c.strip()]
        if not non_empty:
            return False
        # Pure numeric values (excluding STT/year-like text) indicate data row
        pure_num = sum(1 for c in non_empty if re.fullmatch(r"[\d.,%\-+/]+", c))
        return pure_num <= max(1, int(len(non_empty) * 0.25))

    header_row_count = 1
    if len(table_rows) >= 3 and _looks_like_header_row(table_rows[0]):
        if _looks_like_header_row(table_rows[1]):
            # Check if row 1 has sub-headers (e.g. different values under merged group header in row 0)
            # Only merge row 1 as header if row 2 looks like data OR row 0 had repeated merged values
            row0_has_dups = len(set(c for c in table_rows[0] if c)) < len([c for c in table_rows[0] if c])
            row2_is_data = not _looks_like_header_row(table_rows[2])
            if row0_has_dups or row2_is_data:
                header_row_count = 2
                if len(table_rows) >= 4 and _looks_like_header_row(table_rows[2]):
                    row1_has_dups = len(set(c for c in table_rows[1] if c)) < len([c for c in table_rows[1] if c])
                    if row1_has_dups:
                        header_row_count = 3

    header_rows = table_rows[:header_row_count]
    data_rows = table_rows[header_row_count:]

    # Combine stacked headers column by column without repeating identical merged labels
    combined_headers: list[str] = []
    for col in range(max_col):
        parts: list[str] = []
        for hr in header_rows:
            val = _escape_md_cell(hr[col])
            if val and (not parts or parts[-1] != val):
                parts.append(val)
        combined_headers.append(" - ".join(parts) if parts else f"Cột {col + 1}")

    out: list[str] = [f"# {sheet_title}", ""]

    if preamble_rows:
        for pr in preamble_rows:
            uniq = list(dict.fromkeys(_escape_md_cell(c) for c in pr if c.strip()))
            if uniq:
                out.append("> " + " | ".join(uniq))
        out.append("")

    # Emit Markdown table
    out.append("| " + " | ".join(combined_headers) + " |")
    out.append("| " + " | ".join(["---"] * max_col) + " |")
    for dr in data_rows:
        cells = [_escape_md_cell(c) for c in dr]
        out.append("| " + " | ".join(cells) + " |")

    if footer_rows:
        out.append("")
        for fr in footer_rows:
            uniq = list(dict.fromkeys(_escape_md_cell(c) for c in fr if c.strip()))
            if uniq:
                out.append(f"*{'; '.join(uniq)}*")

    return "\n".join(out).strip()


def excel_to_markdown(file_path: Path) -> tuple[str, str]:
    """Lossless Excel (.xlsx/.xlsm/.csv) to Markdown preserving ALL merged cells, multi-row headers, and sheets."""
    ext = file_path.suffix.lower()
    if ext == ".csv":
        raw = file_path.read_bytes()
        decoded = ""
        for enc in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
            try:
                decoded = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        rows = list(csv.reader(io.StringIO(decoded)))
        md = _grid_to_markdown(rows, f"Bảng CSV: {file_path.stem}")
        return md, "Chuyển đổi CSV → Markdown (bảo toàn 100% ô & tiêu đề)"

    # IMPORTANT: read_only=False so ws.merged_cells.ranges is fully accessible!
    wb = load_workbook(filename=str(file_path), read_only=False, data_only=True)
    sheet_markdowns: list[str] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            max_r = ws.max_row or 0
            max_c = ws.max_column or 0
            if max_r == 0 or max_c == 0:
                continue

            # Build full grid
            grid: list[list[str]] = [
                [_format_excel_value(ws.cell(r, c).value) for c in range(1, max_c + 1)]
                for r in range(1, max_r + 1)
            ]

            # Expand EVERY merged cell range so NO header or grouped row label is ever blank
            for rng in ws.merged_cells.ranges:
                top_val = grid[rng.min_row - 1][rng.min_col - 1]
                if not top_val:
                    continue
                for r in range(rng.min_row - 1, min(rng.max_row, max_r)):
                    for c in range(rng.min_col - 1, min(rng.max_col, max_c)):
                        if not grid[r][c]:
                            grid[r][c] = top_val

            md = _grid_to_markdown(grid, f"Sheet: {sheet_name}")
            if md:
                sheet_markdowns.append(md)
    finally:
        wb.close()

    return "\n\n---\n\n".join(sheet_markdowns).strip(), "Chuyển đổi Excel → Markdown (giải ô gộp & bảo toàn 100% bảng)"


def _extract_docx_textbox_blocks(element) -> list[str]:
    """Extract text and tables hidden inside Word drawing textboxes (w:txbxContent)."""
    lines: list[str] = []
    for txbx in element.iter(qn("w:txbxContent")):
        for child in txbx:
            tag = child.tag.split("}")[-1]
            if tag == "p":
                txt = "".join(t.text or "" for t in child.iter(qn("w:t"))).strip()
                if txt:
                    lines.append(txt)
            elif tag == "tbl":
                md_tbl = _xml_table_to_markdown(child)
                if md_tbl:
                    lines.append(md_tbl)
    return lines


def _xml_table_to_markdown(tbl_el) -> str:
    """Convert a Word XML table (w:tbl) to clean Markdown respecting gridSpan and vMerge."""
    raw_rows: list[list[str]] = []
    prev_row_vals: list[str] = []

    for tr in tbl_el.findall(qn("w:tr")):
        row_cells: list[str] = []
        col_cursor = 0
        for tc in tr.findall(qn("w:tc")):
            tc_pr = tc.find(qn("w:tcPr"))
            span = 1
            vmerge_continue = False
            if tc_pr is not None:
                gs = tc_pr.find(qn("w:gridSpan"))
                if gs is not None:
                    try:
                        span = max(1, int(gs.get(qn("w:val"), "1")))
                    except ValueError:
                        span = 1
                vm = tc_pr.find(qn("w:vMerge"))
                if vm is not None and vm.get(qn("w:val")) != "restart":
                    vmerge_continue = True

            # Collect direct paragraph texts and nested tables inside this cell
            cell_parts: list[str] = []
            for child in tc:
                ctag = child.tag.split("}")[-1]
                if ctag == "p":
                    ptxt = "".join(t.text or "" for t in child.iter(qn("w:t"))).strip()
                    if ptxt:
                        cell_parts.append(ptxt)
                elif ctag == "tbl":
                    nested = _xml_table_to_markdown(child)
                    if nested:
                        cell_parts.append(nested.replace("\n", "; "))

            cell_text = "; ".join(cell_parts).strip()
            if vmerge_continue and not cell_text and col_cursor < len(prev_row_vals):
                cell_text = prev_row_vals[col_cursor]

            escaped = _escape_md_cell(cell_text)
            for _ in range(span):
                row_cells.append(escaped)
                col_cursor += 1

        if any(c for c in row_cells):
            raw_rows.append(row_cells)
            prev_row_vals = row_cells

    if not raw_rows:
        return ""

    col_count = max(len(r) for r in raw_rows)
    norm = [r + [""] * (col_count - len(r)) for r in raw_rows]
    header = "| " + " | ".join(norm[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join([header, sep] + body)


def docx_to_markdown(file_path: Path) -> tuple[str, str]:
    """Lossless Word (.docx) to Markdown preserving headings, lists, textboxes, headers/footers, and merged tables."""
    doc = DocxDocument(str(file_path))
    md_blocks: list[str] = []

    # 1. Extract non-empty section headers (agency names, form codes)
    seen_hf: set[str] = set()
    header_lines: list[str] = []
    for sec in doc.sections:
        for hf in (sec.header, sec.first_page_header):
            if hf is None:
                continue
            for p in hf.paragraphs:
                t = p.text.strip()
                if t and t not in seen_hf:
                    seen_hf.add(t)
                    header_lines.append(t)
            for tbl in hf.tables:
                mt = _xml_table_to_markdown(tbl._tbl)
                if mt and mt not in seen_hf:
                    seen_hf.add(mt)
                    header_lines.append(mt)
    if header_lines:
        md_blocks.append("> **Tiêu đề trang:** " + " | ".join(header_lines))

    # 2. Walk main document body in true reading order
    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            # Extract direct paragraph text (excluding textboxes to avoid duplication)
            txt = p.text.strip()
            style_name = (p.style.name or "").lower() if p.style else ""

            if txt:
                if style_name.startswith("heading 1") or style_name == "title":
                    md_blocks.append(f"# {txt}")
                elif style_name.startswith("heading 2") or style_name == "subtitle":
                    md_blocks.append(f"## {txt}")
                elif style_name.startswith("heading"):
                    md_blocks.append(f"### {txt}")
                elif "list bullet" in style_name:
                    md_blocks.append(f"- {txt}")
                elif "list number" in style_name:
                    md_blocks.append(f"1. {txt}")
                elif re.match(r"^(I|II|III|IV|V|VI|VII|VIII|IX|X)\.\s+[A-ZĐÀ-Ỹ]", txt):
                    md_blocks.append(f"## {txt}")
                else:
                    md_blocks.append(txt)

            # Also extract any textboxes embedded in this paragraph's drawings
            tb_blocks = _extract_docx_textbox_blocks(child)
            for tb in tb_blocks:
                if tb and tb != txt:
                    md_blocks.append(tb)

        elif isinstance(child, CT_Tbl):
            md_tbl = _xml_table_to_markdown(child)
            if md_tbl:
                md_blocks.append(md_tbl)

    # 3. Extract non-empty footers (page footnotes / document codes)
    footer_lines: list[str] = []
    for sec in doc.sections:
        for hf in (sec.footer, sec.first_page_footer):
            if hf is None:
                continue
            for p in hf.paragraphs:
                t = p.text.strip()
                if t and t not in seen_hf:
                    seen_hf.add(t)
                    footer_lines.append(t)
    if footer_lines:
        md_blocks.append("---\n> **Chân trang:** " + " | ".join(footer_lines))

    return "\n\n".join(md_blocks).strip(), "Chuyển đổi Word → Markdown (bảo toàn bảng gộp, hộp chữ & tiêu đề)"


def pptx_to_markdown(file_path: Path) -> tuple[str, str]:
    """Lossless PowerPoint (.pptx) to Markdown preserving slides, tables, grouped shapes, and notes."""
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError(
            "Chưa cài thư viện python-pptx (thường gặp trên Python 3.15). "
            "Hãy chuyển slide sang PDF rồi tải lên, hoặc cài Python 3.12 để dùng đầy đủ PowerPoint + Marker."
        ) from exc

    prs = Presentation(str(file_path))
    slide_blocks: list[str] = []

    def _extract_shapes(shapes, out_lines: list[str]) -> None:
        for shape in shapes:
            if shape.shape_type == 6 and hasattr(shape, "shapes"):  # GroupShape
                _extract_shapes(shape.shapes, out_lines)
                continue
            if getattr(shape, "has_table", False):
                tbl = shape.table
                rows = [
                    [_escape_md_cell(c.text) for c in row.cells]
                    for row in tbl.rows
                ]
                rows = [r for r in rows if any(r)]
                if rows:
                    col_n = max(len(r) for r in rows)
                    norm = [r + [""] * (col_n - len(r)) for r in rows]
                    tbl_md = "\n".join(
                        [
                            "| " + " | ".join(norm[0]) + " |",
                            "| " + " | ".join(["---"] * col_n) + " |",
                        ]
                        + ["| " + " | ".join(r) + " |" for r in norm[1:]]
                    )
                    out_lines.append(tbl_md)
            elif getattr(shape, "has_text_frame", False):
                paras = [p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip()]
                if paras:
                    out_lines.append("\n".join(paras))

    for idx, slide in enumerate(prs.slides, start=1):
        title_txt = ""
        if slide.shapes.title and slide.shapes.title.text:
            title_txt = slide.shapes.title.text.strip()
        heading = f"## Slide {idx}" + (f": {title_txt}" if title_txt else "")
        lines: list[str] = [heading]
        _extract_shapes(slide.shapes, lines)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"> **Ghi chú thuyết trình:** {notes}")
        slide_blocks.append("\n\n".join(lines))

    return "\n\n".join(slide_blocks).strip(), "Chuyển đổi PowerPoint → Markdown (đủ slide, bảng & ghi chú)"


def html_to_markdown(file_path: Path) -> tuple[str, str]:
    """Convert HTML file to clean Markdown preserving headings, lists, and tables."""
    raw = file_path.read_bytes()
    html = raw.decode("utf-8-sig", errors="replace")
    try:
        from markdownify import markdownify as md_convert

        md = md_convert(html, heading_style="ATX", strip=["script", "style"])
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        return md, "Chuyển đổi HTML → Markdown (markdownify)"
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
        return re.sub(r"\s+", " ", text).strip(), "Trích xuất HTML"


def text_to_markdown(file_path: Path) -> tuple[str, str]:
    """Decode plain text / Markdown / JSON / XML into canonical UTF-8 Markdown."""
    raw = file_path.read_bytes()
    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "latin-1"):
        try:
            decoded = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    ext = file_path.suffix.lower()
    if ext == ".md":
        return decoded.strip(), "Markdown (.md) nguyên bản"
    return decoded.strip(), "Chuyển đổi Văn bản → Markdown"


def _pypdf_layout_to_markdown(file_path: Path) -> tuple[str, int, int]:
    """Fallback PDF extractor using pypdf layout mode to preserve column structure."""
    reader = PdfReader(str(file_path))
    pages_md: list[str] = []
    total_chars = 0
    for idx, page in enumerate(reader.pages, start=1):
        try:
            txt = (page.extract_text(extraction_mode="layout") or "").strip()
        except Exception:
            txt = (page.extract_text() or "").strip()
        txt = re.sub(r"\n{3,}", "\n\n", txt)
        if txt:
            total_chars += len(txt)
            pages_md.append(f"## Trang {idx}\n\n{txt}")
    return "\n\n".join(pages_md).strip(), max(1, len(reader.pages)), total_chars


# ==========================================================================
# Unified Entrypoint: Convert ANY Supported File -> Canonical Markdown (.md)
# ==========================================================================


async def convert_file_to_markdown(
    *,
    file_path: Path,
    file_kind: str,
    mime_type: str,
    settings: dict[str, str],
    ai: AIProvider,
) -> tuple[str, str]:
    """
    Convert any uploaded file into canonical structured Markdown (.md) BEFORE indexing.
    Uses datalab-to/marker for PDFs (and optionally Office/Images), lossless merged-cell parsers
    for Excel/Word/PowerPoint, and multimodal AI for Audio/Video/complex scans.
    """
    engine = (settings.get("converter_engine") or "auto").lower()
    marker_mode = (settings.get("marker_mode") or "fast").lower()
    marker_force_ocr = str(settings.get("marker_force_ocr", "false")).lower() == "true"
    marker_use_llm = str(settings.get("marker_use_llm", "false")).lower() == "true"
    gemini_key = settings.get("gemini_api_key", "").strip()
    gemini_model = ai.get_gemini_chain("media")[0] if ai.provider == "gemini" else "gemini-3.5-flash-lite"
    marker_info = is_marker_available()

    # 1. Plain text / Markdown
    if file_kind == "text":
        return text_to_markdown(file_path)

    # 2. Excel / CSV (Lossless merged-cell resolver by default so wide sheets never truncate)
    if file_kind == "excel":
        if engine == "marker_all" and marker_info["available"] and file_path.suffix.lower() != ".csv":
            try:
                md = await asyncio.to_thread(
                    _run_marker_sync,
                    file_path,
                    mode=marker_mode,
                    force_ocr=marker_force_ocr,
                    use_llm=marker_use_llm,
                    gemini_api_key=gemini_key,
                    gemini_model=gemini_model,
                )
                if md.strip():
                    return md, f"datalab-to/marker ({marker_mode}) → Markdown"
            except Exception:
                pass
        return excel_to_markdown(file_path)

    # 3. Word (.docx)
    if file_kind == "word":
        if engine == "marker_all" and marker_info["available"]:
            try:
                md = await asyncio.to_thread(
                    _run_marker_sync,
                    file_path,
                    mode=marker_mode,
                    force_ocr=marker_force_ocr,
                    use_llm=marker_use_llm,
                    gemini_api_key=gemini_key,
                    gemini_model=gemini_model,
                )
                if md.strip():
                    return md, f"datalab-to/marker ({marker_mode}) → Markdown"
            except Exception:
                pass
        return docx_to_markdown(file_path)

    # 4. PowerPoint (.pptx)
    if file_kind == "ppt":
        return pptx_to_markdown(file_path)

    # 5. HTML (.html, .htm)
    if file_kind == "html":
        return html_to_markdown(file_path)

    # 6. PDF -> datalab-to/marker primary engine, or Gemini PDF-to-Markdown when Marker unavailable / selected
    if file_kind == "pdf":
        marker_error: str | None = None
        if engine in ("auto", "marker_all") and marker_info["available"]:
            try:
                md = await asyncio.to_thread(
                    _run_marker_sync,
                    file_path,
                    mode=marker_mode,
                    force_ocr=marker_force_ocr,
                    use_llm=marker_use_llm,
                    gemini_api_key=gemini_key,
                    gemini_model=gemini_model,
                )
                if md and len(md.strip()) >= 20:
                    llm_tag = " + Gemini LLM" if (marker_use_llm and gemini_key) else ""
                    return md, f"datalab-to/marker ({marker_mode}{llm_tag}) → Markdown"
            except Exception as exc:
                marker_error = str(exc)

        # If Marker is unavailable/failed OR user chose gemini_md, use Gemini Multimodal PDF->Markdown
        if engine == "gemini_md" or (engine != "native" and ai.has_api_key and ai.provider == "gemini"):
            try:
                ocr_md, method = await ai.extract_from_media(
                    file_path=file_path,
                    mime_type="application/pdf",
                    file_kind="pdf",
                    prompt=PDF_OCR_PROMPT,
                )
                if ocr_md and len(ocr_md.strip()) >= 10:
                    return ocr_md, f"{method} → Markdown (PDF chuẩn bảng & OCR)"
            except Exception as exc:
                marker_error = marker_error or str(exc)

        # Fallback: pypdf layout mode
        md_pypdf, page_count, total_chars = _pypdf_layout_to_markdown(file_path)
        if not md_pypdf:
            extra = f" (Chi tiết: {marker_error})" if marker_error else ""
            raise ValueError(
                "Tệp PDF này là bản quét dạng ảnh và không trích xuất được lớp chữ."
                f"{extra} Hãy cài Python 3.12 để dùng Marker offline hoặc nhập Google Gemini API Key trong Cài đặt."
            )

        fallback_note = " (dự phòng pypdf layout)" if marker_error else f" (pypdf layout, {page_count} trang)"
        return md_pypdf, f"Chuyển đổi PDF → Markdown{fallback_note}"

    # 7. Images -> Gemini/OpenAI Vision OCR OR offline Marker Indra ONNX OCR
    if file_kind == "image":
        if engine == "marker_all" and marker_info["available"]:
            try:
                md = await asyncio.to_thread(
                    _run_marker_sync,
                    file_path,
                    mode=marker_mode,
                    force_ocr=True,
                    use_llm=marker_use_llm,
                    gemini_api_key=gemini_key,
                    gemini_model=gemini_model,
                )
                if md.strip():
                    return md, f"datalab-to/marker OCR ({marker_mode}) → Markdown"
            except Exception:
                pass

        if ai.has_api_key:
            try:
                ocr_md, method = await ai.extract_from_media(
                    file_path=file_path,
                    mime_type=mime_type,
                    file_kind="image",
                    prompt=IMAGE_OCR_PROMPT,
                )
                return ocr_md, f"{method} → Markdown"
            except Exception:
                if not marker_info["available"]:
                    raise

        # Offline fallback: Marker Indra ONNX OCR works without any API key!
        if marker_info["available"]:
            md = await asyncio.to_thread(
                _run_marker_sync,
                file_path,
                mode="fast",
                force_ocr=True,
            )
            if md.strip():
                return md, "datalab-to/marker OCR cục bộ (fast) → Markdown"

        raise ValueError(
            "Không thể đọc ảnh này. Vui lòng nhập Google Gemini API Key trong Cài đặt hoặc bật datalab-to/marker."
        )

    # 8. Audio / Video -> Multimodal AI Timestamped Markdown
    if file_kind in ("audio", "video"):
        md, method = await ai.extract_from_media(
            file_path=file_path,
            mime_type=mime_type,
            file_kind=file_kind,
            prompt=AUDIO_VIDEO_PROMPT,
        )
        return md, f"{method} → Markdown"

    raise ValueError(f"Định dạng chưa được hỗ trợ: {file_kind}")
