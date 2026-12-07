"""Local browser dashboard for the integration scan: Teamcenter sign-in, live progress, results.

Replaces the old desktop login pop-up. The page is served only on 127.0.0.1, on a random port, and
every request must carry a per-run token that is only in the URL this script opens. The password
travels from the page to this process once, is handed to the Teamcenter login and is never stored,
logged or written to disk.

Standard library only.
"""
from __future__ import annotations

import http.server
import json
import queue
import secrets
import threading
import webbrowser
from typing import Callable

STEPS = [
    ("offline", "Offline scan of the installation"),
    ("probe", "Connect to the Teamcenter web tier"),
    ("login", "Sign in"),
    ("preferences", "Preferences"),
    ("saved_queries", "Saved queries"),
    ("transfer_configuration", "Transfer modes and closure rules"),
    ("workflow", "Workflow templates"),
    ("dispatcher_requests", "Dispatcher requests"),
    ("write", "Write the inventory file"),
]

MAX_BODY = 16_384


class LoginCancelled(Exception):
    pass


class Dashboard:
    def __init__(self, tc_url: str = "", default_user: str = "", port: int = 0,
                 open_browser: Callable[[str], object] | None = webbrowser.open):
        self.token = secrets.token_urlsafe(24)
        self._lock = threading.Lock()
        self._creds: queue.Queue = queue.Queue(maxsize=1)
        self._final_seen = threading.Event()
        self._state = {
            "phase": "starting",          # starting / login / running / done / failed
            "tc_url": tc_url,
            "default_user": default_user,
            "login_error": "",
            "message": "",
            "steps": [{"key": k, "label": l, "status": "pending"} for k, l in STEPS],
            "result": None,
        }
        self._open_browser = open_browser
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "Dashboard":
        self._thread.start()
        print(f"Dashboard: {self.url}", flush=True)
        if self._open_browser:
            try:
                self._open_browser(self.url)
            except Exception:
                pass
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # ------------------------------------------------------------------ scan side
    def step(self, key: str, status: str) -> None:
        with self._lock:
            for s in self._state["steps"]:
                if s["key"] == key:
                    s["status"] = status
            if self._state["phase"] in ("starting", "login") and status == "running" and key not in ("offline", "login"):
                self._state["phase"] = "running"

    def prompt(self, default_user: str = "", timeout: float = 900) -> tuple[str, str]:
        """Show the sign-in form and block until the page submits it. Use as tc_live's prompt_fn."""
        with self._lock:
            if default_user:
                self._state["default_user"] = default_user
            self._state["phase"] = "login"
        try:
            got = self._creds.get(timeout=timeout)
        except queue.Empty:
            got = None
        with self._lock:
            self._state["phase"] = "running"
            self._state["login_error"] = ""
        if got is None:
            raise LoginCancelled("sign-in was cancelled or timed out on the dashboard")
        return got

    def login_failed(self, message: str) -> None:
        with self._lock:
            self._state["login_error"] = message
            for s in self._state["steps"]:
                if s["key"] in ("probe", "login"):
                    s["status"] = "pending"

    def finish(self, result: dict, failed: bool = False, message: str = "", linger: float = 20) -> None:
        """Publish the result and keep serving until the page has fetched it (or `linger` seconds)."""
        with self._lock:
            self._state["result"] = result
            self._state["message"] = message
            self._state["phase"] = "failed" if failed else "done"
            if failed:          # whatever was running when the scan stopped did not finish
                for s in self._state["steps"]:
                    if s["status"] == "running":
                        s["status"] = "error"
        self._final_seen.wait(linger)

    def show(self, result: dict) -> None:
        """Viewer mode: show a saved result straight away, with the steps it records."""
        with self._lock:
            for s in self._state["steps"]:
                s["status"] = steps_from_live(result.get("live") or {}).get(s["key"], "pending")
            self._state["result"] = result
            self._state["phase"] = "done"

    def keep_open(self, seconds: float | None = None, say: Callable[[str], object] = print) -> None:
        """Keep serving (so a page refresh still works) until Ctrl+C or `seconds` pass."""
        say(f"The dashboard stays open at {self.url}" + (f" for {int(seconds // 60)} minutes" if seconds else "")
            + ". Press Ctrl+C to close it.")
        try:
            threading.Event().wait(seconds)
        except KeyboardInterrupt:
            pass

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._state))

    # ------------------------------------------------------------------ HTTP side
    def _handler(self):
        dash = self

        class Handler(http.server.BaseHTTPRequestHandler):
            server_version = "IntegrationScan"
            sys_version = ""

            def log_message(self, *args):          # never log requests (the login body included)
                pass

            def _allowed(self) -> bool:
                host = self.headers.get("Host", "")
                if host not in (f"127.0.0.1:{dash.port}", f"localhost:{dash.port}"):
                    return False
                origin = self.headers.get("Origin")
                if origin and origin not in (f"http://127.0.0.1:{dash.port}", f"http://localhost:{dash.port}"):
                    return False
                return True

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                 "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                                 "frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj).encode(), "application/json")

            def do_GET(self):
                if not self._allowed():
                    return self._send(403, b"forbidden", "text/plain")
                path, _, query = self.path.partition("?")
                if path == "/":
                    if not secrets.compare_digest(dict(p.partition("=")[::2] for p in query.split("&") if p).get("t", ""), dash.token):
                        return self._send(403, b"Open the dashboard from the link the scanner printed.", "text/plain")
                    return self._send(200, PAGE.replace("__TOKEN__", dash.token).encode("utf-8"), "text/html; charset=utf-8")
                if path == "/status":
                    if not secrets.compare_digest(self.headers.get("X-Token", ""), dash.token):
                        return self._json(403, {"error": "forbidden"})
                    snap = dash.snapshot()
                    if snap["phase"] in ("done", "failed"):
                        dash._final_seen.set()
                    return self._json(200, snap)
                self._send(404, b"not found", "text/plain")

            def do_POST(self):
                if not self._allowed() or not secrets.compare_digest(self.headers.get("X-Token", ""), dash.token):
                    return self._json(403, {"error": "forbidden"})
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    return self._json(415, {"error": "json only"})
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > MAX_BODY:
                    return self._json(413, {"error": "bad size"})
                try:
                    data = json.loads(self.rfile.read(n))
                except ValueError:
                    return self._json(400, {"error": "bad json"})
                if self.path == "/login":
                    if dash.snapshot()["phase"] != "login":
                        return self._json(409, {"error": "not waiting for a sign-in"})
                    user, pwd = str(data.get("user", "")).strip(), str(data.get("password", ""))
                    if not user or not pwd:
                        return self._json(400, {"error": "user and password are required"})
                    try:
                        dash._creds.put_nowait((user, pwd))
                    except queue.Full:
                        return self._json(409, {"error": "a sign-in is already being processed"})
                    del pwd, data
                    with dash._lock:
                        dash._state["phase"] = "running"
                        dash._state["login_error"] = ""
                    return self._json(200, {"ok": True})
                if self.path == "/cancel":
                    if dash.snapshot()["phase"] == "login":
                        try:
                            dash._creds.put_nowait(None)
                        except queue.Full:
                            pass
                    return self._json(200, {"ok": True})
                self._json(404, {"error": "not found"})

        return Handler


# ---------------------------------------------------------------------- tile details
PREF_AREAS = {"data_exchange": "Data exchange", "messaging_notification": "Messaging and notification", "CAD": "CAD",
              "generic_integration": "Generic integration", "search_indexing": "Search indexing", "office": "Office",
              "api_gateway_microservices": "API gateway and microservices", "ERP": "ERP", "SAP": "SAP",
              "dispatcher_translation": "Dispatcher translation"}
PREF_STATUS = {"custom_definition": "Custom", "modified_from_cots": "Changed", "cots_default": "Default"}
GROUP_NAMES = {"plm_monitoring_addon": "PLM monitoring add-on", "browser_extension": "Browser extension",
               "java_runtime": "Java runtime", "web_container": "Web container", "database": "Database",
               "database_client_driver": "Database driver", "search_engine": "Search engine"}


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, (list, tuple)):
        return ", ".join(_txt(x) for x in v)
    return str(v).strip()


def _table(title: str, columns: list[str], rows: list[list], note: str = "", more: list | None = None) -> dict:
    """`more`, if given, holds extra [label, value] pairs for each row, shown when the row is clicked."""
    t = {"title": title, "columns": columns, "rows": [[_txt(c) for c in r] for r in rows], "note": note}
    if more is not None:
        t["more"] = [[[str(k), _txt(v)] for k, v in m] for m in more]
    return t


TRANSFER_CONTEXT = {"DEFAULT_PIE_CONTEXT_STRING": "PLM XML", "DEFAULT_TIE_CONTEXT": "TC XML",
                    "DEFAULT_MULTISITE_TIE_CONTEXT": "Multi-site TC XML"}


def steps_from_live(live: dict) -> dict:
    """Step statuses recorded in a saved inventory, for viewer mode."""
    st = {"offline": "ok", "write": "ok"}
    if live.get("attempted"):
        st["probe"] = "ok" if live.get("status") not in ("unavailable",) else "error"
        st["login"] = "ok" if live.get("authenticated") else "error"
        st.update(live.get("areas") or {})
    else:
        st.update({k: "skipped" for k, _ in STEPS if k not in st})
    return st


def friendly_login_error(errors: list[str], tries_left: int) -> str:
    """Sign-in error for people: 'Wrong user name or password. 2 tries left.' instead of the SOA exception."""
    raw = "; ".join(e for e in errors if e)
    if any(k in raw for k in ("515143", "InvalidUser", "InvalidCredentials", "user ID or the password")):
        msg = "Wrong user name or password."
    elif "locked" in raw.lower() or "disabled" in raw.lower():
        msg = "This account is locked or disabled. Ask a Teamcenter administrator."
    else:
        msg = "Sign-in failed: " + (raw or "no reason given")
    if tries_left > 1:
        msg += f" {tries_left} tries left."
    elif tries_left == 1:
        msg += " Last try."
    return msg


