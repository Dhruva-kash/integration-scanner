@echo off
rem Double-click to reopen the last saved scan result in the dashboard (no Teamcenter login needed).
title Teamcenter integration scan - last result
cd /d "%~dp0"

if not exist integration_inventory.json (
  echo No saved result yet. Run "Run Integration Scan.bat" first.
  echo.
  pause
  exit /b 1
)
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3 was not found on this computer.
  pause
  exit /b 1
)
echo Opening the last result. Press Ctrl+C or close this window when you are done.
%PY% scan_integrations.py --view integration_inventory.json
pause
