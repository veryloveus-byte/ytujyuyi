@echo off
setlocal
cd /d "%~dp0"

echo [1/4] Checking Python...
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

echo [2/4] Creating .env if needed...
if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo Created .env from .env.example
    ) else (
        echo .env.example not found. Create .env manually.
    )
) else (
    echo .env already exists.
)

echo [3/4] Installing requirements...
call %PYTHON_CMD% -m pip install -r requirements.txt
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

echo [4/4] Setup complete.
echo Fill BOT_TOKEN and TWIBOOST_API_KEY in .env before starting the bot.
pause
