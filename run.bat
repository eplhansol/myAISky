@echo off
REM myAISky FastAPI 서버 실행
REM   더블클릭하면 가상환경 준비 → 라이브러리 설치 → 서버 실행 → 브라우저 열기까지 한 번에 한다.
REM   포트를 바꾸려면:  run.bat 8010
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

REM 1) 파이썬 확인
where python >nul 2>&1
if errorlevel 1 (
  echo [오류] 파이썬을 찾을 수 없습니다. https://www.python.org 에서 설치한 뒤 다시 실행하세요.
  pause
  exit /b 1
)

REM 2) 가상환경(.venv) 만들기 - 처음 한 번만
if not exist ".venv\Scripts\python.exe" (
  echo [준비] 가상환경을 만드는 중...
  python -m venv .venv
  if errorlevel 1 (
    echo [오류] 가상환경을 만들지 못했습니다.
    pause
    exit /b 1
  )
)
set "PY=.venv\Scripts\python.exe"

REM 3) 라이브러리 설치 - requirements.txt 가 바뀌었을 때만
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
  echo [준비] 라이브러리를 설치하는 중... ^(fastapi, uvicorn, requests, pydantic^)
  "%PY%" -m pip install -q --disable-pip-version-check -r requirements.txt
  if errorlevel 1 (
    echo [오류] 라이브러리 설치에 실패했습니다. 인터넷 연결을 확인하세요.
    pause
    exit /b 1
  )
  copy /y requirements.txt ".venv\requirements.installed" >nul
)

REM 4) 서버가 뜰 즈음 브라우저 열기
start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:%PORT%'"

echo.
echo   myAISky 실행 중 -^>  http://127.0.0.1:%PORT%
echo   API 문서        -^>  http://127.0.0.1:%PORT%/docs
echo   끄려면 이 창에서 Ctrl+C
echo.
"%PY%" -m uvicorn backend.main:app --reload --host 127.0.0.1 --port %PORT%

pause
