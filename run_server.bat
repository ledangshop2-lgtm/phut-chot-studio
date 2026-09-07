@echo off
rem === PHUT CHOT: engine that is controlled from the phone PWA ===
cd /d "%~dp0"
set "PY=C:\Users\ledan\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0\python.exe"
if not exist "%PY%" set "PY=python"

echo Khoi dong PHUT CHOT remote bang: %PY%
echo.
"%PY%" -m app.server %*

echo.
echo ============================================================
echo Server da dung. Neu co loi mau do o tren, chup man hinh gui minh.
echo ============================================================
pause
