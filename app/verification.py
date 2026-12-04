"""Grounded Q&A engine with strict 2-tier verification (Green Tick 100% vs Yellow Tick)."""

from __future__ import annotations

from typing import Any

from app.ai_provider import AIProvider
from app.database import Database
from app.retrieval import hybrid_search

QA_SYSTEM_PROMPT = """Bạn là **Siêu Trợ Lý Chuyên Môn & Hành Chính cho Trạm Y Tế** tại Việt Nam.
Nhiệm vụ của bạn là trả lời câu hỏi một cách CHÍNH XÁC TUYỆT ĐỐI, minh bạch, ngắn gọn, dễ áp dụng thực tế.

QUY TẮC XÁC THỰC 2 MỨC (BẮT BUỘC TUÂN THỦ NGHIÊM NGẶT):
1. **verification = "green" (Dấu tích xanh — Chính xác 100%)** CHỈ ĐƯỢC DÙNG KHI VÀ CHỈ KHI:
   - MỌI số liệu, quy định, thời hạn, liều lượng, quy trình và kết luận trong câu trả lời đều có căn cứ TRỰC TIẾP, RÕ RÀNG trong các [Đoạn tri thức] được cung cấp bên dưới.
   - Không suy diễn, không thêm kiến thức bên ngoài tài liệu, không còn phần nào chưa chắc chắn.
   - Bắt buộc liệt kê đầy đủ `citations` với đúng `chunk_id` và `quote` nguyên văn từ đoạn tri thức.
   - `confidence_percent` từ 95 đến 100, và `missing_info` phải để chuỗi rỗng `""`.

2. **verification = "yellow" (Dấu tích vàng — Tin cậy cao nhưng cần kiểm tra thêm)** BẮT BUỘC DÙNG KHI:
   - Tài liệu trong kho chỉ trả lời được một phần, bạn phải kết hợp thêm kiến thức chuyên môn y tế/hành chính phổ quát để câu trả lời đầy đủ; HOẶC
   - Không có tài liệu trực tiếp trong kho tri thức của Trạm cho câu hỏi này; HOẶC
   - Có dữ liệu cần đối chiếu thêm với văn bản hiện hành / quy định địa phương / bác sĩ phụ trách; HOẶC
   - Bạn có bất kỳ mức độ không chắc chắn nào (< 95%).
   - Khi gắn `"yellow"`, PHẢI ghi rõ trong `verification_reason` và `missing_info` phần nào lấy từ tài liệu Trạm, phần nào là suy luận/kiến thức chung cần kiểm chứng.

KHÔNG BAO GIỜ BỊA SỐ LIỆU HOẶC BỊA SỐ HIỆU VĂN BẢN.

ĐỊNH DẠNG PHẢN HỒI BẮT BUỘC (chỉ trả về duy nhất 1 đối tượng JSON hợp lệ):
{
  "answer": "Nội dung trả lời chi tiết bằng tiếng Việt, định dạng Markdown rõ ràng (gạch đầu dòng, bảng nếu cần).",
  "verification": "green hoặc yellow",
  "confidence_percent": 100,
  "verification_reason": "Giải thích ngắn gọn 1-2 câu về căn cứ xác thực (hoặc lý do cần kiểm tra thêm).",
  "citations": [
    {
      "chunk_id": 12,
      "quote": "Trích dẫn nguyên văn ngắn (tối đa 180 ký tự) chứng minh câu trả lời"
    }
  ],
  "missing_info": "Để trống \"\" nếu green. Nếu yellow, nêu rõ thông tin chưa có trong kho tài liệu của Trạm."
}"""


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


