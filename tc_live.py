"""Live, read-only pass over Teamcenter DB-stored integration configuration (JSON SOA web tier).

Collects what the filesystem scan cannot see:
  * preferences       - all site/group/role/user preferences, classified by integration area,
                        diffed against the COTS baseline in TC_DATA (tc_preferences*.xml)
  * transfer config   - TransferMode, ClosureRule, PropertySet, TransferOptionSet objects in the DB
  * saved queries     - ImanQuery objects (integration/indexer queries flagged)
  * workflow          - process templates, and handler instances that use integration handlers
  * dispatcher        - DispatcherRequest objects grouped by state and service

Safety:
  * Only operations in READ_ONLY_OPERATIONS can be sent; anything else raises before a request.
  * Credentials come from TC_USERNAME / TC_PASSWORD / TC_PASSWORD_FILE (+ TC_GROUP, TC_ROLE) or an
    interactive prompt (the local dashboard, or getpass in a terminal). They are used once for login and never stored, logged or written.
  * Operation versions differ between releases. Each logical call lists candidate operations; the
    first one that the server accepts wins and every attempt is recorded in `operations`.

Standard library only.
"""
from __future__ import annotations

import getpass
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable

READ_ONLY_OPERATIONS = frozenset({
    "Core-2011-06-Session/login",
    "Core-2006-03-Session/logout",
    "Core-2007-01-Session/getTCSessionInfo",
    "Core-2006-03-DataManagement/getProperties",
    "Administration-2012-09-PreferenceManagement/getPreferences",
    "Query-2010-04-SavedQuery/findSavedQueries",
    "Query-2006-03-SavedQuery/getSavedQueries",
    "Query-2006-03-SavedQuery/describeSavedQueries",
    "Query-2008-06-SavedQuery/executeSavedQueries",
    "Query-2010-09-SavedQuery/executeBusinessObjectQueries",
})

INVALID_USER_CODE = 1000

# Integration areas for preferences. First match wins, so the order matters.
# Integration areas for preferences. First match wins. Case-sensitive on purpose: Teamcenter
# preference names use fixed prefixes, and case-insensitive matching hit words like "filteRProperties".
PREF_CATEGORIES: list[tuple[str, re.Pattern]] = [(k, re.compile(v)) for k, v in [
    ("SAP", r"^(T4S|TC_SAP|SAP_|GS4)|_SAP_|SAPGateway"),
    ("ERP", r"(^|_)ERP(_|$)|^ERP|^T4O_|^T4EA_|ORAMFG|OracleMfg|^TcErp|IntoSite|IMDS"),
    ("CAD", r"^(TC_NX|NX_|UGII|UG_|IMAN_UG|IMAN_ug|ugmgr|SEEC|SolidEdge|SWIM|TCIC|TCII|TCIA|CATIA|ProE|Creo|Inventor|AutoCAD|TC_CAD|CAD_|MCAD|ECAD|TcVis)"),
    ("dispatcher_translation", r"^(ETS|DISPATCHER|Dispatcher|TSTK)|TC_translation|TranslationService"),
    ("data_exchange", r"PLMXML|TCXML|TC_transfer|TransferMode|TransferOption|^TIE_|Briefcase|^IDSM|^ODS_|Multisite|MultiSite|TC_publishable|_export|_import|Export|Import"),
    ("search_indexing", r"FullText|FTSIndexer|^FTS_|Solr|Indexer|Indexing"),
    ("messaging_notification", r"[Mm]ail|SMTP|[Nn]otification|EmailPolling|Subscription"),
    ("office", r"Office|^MSO_|msoffice"),
    ("api_gateway_microservices", r"^GATEWAY_|Gateway|Microservice|GraphQL|^SOA_|JsonRest"),
    ("generic_integration", r"Integration|Interface|^TCIF_|Connector|_sync_|_Sync"),
]]

# Case-sensitive acronyms (case-insensitive "erp" matched "UsERPool"), case-insensitive words.
INTEGRATION_QUERY_RE = re.compile(r"(ERP|SAP|PLMXML|TCXML)|(?i:export|import|transfer|sync|dispatcher|integration|site|multi-?site)")
UNREGISTERED_CODE, INVALID_SYNTAX_CODE = 214085, 214086
SERVER_LOST_CODE = 1003  # "Communication with Teamcenter server was lost" - the tcserver process died
DEFAULT_INTEGRATION_HANDLERS = ["AI-export-AH", "AI-process-export", "AI-process-import", "BC-perform-export",
                                "PIE-export-to-plmxmlfile", "SCHMGT-sync-schedule-attachments", "TCRS-bom-plmxml-export",
                                "TCRS-export-signoff-data", "TCRS-export-to-tcxmlfile", "ETS-trigger-translation",
                                "T4S-transfer", "ERP-transfer-AH", "ERP-download-AH"]

