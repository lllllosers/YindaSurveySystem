@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not defined YINDA_WEB_CONSOLE_PYTHON (
    set "YINDA_WEB_CONSOLE_PYTHON=build\console-native-venv\Scripts\python.exe"
)
if not exist "%YINDA_WEB_CONSOLE_PYTHON%" (
    echo [ERROR] Console Python not found: "%YINDA_WEB_CONSOLE_PYTHON%"
    goto configuration_error
)
"%YINDA_WEB_CONSOLE_PYTHON%" -c "from PySide6.QtWidgets import QApplication" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python could not load PySide6.QtWidgets: "%YINDA_WEB_CONSOLE_PYTHON%"
    goto configuration_error
)
"%YINDA_WEB_CONSOLE_PYTHON%" "launcher.py" %*
set "result=%errorlevel%"
popd
exit /b %result%

:configuration_error
echo Set YINDA_WEB_CONSOLE_PYTHON to a Python executable in an existing Web console environment.
echo The default is web\build\console-native-venv\Scripts\python.exe.
pause
popd
exit /b 1
