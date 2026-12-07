import http.client
import json
import threading
import time

import pytest

import dashboard
import tc_live
from test_tc_live import TC_DATA, fake_server


@pytest.fixture
def dash():
    d = dashboard.Dashboard(tc_url="http://x/tc", default_user="infodba", open_browser=None).start()
    yield d
    d.close()


def req(d, method, path, body=None, token=True, host=None, ctype="application/json"):
    c = http.client.HTTPConnection("127.0.0.1", d.port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{d.port}"}
    if token:
        headers["X-Token"] = d.token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = ctype
    c.request(method, path, body=data, headers=headers)
    r = c.getresponse()
    out = r.status, r.read().decode()
    c.close()
    return out


def wait_phase(d, phase, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        if d.snapshot()["phase"] == phase:
            return
        time.sleep(0.02)
    raise AssertionError(f"phase {d.snapshot()['phase']} != {phase}")


def prompt_in_thread(d):
    box = {}

    def run():
        try:
            box["creds"] = d.prompt("infodba", timeout=5)
        except dashboard.LoginCancelled as e:
            box["cancelled"] = str(e)
    t = threading.Thread(target=run)
    t.start()
    wait_phase(d, "login")
    return t, box


def test_page_needs_token(dash):
    assert req(dash, "GET", "/", token=False)[0] == 403
    code, body = req(dash, "GET", f"/?t={dash.token}", token=False)
    assert code == 200 and "Sign in to Teamcenter" in body and dash.token in body
    assert req(dash, "GET", "/status", token=False)[0] == 403
    assert req(dash, "POST", "/login", {"user": "a", "password": "b"}, token=False)[0] == 403


def test_other_hosts_are_refused(dash):
    # DNS-rebinding guard: a page on another name that resolves to 127.0.0.1 is refused
    assert req(dash, "GET", f"/?t={dash.token}", host=f"evil.example:{dash.port}")[0] == 403
    assert req(dash, "GET", "/status", host="evil.example")[0] == 403


def test_login_hands_credentials_once_and_never_exposes_password(dash):
    t, box = prompt_in_thread(dash)
    code, _ = req(dash, "POST", "/login", {"user": " infodba ", "password": "s3cret-pw"})
    t.join(3)
    assert code == 200 and box["creds"] == ("infodba", "s3cret-pw")
    code, status = req(dash, "GET", "/status")
    assert code == 200 and "s3cret-pw" not in status
    # a second submit when nothing is waiting is refused
    assert req(dash, "POST", "/login", {"user": "x", "password": "y"})[0] == 409


def test_login_rejects_empty_and_non_json(dash):
    t, box = prompt_in_thread(dash)
    assert req(dash, "POST", "/login", {"user": "infodba", "password": ""})[0] == 400
    assert req(dash, "POST", "/login", {"user": "a", "password": "b"}, ctype="text/plain")[0] == 415
    req(dash, "POST", "/cancel", {})
    t.join(3)
    assert "cancelled" in box


def test_cancel_raises(dash):
    t, box = prompt_in_thread(dash)
    req(dash, "POST", "/cancel", {})
    t.join(3)
    assert "cancelled" in box and "creds" not in box


def test_full_live_run_through_dashboard(dash, monkeypatch):
    monkeypatch.delenv("TC_PASSWORD", raising=False)
    monkeypatch.delenv("TC_PASSWORD_FILE", raising=False)
    monkeypatch.delenv("TC_USERNAME", raising=False)
    result = {}

    def scan():
        result["live"] = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([]),
                                          creds_fn=lambda: tc_live.credentials(True, dash.prompt),
                                          progress=dash.step)
    t = threading.Thread(target=scan)
    t.start()
    wait_phase(dash, "login")
    steps = {s["key"]: s["status"] for s in dash.snapshot()["steps"]}
    assert steps["probe"] == "ok" and steps["login"] == "running"
    assert req(dash, "POST", "/login", {"user": "infodba", "password": "pw"})[0] == 200
    t.join(10)
    live = result["live"]
    assert live["authenticated"]
    steps = {s["key"]: s["status"] for s in dash.snapshot()["steps"]}
    assert steps["login"] == "ok"
    for area, status in live["areas"].items():
        assert steps[area] == status


def test_finish_waits_for_page_then_returns(dash):
    threading.Timer(0.2, lambda: req(dash, "GET", "/status")).start()
    started = time.time()
    dash.finish({"out": "x.json", "totals": {}, "live": {}}, linger=5)
    assert time.time() - started < 3
    snap = dash.snapshot()
    assert snap["phase"] == "done" and snap["result"]["out"] == "x.json"


def test_login_failed_shows_error_and_resets_steps(dash):
    dash.step("probe", "ok")
    dash.step("login", "error")
    dash.login_failed("Sign-in failed: wrong password")
    snap = dash.snapshot()
    assert snap["login_error"] == "Sign-in failed: wrong password"
    assert {s["key"]: s["status"] for s in snap["steps"]}["login"] == "pending"


INV = {
    "integration_connectors": {"other": [{"name": "PLM XML Export and Import", "type": "data_exchange",
                                          "basis": "Deployment Center feature"}],
                               "SAP": {"active": [], "evidence": "no SAP feature"}, "ERP": {"active": []}, "CAD": {"active": []}},
    "integration_mappings": {"transfer_modes_and_closure_rules": {"imported_to_database": [
        {"file": "defaultTransfermodes.xml", "transfer_modes": 16, "closure_rules": 16, "property_sets": 7}]},
        "indexer_generated_xslt": ["TcToSolr.xslt"]},
    "pipeline_definitions": {"search_indexing_pipeline": {"types": [{"type": "objdata", "flows": ["indexflow", "_x"],
                                                                     "public_flows": ["indexflow"]}]},
                             "microservice_pipeline": {"services": ["gateway"]}},
    "scheduled_sync_jobs": {"indexer_sync_jobs": [{"job": "indexer_objdata_sync", "time_window": "workinghours",
                                                   "interval_seconds": 3600, "enabled": False}]},
    "third_party_addons": {"by_group": {"teamcenter_addons": {"browser_extension": [{"name": "Ext", "version": "1", "publisher": "P"}]}}},
    "live_db_config": {
        "preferences": {"status": "ok", "integration_related": [
            {"name": "A_pref", "category": "ERP", "status": "cots_default", "values": ["x"], "value_count": 1},
            {"name": "B_pref", "category": "CAD", "status": "custom_definition", "values": ["1", "2"], "value_count": 9},
            {"name": "C_pref", "category": "office", "status": "modified_from_cots", "values": [], "value_count": 0}]},
        "transfer_configuration": {"TransferMode": {"status": "ok", "items": [{"name": "TIEImportDefault", "direction": "1", "description": "d"}]},
                                   "ClosureRule": {"status": "not_available"}},
        "workflow": {"process_templates": {"status": "ok", "names": ["T"], "templates": [{"name": "T", "stage": "Online"}]}},
        "saved_queries": {"status": "ok", "count": 9, "integration_related_count": 1, "integration_related": ["__TransferMode_Export_Objects"]},
    },
}


def test_build_details_lists_every_tile():
    d = dashboard.build_details(INV)
    assert d["integration_connectors_active"]["rows"][0][:2] == ["PLM XML Export and Import", "Data exchange"]
    assert ["SAP connector", "SAP", "no SAP feature", "Not deployed"] in d["integration_connectors_active"]["rows"]
    assert len(d["mapping_configurations_active"]["rows"]) == 2
    assert d["pipeline_definitions"]["rows"] == [["indexflow", "Search-indexer flow", "objdata", "Yes"],
                                                 ["_x", "Search-indexer flow", "objdata", "No"],
                                                 ["gateway", "Microservice", "", ""]]
    assert d["scheduled_sync_jobs_enabled"]["rows"][0][2:] == ["Every 3,600 s", "No"]
    assert d["third_party_teamcenter_addons"]["rows"][0][3] == "Browser extension"
    assert [r[0] for r in d["integration_preferences"]["rows"]] == ["A_pref", "B_pref", "C_pref"]
    assert [r[0] for r in d["integration_preferences_custom"]["rows"]] == ["B_pref"]
    assert d["integration_preferences_custom"]["rows"][0][3] == "1, 2 …"      # more values than shown
    assert [r[0] for r in d["integration_preferences_modified"]["rows"]] == ["C_pref"]
    assert d["db_transfer_modes"]["rows"] == [["TIEImportDefault", "Import", "", "d"]]
    assert "db_closure_rules" not in d                                       # not read -> no list, no error
    assert d["workflow_process_templates"]["rows"] == [["T", "Online"]]
    assert d["saved_queries_integration_related"]["rows"] == [["__TransferMode_Export_Objects"]]
    assert "platform_prerequisites" not in d                                 # missing group -> skipped


def test_build_details_falls_back_for_older_scans():
    inv = json.loads(json.dumps(INV))
    p = inv["live_db_config"]["preferences"]
    del p["integration_related"]
    p["changed_or_custom"] = {"CAD": [{"name": "B_pref", "status": "custom_definition", "values": [], "value_count": 0}]}
    del inv["live_db_config"]["workflow"]["process_templates"]["templates"]
    d = dashboard.build_details(inv)
    assert d["integration_preferences"]["rows"][0][0] == "B_pref" and "next live scan" in d["integration_preferences"]["note"]
    assert d["workflow_process_templates"]["columns"] == ["Template"]


def test_build_details_survives_an_empty_inventory():
    assert dashboard.build_details({}) == {}


def test_page_has_list_overlay(dash):
    _, body = req(dash, "GET", f"/?t={dash.token}", token=False)
    assert 'id="ov"' in body and "openList" in body and "Filter the list" in body


def test_each_preference_area_has_its_own_list():
    inv = json.loads(json.dumps(INV))
    inv["live_db_config"]["preferences"]["by_category"] = {"ERP": {"total": 1}, "CAD": {"total": 1}, "office": {"total": 1}}
    d = dashboard.build_details(inv)
    assert d["pref_area:ERP"]["title"] == "ERP preferences"
    assert [r[0] for r in d["pref_area:ERP"]["rows"]] == ["A_pref"]
    assert [r[0] for r in d["pref_area:office"]["rows"]] == ["C_pref"]
    assert d["pref_area:office"]["title"] == "Office preferences"


def test_page_makes_area_bars_clickable(dash):
    _, body = req(dash, "GET", f"/?t={dash.token}", token=False)
    assert '"pref_area:"+k' in body and ".bar.click" in body


# ---------------------------------------------------------------- viewer, changes, export, failures, sign-in
def test_friendly_login_error_counts_tries():
    raw = ["InvalidUserException (515143): The login attempt failed: either the user ID or the password is invalid."]
    assert dashboard.friendly_login_error(raw, 2) == "Wrong user name or password. 2 tries left."
    assert dashboard.friendly_login_error(raw, 1) == "Wrong user name or password. Last try."
    assert dashboard.friendly_login_error(["Account is locked"], 0).startswith("This account is locked")
    assert dashboard.friendly_login_error(["timeout"], 0) == "Sign-in failed: timeout"


def test_build_changes_finds_added_removed_and_changed_rows():
    old = json.loads(json.dumps(INV))
    new = json.loads(json.dumps(INV))
    new["live_db_config"]["transfer_configuration"]["TransferMode"]["items"] = [
        {"name": "TIEImportDefault", "direction": "1", "description": "new text"},
        {"name": "MyExport", "direction": "0", "description": ""}]
    del new["live_db_config"]["saved_queries"]                   # not read this time -> not compared
    old["scan_metadata"] = {"scanned_at": "2026-12-01T10:00:00"}
    ch = dashboard.build_changes(old, new)
    assert ch["since"] == "2026-12-01T10:00:00"
    assert ch["lists"] == {"db_transfer_modes": {"title": "Transfer modes in the database", "added": 1, "removed": 0, "changed": 1}}
    rows = ch["details"]["changes:db_transfer_modes"]["rows"]
    assert ["Added", "MyExport", "Export", "", ""] in rows
    i = rows.index(["Changed", "TIEImportDefault", "Import", "", "new text"])
    assert rows[i + 1] == ["Before", "TIEImportDefault", "Import", "", "d"]
    assert dashboard.build_changes(None, new) is None
    assert dashboard.build_changes(old, old)["lists"] == {}


def test_make_result_merges_change_lists():
    old = json.loads(json.dumps(INV))
    new = json.loads(json.dumps(INV))
    new["live_db_config"]["workflow"]["process_templates"]["templates"].append({"name": "U", "stage": "Online"})
    r = dashboard.make_result({"integration_inventory": new}, "x.json", {"integration_inventory": old}, mode="view")
    assert r["mode"] == "view" and r["changes"]["lists"]["workflow_process_templates"]["added"] == 1
    assert "changes:workflow_process_templates" in r["details"] and "details" not in r["changes"]


def test_failed_finish_marks_running_step_as_failed(dash):
    dash.step("probe", "running")
    dash.finish({"out": "x"}, failed=True, message="The scan stopped: boom", linger=0)
    snap = dash.snapshot()
    assert snap["phase"] == "failed" and {s["key"]: s["status"] for s in snap["steps"]}["probe"] == "error"


def test_show_puts_a_saved_result_on_screen(dash):
    live = {"attempted": True, "authenticated": True, "status": "complete", "areas": {"preferences": "ok", "workflow": "partial"}}
    dash.show({"out": "x.json", "live": live, "totals": {}, "details": {}})
    snap = dash.snapshot()
    st = {s["key"]: s["status"] for s in snap["steps"]}
    assert snap["phase"] == "done" and st["login"] == "ok" and st["workflow"] == "partial" and st["write"] == "ok"
    assert dashboard.steps_from_live({})["preferences"] == "skipped"


def test_view_command_opens_saved_file_with_previous(tmp_path, monkeypatch):
    import scan_integrations
    out = tmp_path / "inv.json"
    new = json.loads(json.dumps(INV)); new["live_db_config"]["saved_queries"]["integration_related"].append("__Extra")
    out.write_text(json.dumps({"integration_inventory": new}), encoding="utf-8")
    (tmp_path / "inv.previous.json").write_text(json.dumps({"integration_inventory": INV}), encoding="utf-8")
    seen = {}
    monkeypatch.setattr(dashboard.Dashboard, "keep_open", lambda self, seconds=None, say=print: seen.update(snap=self.snapshot()))
    monkeypatch.setattr(dashboard.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(dashboard.Dashboard.__init__, "__defaults__", ("", "", 0, None))
    assert scan_integrations.view(out) == 0
    r = seen["snap"]["result"]
    assert r["mode"] == "view" and r["changes"]["lists"]["saved_queries_integration_related"]["added"] == 1
    assert scan_integrations.view(tmp_path / "missing.json") == 2


def test_page_has_export_search_and_sign_in_helpers(dash):
    _, body = req(dash, "GET", f"/?t={dash.token}", token=False)
    for needle in ('id="mcsv"', 'id="mcopy"', 'id="gq"', 'id="peek"', 'id="caps"', "getModifierState", "scannerGone", "s-changes"):
        assert needle in body, needle


def test_findings_summarise_the_scan():
    inv = json.loads(json.dumps(INV))
    inv["integration_connectors"]["summary"] = {"SAP": 0, "ERP": 0, "CAD": 0, "other_active": 1}
    inv["live_db_config"].update(authenticated=True, summary={"dispatcher_requests": 0, "integration_preferences_custom": 1,
                                                             "integration_preferences_modified": 1})
    inv["live_db_config"]["workflow"]["integration_handlers_in_use"] = {"status": "ok", "handler_instances_total": 291,
                                                                       "integration_handler_instances": 1, "by_handler": {"TcIF-Workflow-Notifier": 1}}
    texts = [f["text"] for f in dashboard.build_findings(inv)]
    assert "No SAP, ERP or CAD connector is deployed." in texts
    assert "Only 1 of 291 workflow handler instances does integration work: TcIF-Workflow-Notifier." in texts
    assert "There are no Dispatcher requests in the database." in texts
    offline = dashboard.build_findings({"integration_connectors": inv["integration_connectors"]})
    assert offline[-1]["level"] == "warn" and "not read" in offline[-1]["text"]


def test_lists_carry_row_details_and_transfer_format():
    inv = json.loads(json.dumps(INV))
    inv["live_db_config"]["transfer_configuration"]["TransferMode"]["items"][0]["context"] = "DEFAULT_TIE_CONTEXT"
    d = dashboard.build_details(inv)
    assert d["db_transfer_modes"]["rows"][0][2] == "TC XML"
    more = d["integration_preferences_custom"]["more"][0]
    assert ["Values", "1\n2"] in more and any("first 2 of 9" in v for _, v in more)


def test_page_has_keyboard_sorting_links_and_print(dash):
    _, body = req(dash, "GET", f"/?t={dash.token}", token=False)
    for needle in ('aria-sort', "history.pushState", "popstate", "beforeprint", "@media print", 'id="pdf"', "Key findings"):
        assert needle in body, needle


def test_owner_columns_appear_when_the_scan_recorded_them():
    inv = json.loads(json.dumps(INV))
    tm = inv["live_db_config"]["transfer_configuration"]["TransferMode"]["items"][0]
    tm.update(owner="infodba (infodba)", last_modified="2026-11-20 09:41", last_modified_by="dadmin", created=None)
    inv["live_db_config"]["transfer_configuration"]["ClosureRule"] = {"status": "ok", "items": [
        {"name": "R", "description": "", "last_modified": "2025-01-02 03:04", "owner": None}]}
    d = dashboard.build_details(inv)
    assert d["db_transfer_modes"]["columns"] == ["Name", "Direction", "Format", "Owner", "Last changed", "Description"]
    assert d["db_transfer_modes"]["rows"][0][3:5] == ["infodba (infodba)", "2026-11-20 09:41"]
    assert ["Last changed by", "dadmin"] in d["db_transfer_modes"]["more"][0]
    assert d["db_closure_rules"]["columns"] == ["Name", "Last saved", "Description"]
    assert "no owner" in d["db_closure_rules"]["note"]
    old = dashboard.build_details(INV)                     # older scans keep their columns
    assert old["db_transfer_modes"]["columns"] == ["Name", "Direction", "Format", "Description"]


def test_page_splits_login_from_queries():
    assert "Teamcenter login " in dashboard.PAGE and "live.login_s" in dashboard.PAGE
