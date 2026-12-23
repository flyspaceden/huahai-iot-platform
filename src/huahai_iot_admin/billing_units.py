"""AI 会员平台后台：读一家公司的全部生产单元（塘、地块等），给面积核定页对照用。

读法照 `screen_ponds.py` 的单元目录：在这家公司的行级安全上下文里读（只设 `farm.organization_id`，
不带任何业务身份），只读事务；公司类型（AQUACULTURE / KOI）一并带出，用来给建议的计费类别。
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row

MAX_UNITS = 10000
UNIT_FIELDS = (
    "unit_id", "name", "station_name", "unit_type", "area_value", "area_unit", "status", "business_type",
)


def list_company_units(connection_factory, organization_id: str) -> list[dict[str, Any]]:
    with connection_factory() as connection:
        connection.row_factory = dict_row
        connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
        # 只这家公司：行级安全按 farm.company() 过滤；其余身份一律清空，不沿用连接上的旧值
        connection.execute(
            "SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id','',true),"
            "set_config('farm.admin_id','',true),set_config('farm.token_hash','',true),"
            "set_config('farm.insurer_id','',true),set_config('farm.platform_super_admin','false',true)",
            (str(organization_id),),
        )
        rows = connection.execute(
            "SELECT u.unit_id::text AS unit_id,u.name,s.name AS station_name,u.unit_type,u.area_value,"
            "u.area_unit,u.status,o.business_type FROM farm.production_units u "
            "JOIN iot.organizations o ON o.organization_id=u.organization_id "
            "LEFT JOIN iot.stations s ON s.station_id=u.station_id "
            "WHERE u.organization_id=%s ORDER BY u.unit_type<>'POND',u.code,u.unit_id LIMIT %s",
            (str(organization_id), MAX_UNITS),
        ).fetchall()
    return [
        {
            **{key: row[key] for key in UNIT_FIELDS},
            "area_value": None if row["area_value"] is None else str(row["area_value"]),
        }
        for row in rows
    ]
