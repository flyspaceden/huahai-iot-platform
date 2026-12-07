"""三期 Task 3：地块最近一次土壤化验的氮磷钾和分级（公司接口）。
前提：本地专用测试库（farm-at-080 + 097/098）。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from field_scene import make_field
from people_scene import PREFIX, data, new_phone
from people_scene import scene as base_scene  # noqa: F401
from soil_lab_scene import R, deactivate, soil_lab


@pytest.fixture
def scene(base_scene):  # noqa: F811
    """数据约定 D：owner 是公司超管的小程序会话，org 是公司编号，pond 是东平 1 号塘；
    worker_without_lab 是只看大屏的成员（没有 lab.read，也没有 lab.edit）。"""
    s = base_scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    s.person("大屏", "SCREEN_VIEWER", phone=new_phone(), scopes=[("station", s.ids.east)])
    return SimpleNamespace(
        s=s, ids=s.ids, owner=s.client("超管"), worker_without_lab=s.client("大屏"),
        org=str(s.ids.org), pond=s.ids.units["east"][0],
    )


def ago(days):
    """北京今天往前 days 天的日期（YYYY-MM-DD）。"""
    return (datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=days)).isoformat()


def url(scene, unit):
    return f"{PREFIX}/organizations/{scene.org}/units/{unit}/soil-nutrients"


def test_latest_recognised_sample_wins(scene):
    field = make_field(scene)
    soil_lab(
        scene, field, sample_date=ago(180),
        results=[R("碱解氮", "130"), R("有效磷", "8"), R("速效钾", "160")],
    )
    newest = soil_lab(
        scene, field, sample_date=ago(6), institution="示例检测中心",
        results=[R("碱解氮(N)", "85"), R("有效磷", "22.5"), R("有机质", "21.3", "g/kg")],
    )
    # 更新，但没有氮磷钾
    soil_lab(scene, field, sample_date=ago(4), results=[R("有机质", "20", "g/kg")])
    got = data(scene.owner.get(url(scene, field)))
    assert (got["available"], got["sampled_on"], got["institution"], got["stale"]) == (
        True, ago(6), "示例检测中心", False,
    )
    assert got["document_id"] == newest.document_id and got["asset_id"] == newest.asset_id
    assert [(i["code"], i["value_text"], i["grade"]) for i in got["items"]] == [
        ("N", "85", 4), ("P", "22.5", 2), ("K", None, None),
    ]
    assert got["basis"] == "全国第二次土壤普查养分分级"


def test_no_lab_data_inactive_documents_and_old_samples(scene):
    field = make_field(scene)
    assert data(scene.owner.get(url(scene, field))) == {"available": False, "items": []}
    doc = soil_lab(scene, field, sample_date=ago(400), results=[R("速效钾", "90")])
    assert data(scene.owner.get(url(scene, field)))["stale"] is True  # 超过 12 个月
    deactivate(scene, doc)
    assert data(scene.owner.get(url(scene, field))) == {"available": False, "items": []}


def test_permission_and_unit_type(scene):
    field = make_field(scene)
    soil_lab(scene, field, sample_date=ago(6), results=[R("速效钾", "90")])
    assert scene.worker_without_lab.get(url(scene, field)).status_code == 403
    assert scene.owner.get(url(scene, scene.pond)).status_code == 422