TRANSFER_CLASSES = {
    "TransferMode": ["object_name", "name", "object_desc", "description", "direction", "context_string", "owning_site"],
    "ClosureRule": ["object_name", "name", "description", "scope", "owning_site"],
    "PropertySet": ["name", "description", "scope"],
    "TransferOptionSet": ["object_name", "name", "description", "transfer_mode", "is_push", "site_id"],
}

# Who owns an object and when it last changed. Read in a separate call so a refusal can never cost the main
# properties. ClosureRule and PropertySet are plain POM_objects: Teamcenter keeps no owner for them, only
# the date they were last saved (lsd).
AUDIT_ATTRS = {
    "TransferMode": ["owning_user", "last_mod_user", "last_mod_date", "creation_date"],
    "TransferOptionSet": ["owning_user", "last_mod_user", "last_mod_date", "creation_date"],
    "ClosureRule": ["lsd"],
    "PropertySet": ["lsd"],
    "EPMTaskTemplate": ["owning_user", "last_mod_user", "last_mod_date", "creation_date"],
}


# ---------------------------------------------------------------- exceptions
class SoaError(Exception):
    def __init__(self, qname: str, code, message: str):
        super().__init__(f"{qname.rsplit('.', 1)[-1]} ({code}): {message}")
        self.qname, self.code, self.message = qname, code, message

    @property
    def invalid_user(self) -> bool:
        return self.code == INVALID_USER_CODE or self.qname.endswith("InvalidUserException")


class ServerLost(Exception):
    """The tcserver process died or the pool has no free server. Stop sending requests at once."""


class Unavailable(Exception):
    pass


class CredentialsMissing(Exception):
    pass


# -------------------------------------------------------------------- client
Transport = Callable[[str, bytes, float], bytes]  # (url, payload, timeout) -> raw response


