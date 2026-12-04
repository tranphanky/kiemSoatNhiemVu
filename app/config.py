"""Configuration, paths, supported formats, and text utilities."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("TYT_DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
EXPORT_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "knowledge.db"
STATIC_DIR = BASE_DIR / "static"

for _directory in (DATA_DIR, UPLOAD_DIR, EXPORT_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

SUPPORTED_EXTENSIONS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "word": {".docx"},
    "excel": {".xlsx", ".xlsm", ".csv"},
    "text": {".txt", ".md", ".json", ".xml"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff"},
    "audio": {".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"},
    "video": {".mp4", ".mov", ".webm", ".mkv", ".avi"},
}

ALL_SUPPORTED_EXTS: set[str] = set().union(*SUPPORTED_EXTENSIONS.values())

MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".json": "application/json",
    ".xml": "application/xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".tiff": "image/tiff",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}

DEFAULT_SETTINGS: dict[str, str] = {
    "provider": "gemini",
    "gemini_api_key": os.environ.get("GEMINI_API_KEY", ""),
    "gemini_model": "gemini-2.5-flash",
    "gemini_embedding_model": "gemini-embedding-001",
    "openai_api_key": os.environ.get("OPENAI_API_KEY", ""),
    "openai_base_url": "https://api.openai.com/v1",
    "openai_model": "gpt-4o-mini",
    "openai_embedding_model": "text-embedding-3-small",
    "top_k_chunks": "6",
    "chunk_size": "900",
    "chunk_overlap": "150",
    "strict_green_threshold": "0.95",
}

DEFAULT_STATION_PROFILE: dict[str, str] = {
    "parent_agency": "TRUNG TÂM Y TẾ HUYỆN",
    "station_name": "TRẠM Y TẾ XÃ",
    "station_code": "TYT",
    "locality": "Xã ..., Huyện ...",
    "address": "",
    "phone": "",
    "email": "",
    "head_title": "TRƯỞNG TRẠM",
    "head_name": "",
    "population_notes": "",
    "special_notes": "",
}

DOCUMENT_TYPES: dict[str, dict[str, str]] = {
    "cong_van": {
        "label": "Công văn",
        "code": "CV",
        "default_title": "V/v ...",
        "description": "Trao đổi, đề nghị, báo cáo nhanh hoặc phối hợp công tác giữa Trạm Y tế với UBND xã, TTYT huyện và các ban ngành.",
    },
    "ke_hoach": {
        "label": "Kế hoạch triển khai",
        "code": "KH",
        "default_title": "KẾ HOẠCH",
        "description": "Lập kế hoạch tiêm chủng mở rộng, phòng chống dịch bệnh, khám sức khỏe người cao tuổi, truyền thông GDSK...",
    },
    "bao_cao": {
        "label": "Báo cáo",
        "code": "BC",
        "default_title": "BÁO CÁO",
        "description": "Báo cáo tuần/tháng/quý/năm, báo cáo kết quả chiến dịch, báo cáo tình hình dịch bệnh và khám chữa bệnh.",
    },
    "to_trinh": {
        "label": "Tờ trình",
        "code": "TTr",
        "default_title": "TỜ TRÌNH",
        "description": "Đề xuất kinh phí, vật tư y tế, nhân lực hoặc phê duyệt phương án chuyên môn gửi UBND xã / TTYT.",
    },
    "thong_bao": {
        "label": "Thông báo",
        "code": "TB",
        "default_title": "THÔNG BÁO",
        "description": "Thông báo lịch tiêm chủng, lịch trực, lịch khám bệnh BHYT, biện pháp phòng dịch cho người dân & các thôn/ấp.",
    },
    "quyet_dinh": {
        "label": "Quyết định",
        "code": "QĐ",
        "default_title": "QUYẾT ĐỊNH",
        "description": "Quyết định phân công nhiệm vụ, kiện toàn tổ chống dịch, tổ tiêm chủng hoặc ban hành nội quy nội bộ.",
    },
    "bien_ban": {
        "label": "Biên bản họp / giao ban",
        "code": "BB",
        "default_title": "BIÊN BẢN",
        "description": "Biên bản giao ban chuyên môn, kiểm tra an toàn thực phẩm, kiểm kê thuốc hoặc họp triển khai nhiệm vụ.",
    },
}


def detect_file_kind(filename: str) -> str:
    """Return high-level file category from filename extension."""
    ext = Path(filename).suffix.lower()
    for kind, exts in SUPPORTED_EXTENSIONS.items():
        if ext in exts:
            return kind
    return "unknown"


def strip_vietnamese_accents(text: str) -> str:
    """Normalize Vietnamese text by removing diacritics for resilient FTS matching."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", replaced)
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def estimate_tokens(text: str) -> int:
    """Approximate token count for Vietnamese + technical text (~3.2 chars/token)."""
    if not text:
        return 0
    return max(1, int(len(text) / 3.2))