def _scanned_at(inv: dict) -> str:
    return ((inv or {}).get("scan_metadata") or {}).get("scanned_at") or ""


def build_changes(prev_inv: dict | None, inv: dict, details: dict | None = None) -> dict | None:
    """What changed since the previous run, list by list. Rows are matched on their first column.
    A list that only one of the two runs has (for example the database was not read) is not compared."""
    if not prev_inv:
        return None
    cur, old = details if details is not None else build_details(inv), build_details(prev_inv)
    lists, extra = {}, {}
    for key, d in cur.items():
        if key.startswith("pref_area:") or key not in old:
            continue
        o = old[key]
        if o["columns"] != d["columns"]:
            continue                        # the scanner changed how it lists this; not a real change
        before = {r[0]: r for r in o["rows"]}
        after = {r[0]: r for r in d["rows"]}
        added = [after[n] for n in after if n not in before]
        removed = [before[n] for n in before if n not in after]
        changed = [(before[n], after[n]) for n in after if n in before and before[n] != after[n]]
        if not (added or removed or changed):
            continue
        lists[key] = {"title": d["title"], "added": len(added), "removed": len(removed), "changed": len(changed)}
        rows = [["Added"] + r for r in added] + [["Removed"] + r for r in removed]
        for b, a in changed:
            rows += [["Changed"] + a, ["Before"] + b]
        extra["changes:" + key] = _table(f"{d['title']}: changes", ["Change"] + d["columns"], rows,
                                         "Changed rows are followed by how they were before.")
    return {"since": _scanned_at(prev_inv), "lists": lists, "details": extra}


def build_findings(inv: dict) -> list[dict]:
    """The few conclusions worth reading first, in plain words. Each: {level, text, key (list to open)}."""
    f: list[dict] = []

    def add(level, text, key=None):
        f.append({"level": level, "text": text, "key": key})
    try:
        c = inv["integration_connectors"]
        sm = c.get("summary") or {}
        big = sum(sm.get(k, 0) for k in ("SAP", "ERP", "CAD"))
        if big == 0:
            add("info", "No SAP, ERP or CAD connector is deployed.", "integration_connectors_active")
        else:
            add("info", f"{big} SAP, ERP or CAD connector{'s are' if big != 1 else ' is'} deployed.", "integration_connectors_active")
        names = [x.get("name") for x in c.get("other") or [] if x.get("name")]
        if names:
            add("info", f"{len(names)} general-purpose connector{'s are' if len(names) != 1 else ' is'} active, such as "
                + ", ".join(names[:3]) + ".", "integration_connectors_active")
        for area in ("SAP", "ERP", "CAD"):
            a = c.get(area) or {}
            if a.get("db_configuration_flag"):
                add("warn", f"{area} preferences have been customised although no {area} connector is deployed.",
                    f"pref_area:{area}")
        dormant = (c.get("ERP") or {}).get("dormant_artifacts") or []
        if dormant and big == 0:
            add("info", f"{len(dormant)} ERP sample files ship with Teamcenter but were never loaded.")
    except (KeyError, TypeError, AttributeError):
        pass
    live = inv.get("live_db_config") or {}
    if not live.get("authenticated"):
        add("warn", "The database was not read, so preferences, transfer modes and workflows are not included.")
        return f
    s = live.get("summary") or {}
    try:
        h = live["workflow"]["integration_handlers_in_use"]
        if h.get("status") == "ok":
            used = h.get("by_handler") or {}
            n, total = h.get("integration_handler_instances", 0), h.get("handler_instances_total", 0)
            if n:
                add("info", f"Only {n} of {total} workflow handler instances {'does' if n == 1 else 'do'} integration work: "
                    + ", ".join(sorted(used)) + ".", "workflow_integration_handler_instances")
            else:
                add("good", f"None of the {total} workflow handler instances does integration work.",
                    "workflow_integration_handler_instances")
    except (KeyError, TypeError, AttributeError):
        pass
    if s.get("dispatcher_requests") == 0:
        add("good", "There are no Dispatcher requests in the database.", "dispatcher_requests")
    elif s.get("dispatcher_requests"):
        add("info", f"There are {s['dispatcher_requests']:,} Dispatcher requests in the database.", "dispatcher_requests")
    cu, mo = s.get("integration_preferences_custom"), s.get("integration_preferences_modified")
    if cu or mo:
        add("warn" if cu else "info", f"{cu or 0} integration preferences were defined by this site and {mo or 0} Siemens ones were changed.",
            "integration_preferences_custom" if cu else "integration_preferences_modified")
    return f


def make_result(report: dict, out: str, prev_report: dict | None = None, mode: str = "scan") -> dict:
    """Everything the results page needs, from a saved or fresh report."""
    inv = report["integration_inventory"]
    details = build_details(inv)
    changes = build_changes((prev_report or {}).get("integration_inventory"), inv, details)
    if changes:
        details.update(changes.pop("details"))
    return {"out": out, "mode": mode, "scanned_at": _scanned_at(inv), "totals": inv.get("totals") or {},
            "findings": build_findings(inv), "connectors": (inv.get("integration_connectors") or {}).get("summary") or {},
            "live": inv.get("live_db_config") or {}, "details": details, "changes": changes}


def _format(ctx):
    """Exchange format of a transfer mode from its context string; the raw string stays in the row details."""
    if not ctx:
        return ""
    if ctx in TRANSFER_CONTEXT:
        return TRANSFER_CONTEXT[ctx]
    if "TIE" in ctx:
        return "TC XML"
    if "PIE" in ctx:
        return "PLM XML"
    return "Other"


