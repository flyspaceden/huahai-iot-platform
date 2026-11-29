"""保险公司查看接口：保险大屏（第 3 期）。经 insurer_api.Ctx 取身份、开查看事务。

- GET /insurer/stations/{station_id}/geometries（PROFILE）：这个基地里此刻可见的单元和各自的塘轮廓
  （farm.unit_geometry_versions 版本号最大的一条，没有给 null）；一个可见单元都没有 → 404。
  只取这个基地的单元，不借用按基地或按公司出数的读取。"""

from __future__ import annotations

from uuid import UUID

from fastapi import Request

from .repository import fail

# 每个单元取版本号最大的一条地理范围
_GEOMETRIES = """SELECT DISTINCT ON (g.unit_id) g.unit_id::text AS unit_id,g.shape,g.coordinate_system
    FROM farm.unit_geometry_versions g
    WHERE g.organization_id=%s AND g.unit_id=ANY(%s::uuid[])
    ORDER BY g.unit_id,g.version DESC"""


def geometry_rows(tx, units, station_id) -> list[dict]:
    """units 里属于这个基地的单元（保持 insurer_visible_units 的顺序），每项 {unit_id,name,unit_type,geometry}。"""
    mine = [u for u in units if str(u["station_id"]) == str(station_id)]
    if not mine:
        return []
    shapes = {row["unit_id"]: row for row in tx.all(_GEOMETRIES, (tx.org, [str(u["unit_id"]) for u in mine]))}
    items = []
    for u in mine:
        shape = shapes.get(str(u["unit_id"]))
        items.append({
            "unit_id": u["unit_id"],
            "name": u["name"],
            "unit_type": u["unit_type"],
            "geometry": (
                {"shape": shape["shape"], "coordinate_system": shape["coordinate_system"]} if shape else None
            ),
        })
    return items


def install(router, ctx):
    @router.get("/insurer/stations/{station_id}/geometries")
    def insurer_station_geometries(request: Request, station_id: UUID):
        groups = ctx.companies(request, "PROFILE", lambda tx, units: geometry_rows(tx, units, station_id))
        items = [item for group in groups for item in group]
        if not items:
            fail()
        return ctx.result(request, {"items": items})
