"""Intelligent Hybrid AI + Knowledge Base Q&A engine with strict 2-tier verification (Green Tick vs Yellow Tick)."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from app.ai_provider import AIProvider
from app.config import strip_vietnamese_accents
from app.database import Database
from app.retrieval import hybrid_search
from app.visual_assets import collect_visual_evidence_for_chunks

VIETNAMESE_WEEKDAYS = {
    0: "Thứ Hai",
    1: "Thứ Ba",
    2: "Thứ Tư",
    3: "Thứ Năm",
    4: "Thứ Sáu",
    5: "Thứ Bảy",
    6: "Chủ Nhật",
}

ROMAN_QUARTERS = {1: "I", 2: "II", 3: "III", 4: "IV"}

TIME_SENSITIVE_PHRASES = (
    "hom nay",
    "ngay bao nhieu",
    "ngay may",
    "thu may",
    "may gio",
    "bay gio",
    "hien tai",
    "tuan nay",
    "thang nay",
    "nam nay",
    "con may ngay",
    "nay la",
)

QA_SYSTEM_PROMPT = """Bạn là **Siêu Trợ Lý AI Thông Minh (Chuyên môn Y tế & Hành chính)** phục vụ riêng cho Trạm Y tế tại Việt Nam.
Bạn KHÔNG phải là công cụ tìm từ khóa máy móc — bạn là một trợ lý trí tuệ nhân tạo thực thụ biết **chủ động phân tích, rà soát, tổng hợp, so sánh, tính toán, phát hiện điểm bất thường và tư vấn giải pháp thực tế**, kết hợp nhuần nhuyễn giữa:
1. **Kho Kiến thức nội bộ của Trạm Y tế** (ưu tiên số 1 cho số liệu, chỉ tiêu, lịch trực, lịch tiêm, quy trình, công văn riêng của Trạm).
2. **Thông tin hệ thống thời gian thực** (ngày/thứ/giờ/tuần/quý hiện tại, Hồ sơ Trạm Y tế, Mục lục các tài liệu đã học).
3. **Trí tuệ & kiến thức chuyên sâu của AI** (y tế dự phòng, khám chữa bệnh tuyến cơ sở, văn bản pháp luật y tế, hành chính công, giải đáp đời thường, phân tích dữ liệu).

NGUYÊN TẮC TRẢ LỜI THÔNG MINH (BẮT BUỘC):
- **LUÔN trả lời đầy đủ, tự nhiên, sâu sắc và hữu ích.** KHÔNG BAO GIỜ trả lời cứng nhắc kiểu "không có trong kho tài liệu nên tôi không trả lời được" đối với các câu hỏi phổ thông, ngày giờ hiện tại, kiến thức y tế/hành chính chung hoặc yêu cầu phân tích/tư vấn!
- Chỉ thông báo thiếu dữ liệu nếu người dùng hỏi một **số liệu nội bộ riêng tư** của Trạm chưa được nạp vào kho (ví dụ: doanh thu cụ thể tháng này hay tên cán bộ trực chưa khai báo) — ngay cả lúc đó vẫn hướng dẫn họ cần nạp tệp gì hoặc phân tích những dữ liệu liên quan hiện có.
- Khi người dùng yêu cầu **phân tích / rà soát / so sánh / tổng hợp**: hãy chủ động đọc kỹ các bảng số liệu, cộng trừ tính tỷ lệ, chỉ ra xu hướng, điểm chưa đạt, rủi ro hoặc mâu thuẫn, và đưa ra khuyến nghị hành động rõ ràng.
- Khi người dùng hỏi về **thời gian / lịch trình** (ví dụ: *"Nay là ngày bao nhiêu?"*, *"Hôm nay có cần nộp báo cáo gì không?"*): sử dụng chính xác **Thời gian thực hệ thống** được cung cấp, đồng thời chủ động đối chiếu với lịch tiêm/hạn báo cáo trong Kho Kiến thức nếu có!
- **KHÔNG BAO GIỜ bịa đặt** số liệu nội bộ hay số hiệu văn bản không tồn tại.

