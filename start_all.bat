@echo off
setlocal

REM 1. Move to project root directory
cd /d "%~dp0"

REM 2. Load APP_HOST and APP_PORT from .env if present
set "APP_HOST=127.0.0.1"
set "APP_PORT=8000"
if exist ".env" call :load_env

echo [1/5] Working directory: %CD%
echo [1/5] Target URL: http://%APP_HOST%:%APP_PORT%

REM 3. Verify required project files exist
if not exist "requirements.txt" (
    echo [ERROR] requirements.txt not found in %CD%.
    goto :fail
)
if not exist "app\main.py" (
    echo [ERROR] app\main.py not found in %CD%.
    goto :fail
)

REM 4. Detect working Python 3.10+ interpreter (python or py -3)
set "SYS_PYTHON="
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" > nul 2>&1
if not errorlevel 1 (
    set "SYS_PYTHON=python"
    goto :python_found
)

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" > nul 2>&1
if not errorlevel 1 (
    set "SYS_PYTHON=py -3"
    goto :python_found
)

echo [ERROR] Python 3.10+ was not found in PATH.
echo         Please install Python 3.10+ and check "Add python.exe to PATH".
goto :fail

:python_found
echo [2/5] Found system Python: %SYS_PYTHON%

REM 5. Create virtual environment .venv if missing
if not exist ".venv\Scripts\python.exe" (
    echo [3/5] Creating virtual environment .venv...
    %SYS_PYTHON% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment .venv.
        goto :fail
    )
) else (
    echo [3/5] Existing .venv detected.
)

REM 6. Install dependencies if fastapi or uvicorn is missing
".venv\Scripts\python.exe" -c "import fastapi, uvicorn" > nul 2>&1
if errorlevel 1 (
    echo [4/5] Installing dependencies from requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        goto :fail
    )
) else (
    echo [4/5] Dependencies are already installed.
)

REM 7. Launch FastAPI server in a dedicated window (cmd /k keeps logs visible)
echo [5/5] Starting FastAPI server...
start "Consistent-Hash-Server" cmd /k ".venv\Scripts\python.exe -m uvicorn app.main:app --host %APP_HOST% --port %APP_PORT%"

REM 8. Wait briefly for startup and open default browser
ping -n 4 127.0.0.1 > nul
start "" "http://%APP_HOST%:%APP_PORT%"
echo [OK] Simulator launched at http://%APP_HOST%:%APP_PORT%
echo      Run stop_all.bat to stop the server.
ping -n 3 127.0.0.1 > nul
exit /b 0

:load_env
for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="APP_HOST" set "APP_HOST=%%B"
    if /i "%%A"=="APP_PORT" set "APP_PORT=%%B"
)
exit /b 0

:fail
echo.
echo [FAILED] Startup aborted. Review the error message above.
pause
exit /b 1