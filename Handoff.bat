@echo off
setlocal
if exist "%~dp0runtime\python.exe" goto portable
where python.exe >nul 2>nul
if errorlevel 1 goto launcher
python.exe "%~dp0handoff.py" %*
exit /b %errorlevel%
:portable
"%~dp0runtime\python.exe" "%~dp0handoff.py" %*
exit /b %errorlevel%
:launcher
py.exe -3 "%~dp0handoff.py" %*
exit /b %errorlevel%
