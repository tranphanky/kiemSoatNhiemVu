@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   CAI DAT PYTHON 3.12 + DATALAB-TO/MARKER (1 CHAM)
echo ============================================================
echo.

py -3.12 -c "print('PY_READY_OK')" 2>nul | findstr /B /C:"PY_READY_OK" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Dang tai va cai Python 3.12 qua trinh quan ly py...
    py install 3.12
    if errorlevel 1 (
        echo.
        echo [LOI] Khong tu tai duoc Python 3.12 qua lenh "py install 3.12".
        echo Ban vui long tai truc tiep Python 3.12 tai:
        echo https://www.python.org/downloads/release/python-31210/
        pause
        exit /b 1
    )
)

py -3.12 -c "print('PY_READY_OK')" 2>nul | findstr /B /C:"PY_READY_OK" >nul 2>&1
if errorlevel 1 (
    echo [LOI] Chua nhan dien duoc Python 3.12 sau khi cai. Hay dong cua so nay va chay lai.
    pause
    exit /b 1
)

if exist ".venv" (
    echo [INFO] Dang lam sach thu muc .venv cu de chuyen sang Python 3.12...
    rmdir /s /q ".venv"
)

echo [INFO] Da san sang Python 3.12! Dang khoi chay start.bat de cai dat day du Marker...
call "%~dp0start.bat"
