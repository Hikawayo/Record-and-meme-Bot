@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

set "ROOT_DIR=%~dp0.."
for %%I in ("%ROOT_DIR%") do set "ROOT_DIR=%%~fI"
cd /d "%ROOT_DIR%"

if not exist "app_backup" (
    echo [ERROR] No app_backup\ directory found.
    pause
    exit /b 1
)

for /f "delims=" %%B in ('dir /b /ad /o-n "app_backup\app_*" 2^>nul') do (
    if not defined LATEST_BACKUP set "LATEST_BACKUP=%%B"
)

if not defined LATEST_BACKUP (
    echo [ERROR] No backup snapshots found in app_backup\.
    pause
    exit /b 1
)

echo [INFO] Rolling back to app_backup\%LATEST_BACKUP% (data\ is untouched)...
if exist "data\bot.pid" (
    set /p BOT_PID=<"data\bot.pid"
    if not "!BOT_PID!"=="" taskkill /PID !BOT_PID! /F >nul 2>&1
    del /f /q "data\bot.pid" >nul 2>&1
)
timeout /t 2 /nobreak >nul

if exist "app" rmdir /s /q "app"
powershell -NoProfile -Command "Copy-Item -Path '%ROOT_DIR%\app_backup\%LATEST_BACKUP%' -Destination '%ROOT_DIR%\app' -Recurse -Force"
echo [OK] Restored app\ from %LATEST_BACKUP%.
call "%ROOT_DIR%\scripts\start.bat"
pause
endlocal
