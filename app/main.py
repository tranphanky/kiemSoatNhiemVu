"""FastAPI web server for Siêu Trợ Lý Trạm Y Tế."""

from __future__ import annotations

import asyncio
import io
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ai_provider import AIProvider
from app.config import ALL_SUPPORTED_EXTS, ASSETS_DIR, DOCUMENT_TYPES, STATIC_DIR
from app.database import Database
from app.document_studio import build_nd30_docx_bytes, generate_official_document
from app.ingestion import ingest_uploaded_file, update_document_markdown_and_reindex
from app.markdown_converter import is_marker_available
from app.retrieval import hybrid_search
from app.sample_data import load_sample_knowledge
from app.verification import answer_question

db = Database()

app = FastAPI(
    title="Siêu Trợ Lý Trạm Y Tế",
    description="Hệ thống tri thức chuyên môn, hỏi đáp xác thực 2 mức (Tích xanh / Tích vàng) và soạn thảo văn bản chuẩn Nghị định 30/2020/NĐ-CP.",
    version="1.0.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Request Models ----------


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    conversation_id: int | None = None
    category_filter: str | None = None
    visual_verify: bool = False


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(default=6, ge=1, le=12)
    category_filter: str | None = None


class DraftGenerateRequest(BaseModel):
    doc_type: str = Field(default="cong_van")
    prompt: str = Field(..., min_length=3, max_length=4000)
    recipient: str = ""
    doc_number: str = ""
    extra_notes: str = ""


class DraftUpdateRequest(BaseModel):
    doc_number: str | None = None
    title: str | None = None
    recipient: str | None = None
    body_markdown: str | None = None
    structured: dict[str, Any] | None = None


class MarkdownUpdateRequest(BaseModel):
    markdown: str = Field(..., min_length=1)


class SettingsUpdateRequest(BaseModel):
    provider: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    gemini_embedding_model: str | None = None
    gemini_auto_route: str | None = None
    gemini_qa_chain: str | None = None
    gemini_draft_chain: str | None = None
    gemini_media_chain: str | None = None
    gemini_summary_chain: str | None = None
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    openai_embedding_model: str | None = None
    embedding_mode: str | None = None
    ingestion_ai_summary: str | None = None
    extract_embedded_images: str | None = None
    auto_visual_rag: str | None = None
    converter_engine: str | None = None
    marker_mode: str | None = None
    marker_use_llm: str | None = None
    marker_force_ocr: str | None = None
    top_k_chunks: str | None = None
    chunk_size: str | None = None
    chunk_overlap: str | None = None
    strict_green_threshold: str | None = None
    enable_qa_cache: str | None = None


class StationProfileUpdateRequest(BaseModel):
    parent_agency: str | None = None
    station_name: str | None = None
    station_code: str | None = None
    locality: str | None = None
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    head_title: str | None = None
    head_name: str | None = None
    population_notes: str | None = None
    special_notes: str | None = None


def _public_settings(settings: dict[str, str]) -> dict[str, Any]:
    """Return settings to UI with masked preview for API keys while preserving status flags."""
    ai = AIProvider(settings)
    masked = dict(settings)
    for key_field in ("gemini_api_key", "openai_api_key"):
        val = settings.get(key_field, "")
        masked[f"{key_field}_configured"] = bool(val.strip())
        if len(val) > 10:
            masked[f"{key_field}_masked"] = f"{val[:5]}••••••{val[-4:]}"
        elif val:
            masked[f"{key_field}_masked"] = "••••••"
        else:
            masked[f"{key_field}_masked"] = ""
        # Do not send raw secret back on GET; user writes new value only when changing
        masked[key_field] = ""
    masked["ai_ready"] = ai.has_api_key
    masked["active_model_label"] = ai.active_model_label
    return masked


# ---------- Root SPA & Health ----------


@app.get("/", include_in_schema=False)
async def serve_spa():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy giao diện static/index.html")
    return FileResponse(index_file)


@app.get("/api/health")
async def health():
    settings = db.get_settings()
    ai = AIProvider(settings)
    return {
        "status": "ok",
        "ai_ready": ai.has_api_key,
        "provider": ai.provider,
        "model": ai.active_model_label,
        "marker": is_marker_available(),
        "stats": db.get_kb_stats(),
    }


@app.get("/api/bootstrap")
async def bootstrap():
    settings = db.get_settings()
    return {
        "stats": db.get_kb_stats(),
        "settings": _public_settings(settings),
        "station_profile": db.get_station_profile(),
        "document_types": DOCUMENT_TYPES,
        "supported_extensions": sorted(ALL_SUPPORTED_EXTS),
        "documents": db.list_documents(),
        "conversations": db.list_conversations(),
        "drafts": db.list_drafts(),
        "daily_usage": db.get_daily_usage(),
        "cache_stats": db.get_cache_stats(),
        "marker_status": is_marker_available(),
    }


# ---------- Knowledge Base (Learn Once) ----------


@app.get("/api/documents")
async def list_documents():
    return {"documents": db.list_documents(), "stats": db.get_kb_stats()}


@app.post("/api/documents/upload")
async def upload_documents(
    files: list[UploadFile] = File(...),
    category: str = Form(default="Tài liệu chung"),
    force: bool = Form(default=False),
):
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for upload in files:
        filename = upload.filename or "untitled.txt"
        try:
            content = await upload.read()
            if not content:
                raise ValueError("Tệp trống (0 byte).")
            res = await ingest_uploaded_file(
                db=db,
                filename=filename,
                file_bytes=content,
                category=category,
                force=force,
            )
            results.append(res)
        except Exception as exc:
            errors.append({"filename": filename, "error": str(exc)})

    return {
        "results": results,
        "errors": errors,
        "documents": db.list_documents(),
        "stats": db.get_kb_stats(),
    }


@app.post("/api/documents/upload-stream")
async def upload_document_stream(
    file: UploadFile = File(...),
    category: str = Form(default="Tài liệu chung"),
    force: bool = Form(default=False),
):
    """Stream real-time NDJSON progress events + heartbeats while converting & indexing a single file."""
    filename = file.filename or "untitled.txt"
    content = await file.read()

    async def event_generator():
        t0 = time.perf_counter()
        if not content:
            yield json.dumps(
                {"type": "error", "filename": filename, "error": "Tệp trống (0 byte)."},
                ensure_ascii=False,
            ) + "\n"
            return

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        last_stage_msg = "Đang xử lý tệp..."
        last_percent = 10

        async def _progress(stage: str, percent: int, message: str) -> None:
            nonlocal last_stage_msg, last_percent
            last_stage_msg = message
            last_percent = percent
            await queue.put(
                {
                    "type": "progress",
                    "filename": filename,
                    "stage": stage,
                    "percent": percent,
                    "message": message,
                    "elapsed_s": round(time.perf_counter() - t0, 1),
                }
            )

        async def _worker() -> None:
            try:
                res = await ingest_uploaded_file(
                    db=db,
                    filename=filename,
                    file_bytes=content,
                    category=category,
                    force=force,
                    on_progress=_progress,
                )
                await queue.put(
                    {
                        "type": "result",
                        "filename": filename,
                        "result": res,
                        "stats": db.get_kb_stats(),
                        "elapsed_s": round(time.perf_counter() - t0, 1),
                    }
                )
            except Exception as exc:
                await queue.put(
                    {
                        "type": "error",
                        "filename": filename,
                        "error": str(exc),
                        "elapsed_s": round(time.perf_counter() - t0, 1),
                    }
                )
            finally:
                await queue.put({"type": "_eof"})

        task = asyncio.create_task(_worker())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=2.5)
                except asyncio.TimeoutError:
                    # Live heartbeat so the user knows 100% the server is still actively processing!
                    elapsed = round(time.perf_counter() - t0, 1)
                    yield json.dumps(
                        {
                            "type": "heartbeat",
                            "filename": filename,
                            "percent": min(94, last_percent + 1),
                            "message": f"{last_stage_msg} (đang chạy {elapsed:.0f}s...)",
                            "elapsed_s": elapsed,
                        },
                        ensure_ascii=False,
                    ) + "\n"
                    continue

                if event.get("type") == "_eof":
                    break
                yield json.dumps(event, ensure_ascii=False) + "\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_generator(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/documents/load-samples")
