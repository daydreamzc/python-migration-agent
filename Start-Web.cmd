@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Python environment is missing. See README.md.
    pause
    exit /b 1
)
echo Python migration workspace: http://127.0.0.1:8014/
if exist "rag_runtime.json" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-RAG.ps1" -Background
".venv\Scripts\python.exe" -B -m uvicorn migration_web:create_app --factory --host 127.0.0.1 --port 8014
if errorlevel 1 pause
