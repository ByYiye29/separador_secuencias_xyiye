@echo off
REM Arranca Stem Splitter en http://localhost:8000
cd /d "%~dp0"
call .venv\Scripts\activate.bat
start "" http://localhost:8000
uvicorn app:app --host 127.0.0.1 --port 8000 --no-access-log
