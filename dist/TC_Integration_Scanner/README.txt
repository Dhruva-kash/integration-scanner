TEAMCENTER INTEGRATION SCANNER
==============================

Finds what is connected to a Teamcenter environment: integration connectors,
mapping configurations, pipelines, scheduled sync jobs, add-ons, and (after you
sign in) the integration settings stored in the Teamcenter database.
It only reads. It changes nothing in Teamcenter.


WHERE TO GET IT
---------------
The latest zip, TC_Integration_Scanner.zip, is kept in three places:
- On GitHub (private; ask for access), folder dist:
  https://github.com/Dhruva-kash/integration-scanner
- In the integration report, section "Get the scanner":
  https://claude.ai/artifact/FwyKUUVeRX4WPYtwCXt1K8
- On the build PC:
  C:\Users\User\workflow intigration module\dist\TC_Integration_Scanner.zip


HOW TO RUN
----------
1. Unzip this folder on the Teamcenter server (the machine with TC_ROOT).
2. Double-click:   Run Integration Scan.bat
3. A dashboard opens in your browser. Sign in with your own Teamcenter user.
   Your password goes only to the Teamcenter login and is never saved.
4. When the scan finishes, the results appear in the dashboard.
   Click any number to see the list behind it; use "Save as PDF" to keep a copy.

To look at the last result again later (no sign-in needed), double-click:
   Open Last Result.bat


WHAT YOU NEED
-------------
- Windows, on the Teamcenter server.
- Python 3.9 or newer (https://www.python.org). Nothing else to install.
- A Teamcenter user that can log in. Read access is enough.

The scanner looks for Teamcenter in C:\SIEMENSOG\tc2406. If yours is somewhere
else, set TC_ROOT and TC_DATA before running, or open a command window in this
folder and run, for example:
   py scan_integrations.py --live --live-bo-queries --tc-root D:\Siemens\tc_root --tc-data D:\Siemens\tc_data
If the web tier address is not found automatically, add:  --tc-url http://SERVER:8080/tc


OUTPUT
------
integration_inventory.json           the full result, saved in this folder
integration_inventory.previous.json  the run before it, used to show "Changes"

These files describe your Teamcenter environment. Treat them as internal.


FILES
-----
Run Integration Scan.bat   double-click to scan
Open Last Result.bat       double-click to reopen the last result
scan_integrations.py       the scanner
tc_live.py                 read-only Teamcenter database pass (JSON SOA)
dashboard.py               the local browser dashboard (only reachable from this PC)
