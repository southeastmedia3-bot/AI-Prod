@echo off
setlocal
cd /d "%~dp0"
set "PROJECT_ROOT=%~dp0"
set "PYTHONPATH=%PROJECT_ROOT%\src;%PYTHONPATH%"

if exist "%PROJECT_ROOT%\.venv\Scripts\python.exe" (
  "%PROJECT_ROOT%\.venv\Scripts\python.exe" -m ai_production_pipeline_studio
  exit /b %ERRORLEVEL%
)

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -m ai_production_pipeline_studio
  exit /b %ERRORLEVEL%
)

where python >nul 2>nul
if not errorlevel 1 (
  python -m ai_production_pipeline_studio
  exit /b %ERRORLEVEL%
)

echo.
echo Unable to launch StudioGraph AI VFX.
echo No active project virtual environment was found and no Python launcher is available on PATH.
echo Project root: %PROJECT_ROOT%
@echo on
pause
exit /b 1
