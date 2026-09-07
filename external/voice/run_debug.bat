@echo off
rem OmniVoice Studio launcher WITH console (shows logs / errors)
cd /d "%~dp0"
".venv\Scripts\python.exe" "app.py"
echo.
echo === App da thoat. Nhan phim bat ky de dong. ===
pause >nul
