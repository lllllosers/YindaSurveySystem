@echo off
setlocal EnableExtensions



set "PYTHON=%~dp0.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo [ERROR] Project virtual environment Python was not found:
    echo %PYTHON%
    exit /b 1
)

"%PYTHON%" "%~dp0build_release.py" %*

set "EXIT_CODE=%ERRORLEVEL%"

echo.

if not "%EXIT_CODE%"=="0" (
    echo [FAILED] Full package build failed.
    echo Review the error above and run again.
) else (
    echo [SUCCESS] Full package build finished.
)

echo.
exit /b %EXIT_CODE%
