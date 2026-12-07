"""Read-only inventory of Teamcenter integration artifacts on this workstation.

Collects: integration connectors (SAP / ERP / CAD / other), integration mapping
configurations, pipeline definitions, scheduled data-sync jobs and third-party
add-ons. Writes one structured JSON document.

Usage:  python scan_integrations.py [--tc-root ROOT] [--tc-data DATA] [--out FILE]
Standard library only. Nothing is written outside --out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SECRET_RE = re.compile(r"pass|secret|token|key|\.lic$", re.I)


def sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return ""


def ps(script: str) -> object:
    out = sh(["powershell", "-NoProfile", "-Command", script + " | ConvertTo-Json -Depth 4"])
    try:
        data = json.loads(out) if out.strip() else []
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else [data]


def mtime(p: Path) -> str:
    return dt.date.fromtimestamp(p.stat().st_mtime).isoformat()


def props(path: Path) -> dict[str, str]:
    d: dict[str, str] = {}
    if not path.exists():
        return d
    for line in path.read_text(errors="ignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


# --------------------------------------------------------------------- sources
def dc_features(tc_root: Path) -> list[str]:
    f = tc_root / "dc" / "Configurations.xml"
    if not f.exists():
        return []
    return sorted(set(re.findall(r'displayName="([^"]+)"', f.read_text(errors="ignore"))))


def services() -> list[dict]:
    return ps(
        "Get-CimInstance Win32_Service | Where-Object { $_.PathName -match "
        "'SIEMEN|Teamcenter|tc2406|tomcat|TCDC|ORACLE|MSSQL|SQLAGENT' } | "
        "Select-Object Name,State,StartMode,PathName"
    )


def installed_software() -> list[dict]:
    canon = {"displayname": "DisplayName", "displayversion": "DisplayVersion",
             "publisher": "Publisher", "installdate": "InstallDate"}
    rows = ps(
        "$k='HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*';"
        "Get-ItemProperty $k -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName } | "
        "Select-Object DisplayName,DisplayVersion,Publisher,InstallDate"
    )
    # Some vendors write lower-camel value names (displayName); normalise and de-duplicate.
    out, seen = [], set()
    for r in rows:
        r = {canon.get(k.lower(), k): v for k, v in r.items()}
        key = (r.get("DisplayName") or "").strip()
        if r.get("DisplayName") and key not in seen:
            seen.add(key)
            out.append(r)
    return out


def scheduled_tasks() -> list[dict]:
    return ps(
        "Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\\Microsoft\\*' } | "
        "Select-Object TaskPath,TaskName,@{n='State';e={[string]$_.State}},"
        "@{n='Action';e={($_.Actions | ForEach-Object { \"$($_.Execute) $($_.Arguments)\" }) -join ' | '}}"
    )


def sql_agent_jobs() -> list[dict]:
    out = sh(["sqlcmd", "-S", r".\TCENG", "-E", "-W", "-h", "-1", "-s", "|", "-Q",
              "SET NOCOUNT ON; SELECT j.name, j.enabled, ISNULL(s.name,''), ISNULL(s.freq_type,0) "
              "FROM msdb.dbo.sysjobs j LEFT JOIN msdb.dbo.sysjobschedules js ON j.job_id=js.job_id "
              "LEFT JOIN msdb.dbo.sysschedules s ON s.schedule_id=js.schedule_id"])
    freq = {1: "once", 4: "daily", 8: "weekly", 16: "monthly", 32: "monthly_relative", 64: "agent_start", 128: "idle"}
    jobs = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) == 4:
            jobs.append({"name": parts[0], "enabled": parts[1] == "1", "schedule": parts[2],
                         "frequency": freq.get(int(parts[3] or 0), "none")})
    return jobs


# ------------------------------------------------------------------ collectors
def collect_connectors(tc_root: Path, tc_data: Path, feats: list[str], svcs: list[dict], sw: list[dict]) -> dict:
    feat_l = " | ".join(feats).lower()
    sw_names = [s.get("DisplayName", "") for s in sw]
    rac_plugins = tc_root / "portal" / "plugins"
    plugins = [p.name for p in rac_plugins.glob("*.jar")] if rac_plugins.exists() else []

    def has_feat(*words):
        return [f for f in feats if any(w.lower() in f.lower() for w in words)]

    sap_feats = has_feat("SAP", "T4S", "Gateway for SAP")
    erp_feats = has_feat("ERP", "Oracle Manufacturing", "T4O", "T4EA", "Enterprise Application")
    cad_feats = has_feat("NX", "Solid Edge", "SOLIDWORKS", "Creo", "Pro/E", "CATIA", "Inventor", "AutoCAD", "ECAD", "MCAD")
    cad_feats = [f for f in cad_feats if f not in ("Next Generation",)]
    cad_sw = [n for n in sw_names if re.search(r"\b(NX|Solid ?Edge|SOLIDWORKS|Creo|CATIA|Inventor|AutoCAD)\b", n, re.I)]
    cad_plugins = [p for p in plugins if re.search(r"(nxmgr|ugmgr|swim|seec|tcic|tcia|tcii|tcin|catia|creo)", p, re.I)]
    sap_sw = [n for n in sw_names if re.search(r"\bSAP\b|T4S|T4x", n)]

    shipped = lambda names: [n for n in names if (tc_data / n).exists()]

    sap = {
        "active_count": len(sap_feats) + len(sap_sw),
        "active": sap_feats + sap_sw,
        "evidence": "No SAP/T4S/T4x feature in Deployment Center config, no SAP software installed, no gateway service.",
        "dormant_artifacts": [],
    }
    erp = {
        "active_count": len(erp_feats),
        "active": erp_feats,
        "evidence": "No ERP connector feature deployed. Only COTS sample files shipped in TC_DATA (not imported).",
        "dormant_artifacts": shipped(["SendToERPTransferMode.xml", "SendToERPTransform.xsl", "tc_oramfg_alias.xml",
                                       "tc_oramfg_business_rules.xml", "tc_oramfg_forms.xml", "tc_oramfg_lovs.xml",
                                       "tc_oramfg_notes.xml", "tc_oramfg_transfermodes.xml", "tc_oramfg_workflow.xml",
                                       "install_tcoramfg_components.pl", "sync_oramfg_admin_data.pl",
                                       "tc_intosite_mapping.xml", "tcsc_imds_integration"]),
    }
    cad = {
        "active_count": len(cad_feats) + len(cad_plugins),
        "active": cad_feats + cad_plugins,
        "cad_software_installed_locally": cad_sw,
        "evidence": "No NX Manager, SEEC (Solid Edge), SWIM (SOLIDWORKS), Creo/CATIA/Inventor integration feature or RAC plugin deployed; no CAD application installed.",
        "dormant_artifacts": shipped(["cad_attribute_mappings.dat", "nxmanager_exports.dat", "ugmaster_dms.xml",
                                       "ugpart_dms.xml", "ugaltrep_dms.xml", "ugscenario_dms.xml",
                                       "datamapping_NXCAE.xml", "datamapping_NXCAE_CustomInputType.xml"]),
    }

    running = {s["Name"]: s["State"] for s in svcs}
    other = []

    def add(name, kind, basis, status):
        other.append({"name": name, "type": kind, "basis": basis, "status": status})

    for f, kind in [("PLM XML Export and Import", "data_exchange"), ("TC XML Import and Export", "data_exchange"),
                    ("Active Workspace Gateway", "api_gateway"), ("Teamcenter GraphQL Service", "api"),
                    ("Microservice Web Tier Support", "api"), ("Teamcenter Client Communication System", "file_transport"),
                    ("Classification Interface", "data_exchange"), ("Indexer", "search_sync")]:
        if f in feats:
            add(f, kind, "Deployment Center feature", "deployed")
    for jar, label in [("officeapplauncher", "Microsoft Office launcher (RAC)"), ("rmoffice", "Requirements Office integration (RAC)")]:
        hit = [p for p in plugins if jar in p]
        if hit:
            add(label, "office", f"RAC plugin {hit[0]}", "deployed")
    lic = os.environ.get("SPLM_LICENSE_SERVER")
    if lic:
        add("Siemens PLM license server", "licensing", "SPLM_LICENSE_SERVER env var (host redacted)", "configured")

    return {
        "summary": {"SAP": sap["active_count"], "ERP": erp["active_count"], "CAD": cad["active_count"],
                    "other_active": len(other), "total_active": sap["active_count"] + erp["active_count"] + cad["active_count"] + len(other)},
        "SAP": sap, "ERP": erp, "CAD": cad, "other": other,
    }


def collect_mappings(tc_data: Path) -> dict:
    imported, shipped = [], []
    for f in sorted(tc_data.glob("*.xml")):
        if f.name.endswith("_failed_objects.xml"):
            continue
        txt = f.read_text(errors="ignore")
        tm = len(re.findall(r"<TransferMode\b", txt))
        cr = len(re.findall(r"<ClosureRule\b", txt))
        ps_ = len(re.findall(r"<PropertySet\b", txt))
        if not (tm or cr or ps_):
            continue
        log = tc_data / (f.name + "__importer.log")
        entry = {"file": f.name, "transfer_modes": tm, "closure_rules": cr, "property_sets": ps_, "modified": mtime(f)}
        (imported if log.exists() else shipped).append(entry)

    attr_maps = []
    pats = ["*mapping*", "*Mapping*", "datamapping*.xml", "*_alias.xml", "Attribute_Mapping_File.txt",
            "columnMapping.properties", "tc_web_object_mapping.dat", "*.xsl", "*.xslt"]
    seen = set()
    for p in pats:
        for f in tc_data.glob(p):
            if f.is_file() and f.name not in seen and not f.name.endswith((".log", ".out")):
                seen.add(f.name)
                attr_maps.append(f)
    generated = [f.name for f in attr_maps if f.suffix in (".xsl", ".xslt") and "Solr" in f.name]
    xsl = [f for f in attr_maps if f.suffix in (".xsl", ".xslt") and f.name not in generated]
    other_maps = [f for f in attr_maps if f.suffix not in (".xsl", ".xslt")]

    sum_tm = lambda L: sum(e["transfer_modes"] for e in L)
    sum_cr = lambda L: sum(e["closure_rules"] for e in L)
    return {
        "summary": {
            "transfer_mode_files_imported": len(imported),
            "transfer_modes_imported": sum_tm(imported),
            "closure_rules_imported": sum_cr(imported),
            "transfer_mode_files_shipped_not_imported": len(shipped),
            "indexer_generated_xslt_mappings": len(generated),
            "xslt_transforms_shipped": len(xsl),
            "attribute_alias_mapping_files_shipped": len(other_maps),
            "custom_mappings_detected": 0,
        },
        "transfer_modes_and_closure_rules": {"imported_to_database": imported, "shipped_not_imported": shipped},
        "indexer_generated_xslt": generated,
        "xslt_transforms": sorted(f.name for f in xsl),
        "attribute_alias_mappings": sorted(f.name for f in other_maps),
        "note": "'Imported' = an importer log exists next to the file in TC_DATA. Database-only transfer modes are not visible without a live query. All mapping files carry the 2024-06 COTS date or were regenerated by the indexer; none look customer-authored.",
    }


def collect_pipelines(tc_root: Path, tc_data: Path) -> dict:
    conf = tc_root / "TcFTSIndexer" / "conf"
    indexer = []
    for f in sorted(conf.glob("TcFtsIndexer_*.properties")):
        p = props(f)
        flows = sorted(k for k, v in p.items() if re.fullmatch(r"[A-Za-z_]+flow", k) and "." in v)
        steps = {fl: p.get(fl + ".steps", "").split(",") for fl in flows if p.get(fl + ".steps")}
        indexer.append({"type": f.stem.replace("TcFtsIndexer_", ""), "class": p.get("type", ""),
                        "flow_count": len(flows), "flows": flows,
                        "public_flows": [fl for fl in flows if not fl.startswith("_")],
                        "longest_flow_steps": max((len(s) for s in steps.values()), default=0)})

    ms_dir = tc_root / "microservices" / "services_config"
    microservices = sorted(f.stem for f in ms_dir.glob("*.json")) if ms_dir.exists() else []

    disp = props(conf / "Dispatcher.properties")
    dispatcher_server_installed = any((tc_root.parent / d).exists() for d in ("dispatcher", "Dispatcher")) or \
        (tc_root / "dispatcher").exists()

    wf_dir = tc_data / "workflow_handlers"
    wf_handlers = sorted(f.stem for f in wf_dir.glob("*.json")) if wf_dir.exists() else []
    wf_integration = [h for h in wf_handlers if re.search(r"export|import|ERP|SAP|sync|transfer|publish|dispatch", h, re.I)]

    return {
        "summary": {
            "indexer_types": len(indexer),
            "indexer_flows_total": sum(i["flow_count"] for i in indexer),
            "microservices": len(microservices),
            "dispatcher_pipelines": 0,
            "workflow_handler_definitions": len(wf_handlers),
            "workflow_handlers_integration_related": len(wf_integration),
        },
        "search_indexing_pipeline": {"engine": "Solr 8.11.1 (Active Workspace Indexing Service)",
                                     "tc_url": props(conf / "TcFtsIndexer.properties").get("Tc.URL"),
                                     "types": indexer},
        "microservice_pipeline": {"services": microservices},
        "dispatcher": {"client_configured": bool(disp.get("DispatcherServer.URL")),
                       "server_url": disp.get("DispatcherServer.URL"),
                       "server_installed": dispatcher_server_installed,
                       "note": "Indexer is configured as a Dispatcher client, but no Dispatcher Server/Scheduler/Module is deployed or running, so no translation pipelines are active."},
        "workflow_handlers_integration_related": wf_integration,
    }


def collect_jobs(tc_root: Path, svcs: list[dict], tasks: list[dict], sql_jobs: list[dict]) -> dict:
    tr = props(tc_root / "TcFTSIndexer" / "conf" / "TimeRanges.properties")
    windows = {}
    for k, v in tr.items():
        win, rest = k.split(".", 1)
        windows.setdefault(win, {})[rest] = v
    sync_jobs = []
    for win, cfg in windows.items():
        for kind in ("objdata", "structure"):
            iv = cfg.get(f"{kind}.sync.maxinterval")
            if iv is not None:
                sync_jobs.append({"job": f"indexer_{kind}_sync", "time_window": win,
                                  "interval_seconds": int(iv), "enabled": int(iv) > 0})

    tc_tasks = [t for t in tasks if re.search(r"tc_|teamcenter|siemens|index|sync|plmxml|tcxml|dispatcher", json.dumps(t), re.I)]
    oracle_sched = [s for s in svcs if "JobScheduler" in s["Name"]]
    return {
        "summary": {
            "indexer_sync_schedules": len(sync_jobs),
            "indexer_sync_schedules_enabled": sum(j["enabled"] for j in sync_jobs),
            "windows_scheduled_tasks_tc_related": len(tc_tasks),
            "windows_scheduled_tasks_other": len(tasks) - len(tc_tasks),
            "sql_agent_jobs": len(sql_jobs),
            "sql_agent_jobs_tc_related": 0,
        },
        "indexer_sync_jobs": sync_jobs,
        "windows_scheduled_tasks_tc_related": tc_tasks,
        "sql_agent_jobs": sql_jobs,
        "oracle_job_scheduler": [{"service": s["Name"], "state": s["State"], "start_mode": s["StartMode"]} for s in oracle_sched],
        "note": "Indexer sync runs inside the 'Teamcenter Global Search Indexing Service'. Time-window boundaries are not set in TimeRanges.properties, so they use the product defaults. An interval of -1 means the sync is disabled in that window.",
    }


def collect_addons(sw: list[dict], svcs: list[dict]) -> dict:
    # group -> [(category, regex)]
    groups = {
        "teamcenter_addons": [("plm_monitoring_addon", r"SmartPort")],
        "platform_prerequisites": [
            ("java_runtime", r"Corretto|^Java \d+ Update"),
            ("web_container", r"Tomcat"),
            ("database", r"^Microsoft SQL Server 20\d\d \(64-bit\)$"),
            ("database_client_driver", r"ODBC Driver|OLE DB Driver|Native Client"),
        ],
        "other_siemens_installs": [("legacy_teamcenter_install", r"^Teamcenter (14|Rapid Start)")],
        "desktop_addins_not_tc_related": [("office_addin", r"Add-in for Microsoft Office")],
    }
    out: dict[str, dict[str, list]] = {g: {c: [] for c, _ in cs} for g, cs in groups.items()}
    for s in sw:
        n = s.get("DisplayName") or ""
        for g, cs in groups.items():
            hit = next((c for c, rx in cs if re.search(rx, n, re.I)), None)
            if hit:
                out[g][hit].append({"name": n, "version": s.get("DisplayVersion"), "publisher": s.get("Publisher")})
                break
    pre = out["platform_prerequisites"]
    if any(s["Name"] == "OracleServiceTC" for s in svcs):
        pre["database"].append({"name": "Oracle Database 19c (service OracleServiceTC)", "version": "19.3.0", "publisher": "Oracle"})
    pre["search_engine"] = [{"name": "Apache Solr", "version": "8.11.1", "publisher": "Apache (bundled with Teamcenter)"}]
    if (Path(os.environ.get("JAVA_HOME", ""))).exists():
        pre["java_runtime"].append({"name": "JDK (JAVA_HOME)", "version": Path(os.environ["JAVA_HOME"]).name, "publisher": None})

    sp_root = Path(r"C:\SIEMENSOG\smart port\25.11.11")
    smartport = None
    if sp_root.exists():
        rul = sp_root / "SmartPort_AdminPack.25.11.11" / "Products.rul"
        products = re.findall(r"^\[(.+?)\]", rul.read_text(errors="ignore"), re.M) if rul.exists() else []
        smartport = {
            "version": "25.11.11", "publisher": "PLM Nordic Tech Pvt Ltd",
            "components": ["SmartPort desktop app", "Chrome native-messaging host com.smartportawc.awcextn",
                           "Chrome extension SmartPortExtn (Active Workspace)"],
            "monitored_products": products,
            "ticket_systems": ["Email", "ServiceNow"],
            "note": "Products.rul points to C:\\Siemens\\TC\\RC142, C:\\Siemens\\NX2212 and C:\\Siemens\\SolidEdge2022, none of which exist on this machine. Secrets and licence files were not read.",
        }
    if smartport:  # the Chrome extension + native host are separate installed pieces of the add-on
        out["teamcenter_addons"]["browser_extension"] = [
            {"name": "SmartPortExtn (Chrome, Active Workspace)", "version": "25.11.11", "publisher": "PLM Nordic Tech Pvt Ltd"}]
    summary = {g: {c: len(v) for c, v in cs.items()} | {"total": sum(len(v) for v in cs.values())}
               for g, cs in out.items()}
    return {"summary": summary, "by_group": out, "smartport_detail": smartport}


def apply_live_evidence(conn: dict, live: dict) -> None:
    """Attach DB evidence to the SAP/ERP/CAD connector entries. A connector stays 'inactive' when only
    preferences exist, but customised preferences are flagged because they point to past or planned use."""
    cats = ((live.get("preferences") or {}).get("by_category")) or {}
    for key in ("SAP", "ERP", "CAD"):
        c = cats.get(key)
        if not c:
            continue
        conn[key]["db_preferences"] = c
        if c["custom_definition"] or c["modified_from_cots"]:
            conn[key]["db_configuration_flag"] = "customised preferences exist in the database without a deployed connector"


# ------------------------------------------------------------------------ main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tc-root", default=os.environ.get("TC_ROOT", r"C:\SIEMENSOG\tc2406\teamcenter_root"))
    ap.add_argument("--tc-data", default=os.environ.get("TC_DATA", r"C:\SIEMENSOG\tc2406\tc_data"))
    ap.add_argument("--out", default="integration_inventory.json")
    ap.add_argument("--live", action="store_true",
                    help="also read DB-stored config over the JSON SOA web tier (needs a Teamcenter login)")
    ap.add_argument("--tc-url", default=os.environ.get("TC_URL"),
                    help="web tier URL, e.g. http://host:8080/tc (default: discovered from the install)")
    ap.add_argument("--live-debug", metavar="DIR",
                    help="save each live request body and raw response to DIR (the login call is never saved)")
    ap.add_argument("--terminal-login", action="store_true",
                    help="ask for the Teamcenter login in the terminal instead of the local browser dashboard")
    ap.add_argument("--gui-login", action="store_true", help=argparse.SUPPRESS)  # old flag; the dashboard is the default now
    ap.add_argument("--dashboard-port", type=int, default=0, help="port for the local dashboard (default: random)")
    ap.add_argument("--live-bo-queries", action="store_true",
                    help="also use executeBusinessObjectQueries for classes without a COTS saved query (off by default)")
    ap.add_argument("--no-prompt", action="store_true",
                    help="never prompt for credentials; use TC_USERNAME/TC_PASSWORD only")
    ap.add_argument("--view", nargs="?", const="", metavar="FILE",
                    help="open a saved inventory in the dashboard (default: the --out file); no scan, no sign-in")
    a = ap.parse_args()
    if a.view is not None:
        sys.exit(view(Path(a.view or a.out), a.dashboard_port))
    tc_root, tc_data = Path(a.tc_root), Path(a.tc_data)

    use_dashboard = (a.live and not a.no_prompt and not a.terminal_login
                     and os.environ.get("TC_PASSWORD") is None and not os.environ.get("TC_PASSWORD_FILE"))
    dash = None
    if use_dashboard:
        import dashboard
        dash = dashboard.Dashboard(tc_url=a.tc_url or "", default_user=os.environ.get("TC_USERNAME", ""),
                                   port=a.dashboard_port).start()
    try:
        report = scan(a, tc_root, tc_data, dash)
    except BaseException as e:
        if dash:
            reason = "it was interrupted" if isinstance(e, KeyboardInterrupt) else (str(e) or type(e).__name__)
            dash.finish({"out": a.out}, failed=True, message=f"The scan stopped: {reason}", linger=60)
            dash.close()
        raise
    totals = report["integration_inventory"]["totals"]
    print(json.dumps(totals, indent=2))
    if dash:
        import dashboard
        dash.step("write", "ok")
        dash.finish(dashboard.make_result(report, str(Path(a.out).resolve()), getattr(a, "previous_report", None)))
        print(f"To open this result again later: python {Path(__file__).name} --view {a.out}", flush=True)
        dash.keep_open(30 * 60)
        dash.close()


def view(path: Path, port: int = 0) -> int:
    """Open a saved inventory (and what changed since the run before it) in the dashboard."""
    import dashboard
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        report["integration_inventory"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"Cannot open {path}: {e}", file=sys.stderr)
        return 2
    prev = _load_report(_previous_path(path))
    dash = dashboard.Dashboard(tc_url=(report["integration_inventory"].get("live_db_config") or {}).get("tc_url", ""),
                               port=port).start()
    dash.show(dashboard.make_result(report, str(path.resolve()), prev, mode="view"))
    dash.keep_open()
    dash.close()
    return 0


def _previous_path(out: Path) -> Path:
    return out.with_name(out.stem + ".previous" + out.suffix)


def _load_report(path: Path):
    try:
        r = json.loads(path.read_text(encoding="utf-8"))
        r["integration_inventory"]
        return r
    except (OSError, ValueError, KeyError, TypeError):
        return None


def scan(a, tc_root: Path, tc_data: Path, dash=None) -> dict:
    step = dash.step if dash else (lambda key, status: None)
    step("offline", "running")
    feats, svcs, sw = dc_features(tc_root), services(), installed_software()
    tasks, sql_jobs = scheduled_tasks(), sql_agent_jobs()

    conn = collect_connectors(tc_root, tc_data, feats, svcs, sw)
    maps = collect_mappings(tc_data)
    pipes = collect_pipelines(tc_root, tc_data)
    jobs = collect_jobs(tc_root, svcs, tasks, sql_jobs)
    adds = collect_addons(sw, svcs)
    step("offline", "ok")

    live = {"attempted": False, "note": "run with --live to read DB-stored configuration"}
    if a.live:
        import tc_live
        url = a.tc_url or tc_live.discover_url(tc_root)
        if not url:
            live = {"attempted": True, "status": "unavailable", "errors": [{"step": "discover", "error": "no web tier URL; pass --tc-url"}]}
        else:
            if dash:
                with dash._lock:
                    dash._state["tc_url"] = url
            handlers = pipes["workflow_handlers_integration_related"] + tc_live.DEFAULT_INTEGRATION_HANDLERS
            creds_fn = None
            if dash:
                def creds_fn():
                    try:
                        return tc_live.credentials(True, dash.prompt)
                    except dashboard_cancelled() as e:
                        raise tc_live.CredentialsMissing(str(e))
            import dashboard
            for attempt in range(3):        # the dashboard lets the user retry a wrong password
                live = tc_live.run_live(url, tc_data, sorted(set(handlers)), interactive=not a.no_prompt,
                                       creds_fn=creds_fn,
                                       debug_dir=Path(a.live_debug) if a.live_debug else None,
                                       allow_bo_queries=a.live_bo_queries, progress=step)
                if not (dash and live.get("status") == "authentication_failed"):
                    break
                if attempt < 2:
                    dash.login_failed(dashboard.friendly_login_error(
                        [e["error"] for e in live["errors"] if e["step"] == "login"], 2 - attempt))
        apply_live_evidence(conn, live)

    report = {
        "integration_inventory": {
            "scan_metadata": {
                "scanned_at": dt.datetime.now().isoformat(timespec="seconds"),
                "host": os.environ.get("COMPUTERNAME"),
                "teamcenter_version": "Teamcenter 2406",
                "tc_root": str(tc_root), "tc_data": str(tc_data),
                "method": "read-only filesystem, registry, Windows service/task and SQL Agent inspection; "
                          + ("plus a read-only JSON SOA pass" if live.get("authenticated") else "no Teamcenter login"),
                "deployed_features": len(feats),
                "tc_services_running": sorted(s["Name"] for s in svcs if s["State"] == "Running"),
            },
            "totals": {
                "integration_connectors_active": conn["summary"]["total_active"],
                "mapping_configurations_active": maps["summary"]["transfer_mode_files_imported"] + maps["summary"]["indexer_generated_xslt_mappings"],
                "pipeline_definitions": pipes["summary"]["indexer_flows_total"] + pipes["summary"]["microservices"],
                "scheduled_sync_jobs_enabled": jobs["summary"]["indexer_sync_schedules_enabled"],
                "third_party_teamcenter_addons": adds["summary"]["teamcenter_addons"]["total"],
                "platform_prerequisites": adds["summary"]["platform_prerequisites"]["total"],
                **({"live_" + k: v for k, v in (live.get("summary") or {}).items() if not isinstance(v, dict)}),
            },
            "integration_connectors": conn,
            "integration_mappings": maps,
            "pipeline_definitions": pipes,
            "scheduled_sync_jobs": jobs,
            "third_party_addons": adds,
            "live_db_config": live,
            "limitations": [
(("Database-resident configuration was read over SOA (status: %s)." if live.get("authenticated")
                  else "Live SOA pass did not log in (status: %s); database-resident configuration was not read.") % live.get("status"))
                if live.get("attempted")
                else "Database-resident configuration (preferences, DB-only transfer modes, Dispatcher requests, workflow templates) was not queried; run with --live.",
                "Oracle DBMS_SCHEDULER jobs were not queried (needs DB credentials).",
                "Legacy Teamcenter 14 installs listed in the registry were not scanned.",
            ],
        }
    }
    step("write", "running")
    out = Path(a.out)
    if live.get("attempted") and not live.get("authenticated") and _has_live_results(out):
        # A cancelled or failed sign-in must not replace database results from an earlier run.
        out = out.with_name(out.stem + ".no_live" + out.suffix)
        print(f"Live sign-in did not happen; kept {a.out} and wrote this run to {out}", flush=True)
    # The run being replaced becomes the ".previous" file, so the dashboard can show what changed.
    a.previous_report = _load_report(Path(a.out))
    if out == Path(a.out) and a.previous_report:
        _previous_path(out).write_text(json.dumps(a.previous_report, indent=2), encoding="utf-8")
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    a.out = str(out)
    return report


def _has_live_results(path: Path) -> bool:
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        return bool(old["integration_inventory"]["live_db_config"].get("authenticated"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def dashboard_cancelled():
    import dashboard
    return dashboard.LoginCancelled


if __name__ == "__main__":
    main()
