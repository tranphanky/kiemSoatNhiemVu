"""Vietnamese Official Administrative Document Studio & Nghị định 30/2020/NĐ-CP DOCX Exporter."""

from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Any

from docx import Document as DocxDocument
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from app.ai_provider import AIProvider
from app.config import DOCUMENT_TYPES
from app.database import Database
from app.retrieval import hybrid_search
from app.verification import format_station_context

DRAFT_SYSTEM_PROMPT = """Bạn là chuyên viên văn thư & chuyên môn y tế tuyến xã dày dạn kinh nghiệm tại Việt Nam, am hiểu sâu Nghị định 30/2020/NĐ-CP về công tác văn thư và chuyên môn Trạm Y tế.

Nhiệm vụ: Soạn thảo văn bản hành chính / chuyên môn hoàn chỉnh, trang trọng, đúng thể thức, sát thực tế Trạm Y tế.
Nếu trong [Tri thức liên quan từ kho tài liệu Trạm] có số liệu, chỉ tiêu, lịch trình, số công văn căn cứ — PHẢI sử dụng chính xác các dữ liệu đó và ghi `verification = "green"`.
Nếu phải tự ước lượng hoặc chừa chỗ trống `[...]` cho số liệu chưa có trong kho tài liệu — PHẢI ghi rõ dấu `[...]` để cán bộ điền và đặt `verification = "yellow"`.

Trả về DUY NHẤT 1 JSON hợp lệ:
{
  "doc_number": "Số: .../CV-TYT (hoặc ký hiệu đúng loại văn bản)",
  "title": "Tên văn bản hoặc trích yếu (VD: V/v triển khai chiến dịch tiêm chủng mở rộng tháng 12/2026)",
  "subtitle": "Tiêu đề phụ nếu là Kế hoạch/Báo cáo/Tờ trình/Thông báo/Quyết định (để trống nếu là Công văn)",
  "recipient": "Kính gửi (VD: Ủy ban nhân dân xã ...; Trung tâm Y tế huyện ...)",
  "body_markdown": "Toàn bộ nội dung chính của văn bản (KHÔNG lặp lại quốc hiệu, tiêu ngữ, tên cơ quan hay phần ký tên cuối trang vì hệ thống tự gắn chuẩn Nghị định 30). Chia mục rõ ràng I., II., 1., 2., - ...",
  "recipients_footer": ["Như trên;", "Lưu: VT, TYT."],
  "verification": "green hoặc yellow",
  "verification_note": "Giải thích ngắn gọn văn bản đã dùng dữ liệu nào từ Kho Kiến thức hoặc những chỗ [...] cần cán bộ Trạm rà soát lại."
}"""


def _vietnamese_today_str(locality: str) -> str:
    now = datetime.now()
    place = locality.split(",")[0].strip() if locality else "Địa danh"
    if not place or "..." in place:
        place = ".........."
    return f"{place}, ngày {now.day:02d} tháng {now.month:02d} năm {now.year}"


