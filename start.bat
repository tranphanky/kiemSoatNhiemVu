@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv" (
    echo ^>^>^> Dang khoi tao moi truong Python lan dau...
    python -m venv .venv
    .venv\Scripts\pip install --upgrade pip
    .venv\Scripts\pip install -r requirements.txt
) else (
    .venv\Scripts\python -c "import marker, pptx" >nul 2>&1
    if errorlevel 1 (
        echo ^>^>^> Phat hien thu vien moi (datalab-to/marker, python-pptx) - dang tu dong cap nhat...
        .venv\Scripts\pip install -r requirements.txt
    )
)

echo.
echo ============================================================
echo   SIEU TRO LY TRAM Y TE - DANG KHOI DONG...
echo   Mo trinh duyet va truy cap: http://localhost:8000
echo   (Cac may trong mang LAN Tram co the vao qua IP may nay:8000)
echo ============================================================
echo.
start "" "http://localhost:8000"
.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000
pause
