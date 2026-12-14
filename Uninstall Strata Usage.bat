@echo off
setlocal EnableDelayedExpansion
title Strata Usage - Uninstall
cd /d "%~dp0"

echo.
echo  ================================================================
echo     Strata Usage  -  Uninstall
echo  ================================================================
echo.
echo  This removes the Strata Usage files from your Strata folder:
echo    - the "webui" folder it installed ^(only if it is Strata Usage's^)
echo    - the desktop shortcut "Strata Usage"
echo    - "Start Strata + Usage.bat" from your Strata folder
echo.
echo  Strata itself is NOT touched.
echo.

set "STRATA_DIR=%~1"
if "%STRATA_DIR%"=="" (
  echo Where is your Strata folder? ^(the folder with strata-desktop.exe^)
  set /p "STRATA_DIR=  Strata folder: "
)
set "STRATA_DIR=!STRATA_DIR:"=!"
if "!STRATA_DIR!"=="" (
  echo [x] No folder given - nothing to do.
  pause
  exit /b 1
)
if not exist "!STRATA_DIR!\strata-desktop.exe" (
  echo [x] strata-desktop.exe was not found in "!STRATA_DIR!" - wrong folder?
  pause
  exit /b 1
)

rem remove the desktop shortcut
powershell -NoProfile -Command "$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Strata Usage.lnk'; if (Test-Path $p) { Remove-Item $p -Force; Write-Host '       Removed desktop shortcut.' } else { Write-Host '       No desktop shortcut found.' }"

rem remove the launcher
if exist "!STRATA_DIR!\Start Strata + Usage.bat" (
  del /q "!STRATA_DIR!\Start Strata + Usage.bat"
  echo       Removed "Start Strata + Usage.bat".
)

rem remove the webui folder only if it is ours
if exist "!STRATA_DIR!\webui\server.py" (
  findstr /c:"strata-usage-ui" "!STRATA_DIR!\webui\server.py" >nul 2>&1
  if errorlevel 1 (
    echo       [!] "!STRATA_DIR!\webui" does not look like Strata Usage - leaving it alone.
  ) else (
    rd /s /q "!STRATA_DIR!\webui"
    echo       Removed "!STRATA_DIR!\webui".
  )
)

rem usage history?
if exist "!STRATA_DIR!\.strata\usage\usage.db" (
  echo.
  set /p "DELEDATA=       Also delete your usage history ^(usage.db^)? [y/N]: "
  if /i "!DELEDATA!"=="Y" (
    rd /s /q "!STRATA_DIR!\.strata\usage"
    echo       Usage history deleted.
  ) else (
    echo       Usage history kept in "!STRATA_DIR!\.strata\usage".
  )
)

echo.
echo  Uninstall finished. Strata itself is untouched.
echo.
pause
exit /b 0