@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 atlas.py --web
) else (
  python atlas.py --web
)
if errorlevel 1 pause
