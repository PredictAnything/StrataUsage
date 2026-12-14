@echo off
setlocal EnableDelayedExpansion
title Strata Usage - Connect to Strata
cd /d "%~dp0"

echo.
echo  ================================================================
echo     Strata Usage  -  Connect to Strata
echo     Usage dashboard + floating "Strata Live" panel for Strata
echo  ================================================================
echo.
echo  This installer:
echo    1. asks where your Strata folder is
echo    2. makes sure Python 3 is installed ^(installs it for you if not^)
echo    3. copies the Strata Usage files into your Strata folder
echo    4. creates a "Strata Usage" shortcut on your desktop
echo    5. that shortcut opens Strata AND the usage dashboard together
echo.
echo  Strata's own files are never modified or replaced.
echo.

rem ------------------------------------------------------------------
rem 1. Where is Strata?  (argument optional: "Connect to Strata.bat" C:\path\to\strata)
rem ------------------------------------------------------------------
set "STRATA_DIR=%~1"
if "%STRATA_DIR%"=="" (
  echo Put your Strata folder in the box below.
  echo That is the folder that contains strata-desktop.exe
  echo ^(wherever you installed Strata - any folder works^).
  echo Tip: you can also drag the Strata folder into this window.
  echo.
  set /p "STRATA_DIR=  Strata folder: "
)
rem strip surrounding quotes if the user pasted a quoted path
set "STRATA_DIR=!STRATA_DIR:"=!"
if "!STRATA_DIR!"=="" (
  echo.
  echo [x] No folder given - nothing to do.
  pause
  exit /b 1
)
rem If the user pointed at strata-desktop.exe itself, use its folder
if exist "!STRATA_DIR!\strata-desktop.exe" goto have_strata
if /i "!STRATA_DIR:~-4!"==".exe" (
  for %%F in ("!STRATA_DIR!") do set "STRATA_DIR=%%~dpF"
  set "STRATA_DIR=!STRATA_DIR:~0,-1!"
)
if exist "!STRATA_DIR!\strata-desktop.exe" goto have_strata
echo.
echo [x] strata-desktop.exe was NOT found in:
echo     "!STRATA_DIR!"
echo.
echo     Point me at the Strata folder - the one that contains
echo     strata-desktop.exe inside it. ^(If you have not installed
echo     Strata yet: https://github.com/Niko1221/Strata^)
echo.
pause
exit /b 1

:have_strata
echo [1/5] Strata folder:  !STRATA_DIR!

rem ------------------------------------------------------------------
rem 2. Python 3 (py launcher preferred, python accepted; winget install if missing)
rem ------------------------------------------------------------------
echo [2/5] Checking Python 3...
set "PYCMD="
where py >nul 2>&1 && set "PYCMD=py"
if not defined PYCMD where python >nul 2>&1 && set "PYCMD=python"
if defined PYCMD goto py_ok

echo       Python 3 was not found on this PC.
echo       I can install it for you now with winget ^(the official
echo       Python package - includes everything Strata Usage needs,
echo       no extra setup, about 1-2 minutes^).
echo.
set /p "DOINST=       Install Python now? [Y/N]: "
if /i not "!DOINST!"=="Y" goto no_python

where winget >nul 2>&1
if errorlevel 1 (
  echo.
  echo [x] winget is not available on this PC either.
  echo     Install Python 3 manually from https://www.python.org/downloads/
  echo     ^(tick "Add py.exe to PATH" in the first installer screen^),
  echo     then run this file again.
  echo.
  pause
  exit /b 1
)
echo       Installing Python 3.13 - please wait...
winget install -e --id Python.Python.3.13 --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto no_python
rem refresh this window's PATH so the new Python is visible without a reboot
for /f "usebackq tokens=2,*" %%a in (`reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul ^| findstr /i "Path"`) do set "SYSPATH=%%b"
for /f "usebackq tokens=2,*" %%a in (`reg query "HKCU\Environment" /v Path 2^>nul ^| findstr /i "Path"`) do set "USERPATH=%%b"
set "PATH=%SYSPATH%;%USERPATH%;%PATH%"
set "PYCMD="
where py >nul 2>&1 && set "PYCMD=py"
if not defined PYCMD where python >nul 2>&1 && set "PYCMD=python"
if defined PYCMD goto py_ok
echo.
echo [x] Python was installed, but this window still cannot see it.
echo     Close this window and run "Connect to Strata.bat" again -
echo     everything else is already done, it will finish in seconds.
echo.
pause
exit /b 1

:no_python
echo.
echo     Install Python 3 from https://www.python.org/downloads/
echo     ^(tick "Add py.exe to PATH" in the first installer screen^),
echo     then run this file again.
echo.
pause
exit /b 1

:py_ok
echo       Python found:  !PYCMD!

rem ------------------------------------------------------------------
rem 3. Copy the Strata Usage files into <STRATA>\webui
rem    (server.py derives its data paths from its own location, so the
rem     files must sit one level below the Strata folder - exactly like
rem     Strata's own runtime folders. Nothing of Strata's is touched.)
rem ------------------------------------------------------------------
echo [3/5] Installing Strata Usage files into your Strata folder...
if exist "!STRATA_DIR!\webui\server.py" (
  findstr /c:"strata-usage-ui" "!STRATA_DIR!\webui\server.py" >nul 2>&1
  if errorlevel 1 (
    echo       A different "webui" folder already exists there - backing it up first...
    for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "TS=%%i"
    move "!STRATA_DIR!\webui" "!STRATA_DIR!\webui-backup-!TS!" >nul
  )
)
xcopy /e /i /y "%~dp0strata-usage" "!STRATA_DIR!\webui" >nul
if errorlevel 1 (
  echo.
  echo [x] Could not write into "!STRATA_DIR!" - probably permissions.
  echo     Right-click "Connect to Strata.bat" and choose
  echo     "Run as administrator", then try again.
  echo.
  pause
  exit /b 1
)
copy /y "%~dp0icon\strata-usage.ico" "!STRATA_DIR!\webui\strata-usage.ico" >nul

rem ------------------------------------------------------------------
rem 4. Create the launcher + the desktop shortcut (icon = Strata's mark)
rem ------------------------------------------------------------------
echo [4/5] Creating the desktop shortcut "Strata Usage"...
> "!STRATA_DIR!\Start Strata + Usage.bat" echo @echo off
>>"!STRATA_DIR!\Start Strata + Usage.bat" echo rem Created by Strata Usage - Connect to Strata.bat
>>"!STRATA_DIR!\Start Strata + Usage.bat" echo rem Opens Strata and the Strata Usage dashboard + floating panel together.
>>"!STRATA_DIR!\Start Strata + Usage.bat" echo start "" "!STRATA_DIR!\strata-desktop.exe"
>>"!STRATA_DIR!\Start Strata + Usage.bat" echo start "Strata Usage" /min !PYCMD! "!STRATA_DIR!\webui\server.py" --auto-overlay
>>"!STRATA_DIR!\Start Strata + Usage.bat" echo exit /b 0

powershell -NoProfile -Command "$d=[Environment]::GetFolderPath('Desktop'); $ws=New-Object -ComObject WScript.Shell; $l=$ws.CreateShortcut((Join-Path $d 'Strata Usage.lnk')); $l.TargetPath='!STRATA_DIR!\Start Strata + Usage.bat'; $l.IconLocation='!STRATA_DIR!\webui\strata-usage.ico, 0'; $l.WorkingDirectory='!STRATA_DIR!'; $l.Description='Opens Strata and the Strata Usage dashboard + floating panel together'; $l.Save(); Write-Host ('       Shortcut: ' + (Join-Path $d 'Strata Usage.lnk'))"
if errorlevel 1 (
  echo       [!] Could not create the shortcut automatically.
  echo           You can still start everything with:
  echo           "!STRATA_DIR!\Start Strata + Usage.bat"
)

rem ------------------------------------------------------------------
rem 5. Done - offer to start everything right away
rem ------------------------------------------------------------------
echo [5/5] Installation complete!
echo.
echo       What you got:
echo         - Desktop shortcut "Strata Usage"  ^(Strata icon^)
echo             opens Strata + the usage dashboard + the floating
echo             "Strata Live" panel at the same time
echo         - "!STRATA_DIR!\Start Strata + Usage.bat"  ^(same thing, always there^)
echo         - Usage data lives in "!STRATA_DIR!\.strata\usage" - yours alone
echo         - Strata's own files were not modified in any way
echo.
set /p "STARTNOW=       Open Strata + Strata Usage now? [Y/N] (default Y): "
if "!STARTNOW!"=="" set "STARTNOW=Y"
if /i "!STARTNOW!"=="Y" start "" "!STRATA_DIR!\Start Strata + Usage.bat"
echo.
echo       The dashboard also lives at http://127.0.0.1:8737/ while it runs.
echo.
pause
exit /b 0