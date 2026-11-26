"""锦鲤通道最终修复 I2：锦鲤专用指标（41212 硝酸盐 / 41213 ORP）只给锦鲤公司看、只许锦鲤公司选。

本地指标目录里这两个编码已可用（相当于线上执行过 scripts/register_koi_metric_catalog.py 之后）：
水产养殖公司各处给公司看的指标目录应与登记之前一致（即去掉这两个编码），保存时选它们按不支持拒绝；
锦鲤公司照常能看到、能选。
前提：本地专用测试库已执行 next/040–043；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
"""

from uuid import uuid4

import pytest
from koi_fixtures import koi_company, owner, set_business_type  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, command, database, unit  # noqa: F401

from huahai_iot_farm import (
    alert_rule_center,
    alert_rule_imports,
    overview,
    pond_alerts,
    quality_reports,
    species_alerts,
)
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

KOI_CODES = {41212, 41213}


def _codes(options):
    return {int(o["code"]) for o in options}


@pytest.fixture
def granted(monkeypatch):
    """这里只核指标目录，不核权限：把当前成员当作公司权限负责人、拥有全部农事权限。"""
    from huahai_iot_farm.permissions import PERMISSION_CODES
    from huahai_iot_farm.repository import Tx

    monkeypatch.setattr(Tx, "is_company_permission_owner", lambda self: True)
    monkeypatch.setattr(Tx, "permissions", lambda self: set(PERMISSION_CODES))
    monkeypatch.setattr(Tx, "require", lambda self, code: None)


def _catalogs(database, pond):
    """各处给公司看的指标目录（编码集合）。"""

    def read(tx):
        return {
            "overview": _codes(overview.settings(tx)["metric_options"]),
            "pond_alert_rules": _codes(pond_alerts.rules(tx, pond)["metric_options"]),
            "rule_center": _codes(alert_rule_center.catalog(tx)["metric_options"]),
            "baselines": _codes(alert_rule_center.baselines(tx)["metric_options"]),
            "rule_imports": _codes(alert_rule_imports.options(tx)["metric_options"]),
            "species_catalog": _codes(species_alerts.catalog(tx)["metric_options"]),
            "species_unit": _codes(species_alerts.read(tx, pond)["metric_options"]),
            "quality_reports": _codes(quality_reports.options(tx)["metric_options"]),
        }

    return PostgresFarmRepository(database).run(LOCAL_PROFILES["admin"], I["organization_id"], read)


def test_catalogs_hide_koi_metrics_for_aquaculture(database, clients, granted):
    pond = unit(clients)
    # 登记之前的目录 = 底层目录去掉锦鲤编码（本地目录里两个编码已可用）
    assert _codes(pond_alerts.metric_options()) >= KOI_CODES
    assert _codes(species_alerts.metric_options()) >= KOI_CODES
    before = {
        "overview": _codes(overview.metric_options()) - KOI_CODES,
        "pond_alert_rules": _codes(pond_alerts.metric_options()) - KOI_CODES,
        "species": _codes(species_alerts.metric_options()) - KOI_CODES,
    }
    aquaculture = _catalogs(database, pond)
    for name, codes in aquaculture.items():
        expected = before["overview"] if name == "overview" else (
            before["species"] if name.startswith("species") or name == "quality_reports"
            else before["pond_alert_rules"])
        assert codes == expected, name

    set_business_type("KOI")
    try:
        koi = _catalogs(database, pond)
    finally:
        set_business_type("AQUACULTURE")
    assert all(codes >= KOI_CODES for codes in koi.values()), koi


def test_aquaculture_cannot_save_koi_metric(database, clients, granted):
    """水产养殖公司保存首页指标、塘口规则、鱼种阶段标准时选锦鲤编码：拒绝；锦鲤公司首页指标可以选。"""
    current = clients["admin"].get(ORG_PATH + "/overview-settings").json()["data"]
    body = command(expected_version=current["version"], metric_codes=[41206, 41212])
    refused = clients["admin"].put(ORG_PATH + "/overview-settings", json=body)
    assert refused.status_code == 422 and refused.json()["error"]["reason_code"] == "VALIDATION_FAILED"
    assert refused.json()["error"]["message"] == "请选择不重复的已登记数值指标"

    pond = unit(clients)
    rule = pond_alerts.AlertRulesSave.model_validate(command(
        expected_version=0, notification_policy={"mode": "ALL_AUTHORIZED"}, rules=[{
            "rule_id": str(uuid4()), "metric_code": 41212, "enabled": True, "upper": "80",
            "severity": "WARNING", "sustain_seconds": 0, "recovery_seconds": 0, "stale_after_seconds": 3600,
        }]))
    with pytest.raises(FarmError) as error:
        PostgresFarmRepository(database).run(
            LOCAL_PROFILES["admin"], I["organization_id"], lambda tx: pond_alerts.save_rules(tx, pond, rule)
        )
    assert error.value.status == 422 and str(error.value) == "只能配置已登记数值指标"

    standards = species_alerts.StandardsSave.model_validate(command(
        expected_version=0, reason="锦鲤编码", standards=[{
            "standard_id": str(uuid4()), "species_id": str(uuid4()), "stage_name": "成鱼",
            "limits": [{"metric_code": 41213, "lower": "200", "upper": "500"}]}]))
    with pytest.raises(FarmError) as error:
        PostgresFarmRepository(database).run(
            LOCAL_PROFILES["admin"], I["organization_id"],
            lambda tx: species_alerts.save_catalog(tx, standards),
        )
    assert error.value.status == 422 and str(error.value) == "只能设置已登记数值指标"

    set_business_type("KOI")
    try:
        current = clients["admin"].get(ORG_PATH + "/overview-settings").json()["data"]
        assert _codes(current["metric_options"]) >= KOI_CODES
        body = command(expected_version=current["version"], metric_codes=current["metric_codes"])
        body["metric_codes"] = [*[c for c in body["metric_codes"] if c not in KOI_CODES][:11], 41212]
        saved = clients["admin"].put(ORG_PATH + "/overview-settings", json=body)
        assert saved.status_code == 200, saved.text
        # 改回原来的首页指标
        version = saved.json()["data"]["version"]
        restore = command(expected_version=version, metric_codes=current["metric_codes"])
        assert clients["admin"].put(ORG_PATH + "/overview-settings", json=restore).status_code == 200
    finally:
        set_business_type("AQUACULTURE")
