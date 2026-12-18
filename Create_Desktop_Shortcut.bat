@echo off
setlocal
title Create Meroshare AutoPilot Desktop Shortcut

echo ========================================================
echo            MEROSHARE AUTOPILOT - DESKTOP ICON
echo ========================================================
echo.

set "BASE_DIR=%~dp0"
if "%BASE_DIR:~-1%"=="\" set "BASE_DIR=%BASE_DIR:~0,-1%"

set "TARGET_BAT=%BASE_DIR%\Start_Meroshare_AutoPilot.bat"
if not exist "%TARGET_BAT%" set "TARGET_BAT=%BASE_DIR%\start_dashboard.bat"

set "ICON_FILE=%BASE_DIR%\assets\meroshare_autopilot.ico"
if not exist "%ICON_FILE%" set "ICON_FILE=%BASE_DIR%\meroshare-bot-master\assets\meroshare_autopilot.ico"

if not exist "%TARGET_BAT%" (
    echo [ERROR] Could not locate launcher batch file in: %BASE_DIR%
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$desktop = [Environment]::GetFolderPath('Desktop');" ^
    "$lnkPath = Join-Path $desktop 'Meroshare AutoPilot.lnk';" ^
    "$ws = New-Object -ComObject WScript.Shell;" ^
    "$sc = $ws.CreateShortcut($lnkPath);" ^
    "$sc.TargetPath = '%TARGET_BAT%';" ^
    "$sc.WorkingDirectory = '%BASE_DIR%';" ^
    "$sc.Description = 'Meroshare AutoPilot - Multi-Account IPO Automation Suite';" ^
    "$sc.WindowStyle = 1;" ^
    "if (Test-Path '%ICON_FILE%') { $sc.IconLocation = '%ICON_FILE%,0' };" ^
    "$sc.Save();" ^
    "Write-Host '[OK] Desktop shortcut created at:' $lnkPath"

if %ERRORLEVEL% EQU 0 (
    echo.
    echo You can now launch Meroshare AutoPilot directly from your Desktop!
) else (
    echo.
    echo [ERROR] Failed to create Desktop shortcut.
)
echo.
pause