def build_details(inv: dict) -> dict:
    """Rows behind every dashboard tile, keyed like the tiles. `inv` is report["integration_inventory"].
    A section that is missing or shaped differently yields no entry, never an error."""
    out: dict[str, dict] = {}

    def add(key, fn):
        try:
            t = fn()
        except (KeyError, TypeError, AttributeError, ValueError):
            return
        if t is not None:
            out[key] = t

    def connectors():
        c = inv["integration_connectors"]
        rows = [[x.get("name"), (x.get("type") or "").replace("_", " ").capitalize(), x.get("basis"), "Active"]
                for x in c.get("other", [])]
        for area in ("SAP", "ERP", "CAD"):
            a = c.get(area) or {}
            for x in a.get("active", []):
                rows.append([x if isinstance(x, str) else x.get("name"), area, "", "Active"])
            if not a.get("active"):
                rows.append([f"{area} connector", area, a.get("evidence", ""), "Not deployed"])
        return _table("Integration connectors", ["Connector", "Type", "Basis", "Status"], rows,
                      "SAP, ERP and CAD rows show why each one counts as 0.")

    def mappings():
        m = inv["integration_mappings"]
        rows = [[f["file"], "Transfer-mode file loaded into the database", f.get("transfer_modes"),
                 f.get("closure_rules"), f.get("property_sets")]
                for f in m["transfer_modes_and_closure_rules"]["imported_to_database"]]
        rows += [[f, "Solr mapping generated by the indexer", "", "", ""] for f in m.get("indexer_generated_xslt", [])]
        return _table("Mapping configurations", ["File", "Kind", "Transfer modes", "Closure rules", "Property sets"], rows)

    def pipelines():
        p = inv["pipeline_definitions"]
        rows = []
        for t in p["search_indexing_pipeline"]["types"]:
            public = set(t.get("public_flows") or [])
            rows += [[f, "Search-indexer flow", t.get("type"), f in public] for f in t.get("flows", [])]
        rows += [[s, "Microservice", "", ""] for s in p["microservice_pipeline"]["services"]]
        return _table("Pipeline definitions", ["Name", "Kind", "Indexing type", "Public flow"], rows)

    def jobs():
        j = inv["scheduled_sync_jobs"]
        rows = [[x.get("job"), x.get("time_window"),
                 f"Every {x['interval_seconds']:,} s" if x.get("interval_seconds") else "", x.get("enabled")]
                for x in j.get("indexer_sync_jobs", [])]
        return _table("Scheduled sync jobs", ["Job", "Time window", "Interval", "Enabled"], rows,
                      "The tile counts the enabled schedules; disabled ones are listed too.")

    def addon_group(group, title):
        def fn():
            g = inv["third_party_addons"]["by_group"][group]
            rows = [[x.get("name"), x.get("version"), x.get("publisher"), GROUP_NAMES.get(k, k.replace("_", " "))]
                    for k, items in g.items() for x in items]
            return _table(title, ["Name", "Version", "Publisher", "Group"], rows)
        return fn

    live = inv.get("live_db_config") or {}
    prefs = live.get("preferences") or {}

    def pref_rows():
        full = prefs.get("integration_related")
        if full is not None:
            return full, ""
        rows = [dict(x, category=cat) for cat, v in (prefs.get("changed_or_custom") or {}).items() for x in v]
        return sorted(rows, key=lambda x: x["name"].lower()), \
            "This scan kept only changed and custom preferences; the next live scan lists all of them."

    def pref_table(title, wanted=None, area=None):
        def fn():
            if prefs.get("status") != "ok":
                return None
            rows, note = pref_rows()
            if wanted:
                rows, note = [r for r in rows if r["status"] == wanted], ""
            if area:
                rows = [r for r in rows if r["category"] == area]
            def more(r):
                vals, n = r.get("values") or [], r.get("value_count", len(r.get("values") or []))
                out = [["Values" if n != 1 else "Value", "\n".join(_txt(v) for v in vals) or "(empty)"]]
                if n > len(vals):
                    out.append(["Note", f"The scan kept the first {len(vals)} of {n} values."])
                out.append(["Where it is set", {"custom_definition": "Defined by this site, not by Siemens",
                                                "modified_from_cots": "A Siemens preference with a changed value",
                                                "cots_default": "A Siemens preference at its delivered value"}.get(r["status"], r["status"])])
                return out
            return _table(title, ["Preference", "Area", "Status", "Value"],
                          [[r["name"], PREF_AREAS.get(r["category"], r["category"]), PREF_STATUS.get(r["status"], r["status"]),
                            _txt(r.get("values"))[:200] + (" …" if r.get("value_count", 0) > len(r.get("values") or []) else "")]
                           for r in rows], note, [more(r) for r in rows])
        return fn

    def audit(items, owned=True):
        """Owner / last-changed columns, only when the scan recorded them (scans before 2026-12-03 did not)."""
        if not any("last_modified" in x for x in items):
            return [], lambda x: [], None, ""
        if owned:
            return (["Owner", "Last changed"], lambda x: [x.get("owner"), x.get("last_modified")],
                    lambda x: [["Last changed by", x.get("last_modified_by") or "(not recorded)"],
                               ["Created", x.get("created") or "(not recorded)"]], "")
        return (["Last saved"], lambda x: [x.get("last_modified")], None,
                "Teamcenter keeps no owner for these, only the date they were last saved. Most have no date at all, because they have not been saved since they were loaded; those show a dash.")

    def transfer(cls, title):
        def fn():
            t = live["transfer_configuration"][cls]
            if t.get("status") != "ok":
                return None
            items = t["items"]
            cols, vals, extra, anote = audit(items, owned=cls not in ("ClosureRule", "PropertySet"))
            if cls == "TransferMode":
                return _table(title, ["Name", "Direction", "Format"] + cols + ["Description"],
                              [[x.get("name"), {"0": "Export", "1": "Import"}.get(str(x.get("direction")), x.get("direction")),
                                _format(x.get("context"))] + vals(x) + [x.get("description")]
                               for x in items],
                              "Format is the exchange the mode is written for: PLM XML, TC XML or Other; the row details show the exact context string.",
                              [[["Context string", x.get("context") or "(none)"]] + (extra(x) if extra else []) for x in items])
            return _table(title, ["Name"] + cols + ["Description"], [[x.get("name")] + vals(x) + [x.get("description")] for x in items],
                          anote, [extra(x) for x in items] if extra else None)
        return fn

    def handlers():
        h = live["workflow"]["integration_handlers_in_use"]
        if h.get("status") != "ok":
            return None
        used = h.get("by_handler") or {}
        allh = h.get("all_handlers") or used
        return _table("Workflow handler instances", ["Handler", "Instances", "Integration"],
                      sorted(([k, v, k in used] for k, v in allh.items()), key=lambda r: (not r[2], -r[1], r[0])),
                      f"{h.get('integration_handler_instances')} of {h.get('handler_instances_total')} handler instances do integration work; they are listed first.")

    def dispatcher():
        d = live["dispatcher_requests"]
        if d.get("status") != "ok":
            return None
        rows = [[k, "State", v] for k, v in (d.get("by_state") or {}).items()]
        rows += [[k, "Provider/service", v] for k, v in (d.get("by_service") or {}).items()]
        return _table("Dispatcher requests", ["Value", "Grouped by", "Requests"], rows)

    def templates():
        w = live["workflow"]["process_templates"]
        if w.get("status") != "ok":
            return None
        if w.get("templates") is not None:
            cols, vals, extra, _ = audit(w["templates"])
            return _table("Workflow process templates", ["Template", "Stage"] + cols,
                          [[x["name"], x["stage"]] + vals(x) for x in w["templates"]], "",
                          [extra(x) for x in w["templates"]] if extra else None)
        return _table("Workflow process templates", ["Template"], [[n] for n in w["names"]],
                      "The next live scan also shows each template's stage.")

    def saved_queries():
        q = live["saved_queries"]
        if q.get("status") != "ok":
            return None
        return _table("Integration-related saved queries", ["Saved query"], [[n] for n in q["integration_related"]],
                      f"{q.get('integration_related_count')} of {q.get('count')} saved queries match export, import, transfer, sync, site or ERP/SAP names.")

    add("integration_connectors_active", connectors)
    add("mapping_configurations_active", mappings)
    add("pipeline_definitions", pipelines)
    add("scheduled_sync_jobs_enabled", jobs)
    add("third_party_teamcenter_addons", addon_group("teamcenter_addons", "Third-party Teamcenter add-ons"))
    add("platform_prerequisites", addon_group("platform_prerequisites", "Platform prerequisites"))
    add("integration_preferences", pref_table("Integration-related preferences"))
    add("integration_preferences_custom", pref_table("Custom preferences", "custom_definition"))
    add("integration_preferences_modified", pref_table("Preferences changed from the Siemens default", "modified_from_cots"))
    for area in (prefs.get("by_category") or {}):           # one list per bar of "preferences by area"
        add(f"pref_area:{area}", pref_table(f"{PREF_AREAS.get(area, area)} preferences", area=area))
    add("db_transfer_modes", transfer("TransferMode", "Transfer modes in the database"))
    add("db_closure_rules", transfer("ClosureRule", "Closure rules in the database"))
    add("db_property_sets", transfer("PropertySet", "Property sets in the database"))
    add("db_transfer_option_sets", transfer("TransferOptionSet", "Transfer option sets in the database"))
    add("workflow_integration_handler_instances", handlers)
    add("dispatcher_requests", dispatcher)
    add("workflow_process_templates", templates)
    add("saved_queries_integration_related", saved_queries)
    return out


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teamcenter integration scan</title>
<style>
:root{color-scheme:light;
 --page:#f4f6f8;--surface:#ffffff;--surface-2:#f1f3f6;--sunken:#eef1f4;--line:#e2e6eb;--line-2:#d3d9e0;
 --text:#191919;--muted:#666666;--faint:#8a929c;--accent:#257de0;--accent-ink:#1b64be;--accent-soft:#e6f0fc;
 --s1:#257de0;--s2:#f47230;--s3:#00b894;--neutral:#c9cfd7;
 --good:#0aac23;--good-ink:#006c10;--good-soft:#e5f6e8;--warn:#fbb315;--warn-ink:#8a5a00;--warn-soft:#fdf3dc;
 --bad:#dc3c3d;--bad-ink:#b3262a;--bad-soft:#fbe8e8;--shadow:0 1px 2px rgba(16,24,40,.05),0 1px 3px rgba(16,24,40,.06);
 --shadow-lg:0 24px 64px rgba(16,24,40,.22)}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;
 --page:#0b0d10;--surface:#15191e;--surface-2:#1b2027;--sunken:#101317;--line:#252b33;--line-2:#323a44;
 --text:#efefef;--muted:#9c9c9c;--faint:#7b838d;--accent:#338ced;--accent-ink:#6aabf1;--accent-soft:#132741;
 --s1:#338ced;--s2:#e76624;--s3:#00a888;--neutral:#46505b;
 --good-ink:#5fd673;--good-soft:#11291a;--warn-ink:#f6c65b;--warn-soft:#2c2412;--bad-ink:#f08a8b;--bad-soft:#311819;
 --shadow:none;--shadow-lg:0 24px 64px rgba(0,0,0,.6)}}
:root[data-theme="dark"]{color-scheme:dark;
 --page:#0b0d10;--surface:#15191e;--surface-2:#1b2027;--sunken:#101317;--line:#252b33;--line-2:#323a44;
 --text:#efefef;--muted:#9c9c9c;--faint:#7b838d;--accent:#338ced;--accent-ink:#6aabf1;--accent-soft:#132741;
 --s1:#338ced;--s2:#e76624;--s3:#00a888;--neutral:#46505b;
 --good-ink:#5fd673;--good-soft:#11291a;--warn-ink:#f6c65b;--warn-soft:#2c2412;--bad-ink:#f08a8b;--bad-soft:#311819;
 --shadow:none;--shadow-lg:0 24px 64px rgba(0,0,0,.6)}
*{box-sizing:border-box}
html,body{margin:0;background:var(--page);color:var(--text);font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;
 -webkit-font-smoothing:antialiased}
button,input{font:inherit;color:inherit}
.hidden{display:none!important}
/* top bar */
.top{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:14px;height:60px;padding:0 24px;
 background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:saturate(1.4) blur(8px);border-bottom:1px solid var(--line)}
.mark{width:30px;height:30px;border-radius:8px;background:var(--accent);display:grid;place-items:center;flex:none}
.mark svg{width:18px;height:18px}
.brand b{display:block;font-size:15px;font-weight:600;letter-spacing:-.01em}
.brand span{display:block;font-size:12px;color:var(--muted);margin-top:-2px}
.top .grow{flex:1}
.pill{display:inline-flex;align-items:center;gap:7px;height:28px;padding:0 11px;border-radius:999px;border:1px solid var(--line);
 background:var(--surface);color:var(--muted);font-size:12.5px;white-space:nowrap}
.pill i{width:8px;height:8px;border-radius:50%;background:var(--faint)}
.pill.run i{background:var(--accent);animation:pulse 1.1s infinite}.pill.ok i{background:var(--good)}
.pill.warn i{background:var(--warn)}.pill.bad i{background:var(--bad)}
.timer{font-variant-numeric:tabular-nums;color:var(--muted);font-size:12.5px;min-width:44px;text-align:right}
.iconbtn{width:34px;height:34px;border-radius:8px;border:1px solid var(--line);background:var(--surface);cursor:pointer;
 display:grid;place-items:center;color:var(--muted)}