def _http_transport() -> Transport:
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def send(url: str, payload: bytes, timeout: float) -> bytes:
        req = urllib.request.Request(url, data=payload, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:  # SOA exceptions may come back with a 4xx/5xx status
            body = e.read()
            if body.strip().startswith(b"{"):
                return body
            raise Unavailable(f"HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise Unavailable(f"{type(e).__name__}: {getattr(e, 'reason', e)}") from None
    return send


class Client:
    def __init__(self, base_url: str, transport: Transport | None = None, timeout: float = 120.0,
                 debug_dir: Path | None = None):
        self.base = base_url.rstrip("/")
        self.send = transport or _http_transport()
        self.timeout = timeout
        self.operations: dict[str, str] = {}
        self.logged_in = False
        self.debug_dir = debug_dir
        self._seq = 0
        # Learned during the session so failures are not repeated for every class:
        self.dead_ops: set[str] = set()                 # service not registered on this server
        self.bad_shapes: set[tuple[str, str]] = set()   # (operation, body shape) rejected as invalid syntax
        self._saved_queries: dict[str, dict] = {}       # saved query name -> object ref, from getSavedQueries
        self.rejected: dict[str, str] = {}              # class -> server message when a query was refused
        self.last_index = -1                            # which candidate first_ok last succeeded with
        self.allow_bo_queries = False                   # opt-in: executeBusinessObjectQueries
        if debug_dir:
            debug_dir.mkdir(parents=True, exist_ok=True)

    def _dump(self, op: str, body: dict, text: str) -> None:
        """Debug mode: keep each request body and raw response. The login call is never written."""
        if not self.debug_dir or op == "Core-2011-06-Session/login":
            return
        self._seq += 1
        name = f"{self._seq:03d}_{op.replace('/', '__')}.json"
        (self.debug_dir / name).write_text(json.dumps({"operation": op, "request_body": body,
                                                       "response_text": text[:64_000_000]}, indent=1), encoding="utf-8")

    def post(self, op: str, body: dict, policy: dict | None = None) -> dict:
        if op not in READ_ONLY_OPERATIONS:
            raise PermissionError(f"{op} is not in the read-only allowlist")
        payload = json.dumps({"header": {"state": {}, "policy": policy or {}}, "body": body}).encode()
        raw = self.send(f"{self.base}/JsonRestServices/{op}", payload, self.timeout)
        text = raw.decode("utf-8", "replace").strip()
        self._dump(op, body, text)
        data = json.loads(text) if text.startswith("{") else {}
        q = data.get(".QName", "")
        if "Exception" in q:
            msgs = data.get("messages") or []
            msg = data.get("message") or "; ".join(sorted({m.get("message", "") for m in msgs if isinstance(m, dict)})) or text[:300]
            err = SoaError(q, data.get("code"), str(msg)[:300])
            err.codes = {m.get("code") for m in msgs if isinstance(m, dict)} | {data.get("code")}
            raise err
        return data

    def first_ok(self, candidates: list[tuple[str, dict]], policy: dict | None = None,
                 label: str = "") -> tuple[str | None, dict | None]:
        """Try candidate (operation, body) pairs in order; return the first that succeeds.
        `label` distinguishes several body shapes of one operation in the `operations` record."""
        for i, (op, body) in enumerate(candidates):
            key = f"{op} [{label}#{i}]" if label else op
            sig = (op, _shape(body))
            if op in self.dead_ops or sig in self.bad_shapes:
                continue  # already known to fail on this server; not re-sent
            try:
                data = self.post(op, body, policy)
                self.operations[key] = "ok"
                self.last_index = i
                return op, data
            except SoaError as e:
                codes = getattr(e, "codes", set())
                if SERVER_LOST_CODE in codes or "No business server instances" in e.message:
                    self.operations[key] = f"server_lost: {e.message[:120]}"
                    raise ServerLost(e.message) from None
                if UNREGISTERED_CODE in codes:
                    self.dead_ops.add(op)
                    self.operations[op] = "not_registered_on_server"
                    continue
                if INVALID_SYNTAX_CODE in codes:
                    self.bad_shapes.add(sig)
                self.operations[key] = "permission_denied" if re.search("Access|Privilege|Permission", e.qname) else f"service_exception: {e}"
                if e.invalid_user:
                    raise
        return None, None

    def login(self, creds: dict) -> dict:
        try:
            data = self.post("Core-2011-06-Session/login", {"credentials": creds})
        finally:
            creds.clear()
        self.logged_in = True
        self.operations["Core-2011-06-Session/login"] = "ok"
        return data

    def logout(self) -> None:
        if self.logged_in:
            try:
                self.post("Core-2006-03-Session/logout", {})
            except Exception:
                pass
            self.logged_in = False


def _shape(body) -> str:
    """Structure of a request body (keys and value types, not values), to recognise a rejected shape."""
    if isinstance(body, dict):
        return "{" + ",".join(f"{k}:{_shape(v)}" for k, v in sorted(body.items())) + "}"
    if isinstance(body, list):
        return "[" + (_shape(body[0]) if body else "") + "]"
    return type(body).__name__


def credentials(interactive: bool, prompt_fn: Callable[[str], tuple[str, str]] | None = None) -> dict:
    """Env vars first. Otherwise `prompt_fn(default_user) -> (user, password)` (the local dashboard),
    or a terminal getpass prompt. Values stay in memory only."""
    user = os.environ.get("TC_USERNAME")
    pwd = os.environ.get("TC_PASSWORD")
    if pwd is None and os.environ.get("TC_PASSWORD_FILE"):
        pwd = Path(os.environ["TC_PASSWORD_FILE"]).read_text(encoding="utf-8").rstrip("\r\n")
    if (not user or pwd is None) and interactive and prompt_fn:
        user, pwd = prompt_fn(user or "")
    elif (not user or pwd is None) and interactive and sys.stdin.isatty():
        user = user or input("Teamcenter user: ").strip()
        pwd = getpass.getpass("Teamcenter password: ")
    if not user or not pwd:
        raise CredentialsMissing("set TC_USERNAME and TC_PASSWORD (or TC_PASSWORD_FILE), or run interactively")
    return {"user": user, "password": pwd, "group": os.environ.get("TC_GROUP", ""),
            "role": os.environ.get("TC_ROLE", ""), "locale": os.environ.get("TC_LOCALE", ""),
            "descrimator": "integration_scan"}


def discover_url(tc_root: Path) -> str | None:
    """Web-tier URL from the installation's own files."""
    for f, key in [(tc_root / "TcFTSIndexer" / "conf" / "TcFtsIndexer.properties", "Tc.URL"),
                   (tc_root / "portal" / "plugins" / "configuration_2406" / "site_specific.properties", "HTTP_SERVER_URL")]:
        if f.exists():
            for line in f.read_text(errors="ignore").splitlines():
                if line.strip().startswith(key + "="):
                    return line.split("=", 1)[1].strip()
    return None


# ------------------------------------------------------------------- helpers
def _service_data(data: dict) -> dict:
    """ServiceData is either nested (ServiceData / serviceData) or, for operations such as getProperties
    on Tc2406, the reply itself (root .QName ...Base.ServiceData with modelObjects at the top level)."""
    return data.get("ServiceData") or data.get("serviceData") or data


def model_objects(data: dict) -> dict:
    return _service_data(data).get("modelObjects") or {}


def partial_errors(data: dict) -> int:
    return len(_service_data(data).get("partialErrors") or [])


def partial_error_messages(data: dict) -> list[str]:
    out = []
    for pe in _service_data(data).get("partialErrors") or []:
        for ev in (pe.get("errorValues") or []) if isinstance(pe, dict) else []:
            m = str(ev.get("message", "")).strip()
            if m and m not in out:
                out.append(f"{m} ({ev.get('code')})" if ev.get("code") is not None else m)
    return out


# Attribute each class is queried on (clause <attr> = "*"). Taken from the Tc2406 data model
# (TC_DATA/model/foundation_template.xml): these classes are not WorkspaceObjects and have no
# object_name, and a query on a missing attribute is rejected with error 3005, not answered with 0.
BO_QUERY_ATTR = {
    "PropertySet": "name",
    "EPMHandler": "handler_name",
    "DispatcherRequest": "serviceName",
}


def prop(obj: dict, *names: str):
    props = obj.get("props") or {}
    for n in names:
        p = props.get(n)
        if p:
            ui = p.get("uiValues") or p.get("dbValues") or []
            if ui:
                return ui[0] if len(ui) == 1 else ui
    return None


def chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def cots_preference_baseline(tc_data: Path) -> dict[str, list[str]]:
    base: dict[str, list[str]] = {}
    for name in ("tc_preferences.xml", "tc_solutions_preferences.xml", "tc_preferences_overlay.xml"):
        f = tc_data / name
        if not f.exists():
            continue
        try:
            root = ET.parse(f).getroot()
        except ET.ParseError:
            continue
        for p in root.iter("preference"):
            ctx = p.find("context")
            base.setdefault(p.get("name"), [v.text or "" for v in ctx.findall("value")] if ctx is not None else [])
    return base


def classify_pref(name: str) -> str | None:
    return next((cat for cat, rx in PREF_CATEGORIES if rx.search(name)), None)


# ----------------------------------------------------------------- collectors
def collect_preferences(c: Client, baseline: dict[str, list[str]]) -> dict:
    op, data = c.first_ok([("Administration-2012-09-PreferenceManagement/getPreferences",
                            {"preferenceNames": ["*"], "includePreferenceDescriptions": False})])
    if data is None:
        return {"status": "not_available"}
    rows = data.get("response") or data.get("preferences") or []
    by_cat: dict[str, list] = defaultdict(list)
    totals = Counter()
    for r in rows:
        d = r.get("definition") or {}
        name = d.get("name")
        if not name:
            continue
        totals["all"] += 1
        cat = classify_pref(name)
        if not cat:
            continue
        values = r.get("values") or {}
        origin = values.get("valueOrigination") if isinstance(values, dict) else None
        vals = values.get("values", []) if isinstance(values, dict) else []
        cots = baseline.get(name)
        # Status comes from the shipped COTS preference files only. The server's isOOTBPreference flag
        # proved unreliable (false for every preference on Tc2406), so it is not used.
        if cots is None:
            status = "custom_definition"
        elif [str(v) for v in vals] != [str(v) for v in cots]:
            status = "modified_from_cots"
        else:
            status = "cots_default"
        totals[status] += 1
        by_cat[cat].append({"name": name, "scope": d.get("protectionScope"), "origin": origin,
                            "status": status, "values": vals[:20], "value_count": len(vals),
                            "disabled": d.get("isDisabled")})
    summary = {cat: {"total": len(v), "custom_definition": sum(x["status"] == "custom_definition" for x in v),
                     "modified_from_cots": sum(x["status"] == "modified_from_cots" for x in v)}
               for cat, v in sorted(by_cat.items())}
    # COTS defaults add noise; keep full detail only for changed or custom preferences.
    detail = {cat: [x for x in v if x["status"] != "cots_default"] for cat, v in sorted(by_cat.items())}
    return {"status": "ok", "operation": op, "preferences_total": totals["all"],
            "integration_related_total": sum(len(v) for v in by_cat.values()),
            "custom_definitions": totals["custom_definition"], "modified_from_cots": totals["modified_from_cots"],
            "by_category": summary, "changed_or_custom": detail,
            # one row per integration-related preference, so every count can be listed by name
            "integration_related": sorted(({"name": x["name"], "category": cat, "status": x["status"],
                                            "values": x["values"][:5], "value_count": x["value_count"]}
                                           for cat, v in by_cat.items() for x in v), key=lambda x: x["name"].lower())}


# Teamcenter 2406 has no Finder "find objects by class" operation (checked against the SOA client
# jar TcSoaQueryLoose_2406.jar: 2007-06 Finder only has findWorkspaceObjects). Objects are found with
# executeBusinessObjectQueries (type + clauses) and, as a fallback, with the COTS saved queries below.
BO_QUERY_OP = "Query-2010-09-SavedQuery/executeBusinessObjectQueries"
SAVED_QUERY_FALLBACK = {
    "TransferMode": ["__TransferMode_Export_Objects", "__TransferMode_Import_Objects"],
    "ClosureRule": ["__Closure_Rule_Objects"],
    "EPMTaskTemplate": ["__Process_Templates"],
}


def _uids_from_query_results(data: dict) -> list[str]:
    out: list[str] = []
    for res in data.get("arrayOfResults") or []:
        for u in res.get("objectUIDS") or []:
            if u and u not in out:
                out.append(u)
    return out


def _bo_query_bodies(cls: str, attrs: list[tuple[str, list[str]]]) -> list[tuple[str, dict]]:
    """Struct fields come from the jar (BusinessObjectQueryInput / BusinessObjectQueryClause). The JSON
    name of the array parameter is not in the jar, so the usual spellings are tried."""
    given = [{"propName": a, "propValue": v[0] if v else "", "mathOperator": "=", "logicOperator": "AND"} for a, v in attrs]
    # Never an empty clause list: it crashed the tcserver process on Tc2406.
    attr = BO_QUERY_ATTR.get(cls, "object_name")
    clause_sets = [given] if attrs else [[{"propName": attr, "propValue": "*", "mathOperator": "=", "logicOperator": "AND"}]]
    out = []
    for clauses in clause_sets:
        for param in ("inputs", "input", "queryInputs"):
            out.append((f"{param}/{len(clauses)}clauses",
                        {param: [{"typeName": cls, "clauses": clauses, "maxNumToReturn": 0, "requestId": "", "clientId": cls}]}))
    return out


def run_saved_query(c: Client, name: str) -> list[str] | None:
    """Run a saved query by name with every criterion set to its default value or '*'."""
    ref = (getattr(c, "_saved_queries", {}) or {}).get(name)
    if not ref:
        return None
    _, desc = c.first_ok([("Query-2006-03-SavedQuery/describeSavedQueries", {"queries": [ref]})], label=f"describe {name}")
    fields = []
    for fl in (desc or {}).get("fieldLists") or []:
        fields.extend(fl.get("fields") or [])
    entries = [f.get("entryName") for f in fields if f.get("entryName")]
    values = [(f.get("value") or "*") for f in fields if f.get("entryName")]
    body = {"query": ref, "entries": entries, "values": values, "limitList": [],
            "maxNumToReturn": 0, "resultsType": 0, "requestId": "", "clientId": name}
    _, data = c.first_ok([("Query-2008-06-SavedQuery/executeSavedQueries", {"input": [body]}),
                          ("Query-2008-06-SavedQuery/executeSavedQueries", {"inputs": [body]})], label=f"run {name}")
    return None if data is None else _uids_from_query_results(data)


def find_objects(c: Client, cls: str, attrs: list[tuple[str, list[str]]] | None = None) -> tuple[str | None, list[dict]]:
    """Find all objects of a class. Order, safest first:
    1. the COTS saved queries Siemens ships for this class (SAVED_QUERY_FALLBACK);
    2. only with allow_bo_queries: executeBusinessObjectQueries, always with at least one clause.
       An empty clause list crashed the tcserver process on Tc2406 (seen 2026-12-03)."""
    found: list[str] = []
    ran = False
    for qname in SAVED_QUERY_FALLBACK.get(cls, []):
        uids = run_saved_query(c, qname)
        if uids is not None:
            ran = True
            found.extend(u for u in uids if u not in found)
    if ran:
        return "Query-2008-06-SavedQuery/executeSavedQueries", [{"uid": u, "type": cls} for u in found]
    if not c.allow_bo_queries:
        return None, []
    variants = _bo_query_bodies(cls, attrs or [])
    win = getattr(c, "_bo_win", None)  # array parameter name that worked earlier in this session
    if win:
        variants.sort(key=lambda v: not v[0].startswith(win + "/"))
    op, data = c.first_ok([(BO_QUERY_OP, body) for _, body in variants], label=f"find {cls}")
    if data is None:
        return None, []
    c._bo_win = variants[c.last_index][0].split("/")[0]
    uids = _uids_from_query_results(data)
    errs = partial_error_messages(data)
    if errs and not uids:
        # The server refused the query (e.g. "Invalid attribute ... (3005)"). That is a failure, never "0 found".
        c.rejected[cls] = "; ".join(errs)
        return None, []
    return op, [{"uid": u, "type": cls} for u in uids]


def load_props(c: Client, objs: list[dict], attrs: list[str]) -> list[dict]:
    out = []
    for batch in chunks(objs, 200):
        refs = [{"uid": o["uid"], "type": o.get("type") or o.get("className", "")} for o in batch]
        _, data = c.first_ok([("Core-2006-03-DataManagement/getProperties", {"objects": refs, "attributes": attrs})])
        mo = model_objects(data or {})
        out.extend(mo.get(o["uid"], o) for o in batch)
    return out


def prop_date(obj: dict, *names: str):
    """A date property as 'YYYY-MM-DD HH:MM', from the database value (the display value depends on locale)."""
    props = obj.get("props") or {}
    for n in names:
        p = props.get(n) or {}
        for v in (p.get("dbValues") or []) + (p.get("uiValues") or []):
            v = str(v or "").strip()
            m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})", v)
            if m:
                return f"{m.group(1)} {m.group(2)}"
            if v and not v.startswith("0001"):
                return v
    return None


