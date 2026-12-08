@echo off
setlocal
chcp 65001 >nul
title QuickSpeak Backend v2.3.0 (Qwen3-ASR-0.6B BF16)
cd /d "%~dp0"

set "PYTHON="
if exist "..\.venv\Scripts\python.exe" (
    set "PYTHON=..\.venv\Scripts\python.exe"
) else if exist ".venv\Scripts\python.exe" (
    set "PYTHON=.venv\Scripts\python.exe"
) else (
    set "PYTHON=python"
)

"%PYTHON%" download_model.py --model 0.6B --source modelscope
if errorlevel 1 goto :failed

echo 正在启动 QuickSpeak 后端：http://127.0.0.1:8000 （默认 Qwen3-ASR-0.6B BF16）
"%PYTHON%" main.py
if errorlevel 1 goto :failed
exit /b 0

:failed
echo.
echo [错误] QuickSpeak 后端启动失败，请检查上方提示。
pause
exit /b 1