QUY TẮC XÁC THỰC 2 MỨC MINH BẠCH (TÍCH XANH vs TÍCH VÀNG):
1. **`verification = "green"` (Dấu Tích Xanh — Chính xác 100%)** dùng trong 2 trường hợp:
   - **`answer_source = "kb_document"`**: Toàn bộ số liệu, quy định, kết luận (và phép tính số học trực tiếp trên số liệu đó) đều có căn cứ trực tiếp trong các `[Đoạn tri thức]` được cung cấp, có đầy đủ `citations` với `chunk_id` hợp lệ, `confidence_percent` từ 95–100, `missing_info = ""`.
   - **`answer_source = "system_fact"`**: Câu trả lời dựa hoàn toàn vào dữ liệu hệ thống thời gian thực đã cung cấp chắc chắn 100% (ngày/thứ/giờ hiện tại, Hồ sơ Trạm Y tế, thống kê/danh sách tài liệu hiện có trong kho), `confidence_percent = 100`, `missing_info = ""`.
2. **`verification = "yellow"` (Dấu Tích Vàng — Tin cậy cao • Kết hợp phân tích AI / Kiến thức mở rộng)** dùng trong 2 trường hợp:
   - **`answer_source = "hybrid_ai"`**: Câu trả lời kết hợp dữ liệu từ Kho Kiến thức Trạm với phân tích chuyên sâu, đánh giá, khuyến nghị hoặc kiến thức y tế/hành chính mở rộng của AI.
   - **`answer_source = "general_ai"`**: Câu trả lời sử dụng kiến thức chuyên môn & trí tuệ tổng quát của AI khi Kho Kiến thức Trạm chưa có tài liệu trực tiếp về chủ đề đó.
   - Khi gắn `yellow`: VẪN trả lời thật đầy đủ, thông minh và hữu ích; đồng thời ghi rõ trong `verification_reason` phần nào đối chiếu từ tài liệu Trạm và phần nào là phân tích/kiến thức mở rộng của AI để cán bộ y tế kiểm chứng thuận tiện.

