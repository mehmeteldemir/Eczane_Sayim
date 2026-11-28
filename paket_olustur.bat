@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "AUTO_MODE=0"
set "DO_OFFLINE=0"
set "INCLUDE_DB=1"

for %%A in (%*) do (
    if /i "%%~A"=="--auto" set "AUTO_MODE=1"
    if /i "%%~A"=="--offline" set "DO_OFFLINE=1"
)

echo ==================================================
echo   Sayim - Tasinabilir Kurulum Paketi Olusturucu
echo ==================================================
echo.

if "%AUTO_MODE%"=="0" (
    set "ANS_DB=E"
    set /p "ANS_DB=Hazir urun kataloglu veritabani ^(sayim.db^) pakete dahil edilsin mi? [E/h] ^(Varsayilan E^): "
    if /i "%ANS_DB%"=="h" set "INCLUDE_DB=0"

    if "%DO_OFFLINE%"=="0" (
        set "ANS_OFF=H"
        set /p "ANS_OFF=Internetsiz bilgisayarlar icin offline paketler ^(paketler/^) indirilsin mi? [e/H] ^(Varsayilan H^): "
        if /i "%ANS_OFF%"=="e" set "DO_OFFLINE=1"
    )
)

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
    echo [HATA] Paketleme icin Python bulunamadi.
    if "%AUTO_MODE%"=="0" pause
    exit /b 1
)

set "STAGE=%TEMP%\Sayim_Paket_Stage"
set "OUT_ZIP=%CD%\Sayim_Kurulum_Paketi.zip"

if exist "%STAGE%" rmdir /s /q "%STAGE%"
mkdir "%STAGE%"

if "%DO_OFFLINE%"=="1" (
    echo [1/3] Offline Python paketleri indiriliyor...
    mkdir "%STAGE%\paketler"
    "%PY%" %PYARG% -m pip download -r requirements.txt -d "%STAGE%\paketler"
    if errorlevel 1 (
        echo [HATA] Offline paketler indirilemedi.
        if exist "%STAGE%" rmdir /s /q "%STAGE%"
        if "%AUTO_MODE%"=="0" pause
        exit /b 1
    )
) else (
    echo [1/3] Standart cevrimici kurulum paketi hazirlaniyor...
)

echo [2/3] Uretim dosyalari hazirlaniyor...
set "SAYIM_SRC=%CD%"
set "SAYIM_STAGE=%STAGE%"
set "SAYIM_ZIP=%OUT_ZIP%"
set "SAYIM_INCLUDE_DB=%INCLUDE_DB%"

"%PY%" %PYARG% -c "import os, shutil, sqlite3, zipfile; src=os.environ['SAYIM_SRC']; stg=os.environ['SAYIM_STAGE']; out_zip=os.environ['SAYIM_ZIP']; inc_db=os.environ.get('SAYIM_INCLUDE_DB')=='1'; files=['app.py','api_count.py','api_its.py','api_pharmacies.py','api_products.py','api_report.py','api_sessions.py','api_stock.py','common.py','config.py','db.py','events.py','gs1.py','tray_app.py','reset.admin.py','requirements.txt','sayim_config.ini','sayim_config.ini.example','kurulum.bat','baslat.bat','baslat_tepsi.bat','ag_izni_ac.bat','KURULUM_REHBERI.md','KULLANIM_KILAVUZU.md','ornek_stok.xlsx']; [shutil.copy2(os.path.join(src,f), os.path.join(stg,f)) for f in files if os.path.isfile(os.path.join(src,f))]; [shutil.copytree(os.path.join(src,d), os.path.join(stg,d), dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__','*.pyc')) for d in ('templates','static') if os.path.isdir(os.path.join(src,d))]; db_src=os.path.join(src,'sayim.db'); (sqlite3.connect(db_src).execute('PRAGMA wal_checkpoint(TRUNCATE)').connection.close(), shutil.copy2(db_src, os.path.join(stg,'sayim.db'))) if (inc_db and os.path.isfile(db_src)) else None; tmp_zip=out_zip+'.tmp'; zf=zipfile.ZipFile(tmp_zip,'w',zipfile.ZIP_DEFLATED); zf.writestr('uploads/',''); zf.writestr('backups/',''); [zf.write(os.path.join(r,fn), os.path.relpath(os.path.join(r,fn), stg)) for r,_,fns in os.walk(stg) for fn in fns]; zf.close(); os.replace(tmp_zip, out_zip); mb=os.path.getsize(out_zip)/(1024*1024); print(f'[3/3] Paket olusturuldu: {out_zip} ({mb:.2f} MB)')"

if errorlevel 1 (
    echo [HATA] Paket olusturulurken hata olustu.
    if exist "%STAGE%" rmdir /s /q "%STAGE%"
    if "%AUTO_MODE%"=="0" pause
    exit /b 1
)

if exist "%STAGE%" rmdir /s /q "%STAGE%"
echo.
echo [OK] Islem tamamlandi. ZIP dosyasini yeni bilgisayara kopyalayip cikartin.
if "%AUTO_MODE%"=="0" pause
