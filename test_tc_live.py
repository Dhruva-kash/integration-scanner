"""Offline tests for tc_live using a fake SOA transport. Run: python -m pytest -q  (or python test_tc_live.py)

The fake server follows Teamcenter 2406 as observed on DHRUVA and in TcSoaQueryLoose_2406.jar:
no Finder "find by class" operation; objects are found with Query-2010-09 executeBusinessObjectQueries,
with COTS saved queries (__TransferMode_*, __Closure_Rule_Objects, __Process_Templates) as fallback.
"""
import json
from pathlib import Path

import tc_live

TC_DATA = Path(r"C:\SIEMENSOG\tc2406\tc_data")
UNREGISTERED = {".QName": "x.InternalServerException", "messages": [
    {"code": 214085, "level": 3, "message": "Operations from the service will not be available because the service cannot be registered."}]}
BAD_SYNTAX = {".QName": "x.InternalServerException", "messages": [
    {"code": 214086, "level": 3, "message": "The service request has invalid syntax."}]}


def obj(uid, typ, **props):
    return {"uid": uid, "type": typ, "props": {k: {"uiValues": [v]} for k, v in props.items()}}


SERVER_LOST = {".QName": "x.InternalServerException", "messages": [
    {"code": 1003, "level": 3, "message": "Communication with Teamcenter server was lost while an operation was in progress."}]}
NO_SERVERS = {".QName": "x.InternalServerException", "messages": [
    {"code": 0, "level": 3, "message": "No business server instances are available. Try again later."}]}


# Attributes the real server accepts in a business-object query clause (Tc2406 data model).
# Anything else is refused with a 3005 partial error and an empty result, exactly as DHRUVA answered.
QUERY_ATTRS = {"PropertySet": {"name"}, "EPMHandler": {"handler_name"}, "DispatcherRequest": {"serviceName"}}


def invalid_attribute(attr):
    return {"arrayOfResults": [{}], "ServiceData": {"modelObjects": {}, "partialErrors": [{"errorValues": [
        {"message": f"Invalid attribute {attr} found.", "code": 3005, "level": 3},
        {"message": "Cannot create a saved query.", "code": 3028, "level": 3}]}]}}