def add_audit(c: Client, cls: str, objs: list[dict]) -> list[dict]:
    """Merge owner and date properties into already-loaded objects. Never fails the area: on any refusal the
    objects are returned as they were."""
    attrs = AUDIT_ATTRS.get(cls)
    if not attrs or not objs:
        return objs
    try:
        extra = {o.get("uid"): o for o in load_props(c, objs, attrs)}
    except (SoaError, Unavailable):
        return objs
    out = []
    for o in objs:
        e = extra.get(o.get("uid")) or {}
        merged = dict(o)
        merged["props"] = {**(o.get("props") or {}), **{k: v for k, v in (e.get("props") or {}).items() if k in attrs}}
        out.append(merged)
    return out


def audit_fields(o: dict) -> dict:
    return {"owner": prop(o, "owning_user"), "last_modified_by": prop(o, "last_mod_user"),
            "last_modified": prop_date(o, "last_mod_date", "lsd"), "created": prop_date(o, "creation_date")}


def collect_transfer_config(c: Client) -> dict:
    res = {}
    for cls, attrs in TRANSFER_CLASSES.items():
        op, objs = find_objects(c, cls)
        if op is None:
            res[cls] = _not_found(c, cls)
            continue
        objs = add_audit(c, cls, load_props(c, objs, attrs))
        items = [{"name": prop(o, "object_name", "name"), "description": prop(o, "object_desc", "description"),
                  "direction": prop(o, "direction", "is_push"), "context": prop(o, "context_string", "scope"),
                  **audit_fields(o)}
                 for o in objs]
        res[cls] = {"status": "ok", "operation": op, "count": len(items), "items": sorted(items, key=lambda x: str(x["name"]))}
    return res