def _build_template_fallback(
    *,
    doc_type: str,
    prompt: str,
    recipient: str,
    doc_number: str,
    profile: dict[str, str],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Generate a high-quality structured official draft even without an API key."""
    meta = DOCUMENT_TYPES.get(doc_type, DOCUMENT_TYPES["cong_van"])
    code = meta["code"]
    station_code = profile.get("station_code") or "TYT"
    station_name = profile.get("station_name") or "TRẠM Y TẾ XÃ"
    number = doc_number.strip() or f"Số: .../{code}-{station_code}"
    target = recipient.strip() or "Ủy ban nhân dân xã; Trung tâm Y tế huyện"

    kb_excerpt_lines = []
    if chunks:
        kb_excerpt_lines.append("Căn cứ các tài liệu đã lưu tại Trạm:")
        for ch in chunks[:3]:
            snippet = re.sub(r"\s+", " ", ch["content"]).strip()[:220]
            kb_excerpt_lines.append(f"- Theo **{ch['document_name']}** ({ch['location']}): {snippet}...")
    else:
        kb_excerpt_lines.append("- Căn cứ chức năng, nhiệm vụ của Trạm Y tế và tình hình thực tế tại địa phương.")

    kb_block = "\n".join(kb_excerpt_lines)

    if doc_type == "cong_van":
        title = f"V/v {prompt[:110]}"
        subtitle = ""
        body = (
            f"{kb_block}\n\n"
            f"Thực hiện nhiệm vụ chuyên môn y tế trên địa bàn, {station_name} báo cáo và đề nghị nội dung sau:\n\n"
            f"1. **Nội dung trọng tâm**: {prompt}\n"
            f"2. **Thời gian và phạm vi triển khai**: Từ ngày [...] đến ngày [...] tại {profile.get('locality') or 'địa bàn xã'}.\n"
            f"3. **Đề nghị phối hợp**: Kính đề nghị Quý cơ quan quan tâm chỉ đạo, phối hợp cùng Trạm Y tế triển khai đảm bảo tiến độ và hiệu quả.\n\n"
            f"{station_name} trân trọng báo cáo và rất mong nhận được sự quan tâm, chỉ đạo./."
        )
    elif doc_type == "ke_hoach":
        title = "KẾ HOẠCH"
        subtitle = prompt[:140]
        body = (
            f"{kb_block}\n\n"
            f"**I. MỤC ĐÍCH, YÊU CẦU**\n"
            f"1. Mục đích: Tổ chức triển khai đồng bộ, hiệu quả nội dung: {prompt}.\n"
            f"2. Yêu cầu: Đảm bảo an toàn chuyên môn, đúng quy trình của Bộ Y tế, báo cáo kết quả đúng thời hạn.\n\n"
            f"**II. ĐỐI TƯỢNG, THỜI GIAN VÀ ĐỊA ĐIỂM**\n"
            f"- Đối tượng: [...]\n"
            f"- Thời gian thực hiện: Từ ngày [...] đến ngày [...].\n"
            f"- Địa điểm: Tại {station_name} và các thôn/ấp trên địa bàn.\n\n"
            f"**III. NỘI DUNG VÀ GIẢI PHÁP TRIỂN KHAI**\n"
            f"1. Công tác rà soát, lập danh sách và chuẩn bị vật tư, nhân lực.\n"
            f"2. Tổ chức thực hiện chuyên môn đúng quy định, đảm bảo công tác kiểm soát nhiễm khuẩn và an toàn.\n"
            f"3. Công tác truyền thông giáo dục sức khỏe trên hệ thống loa truyền thanh xã.\n\n"
            f"**IV. PHÂN CÔNG TỔ CHỨC THỰC HIỆN**\n"
            f"- Trưởng Trạm Y tế: Chỉ đạo chung, kiểm tra giám sát toàn bộ quá trình triển khai.\n"
            f"- Cán bộ chuyên trách: Chuẩn bị hồ sơ, vật tư, trực tiếp thực hiện và tổng hợp báo cáo.\n\n"
            f"Trên đây là Kế hoạch của {station_name}, kính trình cấp trên xem xét và tổ chức thực hiện./."
        )
    elif doc_type == "bao_cao":
        title = "BÁO CÁO"
        subtitle = prompt[:140]
        body = (
            f"{kb_block}\n\n"
            f"**I. ĐẶC ĐIỂM TÌNH HÌNH**\n"
            f"Trong kỳ báo cáo, {station_name} đã bám sát chỉ đạo của cấp trên, duy trì ổn định công tác khám chữa bệnh và y tế dự phòng.\n\n"
            f"**II. KẾT QUẢ THỰC HIỆN**\n"
            f"1. Nội dung báo cáo chính: {prompt}\n"
            f"2. Các chỉ tiêu đạt được: [...]\n"
            f"3. Công tác phối hợp và truyền thông: [...]\n\n"
            f"**III. TỒN TẠI, KHÓ KHĂN VÀ NGUYÊN NHÂN**\n"
            f"- Khó khăn, hạn chế: [...]\n\n"
            f"**IV. PHƯƠNG HƯỚNG, KIẾN NGHỊ TRONG THỜI GIAN TỚI**\n"
            f"1. Tiếp tục duy trì chế độ trực, giám sát và hoàn thành các chỉ tiêu chuyên môn.\n"
            f"2. Đề xuất, kiến nghị: [...]\n\n"
            f"Trên đây là báo cáo của {station_name}, kính gửi Quý cơ quan tổng hợp, chỉ đạo./."
        )
    else:
        title = meta["default_title"]
        subtitle = prompt[:140]
        body = (
            f"{kb_block}\n\n"
            f"**1. Nội dung chính**\n{prompt}\n\n"
            f"**2. Thời gian, địa điểm và thành phần liên quan**\n"
            f"- Thời gian: [...]\n"
            f"- Địa điểm: {station_name}\n"
            f"- Thành phần: [...]\n\n"
            f"**3. Tổ chức thực hiện**\n"
            f"Đề nghị các bộ phận, cán bộ liên quan nghiêm túc phối hợp triển khai thực hiện./."
        )

    return {
        "doc_number": number,
        "title": title,
        "subtitle": subtitle,
        "recipient": target,
        "body_markdown": body,
        "recipients_footer": ["Như trên;", "Lưu: VT, TYT."],
        "verification": "yellow",
        "verification_note": (
            "Văn bản được tạo từ khung mẫu chuẩn Nghị định 30/2020/NĐ-CP kết hợp trích xuất Kho Kiến thức cục bộ. "
            "Vui lòng điền các mục [...] hoặc nhập API Key AI để hệ thống soạn thảo chi tiết tự động."
        ),
    }


async def generate_official_document(
    *,
    db: Database,
    doc_type: str,
    prompt: str,
    recipient: str = "",
    doc_number: str = "",
    extra_notes: str = "",
) -> dict[str, Any]:
    """Draft an official Vietnamese Trạm Y tế document grounded in KB + Station Profile."""
    if doc_type not in DOCUMENT_TYPES:
        doc_type = "cong_van"

    meta = DOCUMENT_TYPES[doc_type]
    profile = db.get_station_profile()
    settings = db.get_settings()
    ai = AIProvider(settings, db=db)

    # Retrieve relevant facts/regulations/numbers from KB without re-reading all files
    search_query = f"{meta['label']} {prompt} {extra_notes}".strip()
    retrieval = await hybrid_search(db=db, query=search_query, top_k=6)
    chunks = retrieval["chunks"]

    citations = [
        {
            "chunk_id": ch["id"],
            "document_name": ch["document_name"],
            "location": ch["location"],
            "section_title": ch["section_title"],
            "quote": ch["content"][:200],
        }
        for ch in chunks[:4]
    ]

    if not ai.has_api_key:
        structured = _build_template_fallback(
            doc_type=doc_type,
            prompt=prompt,
            recipient=recipient,
            doc_number=doc_number,
            profile=profile,
            chunks=chunks,
        )
    else:
        kb_text = (
            "\n\n---\n\n".join(
                f"[{ch['document_name']} | {ch['location']}]\n{ch['content']}"
                for ch in chunks
            )
            if chunks
            else "(Không có tài liệu liên quan trực tiếp trong Kho Kiến thức.)"
        )
        station_code = profile.get("station_code") or "TYT"
        suggested_num = doc_number.strip() or f"Số: .../{meta['code']}-{station_code}"

        user_prompt = (
            f"LOẠI VĂN BẢN CẦN SOẠN: {meta['label']} (Ký hiệu gợi ý: {suggested_num})\n"
            f"KÍNH GỬI (nếu người dùng đã chỉ định): {recipient or 'Tự đề xuất phù hợp'}\n"
            f"NGÀY BAN HÀNH: {_vietnamese_today_str(profile.get('locality', ''))}\n\n"
            f"HỒ SƠ TRẠM Y TẾ:\n{format_station_context(profile)}\n\n"
            f"TRI THỨC LIÊN QUAN TỪ KHO TÀI LIỆU TRẠM:\n{kb_text}\n\n"
            f"YÊU CẦU SOẠN THẢO:\n{prompt}\n"
            + (f"\nGHI CHÚ / SỐ LIỆU BỔ SUNG:\n{extra_notes}\n" if extra_notes else "")
        )
        try:
            structured = await ai.generate_json(
                system_prompt=DRAFT_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.25,
                max_tokens=4096,
                task="draft",
            )
            # Enforce yellow if there are placeholders [...] or no KB chunks
            body_text = str(structured.get("body_markdown") or "")
            if "[...]" in body_text or not chunks:
                structured["verification"] = "yellow"
            retrieval["stats"]["model_used"] = ai.last_used_model or ai.active_model_label
        except Exception as exc:
            structured = _build_template_fallback(
                doc_type=doc_type,
                prompt=prompt,
                recipient=recipient,
                doc_number=doc_number,
                profile=profile,
                chunks=chunks,
            )
            structured["verification_note"] = f"Lỗi gọi API AI ({exc}). Đã tạo bản khung chuẩn để bạn chỉnh sửa."

    structured["date_line"] = _vietnamese_today_str(profile.get("locality", ""))
    structured["parent_agency"] = profile.get("parent_agency", "TRUNG TÂM Y TẾ HUYỆN")
    structured["station_name"] = profile.get("station_name", "TRẠM Y TẾ XÃ")
    structured["head_title"] = profile.get("head_title", "TRƯỞNG TRẠM")
    structured["head_name"] = profile.get("head_name", "")
    structured["retrieval_stats"] = retrieval["stats"]

    draft = db.save_draft(
        doc_type=doc_type,
        doc_number=str(structured.get("doc_number") or f"Số: .../{meta['code']}-{profile.get('station_code', 'TYT')}"),
        title=str(structured.get("title") or meta["default_title"]),
        recipient=str(structured.get("recipient") or recipient),
        prompt=prompt,
        body_markdown=str(structured.get("body_markdown") or ""),
        structured=structured,
        verification=str(structured.get("verification") or "yellow"),
        citations=citations,
    )
    return draft


# ---------- Nghị định 30/2020/NĐ-CP DOCX Builder ----------


def _remove_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        el.set(qn("w:sz"), "0")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)


def _add_formatted_runs(paragraph, text: str, font_size: int = 13, base_bold: bool = False) -> None:
    """Render simple inline **bold** and *italic* markdown cleanly into Times New Roman runs."""
    tokens = re.split(r"(\*\*.*?\*\*|\*[^*]+\*)", text)
    for tok in tokens:
        if not tok:
            continue
        bold = base_bold
        italic = False
        content = tok
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            bold = True
            content = tok[2:-2]
        elif tok.startswith("*") and tok.endswith("*") and len(tok) > 2:
            italic = True
            content = tok[1:-1]
        run = paragraph.add_run(content)
        run.font.name = "Times New Roman"
        run.font.size = Pt(font_size)
        run.bold = bold
        run.italic = italic


def build_nd30_docx_bytes(draft: dict[str, Any], profile: dict[str, str]) -> bytes:
    """Export a saved draft to a properly formatted Nghị định 30/2020/NĐ-CP .docx file."""
    doc = DocxDocument()

    # Standard A4 + official Vietnamese margins (Left 3.0cm, Right 1.5cm, Top 2.0cm, Bottom 2.0cm)
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(3.0)
        section.right_margin = Cm(1.5)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(13)

    structured = draft.get("structured") or {}
    parent_agency = (structured.get("parent_agency") or profile.get("parent_agency") or "TRUNG TÂM Y TẾ HUYỆN").upper()
    station_name = (structured.get("station_name") or profile.get("station_name") or "TRẠM Y TẾ XÃ").upper()
    doc_number = draft.get("doc_number") or "Số: .../...-TYT"
    date_line = structured.get("date_line") or _vietnamese_today_str(profile.get("locality", ""))

    # 1. Official 2-column Header Table
    header_table = doc.add_table(rows=1, cols=2)
    header_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    header_table.autofit = False
    _remove_table_borders(header_table)

    left_cell, right_cell = header_table.rows[0].cells
    left_cell.width = Cm(7.2)
    right_cell.width = Cm(9.3)

    p_parent = left_cell.paragraphs[0]
    p_parent.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_parent.paragraph_format.space_after = Pt(1)
    r = p_parent.add_run(parent_agency)
    r.font.name = "Times New Roman"
    r.font.size = Pt(12)

    p_station = left_cell.add_paragraph()
    p_station.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_station.paragraph_format.space_after = Pt(2)
    r = p_station.add_run(station_name)
    r.font.name = "Times New Roman"
    r.font.size = Pt(12)
    r.bold = True

    p_rule_l = left_cell.add_paragraph()
    p_rule_l.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_rule_l.paragraph_format.space_after = Pt(4)
    r = p_rule_l.add_run("───────────")
    r.font.name = "Times New Roman"
    r.font.size = Pt(9)

    p_num = left_cell.add_paragraph()
    p_num.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_num.add_run(doc_number)
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)

    # Right header: Quốc hiệu & Tiêu ngữ
    p_qh = right_cell.paragraphs[0]
    p_qh.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_qh.paragraph_format.space_after = Pt(1)
    r = p_qh.add_run("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM")
    r.font.name = "Times New Roman"
    r.font.size = Pt(12)
    r.bold = True

    p_tn = right_cell.add_paragraph()
    p_tn.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_tn.paragraph_format.space_after = Pt(2)
    r = p_tn.add_run("Độc lập - Tự do - Hạnh phúc")
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)
    r.bold = True

    p_rule_r = right_cell.add_paragraph()
    p_rule_r.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_rule_r.paragraph_format.space_after = Pt(4)
    r = p_rule_r.add_run("─────────────────────")
    r.font.name = "Times New Roman"
    r.font.size = Pt(9)

    p_date = right_cell.add_paragraph()
    p_date.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_date.add_run(date_line)
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)
    r.italic = True

    # 2. Title / Trích yếu
    doc_type = draft.get("doc_type", "cong_van")
    title = (draft.get("title") or "").strip()
    subtitle = (structured.get("subtitle") or "").strip()

    if doc_type == "cong_van":
        p_vv = doc.add_paragraph()
        p_vv.paragraph_format.space_before = Pt(6)
        p_vv.paragraph_format.space_after = Pt(10)
        r = p_vv.add_run(title)
        r.font.name = "Times New Roman"
        r.font.size = Pt(12)
    else:
        p_title = doc.add_paragraph()
        p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_title.paragraph_format.space_before = Pt(14)
        p_title.paragraph_format.space_after = Pt(4)
        r = p_title.add_run(title.upper())
        r.font.name = "Times New Roman"
        r.font.size = Pt(14)
        r.bold = True
        if subtitle:
            p_sub = doc.add_paragraph()
            p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_sub.paragraph_format.space_after = Pt(10)
            r = p_sub.add_run(subtitle)
            r.font.name = "Times New Roman"
            r.font.size = Pt(13)
            r.bold = True

    # 3. Kính gửi
    recipient = (draft.get("recipient") or "").strip()
    if recipient:
        p_kg = doc.add_paragraph()
        p_kg.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_kg.paragraph_format.space_after = Pt(10)
        r1 = p_kg.add_run("Kính gửi: ")
        r1.font.name = "Times New Roman"
        r1.font.size = Pt(13)
        r1.bold = True
        r2 = p_kg.add_run(recipient)
        r2.font.name = "Times New Roman"
        r2.font.size = Pt(13)

    # 4. Body Paragraphs
    body_md = draft.get("body_markdown") or ""
    for raw_line in body_md.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Clean markdown headings (#, ##, ###) into bold official headings
        heading_m = re.match(r"^#{1,4}\s+(.+)$", line)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.15

        if heading_m:
            p.paragraph_format.space_before = Pt(6)
            _add_formatted_runs(p, heading_m.group(1).strip(), font_size=13, base_bold=True)
        elif line.startswith(("- ", "* ")):
            p.paragraph_format.first_line_indent = Cm(0.8)
            _add_formatted_runs(p, f"- {line[2:].strip()}", font_size=13)
        else:
            p.paragraph_format.first_line_indent = Cm(1.0)
            _add_formatted_runs(p, line, font_size=13)

    # 5. Footer Table: Nơi nhận (left) + Ký tên (right)
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(8)
    spacer.paragraph_format.space_after = Pt(0)

    footer_table = doc.add_table(rows=1, cols=2)
    footer_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    footer_table.autofit = False
    _remove_table_borders(footer_table)

    f_left, f_right = footer_table.rows[0].cells
    f_left.width = Cm(8.5)
    f_right.width = Cm(8.0)

    p_nn_hdr = f_left.paragraphs[0]
    p_nn_hdr.paragraph_format.space_after = Pt(2)
    r = p_nn_hdr.add_run("Nơi nhận:")
    r.font.name = "Times New Roman"
    r.font.size = Pt(12)
    r.bold = True
    r.italic = True

    recipients_footer = structured.get("recipients_footer") or ["Như trên;", "Lưu: VT, TYT."]
    if isinstance(recipients_footer, str):
        recipients_footer = [s.strip() for s in recipients_footer.splitlines() if s.strip()]
    for item in recipients_footer:
        p_item = f_left.add_paragraph()
        p_item.paragraph_format.space_after = Pt(1)
        clean_item = item.lstrip("-• ").strip()
        r = p_item.add_run(f"- {clean_item}")
        r.font.name = "Times New Roman"
        r.font.size = Pt(11)

    head_title = (structured.get("head_title") or profile.get("head_title") or "TRƯỞNG TRẠM").upper()
    head_name = structured.get("head_name") or profile.get("head_name") or ""

    p_sig_title = f_right.paragraphs[0]
    p_sig_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sig_title.paragraph_format.space_after = Pt(36)
    r = p_sig_title.add_run(head_title)
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)
    r.bold = True

    if head_name:
        p_sig_name = f_right.add_paragraph()
        p_sig_name.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p_sig_name.add_run(head_name)
        r.font.name = "Times New Roman"
        r.font.size = Pt(13)
        r.bold = True

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
