@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

set "ROOT_DIR=%~dp0.."
for %%I in ("%ROOT_DIR%") do set "ROOT_DIR=%%~fI"
cd /d "%ROOT_DIR%"

if not exist "data" mkdir "data"
if not exist "data\config.toml" (
    if exist "config.example.toml" (
        copy /Y "config.example.toml" "data\config.toml" >nul
        echo [INFO] Initialized data\config.toml from config.example.toml
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Python 3.11+ is required and must be on PATH.
        pause
        exit /b 1
    )
)

for /f "skip=1 delims=" %%H in ('certutil -hashfile "app\requirements.txt" SHA256 ^| findstr /v "CertUtil"') do (
    if not defined CUR_HASH set "CUR_HASH=%%H"
)
set "CUR_HASH=%CUR_HASH: =%"

set "OLD_HASH="
if exist "data\.deps_hash" set /p OLD_HASH=<"data\.deps_hash"

if /i not "%CUR_HASH%"=="%OLD_HASH%" (
    echo [INFO] Dependency manifest changed. Installing prebuilt wheels...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\pip.exe" install -r "app\requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
    >"data\.deps_hash" echo %CUR_HASH%
) else (
    echo [INFO] Dependencies unchanged ^(hash matched^), skipping pip install.
)

echo [INFO] Stopping any previous bot-core instance...
if exist "data\bot.pid" (
    set /p OLD_PID=<"data\bot.pid"
    if not "!OLD_PID!"=="" taskkill /PID !OLD_PID! /T /F >nul 2>&1
    del /f /q "data\bot.pid" >nul 2>&1
)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'app[\\/]main\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

set "PORT=8080"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$c = Get-Content -Raw 'data\config.toml' -ErrorAction SilentlyContinue; if ($c -match '(?ms)\[web_admin\][^\[]*?port\s*=\s*(\d+)') { $Matches[1] } else { '8080' }"`) do set "PORT=%%P"
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { $proc = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($proc -and $proc.ProcessName -like 'python*') { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue } }"

echo [INFO] Starting Record-and-meme-Bot on http://127.0.0.1:%PORT% ...
echo [INFO] Keep this window open. Press Ctrl+C to stop.
echo.

".venv\Scripts\python.exe" "app\main.py"
set "EXIT_CODE=%errorlevel%"
echo.
echo [INFO] Record-and-meme-Bot exited with code %EXIT_CODE%.
pause
endlocal