def fake_server(log, bo_param="input", bo_available=True, login_ok=True, lose_server_on=None, query_attrs=None):
    """bo_param: the array parameter name executeBusinessObjectQueries accepts (others = invalid syntax)."""
    store = {
        "TransferMode": [obj("tm1", "TransferMode", object_name="ConfiguredDataExportDefault"),
                         obj("tm2", "TransferMode", object_name="SAP_Material_Out")],
        "ClosureRule": [obj("cr1", "ClosureRule", name="ExportClosure")],
        "PropertySet": [obj("ps1", "PropertySet", name="ConfiguredDataExportPS")],
        "TransferOptionSet": [obj("os1", "TransferOptionSet", object_name="TIEPush")],
        "EPMTaskTemplate": [obj("t1", "EPMTaskTemplate", object_name="Release to ERP", stage="Available")],
        "EPMHandler": [obj("h1", "EPMHandler", handler_name="PIE-export-to-plmxmlfile"),
                       obj("h2", "EPMHandler", handler_name="EPM-set-status"),
                       obj("h3", "EPMHandler", handler_name="ERP-transfer-AH")],
        "DispatcherRequest": [obj("d1", "DispatcherRequest", currentState="COMPLETE", providerName="SIEMENS", serviceName="nxtopdf")],
    }
    saved = {  # saved query name -> (uid, objects it returns)
        "Item Revision...": ("q1", []),
        "ERP Transfer Status": ("q2", []),
        "__TransferMode_Export_Objects": ("q3", ["tm1"]),
        "__TransferMode_Import_Objects": ("q4", ["tm2"]),
        "__Closure_Rule_Objects": ("q5", ["cr1"]),
        "__Process_Templates": ("q6", ["t1"]),
    }
    by_uid = {uid: name for name, (uid, _) in saved.items()}
    all_objs = {o["uid"]: o for v in store.values() for o in v}
    state = {"logged_in": False}

    def send(url, payload, timeout):
        op = url.split("/JsonRestServices/")[1]
        body = json.loads(payload)["body"]
        log.append(op)
        if op == "Core-2011-06-Session/login":
            assert body["credentials"]["password"] == "pw"
            if not login_ok:
                return json.dumps({".QName": "x.InvalidCredentialsException", "code": 1007, "message": "bad"}).encode()
            state["logged_in"] = True
            return b"{}"
        if not state["logged_in"]:
            return json.dumps({".QName": "x.InvalidUserException", "code": 1000, "message": "no session"}).encode()
        if op == "Core-2007-01-Session/getTCSessionInfo":
            return json.dumps({"extraInfo": {"TCServerVersion": "V2406", "siteName": "DHRUVA"}}).encode()
        if op == "Administration-2012-09-PreferenceManagement/getPreferences":
            return json.dumps({"response": [
                {"definition": {"name": "T4S_GatewayHost", "protectionScope": "Site"}, "values": {"valueOrigination": "Site", "values": ["sap01"]}},
                {"definition": {"name": "TC_NX_Foreign_Datasets", "protectionScope": "Site", "isOOTBPreference": False},
                 "values": {"valueOrigination": "Overlay", "values": ["x"]}},
                {"definition": {"name": "WRKFLW_unrelated", "protectionScope": "Site"}, "values": {"values": []}},
            ]}).encode()
        if state.get("lost"):
            return json.dumps(NO_SERVERS).encode()
        if lose_server_on and op == lose_server_on:
            state["lost"] = True
            return json.dumps(SERVER_LOST).encode()
        if op == "Query-2010-09-SavedQuery/executeBusinessObjectQueries":
            q0 = next(iter(v for v in body.values() if isinstance(v, list)), [{}])[0]
            if q0.get("clauses") == []:  # crashed the real tcserver
                state["lost"] = True
                return json.dumps(SERVER_LOST).encode()
            if not bo_available:
                return json.dumps(UNREGISTERED).encode()
            if bo_param not in body:
                return json.dumps(BAD_SYNTAX).encode()
            q = body[bo_param][0]
            assert set(q) == {"typeName", "clauses", "maxNumToReturn", "requestId", "clientId"}
            valid = (query_attrs or QUERY_ATTRS).get(q["typeName"], {"object_name"})
            bad = [c["propName"] for c in q["clauses"] if c["propName"] not in valid]
            if bad:
                return json.dumps(invalid_attribute(bad[0])).encode()
            return json.dumps({"arrayOfResults": [{"objectUIDS": [o["uid"] for o in store.get(q["typeName"], [])],
                                                   "objectsRelMap": []}]}).encode()
        if op == "Query-2006-03-SavedQuery/getSavedQueries":
            return json.dumps({"queries": [{"name": n, "description": "", "query": {"uid": u, "type": "ImanQuery", "className": "ImanQuery"}}
                                           for n, (u, _) in saved.items()]}).encode()
        if op == "Query-2006-03-SavedQuery/describeSavedQueries":
            return json.dumps({"fieldLists": [{"fields": [{"entryName": "Name", "attributeName": "object_name", "value": ""}]}]}).encode()
        if op == "Query-2008-06-SavedQuery/executeSavedQueries":
            if "input" not in body:
                return json.dumps(BAD_SYNTAX).encode()
            q = body["input"][0]
            assert q["entries"] == ["Name"] and q["values"] == ["*"]
            return json.dumps({"arrayOfResults": [{"objectUIDS": saved[by_uid[q["query"]["uid"]]][1]}]}).encode()
        if op == "Core-2006-03-DataManagement/getProperties":
            return json.dumps({"ServiceData": {"modelObjects": {r["uid"]: all_objs[r["uid"]] for r in body["objects"] if r["uid"] in all_objs}}}).encode()
        if op == "Core-2006-03-Session/logout":
            return b"{}"
        raise AssertionError("unexpected op " + op)
    return send


CREDS = lambda: {"user": "u", "password": "pw", "group": "", "role": "", "locale": "", "descrimator": "t"}


