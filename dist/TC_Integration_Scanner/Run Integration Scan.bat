@echo off
rem Double-click this file to run the Teamcenter integration scan.
rem It opens a dashboard in your browser; sign in there with your own Teamcenter account.
title Teamcenter integration scan
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3 was not found on this computer.
  echo Install Python 3.9 or newer from https://www.python.org and tick "Add python.exe to PATH", then run this again.
  echo.
  pause
  exit /b 1
)

echo Starting the scan. A dashboard opens in your browser - sign in there.
echo Keep this window open until you are done with the dashboard.
echo.
%PY% scan_integrations.py --live --live-bo-queries %*
echo.
if errorlevel 1 (
  echo The scan stopped with an error. See the messages above.
) else (
  echo Finished. The result is saved in integration_inventory.json in this folder.
)
pause