def collect_saved_queries(c: Client) -> dict:
    # getSavedQueries returns every query with its name, no criteria needed; findSavedQueries is the fallback.
    op, data = c.first_ok([("Query-2006-03-SavedQuery/getSavedQueries", {})])
    names: set[str] = set()
    if data is not None:
        for q in data.get("queries") or []:
            if isinstance(q, dict) and q.get("name"):
                names.add(str(q["name"]))
                if isinstance(q.get("query"), dict) and q["query"].get("uid"):
                    c._saved_queries[str(q["name"])] = {"uid": q["query"]["uid"], "type": q["query"].get("type", "ImanQuery")}
    if not names:
        op2, data2 = c.first_ok([
            ("Query-2010-04-SavedQuery/findSavedQueries", {"inputCriteria": [{"queryNames": ["*"], "queryDescs": [], "queryType": 0}]}),
            ("Query-2010-04-SavedQuery/findSavedQueries", {"inputCriteria": [{"queryNames": ["*"], "queryDescs": ["*"], "queryType": -1}]}),
        ], label="findSavedQueries")
        if data2 is not None:
            op = op2
            mo = model_objects(data2)
            refs = data2.get("savedQueries") or []
            uids = {r.get("uid") if isinstance(r, dict) else r for r in refs}
            objs = [mo.get(u, {"uid": u, "type": "ImanQuery"}) for u in uids if u] or \
                   [o for o in mo.values() if o.get("type") == "ImanQuery"]
            objs = load_props(c, objs, ["query_name", "query_desc", "object_name"])
            names = {str(prop(o, "query_name", "object_name")) for o in objs if prop(o, "query_name", "object_name")}
    if data is None and op is None:
        return {"status": "not_available"}
    names = sorted(names)
    integ = [n for n in names if INTEGRATION_QUERY_RE.search(n)]
    return {"status": "ok", "operation": op, "count": len(names), "integration_related_count": len(integ),
            "integration_related": integ}


