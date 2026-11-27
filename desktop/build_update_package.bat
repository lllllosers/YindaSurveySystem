@echo off
setlocal EnableExtensions



set "PYTHON=%~dp0.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo [ERROR] Project virtual environment Python was not found:
    echo %PYTHON%
    exit /b 1
)

"%PYTHON%" "%~dp0build_update_package.py" %*

set "EXIT_CODE=%ERRORLEVEL%"

echo.

if not "%EXIT_CODE%"=="0" (
    echo [FAILED] Update package build failed.
) else (
    echo [SUCCESS] Update package build finished.
)

echo.
exit /b %EXIT_CODE%
