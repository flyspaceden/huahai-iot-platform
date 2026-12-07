"""地块（unit_type='FIELD'）测试帮手（二期“数据约定 E”）。

三期 Task 2 先建本文件只有 make_field；二期 Task 3 补 crop=（按 crop_code 写一行 farm.field_profiles）。
soil_probe 由二期 Task 6 加。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from people_scene import owner

# 土壤探头各指标的单位（与平台指标登记一致）
SOIL_UNITS = {41301: "℃", 41302: "%VWC", 41303: "mS/cm", 41304: "—", 41307: "mg/kg"}


def make_field(scene_or_ins, *, name="荔枝一区", station=None, crop=None):
    """用属主连接插一块地块，默认放在东平基地（和东平 1 号塘同一个塘组），返回 unit_id 字符串。
    给了 crop（作物编码，须在 farm.crops 里）就再写一行地块档案（version=1）。"""
    s = getattr(scene_or_ins, "s", scene_or_ins)
    station = station or s.ids.east
    with owner() as c:
        group = c.execute(
            "SELECT group_id FROM farm.management_groups WHERE organization_id=%s AND station_id=%s "
            "ORDER BY created_at,group_id LIMIT 1",
            (s.ids.org, station),
        ).fetchone()["group_id"]
        unit = c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,'FIELD',%s) RETURNING unit_id",
            (s.ids.org, station, group, name),
        ).fetchone()["unit_id"]
        if crop is not None:
            actor = c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) "
                "VALUES(gen_random_uuid(),'地块档案测试') RETURNING user_id"
            ).fetchone()["user_id"]
            c.execute(
                "INSERT INTO farm.field_profiles(organization_id,unit_id,crop_code,updated_by) "
                "VALUES(%s,%s,%s,%s)",
                (s.ids.org, unit, crop, actor),
            )
        return str(unit)


def soil_probe(ins, unit, values, *, minutes_ago=10):
    """一个合成土壤盒子：每个指标一路，测点显式绑定到 unit，每路写一条 minutes_ago 分钟前的读数。
    values = {指标编码: 值文本}；造法照 test_insurer_monitor_postgres._probe。返回 gateway_id。"""
    from insurer_scene import platform
    from test_koi_fast_series_045_postgres import gateway, store

    now = datetime.now(UTC).replace(microsecond=0)
    key = "s" + uuid4().hex[:6]
    with platform() as c:
        point = str(uuid4())
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, ins.station, "土壤测点" + key, ins.admin),
        )
        codes = list(values)
        gw, configs = gateway(
            c, None, ins.station, ins.admin, key, "ins-" + key + "-do", [(1, point, now - timedelta(days=3))],
            extra=[(f"soil-{key}-{code}", f"soil{code}", code, SOIL_UNITS[code]) for code in codes],
        )
        c.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from)"
            " VALUES(%s,%s,%s,%s,%s)",
            (ins.org, ins.station, unit, point, now - timedelta(days=2)),
        )
        for index, code in enumerate(codes, start=1):  # 第 0 路是 gateway() 自带的溶解氧，不写读数
            store(c, gw, ins.station, configs[1]["config"], 1, now - timedelta(minutes=minutes_ago),
                  values[code], channel=index, metric_name=str(code))
    return gw
