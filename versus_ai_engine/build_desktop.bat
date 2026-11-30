@echo off
setlocal enabledelayedexpansion

echo ========================================================
echo        VERSUS AI 2.0 -- AUTOMATED COMPILER ^& BUILDER
echo ========================================================
echo.

set "ENGINE_DIR=%~dp0"
if "%ENGINE_DIR:~-1%"=="\" set "ENGINE_DIR=%ENGINE_DIR:~0,-1%"
for %%I in ("%ENGINE_DIR%\..") do set "REPO_ROOT=%%~fI"
cd /d "%REPO_ROOT%"

echo [1/3] Checking build environment...
python -c "import PyInstaller, webview, fastapi, uvicorn, psutil; print('All core build modules OK!')"
if %errorlevel% neq 0 (
    echo [ERROR] Required modules missing!
    exit /b 1
)

echo.
echo [2/3] Compiling binary application bundle with PyInstaller...
python -m PyInstaller --noconfirm --clean "versus_ai_engine\VersusDesktop.spec"
if %errorlevel% neq 0 (
    echo [ERROR] PyInstaller compilation failed!
    exit /b %errorlevel%
)

echo.
echo [3/3] Verifying standalone distribution package...
set "DIST_EXE=dist\VersusDesktop\VersusDesktop.exe"
if exist "%DIST_EXE%" (
    echo.
    echo ========================================================
    echo  SUCCESS: Binary compiled successfully!
    echo  Executable: %CD%\%DIST_EXE%
    echo ========================================================
) else (
    echo [ERROR] Executable not found at %DIST_EXE%!
    exit /b 1
)

endlocal
