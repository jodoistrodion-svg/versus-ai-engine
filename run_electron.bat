@echo off
setlocal
cd /d "%~dp0desktop_electron"
start "" "node_modules\electron\dist\electron.exe" .
endlocal