.iconbtn:hover{color:var(--text);border-color:var(--line-2)}
.iconbtn svg{width:17px;height:17px}
@keyframes pulse{50%{opacity:.3}}
/* layout */
.wrap{max-width:1240px;margin:0 auto;padding:28px 24px 64px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow)}
.card-h{display:flex;align-items:baseline;gap:10px;padding:16px 20px 0}
.card-h h2{margin:0;font-size:14px;font-weight:600}
.card-h .sub{color:var(--muted);font-size:12.5px}
.card-b{padding:16px 20px 20px}
.eyebrow{font-size:11.5px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--faint);margin:0 0 10px}
/* sign-in view */
.gate{display:grid;grid-template-columns:minmax(0,420px) minmax(0,1fr);gap:24px;align-items:start;max-width:980px;margin:4vh auto 0}
.gate h1{font-size:24px;letter-spacing:-.02em;margin:0 0 6px;font-weight:600}
.gate .lede{color:var(--muted);margin:0 0 22px}
label{display:block;font-size:12.5px;font-weight:500;color:var(--muted);margin:14px 0 6px}
.field{width:100%;height:40px;padding:0 12px;border-radius:8px;border:1px solid var(--line-2);background:var(--surface)}
.field:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.btns{display:flex;gap:10px;margin-top:20px}
.btn{height:40px;padding:0 16px;border-radius:8px;border:1px solid var(--line-2);background:var(--surface);cursor:pointer;font-weight:500}
.btn:hover{background:var(--surface-2)}
.btn.primary{flex:1;background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{background:var(--accent-ink)}
.btn:disabled{opacity:.5;cursor:default}
.err{display:none;margin-top:14px;padding:10px 12px;border-radius:8px;background:var(--bad-soft);color:var(--bad-ink);font-size:13px}
.fine{display:flex;gap:8px;align-items:flex-start;color:var(--muted);font-size:12.5px;margin:18px 0 0}
.fine svg{flex:none;width:15px;height:15px;margin-top:2px}
/* steps */
.steps{list-style:none;margin:0;padding:0;position:relative}
.steps li{position:relative;display:flex;align-items:center;gap:12px;padding:9px 0}
.steps li:not(:last-child)::after{content:"";position:absolute;left:10px;top:31px;bottom:-9px;width:2px;background:var(--line)}
.steps li.s-ok:not(:last-child)::after{background:color-mix(in srgb,var(--good) 45%,var(--line))}
.dot{position:relative;z-index:1;width:22px;height:22px;border-radius:50%;flex:none;display:grid;place-items:center;
 border:2px solid var(--line-2);background:var(--surface)}
.dot svg{width:12px;height:12px;display:none}
.s-running .dot{border-color:var(--accent)}
.s-running .dot::after{content:"";width:8px;height:8px;border-radius:50%;background:var(--accent);animation:pulse 1.1s infinite}
.s-ok .dot{background:var(--good);border-color:var(--good)}.s-ok .dot .i-ok{display:block}
.s-partial .dot,.s-not_available .dot,.s-skipped .dot{background:var(--warn);border-color:var(--warn)}
.s-partial .dot .i-warn,.s-not_available .dot .i-warn,.s-skipped .dot .i-warn{display:block}
.s-error .dot{background:var(--bad);border-color:var(--bad)}.s-error .dot .i-bad{display:block}
.steps .lbl{flex:1}.s-pending .lbl{color:var(--muted)}.s-running .lbl{font-weight:600}
.steps .st{font-size:12px;color:var(--muted)}
/* results layout */
.results{display:grid;grid-template-columns:210px minmax(0,1fr);gap:28px;align-items:start}
.side{position:sticky;top:84px;display:grid;gap:18px}
.nav{display:grid;gap:2px}
.nav a{display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:8px;color:var(--muted);text-decoration:none;font-size:13.5px}
.nav a:hover{background:var(--surface-2);color:var(--text)}
.nav a.on{background:var(--accent-soft);color:var(--accent-ink);font-weight:600}
.nav a .n{margin-left:auto;font-size:12px;color:var(--faint);font-variant-numeric:tabular-nums}
.side .steps li{padding:5px 0;font-size:12.5px}.side .steps li:not(:last-child)::after{top:25px;bottom:-5px;left:8px}
.side .dot{width:18px;height:18px}.side .dot svg{width:10px;height:10px}
.main{display:grid;gap:28px;min-width:0}
section{scroll-margin-top:80px}
section h3{font-size:18px;letter-spacing:-.01em;margin:0 0 4px;font-weight:600}
section .sec-sub{color:var(--muted);margin:0 0 16px;font-size:13.5px}
.banner{display:flex;gap:14px;align-items:flex-start;padding:16px 18px;border-radius:12px;border:1px solid}
.banner svg{flex:none;width:20px;height:20px;margin-top:1px}
.banner b{display:block;font-weight:600}
.banner span{color:var(--muted);font-size:13px;overflow-wrap:anywhere}
.banner.good{background:var(--good-soft);border-color:color-mix(in srgb,var(--good) 30%,transparent)}.banner.good svg{color:var(--good)}
.banner.warn{background:var(--warn-soft);border-color:color-mix(in srgb,var(--warn) 40%,transparent)}.banner.warn svg{color:var(--warn-ink)}
.banner.bad{background:var(--bad-soft);border-color:color-mix(in srgb,var(--bad) 35%,transparent)}.banner.bad svg{color:var(--bad)}
.hero{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}
.hero .card{padding:16px 18px}
.hero .v{font-size:30px;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums;line-height:1.15}
.hero .k{color:var(--muted);font-size:13px}
.hero .note{font-size:12px;color:var(--faint);margin-top:6px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px}
.tile{position:relative;background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:14px 16px;box-shadow:var(--shadow)}
.tile .v{font-size:24px;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.tile .k{color:var(--muted);font-size:12.5px;margin-top:1px}
.tile .v.none{color:var(--faint)}
.tile.click{cursor:pointer;transition:border-color .12s,box-shadow .12s,transform .12s}
.tile.click:hover,.tile.click:focus-visible{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px var(--accent-soft)}
.tile .more{position:absolute;top:12px;right:12px;color:var(--faint);opacity:0;transition:opacity .12s}
.tile .more svg{width:15px;height:15px}
.tile.click:hover .more,.tile.click:focus-visible .more{opacity:1;color:var(--accent)}
.grid2{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:16px}
.stack{display:grid;gap:16px}
/* charts */
.bars{display:grid;gap:4px}
.bar{display:grid;grid-template-columns:minmax(120px,190px) minmax(0,1fr) 40px;align-items:center;gap:12px;padding:5px 6px;margin:0 -6px;
 border-radius:6px;font-size:13px}
.bar .track{height:10px;border-radius:0 4px 4px 0;background:var(--sunken);overflow:hidden}
.bar .fill{height:100%;border-radius:0 4px 4px 0;background:var(--s1);min-width:2px}
.bar .n{text-align:right;font-variant-numeric:tabular-nums;color:var(--muted)}
.bar.click{cursor:pointer}
.bar.click:hover,.bar.click:focus-visible{background:var(--surface-2);outline:none}
.bar.click:hover .lab,.bar.click:focus-visible .lab{color:var(--accent-ink)}
.hint{font-size:12px;color:var(--faint);margin-top:10px}
.seg{display:flex;gap:2px;height:14px;margin:6px 0 10px}
.seg span{height:100%;min-width:3px}
.seg span:first-child{border-radius:4px 0 0 4px}.seg span:last-child{border-radius:0 4px 4px 0}
.seg span:only-child{border-radius:4px}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12.5px;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.legend b{color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.mini h4{margin:0;font-size:13px;font-weight:600}
.mini + .mini{margin-top:18px;padding-top:16px;border-top:1px solid var(--line)}
.tip{position:fixed;z-index:30;pointer-events:none;background:var(--text);color:var(--surface);font-size:12px;padding:6px 9px;border-radius:6px;
 white-space:nowrap;transform:translate(-50%,calc(-100% - 10px))}
/* status table */
table.st{width:100%;border-collapse:collapse;font-size:13.5px}
table.st td{padding:10px 0;border-top:1px solid var(--line)}
table.st tr:first-child td{border-top:0}
table.st td:last-child{text-align:right}
.chip{white-space:nowrap;display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:500;background:var(--surface-2);color:var(--muted)}
.chip svg{width:12px;height:12px}
.chip.good{background:var(--good-soft);color:var(--good-ink)}.chip.warn{background:var(--warn-soft);color:var(--warn-ink)}
.chip.bad{background:var(--bad-soft);color:var(--bad-ink)}.chip.info{background:var(--accent-soft);color:var(--accent-ink)}
.issues{margin:0;padding:0;list-style:none;display:grid;gap:8px}
.issues li{display:flex;gap:10px;font-size:13px;color:var(--muted)}
.issues li b{color:var(--text);font-weight:600;white-space:nowrap}
.empty{color:var(--muted);text-align:center;padding:36px 0}
/* overlay */
.overlay{position:fixed;inset:0;z-index:20;display:flex;align-items:center;justify-content:center;padding:4vh 4vw;
 background:color-mix(in srgb,#0b0d10 55%,transparent);backdrop-filter:blur(3px)}
.overlay.hidden{display:none}
.modal{min-width:0;max-width:100%;width:min(1040px,100%);height:min(740px,100%);display:flex;flex-direction:column;
 background:var(--surface);border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow-lg)}
.mhead{display:flex;align-items:center;gap:12px;padding:16px 20px;border-bottom:1px solid var(--line)}
.mhead h3{margin:0;font-size:16px;font-weight:600}
.count{padding:2px 9px;border-radius:999px;background:var(--surface-2);color:var(--muted);font-size:12px;white-space:nowrap}
.search{position:relative;margin-left:auto;flex:0 1 280px;min-width:130px}
.search svg{position:absolute;left:10px;top:50%;transform:translateY(-50%);width:15px;height:15px;color:var(--faint)}
.search input{width:100%;height:36px;padding:0 10px 0 32px;border-radius:8px;border:1px solid var(--line-2);background:var(--surface)}
.search input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.mnote{padding:10px 20px 0;color:var(--muted);font-size:12.5px}.mnote:empty{display:none}
.mbody{flex:1;min-width:0;overflow:auto;padding:6px 20px 18px}
table.list{width:100%;border-collapse:collapse;font-size:13px}
table.list th{position:sticky;top:0;background:var(--surface);text-align:left;color:var(--muted);font-weight:600;font-size:12px;
 padding:10px;border-bottom:1px solid var(--line);cursor:pointer;user-select:none;white-space:nowrap}
table.list th:hover{color:var(--text)}
table.list th .arrow{color:var(--accent)}
table.list td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:break-word}
table.list tr:hover td{background:var(--surface-2)}
table.list td.num{text-align:right;font-variant-numeric:tabular-nums}
.mempty{color:var(--muted);text-align:center;padding:40px 0}
table.list td .blank{color:var(--faint)}
table.list th:focus-visible,table.list tr.has-more:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
table.list tr.has-more{cursor:pointer}
table.list tr.has-more td:first-child{position:relative;padding-left:24px}
table.list tr.has-more td:first-child::before{content:"▸";position:absolute;left:8px;top:8px;color:var(--faint);transition:transform .12s}
table.list tr.has-more[aria-expanded="true"] td:first-child::before{transform:rotate(90deg)}
table.list tr.more-row td{background:var(--surface-2)}
dl.more{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:6px 18px;margin:4px 0 4px 14px;font-size:12.5px}
dl.more dt{color:var(--muted)}dl.more dd{margin:0;white-space:pre-wrap;word-break:break-word}
.findings{margin-top:14px}
.findings ul{list-style:none;margin:0;padding:0;display:grid;gap:2px}
.findings li{display:flex;gap:10px;align-items:flex-start;padding:7px 8px;margin:0 -8px;border-radius:8px;font-size:13.5px}
.findings li svg{flex:none;width:16px;height:16px;margin-top:2px}
.findings li.good svg{color:var(--good)}.findings li.warn svg{color:var(--warn-ink)}.findings li.info svg{color:var(--accent)}
.findings li.click{cursor:pointer}.findings li.click:hover,.findings li.click:focus-visible{background:var(--surface-2);outline:none}
.findings li .go{margin-left:auto;color:var(--faint);font-size:12px;white-space:nowrap}
.printonly{display:none}
@media print{
 @page{margin:14mm}
 html,body{background:#fff!important}
 .top .grow,.gsearch,#theme,#pdf,.timer,.side,.tile .more,.hint,.findings li .go,.mhead .search,.mhead .tbtn,#mx{display:none!important}
 .top{position:static;backdrop-filter:none;background:#fff;border-bottom:1px solid #ccc}
 .wrap{max-width:none;padding:12px 0}
 .results{display:block}
 .card,.tile,.banner,.hero .card{box-shadow:none!important;break-inside:avoid}
 section{break-inside:auto;margin-bottom:18px}.tiles,.hero,.grid2{break-inside:avoid}
 .printonly{display:block;color:#666;font-size:11px;margin-top:4px}
 body.print-list .wrap,body.print-list .top{display:none!important}
 body.print-list .overlay{position:static;display:block!important;padding:0;background:none;backdrop-filter:none}
 body.print-list .modal{width:auto;height:auto;border:0;box-shadow:none}
 body.print-list .mbody{overflow:visible}
 table.list tr{break-inside:avoid}table.list th{position:static}
 table.list td{word-break:normal;overflow-wrap:break-word}.screenonly{display:none!important}
 table.list tr.has-more td:first-child::before{content:none}
}
.tbtn{height:36px;padding:0 12px;border-radius:8px;border:1px solid var(--line-2);background:var(--surface);cursor:pointer;font-size:13px;
 display:inline-flex;align-items:center;gap:6px;white-space:nowrap;color:var(--text)}
.tbtn:hover{background:var(--surface-2)}.tbtn svg{width:14px;height:14px}
.toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:40;background:var(--text);color:var(--surface);
 padding:8px 14px;border-radius:8px;font-size:13px}
.gsearch{position:relative;flex:0 1 300px;min-width:150px}
.gsearch svg{position:absolute;left:10px;top:50%;transform:translateY(-50%);width:15px;height:15px;color:var(--faint)}
.gsearch input{width:100%;height:34px;padding:0 10px 0 32px;border-radius:8px;border:1px solid var(--line);background:var(--surface)}
.gsearch input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.pw{position:relative}.pw .field{padding-right:44px}
.pw button{position:absolute;right:4px;top:4px;width:32px;height:32px;border:0;border-radius:6px;background:transparent;cursor:pointer;
 color:var(--muted);display:grid;place-items:center}
.pw button:hover{color:var(--text);background:var(--surface-2)}.pw button svg{width:17px;height:17px}
.caps{display:none;margin-top:6px;font-size:12.5px;color:var(--warn-ink)}
.stopped{margin-top:14px;padding:12px 14px;border-radius:8px;background:var(--bad-soft);color:var(--bad-ink);font-size:13px}
.chg{display:flex;gap:6px;margin-top:6px;font-size:12px;font-variant-numeric:tabular-nums}
.chg span{padding:1px 7px;border-radius:999px;background:var(--surface-2);color:var(--muted)}
.chg .a{background:var(--good-soft);color:var(--good-ink)}.chg .r{background:var(--bad-soft);color:var(--bad-ink)}
.chg .c{background:var(--warn-soft);color:var(--warn-ink)}
@media (max-width:980px){.results{grid-template-columns:1fr}.side{position:static}.hero{grid-template-columns:repeat(2,minmax(0,1fr))}
 .grid2{grid-template-columns:1fr}.gate{grid-template-columns:1fr}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
 <symbol id="i-ok" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></symbol>
 <symbol id="i-warn" viewBox="0 0 16 16"><path d="M8 4v5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="8" cy="12" r="1.3" fill="currentColor"/></symbol>
 <symbol id="i-bad" viewBox="0 0 16 16"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></symbol>
 <symbol id="i-arrow" viewBox="0 0 16 16"><path d="M5 11L11 5M6 5h5v5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></symbol>
 <symbol id="i-lock" viewBox="0 0 16 16"><rect x="3" y="7" width="10" height="7" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M5.5 7V5a2.5 2.5 0 015 0v2" fill="none" stroke="currentColor" stroke-width="1.5"/></symbol>
 <symbol id="i-search" viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M10.5 10.5L14 14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></symbol>
 <symbol id="i-eye" viewBox="0 0 16 16"><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/></symbol>
 <symbol id="i-eye-off" viewBox="0 0 16 16"><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M2.5 13.5l11-11" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></symbol>
 <symbol id="i-copy" viewBox="0 0 16 16"><rect x="5" y="5" width="8.5" height="8.5" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M3 10.5V3.8C3 3.4 3.4 3 3.8 3h6.7" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></symbol>
 <symbol id="i-down" viewBox="0 0 16 16"><path d="M8 2.5v8M4.5 7.5L8 11l3.5-3.5M3 13.5h10" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></symbol>
 <symbol id="i-sun" viewBox="0 0 16 16"><circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></symbol>
 <symbol id="i-moon" viewBox="0 0 16 16"><path d="M13 9.5A5.5 5.5 0 016.5 3a5.5 5.5 0 106.5 6.5z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></symbol>
</svg>
<header class="top">
 <div class="mark"><svg viewBox="0 0 18 18"><path d="M3 5h12M3 9h8M3 13h10" stroke="#fff" stroke-width="2" stroke-linecap="round"/></svg></div>
 <div class="brand"><b>Integration inventory</b><span id="tcurl">Teamcenter</span></div>
 <div class="grow"></div>
 <div class="gsearch hidden" id="gs"><svg><use href="#i-search"/></svg><input id="gq" type="search" placeholder="Search all lists" aria-label="Search all lists"></div>
 <button type="button" class="tbtn hidden" id="pdf" title="Print this page, or save it as a PDF"><svg><use href="#i-down"/></svg>Save as PDF</button>
 <span class="timer" id="timer"></span>
 <span class="pill" id="phase"><i></i><span>Starting</span></span>
 <button class="iconbtn" id="theme" type="button" aria-label="Switch light or dark mode" title="Switch light or dark mode"><svg><use href="#i-moon"/></svg></button>
</header>

<main class="wrap">
 <!-- sign-in and progress -->
 <div class="gate" id="gate">
  <div class="card" id="logincard"><div class="card-b" style="padding:28px">
   <h1>Sign in to Teamcenter</h1>
   <p class="lede">Read-only scan of integration configuration.</p>
   <form id="f" autocomplete="off">
    <label for="u">User</label><input class="field" id="u" name="u" autocomplete="username" required>
    <label for="p">Password</label><div class="pw"><input class="field" id="p" name="p" type="password" autocomplete="current-password" required>
     <button type="button" id="peek" aria-label="Show password" aria-pressed="false" title="Show password"><svg><use href="#i-eye"/></svg></button></div>
    <div class="caps" id="caps" role="status">Caps Lock is on</div>
    <div class="btns"><button type="submit" class="btn primary" id="go">Sign in and scan</button>
     <button type="button" class="btn" id="cancel">Cancel</button></div>
    <div class="err" id="err" role="alert"></div>
   </form>
   <p class="fine"><svg><use href="#i-lock"/></svg>The password goes only to the Teamcenter login and is never saved.</p>
  </div></div>
  <div class="card" id="progcard"><div class="card-h"><h2>Progress</h2><span class="sub" id="progsub">Waiting to start</span></div>
   <div class="card-b"><ul class="steps" id="steps"></ul><div class="stopped hidden" id="stopped" role="alert"></div></div></div>
 </div>

 <!-- results -->
 <div class="results hidden" id="results">
  <aside class="side">
   <nav class="nav" id="nav"></nav>
   <div class="card"><div class="card-b" style="padding:14px 16px"><p class="eyebrow" style="margin-bottom:6px">Scan steps</p>
    <ul class="steps" id="steps2"></ul></div></div>
  </aside>
  <div class="main" id="main"></div>
 </div>
</main>

<div class="overlay hidden" id="ov" role="dialog" aria-modal="true" aria-labelledby="mt">
 <div class="modal">
  <div class="mhead"><h3 id="mt"></h3><span class="count" id="mc"></span>
   <div class="search"><svg><use href="#i-search"/></svg><input id="mq" type="search" placeholder="Filter the list" aria-label="Filter the list"></div>
   <button type="button" class="tbtn" id="mcopy" title="Copy the rows shown, to paste into Excel"><svg><use href="#i-copy"/></svg>Copy</button>
   <button type="button" class="tbtn" id="mcsv" title="Download the rows shown as a CSV file"><svg><use href="#i-down"/></svg>CSV</button>
   <button type="button" class="tbtn" id="mprint" title="Print this list, or save it as a PDF">Print</button>
   <button type="button" class="iconbtn" id="mx" aria-label="Close"><svg><use href="#i-bad"/></svg></button></div>
  <div class="mnote" id="mn"></div>
  <div class="mbody"><table class="list"><thead id="mh"></thead><tbody id="mb"></tbody></table>
   <div class="mempty hidden" id="me">Nothing matches the filter.</div></div>
 </div>
</div>
<div class="tip hidden" id="tip"></div>
<div class="toast hidden" id="toast" role="status"></div>

<script>
const T="__TOKEN__";const $=id=>document.getElementById(id);
const STATUS={pending:"",running:"Running",ok:"Done",partial:"Partial",not_available:"Not read",skipped:"Skipped",error:"Failed"};
const PHASE={starting:["Scanning installation","run"],login:["Waiting for sign-in","warn"],running:["Scanning","run"],done:["Finished","ok"],failed:["Stopped","bad"]};
const CAT={data_exchange:"Data exchange",messaging_notification:"Messaging and notification",CAD:"CAD",
 generic_integration:"Generic integration",search_indexing:"Search indexing",office:"Office",
 api_gateway_microservices:"API gateway and microservices",ERP:"ERP",SAP:"SAP",dispatcher_translation:"Dispatcher translation"};
const AREAS={preferences:"Preferences",saved_queries:"Saved queries",transfer_configuration:"Transfer configuration",
 workflow:"Workflow",dispatcher_requests:"Dispatcher requests"};
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
function icon(id){const s=document.createElementNS("http://www.w3.org/2000/svg","svg");const u=document.createElementNS("http://www.w3.org/2000/svg","use");
 u.setAttribute("href","#"+id);s.append(u);return s}
const fmt=v=>v==null?"—":Number(v).toLocaleString();

/* theme: follows the OS until the user picks one */
function applyTheme(t){if(t)document.documentElement.setAttribute("data-theme",t);else document.documentElement.removeAttribute("data-theme");
 const dark=t?t==="dark":matchMedia("(prefers-color-scheme: dark)").matches;$("theme").firstElementChild.firstElementChild.setAttribute("href",dark?"#i-sun":"#i-moon")}
let theme=null;try{theme=localStorage.getItem("tcscan-theme")}catch(e){}
applyTheme(theme);
$("theme").addEventListener("click",()=>{const dark=document.documentElement.getAttribute("data-theme")?document.documentElement.getAttribute("data-theme")==="dark"
 :matchMedia("(prefers-color-scheme: dark)").matches;theme=dark?"light":"dark";try{localStorage.setItem("tcscan-theme",theme)}catch(e){}applyTheme(theme)});

let prefilled=false,rendered=false,busy=false,startedAt=null,endedAt=null;
async function api(path,body){const r=await fetch(path,{method:body?"POST":"GET",headers:Object.assign({"X-Token":T},
 body?{"Content-Type":"application/json"}:{}),body:body?JSON.stringify(body):undefined});return [r.status,await r.json()]}
$("f").addEventListener("submit",async ev=>{ev.preventDefault();if(busy)return;busy=true;$("go").disabled=true;$("err").style.display="none";
 const user=$("u").value.trim(),password=$("p").value;$("p").value="";if($("p").type!=="password")$("peek").click();
 const [code,res]=await api("/login",{user,password});busy=false;
 if(code!==200){$("go").disabled=false;$("err").textContent=res.error||"Sign-in was not accepted";$("err").style.display="block"}});
$("cancel").addEventListener("click",()=>api("/cancel",{}));
$("peek").addEventListener("click",()=>{const p=$("p"),show=p.type==="password";p.type=show?"text":"password";
 $("peek").setAttribute("aria-pressed",String(show));$("peek").setAttribute("aria-label",show?"Hide password":"Show password");
 $("peek").title=show?"Hide password":"Show password";$("peek").firstElementChild.firstElementChild.setAttribute("href",show?"#i-eye-off":"#i-eye");p.focus()});
const capsCheck=e=>{if(e.getModifierState)$("caps").style.display=e.getModifierState("CapsLock")?"block":"none"};
$("p").addEventListener("keydown",capsCheck);$("p").addEventListener("keyup",capsCheck);
$("p").addEventListener("blur",()=>{$("caps").style.display="none"});

function renderSteps(ul,steps){ul.textContent="";for(const s of steps){const li=el("li","s-"+s.status),d=el("span","dot");
 d.append(icon("i-ok"),icon("i-warn"),icon("i-bad"));d.children[0].classList.add("i-ok");d.children[1].classList.add("i-warn");d.children[2].classList.add("i-bad");
 li.append(d,el("span","lbl",s.label),el("span","st",STATUS[s.status]||""));ul.append(li)}}
function setPhase(p){const [t,c]=PHASE[p]||[p,""];const pill=$("phase");pill.className="pill "+c;pill.lastElementChild.textContent=t}
setInterval(()=>{if(!startedAt)return;const s=Math.round(((endedAt||Date.now())-startedAt)/1000);$("timer").textContent=Math.floor(s/60)+":"+String(s%60).padStart(2,"0")},500);

/* list overlay */
let DETAILS={};
function tile(v,k,key){const t=el("div","tile");t.append(el("div","v"+(v==null?" none":""),fmt(v)),el("div","k",k));
 if(key&&DETAILS[key]){t.classList.add("click");t.tabIndex=0;t.setAttribute("role","button");t.title="Show the list";
  const m=el("span","more");m.append(icon("i-arrow"));t.append(m);t.addEventListener("click",()=>openList(key));
  t.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openList(key)}})}
 return t}
const CHIPS={"Active":"good","Done":"good","Yes":"good","Default":"","Changed":"warn","Custom":"info","Not deployed":"","No":"",
 "Export":"","Import":"info","Online":"good","Obsolete":"warn","Offline":"","Added":"good","Removed":"bad","Before":""};
let cur=null,sortCol=-1,sortDir=1,lastFocus=null,shown=[];
function isNum(s){return s!==""&&/^-?[\d,]+(\.\d+)?$/.test(s)}
function drawList(focusCol){const d=DETAILS[cur];const q=$("mq").value.trim().toLowerCase();
 let idx=d.rows.map((r,i)=>i).filter(i=>!q||d.rows[i].some(c=>c.toLowerCase().includes(q)));
 if(sortCol>=0)idx=idx.slice().sort((ia,ib)=>{const x=d.rows[ia][sortCol],y=d.rows[ib][sortCol];
  const c=isNum(x)&&isNum(y)?parseFloat(x.replace(/,/g,""))-parseFloat(y.replace(/,/g,"")):x.localeCompare(y,undefined,{sensitivity:"base"});return c*sortDir});
 const tr=el("tr");d.columns.forEach((c,i)=>{const th=el("th","",c);th.tabIndex=0;th.scope="col";
  th.setAttribute("aria-sort",i===sortCol?(sortDir>0?"ascending":"descending"):"none");th.title="Sort by "+c;
  if(i===sortCol)th.append(el("span","arrow",sortDir>0?" ▲":" ▼"));
  const sortBy=()=>{sortDir=sortCol===i?-sortDir:1;sortCol=i;drawList(i)};
  th.addEventListener("click",sortBy);th.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();sortBy()}});tr.append(th)});
 $("mh").textContent="";$("mh").append(tr);const tb=$("mb");tb.textContent="";
 const frag=document.createDocumentFragment();
 for(const i of idx){const r=d.rows[i],row=el("tr");r.forEach(c=>{const td=el("td",isNum(c)?"num":"");
   if(c&&c in CHIPS){td.append(el("span","chip "+CHIPS[c],c))}else if(c)td.textContent=c;else td.append(el("span","blank","—"));row.append(td)});
  if(d.more&&d.more[i]){row.classList.add("has-more");row.tabIndex=0;row.setAttribute("aria-expanded","false");row.title="Show details";
   const toggle=()=>{const open=row.getAttribute("aria-expanded")==="true";row.setAttribute("aria-expanded",String(!open));
    if(open){row.nextSibling&&row.nextSibling.classList.contains("more-row")&&row.nextSibling.remove();return}
    const mr=el("tr","more-row"),td=el("td");td.colSpan=d.columns.length;const dl=el("dl","more");
    for(const [k,v] of d.more[i]){dl.append(el("dt","",k),el("dd","",v))}td.append(dl);mr.append(td);row.after(mr)};
   row.addEventListener("click",toggle);row.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();toggle()}})}
  frag.append(row)}
 shown=idx.map(i=>d.rows[i]);tb.append(frag);$("mc").textContent=q?idx.length+" of "+d.rows.length:d.rows.length+(d.rows.length===1?" item":" items");
 $("me").classList.toggle("hidden",idx.length>0);
 if(focusCol!=null)$("mh").querySelectorAll("th")[focusCol].focus()}