# Product codes match only as whole, case-sensitive name parts: a case-insensitive "ETS" matched
# "EPM-assert-targETS-checked-in" on a test server. Generic words match in any case.
INTEGRATION_HANDLER_RE = re.compile(r"(^|[-_])(ERP|SAP|T4S|T4x|ETS|TcIF|TIE|PLMXML|AI)([-_]|$)|(?i:export|import|transfer|sync|publish)")


def collect_workflow(c: Client, handler_names: list[str]) -> dict:
    out = {}
    op, tmpls = find_objects(c, "EPMTaskTemplate", [("template_classification", ["0"])])
    if op:
        tmpls = add_audit(c, "EPMTaskTemplate", load_props(c, tmpls, ["object_name", "stage", "template_classification"]))
        stages = Counter(str(prop(t, "stage")) for t in tmpls)
        out["process_templates"] = {"status": "ok", "count": len(tmpls), "by_stage": dict(stages),
                                    "names": sorted(str(prop(t, "object_name")) for t in tmpls),
                                    "templates": sorted(({"name": str(prop(t, "object_name")), "stage": str(prop(t, "stage")),
                                                          **audit_fields(t)}
                                                         for t in tmpls), key=lambda x: x["name"].lower())}
    else:
        out["process_templates"] = _not_found(c, "EPMTaskTemplate")

    op, handlers = find_objects(c, "EPMHandler")
    if op:
        handlers = load_props(c, handlers, ["object_name", "handler_name", "parent_task_template"])
        names = Counter(str(prop(h, "handler_name", "object_name")) for h in handlers)
        wanted = {h.lower() for h in handler_names}
        used = {n: k for n, k in names.items() if n.lower() in wanted or INTEGRATION_HANDLER_RE.search(n)}
        out["integration_handlers_in_use"] = {"status": "ok", "handler_instances_total": sum(names.values()),
                                              "integration_handler_instances": sum(used.values()), "by_handler": used,
                                              "all_handlers": dict(names.most_common())}
    else:
        out["integration_handlers_in_use"] = _not_found(c, "EPMHandler")
    return out


