@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   SIEU TRO LY TRAM Y TE - KHOI DONG HE THONG
echo ============================================================
echo.

REM 1. Tim phien ban Python thuc su chay duoc (uu tien 3.12 / 3.13 cho datalab-to/marker)
set "PY_CMD="
call :try_python "py -3.12"
if not defined PY_CMD call :try_python "py -3.13"
if not defined PY_CMD call :try_python "py -3.11"
if not defined PY_CMD call :try_python "py -3.14"
if not defined PY_CMD call :try_python "python"
if not defined PY_CMD call :try_python "py"

if not defined PY_CMD (
    echo [LOI] Khong tim thay ban Python nao hoat dong tren may tinh nay!
    echo Vui long cai Python 3.12 tu: https://www.python.org/downloads/
    echo Luu y: Tich chon "Add python.exe to PATH" khi cai dat.
    pause
    exit /b 1
)

REM 2. Tao moi truong ao .venv (xoa .venv loi neu khong co python.exe)
if not exist ".venv\Scripts\python.exe" (
    if exist ".venv" rmdir /s /q ".venv"
    echo [INFO] Dang tao moi truong ao .venv bang: %PY_CMD%
    %PY_CMD% -m venv .venv
)

if not exist ".venv\Scripts\python.exe" (
    echo [LOI] Khong tao duoc .venv\Scripts\python.exe bang lenh: %PY_CMD%
    echo Vui long kiem tra lai ban cai dat Python tren may.
    pause
    exit /b 1
)

set "VENV_PY=.venv\Scripts\python.exe"
set "VENV_MAJOR=3"
set "VENV_MINOR=12"
for /f "tokens=1,2 delims=." %%A in ('"%VENV_PY%" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"') do (
    set "VENV_MAJOR=%%A"
    set "VENV_MINOR=%%B"
)
echo [INFO] Python trong .venv: %VENV_MAJOR%.%VENV_MINOR%

REM 3. Cai dat cac thu vien cot loi (luon thanh cong nhanh)
"%VENV_PY%" -c "import fastapi, uvicorn, docx, openpyxl, pypdf, bs4, markdownify" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Dang cai dat cac thu vien cot loi...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install --prefer-binary -r requirements.txt
    if errorlevel 1 (
        echo.
        echo [LOI] Cai dat thu vien cot loi that bai!
        echo Goi y: Chay tep cai_dat_marker_py312.bat de cai Python 3.12 chuan.
        pause
        exit /b 1
    )
)

REM 4. Cai dat datalab-to/marker tuy chon (chi cai tren Python 3.10 - 3.13 co san wheel)
"%VENV_PY%" -c "import marker" >nul 2>&1
if errorlevel 1 (
    if %VENV_MINOR% LEQ 13 (
        echo [INFO] Dang cai dat bo chuyen doi datalab-to/marker...
        "%VENV_PY%" -m pip install --prefer-binary -r requirements-marker.txt
        if errorlevel 1 (
            echo [CANH BAO] Chua cai duoc datalab-to/marker - he thong se dung Gemini PDF-to-Markdown.
        )
    ) else (
        echo [INFO] Python %VENV_MAJOR%.%VENV_MINOR% chua co wheel san cho Marker offline.
        echo [INFO] He thong dang dung bo giai o gop Excel/Word + Gemini PDF-to-Markdown!
        echo [INFO] Neu muon cai them Marker offline: chay tep cai_dat_marker_py312.bat.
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
"%VENV_PY%" -m uvicorn app.main:app --host 0.0.0.0 --port 8000

echo.
echo [INFO] Chuong trinh da dung. Nhan phim bat ky de thoat...
pause
exit /b 0

:try_python
set "CANDIDATE=%~1"
%CANDIDATE% -c "import sys; print('PY_READY_OK')" 2>nul | findstr /B /C:"PY_READY_OK" >nul 2>&1
if not errorlevel 1 set "PY_CMD=%CANDIDATE%"
exit /b 0
