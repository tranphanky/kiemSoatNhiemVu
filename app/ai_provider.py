"""Unified AI provider layer supporting Google Gemini, OpenAI-compatible APIs, and local fallback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from app.config import strip_vietnamese_accents

LOCAL_EMBED_DIM = 384


def local_embed_text(text: str, dim: int = LOCAL_EMBED_DIM) -> np.ndarray:
    """Deterministic local L2-normalized sparse-hash embedding for offline/fallback hybrid search."""
    vec = np.zeros(dim, dtype=np.float32)
    folded = strip_vietnamese_accents(text)
    if not folded:
        return vec

    tokens = re.findall(r"[a-z0-9/.\-_]+", folded)
    # Unigrams + bigrams + character 3-grams for strong Vietnamese & code matching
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


class AIProviderError(RuntimeError):
    """Raised when an AI provider call fails."""


class AIProvider:
    """Multi-provider AI client configured dynamically from SQLite settings."""

    def __init__(self, settings: dict[str, str]) -> None:
        self.settings = settings
        self.provider = (settings.get("provider") or "gemini").lower()

    @property
    def has_api_key(self) -> bool:
        if self.provider == "gemini":
            return bool(self.settings.get("gemini_api_key", "").strip())
        if self.provider == "openai":
            key = self.settings.get("openai_api_key", "").strip()
            base_url = self.settings.get("openai_base_url", "").strip()
            # Local OpenAI-compatible servers (e.g. Ollama) may not need a real key
            is_local = "localhost" in base_url or "127.0.0.1" in base_url
            return bool(key) or is_local
        return False

    @property
    def active_model_label(self) -> str:
        if self.provider == "gemini":
            return f"Gemini ({self.settings.get('gemini_model', 'gemini-2.5-flash')})"
        if self.provider == "openai":
            return f"OpenAI ({self.settings.get('openai_model', 'gpt-4o-mini')})"
        return "Local Mode"

    # ---------- Chat / Structured JSON ----------

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> dict[str, Any]:
        if not self.has_api_key:
            raise AIProviderError("Chưa cấu hình API Key trong mục Cài đặt.")

        if self.provider == "gemini":
            raw = await self._gemini_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=history,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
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
    ) -> str:
        if not self.has_api_key:
            raise AIProviderError("Chưa cấu hình API Key trong mục Cài đặt.")

        if self.provider == "gemini":
            return await self._gemini_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=None,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
            )

        if self.provider == "openai":
            return await self._openai_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                history=None,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
            )

        raise AIProviderError(f"Nhà cung cấp AI không được hỗ trợ: {self.provider}")

    # ---------- Embeddings ----------

    async def embed_texts(self, texts: list[str]) -> tuple[list[np.ndarray], str]:
        """Embed a batch of texts, falling back cleanly to local deterministic vectors."""
        if not texts:
            return [], "local-hash-384"

        if self.has_api_key:
            try:
                if self.provider == "gemini":
                    return await self._gemini_embed(texts)
                if self.provider == "openai":
                    return await self._openai_embed(texts)
            except Exception:
                # Graceful fallback so ingestion & search never stall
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
            text = await self._gemini_extract_media(file_path, mime_type, prompt)
            return text, f"Gemini Multimodal ({self.settings.get('gemini_model', 'gemini-2.5-flash')})"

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

    # ---------- Connection Test ----------

    async def test_connection(self) -> dict[str, Any]:
        if not self.has_api_key:
            return {
                "ok": False,
                "provider": self.provider,
                "message": "Chưa nhập API Key. Hệ thống vẫn hỗ trợ tra cứu cục bộ và mẫu văn bản, nhưng cần API Key để kích hoạt AI đầy đủ.",
            }
        try:
            reply = await self.generate_text(
                system_prompt="Bạn là trợ lý kiểm tra kết nối. Trả lời cực ngắn bằng tiếng Việt.",
                user_prompt="Trả lời đúng 1 câu: Kết nối thành công.",
                temperature=0.0,
                max_tokens=64,
            )
            return {
                "ok": True,
                "provider": self.provider,
                "model": self.active_model_label,
                "message": f"Kết nối thành công với {self.active_model_label}. Phản hồi: {reply.strip()[:120]}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider,
                "model": self.active_model_label,
                "message": f"Kết nối thất bại: {exc}",
            }

    # ---------- Gemini Implementation ----------

    async def _gemini_chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> str:
        api_key = self.settings.get("gemini_api_key", "").strip()
        model = self.settings.get("gemini_model", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

        contents: list[dict[str, Any]] = []
        if history:
            for item in history[-6:]:
                role = "user" if item.get("role") == "user" else "model"
                contents.append({"role": role, "parts": [{"text": item.get("content", "")}]})
        contents.append({"role": "user", "parts": [{"text": user_prompt}]})

        generation_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": generation_config,
        }

        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(url, params={"key": api_key}, json=payload)
            if resp.status_code >= 400:
                detail = _extract_http_error(resp)
                raise AIProviderError(f"Lỗi Gemini API ({resp.status_code}): {detail}")
            data = resp.json()

        candidates = data.get("candidates") or []
        if not candidates:
            raise AIProviderError("Gemini không trả về nội dung phản hồi.")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise AIProviderError("Phản hồi từ Gemini trống.")
        return text

    async def _gemini_embed(self, texts: list[str]) -> tuple[list[np.ndarray], str]:
        api_key = self.settings.get("gemini_api_key", "").strip()
        preferred = self.settings.get("gemini_embedding_model", "gemini-embedding-001").strip()
        candidates = [preferred] + [m for m in ("gemini-embedding-001", "text-embedding-004") if m != preferred]

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=60.0) as client:
            for model in candidates:
                try:
                    vectors: list[np.ndarray] = []
                    # Batch in chunks of 32 for reliability
                    batch_size = 32
                    for i in range(0, len(texts), batch_size):
                        batch = texts[i : i + batch_size]
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
                        requests_payload = [
                            {
                                "model": f"models/{model}",
                                "content": {"parts": [{"text": t[:6000]}]},
                            }
                            for t in batch
                        ]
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
                    if len(vectors) == len(texts):
                        return vectors, f"gemini:{model}"
                except Exception as exc:
                    last_err = exc
                    continue

        raise AIProviderError(f"Không thể tạo vector Gemini: {last_err}")

    async def _gemini_extract_media(self, file_path: Path, mime_type: str, prompt: str) -> str:
        api_key = self.settings.get("gemini_api_key", "").strip()
        model = self.settings.get("gemini_model", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        file_size = file_path.stat().st_size

        # Use inline base64 for smaller images/PDFs (<= 10MB); use Files API for audio/video/large PDFs
        use_inline = file_size <= 10 * 1024 * 1024 and (
            mime_type.startswith("image/") or mime_type == "application/pdf"
        )

        async with httpx.AsyncClient(timeout=240.0) as client:
            if use_inline:
                raw_b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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
                    raise AIProviderError(f"Lỗi Gemini trích xuất tài liệu: {_extract_http_error(resp)}")
                data = resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()

            # Resumable upload to Gemini Files API (ideal for Video/Audio/Large PDF)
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
                # Poll until file processing completes (especially for video)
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

                gen_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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
                    raise AIProviderError(f"Lỗi phân tích media Gemini: {_extract_http_error(gen_resp)}")
                data = gen_resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            finally:
                # Clean up remote temporary file immediately after learning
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
