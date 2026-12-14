@echo off
REM Startar Elevate Leads med PostgreSQL i Docker (kraver Docker Desktop).
cd /d %~dp0
docker compose up -d --build
if errorlevel 1 (
  echo Docker kunde inte starta. Ar Docker Desktop igang?
  pause
  exit /b 1
)
echo Vantar pa att appen ska starta ...
timeout /t 8 >nul
start "" http://localhost:8000
echo Klart. Stoppa med:  docker compose down   (datan sparas)
pause
