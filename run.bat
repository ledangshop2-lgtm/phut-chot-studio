@echo off
rem === Launch PHUT CHOT with the Python that actually has the deps ===
cd /d "%~dp0"

rem Real Store-Python executable (verified working), NOT the alias that can open the Store.
set "PY=C:\Users\ledan\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0\python.exe"
if not exist "%PY%" set "PY=python"

echo Khoi dong bang: %PY%
echo.
"%PY%" -m app.main %*

echo.
echo ============================================================
echo App da dong. Neu co loi mau do o tren, chup man hinh gui minh.
echo ============================================================
pause