def test_full_pass_with_business_object_queries():
    log = []
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server(log, bo_param="input"), creds_fn=CREDS,
                           allow_bo_queries=True)
    assert out["connected"] and out["authenticated"], out["errors"]
    assert out["status"] == "complete", (out["errors"], out["areas"])
    s = out["summary"]
    assert s["integration_preferences"] == 2 and s["integration_preferences_custom"] == 1
    assert out["preferences"]["by_category"]["SAP"]["custom_definition"] == 1
    assert s["db_transfer_modes"] == 2 and s["db_closure_rules"] == 1 and s["db_property_sets"] == 1
    assert s["db_transfer_option_sets"] == 1
    assert s["saved_queries_integration_related"] == 3  # ERP Transfer Status + the two __TransferMode_* queries
    assert s["workflow_process_templates"] == 1
    assert s["workflow_integration_handler_instances"] == 2
    assert out["dispatcher_requests"]["by_state"] == {"COMPLETE": 1}
    # TransferMode / ClosureRule / EPMTaskTemplate come from the COTS saved queries, never a BO query
    bo = [k for k in out["operations"] if k.startswith("Query-2010-09-SavedQuery/executeBusinessObjectQueries")]
    assert not any(("find TransferMode" in k or "find ClosureRule" in k or "find EPMTaskTemplate" in k) for k in bo)
    # "inputs" is tried first and rejected; once "input" works, later classes use it at once
    assert sum(1 for k in bo if "find DispatcherRequest" in k) == 1
    assert log[-1] == "Core-2006-03-Session/logout"
    assert "pw" not in json.dumps(out)


def test_default_uses_saved_queries_and_no_business_object_queries():
    calls = []
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server(calls), creds_fn=CREDS)
    assert "Query-2010-09-SavedQuery/executeBusinessObjectQueries" not in calls
    t = out["transfer_configuration"]
    assert t["TransferMode"]["count"] == 2 and t["ClosureRule"]["count"] == 1
    assert t["PropertySet"]["status"] == "not_available" and out["dispatcher_requests"]["status"] == "not_available"
    assert out["workflow"]["process_templates"]["count"] == 1
    assert out["status"] == "partial"


def test_saved_query_fallback_when_business_object_queries_missing():
    calls = []
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server(calls, bo_available=False), creds_fn=CREDS,
                           allow_bo_queries=True)
    t = out["transfer_configuration"]
    assert t["TransferMode"]["count"] == 2 and t["ClosureRule"]["count"] == 1  # via __TransferMode_* / __Closure_Rule_Objects
    assert t["PropertySet"]["status"] == "not_available"                         # no saved query for it
    assert out["workflow"]["process_templates"]["count"] == 1                    # via __Process_Templates
    assert out["status"] == "partial"
    # an unregistered service is sent once, then skipped for every other class
    assert calls.count("Query-2010-09-SavedQuery/executeBusinessObjectQueries") == 1
    assert out["operations"]["Query-2010-09-SavedQuery/executeBusinessObjectQueries"] == "not_registered_on_server"


def test_rejected_shapes_are_not_resent():
    calls = []
    tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server(calls, bo_param="queryInputs"), creds_fn=CREDS,
                     allow_bo_queries=True)
    bo = [c for c in calls if c.endswith("executeBusinessObjectQueries")]
    # 'inputs' and 'input' each rejected once per distinct shape, then 'queryInputs' is used directly
    assert len(bo) <= 4 + 7, len(bo)


def test_never_sends_empty_clauses():
    for cls in ("TransferMode", "PropertySet", "DispatcherRequest"):
        for _, body in tc_live._bo_query_bodies(cls, []):
            q = next(v for v in body.values() if isinstance(v, list))[0]
            assert q["clauses"], (cls, body)


def test_stops_sending_when_server_is_lost():
    calls = []
    out = tc_live.run_live("http://x/tc", TC_DATA, creds_fn=CREDS,
                           transport=fake_server(calls, lose_server_on="Query-2006-03-SavedQuery/describeSavedQueries"))
    after = calls[calls.index("Query-2006-03-SavedQuery/describeSavedQueries") + 1:]
    assert after == ["Core-2006-03-Session/logout"], after  # nothing else sent once the server was lost
    assert out["status"] == "partial"
    assert out["areas"]["preferences"] == "ok" and out["areas"]["saved_queries"] == "ok"
    assert out["areas"]["transfer_configuration"] == "server_lost"
    assert out["areas"]["workflow"] == out["areas"]["dispatcher_requests"] == "skipped_server_lost"
    assert "server lost" in out["errors"][0]["error"]


