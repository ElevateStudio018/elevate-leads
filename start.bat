@echo off
REM Startar Elevate Leads utan Docker (kraver Python 3.11 eller nyare fran python.org).
REM Anvander SQLite i data\leads.db om du inte satt DATABASE_URL i .env.
chcp 65001 >nul
set PYTHONUTF8=1
cd /d %~dp0

if not exist .venv (
  echo Skapar Python-miljo ...
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
call .venv\Scripts\activate.bat
echo Installerar/uppdaterar paket ...
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m app.cli init
start "" http://localhost:8000
python -m app.cli serve
pause
