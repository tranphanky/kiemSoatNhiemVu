#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo ">>> Khởi tạo môi trường Python (.venv) lần đầu..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, docx, openpyxl, pypdf" >/dev/null 2>&1; then
  echo ">>> Đang cài đặt các thư viện cốt lõi..."
  .venv/bin/python -m pip install --prefer-binary -r requirements.txt
fi

if ! .venv/bin/python -c "import marker" >/dev/null 2>&1; then
  echo ">>> Đang cài đặt bộ chuyển đổi datalab-to/marker (tùy chọn)..."
  .venv/bin/python -m pip install --prefer-binary -r requirements-marker.txt || \
    echo "[CẢNH BÁO] Chưa cài được marker-pdf trên phiên bản Python này — hệ thống sẽ tự dùng Gemini PDF-to-Markdown & bộ chuyển đổi tích hợp."
fi

PORT="${PORT:-8000}"
echo ">>> Đang khởi động Siêu Trợ Lý Trạm Y Tế tại http://0.0.0.0:${PORT}"
echo ">>> Truy cập trên máy này: http://localhost:${PORT}"
exec .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
