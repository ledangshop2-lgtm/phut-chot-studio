@echo off
rem Launch the Gemini Watermark Remover GUI (console window visible - use for debugging).
cd /d "%~dp0"
python app.py %*
pause
