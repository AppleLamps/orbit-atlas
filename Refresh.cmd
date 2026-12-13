@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")
set "SNAP=refresh-%RANDOM%-%RANDOM%"
%PY% -m venv .build-env || goto fail
.build-env\Scripts\python.exe -m pip install -r pipeline\requirements-build.txt || goto fail
.build-env\Scripts\python.exe pipeline\build.py "%SNAP%" || goto fail
echo New snapshot in %SNAP%. Original database preserved.
pause
exit /b
:fail
echo Refresh failed. See messages above. Your original snapshot is unchanged.
pause
exit /b 1
