@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "PY="
set "PYW="
if exist "venv\Scripts\pythonw.exe" (
    set "PY=venv\Scripts\python.exe"
    set "PYW=venv\Scripts\pythonw.exe"
)
if not defined PYW if exist ".venv\Scripts\pythonw.exe" (
    set "PY=.venv\Scripts\python.exe"
    set "PYW=.venv\Scripts\pythonw.exe"
)
if not defined PYW (
    where pythonw >nul 2>&1
    if not errorlevel 1 (
        set "PY=python"
        set "PYW=pythonw"
    )
)

if not defined PYW (
    echo [HATA] Python ortam kurulumu bulunamadi.
    echo Lutfen once "kurulum.bat" dosyasini calistirin.
    pause
    exit /b 1
)

"%PY%" -c "import flask, waitress" >nul 2>&1
if errorlevel 1 (
    echo [HATA] Gerekli Python paketleri yuklu degil ^(flask / waitress^).
    echo Lutfen once "kurulum.bat" dosyasini calistirin.
    pause
    exit /b 1
)

start "" "%PYW%" tray_app.py