def test_debug_dump_never_saves_login(tmp_path=None):
    import tempfile
    d = Path(tmp_path or tempfile.mkdtemp())
    tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([]), creds_fn=CREDS, debug_dir=d)
    files = sorted(p.name for p in d.iterdir())
    assert files and not any("login" in f for f in files)
    assert all("pw" not in (d / f).read_text() for f in files)


def test_pref_classification_is_case_sensitive():
    assert tc_live.classify_pref("ProgramViewFilterProperties") is None
    assert tc_live.classify_pref("MEMBOMAssessmentRepairAbsXformTranslationTolerance") is None
    assert tc_live.classify_pref("T4S_GatewayHost") == "SAP"
    assert tc_live.classify_pref("ERP_transfer_mode") == "ERP"
    assert tc_live.classify_pref("TC_NX_Open_Arrangement") == "CAD"


def test_integration_query_matching():
    m = tc_live.INTEGRATION_QUERY_RE.search
    assert not m("__WorklistUserPoolSchedTasksIP")
    assert m("__TransferMode_Export_Objects") and m("ERP Transfer Status") and m("Proxies - Imported from Tc App")


def test_credentials_missing_after_probe():
    import os
    for k in ("TC_USERNAME", "TC_PASSWORD", "TC_PASSWORD_FILE"):
        os.environ.pop(k, None)
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([]), interactive=False)
    assert out["connected"] and out["status"] == "credentials_missing"


def test_auth_failure():
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([], login_ok=False), creds_fn=CREDS)
    assert out["status"] == "authentication_failed"


def test_allowlist_blocks_writes_and_removed_finder_ops():
    c = tc_live.Client("http://x/tc", transport=lambda *a: b"{}")
    for op in ("Core-2006-03-DataManagement/deleteObjects", "Query-2007-06-Finder/findObjectsByClassAndAttributes"):
        try:
            c.post(op, {})
        except PermissionError:
            continue
        raise AssertionError(f"{op} was not blocked")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_properties_read_from_root_level_service_data():
    """Tc2406 returns getProperties as a bare ServiceData: modelObjects at the top level."""
    reply = {".QName": "http://teamcenter.com/Schemas/Soa/2006-03/Base.ServiceData", "plain": ["tm1"],
             "modelObjects": {"tm1": {"uid": "tm1", "type": "TransferMode", "props": {
                 "object_name": {"dbValues": ["TIEPLMXMLExportInternal_TM"], "uiValues": ["TIEPLMXMLExportInternal_TM"]}}}}}
    c = tc_live.Client("http://x/tc", transport=lambda *a: json.dumps(reply).encode())
    objs = tc_live.load_props(c, [{"uid": "tm1", "type": "TransferMode"}], ["object_name"])
    assert tc_live.prop(objs[0], "object_name") == "TIEPLMXMLExportInternal_TM"


def test_refused_query_is_an_error_not_zero():
    # The server as it really answered on DHRUVA before the fix: object_name refused for these classes
    strict = {"PropertySet": {"nothing"}, "EPMHandler": {"nothing"}, "DispatcherRequest": {"nothing"}}
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([], query_attrs=strict), creds_fn=CREDS,
                           allow_bo_queries=True)
    ps = out["transfer_configuration"]["PropertySet"]
    assert ps["status"] == "error" and "Invalid attribute" in ps["error"] and "count" not in ps
    assert out["workflow"]["integration_handlers_in_use"]["status"] == "error"
    assert out["dispatcher_requests"]["status"] == "error"
    assert out["summary"]["db_property_sets"] is None and out["summary"]["dispatcher_requests"] is None
    assert out["status"] == "partial"
    assert {e["step"] for e in out["errors"]} >= {"query PropertySet", "query EPMHandler", "query DispatcherRequest"}
    assert out["transfer_configuration"]["TransferOptionSet"]["count"] == 1    # still read


def test_business_object_queries_use_each_class_attribute():
    calls = []

    def spy(url, payload, timeout, _inner=fake_server(calls)):
        body = json.loads(payload)["body"]
        if url.endswith("executeBusinessObjectQueries"):
            q = next(v for v in body.values() if isinstance(v, list))[0]
            sent.append((q["typeName"], q["clauses"][0]["propName"]))
        return _inner(url, payload, timeout)
    sent = []
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=spy, creds_fn=CREDS, allow_bo_queries=True)
    assert ("PropertySet", "name") in sent and ("EPMHandler", "handler_name") in sent
    assert ("DispatcherRequest", "serviceName") in sent and ("TransferOptionSet", "object_name") in sent
    assert out["transfer_configuration"]["PropertySet"]["count"] == 1
    assert out["workflow"]["integration_handlers_in_use"]["handler_instances_total"] == 3
    assert out["dispatcher_requests"]["count"] == 1
    assert out["status"] == "complete" and not out["errors"]


