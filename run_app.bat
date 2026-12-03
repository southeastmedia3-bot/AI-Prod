@echo off
cd /d "%~dp0"

where python >nul 2>nul
if not errorlevel 1 (
  python blender_studio_app.py
  exit /b %errorlevel%
)

where py >nul 2>nul
if not errorlevel 1 (
  py -3 blender_studio_app.py
  exit /b %errorlevel%
)

where python3 >nul 2>nul
if not errorlevel 1 (
  python3 blender_studio_app.py
  exit /b %errorlevel%
)

echo.
echo Could not launch app. Make sure Python 3 is installed and available as "python", "python3", or via the Windows "py" launcher.
pause
exit /b 1
