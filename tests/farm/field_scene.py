"""地块（unit_type='FIELD'）测试帮手。

二期（INSURER_FIELD_BASE_PHASE2）合回前，三期 Task 2 先建本文件且只有 make_field（不带 crop）；
二期合回时按其“数据约定 E”补 crop / soil_probe。"""

from people_scene import owner


def make_field(scene_or_ins, *, name="荔枝一区", station=None):
    """用属主连接插一块地块，默认放在东平基地（和东平 1 号塘同一个塘组），返回 unit_id 字符串。"""
    s = getattr(scene_or_ins, "s", scene_or_ins)
    station = station or s.ids.east
    with owner() as c:
        group = c.execute(
            "SELECT group_id FROM farm.management_groups WHERE organization_id=%s AND station_id=%s "
            "ORDER BY created_at,group_id LIMIT 1",
            (s.ids.org, station),
        ).fetchone()["group_id"]
        return str(
            c.execute(
                "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,'FIELD',%s) RETURNING unit_id",
                (s.ids.org, station, group, name),
            ).fetchone()["unit_id"]
        )
