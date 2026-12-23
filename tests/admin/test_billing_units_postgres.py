"""AI 会员平台核定：按公司读生产单元（huahai_farm_runtime + 行级安全按公司），连本机任务专用测试库。"""

import sys
from pathlib import Path
from uuid import uuid4

import psycopg

from huahai_iot_admin.billing_units import list_company_units

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))

from people_scene import RUNTIME_DSN, scene  # noqa: E402,F401


def _runtime():
    connection = psycopg.connect(RUNTIME_DSN.read_text().strip())
    assert connection.info.user == "huahai_farm_runtime"
    return connection


def test_lists_only_that_company_units(scene):  # noqa: F811
    units = list_company_units(_runtime, str(scene.ids.org))
    expected = {*scene.ids.units["east"], *scene.ids.units["west"]}
    assert {unit["unit_id"] for unit in units} == expected
    assert {unit["unit_type"] for unit in units} == {"POND"}
    assert {unit["business_type"] for unit in units} == {"AQUACULTURE"}
    fields = {
        "unit_id", "name", "station_name", "unit_type", "area_value", "area_unit", "status", "business_type",
    }
    assert set(units[0]) == fields
    assert all(unit["station_name"] for unit in units)
    # 别的公司编号：行级安全只放这家，读不到上面任何一口塘
    assert list_company_units(_runtime, str(uuid4())) == []