/* an open list is in the address bar (#list=...), so Back closes it and the link reopens it */
const listHash=k=>"#list="+encodeURIComponent(k);
function openList(key,q,fromHistory){cur=key;sortCol=-1;sortDir=1;lastFocus=document.activeElement;const d=DETAILS[key];
 $("mt").textContent=d.title;$("mn").textContent=d.note||"";if(d.more){$("mn").append(el("span","screenonly",(d.note?" ":"")+"Click a row for details."))}$("mq").value=q||"";drawList();
 $("ov").classList.remove("hidden");document.body.style.overflow="hidden";$("mq").focus();
 if(!fromHistory&&location.hash!==listHash(key))history.pushState({list:key},"",location.pathname+location.search+listHash(key))}
function closeList(fromHistory){if(!cur)return;$("ov").classList.add("hidden");document.body.style.overflow="";cur=null;if(lastFocus)lastFocus.focus();
 if(!fromHistory&&location.hash.startsWith("#list=")){if(history.state&&history.state.list)history.back();
  else history.replaceState(null,"",location.pathname+location.search)}}
addEventListener("popstate",()=>{const h=decodeURIComponent(location.hash.slice(1));
 if(h.startsWith("list=")&&DETAILS[h.slice(5)]){if(cur!==h.slice(5))openList(h.slice(5),"",true)}else closeList(true)});
