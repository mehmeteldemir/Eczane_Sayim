@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "NO_PAUSE=0"
for %%A in (%*) do (
    if /i "%%~A"=="--no-pause" set "NO_PAUSE=1"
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
    echo [HATA] Python bulunamadi.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo [1/3] Lint kontrolu (ruff check .)...
"%PY%" %PYARG% -m ruff check .
if errorlevel 1 (
    echo [HATA] Lint kontrolu basarisiz oldu.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo [2/3] Uygulama fabrikasi duman testi...
"%PY%" %PYARG% -c "import app; a = app.create_app(); assert len(a.blueprints) == 10"
if errorlevel 1 (
    echo [HATA] Uygulama fabrikasi duman testi basarisiz oldu.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo [3/3] Test paketi ve kapsam raporu...
"%PY%" %PYARG% -m pytest --cov=. --cov-report=term-missing
if errorlevel 1 (
    echo [HATA] Testler basarisiz oldu.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo.
echo [OK] Tum CI kontrolleri basariyla tamamlandi.
if "%NO_PAUSE%"=="0" pause
exit /b 0
