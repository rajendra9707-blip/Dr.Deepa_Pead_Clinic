@echo off
setlocal
cd /d "%~dp0"

rem Use the same patient data as DeepaClinic.exe.
if not defined CLINIC_DATA_DIR set "CLINIC_DATA_DIR=D:\DeepaClinic"
if not exist "%CLINIC_DATA_DIR%\clinic.db" (
    echo Clinic data not found in %CLINIC_DATA_DIR%.
    echo Copy clinic.db there or set CLINIC_DATA_DIR to the clinic data folder.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    where python >nul 2>nul
    if errorlevel 1 (
        where py >nul 2>nul
        if errorlevel 1 (
            echo Python was not found. Install Python 3 and try again.
            pause
            exit /b 1
        )
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo Could not create the application's Python environment.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -c "import PySide6, reportlab" >nul 2>nul
if errorlevel 1 (
    echo Installing application dependencies. Internet access is needed for this first setup.
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Dependency installation failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" main.py
if errorlevel 1 (
    echo The application exited with an error.
    pause
    exit /b 1
)
pause
