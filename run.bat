@echo off
REM myAISky 백엔드 서버 실행 (프로젝트 루트에서 실행)
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

echo.
echo   myAISky 실행 중 -^>  http://127.0.0.1:8000
echo   API 문서        -^>  http://127.0.0.1:8000/docs
echo.
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
pause