async def api_load_samples():
    outcome = await load_sample_knowledge(db)
    return {
        **outcome,
        "documents": db.list_documents(),
        "station_profile": db.get_station_profile(),
        "stats": db.get_kb_stats(),
    }


@app.get("/api/documents/{doc_id}/chunks")
async def get_document_chunks(doc_id: int):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
    return {"document": doc, "chunks": db.get_document_chunks(doc_id)}


@app.get("/api/documents/{doc_id}/markdown")
async def get_document_markdown(doc_id: int):
    data = db.get_document_markdown(doc_id)
    if not data:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
    return data


@app.put("/api/documents/{doc_id}/markdown")
async def save_document_markdown(doc_id: int, req: MarkdownUpdateRequest):
    try:
        result = await update_document_markdown_and_reindex(
            db=db,
            doc_id=doc_id,
            new_markdown=req.markdown,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        **result,
        "documents": db.list_documents(),
        "stats": db.get_kb_stats(),
    }


@app.get("/api/documents/{doc_id}/download-markdown")
async def download_document_markdown(doc_id: int):
    data = db.get_document_markdown(doc_id)
    if not data:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
    doc = data["document"]
    md_bytes = (data["markdown"] or "").encode("utf-8")
    stem = Path(doc["filename"]).stem or "tai_lieu"
    safe_stem = re.sub(r"[^\w\-\sÀ-ỹĐđ]", "_", stem).strip() or "tai_lieu"
    filename = f"{safe_stem}.md"
    ascii_fallback = re.sub(r"[^\x20-\x7E]", "_", filename)

    return StreamingResponse(
        io.BytesIO(md_bytes),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; '
                f"filename*=UTF-8''{quote(filename)}"
            )
        },
    )


