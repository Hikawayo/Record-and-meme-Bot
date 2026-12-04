@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

set "ZIP_FILE=%~1"
if "%ZIP_FILE%"=="" (
    echo ============================================================
    echo   Record-and-meme-Bot Windows One-Click Update
    echo   Usage: Drag and drop a Release ZIP onto scripts\update.bat
    echo ============================================================
    pause
    exit /b 1
)

if not exist "%ZIP_FILE%" (
    echo [ERROR] Release ZIP not found: %ZIP_FILE%
    pause
    exit /b 1
)

set "ROOT_DIR=%~dp0.."
for %%I in ("%ROOT_DIR%") do set "ROOT_DIR=%%~fI"
cd /d "%ROOT_DIR%"

echo [1/6] Stopping running bot-core...
if exist "data\bot.pid" (
    set /p BOT_PID=<"data\bot.pid"
    if not "!BOT_PID!"=="" (
        taskkill /PID !BOT_PID! /F >nul 2>&1
    )
    del /f /q "data\bot.pid" >nul 2>&1
)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*app\main.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 2 /nobreak >nul

echo [2/6] Backing up current app\ to app_backup\ (data\ is NEVER touched)...
if not exist "app_backup" mkdir "app_backup"
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "TS=%%T"
if exist "app" (
    powershell -NoProfile -Command "Copy-Item -Path '%ROOT_DIR%\app' -Destination '%ROOT_DIR%\app_backup\app_%TS%' -Recurse -Force"
    if errorlevel 1 (
        echo [ERROR] Backup failed. Aborting update.
        pause
        exit /b 1
    )
    echo [OK] Backup created: app_backup\app_%TS%
)

echo [3/6] Extracting Release ZIP and replacing app\ (preserving data\)...
set "STAGE_DIR=%TEMP%\rmb_update_%TS%"
if exist "%STAGE_DIR%" rmdir /s /q "%STAGE_DIR%"
powershell -NoProfile -Command "Expand-Archive -Path '%ZIP_FILE%' -DestinationPath '%STAGE_DIR%' -Force"
if errorlevel 1 (
    echo [ERROR] Failed to extract Release ZIP.
    pause
    exit /b 1
)

set "SRC_APP=%STAGE_DIR%\app"
if not exist "%SRC_APP%" (
    for /d %%D in ("%STAGE_DIR%\*") do (
        if exist "%%D\app" set "SRC_APP=%%D\app"
    )
)

if not exist "%SRC_APP%" (
    echo [ERROR] Invalid Release ZIP: missing app\ directory.
    rmdir /s /q "%STAGE_DIR%"
    pause
    exit /b 1
)

if exist "app" rmdir /s /q "app"
powershell -NoProfile -Command "Copy-Item -Path '%SRC_APP%' -Destination '%ROOT_DIR%\app' -Recurse -Force"
if exist "%STAGE_DIR%\config.example.toml" copy /Y "%STAGE_DIR%\config.example.toml" "%ROOT_DIR%\config.example.toml" >nul
rmdir /s /q "%STAGE_DIR%"

echo [4/6] Checking dependency hash (skip pip install if unchanged)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)
for /f "skip=1 delims=" %%H in ('certutil -hashfile "app\requirements.txt" SHA256 ^| findstr /v "CertUtil"') do (
    if not defined NEW_HASH set "NEW_HASH=%%H"
)
set "NEW_HASH=%NEW_HASH: =%"
set "OLD_HASH="
if exist "data\.deps_hash" set /p OLD_HASH=<"data\.deps_hash"

if /i not "%NEW_HASH%"=="%OLD_HASH%" (
    echo [INFO] requirements.txt changed. Updating packages...
    ".venv\Scripts\pip.exe" install -r "app\requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Run scripts\rollback.bat to restore.
        pause
        exit /b 1
    )
    >"data\.deps_hash" echo %NEW_HASH%
) else (
    echo [OK] requirements.txt hash unchanged. Skipped pip install.
)

echo [5/6] Restarting bot-core...
powershell -NoProfile -Command "$p = Start-Process -FilePath '%ROOT_DIR%\.venv\Scripts\python.exe' -ArgumentList '\"%ROOT_DIR%\app\main.py\"' -WorkingDirectory '%ROOT_DIR%' -PassThru; Set-Content -Path '%ROOT_DIR%\data\bot.pid' -Value $p.Id"

echo [6/6] Verifying health endpoint (/api/health/ping)...
set "PORT=8080"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$c = Get-Content -Raw 'data\config.toml' -ErrorAction SilentlyContinue; if ($c -match '(?ms)\[web_admin\].*?port\s*=\s*(\d+)') { $Matches[1] } else { '8080' }"`) do set "PORT=%%P"

set "HEALTH_OK=0"
for /l %%I in (1,1,10) do (
    timeout /t 1 /nobreak >nul
    powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:%PORT%/api/health/ping' -TimeoutSec 2; if ($r.status -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }"
    if !errorlevel! equ 0 (
        set "HEALTH_OK=1"
        goto :health_done
    )
)

:health_done
if "%HEALTH_OK%"=="1" (
    echo [SUCCESS] Update complete and health check passed on port %PORT%!
) else (
    echo [WARNING] Health check did not respond on port %PORT%. You can run scripts\rollback.bat to roll back.
)
pause
endlocal
