"""地块（unit_type='FIELD'）测试帮手（二期“数据约定 E”）。

三期 Task 2 先建本文件只有 make_field；二期 Task 3 补 crop=（按 crop_code 写一行 farm.field_profiles）。
soil_probe 由二期 Task 6 加。"""

from people_scene import owner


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