@app.get("/api/documents/{doc_id}/assets")
async def get_document_assets(doc_id: int):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
    return {"document": doc, "assets": db.get_document_assets(doc_id)}


@app.get("/api/assets/file/{subpath:path}")
async def serve_asset_file(subpath: str):
    """Serve extracted embedded images safely (strictly bounded inside ASSETS_DIR)."""
    base = ASSETS_DIR.resolve()
    target = (base / subpath).resolve()
    try:
        is_safe = target.is_relative_to(base)
    except AttributeError:
        is_safe = str(target).startswith(str(base))
    if not is_safe or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp hình ảnh.")
    return FileResponse(target)


@app.delete("/api/documents/{doc_id}")
async def delete_document(doc_id: int):
    removed = db.delete_document(doc_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
    for path_key in ("stored_path", "markdown_path"):
        p_str = removed.get(path_key, "")
        if p_str:
            p = Path(p_str)
            if p.exists() and p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
    asset_dirs: set[Path] = set()
    for asset_str in removed.get("asset_paths", []) or []:
        ap = Path(asset_str)
        if ap.exists() and ap.is_file():
            asset_dirs.add(ap.parent)
            try:
                ap.unlink()
            except OSError:
                pass
    base_assets = ASSETS_DIR.resolve()
    for adir in asset_dirs:
        try:
            if adir.resolve() != base_assets and adir.exists() and not any(adir.iterdir()):
                adir.rmdir()
        except OSError:
            pass
    return {"deleted": True, "id": doc_id, "stats": db.get_kb_stats()}


@app.post("/api/knowledge/search")
async def search_knowledge(req: SearchRequest):
    return await hybrid_search(
        db=db,
        query=req.query,
        top_k=req.top_k,
        category_filter=req.category_filter,
    )


# ---------- Verified Q&A Chat ----------


@app.get("/api/conversations")
async def list_conversations():
    return {"conversations": db.list_conversations()}


@app.get("/api/conversations/{conv_id}/messages")
async def get_conversation_messages(conv_id: int):
    return {"conversation_id": conv_id, "messages": db.get_messages(conv_id)}


@app.delete("/api/conversations/{conv_id}")
async def delete_conversation(conv_id: int):
    db.delete_conversation(conv_id)
    return {"deleted": True, "id": conv_id}


@app.post("/api/chat")
async def chat(req: ChatRequest):
    result = await answer_question(
        db=db,
        question=req.question.strip(),
        conversation_id=req.conversation_id,
        category_filter=req.category_filter,
        visual_verify=req.visual_verify,
    )
    return {
        **result,
        "conversations": db.list_conversations(),
        "stats": db.get_kb_stats(),
        "daily_usage": db.get_daily_usage(),
        "cache_stats": db.get_cache_stats(),
    }


# ---------- Official Document Drafting & DOCX Export ----------


@app.get("/api/drafts")
async def list_drafts():
    return {"drafts": db.list_drafts()}


@app.post("/api/drafts/generate")
async def generate_draft(req: DraftGenerateRequest):
    draft = await generate_official_document(
        db=db,
        doc_type=req.doc_type,
        prompt=req.prompt.strip(),
        recipient=req.recipient.strip(),
        doc_number=req.doc_number.strip(),
        extra_notes=req.extra_notes.strip(),
    )
    return {
        "draft": draft,
        "drafts": db.list_drafts(),
        "stats": db.get_kb_stats(),
        "daily_usage": db.get_daily_usage(),
    }


@app.put("/api/drafts/{draft_id}")
async def update_draft(draft_id: int, req: DraftUpdateRequest):
    payload = {k: v for k, v in req.model_dump().items() if v is not None}
    updated = db.update_draft(draft_id, payload)
    if not updated:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản thảo văn bản.")
    return {"draft": updated}


@app.delete("/api/drafts/{draft_id}")
async def delete_draft(draft_id: int):
    db.delete_draft(draft_id)
    return {"deleted": True, "id": draft_id, "stats": db.get_kb_stats()}


@app.get("/api/drafts/{draft_id}/export-docx")
async def export_draft_docx(draft_id: int):
    draft = db.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản thảo văn bản.")
    profile = db.get_station_profile()
    docx_bytes = build_nd30_docx_bytes(draft, profile)

    safe_title = re.sub(r"[^\w\-\sÀ-ỹĐđ]", "", draft["title"] or "van_ban").strip()[:60]
    safe_title = re.sub(r"\s+", "_", safe_title) or "van_ban_TYT"
    filename = f"{safe_title}.docx"
    ascii_fallback = re.sub(r"[^\x20-\x7E]", "_", filename)

    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; '
                f"filename*=UTF-8''{quote(filename)}"
            )
        },
    )


