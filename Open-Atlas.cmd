@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m orbit_atlas --web
) else (
  python -m orbit_atlas --web
)
if errorlevel 1 pause
