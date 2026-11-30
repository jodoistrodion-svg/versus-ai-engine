@echo off
cd /d "%~dp0\.."
if exist "D:\Apps\python\python.exe" (
    "D:\Apps\python\python.exe" scripts\auth_wizard.py %*
) else (
    python scripts\auth_wizard.py %*
)
pause
