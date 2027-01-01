"""基地列表和基地详情（只读）：基地里有哪些塘和地块、养什么、种什么、盒子好不好。

能看到的基地：范围内的基地，加上范围内的组（没有塘的也算）、塘和地块所在的基地；看不到的一律 404。
盒子状态只取一次设备清单（device_board.devices），不逐塘查。"""

from . import device_board
from . import pond_map_service as maps
from .repository import fail
from .weather_points import MAX_POINTS

BASE_FIELDS = ("station_id", "station_code", "name", "status", "version",
               "province", "city", "district", "address_detail")


def _member(tx):
    # 保险查看替身不能走养殖公司的基地接口
    if tx.membership().get("role_code") == "INSURER_VIEWER":
        fail()
    maps.member(tx)
    if not tx.permissions() & {"structure.station.read", "structure.unit.read"}:
        fail("SCOPE_FORBIDDEN", "没有查看基地的权限", 403)


def _units(tx, station_id=None):
    """范围内的塘和地块（含已停用的）；给了基地就只取这个基地的。
    养什么、是不是在养属于养殖记录：没有 production.read 的人两项都是 None。"""
    if "structure.unit.read" not in tx.permissions():
        return []
    scope, params = tx.scope_sql("unit", "u")
    rows = tx.all(
        f"""SELECT u.unit_id,u.station_id,u.group_id,u.unit_type,u.name,u.code,u.area_value,u.area_unit,
          u.status,u.version,
          (SELECT string_agg(DISTINCT s.name,'、') FROM farm.cycle_batch_links k
            JOIN farm.batch_intakes i ON i.batch_id=k.batch_id
            JOIN farm.species s ON s.species_id=i.species_id
            WHERE k.cycle_id=z.cycle_id AND k.valid_until IS NULL) AS raising,
          p.crop_code,c.name AS crop_name,p.soil_texture,p.field_capacity_pct,
          coalesce(p.version,0) AS profile_version,z.cycle_id IS NOT NULL AS cycle_open
        FROM farm.production_units u
        LEFT JOIN farm.unit_cycles z ON z.organization_id=u.organization_id AND z.unit_id=u.unit_id
          AND z.state='OPEN'
        LEFT JOIN farm.field_profiles p ON p.organization_id=u.organization_id AND p.unit_id=u.unit_id
        LEFT JOIN farm.crops c ON c.crop_code=p.crop_code
        WHERE u.organization_id=%s AND (%s::uuid IS NULL OR u.station_id=%s) AND ({scope})
        ORDER BY u.created_at,u.unit_id""",
        (tx.org, station_id, station_id, *params),
    )
    if "production.read" in tx.permissions():
        return rows
    return [{**row, "raising": None, "cycle_open": None} for row in rows]


def _groups(tx, units, station_id=None):
    """范围内的组（没有塘的也给），加上看得到的塘所在的组。
    can_add 表示这个人的范围包含这个组，能在里面建塘和地块；只分到塘的人为 False。"""
    if "structure.group.read" not in tx.permissions():
        return []
    scope, params = tx.scope_sql("group", "g")
    rows = tx.all(
        f"""SELECT g.group_id,g.station_id,g.name,g.status,g.version,({scope}) AS can_add
        FROM farm.management_groups g
        WHERE g.organization_id=%s AND (%s::uuid IS NULL OR g.station_id=%s)
        ORDER BY g.sort_order,g.created_at,g.group_id""",
        (*params, tx.org, station_id, station_id),
    )
    through_units = {row["group_id"] for row in units}
    return [row for row in rows if row["can_add"] or row["group_id"] in through_units]


def _stations(tx, units, groups, station_id=None):
    """看得到的基地；whole_station 表示这个人的范围包含整个基地。"""
    scope, params = tx.scope_sql("station", "r")
    rows = tx.all(
        f"""SELECT r.*,({scope}) AS whole_station FROM iot.stations r
        WHERE r.organization_id=%s AND (%s::uuid IS NULL OR r.station_id=%s)
        ORDER BY r.created_at,r.station_id""",
        (*params, tx.org, station_id, station_id),
    )
    by_station = "structure.station.read" in tx.permissions()
    reached = {row["station_id"] for row in [*units, *groups]}
    return [r for r in rows if (by_station and r["whole_station"]) or r["station_id"] in reached]


def _devices(tx):
    """设备清单（盒子和探头各一行）；没有看设备权限的人是 None。一次请求只取一次。"""
    if not tx.permissions() & {device_board.COMPANY_VIEW, device_board.POND_VIEW}:
        return None
    return device_board.devices(tx)["items"]


def _boxes(devices):
    """{unit_id: [盒子]}，直接装在基地上的记在 station_id 名下；看不到设备的人是 None。状态和“要处理”直接用设备清单算好的。"""
    if devices is None:
        return None
    result = {}
    for item in devices:
        place = item["station_id"] if item["place"] == "STATION" else item["unit_id"]
        if item["kind"] == "GATEWAY" and place:
            result.setdefault(str(place), []).append({
                "gateway_id": item["gateway_id"],
                "name": item["name"],
                "label": item["state_label"],
                **{key: item[key] for key in (
                    "state", "state_text", "next_action", "next_device_id", "attention",
                    "notices", "onboarding",
                )},
            })
    return result


