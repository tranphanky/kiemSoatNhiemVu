@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   SIEU TRO LY TRAM Y TE - KHOI DONG HE THONG
echo ============================================================
echo.

REM Tu dong chon Python 3.12 hoac 3.13 neu may co san de tuong thich toi da voi datalab-to/marker
set "PY_CMD="
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.12"
if not defined PY_CMD (
    py -3.13 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3.13"
)
if not defined PY_CMD (
    py -3.11 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3.11"
)
if not defined PY_CMD (
    python -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [LOI] Khong tim thay Python tren may tinh nay!
    echo Vui long cai Python 3.12 tu https://www.python.org/downloads/
    echo Luu y: Tich chon "Add python.exe to PATH" khi cai dat.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Dang tao moi truong ao .venv bang: %PY_CMD%
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [LOI] Khong tao duoc thu muc .venv!
        pause
        exit /b 1
    )
)

for /f "delims=" %%V in ('.venv\Scripts\python.exe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"') do set "VENV_PYVER=%%V"
echo [INFO] Phien ban Python trong .venv: %VENV_PYVER%

REM Buoc 1: Cai cac thu vien cot loi (bat buoc)
.venv\Scripts\python.exe -c "import fastapi, uvicorn, docx, openpyxl, pypdf" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Dang cai dat cac thu vien cot loi...
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\python.exe -m pip install --prefer-binary -r requirements.txt
    if errorlevel 1 (
        echo.
        echo [LOI] Cai dat thu vien cot loi that bai!
        echo Goi y: Hay xoa thu muc .venv va cai Python 3.12 roi chay lai start.bat.
        pause
        exit /b 1
    )
)

REM Buoc 2: Cai dat bo chuyen doi datalab-to/marker tuy chon (khong lam gian doan khoi dong neu Python 3.15 chua co wheel)
.venv\Scripts\python.exe -c "import marker" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Dang kiem tra cai dat datalab-to/marker...
    .venv\Scripts\python.exe -m pip install --prefer-binary -r requirements-marker.txt
    if errorlevel 1 (
        echo.
        echo [CANH BAO] Chua cai duoc datalab-to/marker tren Python %VENV_PYVER% do chua co ban build san cho Windows.
        echo - He thong VAN CHAY BINH THUONG bang bo chuyen doi Excel/Word giai o gop + Gemini PDF-to-Markdown!
        echo - Neu muon dung Marker OCR offline: cai them Python 3.12, xoa thu muc .venv roi chay lai start.bat.
        echo.
    )
)

echo.
echo ============================================================
echo   SIEU TRO LY TRAM Y TE - DANG CHAY TAI:
echo   http://localhost:8000
echo   Cac may trong mang LAN Tram truy cap qua IP-may-nay:8000
echo ============================================================
echo.

start "" "http://localhost:8000"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000

echo.
echo [INFO] Chuong trinh da dung. Nhan phim bat ky de thoat...
pause
