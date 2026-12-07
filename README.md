# Teamcenter integration scanner

Finds what is connected to a Teamcenter environment: integration connectors, mapping configurations,
pipelines, scheduled sync jobs and add-ons from the installation, and, after you sign in, the integration
settings stored in the Teamcenter database (preferences, transfer modes, closure rules, property sets,
saved queries, workflow templates and handlers, Dispatcher requests).

It only reads. It changes nothing in Teamcenter.

The full findings for the DHRUVA environment are in [docs/REPORT.md](docs/REPORT.md).

**Repository:** [github.com/Dhruva-kash/integration-scanner](https://github.com/Dhruva-kash/integration-scanner)
(private; a copy is kept in [teamcenter-integration-scanner](https://github.com/Dhruva-kash/teamcenter-integration-scanner)).

## Download

The ready-to-run zip is [`dist/TC_Integration_Scanner.zip`](https://github.com/Dhruva-kash/integration-scanner/blob/main/dist/TC_Integration_Scanner.zip): open it on GitHub
and click the download button, unzip it on the Teamcenter server, then double-click
**Run Integration Scan.bat**.

## Run it

On the Teamcenter server, double-click **`Run Integration Scan.bat`** in the unzipped folder,
or from a terminal:

```powershell
py scan_integrations.py --live --live-bo-queries
```

A dashboard opens in the browser at `127.0.0.1`. Sign in with your own Teamcenter user; the password goes
only to the Teamcenter login and is never saved. Results are written to `integration_inventory.json`, and
the run before it to `integration_inventory.previous.json` so the dashboard can show what changed.

Reopen a saved result without signing in:

```powershell
py scan_integrations.py --view integration_inventory.json
```

Teamcenter is looked for in `C:\SIEMENSOG\tc2406`; use `--tc-root`, `--tc-data` (or `TC_ROOT`, `TC_DATA`)
for another location, and `--tc-url http://SERVER:8080/tc` if the web tier is not found automatically.

## Requirements

- Windows, on the Teamcenter server
- Python 3.9 or newer (standard library only)
- A Teamcenter user that can log in; read access is enough

## Files

| File | What it does |
|---|---|
| `scan_integrations.py` | The scanner: installation, services, registry, scheduled jobs, then the live pass |
| `tc_live.py` | Read-only Teamcenter database pass over JSON SOA |
| `dashboard.py` | Local browser dashboard: sign-in, progress, results, lists, export, print |
| `test_*.py` | Tests (`py -m pytest`) |
| `dist/TC_Integration_Scanner/` | Launchers and readme for the shareable zip |

## Building the shareable zip

Copy the three `.py` files into `dist/TC_Integration_Scanner/` and zip that folder as
`dist/TC_Integration_Scanner.zip`. Rebuild and commit the zip whenever the code changes, so the download
stays in step with the source.

## Security

- The dashboard listens only on `127.0.0.1`, with a random token in the URL, Host and Origin checks and a
  strict content security policy.
- Credentials are never stored, logged or written to debug files.
- Scan results are not committed (see `.gitignore`): they describe a real environment.