def _weather_stations(devices, units, station_id):
    """这个基地里还接在盒子上的气象探头；看不到设备的人是 None。units 是这个基地里看得到的塘和地块。
    在哪个塘按盒子现在的位置算：安装记录待核对的探头自己没有塘。"""
    if devices is None:
        return None
    visible = {str(u["unit_id"]) for u in units}
    boxes = {item["gateway_id"]: item for item in devices
             if item["kind"] == "GATEWAY" and (
                 str(item["station_id"]) == str(station_id) if item["place"] == "STATION"
                 else str(item["unit_id"]) in visible)}
    return [
        {
            **{key: item[key] for key in (
                "device_id", "name", "gateway_id", "state", "state_label", "attention", "readings",
            )},
            "gateway_name": box["name"],
            "unit_id": box["unit_id"],
            "unit_name": box["unit_name"],
        }
        for item in devices
        if item["kind"] == "SENSOR" and item["use_kind"] == "WEATHER" and item["attached"]
        and (box := boxes.get(item["gateway_id"]))
    ]


def _cameras(tx, station_id, units):
    """(登记过的相机数, 有视角对着的地块)。删掉的相机不算，它的旧照片页面上也不再显示。
    看不到任何地块的人没有摄像头。建相机表的迁移 120 还没执行时相机数为 None，不能让基地页报错。"""
    if not any(u["unit_type"] == "FIELD" for u in units):
        return 0, set()
    if not tx.one("SELECT to_regclass('farm.cameras') IS NOT NULL AS ready")["ready"]:
        return None, set()
    total = tx.one("SELECT count(*) AS n FROM farm.cameras WHERE organization_id=%s AND station_id=%s "
                   "AND removed_at IS NULL",
                   (tx.org, station_id))["n"]
    if not total:
        return 0, set()
    rows = tx.all(
        """SELECT DISTINCT unit_id FROM (
            SELECT DISTINCT ON (v.camera_id,v.preset_no) v.unit_id FROM farm.camera_views v
            JOIN farm.cameras c ON c.camera_id=v.camera_id
            WHERE v.organization_id=%s AND c.organization_id=%s AND c.station_id=%s AND c.removed_at IS NULL
            ORDER BY v.camera_id,v.preset_no,v.created_at DESC,v.view_id DESC) latest""",
        (tx.org, tx.org, station_id),
    )
    return total, {row["unit_id"] for row in rows}


def _base(station, units, boxes):
    """units 是这个基地里看得到的塘和地块。"""
    active = [u["unit_type"] for u in units if u["status"] == "ACTIVE"]
    placed = [
        box for u in units if u["unit_type"] in {"POND", "FIELD"}
        for box in (boxes or {}).get(str(u["unit_id"]), [])
    ] + (boxes or {}).get(str(station["station_id"]), [])
    return {
        **{key: station[key] for key in BASE_FIELDS},
        "whole_station": station["whole_station"],
        "pond_count": active.count("POND"),
        "field_count": active.count("FIELD"),
        "boxes": None if boxes is None
        else {"total": len(placed), "attention": sum(box["attention"] for box in placed)},
    }


def listing(tx) -> dict:
    _member(tx)
    units = _units(tx)
    stations = _stations(tx, units, _groups(tx, units))
    boxes = _boxes(_devices(tx))
    by_station = {}
    for u in units:
        by_station.setdefault(u["station_id"], []).append(u)
    return {
        "items": [_base(s, by_station.get(s["station_id"], []), boxes) for s in stations],
        # 负责人、平台人员、全公司范围的成员；只管部分基地的人不能新建基地
        "whole_company": tx.is_company_permission_owner() or tx.membership()["scope_mode"] == "ALL_COMPANY",
    }


def detail(tx, station_id) -> dict:
    _member(tx)
    units = _units(tx, station_id)
    groups = _groups(tx, units, station_id)
    station = next(iter(_stations(tx, units, groups, station_id)), None)
    if not station:
        fail()
    devices = _devices(tx)
    boxes = _boxes(devices)
    # 登记行的 FULL 可能过时（人自己换进去了、来源有了空位），所以还要看来源现在的内容
    weather = tx.one(
        """SELECT cardinality(s.observed_point_ids) AS n,
            cardinality(s.observed_point_ids)>=%s AND EXISTS(
              SELECT 1 FROM farm.alert_weather_auto_points a
              WHERE a.organization_id=s.organization_id AND a.station_id=s.station_id
                AND a.state='FULL' AND a.point_id<>ALL(s.observed_point_ids)) AS is_full
        FROM farm.alert_weather_sources s WHERE s.organization_id=%s AND s.station_id=%s""",
        (MAX_POINTS, tx.org, station_id),
    ) if "iot.weather.read" in tx.permissions() else None
    cameras, watched = _cameras(tx, station_id, units)
    return {
        **_base(station, units, boxes),
        # 坐标和监测范围与后台基地接口同形：坐标是数字，范围原样给
        "latitude": None if station["latitude"] is None else float(station["latitude"]),
        "longitude": None if station["longitude"] is None else float(station["longitude"]),
        "remote_monitoring": station["remote_monitoring"],
        "groups": [{key: value for key, value in g.items() if key != "station_id"} for g in groups],
        "units": [
            {
                **{key: value for key, value in u.items() if key != "station_id"},
                "boxes": None if boxes is None else boxes.get(str(u["unit_id"]), []),
                # 有没有摄像头视角（每个相机位置的最新版本）对着这块地
                "has_cameras": u["unit_type"] == "FIELD" and u["unit_id"] in watched,
            }
            for u in units
        ],
        # 已登记成气象来源的测点数（不含天气预报）；没有 iot.weather.read 时为 0
        "weather_sources": weather["n"] if weather else 0,
        # 直接装在基地上的盒子，不在哪个塘里
        "station_boxes": None if boxes is None else boxes.get(str(station["station_id"]), []),
        "weather_stations": _weather_stations(devices, units, station["station_id"]),
        # 气象来源满 30 个、有气象探头没加上；没有 iot.weather.read 时为 False
        "weather_full": bool(weather and weather["is_full"]),
        "cameras": cameras,
    }