$("mx").addEventListener("click",()=>closeList());$("ov").addEventListener("click",e=>{if(e.target===$("ov"))closeList()});
$("mq").addEventListener("input",drawList);
function toast(msg){const t=$("toast");t.textContent=msg;t.classList.remove("hidden");clearTimeout(toast.h);toast.h=setTimeout(()=>t.classList.add("hidden"),2200)}
function exportRows(){return [DETAILS[cur].columns].concat(shown)}
const csvCell=c=>{c=String(c);if(/^[=+\-@\t\r]/.test(c))c="'"+c;return /[",\r\n]/.test(c)?'"'+c.replace(/"/g,'""')+'"':c};
$("mcopy").addEventListener("click",async()=>{const txt=exportRows().map(r=>r.map(c=>String(c).replace(/[\t\r\n]+/g," ")).join("\t")).join("\r\n");
 try{await navigator.clipboard.writeText(txt)}catch(e){const ta=el("textarea");ta.value=txt;document.body.append(ta);ta.select();document.execCommand("copy");ta.remove()}
 toast("Copied "+shown.length+(shown.length===1?" row":" rows")+" \u2014 paste into Excel")});
$("mcsv").addEventListener("click",()=>{const csv="\ufeff"+exportRows().map(r=>r.map(csvCell).join(",")).join("\r\n");
 const a=el("a");a.href=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
 a.download=DETAILS[cur].title.replace(/[^\w\- ]+/g,"").trim().replace(/\s+/g,"_").toLowerCase()+".csv";document.body.append(a);a.click();
 setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},1000);toast("Saved "+shown.length+(shown.length===1?" row":" rows")+" as "+a.download)});