def enforce_verification_guardrails(
    raw_result: dict[str, Any],
    retrieved_chunks: list[dict[str, Any]],
    top_score: float,
    strict_threshold: float = 0.95,
) -> dict[str, Any]:
    """
    Programmatic anti-hallucination guardrail.
    Guarantees NO false Green Tick if citations or retrieval evidence are weak/missing.
    """
    chunk_map = {int(c["id"]): c for c in retrieved_chunks}

    answer = str(raw_result.get("answer") or "").strip()
    verification = str(raw_result.get("verification") or "yellow").strip().lower()
    if verification not in ("green", "yellow"):
        verification = "yellow"

    try:
        confidence = int(float(raw_result.get("confidence_percent", 75)))
    except (TypeError, ValueError):
        confidence = 75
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
        if not retrieved_chunks:
            downgrade_reasons.append("Chưa tìm thấy tài liệu nguồn phù hợp trong Kho Kiến thức.")
        if not verified_citations:
            downgrade_reasons.append("Câu trả lời chưa có trích dẫn hợp lệ khớp với đoạn tri thức đã học.")
        if confidence < min_conf_int:
            downgrade_reasons.append(f"Mức độ chắc chắn ({confidence}%) thấp hơn ngưỡng xác thực 100%.")
        if missing_info:
            downgrade_reasons.append("Vẫn còn thông tin chưa được xác nhận đầy đủ trong tài liệu.")
        if top_score < 0.14:
            downgrade_reasons.append("Độ khớp giữa câu hỏi và tài liệu nguồn còn thấp.")

    if downgrade_reasons:
        verification = "yellow"
        confidence = min(confidence, 88)
        extra = " ".join(downgrade_reasons)
        reason = f"{reason} ({extra})".strip() if reason else extra

    if verification == "green":
        confidence = max(confidence, 98)
        if not reason:
            doc_names = ", ".join(dict.fromkeys(c["document_name"] for c in verified_citations[:3]))
            reason = f"Đã đối chiếu chính xác 100% từ tài liệu đã học: {doc_names}."
    else:
        if not reason:
            reason = "Câu trả lời có độ tin cậy cao nhưng có phần tổng hợp ngoài tài liệu gốc, vui lòng kiểm tra lại trước khi áp dụng."

    return {
        "answer": answer or "Không tạo được câu trả lời. Vui lòng thử lại.",
        "verification": verification,
        "confidence_percent": confidence,
        "verification_reason": reason,
        "missing_info": missing_info,
        "citations": verified_citations,
    }


