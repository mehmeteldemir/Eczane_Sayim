@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo Yerel Kok Sertifikasi hazirlaniyor...
"%PY%" -c "import certs, config; from services.system_service import get_lan_ips; certs.ensure_self_signed_cert(config.SSL_CERT_FILE, config.SSL_KEY_FILE, get_lan_ips())"
if errorlevel 1 (
    echo [HATA] Sertifika uretilemedi.
    pause
    exit /b 1
)

echo Windows Guvenilir Kok Sertifika Deposuna ekleniyor...
certutil -user -addstore Root "certs\sayim_ca.crt"
if errorlevel 1 (
    echo [HATA] Sertifika eklenemedi.
    pause
    exit /b 1
)

echo.
echo [TAMAM] Sayim Yerel Kok Sertifikasi kuruldu!
echo Tarayicinizi kapatip yeniden actiginizda "Guvenli degil" uyarisi kaybolacaktir.
pause
