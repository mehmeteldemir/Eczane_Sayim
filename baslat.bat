@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "PY="
set "PYARG="
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -c "import sys" >nul 2>&1
        if not errorlevel 1 (
            set "PY=py"
            set "PYARG=-3"
        )
    )
)
if not defined PY (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
)

if not defined PY (
    echo [HATA] Python bulunamadi.
    echo Lutfen once "kurulum.bat" dosyasini calistirin.
    pause
    exit /b 1
)

"%PY%" %PYARG% -c "import flask, waitress" >nul 2>&1
if errorlevel 1 (
    echo [HATA] Gerekli kutuphaneler yuklu degil ^(flask / waitress^).
    echo Lutfen once "kurulum.bat" dosyasini calistirin.
    pause
    exit /b 1
)

set "PORT=5000"
for /f "usebackq delims=" %%P in (`"%PY%" %PYARG% -c "import config; print(config.PORT)" 2^>nul`) do set "PORT=%%P"

echo ==================================================
echo   Sayim - Eczane ve Medikal Stok Sayim Sistemi
echo   Port: %PORT%
echo ==================================================
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:%PORT%"
"%PY%" %PYARG% app.py
pause