def _not_found(c: Client, cls: str) -> dict:
    """not_available = no query could be run (off by default, or no such service);
    error = the server refused the query, with its message."""
    if cls in c.rejected:
        return {"status": "error", "error": c.rejected[cls]}
    return {"status": "not_available"}


def collect_dispatcher(c: Client) -> dict:
    op, reqs = find_objects(c, "DispatcherRequest")
    if op is None:
        return _not_found(c, "DispatcherRequest")
    reqs = load_props(c, reqs, ["currentState", "providerName", "serviceName", "type", "creation_date"])
    return {"status": "ok", "count": len(reqs),
            "by_state": dict(Counter(str(prop(r, "currentState")) for r in reqs)),
            "by_service": dict(Counter(f"{prop(r, 'providerName')}/{prop(r, 'serviceName')}" for r in reqs))}


# ---------------------------------------------------------------------- entry
def run_live(base_url: str, tc_data: Path, handler_names: list[str] | None = None,
             transport: Transport | None = None, interactive: bool = True,
             creds_fn: Callable[[], dict] | None = None, debug_dir: Path | None = None,
             allow_bo_queries: bool = False,
             progress: Callable[[str, str], None] | None = None) -> dict:
    """`progress(step, status)` is told when each step starts ("running") and how it ended."""
    started = time.time()
    report = progress or (lambda step, status: None)
    c = Client(base_url, transport, debug_dir=debug_dir)
    c.allow_bo_queries = allow_bo_queries
    out = {"attempted": True, "tc_url": base_url, "connected": False, "authenticated": False,
           "operations": c.operations, "errors": []}

    # 1. Credential-free probe: an InvalidUserException proves a Teamcenter web tier is answering.
    report("probe", "running")
    try:
        c.post("Core-2007-01-Session/getTCSessionInfo", {})
        out["connected"] = True
    except SoaError as e:
        out["connected"] = e.invalid_user
        if not e.invalid_user:
            out["errors"].append({"step": "probe", "error": str(e)})
    except Unavailable as e:
        out["errors"].append({"step": "probe", "error": str(e)})
    if not out["connected"]:
        report("probe", "error")
        out["status"] = "unavailable"
        return out
    report("probe", "ok")

    # 2. Login
    report("login", "running")
    read_started = None
    try:
        asked = time.time()
        creds = (creds_fn or (lambda: credentials(interactive)))()
        out["sign_in_wait_s"] = round(time.time() - asked, 1)    # time the person took to sign in
        read_started = time.time()
        c.login(creds)
        out["login_s"] = round(time.time() - read_started, 1)     # Teamcenter's own login (server assignment)
        out["authenticated"] = True
        report("login", "ok")
    except CredentialsMissing as e:
        report("login", "error")
        out.update(status="credentials_missing")
        out["errors"].append({"step": "login", "error": str(e)})
        return out
    except SoaError as e:
        c.operations["Core-2011-06-Session/login"] = "authentication_failed"
        report("login", "error")
        out.update(status="authentication_failed")
        out["errors"].append({"step": "login", "error": str(e)})
        return out

    # 3. Collect. One failing area never aborts the rest.
    try:
        _, info = c.first_ok([("Core-2007-01-Session/getTCSessionInfo", {})])
        if info:
            ex = info.get("extraInfo") or {}
            out["session"] = {k: ex.get(k) for k in ("TCServerVersion", "hostName", "siteName", "SiteId", "DBName") if k in ex}
        steps = [("preferences", lambda: collect_preferences(c, cots_preference_baseline(tc_data))),
                 ("saved_queries", lambda: collect_saved_queries(c)),
                 ("transfer_configuration", lambda: collect_transfer_config(c)),
                 ("workflow", lambda: collect_workflow(c, handler_names or DEFAULT_INTEGRATION_HANDLERS)),
                 ("dispatcher_requests", lambda: collect_dispatcher(c))]
        lost = False
        for key, fn in steps:
            if lost:
                out[key] = {"status": "skipped_server_lost"}
                report(key, "skipped")
                continue
            report(key, "running")
            try:
                out[key] = fn()
            except ServerLost as e:
                lost = True
                out[key] = {"status": "server_lost"}
                out["errors"].append({"step": key, "error": f"Teamcenter server lost; scan stopped sending requests: {e}"})
            except (SoaError, Unavailable, KeyError, TypeError, ValueError) as e:
                out[key] = {"status": "error"}
                out["errors"].append({"step": key, "error": str(e)})
            report(key, _area_status(out[key]))
    finally:
        c.logout()
    for cls, msg in c.rejected.items():
        out["errors"].append({"step": f"query {cls}", "error": f"Teamcenter refused the query: {msg}"})

    areas = ("preferences", "transfer_configuration", "saved_queries", "workflow", "dispatcher_requests")
    out["areas"] = {k: _area_status(out.get(k)) for k in areas}
    out["status"] = "complete" if all(v == "ok" for v in out["areas"].values()) and not out["errors"] else "partial"
    # elapsed_s is the database work only (sign-in to logout); total_s also includes waiting for the sign-in.
    out["elapsed_s"] = round(time.time() - (read_started or started), 1)
    out["total_s"] = round(time.time() - started, 1)
    out["summary"] = summarize(out)
    return out


