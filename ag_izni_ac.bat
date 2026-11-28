@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

net session >nul 2>&1
if errorlevel 1 (
    echo Windows Guvenlik Duvari kurali icin Yonetici izni isteniyor...
    set "SELF_BAT=%~f0"
    powershell -NoProfile -Command "Start-Process -FilePath $env:SELF_BAT -Verb RunAs"
    exit /b
)

set "PORT=5000"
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
if defined PY (
    for /f "usebackq delims=" %%P in (`"%PY%" %PYARG% -c "import config; print(config.PORT)" 2^>nul`) do set "PORT=%%P"
)

echo ==================================================
echo   Sayim - Windows Guvenlik Duvari Ag Izni
echo   Port: %PORT% ^(Ozel ve Etki Alani Aglari^)
echo ==================================================

netsh advfirewall firewall delete rule name="Sayim Stok Sunucusu" >nul 2>&1
netsh advfirewall firewall add rule name="Sayim Stok Sunucusu" dir=in action=allow protocol=TCP localport=%PORT% profile=private,domain
if errorlevel 1 (
    echo.
    echo [HATA] Guvenlik duvari kurali eklenemedi.
    pause
    exit /b 1
)

echo.
echo [OK] "Sayim Stok Sunucusu" icin TCP %PORT% gelen baglanti izni verildi.
echo Ayni Wi-Fi/yerel agdaki cihazlardan erisebilirsiniz.
echo.
pause