# ---------- Settings, Model Discovery, Quota Usage & Station Profile ----------


@app.get("/api/settings")
async def get_settings():
    return {
        "settings": _public_settings(db.get_settings()),
        "daily_usage": db.get_daily_usage(),
        "cache_stats": db.get_cache_stats(),
    }


@app.put("/api/settings")
async def update_settings(req: SettingsUpdateRequest):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    new_gemini_key = bool(updates.get("gemini_api_key", "").strip())
    # Preserve existing secrets if left blank during save
    for secret_key in ("gemini_api_key", "openai_api_key"):
        if secret_key in updates and updates[secret_key] == "":
            updates.pop(secret_key)
    updated = db.update_settings(updates)

    # Auto-discover exact active Gemini models immediately when user saves a new API key
    if new_gemini_key and updated.get("provider", "gemini") == "gemini":
        try:
            ai = AIProvider(updated, db=db)
            await ai.discover_gemini_models(apply_recommended=True)
            updated = db.get_settings()
        except Exception:
            pass

    return {
        "settings": _public_settings(updated),
        "daily_usage": db.get_daily_usage(),
        "cache_stats": db.get_cache_stats(),
    }


@app.post("/api/settings/test")
async def test_settings():
    ai = AIProvider(db.get_settings(), db=db)
    res = await ai.test_connection()
    res["daily_usage"] = db.get_daily_usage()
    return res


@app.post("/api/settings/discover-models")
async def discover_models(apply_recommended: bool = True):
    ai = AIProvider(db.get_settings(), db=db)
    try:
        discovered = await ai.discover_gemini_models(apply_recommended=apply_recommended)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        **discovered,
        "settings": _public_settings(db.get_settings()),
    }


@app.get("/api/usage/daily")
async def get_daily_usage():
    return {
        "daily_usage": db.get_daily_usage(),
        "cache_stats": db.get_cache_stats(),
    }


@app.post("/api/cache/clear")
async def clear_cache():
    removed = db.clear_qa_cache()
    return {
        "cleared": removed,
        "cache_stats": db.get_cache_stats(),
        "message": f"Đã xóa {removed} câu trả lời trong bộ nhớ đệm.",
    }


@app.get("/api/station-profile")
async def get_station_profile():
    return {"station_profile": db.get_station_profile()}


@app.put("/api/station-profile")
async def update_station_profile(req: StationProfileUpdateRequest):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    updated = db.update_station_profile(updates)
    return {"station_profile": updated}
