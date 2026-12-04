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
    echo [INFO] Dependencies unchanged (hash matched), skipping pip install.
)

echo [INFO] Starting Record-and-meme-Bot...
powershell -NoProfile -Command "$p = Start-Process -FilePath '%ROOT_DIR%\.venv\Scripts\python.exe' -ArgumentList '\"%ROOT_DIR%\app\main.py\"' -WorkingDirectory '%ROOT_DIR%' -PassThru; Set-Content -Path '%ROOT_DIR%\data\bot.pid' -Value $p.Id; Write-Host ('[OK] Started bot-core PID=' + $p.Id)"
endlocal