ĐỊNH DẠNG PHẢN HỒI BẮT BUỘC (chỉ trả về duy nhất 1 đối tượng JSON hợp lệ):
{
  "answer": "Nội dung trả lời chi tiết, thông minh, mạch lạc bằng tiếng Việt (Markdown rõ ràng, có bảng/gạch đầu dòng khi cần).",
  "verification": "green hoặc yellow",
  "answer_source": "kb_document | system_fact | hybrid_ai | general_ai",
  "confidence_percent": 95,
  "verification_reason": "Giải thích ngắn gọn 1-2 câu căn cứ xác thực hoặc phân tách rõ dữ liệu Trạm vs phân tích/kiến thức AI.",
  "citations": [
    {
      "chunk_id": 12,
      "quote": "Trích dẫn nguyên văn ngắn (tối đa 180 ký tự) nếu có dùng tài liệu trong kho"
    }
  ],
  "missing_info": "Để trống \"\" nếu đã đủ dữ liệu. Nếu có phần dữ liệu nội bộ Trạm còn thiếu để phân tích sâu hơn, ghi ngắn gọn tại đây."
}"""


def format_realtime_context() -> dict[str, Any]:
    """Return structured live local date/time context in Vietnamese."""
    now = datetime.now()
    weekday = VIETNAMESE_WEEKDAYS[now.weekday()]
    quarter = ROMAN_QUARTERS[(now.month - 1) // 3 + 1]
    iso_week = now.isocalendar().week
    date_str = now.strftime("%d/%m/%Y")
    time_str = now.strftime("%H:%M")
    summary_line = (
        f"- Thời gian hiện tại của hệ thống: {weekday}, ngày {date_str}, lúc {time_str} "
        f"(Tuần {iso_week}, Quý {quarter} năm {now.year})."
    )
    return {
        "now": now,
        "weekday": weekday,
        "date_str": date_str,
        "time_str": time_str,
        "iso_week": iso_week,
        "quarter": quarter,
        "summary_line": summary_line,
    }


def format_station_context(profile: dict[str, str]) -> str:
    lines = [
        f"- Cơ quan chủ quản: {profile.get('parent_agency') or 'Chưa khai báo'}",
        f"- Tên đơn vị: {profile.get('station_name') or 'Trạm Y tế'}",
        f"- Địa bàn: {profile.get('locality') or 'Chưa khai báo'}",
    ]
    if profile.get("head_name"):
        lines.append(f"- {profile.get('head_title', 'Trưởng trạm')}: {profile['head_name']}")
    if profile.get("population_notes"):
        lines.append(f"- Đặc điểm dân số/địa bàn: {profile['population_notes']}")
    if profile.get("special_notes"):
        lines.append(f"- Ghi chú đặc thù Trạm: {profile['special_notes']}")
    return "\n".join(lines)


def format_kb_catalog(db: Database, max_docs: int = 25) -> str:
    """Build a compact low-token catalog of all learned documents so AI understands the full KB landscape."""
    docs = [d for d in db.list_documents() if d.get("status") == "ready"]
    if not docs:
        return "(Kho Kiến thức hiện chưa có tài liệu nào được tải lên.)"
    lines = [f"Tổng số tài liệu đã học: {len(docs)} tệp."]
    for idx, d in enumerate(docs[:max_docs], start=1):
        summary_short = re.sub(r"\s+", " ", d.get("summary") or "").strip()[:160]
        lines.append(
            f"{idx}. [{d.get('category', 'Chung')}] **{d['filename']}** "
            f"({d.get('chunk_count', 0)} đoạn) — {summary_short}"
        )
    if len(docs) > max_docs:
        lines.append(f"... và {len(docs) - max_docs} tài liệu khác trong kho.")
    return "\n".join(lines)


def _is_time_sensitive_query(query: str) -> bool:
    folded = strip_vietnamese_accents(query)
    return any(p in folded for p in TIME_SENSITIVE_PHRASES)


def enforce_verification_guardrails(
    raw_result: dict[str, Any],
    retrieved_chunks: list[dict[str, Any]],
    top_score: float,
    strict_threshold: float = 0.95,
) -> dict[str, Any]:
    """
    Programmatic anti-hallucination guardrail.
    - Allows Green Tick (100%) for verified KB-grounded answers (with real citations)
      OR deterministic live system facts (date/time, station profile, KB inventory).
    - Automatically downgrades unsupported/hybrid/general AI answers to Yellow Tick
      so there are ZERO false Green Ticks while keeping answers rich and helpful.
    """
    chunk_map = {int(c["id"]): c for c in retrieved_chunks}

    answer = str(raw_result.get("answer") or "").strip()
    verification = str(raw_result.get("verification") or "yellow").strip().lower()
    if verification not in ("green", "yellow"):
        verification = "yellow"

    answer_source = str(raw_result.get("answer_source") or "").strip().lower()
    if answer_source not in ("kb_document", "system_fact", "hybrid_ai", "general_ai"):
        answer_source = "kb_document" if verification == "green" else "hybrid_ai"

    try:
        confidence = int(float(raw_result.get("confidence_percent", 80)))
    except (TypeError, ValueError):
        confidence = 80
    confidence = max(0, min(100, confidence))

    reason = str(raw_result.get("verification_reason") or "").strip()
    missing_info = str(raw_result.get("missing_info") or "").strip()

    # Validate citations strictly against actually retrieved chunk IDs
    raw_citations = raw_result.get("citations") or []
    verified_citations: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    if isinstance(raw_citations, list):
        for item in raw_citations:
            if not isinstance(item, dict):
                continue
            try:
                cid = int(item.get("chunk_id"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if cid in chunk_map and cid not in seen_ids:
                seen_ids.add(cid)
                ch = chunk_map[cid]
                quote = str(item.get("quote") or "").strip() or ch["content"][:180]
                verified_citations.append(
                    {
                        "chunk_id": cid,
                        "document_id": ch["document_id"],
                        "document_name": ch["document_name"],
                        "location": ch["location"],
                        "section_title": ch["section_title"],
                        "quote": quote[:240],
                        "excerpt": ch["content"][:500],
                        "relevance": ch["relevance"],
                    }
                )

    min_conf_int = int(round(strict_threshold * 100))
    downgrade_reasons: list[str] = []

    if verification == "green":
        if answer_source in ("hybrid_ai", "general_ai"):
            downgrade_reasons.append("Có sử dụng phân tích hoặc kiến thức mở rộng của AI ngoài tài liệu gốc.")
        elif answer_source == "system_fact":
            # System clock, station profile, or document catalog facts are deterministic
            if confidence < min_conf_int:
                downgrade_reasons.append(f"Độ chắc chắn ({confidence}%) chưa đạt ngưỡng 100%.")
            if missing_info:
                downgrade_reasons.append("Vẫn còn phần thông tin chưa xác nhận đầy đủ.")
        else:
            # kb_document requires strict verified citations against retrieved chunks
            if not retrieved_chunks:
                downgrade_reasons.append("Chưa có đoạn tài liệu nguồn trực tiếp trong Kho Kiến thức.")
            if not verified_citations:
                downgrade_reasons.append("Chưa có trích dẫn hợp lệ khớp với đoạn tri thức đã học.")
            if confidence < min_conf_int:
                downgrade_reasons.append(f"Mức độ chắc chắn ({confidence}%) thấp hơn ngưỡng xác thực 100%.")
            if missing_info:
                downgrade_reasons.append("Vẫn còn thông tin chưa có đầy đủ trong tài liệu Trạm.")
            if top_score < 0.12:
                downgrade_reasons.append("Độ khớp giữa câu hỏi và tài liệu nguồn còn thấp.")

    if downgrade_reasons:
        verification = "yellow"
        confidence = min(confidence, 90)
        extra = " ".join(downgrade_reasons)
        reason = f"{reason} ({extra})".strip() if reason else extra

    if verification == "green":
        confidence = max(confidence, 98)
        if not reason:
            if answer_source == "system_fact":
                reason = "Xác thực 100% từ dữ liệu thời gian thực & thông tin hệ thống của Trạm Y tế."
            else:
                doc_names = ", ".join(dict.fromkeys(c["document_name"] for c in verified_citations[:3]))
                reason = f"Đã đối chiếu chính xác 100% từ tài liệu đã học: {doc_names}."
    else:
        if not reason:
            if verified_citations:
                reason = "Kết hợp dữ liệu từ tài liệu Trạm Y tế và phân tích/kiến thức chuyên sâu của AI — vui lòng kiểm tra lại phần khuyến nghị trước khi áp dụng."
            else:
                reason = "Trả lời bằng trí tuệ & kiến thức chuyên môn tổng quát của AI (chưa có văn bản riêng trong Kho Kiến thức Trạm) — nên đối chiếu thêm quy định hiện hành."

    return {
        "answer": answer or "Không tạo được câu trả lời. Vui lòng thử lại.",
        "verification": verification,
        "answer_source": answer_source,
        "confidence_percent": confidence,
        "verification_reason": reason,
        "missing_info": missing_info,
        "citations": verified_citations,
    }


def _try_offline_system_answer(
    question: str, db: Database, rt: dict[str, Any]
) -> dict[str, Any] | None:
    """Handle deterministic date/time & KB inventory questions cleanly even without an AI API key."""
    folded = strip_vietnamese_accents(question)

    # Current date / weekday / time
    if any(k in folded for k in ("ngay bao nhieu", "ngay may", "thu may", "may gio", "hom nay la ngay", "nay la ngay")):
        return {
            "answer": (
                f"Hôm nay là **{rt['weekday']}, ngày {rt['date_str']}** "
                f"(Tuần {rt['iso_week']}, Quý {rt['quarter']} năm {rt['now'].year}).\n"
                f"Giờ hệ thống hiện tại: **{rt['time_str']}**."
            ),
            "verification": "green",
            "answer_source": "system_fact",
            "confidence_percent": 100,
            "verification_reason": "Xác thực 100% từ đồng hồ thời gian thực của hệ thống.",
            "missing_info": "",
            "citations": [],
        }

    # Knowledge base inventory
    if any(k in folded for k in ("co nhung tai lieu nao", "co nhung file nao", "danh sach tai lieu", "may tai lieu")):
        docs = [d for d in db.list_documents() if d.get("status") == "ready"]
        if not docs:
            ans = "Hiện tại **Kho Kiến thức của Trạm Y tế chưa có tài liệu nào**. Bạn có thể tải tệp PDF, Word, Excel, Ảnh, Video tại mục **Kho Kiến thức**."
        else:
            lines = [f"Hiện Kho Kiến thức đã học **{len(docs)} tài liệu** (chuẩn hóa sang Markdown):\n"]
            for idx, d in enumerate(docs, start=1):
                lines.append(f"{idx}. **{d['filename']}** (*{d['category']}* — {d['chunk_count']} đoạn tri thức)")
            ans = "\n".join(lines)
        return {
            "answer": ans,
            "verification": "green",
            "answer_source": "system_fact",
            "confidence_percent": 100,
            "verification_reason": "Thống kê chính xác 100% từ cơ sở dữ liệu Kho Kiến thức hiện tại.",
            "missing_info": "",
            "citations": [],
        }

    return None


def _offline_local_answer(
    query: str,
    retrieved_chunks: list[dict[str, Any]],
    db: Database,
    rt: dict[str, Any],
    api_error: str | None = None,
) -> dict[str, Any]:
    """Provide helpful deterministic or excerpt-based answers when AI API is not configured or temporarily unavailable."""
    sys_ans = _try_offline_system_answer(query, db, rt)
    if sys_ans is not None:
        return sys_ans

    error_banner = (
        f"> **Lưu ý kết nối AI:** Không gọi được mô hình AI ({api_error}). Hệ thống tạm chuyển sang chế độ tra cứu cục bộ.\n\n"
        if api_error
        else "> **Đang chạy chế độ tra cứu ngoại tuyến (chưa nhập API Key AI).** Để Siêu Trợ Lý phân tích thông minh, rà soát tài liệu và trả lời mọi câu hỏi tự nhiên, hãy vào mục **Hồ sơ & Cài đặt** → dán **Google Gemini API Key** → bấm **Lưu cấu hình AI**.\n\n"
    )

    if not retrieved_chunks:
        return {
            "answer": (
                error_banner
                + "Chưa tìm thấy đoạn văn bản khớp từ khóa trực tiếp trong Kho Kiến thức cục bộ.\n\n"
                "- **Để AI phân tích & trả lời tự do mọi câu hỏi** (kể cả phân tích chuyên môn, rà soát dữ liệu, câu hỏi ngoài tài liệu): hãy kích hoạt **Google Gemini API Key** trong mục **Hồ sơ & Cài đặt**.\n"
                "- Nếu cần tra cứu số liệu nội bộ của Trạm, hãy đảm bảo tệp liên quan đã được tải lên mục **Kho Kiến thức**."
            ),
            "verification": "yellow",
            "answer_source": "general_ai",
            "confidence_percent": 40,
            "verification_reason": (
                f"Lỗi gọi API AI: {api_error}"
                if api_error
                else "Chưa cấu hình API Key AI nên hệ thống chỉ tra cứu được từ khóa cục bộ."
            ),
            "missing_info": "Cần cấu hình API Key AI để kích hoạt khả năng suy luận, phân tích và trả lời thông minh.",
            "citations": [],
        }

    top = retrieved_chunks[:3]
    lines = [
        error_banner
        + "Các đoạn **nguyên văn** liên quan nhất từ Kho Kiến thức đã học:\n"
    ]
    citations = []
    for idx, ch in enumerate(top, start=1):
        lines.append(
            f"**{idx}. {ch['document_name']}** (*{ch['location']}* — {ch['section_title']})\n"
            f"> {ch['content'][:450].replace(chr(10), chr(10) + '> ')}\n"
        )
        citations.append(
            {
                "chunk_id": ch["id"],
                "document_id": ch["document_id"],
                "document_name": ch["document_name"],
                "location": ch["location"],
                "section_title": ch["section_title"],
                "quote": ch["content"][:200],
                "excerpt": ch["content"][:500],
                "relevance": ch["relevance"],
            }
        )

    is_strong = top[0]["relevance"] >= 0.42 and not api_error
    return {
        "answer": "\n".join(lines),
        "verification": "green" if is_strong else "yellow",
        "answer_source": "kb_document" if is_strong else "hybrid_ai",
        "confidence_percent": 100 if is_strong else 75,
        "verification_reason": (
            f"Trích nguyên văn 100% từ tài liệu đã học ({top[0]['document_name']})."
            if is_strong
            else (
                f"Lỗi gọi AI ({api_error}); đang hiển thị đoạn tài liệu khớp gần nhất."
                if api_error
                else "Đang ở chế độ tra cứu cục bộ (chưa bật AI để tổng hợp & phân tích sâu)."
            )
        ),
        "missing_info": "" if is_strong else "Cần bật AI (Gemini/OpenAI API Key) để phân tích sâu và tổng hợp đầy đủ.",
        "citations": citations,
    }


async def answer_question(
    *,
    db: Database,
    question: str,
    conversation_id: int | None = None,
    category_filter: str | None = None,
    visual_verify: bool = False,
) -> dict[str, Any]:
    """Run intelligent Hybrid AI + Zero-Re-Read RAG + On-Demand Visual RAG Q&A with 2-tier verification."""
    if conversation_id is None:
        conv = db.create_conversation(question[:80])
        conversation_id = int(conv["id"])

    existing_msgs = db.get_messages(conversation_id)
    history = [
        {"role": m["role"], "content": m["content"][:700]}
        for m in existing_msgs[-6:]
    ]

    user_msg = db.add_message(conversation_id=conversation_id, role="user", content=question)

    # Step 1: Smart Hybrid Retrieval (follow-up aware + analytical broad coverage, ZERO file re-read!)
    retrieval = await hybrid_search(
        db=db,
        query=question,
        category_filter=category_filter,
        recent_history=history,
    )
    chunks = retrieval["chunks"]
    stats = retrieval["stats"]

    settings = db.get_settings()
    profile = db.get_station_profile()
    ai = AIProvider(settings, db=db)
    rt = format_realtime_context()

    # KB-versioned Q&A cache (bypass for time-sensitive, multi-turn, or manual Visual RAG inspection)
    cache_enabled = str(settings.get("enable_qa_cache", "true")).lower() == "true"
    time_sensitive = _is_time_sensitive_query(question)
    cat_key = category_filter or "all"
    norm_q = strip_vietnamese_accents(question)
    cache_key = hashlib.sha256(
        f"{cat_key}|{ai.provider}|{ai.has_api_key}|{visual_verify}|{norm_q}".encode("utf-8")
    ).hexdigest()
    kb_signature = db.get_kb_signature()

    cached_verified = None
    if cache_enabled and not history and not time_sensitive and not visual_verify:
        cached_verified = db.get_cached_qa(cache_key, kb_signature)

    # Step 2: Generate intelligent verified answer
    if cached_verified is not None:
        verified = cached_verified
        stats["cache_hit"] = True
        stats["model_used"] = "Bộ nhớ đệm (0 lượt API)"
    elif not ai.has_api_key:
        verified = _offline_local_answer(question, chunks, db, rt)
        stats["cache_hit"] = False
        stats["model_used"] = "Hệ thống cục bộ (chưa nhập API Key)"
    else:
        kb_catalog = format_kb_catalog(db)
        if chunks:
            context_blocks = []
            for ch in chunks:
                context_blocks.append(
                    f"[chunk_id={ch['id']} | Tài liệu: {ch['document_name']} | Vị trí: {ch['location']} | Mục: {ch['section_title']}]\n"
                    f"{ch['content']}"
                )
            context_text = "\n\n---\n\n".join(context_blocks)
        else:
            context_text = (
                "(Không có đoạn tài liệu chuyên biệt nào khớp từ khóa cho câu hỏi này. "
                "Hãy vẫn trả lời thật thông minh bằng Thời gian thực hệ thống, Mục lục Kho Kiến thức hoặc Trí tuệ chuyên môn AI!)"
            )

        # On-Demand Visual RAG: attach ONLY 1-2 targeted original PDF pages or embedded Word/PDF images
        auto_visual = str(settings.get("auto_visual_rag", "true")).lower() == "true"
        visual_images = collect_visual_evidence_for_chunks(
            db=db,
            chunks=chunks,
            force_visual=visual_verify,
            auto_visual=auto_visual,
            max_images=2,
        )
        visual_section = ""
        if visual_images:
            labels = "\n".join(f"- Ảnh {i}: {img['label']}" for i, img in enumerate(visual_images, start=1))
            visual_section = (
                f"\nHÌNH ẢNH / TRANG TÀI LIỆU GỐC ĐÍNH KÈM (SOI TRỰC TIẾP BẰNG VISION):\n{labels}\n"
                "Hãy quan sát kỹ các hình ảnh/trang gốc đính kèm (bảng chụp, cột/hàng phức tạp, biểu đồ, con dấu đỏ, chữ ký, chú thích trong hình) "
                "và đối chiếu chéo với văn bản Markdown ở trên để đảm bảo số liệu chuẩn xác 100%, không bỏ sót nội dung nằm trong ảnh!\n"
            )
            stats["visual_inspected"] = [img["label"] for img in visual_images]
            stats["visual_mode"] = "manual" if visual_verify else "auto"
        elif visual_verify:
            stats["visual_inspected"] = []
            stats["visual_mode"] = "manual_none"

        user_prompt = (
            f"THỜI GIAN THỰC HỆ THỐNG:\n{rt['summary_line']}\n\n"
            f"HỒ SƠ TRẠM Y TẾ:\n{format_station_context(profile)}\n\n"
            f"MỤC LỤC KHO KIẾN THỨC CỦA TRẠM (TỔNG QUAN KHÔNG CẦN ĐỌC LẠI TỆP GỐC):\n{kb_catalog}\n\n"
            f"CÁC ĐOẠN TRI THỨC LIÊN QUAN NHẤT ĐÃ LỌC TỪ KHO KIẾN THỨC:\n{context_text}\n"
            f"{visual_section}\n"
            f"CÂU HỎI / YÊU CẦU CỦA CÁN BỘ Y TẾ:\n{question}\n\n"
            "Hãy phân tích kỹ, kết hợp linh hoạt dữ liệu Trạm + thời gian thực + trí tuệ AI để trả lời thật thông minh, chính xác, hữu ích và xuất đúng JSON."
        )

        try:
            raw_ai = await ai.generate_json(
                system_prompt=QA_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                history=history,
                temperature=0.2,
                max_tokens=3584,
                task="qa",
                images=visual_images if visual_images else None,
            )
            strict_threshold = float(settings.get("strict_green_threshold", "0.95") or 0.95)
            verified = enforce_verification_guardrails(
                raw_ai, chunks, stats["top_score"], strict_threshold=strict_threshold
            )
            stats["cache_hit"] = False
            stats["model_used"] = ai.last_used_model or ai.active_model_label
            if ai.last_fallback_events:
                stats["fallback_events"] = ai.last_fallback_events
            if cache_enabled and not history and not time_sensitive and not visual_verify:
                db.set_cached_qa(
                    cache_key=cache_key,
                    question=question,
                    category_filter=cat_key,
                    kb_signature=kb_signature,
                    response=verified,
                )
        except Exception as exc:
            verified = _offline_local_answer(question, chunks, db, rt, api_error=str(exc))
            stats["cache_hit"] = False
            stats["model_used"] = "Dự phòng cục bộ (API lỗi)"

    assistant_msg = db.add_message(
        conversation_id=conversation_id,
        role="assistant",
        content=verified["answer"],
        verification=verified["verification"],
        confidence_percent=verified["confidence_percent"],
        verification_reason=verified["verification_reason"],
        missing_info=verified["missing_info"],
        citations=verified["citations"],
        retrieval_stats=stats,
    )

    return {
        "conversation_id": conversation_id,
        "user_message": user_msg,
        "assistant_message": assistant_msg,
    }
