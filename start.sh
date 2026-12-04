#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo ">>> Khởi tạo môi trường Python (.venv) lần đầu..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
elif ! .venv/bin/python -c "import marker, pptx" >/dev/null 2>&1; then
  echo ">>> Phát hiện thư viện mới (datalab-to/marker, python-pptx) — đang tự động cập nhật..."
  .venv/bin/pip install -r requirements.txt
fi

PORT="${PORT:-8000}"
echo ">>> Đang khởi động Siêu Trợ Lý Trạm Y Tế tại http://0.0.0.0:${PORT}"
echo ">>> Truy cập trên máy này: http://localhost:${PORT}"
exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
