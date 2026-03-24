@echo off
setlocal
cd /d "%~dp0"

if not exist ".env" (
    echo .env not found. Run setup.bat first.
    pause
    exit /b 1
)

where python >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_CMD=python"
) else (
    where py >nul 2>nul
    if %errorlevel%==0 (
        set "PYTHON_CMD=py -3"
    ) else (
        echo Python not found. Install Python 3 and try again.
        pause
        exit /b 1
    )
)

echo Starting Twiboost Shop Bot...
call %PYTHON_CMD% main.py
echo.
echo Bot process finished.
pause