/* printing: a light page; with a list open, only that list and all its rows */
let themeBeforePrint=null;
addEventListener("beforeprint",()=>{themeBeforePrint=document.documentElement.getAttribute("data-theme");document.documentElement.setAttribute("data-theme","light");
 document.body.classList.toggle("print-list",!!cur)});
addEventListener("afterprint",()=>{if(themeBeforePrint)document.documentElement.setAttribute("data-theme",themeBeforePrint);else document.documentElement.removeAttribute("data-theme");
 document.body.classList.remove("print-list")});
$("pdf").addEventListener("click",()=>print());$("mprint").addEventListener("click",()=>print());
/* search across every list */
function buildAll(){const rows=[];for(const [k,d] of Object.entries(DETAILS)){if(k.startsWith("pref_area:")||k.startsWith("changes:")||k==="__all")continue;
  for(const r of d.rows)rows.push([d.title,r[0],r.slice(1).filter(Boolean).join(" · ")])}
 DETAILS.__all={title:"Search all lists",columns:["List","Item","Details"],rows,note:"Every row from every list on this page. Type to narrow it down."}}
$("gq").addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();openList("__all",$("gq").value.trim())}});
$("gq").addEventListener("input",()=>{const q=$("gq").value.trim();if(q.length>=2){const v=q;$("gq").value="";openList("__all",v)}});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&cur)closeList()});

/* hover tooltip for chart marks */
function tipOn(node,text){node.addEventListener("mousemove",e=>{const t=$("tip");t.textContent=text;t.style.left=e.clientX+"px";t.style.top=e.clientY+"px";
 t.classList.remove("hidden")});node.addEventListener("mouseleave",()=>$("tip").classList.add("hidden"))}

/* charts */
function clickable(node,key,label){if(!DETAILS[key])return;node.classList.add("click");node.tabIndex=0;node.setAttribute("role","button");
 node.title="Show the "+label;node.addEventListener("click",()=>openList(key));
 node.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openList(key)}})}
function barChart(cats){const box=el("div","bars");const keys=Object.keys(cats).sort((a,b)=>cats[b]-cats[a]);const max=Math.max(...keys.map(k=>cats[k]),1);
 for(const k of keys){const row=el("div","bar"),tr=el("div","track"),f=el("div","fill");f.style.width=(100*cats[k]/max)+"%";tr.append(f);
  row.append(el("span","lab",CAT[k]||k),tr,el("span","n",cats[k]));clickable(row,"pref_area:"+k,(CAT[k]||k)+" preferences");
  tipOn(tr,(CAT[k]||k)+": "+cats[k]+" preferences");box.append(row)}
 return box}
function segBar(title,parts,total){const m=el("div","mini");m.append(el("h4","",title));const seg=el("div","seg"),lg=el("div","legend");
 const sum=total||parts.reduce((a,p)=>a+p.v,0)||1;
 for(const p of parts){if(!p.v)continue;const s=el("span");s.style.width=(100*p.v/sum)+"%";s.style.background=p.c;tipOn(s,p.l+": "+p.v.toLocaleString()+" ("+Math.round(100*p.v/sum)+"%)");seg.append(s)}
 for(const p of parts){const i=el("span"),sw=el("i");sw.style.background=p.c;i.append(sw,document.createTextNode(p.l+" "),el("b","",p.v.toLocaleString()));lg.append(i)}
 m.append(seg,lg);return m}
function section(id,title,sub){const s=el("section");s.id=id;s.append(el("h3","",title));if(sub)s.append(el("p","sec-sub",sub));return s}

