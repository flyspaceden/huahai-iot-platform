"""只管一个基地的人，取基地的地方都只给这一个：范围子查询的别名和调用方撞了，条件就成了自己等于自己。

只在显式指定的本机审计库运行。小程序登录不带基地清单，用例也不带。"""
# ruff: noqa: F401,F811

import pytest
from test_collection_postgres import collection_scene
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene

from huahai_iot_farm import alert_weather, inventory_options, weather, weather_observed
from huahai_iot_farm.repository import FarmError


@pytest.fixture
def keeper(collection_scene):
    """按某个范围看公司的普通成员。"""
    c = collection_scene
    ids = c.s.ids
    for code in ("iot.weather.read", "iot.weather.configure", "inventory.purchase"):
        c.s.grant(ids["peer"], code, True)

    def scope(**where):
        (column, value), = where.items()
        c.sql(
            f"INSERT INTO farm.member_scopes(organization_id,membership_id,{column},granted_by)"
            " SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], value, ids["user"], ids["org"], ids["peer"]))

    scope(station_id=ids["a"])
    c.read = lambda call, **kw: c.run(call, ids["peer"], **kw)
    c.scope = scope
    return c


def stations(result):
    return {str(row["station_id"]) for row in result["items"]}


def test_base_weather_list(keeper):
    assert stations(keeper.read(weather.stations)) == {keeper.s.ids["a"]}
    keeper.scope(unit_id=keeper.s.ids["ub"])  # 能看 B 的一口塘，就能看 B 的天气：照旧
    assert stations(keeper.read(weather.stations)) == {keeper.s.ids["a"], keeper.s.ids["b"]}


@pytest.mark.parametrize("read", [weather.read, weather_observed.read, alert_weather.forecast, alert_weather.sources])
def test_weather_of_another_base(keeper, read):
    keeper.read(lambda tx: read(tx, keeper.s.ids["a"]))
    with pytest.raises(FarmError) as hidden:
        keeper.read(lambda tx: read(tx, keeper.s.ids["b"]))
    assert hidden.value.status == 404


def test_weather_source_options(keeper):
    assert stations(keeper.read(alert_weather.source_options)) == {keeper.s.ids["a"]}


def test_purchase_station_options(keeper):
    def read(tx):
        tx.pagination = ("scope-alias", None, 50, {})
        return inventory_options.options(tx, "PURCHASE", "stations")

    assert stations(keeper.read(read)) == {keeper.s.ids["a"]}


def test_reserved_alias_is_rejected(keeper):
    with pytest.raises(ValueError):
        keeper.read(lambda tx: tx.scope_sql("station", "granted_scope_"))