def _area_status(v) -> str:
    """ok / not_available / error, looking one level into grouped areas (transfer config, workflow)."""
    if not isinstance(v, dict):
        return "not_run"
    if "status" in v:
        return v["status"]
    subs = [x.get("status", "ok") for x in v.values() if isinstance(x, dict)]
    if subs and all(x == "ok" for x in subs):
        return "ok"
    return "partial" if any(x == "ok" for x in subs) else "not_available"


def summarize(live: dict) -> dict:
    p = live.get("preferences") or {}
    t = live.get("transfer_configuration") or {}
    w = live.get("workflow") or {}
    s = {
        "integration_preferences": p.get("integration_related_total"),
        "integration_preferences_custom": p.get("custom_definitions"),
        "integration_preferences_modified": p.get("modified_from_cots"),
        "preferences_by_category": {k: v["total"] for k, v in (p.get("by_category") or {}).items()},
        "db_transfer_modes": (t.get("TransferMode") or {}).get("count"),
        "db_closure_rules": (t.get("ClosureRule") or {}).get("count"),
        "db_property_sets": (t.get("PropertySet") or {}).get("count"),
        "db_transfer_option_sets": (t.get("TransferOptionSet") or {}).get("count"),
        "saved_queries_integration_related": (live.get("saved_queries") or {}).get("integration_related_count"),
        "workflow_process_templates": (w.get("process_templates") or {}).get("count"),
        "workflow_integration_handler_instances": (w.get("integration_handlers_in_use") or {}).get("integration_handler_instances"),
        "dispatcher_requests": (live.get("dispatcher_requests") or {}).get("count"),
    }
    return s
