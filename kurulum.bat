@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo   Sayim - Kurulum Sihirbazi
echo ==================================================
echo.

set "SYS_PY="
set "SYS_PYARG="

where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 (
        set "SYS_PY=py"
        set "SYS_PYARG=-3"
    )
)

if not defined SYS_PY (
    where python >nul 2>&1
    if not errorlevel 1 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "SYS_PY=python"
    )
)

if not defined SYS_PY (
    echo [HATA] Python 3.10 veya uzeri bulunamadi.
    echo.
    echo Lutfen su adresten Python 3.12 indirin ve kurun:
    echo   https://www.python.org/downloads/
    echo.
    echo ONEMLI: Kurulum ekraninin en altindaki
    echo   "Add python.exe to PATH" kutucugunu MUTLAKA isaretleyin!
    echo.
    pause
    exit /b 1
)

for /f "usebackq delims=" %%V in (`"%SYS_PY%" %SYS_PYARG% -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')"`) do set "PY_VER=%%V"
echo [1/5] Sistem Python bulundu: %PY_VER%

if not exist "venv\Scripts\python.exe" (
    echo [2/5] Sanal ortam olusturuluyor ^(venv^)...
    "%SYS_PY%" %SYS_PYARG% -m venv "venv"
    if errorlevel 1 (
        echo [HATA] Sanal ortam ^(venv^) olusturulamadi.
        pause
        exit /b 1
    )
) else (
    echo [2/5] Mevcut sanal ortam ^(venv^) kullaniliyor.
)

set "VENV_PY=venv\Scripts\python.exe"

set "HAS_WHEELS=0"
if exist "paketler" (
    dir /b "paketler\*.whl" >nul 2>&1
    if not errorlevel 1 set "HAS_WHEELS=1"
)

if "%HAS_WHEELS%"=="1" (
    echo [3/5] Cevrimdisi paketler yukleniyor ^(paketler klasorunden^)...
    "%VENV_PY%" -m pip install --no-index --find-links="paketler" -r requirements.txt
) else (
    echo [3/5] Kutuphaneler internet uzerinden yukleniyor...
    "%VENV_PY%" -m pip install --upgrade pip >nul 2>&1
    "%VENV_PY%" -m pip install -r requirements.txt
)

if errorlevel 1 (
    echo.
    echo [HATA] Kutuphane kurulumu basarisiz oldu.
    echo Internet baglantinizi veya paketler klasorunu kontrol edin.
    pause
    exit /b 1
)

if not exist "sayim_config.ini" (
    if exist "sayim_config.ini.example" (
        copy /y "sayim_config.ini.example" "sayim_config.ini" >nul
        echo [BILGI] Varsayilan sayim_config.ini dosyasi olusturuldu.
    )
)

echo [4/5] Veritabani hazirlaniyor ve indeksleniyor...
"%VENV_PY%" -c "import db; db.init_db()"
if errorlevel 1 (
    echo [HATA] Veritabani baslatilamadi.
    pause
    exit /b 1
)

echo [5/5] Kurulum dogrulaniyor...
"%VENV_PY%" -c "import flask, waitress, werkzeug, pandas, openpyxl, requests, cheroot, cryptography, qrcode, fpdf, defusedxml, PIL; print('[OK] Tum kutuphaneler dogrulandi.')"
if errorlevel 1 (
    echo [HATA] Kutuphane dogrulamasi basarisiz oldu.
    pause
    exit /b 1
)

echo.
echo ==================================================
echo   Kurulum basariyla tamamlandi!
echo ==================================================
echo.
echo   Baslatma Secenekleri:
echo     1^) baslat_tepsi.bat  ^(Onerilen - Sistem tepsisinde sessiz calisir^)
echo     2^) baslat.bat        ^(Konsol penceresi acik calisir^)
echo.
echo   Ayni agdaki telefon/tabletlerden erisim icin:
echo     - ag_izni_ac.bat dosyasini calistirip guvenlik duvari izni verin.
echo.
pause
