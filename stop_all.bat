@echo off
setlocal

REM 1. Move to project root and load port from .env if present
cd /d "%~dp0"
set "APP_PORT=8000"
if exist ".env" call :load_env

REM 2. Terminate server console window by title
taskkill /FI "WINDOWTITLE eq Consistent-Hash-Server*" /T /F > nul 2>&1

REM 3. Clean up any remaining process listening on APP_PORT
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":%APP_PORT% " ^| findstr "LISTENING"') do (
    echo [INFO] Stopping process on port %APP_PORT% ^(PID %%P^)...
    taskkill /PID %%P /T /F > nul 2>&1
)

echo [OK] Consistent-Hash-Server stopped.
ping -n 2 127.0.0.1 > nul
exit /b 0

:load_env
for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="APP_PORT" set "APP_PORT=%%B"
)
exit /b 0