function renderResult(st){const r=st.result||{};DETAILS=r.details||{};const live=r.live||{};const tot=r.totals||{};const sum=live.summary||{};
 const main=$("main");main.textContent="";const nav=$("nav");nav.textContent="";const navItems=[];
 const ban=el("div","banner");let kind="good",head="Scan complete",ic="i-ok";
 const when=r.scanned_at?new Date(r.scanned_at).toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"}):"";
 const dur=s=>s>=60?Math.floor(s/60)+" min "+Math.round(s%60)+" s":s+" s";
 const timing=live.elapsed_s==null?"":live.sign_in_wait_s!=null
  ?" · database read in "+dur(live.elapsed_s)
    +(live.login_s!=null?" (Teamcenter login "+dur(live.login_s)+", queries "+dur(Math.max(0,Math.round((live.elapsed_s-live.login_s)*10)/10))+")":"")
    +(live.sign_in_wait_s>=1?" · sign-in took "+dur(live.sign_in_wait_s):"")
  :" · took "+dur(live.elapsed_s)+" including sign-in";
 let line="Saved to "+(r.out||"the inventory file")+timing;
 if(st.phase==="failed"){kind="bad";head=st.message||"The scan stopped";ic="i-bad";line="Nothing was saved from this run. Check the command window for details, then run the scan again."}
 else if(r.mode==="view"){head="Saved inventory"+(when?" from "+when:"");line=(r.out||"")+(live.status&&live.status!=="complete"?" · the database was not fully read in that run":"");
  if(live.status&&live.status!=="complete"){kind="warn";ic="i-warn"}}
 else if(live.status!=="complete"){kind="warn";head=live.authenticated?"Scan finished with some areas not read":"Installation scanned; the database was not read";ic="i-warn"}
 const bt=el("div");bt.append(el("b","",head),el("span","",line),el("span","printonly","Printed "+new Date().toLocaleString()+" from the integration scan dashboard"));
 ban.className="banner "+kind;ban.append(icon(ic),bt);
 const ovs=section("s-overview","Overview","What is connected to this Teamcenter environment.");ovs.append(ban);
 const hasData=!!(r.totals&&Object.keys(r.totals).length);
 const fnd=r.findings||[];
 if(fnd.length&&hasData){const fc=el("div","card findings");const fh=el("div","card-h");fh.append(el("h2","","Key findings"));fc.append(fh);
  const fb=el("div","card-b");fb.style.paddingTop="8px";const ul=el("ul");
  for(const f of fnd){const li=el("li",f.level);li.append(icon(f.level==="good"?"i-ok":f.level==="warn"?"i-warn":"i-arrow"),el("span","",f.text));
   if(f.key&&DETAILS[f.key]){li.classList.add("click");li.tabIndex=0;li.setAttribute("role","button");li.append(el("span","go","Show list"));
    li.addEventListener("click",()=>openList(f.key));li.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openList(f.key)}})}
   ul.append(li)}
  fb.append(ul);fc.append(fb);ovs.append(fc)}
 const hero=el("div","hero");hero.style.marginTop="14px";if(!hasData)hero.classList.add("hidden");
 const cn=r.connectors||{};const big=cn.SAP!=null?(cn.SAP||0)+(cn.ERP||0)+(cn.CAD||0):null;
 [[big!=null?big:tot.integration_connectors_active,big!=null?"SAP, ERP and CAD connectors":"Integration connectors",
   big!=null?(cn.other_active!=null?cn.other_active:tot.integration_connectors_active)+" general-purpose connectors active":"SAP, ERP and CAD: none active","integration_connectors_active"],
  [sum.integration_preferences,"Integration preferences",sum.integration_preferences!=null?(sum.integration_preferences_custom||0)+" custom · "+(sum.integration_preferences_modified||0)+" changed":"Database not read","integration_preferences"],
  [sum.db_transfer_modes,"Transfer modes","Export and import definitions","db_transfer_modes"],
  [sum.workflow_process_templates,"Workflow templates",(sum.workflow_integration_handler_instances!=null?sum.workflow_integration_handler_instances+" integration handler in use":"Handler use not read"),"workflow_process_templates"]]
  .forEach(([v,k,n,key])=>{const c=el("div","card"+(DETAILS[key]?" tile click":""));c.append(el("div","v",fmt(v)),el("div","k",k),el("div","note",n));
   if(DETAILS[key]){c.tabIndex=0;c.setAttribute("role","button");c.addEventListener("click",()=>openList(key));
    c.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();openList(key)}})}hero.append(c)});
 ovs.append(hero);main.append(ovs);navItems.push(["s-overview","Overview",null]);

 /* what changed since the previous run */
 const chg=r.changes;
 if(chg&&hasData){const since=chg.since?new Date(chg.since).toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"}):"the previous run";
  const cs=section("s-changes","Changes","Compared with "+since+". Click a list to see what was added, removed or changed.");
  const ks=Object.keys(chg.lists||{});
  if(!ks.length)cs.append(el("div","card empty","No changes since "+since+"."));
  else{const g=el("div","tiles");for(const k of ks){const c=chg.lists[k];const t=tile(null,c.title,"changes:"+k);
    t.firstChild.remove();const row=el("div","chg");if(c.added)row.append(el("span","a","+"+c.added+" added"));
    if(c.removed)row.append(el("span","r","−"+c.removed+" removed"));if(c.changed)row.append(el("span","c",c.changed+" changed"));
    t.insertBefore(row,t.firstChild.nextSibling);g.append(t)}cs.append(g)}
  main.append(cs);navItems.push(["s-changes","Changes",ks.length||null])}

 if(hasData){
 const ins=section("s-install","Installation","From the installation files, services, registry and scheduled jobs. Click a number for the list.");
 const g1=el("div","tiles");
 [["integration_connectors_active","Integration connectors"],["mapping_configurations_active","Mapping configurations"],
  ["pipeline_definitions","Pipeline definitions"],["scheduled_sync_jobs_enabled","Scheduled sync jobs"],
  ["third_party_teamcenter_addons","Third-party add-ons"],["platform_prerequisites","Platform prerequisites"]]
  .forEach(([k,l])=>g1.append(tile(tot[k],l,k)));ins.append(g1);main.append(ins);navItems.push(["s-install","Installation",6]);

 if(live.authenticated){
  const db=section("s-db","Database","Read live from Teamcenter. Click a number for the list.");const g2=el("div","tiles");
  [["integration_preferences","Integration preferences"],["integration_preferences_custom","Custom preferences"],
   ["integration_preferences_modified","Changed from default"],["db_transfer_modes","Transfer modes"],
   ["db_closure_rules","Closure rules"],["db_property_sets","Property sets"],["db_transfer_option_sets","Transfer option sets"],
   ["workflow_process_templates","Workflow templates"],["workflow_integration_handler_instances","Integration handler instances"],
   ["saved_queries_integration_related","Integration saved queries"],["dispatcher_requests","Dispatcher requests"]]
   .forEach(([k,l])=>g2.append(tile(sum[k],l,k)));db.append(g2);main.append(db);navItems.push(["s-db","Database",11]);

  const ch=section("s-charts","Breakdown","Hover a bar for its value; click an area to list its preferences.");const g=el("div","grid2");
  const cats=sum.preferences_by_category||{};
  const c1=el("div","card");c1.append(Object.assign(el("div","card-h"),{}));c1.firstChild.append(el("h2","","Integration preferences by area"),el("span","sub",fmt(sum.integration_preferences)+" total"));
  const b1=el("div","card-b");b1.append(barChart(cats),el("div","hint","Click an area to see its preferences."));c1.append(b1);
  const c2=el("div","card");const h2=el("div","card-h");h2.append(el("h2","","How they are set"));c2.append(h2);const b2=el("div","card-b");
  const ip=sum.integration_preferences||0,cu=sum.integration_preferences_custom||0,mo=sum.integration_preferences_modified||0;
  b2.append(segBar("Integration preferences",[{l:"Default",v:ip-cu-mo,c:"var(--neutral)"},{l:"Changed",v:mo,c:"var(--s1)"},{l:"Custom",v:cu,c:"var(--s2)"}]));
  const stg=((live.workflow||{}).process_templates||{}).by_stage||{};
  if(Object.keys(stg).length)b2.append(segBar("Workflow templates by stage",[{l:"Online",v:stg.Online||0,c:"var(--s1)"},{l:"Obsolete",v:stg.Obsolete||0,c:"var(--s2)"},
   {l:"Offline",v:stg.Offline||0,c:"var(--neutral)"}].concat(Object.keys(stg).filter(k=>!["Online","Obsolete","Offline"].includes(k)).map(k=>({l:k,v:stg[k],c:"var(--s3)"})))));
  const tms=(((live.transfer_configuration||{}).TransferMode)||{}).items||[];
  if(tms.length){const ex=tms.filter(t=>String(t.direction)==="0").length,im=tms.filter(t=>String(t.direction)==="1").length;
   b2.append(segBar("Transfer modes by direction",[{l:"Export",v:ex,c:"var(--s1)"},{l:"Import",v:im,c:"var(--s3)"},{l:"Other",v:tms.length-ex-im,c:"var(--neutral)"}].filter(p=>p.v||p.l!=="Other")))}
  c2.append(b2);g.append(c1,c2);ch.append(g);main.append(ch);navItems.push(["s-charts","Breakdown",null]);
 }}
 const hs=section("s-health","Scan health","What each part of the database scan returned.");const g3=el("div","grid2");
 const c3=el("div","card");const b3=el("div","card-b");const tb=el("table","st");
 const chipFor=v=>{const m={ok:["good","Read","i-ok"],partial:["warn","Partly read","i-warn"],not_available:["","Not read","i-warn"],error:["bad","Failed","i-bad"],not_run:["","Not run","i-warn"]}[v]||["",v,"i-warn"];
  const c=el("span","chip "+m[0]);c.append(icon(m[2]),document.createTextNode(m[1]));return c};
 const areas=live.areas||{};if(Object.keys(areas).length){for(const [k,v] of Object.entries(areas)){const tr=el("tr"),a=el("td","",AREAS[k]||k),b=el("td");b.append(chipFor(v));tr.append(a,b);tb.append(tr)}
  b3.append(tb)}else b3.append(el("div","empty",live.attempted?"The database was not read.":"Run with --live to read the database."));
 c3.append(b3);const c4=el("div","card");const b4=el("div","card-b");
 const notes=(live.errors||[]).map(e=>[e.step,e.error]);
 if(notes.length){const ul=el("ul","issues");notes.slice(0,12).forEach(([s,e])=>{const li=el("li");li.append(el("b","",s),el("span","",e));ul.append(li)});b4.append(ul)}
 else{const ok=el("div","empty");ok.textContent=live.authenticated?"No errors reported.":"—";b4.append(ok)}
 c4.append(b4);g3.append(c3,c4);hs.append(g3);main.append(hs);navItems.push(["s-health","Scan health",null]);

 for(const [id,label,n] of navItems){const a=el("a");a.href="#"+id;a.append(document.createTextNode(label));if(n)a.append(el("span","n",n));
  a.addEventListener("click",e=>{e.preventDefault();$(id).scrollIntoView({behavior:"smooth",block:"start"})});nav.append(a)}
 /* highlight the last section whose top has reached the top bar; the first one until then */
 const secs=[...main.querySelectorAll("section")];
 const mark=()=>{let curId=secs[0].id;for(const sct of secs)if(sct.getBoundingClientRect().top<=100)curId=sct.id;
  if(innerHeight+scrollY>=document.documentElement.scrollHeight-2&&scrollY>0)curId=secs[secs.length-1].id;
  [...nav.children].forEach(a=>a.classList.toggle("on",a.getAttribute("href")==="#"+curId))};
 addEventListener("scroll",mark,{passive:true});
 $("gate").classList.add("hidden");$("results").classList.remove("hidden");mark();
 buildAll();if(DETAILS.__all.rows.length)$("gs").classList.remove("hidden");if(hasData)$("pdf").classList.remove("hidden");
 /* deep links: #s-charts scrolls to a section, #list=<key> opens that list */
 const h=decodeURIComponent(location.hash.slice(1));
 if(h.startsWith("list=")&&DETAILS[h.slice(5)])openList(h.slice(5),"",true);else if(h&&$(h)&&h.startsWith("s-")){$(h).scrollIntoView({block:"start"});mark()}}

let misses=0,lastSteps=null;
function scannerGone(){setPhase("failed");$("phase").lastElementChild.textContent="Scanner closed";
 if(lastSteps){const s=lastSteps.map(x=>x.status==="running"?Object.assign({},x,{status:"error"}):x);renderSteps($("steps"),s)}
 $("logincard").classList.add("hidden");$("gate").style.gridTemplateColumns="minmax(0,560px)";$("progsub").textContent="";
 const m=$("stopped");m.textContent="The scanner is no longer running, so this page cannot continue. Check the command window for the reason, then run the scan again.";
 m.classList.remove("hidden")}
async function tick(){let st;try{const [code,res]=await api("/status");if(code!==200){if(!rendered)setTimeout(tick,1500);return}st=res;misses=0}catch(e){
  if(!rendered){if(++misses>=5)scannerGone();else setTimeout(tick,1000)}return}
 lastSteps=st.steps;
 setPhase(st.phase);if(st.tc_url)$("tcurl").textContent=st.tc_url;renderSteps($("steps"),st.steps);renderSteps($("steps2"),st.steps);
 if(!startedAt&&(st.phase==="starting"||st.phase==="running"))startedAt=Date.now();
 if(!prefilled&&st.default_user){$("u").value=st.default_user;prefilled=true}
 const loginOpen=st.phase==="login";$("logincard").classList.toggle("hidden",!(loginOpen||st.phase==="starting"));
 $("gate").style.gridTemplateColumns=$("logincard").classList.contains("hidden")?"minmax(0,560px)":"";
 $("go").disabled=!loginOpen||busy;$("cancel").disabled=!loginOpen;
 if(loginOpen&&document.activeElement===document.body)($("u").value?$("p"):$("u")).focus();
 if(st.login_error){$("err").textContent=st.login_error;$("err").style.display="block"}
 const curStep=st.steps.find(s=>s.status==="running");$("progsub").textContent=loginOpen?"Sign in to read the database":curStep?curStep.label+"…":st.phase==="starting"?"Scanning the installation…":"";
 if((st.phase==="done"||st.phase==="failed")&&!rendered){rendered=true;endedAt=Date.now();renderResult(st);return}
 if(!rendered)setTimeout(tick,800)}
tick();
</script></body></html>
"""