def _offline_local_answer(
    query: str, retrieved_chunks: list[dict[str, Any]], kb_stats: dict[str, Any]
) -> dict[str, Any]:
    """Provide accurate local excerpt-based answers even before an AI API key is configured."""
    if not retrieved_chunks:
        return {
            "answer": (
                "Hiện chưa tìm thấy đoạn tri thức khớp với câu hỏi của bạn trong Kho Kiến thức cục bộ.\n\n"
                "- Hãy tải thêm tài liệu (PDF, Word, Excel, ảnh, video) vào mục **Kho Kiến thức**.\n"
                "- Để kích hoạt tổng hợp thông minh bằng AI và học ảnh/video, hãy nhập **Google Gemini API Key** "
                "(hoặc OpenAI API Key) trong mục **Hồ sơ Trạm & Cài đặt**."
            ),
            "verification": "yellow",
            "confidence_percent": 40,
            "verification_reason": "Hệ thống đang chạy chế độ tra cứu cục bộ (chưa nhập API Key AI) và chưa tìm thấy đoạn tài liệu khớp.",
            "missing_info": "Chưa có tài liệu liên quan hoặc chưa kích hoạt mô hình AI.",
            "citations": [],
        }

    top = retrieved_chunks[:3]
    lines = [
        "Dưới đây là các đoạn **nguyên văn** được trích xuất trực tiếp từ Kho Kiến thức đã học (chế độ tra cứu nhanh cục bộ, không cần đọc lại toàn bộ tệp gốc):\n"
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

    lines.append(
        "\n*Mẹo: Nhập **Google Gemini API Key** trong mục **Hồ sơ Trạm & Cài đặt** để Siêu Trợ Lý tổng hợp câu trả lời súc tích, suy luận và soạn công văn tự động.*"
    )

    # Exact verbatim excerpt with strong relevance earns green; partial match earns yellow
    is_strong = top[0]["relevance"] >= 0.42
    return {
        "answer": "\n".join(lines),
        "verification": "green" if is_strong else "yellow",
        "confidence_percent": 100 if is_strong else 78,
        "verification_reason": (
            f"Trích nguyên văn 100% từ tài liệu đã học ({top[0]['document_name']})."
            if is_strong
            else "Đã tìm thấy đoạn tài liệu liên quan gần nhất ở chế độ cục bộ; cần kiểm tra thêm hoặc nhập API Key AI để phân tích sâu hơn."
        ),
        "missing_info": "" if is_strong else "Chưa bật AI tổng hợp để đối chiếu chi tiết toàn câu hỏi.",
        "citations": citations,
    }


async def answer_question(
    *,
    db: Database,
    question: str,
    conversation_id: int | None = None,
    category_filter: str | None = None,
) -> dict[str, Any]:
    """Run full Zero-Re-Read Hybrid RAG + Verified Q&A and persist conversation turn."""
    if conversation_id is None:
        conv = db.create_conversation(question[:80])
        conversation_id = int(conv["id"])

    # Fetch short recent history BEFORE adding current message
    existing_msgs = db.get_messages(conversation_id)
    history = [
        {"role": m["role"], "content": m["content"][:600]}
        for m in existing_msgs[-4:]
    ]

    user_msg = db.add_message(conversation_id=conversation_id, role="user", content=question)

    # Step 1: Fast Hybrid Retrieval (ZERO re-reading of original files!)
    retrieval = await hybrid_search(
        db=db,
        query=question,
        category_filter=category_filter,
    )
    chunks = retrieval["chunks"]
    stats = retrieval["stats"]

    settings = db.get_settings()
    profile = db.get_station_profile()
    ai = AIProvider(settings, db=db)

    # Check KB-versioned Q&A cache for repeated standalone questions (0ms, 0 API calls!)
    import hashlib
    from app.config import strip_vietnamese_accents

    cache_enabled = str(settings.get("enable_qa_cache", "true")).lower() == "true"
    cat_key = category_filter or "all"
    norm_q = strip_vietnamese_accents(question)
    cache_key = hashlib.sha256(f"{cat_key}|{ai.provider}|{ai.has_api_key}|{norm_q}".encode("utf-8")).hexdigest()
    kb_signature = db.get_kb_signature()

    cached_verified = None
    if cache_enabled and not history:
        cached_verified = db.get_cached_qa(cache_key, kb_signature)

    # Step 2: Generate verified answer
    if cached_verified is not None:
        verified = cached_verified
        stats["cache_hit"] = True
        stats["model_used"] = "Bộ nhớ đệm (0 lượt API)"
    elif not ai.has_api_key:
        verified = _offline_local_answer(question, chunks, stats)
        stats["cache_hit"] = False
        stats["model_used"] = "Tra cứu cục bộ"
    else:
        if chunks:
            context_blocks = []
            for ch in chunks:
                context_blocks.append(
                    f"[chunk_id={ch['id']} | Tài liệu: {ch['document_name']} | Vị trí: {ch['location']} | Mục: {ch['section_title']}]\n"
                    f"{ch['content']}"
                )
            context_text = "\n\n---\n\n".join(context_blocks)
        else:
            context_text = "(Kho Kiến thức của Trạm hiện chưa có đoạn tài liệu nào khớp trực tiếp với câu hỏi này.)"

        user_prompt = (
            f"THÔNG TIN TRẠM Y TẾ:\n{format_station_context(profile)}\n\n"
            f"CÁC ĐOẠN TRI THỨC ĐÃ TRA CỨU TỪ KHO KIẾN THỨC (CHỈ DÙNG ĐỂ ĐỐI CHIẾU XÁC THỰC):\n"
            f"{context_text}\n\n"
            f"CÂU HỎI CỦA CÁN BỘ Y TẾ:\n{question}\n\n"
            "Hãy trả lời chính xác, rõ ràng bằng tiếng Việt và trả về đúng định dạng JSON."
        )

        try:
            raw_ai = await ai.generate_json(
                system_prompt=QA_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                history=history,
                temperature=0.05,
                max_tokens=3072,
                task="qa",
            )
            strict_threshold = float(settings.get("strict_green_threshold", "0.95") or 0.95)
            verified = enforce_verification_guardrails(
                raw_ai, chunks, stats["top_score"], strict_threshold=strict_threshold
            )
            stats["cache_hit"] = False
            stats["model_used"] = ai.last_used_model or ai.active_model_label
            if ai.last_fallback_events:
                stats["fallback_events"] = ai.last_fallback_events
            if cache_enabled and not history:
                db.set_cached_qa(
                    cache_key=cache_key,
                    question=question,
                    category_filter=cat_key,
                    kb_signature=kb_signature,
                    response=verified,
                )
        except Exception as exc:
            # Graceful fallback to local excerpts if remote API fails transiently
            verified = _offline_local_answer(question, chunks, stats)
            verified["verification"] = "yellow"
            verified["verification_reason"] = f"Không gọi được API AI ({exc}). Đang hiển thị kết quả tra cứu trực tiếp từ Kho Kiến thức cục bộ."
            stats["cache_hit"] = False
            stats["model_used"] = "Tra cứu cục bộ (dự phòng)"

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