def test_integration_handler_matching():
    m = lambda n: bool(tc_live.INTEGRATION_HANDLER_RE.search(n))
    for n in ["TcIF-Workflow-Notifier", "PIE-export-to-plmxmlfile", "ERP-transfer-AH", "AI-export-AH",
              "SCHMGT-sync-schedule-attachments", "TCRS-export-to-tcxmlfile"]:
        assert m(n), n
    for n in ["EPM-assert-targets-checked-in", "EPM-disallow-adding-targets", "EPM-set-status",
              "EPM-attach-related-objects", "EMAILPOLLING-is-review-mail-complete", "MDL-promote-objects-to-history"]:
        assert not m(n), n


def test_owner_and_dates_are_merged_in_a_separate_call():
    seen = []

    def send(url, payload, timeout):
        body = json.loads(payload)["body"]
        seen.append(body["attributes"])
        return json.dumps({"ServiceData": {"modelObjects": {"tm1": {"uid": "tm1", "type": "TransferMode", "props": {
            "owning_user": {"dbValues": ["AAAuid"], "uiValues": ["infodba (infodba)"]},
            "last_mod_user": {"uiValues": ["Dhruva Admin (dadmin)"]},
            "last_mod_date": {"dbValues": ["2026-11-20T09:41:07+05:30"], "uiValues": ["20-Nov-2026 09:41"]},
            "object_name": {"uiValues": ["must not overwrite"]}}}}}}).encode()
    c = tc_live.Client("http://x/tc", transport=send)
    objs = [obj("tm1", "TransferMode", object_name="ConfiguredDataExportDefault")]
    out = tc_live.add_audit(c, "TransferMode", objs)
    assert seen == [tc_live.AUDIT_ATTRS["TransferMode"]]
    a = tc_live.audit_fields(out[0])
    assert a == {"owner": "infodba (infodba)", "last_modified_by": "Dhruva Admin (dadmin)",
                 "last_modified": "2026-11-20 09:41", "created": None}
    assert tc_live.prop(out[0], "object_name") == "ConfiguredDataExportDefault"


def test_owner_call_refused_keeps_the_objects():
    refused = json.dumps({".QName": "x.InternalServerException", "code": 214000, "message": "no"}).encode()
    c = tc_live.Client("http://x/tc", transport=lambda *a: refused)
    objs = [obj("cr1", "ClosureRule", name="R")]
    out = tc_live.add_audit(c, "ClosureRule", objs)
    assert tc_live.prop(out[0], "name") == "R" and tc_live.audit_fields(out[0])["last_modified"] is None
    assert tc_live.add_audit(c, "SomethingElse", objs) is objs


def test_full_pass_records_owner_fields():
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([]), creds_fn=CREDS, allow_bo_queries=True)
    item = out["transfer_configuration"]["TransferMode"]["items"][0]
    assert {"owner", "last_modified_by", "last_modified", "created"} <= set(item)


def test_elapsed_time_leaves_out_the_sign_in_wait():
    import time as _t

    def slow_creds():
        _t.sleep(1.0)                      # the person typing their password
        return CREDS()
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=fake_server([]), creds_fn=slow_creds, allow_bo_queries=True)
    assert out["sign_in_wait_s"] >= 1.0
    # the sign-in wait is in total_s but not in elapsed_s (compared, not timed, so a busy machine cannot fail it)
    assert out["total_s"] - out["elapsed_s"] >= 0.9


def test_login_time_is_recorded_separately():
    import time as _t
    inner = fake_server([])

    def slow_login(url, payload, timeout):
        if url.endswith("Session/login"):
            _t.sleep(0.3)                  # the pool manager assigning a server
        return inner(url, payload, timeout)
    out = tc_live.run_live("http://x/tc", TC_DATA, transport=slow_login, creds_fn=CREDS, allow_bo_queries=True)
    assert out["login_s"] >= 0.3
    assert out["login_s"] <= out["elapsed_s"]
