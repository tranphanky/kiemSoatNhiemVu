"""Unified AI provider with smart Gemini multi-model routing, auto-fallback, live model discovery, and local fallback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from app.config import (
    DEFAULT_GEMINI_DRAFT_CHAIN,
    DEFAULT_GEMINI_MEDIA_CHAIN,
    DEFAULT_GEMINI_QA_CHAIN,
    DEFAULT_GEMINI_SUMMARY_CHAIN,
    lookup_model_rpd_limit,
    strip_vietnamese_accents,
)

LOCAL_EMBED_DIM = 384


def local_embed_text(text: str, dim: int = LOCAL_EMBED_DIM) -> np.ndarray:
    """Deterministic local L2-normalized sparse-hash embedding for offline/fallback hybrid search."""
    vec = np.zeros(dim, dtype=np.float32)
    folded = strip_vietnamese_accents(text)
    if not folded:
        return vec

    tokens = re.findall(r"[a-z0-9/.\-_]+", folded)
    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 1.5))
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append((f"c:{tok[i:i+3]}", 0.5))
    for i in range(len(tokens) - 1):
        features.append((f"b:{tokens[i]}_{tokens[i+1]}", 2.0))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest[:4], "little")
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        idx = h % dim
        vec[idx] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec


def serialize_embedding(vec: np.ndarray) -> tuple[bytes, int]:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr.tobytes(), int(arr.shape[0])


def deserialize_embedding(blob: bytes | None, dim: int) -> np.ndarray | None:
    if not blob or dim <= 0:
        return None
    arr = np.frombuffer(blob, dtype=np.float32)
    if arr.shape[0] != dim:
        return None
    return arr


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse a JSON object from LLM output, handling markdown fences if present."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    raise ValueError(f"Không thể phân tích JSON từ phản hồi AI: {raw_text[:240]}")


def parse_model_chain(raw_chain: str) -> list[str]:
    """Parse comma/newline-separated model IDs into a deduplicated ordered list."""
    items = [m.strip().removeprefix("models/") for m in re.split(r"[,\n;]+", raw_chain or "") if m.strip()]
    return list(dict.fromkeys(items))


def build_recommended_chains_from_discovered(
    generate_models: list[str], embed_models: list[str]
) -> dict[str, str]:
    """
    Map live-discovered Gemini/Gemma API model IDs into optimal task chains
    matching high-quota Flash Lite + Gemma 4 + high-reasoning Flash/Pro models.
    """
    clean_gen = [m.removeprefix("models/") for m in generate_models]
    # Filter out TTS, image-only, audio-only, robotics, live-only models from text tasks
    excluded_tokens = ("tts", "image", "imagen", "veo", "lyria", "live", "native-audio", "transcribe", "robotics", "computer-use", "deep-research")
    text_models = [
        m for m in clean_gen
        if not any(tok in m.lower() for tok in excluded_tokens)
    ]

    def match_order(patterns: list[str], pool: list[str]) -> list[str]:
        selected: list[str] = []
        for pat in patterns:
            for m in pool:
                if pat in m.lower() and m not in selected:
                    selected.append(m)
        return selected

    qa_order = match_order(
        [
            "3.5-flash-lite", "3.1-flash-lite", "gemma-4-31b", "gemma-4-26b",
            "2.5-flash-lite", "3.8-flash", "3.6-flash", "3-flash", "2.5-flash", "2.0-flash",
        ],
        text_models,
    )
    draft_order = match_order(
        [
            "4-hydrogen", "3.8-flash", "3.6-flash", "3-flash",
            "3.5-flash-lite", "3.1-flash-lite", "2.5-flash", "2.5-flash-lite", "gemma-4-31b",
        ],
        text_models,
    )
    # Media tasks (Image/PDF/Video/Audio) require Gemini multimodal (not Gemma text-only)
    gemini_multimodal = [m for m in text_models if m.lower().startswith("gemini")]
    media_order = match_order(
        [
            "3.5-flash-lite", "3.1-flash-lite", "3.8-flash", "3.6-flash",
            "3-flash", "2.5-flash", "2.5-flash-lite", "2.0-flash",
        ],
        gemini_multimodal,
    )
    summary_order = match_order(
        [
            "gemma-4-31b", "gemma-4-26b", "3.5-flash-lite", "3.1-flash-lite", "2.5-flash-lite", "2.5-flash",
        ],
        text_models,
    )

    # Append remaining discovered text models as trailing safety fallbacks
    for m in text_models:
        if m not in qa_order and len(qa_order) < 10:
            qa_order.append(m)

    embed_clean = [m.removeprefix("models/") for m in embed_models]
    embed_pref = match_order(["gemini-embedding-2", "gemini-embedding-001", "gemini-embedding", "text-embedding-004"], embed_clean)

    result: dict[str, str] = {}
    if qa_order:
        result["gemini_qa_chain"] = ", ".join(qa_order)
        result["gemini_model"] = qa_order[0]
    if draft_order:
        result["gemini_draft_chain"] = ", ".join(draft_order)
    if media_order:
        result["gemini_media_chain"] = ", ".join(media_order)
    if summary_order:
        result["gemini_summary_chain"] = ", ".join(summary_order)
    if embed_pref:
        result["gemini_embedding_model"] = embed_pref[0]
    return result


class AIProviderError(RuntimeError):
    """Raised when an AI provider call fails."""


class _FallbackableModelError(AIProviderError):
    """Raised when a specific model hits quota (429), missing (404), or temporary overload (503)."""

    def __init__(self, model: str, status_code: int, detail: str) -> None:
        self.model = model
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"[{model}] HTTP {status_code}: {detail}")


class AIProvider:
    """Multi-provider AI client with Gemini task-based auto-routing & automatic fallback."""

    def __init__(self, settings: dict[str, str], db: Any | None = None) -> None:
        self.settings = settings
        self.db = db
        self.provider = (settings.get("provider") or "gemini").lower()
        self.last_used_model: str = ""
        self.last_fallback_events: list[str] = []

    @property
    def has_api_key(self) -> bool:
        if self.provider == "gemini":
            return bool(self.settings.get("gemini_api_key", "").strip())
        if self.provider == "openai":
            key = self.settings.get("openai_api_key", "").strip()
            base_url = self.settings.get("openai_base_url", "").strip()
            is_local = "localhost" in base_url or "127.0.0.1" in base_url
            return bool(key) or is_local
        return False

    @property
    def is_auto_route_enabled(self) -> bool:
        return self.provider == "gemini" and str(self.settings.get("gemini_auto_route", "true")).lower() == "true"

    @property
    def active_model_label(self) -> str:
        if self.provider == "gemini":
            if self.is_auto_route_enabled:
                primary = self.get_gemini_chain("qa")[0]
                return f"Gemini Auto-Router ({primary})"
            return f"Gemini ({self.settings.get('gemini_model', 'gemini-3.5-flash-lite')})"
        if self.provider == "openai":
            return f"OpenAI ({self.settings.get('openai_model', 'gpt-4o-mini')})"
        return "Local Mode"

    def get_gemini_chain(self, task: str = "qa") -> list[str]:
        """Resolve ordered list of Gemini/Gemma model IDs to attempt for a given task."""
        if not self.is_auto_route_enabled:
            single = (self.settings.get("gemini_model") or "gemini-3.5-flash-lite").strip().removeprefix("models/")
            return [single]

        chain_key_map = {
            "qa": ("gemini_qa_chain", DEFAULT_GEMINI_QA_CHAIN),
            "draft": ("gemini_draft_chain", DEFAULT_GEMINI_DRAFT_CHAIN),
            "media": ("gemini_media_chain", DEFAULT_GEMINI_MEDIA_CHAIN),
            "summary": ("gemini_summary_chain", DEFAULT_GEMINI_SUMMARY_CHAIN),
        }
        key, default_chain = chain_key_map.get(task, ("gemini_qa_chain", DEFAULT_GEMINI_QA_CHAIN))
        raw = self.settings.get(key) or default_chain
        chain = parse_model_chain(raw)

        # Ensure configured primary model is in chain if user manually chose one
        primary = (self.settings.get("gemini_model") or "").strip().removeprefix("models/")
        if primary and primary not in chain and (task != "media" or primary.lower().startswith("gemini")):
            chain.append(primary)

        return chain or ["gemini-3.5-flash-lite", "gemini-2.5-flash"]

    def _record_usage(self, model: str, task: str) -> None:
        self.last_used_model = model
        if self.db is not None:
            try:
                self.db.record_api_usage(self.provider, model, task)
            except Exception:
                pass

    # ---------- Chat / Structured JSON ----------

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        task: str = "qa",
        images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not self.has_api_key:
            raise AIProviderError("Chưa cấu hình API Key trong mục Cài đặt.")

        if self.provider == "gemini":
            raw = await self._gemini_chat_with_fallback(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=history,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
                task=task,
                images=images,
            )
            return _extract_json_object(raw)

        if self.provider == "openai":
            raw = await self._openai_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=history,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
                task=task,
                images=images,
            )
            return _extract_json_object(raw)

        raise AIProviderError(f"Nhà cung cấp AI không được hỗ trợ: {self.provider}")

    async def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        task: str = "qa",
    ) -> str:
        if not self.has_api_key:
            raise AIProviderError("Chưa cấu hình API Key trong mục Cài đặt.")

        if self.provider == "gemini":
            return await self._gemini_chat_with_fallback(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=None,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
                task=task,
            )

        if self.provider == "openai":
            return await self._openai_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=None,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
                task=task,
            )

        raise AIProviderError(f"Nhà cung cấp AI không được hỗ trợ: {self.provider}")

    # ---------- Embeddings ----------

    async def embed_texts(self, texts: list[str]) -> tuple[list[np.ndarray], str]:
        """
        Embed a batch of texts.
        Defaults to zero-quota local embeddings ('embedding_mode=local') so bulk uploads
        consume 0 RPM / 0 TPM / 0 RPD on Gemini Embedding API.
        """
        if not texts:
            return [], "local-hash-384"

        embedding_mode = (self.settings.get("embedding_mode") or "local").lower()
        if embedding_mode == "remote" and self.has_api_key:
            try:
                if self.provider == "gemini":
                    return await self._gemini_embed(texts)
                if self.provider == "openai":
                    return await self._openai_embed(texts)
            except Exception:
                pass

        return [local_embed_text(t) for t in texts], "local-hash-384"

    # ---------- Multimodal Media Extraction (Learn Once) ----------

    async def extract_from_media(
        self,
        *,
        file_path: Path,
        mime_type: str,
        file_kind: str,
        prompt: str,
    ) -> tuple[str, str]:
        """Extract complete structured Vietnamese text from image, scanned PDF, audio, or video."""
        if not self.has_api_key:
            raise AIProviderError(
                "Cần cấu hình Google Gemini API Key (khuyên dùng cho ảnh/PDF scan/video/audio) "
                "hoặc OpenAI API Key trong mục Cài đặt để học tệp đa phương tiện này."
            )

        if self.provider == "gemini":
            text, used_model = await self._gemini_extract_media_with_fallback(
                file_path, mime_type, prompt
            )
            return text, f"Gemini Multimodal ({used_model})"

        if self.provider == "openai":
            if file_kind == "image":
                text = await self._openai_extract_image(file_path, mime_type, prompt)
                return text, f"OpenAI Vision ({self.settings.get('openai_model', 'gpt-4o-mini')})"
            if file_kind == "audio":
                text = await self._openai_transcribe_audio(file_path, mime_type)
                return text, "OpenAI Whisper"
            raise AIProviderError(
                "OpenAI hiện chỉ hỗ trợ học trực tiếp Ảnh và Âm thanh. Để học Video hoặc PDF bản quét (scan), "
                "hãy chuyển nhà cung cấp sang Google Gemini trong mục Cài đặt."
            )

        raise AIProviderError(f"Không hỗ trợ học đa phương tiện cho provider: {self.provider}")

    # ---------- Live Model Discovery & Connection Test ----------

    async def discover_gemini_models(self, apply_recommended: bool = True) -> dict[str, Any]:
        """Query Google's /v1beta/models endpoint to discover exact model IDs active on the user's API key."""
        api_key = self.settings.get("gemini_api_key", "").strip()
        if not api_key:
            raise AIProviderError("Vui lòng nhập Google Gemini API Key trước khi quét danh sách model.")

        generate_models: list[dict[str, Any]] = []
        embed_models: list[dict[str, Any]] = []

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"key": api_key, "pageSize": 200},
            )
            if resp.status_code >= 400:
                raise AIProviderError(f"Không quét được danh sách model ({resp.status_code}): {_extract_http_error(resp)}")
            data = resp.json()

        for item in data.get("models") or []:
            raw_name = str(item.get("name") or "")
            model_id = raw_name.removeprefix("models/")
            methods = item.get("supportedGenerationMethods") or []
            display = str(item.get("displayName") or model_id)
            info = {
                "id": model_id,
                "display_name": display,
                "rpd_limit": lookup_model_rpd_limit(model_id),
                "methods": methods,
            }
            if "embedContent" in methods or "batchEmbedContents" in methods:
                embed_models.append(info)
            elif "generateContent" in methods:
                generate_models.append(info)

        gen_ids = [m["id"] for m in generate_models]
        emb_ids = [m["id"] for m in embed_models]
        recommended = build_recommended_chains_from_discovered(gen_ids, emb_ids)

        if self.db is not None:
            updates: dict[str, Any] = {
                "gemini_discovered_models": json.dumps(gen_ids[:80], ensure_ascii=False),
            }
            if apply_recommended:
                updates.update(recommended)
            self.settings = self.db.update_settings(updates)

        return {
            "generate_models": generate_models,
            "embed_models": embed_models,
            "recommended_chains": recommended,
            "count": len(generate_models) + len(embed_models),
        }

    async def test_connection(self) -> dict[str, Any]:
        if not self.has_api_key:
            return {
                "ok": False,
                "provider": self.provider,
                "message": "Chưa nhập API Key. Hệ thống vẫn hỗ trợ tra cứu cục bộ và mẫu văn bản, nhưng cần API Key để kích hoạt AI đầy đủ.",
            }
        try:
            discovered_note = ""
            if self.provider == "gemini":
                try:
                    disc = await self.discover_gemini_models(apply_recommended=False)
                    discovered_note = f" Quét thấy {disc['count']} model khả dụng."
                except Exception:
                    pass

            reply = await self.generate_text(
                system_prompt="Bạn là trợ lý kiểm tra kết nối. Trả lời cực ngắn bằng tiếng Việt.",
                user_prompt="Trả lời đúng 1 câu: Kết nối thành công.",
                temperature=0.0,
                max_tokens=64,
                task="qa",
            )
            used = self.last_used_model or self.active_model_label
            return {
                "ok": True,
                "provider": self.provider,
                "model": used,
                "message": f"Kết nối thành công bằng [{used}].{discovered_note} Phản hồi: {reply.strip()[:100]}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider,
                "model": self.active_model_label,
                "message": f"Kết nối thất bại: {exc}",
            }

    # ---------- Gemini Multi-Model Auto-Fallback Implementation ----------

    async def _gemini_chat_with_fallback(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        task: str,
        images: list[dict[str, Any]] | None = None,
    ) -> str:
        chain = self.get_gemini_chain("media" if images else task)
        if images:
            # Visual inspection requires multimodal Gemini models (skip text-only Gemma)
            chain = [m for m in chain if m.lower().startswith("gemini")] or [
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-2.5-flash",
            ]
        self.last_fallback_events = []
        errors: list[str] = []
        tried: set[str] = set()

        async def _try_models(candidates: list[str]) -> str | None:
            for model in candidates:
                clean = model.strip().removeprefix("models/")
                if not clean or clean in tried:
                    continue
                if images and not clean.lower().startswith("gemini"):
                    continue
                tried.add(clean)
                try:
                    text = await self._gemini_chat_single(
                        model=clean,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        history=history,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_mode=json_mode,
                        images=images,
                    )
                    self._record_usage(clean, "vision_qa" if images else task)
                    return text
                except _FallbackableModelError as exc:
                    self.last_fallback_events.append(f"{clean} ({exc.status_code})")
                    errors.append(str(exc))
                    continue
            return None

        first_try = await _try_models(chain)
        if first_try is not None:
            return first_try

        # Self-healing: auto-discover real active model IDs from the user's API key and retry once
        if self.is_auto_route_enabled:
            try:
                await self.discover_gemini_models(apply_recommended=True)
                refreshed_chain = self.get_gemini_chain("media" if images else task)
                second_try = await _try_models(refreshed_chain)
                if second_try is not None:
                    return second_try
            except Exception:
                pass

        raise AIProviderError(
            "Tất cả các model trong chuỗi dự phòng đều tạm thời không phản hồi hoặc đã chạm hạn mức: "
            + " | ".join(errors[:3])
        )

    async def _gemini_chat_single(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        images: list[dict[str, Any]] | None = None,
    ) -> str:
        api_key = self.settings.get("gemini_api_key", "").strip()
        clean_model = model.strip().removeprefix("models/")
        is_gemma = clean_model.lower().startswith("gemma")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"

        contents: list[dict[str, Any]] = []
        if history:
            for item in history[-6:]:
                role = "user" if item.get("role") == "user" else "model"
                contents.append({"role": role, "parts": [{"text": item.get("content", "")}]})

        effective_user_prompt = user_prompt
        if is_gemma and system_prompt:
            effective_user_prompt = (
                f"HƯỚNG DẪN HỆ THỐNG BẮT BUỘC:\n{system_prompt}\n\n"
                f"---\n\n{user_prompt}"
            )

        user_parts: list[dict[str, Any]] = []
        if images and not is_gemma:
            for img in images[:3]:
                raw_bytes = img.get("bytes")
                if not raw_bytes and img.get("path"):
                    p = Path(img["path"])
                    if p.exists():
                        raw_bytes = p.read_bytes()
                if raw_bytes:
                    label = img.get("label") or "Trang / Hình ảnh gốc"
                    user_parts.append({"text": f"[ẢNH GỐC ĐÍNH KÈM: {label}]"})
                    user_parts.append(
                        {
                            "inlineData": {
                                "mimeType": img.get("mime_type") or "image/png",
                                "data": base64.b64encode(raw_bytes).decode("ascii"),
                            }
                        }
                    )
        user_parts.append({"text": effective_user_prompt})
        contents.append({"role": "user", "parts": user_parts})

        generation_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode and not is_gemma:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config,
        }
        if not is_gemma and system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        async with httpx.AsyncClient(timeout=100.0) as client:
            resp = await client.post(url, params={"key": api_key}, json=payload)
            if resp.status_code >= 400:
                detail = _extract_http_error(resp)
                if resp.status_code in (400, 403, 404, 429, 500, 503):
                    raise _FallbackableModelError(clean_model, resp.status_code, detail)
                raise AIProviderError(f"Lỗi Gemini API ({resp.status_code}): {detail}")
            data = resp.json()

        candidates = data.get("candidates") or []
        if not candidates:
            raise _FallbackableModelError(clean_model, 502, "Không trả về nội dung phản hồi.")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise _FallbackableModelError(clean_model, 502, "Phản hồi trống.")
        return text

    async def _gemini_embed(self, texts: list[str]) -> tuple[list[np.ndarray], str]:
        """Rate-paced Gemini embedding client (stays cleanly under 100 RPM / 30K TPM)."""
        api_key = self.settings.get("gemini_api_key", "").strip()
        preferred = self.settings.get("gemini_embedding_model", "gemini-embedding-001").strip().removeprefix("models/")
        candidates = list(
            dict.fromkeys(
                [preferred, "gemini-embedding-001", "gemini-embedding-2", "gemini-embedding-exp-03-07", "text-embedding-004"]
            )
        )

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=60.0) as client:
            for model in candidates:
                try:
                    vectors: list[np.ndarray] = []
                    # Smaller batch (10 chunks) + pacing avoids exceeding 30K TPM / 100 RPM
                    batch_size = 10
                    for i in range(0, len(texts), batch_size):
                        batch = texts[i : i + batch_size]
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
                        requests_payload = [
                            {
                                "model": f"models/{model}",
                                "content": {"parts": [{"text": t[:3000]}]},
                            }
                            for t in batch
                        ]
                        resp = await client.post(
                            url,
                            params={"key": api_key},
                            json={"requests": requests_payload},
                        )
                        if resp.status_code == 429:
                            await asyncio.sleep(3.0)
                            resp = await client.post(
                                url,
                                params={"key": api_key},
                                json={"requests": requests_payload},
                            )
                        if resp.status_code >= 400:
                            raise AIProviderError(_extract_http_error(resp))
                        data = resp.json()
                        for emb in data.get("embeddings", []):
                            vectors.append(np.asarray(emb["values"], dtype=np.float32))
                        self._record_usage(model, "embedding")
                        if i + batch_size < len(texts):
                            await asyncio.sleep(1.2)
                    if len(vectors) == len(texts):
                        return vectors, f"gemini:{model}"
                except Exception as exc:
                    last_err = exc
                    continue

        raise AIProviderError(f"Không thể tạo vector Gemini: {last_err}")

    async def _gemini_extract_media_with_fallback(
        self, file_path: Path, mime_type: str, prompt: str
    ) -> tuple[str, str]:
        chain = [m for m in self.get_gemini_chain("media") if m.lower().startswith("gemini")]
        if not chain:
            chain = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash"]

        errors: list[str] = []
        for model in chain:
            try:
                text = await self._gemini_extract_media_single(model, file_path, mime_type, prompt)
                self._record_usage(model, "media")
                return text, model
            except _FallbackableModelError as exc:
                errors.append(str(exc))
                continue

        raise AIProviderError(
            "Không thể trích xuất tệp đa phương tiện qua các model Gemini khả dụng: " + " | ".join(errors[:3])
        )

    async def _gemini_extract_media_single(
        self, model: str, file_path: Path, mime_type: str, prompt: str
    ) -> str:
        api_key = self.settings.get("gemini_api_key", "").strip()
        clean_model = model.strip().removeprefix("models/")
        file_size = file_path.stat().st_size

        use_inline = file_size <= 10 * 1024 * 1024 and (
            mime_type.startswith("image/") or mime_type == "application/pdf"
        )

        async with httpx.AsyncClient(timeout=240.0) as client:
            if use_inline:
                raw_b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"inlineData": {"mimeType": mime_type, "data": raw_b64}},
                                {"text": prompt},
                            ],
                        }
                    ],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192},
                }
                resp = await client.post(url, params={"key": api_key}, json=payload)
                if resp.status_code >= 400:
                    detail = _extract_http_error(resp)
                    if resp.status_code in (400, 403, 404, 429, 500, 503):
                        raise _FallbackableModelError(clean_model, resp.status_code, detail)
                    raise AIProviderError(f"Lỗi Gemini trích xuất tài liệu: {detail}")
                data = resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()

            init_resp = await client.post(
                "https://generativelanguage.googleapis.com/upload/v1beta/files",
                params={"key": api_key},
                headers={
                    "X-Goog-Upload-Protocol": "resumable",
                    "X-Goog-Upload-Command": "start",
                    "X-Goog-Upload-Header-Content-Length": str(file_size),
                    "X-Goog-Upload-Header-Content-Type": mime_type,
                    "Content-Type": "application/json",
                },
                json={"file": {"display_name": file_path.name}},
            )
            if init_resp.status_code >= 400:
                raise AIProviderError(f"Lỗi khởi tạo tải tệp lên Gemini: {_extract_http_error(init_resp)}")

            upload_url = init_resp.headers.get("x-goog-upload-url")
            if not upload_url:
                raise AIProviderError("Không nhận được đường dẫn upload từ Gemini Files API.")

            upload_resp = await client.post(
                upload_url,
                headers={
                    "Content-Length": str(file_size),
                    "X-Goog-Upload-Offset": "0",
                    "X-Goog-Upload-Command": "upload, finalize",
                },
                content=file_path.read_bytes(),
            )
            if upload_resp.status_code >= 400:
                raise AIProviderError(f"Lỗi tải tệp lên Gemini: {_extract_http_error(upload_resp)}")

            file_info = upload_resp.json().get("file", {})
            file_uri = file_info.get("uri")
            file_name = file_info.get("name")
            if not file_uri or not file_name:
                raise AIProviderError("Gemini Files API không trả về URI tệp.")

            try:
                for _ in range(45):
                    status_resp = await client.get(
                        f"https://generativelanguage.googleapis.com/v1beta/{file_name}",
                        params={"key": api_key},
                    )
                    if status_resp.status_code == 200:
                        state = status_resp.json().get("state")
                        if state == "ACTIVE":
                            break
                        if state == "FAILED":
                            raise AIProviderError("Gemini xử lý tệp media thất bại.")
                    await asyncio.sleep(2.0)

                gen_url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"
                gen_resp = await client.post(
                    gen_url,
                    params={"key": api_key},
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {"fileData": {"mimeType": mime_type, "fileUri": file_uri}},
                                    {"text": prompt},
                                ],
                            }
                        ],
                        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192},
                    },
                )
                if gen_resp.status_code >= 400:
                    detail = _extract_http_error(gen_resp)
                    if gen_resp.status_code in (400, 403, 404, 429, 500, 503):
                        raise _FallbackableModelError(clean_model, gen_resp.status_code, detail)
                    raise AIProviderError(f"Lỗi phân tích media Gemini: {detail}")
                data = gen_resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            finally:
                try:
                    await client.delete(
                        f"https://generativelanguage.googleapis.com/v1beta/{file_name}",
                        params={"key": api_key},
                    )
                except Exception:
                    pass

    # ---------- OpenAI / Compatible Implementation ----------

    def _openai_headers(self) -> dict[str, str]:
        api_key = self.settings.get("openai_api_key", "").strip()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _openai_base(self) -> str:
        return (self.settings.get("openai_base_url") or "https://api.openai.com/v1").rstrip("/")

    async def _openai_chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        task: str = "qa",
        images: list[dict[str, Any]] | None = None,
    ) -> str:
        model = self.settings.get("openai_model", "gpt-4o-mini").strip() or "gpt-4o-mini"
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        if history:
            for item in history[-6:]:
                messages.append(
                    {
                        "role": "user" if item.get("role") == "user" else "assistant",
                        "content": item.get("content", ""),
                    }
                )
        if images:
            content_blocks: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
            for img in images[:3]:
                raw_bytes = img.get("bytes")
                if not raw_bytes and img.get("path"):
                    p = Path(img["path"])
                    if p.exists():
                        raw_bytes = p.read_bytes()
                if raw_bytes:
                    mime = img.get("mime_type") or "image/png"
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    content_blocks.append(
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
                    )
            messages.append({"role": "user", "content": content_blocks})
        else:
            messages.append({"role": "user", "content": user_prompt})

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(
                f"{self._openai_base()}/chat/completions",
                headers=self._openai_headers(),
                json=payload,
            )
            if resp.status_code >= 400:
                raise AIProviderError(f"Lỗi OpenAI API ({resp.status_code}): {_extract_http_error(resp)}")
            data = resp.json()

        choices = data.get("choices") or []
        if not choices:
            raise AIProviderError("OpenAI không trả về phản hồi.")
        self._record_usage(model, task)
        return str(choices[0].get("message", {}).get("content", "")).strip()

    async def _openai_embed(self, texts: list[str]) -> tuple[list[np.ndarray], str]:
        model = self.settings.get("openai_embedding_model", "text-embedding-3-small").strip()
        vectors: list[np.ndarray] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for i in range(0, len(texts), 32):
                batch = [t[:6000] for t in texts[i : i + 32]]
                resp = await client.post(
                    f"{self._openai_base()}/embeddings",
                    headers=self._openai_headers(),
                    json={"model": model, "input": batch},
                )
                if resp.status_code >= 400:
                    raise AIProviderError(_extract_http_error(resp))
                data = resp.json()
                ordered = sorted(data.get("data", []), key=lambda x: x["index"])
                for item in ordered:
                    vectors.append(np.asarray(item["embedding"], dtype=np.float32))
                self._record_usage(model, "embedding")
        return vectors, f"openai:{model}"

    async def _openai_extract_image(self, file_path: Path, mime_type: str, prompt: str) -> str:
        model = self.settings.get("openai_model", "gpt-4o-mini").strip() or "gpt-4o-mini"
        raw_b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
        payload = {
            "model": model,
            "temperature": 0.1,
            "max_tokens": 4096,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{raw_b64}"},
                        },
                    ],
                }
            ],
        }
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(
                f"{self._openai_base()}/chat/completions",
                headers=self._openai_headers(),
                json=payload,
            )
            if resp.status_code >= 400:
                raise AIProviderError(f"Lỗi OpenAI Vision: {_extract_http_error(resp)}")
            data = resp.json()
        self._record_usage(model, "media")
        return str(data["choices"][0]["message"]["content"]).strip()

    async def _openai_transcribe_audio(self, file_path: Path, mime_type: str) -> str:
        api_key = self.settings.get("openai_api_key", "").strip()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        async with httpx.AsyncClient(timeout=180.0) as client:
            with file_path.open("rb") as fp:
                resp = await client.post(
                    f"{self._openai_base()}/audio/transcriptions",
                    headers=headers,
                    data={"model": "whisper-1", "language": "vi"},
                    files={"file": (file_path.name, fp, mime_type)},
                )
            if resp.status_code >= 400:
                raise AIProviderError(f"Lỗi OpenAI Whisper: {_extract_http_error(resp)}")
            data = resp.json()
        self._record_usage("whisper-1", "media")
        return str(data.get("text", "")).strip()


def _extract_http_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            if err:
                return str(err)
        return str(body)[:300]
    except Exception:
        return resp.text[:300]
