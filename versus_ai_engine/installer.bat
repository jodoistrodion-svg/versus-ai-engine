@echo off
setlocal

set "APP_NAME=Versus AI 2.0"
set "EXE_NAME=VersusDesktop.exe"
set "ENGINE_DIR=%~dp0"
if "%ENGINE_DIR:~-1%"=="\" set "ENGINE_DIR=%ENGINE_DIR:~0,-1%"
for %%I in ("%ENGINE_DIR%\..") do set "REPO_ROOT=%%~fI"

set "SRC_DIR=%REPO_ROOT%\dist\VersusDesktop"
set "INSTALL_DIR=%LOCALAPPDATA%\VersusAI"
set "ICO_FILE=%ENGINE_DIR%\versus.ico"

echo ========================================================
echo       VERSUS AI 2.0 -- STANDALONE DESKTOP INSTALLER
echo ========================================================
echo.
echo Target installation path: %INSTALL_DIR%
echo.

if not exist "%SRC_DIR%\%EXE_NAME%" (
    echo [ERROR] Build output not found at: "%SRC_DIR%\%EXE_NAME%"
    echo Please run build_desktop.bat first!
    pause
    exit /b 1
)

echo [1/3] Copying application bundle and 3D promotional icon to LocalAppData...
if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"
xcopy /E /I /Y /Q "%SRC_DIR%\*" "%INSTALL_DIR%\" >nul
if exist "%ICO_FILE%" copy /Y "%ICO_FILE%" "%INSTALL_DIR%\versus.ico" >nul

echo [2/3] Creating Windows Desktop and Start Menu shortcuts with 3D Cyber-V Icon...
set "VBS_SCRIPT=%TEMP%\create_versus_desktop_shortcut.vbs"
(
    echo Set oWS = WScript.CreateObject^("WScript.Shell"^)
    echo sDesktop = oWS.SpecialFolders^("Desktop"^)
    echo Set oLink = oWS.CreateShortcut^(sDesktop ^& "\%APP_NAME%.lnk"^)
    echo oLink.TargetPath = "%INSTALL_DIR%\%EXE_NAME%"
    echo oLink.WorkingDirectory = "%INSTALL_DIR%"
    echo oLink.Description = "Versus AI 2.0 Desktop Application"
    echo oLink.IconLocation = "%INSTALL_DIR%\versus.ico,0"
    echo oLink.Save
    echo sPrograms = oWS.SpecialFolders^("Programs"^)
    echo Set oLink2 = oWS.CreateShortcut^(sPrograms ^& "\%APP_NAME%.lnk"^)
    echo oLink2.TargetPath = "%INSTALL_DIR%\%EXE_NAME%"
    echo oLink2.WorkingDirectory = "%INSTALL_DIR%"
    echo oLink2.Description = "Versus AI 2.0 Desktop Application"
    echo oLink2.IconLocation = "%INSTALL_DIR%\versus.ico,0"
    echo oLink2.Save
) > "%VBS_SCRIPT%"

cscript //nologo "%VBS_SCRIPT%"
del "%VBS_SCRIPT%" >nul 2>&1

echo [3/3] Registration complete!
echo.
echo ========================================================
echo  INSTALLATION COMPLETED SUCCESSFULLY!
echo  Executable installed to: %INSTALL_DIR%\%EXE_NAME%
echo  Shortcut created on Desktop: %USERPROFILE%\Desktop\%APP_NAME%.lnk
echo ========================================================
echo.

endlocal
