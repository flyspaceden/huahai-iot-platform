"""仅在新建预警专库内验证双端共用HTTP契约，不发送外部消息。"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from test_pond_alerts_postgres import alerts_scene

from huahai_iot_farm import create_farm_app

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/iot/farm/v1"


@pytest.fixture
def species_http(tmp_path):
    ids, _ = alerts_scene.__wrapped__()
    owner_dsn = (ROOT / ".local/pond-alerts/owner-dsn").read_text().strip()
    runtime_dsn = (ROOT / ".local/pond-alerts/runtime-dsn").read_text().strip()
    assert conninfo_to_dict(owner_dsn)["dbname"].startswith("huahai_farm_audit_pond_alerts_species_")
    ids.update(fish_a=uuid4(), fish_b=uuid4(), fry=uuid4(), adult=uuid4(), other=uuid4())
    with psycopg.connect(owner_dsn) as connection:
        for permission in ["iot.alerts.standard_configure", "iot.alerts.species_configure"]:
            connection.execute(
                """INSERT INTO farm.member_permission_overrides
 (organization_id,membership_id,permission_code,allowed,updated_by)
 SELECT %s,membership_id,%s,true,%s FROM farm.company_memberships
 WHERE organization_id=%s AND user_id=%s""",
                (ids["org"], permission, ids["owner"], ids["org"], ids["owner"]),
            )
        connection.execute(
            """INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by)
 VALUES(%s,%s,%s)""",
            (ids["org"], ids["owner"], ids["owner"]),
        )
        connection.execute(
            """INSERT INTO farm.site_settings(station_id,organization_id,business_timezone)
 VALUES(%s,%s,'Asia/Shanghai')""",
            (ids["station"], ids["org"]),
        )
        for key, name in [("fish_a", "本地合成鱼种甲"), ("fish_b", "本地合成鱼种乙")]:
            connection.execute(
                """INSERT INTO farm.species
 (species_id,organization_id,category,name,code,quantity_unit)
 VALUES(%s,%s,'AQUACULTURE',%s,%s,'尾')""",
                (ids[key], ids["org"], name, str(ids[key])),
            )
    app = create_farm_app(
        lambda: psycopg.connect(runtime_dsn), private_storage_root=tmp_path,
        local_test_mode=True, local_profiles={"admin": ids["owner"], "farmer": ids["peer"]},
    )
    with TestClient(app, client=("127.0.0.1", 50400)) as client:
        def login(profile):
            response = client.post(PREFIX + "/auth/local-session", json={"profile": profile})
            assert response.status_code == 200
            token = response.json()["data"]["access_token"]
            response = client.post(
                PREFIX + "/auth/company-context", json={"organization_id": str(ids["org"])},
                headers={"Authorization": "Bearer " + token},
            )
            assert response.status_code == 200
            client.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]

        def request(method, suffix, body=None, expected=200):
            response = client.request(method, f"{PREFIX}/organizations/{ids['org']}{suffix}", json=body)
            assert response.status_code == expected, response.json()
            return response.json().get("data", response.json().get("error"))

        login("admin")
        yield ids, request, login


def standards(ids):
    # 只用于隔离合成验收，不代表任何实际鱼种标准。
    return [
        {"standard_id": str(ids["fry"]), "species_id": str(ids["fish_a"]), "stage_name": "鱼苗",
         "limits": [{"metric_code": 41206, "lower": "5", "upper": None},
                    {"metric_code": 41208, "lower": None, "upper": "0.2"}]},
        {"standard_id": str(ids["adult"]), "species_id": str(ids["fish_a"]), "stage_name": "成鱼",
         "limits": [{"metric_code": 41206, "lower": "7", "upper": None},
                    {"metric_code": 41208, "lower": None, "upper": "0.15"}]},
        {"standard_id": str(ids["other"]), "species_id": str(ids["fish_b"]), "stage_name": "鱼苗",
         "limits": [{"metric_code": 41206, "lower": "6", "upper": None},
                    {"metric_code": 41208, "lower": None, "upper": "0.1"}]},
    ]


def publish(request, rows, version=0):
    return request("PUT", "/species-alert-standards", {
        "client_command_id": str(uuid4()), "expected_version": version,
        "standards": rows, "reason": "本地合成标准验收，不用于现场",
    })


def stock(request, ids, fish, stage):
    return request("POST", "/production/events", {
        "client_command_id": str(uuid4()), "record_id": str(uuid4()), "event_type": "STOCK",
        "unit_id": str(ids["a"]), "species_id": str(ids[fish]),
        "alert_standard_id": str(ids[stage]), "count": "100",
        "occurred_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
    }, 201)


def test_http_mixed_species_stage_publish_and_tightening(species_http):
    ids, request, _ = species_http
    rows = standards(ids)
    catalog = publish(request, rows)
    assert catalog["version"] == 1
    stock(request, ids, "fish_a", "fry")
    stock(request, ids, "fish_b", "other")
    path = f"/units/{ids['a']}/species-alerts"
    protection = request("GET", path)
    assert len(protection["current_protection"]) == 2
    assert {r["source_record_id"] for r in protection["current_protection"]} != {None}
    ranges = {r["metric_code"]: r for r in protection["effective_ranges"]}
    assert ranges[41206]["lower"] == "6"
    assert ranges[41208]["upper"] == "0.1"
    assert any(issue["code"] == "PARAMETERS_MISSING" for issue in protection["missing"])

    rule_path = f"/units/{ids['a']}/alert-rules"
    rules = request("GET", rule_path)
    body = {
        "client_command_id": str(uuid4()), "expected_version": rules["version"],
        "rules": [{"rule_id": str(uuid4()), "metric_code": 41206, "enabled": True,
                   "lower": "6", "upper": None, "recovery_lower": "6.5", "recovery_upper": None,
                   "severity": "CRITICAL", "sustain_seconds": 0, "recovery_seconds": 0,
                   "stale_after_seconds": 120}],
        "notification_policy": {"mode": "DISABLED", "recipient_user_ids": [], "repeat_seconds": None},
    }
    saved = request("PUT", rule_path, body)
    assert saved["base_rules"][0]["lower"] == "6"
    assert saved["rules"][0]["lower"] == "6"

    entries = [{k: row[k] for k in ["entry_id", "species_id", "standard_id", "active"]}
               for row in protection["current_protection"]]
    for entry in entries:
        if entry["species_id"] == str(ids["fish_a"]):
            entry["standard_id"] = str(ids["adult"])
    updated = request("PUT", path, {"client_command_id": str(uuid4()),
        "expected_version": protection["version"], "entries": entries, "reason": "本塘甲来源切换成鱼"})
    assert updated["version"] == protection["version"] + 1
    rules = request("GET", rule_path)
    assert rules["base_rules"][0]["lower"] == "6"
    assert rules["rules"][0]["lower"] == "7"
    assert rules["rules"][0]["recovery_lower"] == "7"

    rows[-1]["limits"][0]["lower"] = "8"
    publish(request, rows, catalog["version"])
    rules = request("GET", rule_path)
    assert rules["rules"][0]["lower"] == "8"
    assert rules["base_rules"][0]["lower"] == "6"
    first_version = request("GET", "/species-alert-standards/history")["items"][-1]
    assert first_version["standards"][-1]["limits"][0]["lower"] == "6"
    assert len(request("GET", path + "/history")["items"]) >= 3
    body["client_command_id"] = str(uuid4())
    body["expected_version"] = rules["version"]
    body["rules"][0]["lower"] = None
    body["rules"][0]["recovery_lower"] = None
    inherited = request("PUT", rule_path, body)
    assert inherited["base_rules"][0]["lower"] is None
    assert inherited["rules"][0]["lower"] == "8"
    body["client_command_id"] = str(uuid4())
    body["expected_version"] = inherited["version"]
    body["rules"][0]["lower"] = "4"
    request("PUT", rule_path, body, 422)


def test_http_scope_new_permissions_and_schema_spoofing(species_http):
    ids, request, login = species_http
    publish(request, standards(ids))
    stock(request, ids, "fish_a", "fry")
    path = f"/units/{ids['a']}/species-alerts"
    protected = request("GET", path)
    row = protected["current_protection"][0]
    forged = {k: row[k] for k in ["entry_id", "species_id", "standard_id", "active"]}
    forged["source_record_id"] = str(uuid4())
    request("PUT", path, {"client_command_id": str(uuid4()), "expected_version": protected["version"],
                         "entries": [forged], "reason": "拒绝客户端篡改来源"}, 422)
    login("farmer")
    assert request("GET", "/species-alert-standards")["permissions"]["can_manage_standards"] is False
    request("GET", f"/units/{ids['b']}/species-alerts", expected=404)
    request("PUT", "/species-alert-standards", {"client_command_id": str(uuid4()),
        "expected_version": 1, "standards": [], "reason": "普通员工不得发布标准"}, 403)
    request("PUT", path, {"client_command_id": str(uuid4()), "expected_version": protected["version"],
        "entries": [{k: row[k] for k in ["entry_id", "species_id", "standard_id", "active"]}],
        "reason": "无独立设置权不得改阶段"}, 403)
