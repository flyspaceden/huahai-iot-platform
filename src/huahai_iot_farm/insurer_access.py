"""保险公司查看层：保险公司的人读养殖公司数据的唯一入口。

- 保险公司的人只有身份级会话（不进任何公司），能看哪些塘、看哪几类，全部由库函数
  farm.current_insurer() / farm.insurer_visible_units()（迁移 072）按此刻生效的授权现算，不缓存。
- 真正读数据时，按“被看那口塘所属的养殖公司”开一个只读事务，Tx 换成保险查看替身
  （见 repository.Tx 里 insurer_units / insurer_codes 的分支）：范围只有本次允许的塘，
  权限只有本次那一类数据对应的只读码，永远不是公司负责人。
- 没授权、授权里没有这一类、或根本不是保险公司的人，一律按“没有找到”处理（404），不透露塘是否存在。
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from .repository import fail

# 九类数据 → 替身事务里给的只读权限码（PROFILE 每次都会并上）
CATEGORY_PERMISSIONS: dict[str, frozenset[str]] = {
    "PROFILE": frozenset({"structure.unit.read", "structure.station.read"}),
    "READINGS": frozenset({"iot.telemetry.read"}),
    "DEVICES": frozenset({"iot.telemetry.read"}),  # 不给 collection.read：那是全公司设备清单
    "ALERTS": frozenset({"iot.alerts.read"}),
    "AI": frozenset({"iot.telemetry.read", "iot.advice.read"}),
    "RECORDS": frozenset({"production.read"}),
    "PHOTOS": frozenset({"photos.read"}),
    "DOCUMENTS": frozenset({"reports.read", "lab.read"}),
    "WEATHER": frozenset({"iot.weather.read"}),
}


@dataclass(frozen=True)
class InsurerView:
    insurer_id: str
    unit_ids: tuple[str, ...]  # 本次事务里允许读的单元
    codes: frozenset[str]  # 本次事务里的只读权限码


def identity(tx) -> dict | None:
    """farm.current_insurer() 的结果；不是保险公司的在用人员时为 None。"""
    return tx.one("SELECT farm.current_insurer() AS insurer")["insurer"]


def visible_units(tx) -> list[dict]:
    """farm.insurer_visible_units() 的结果：此刻能看的单元（种类取并集、valid_until 为北京时间结束日）。"""
    return tx.one("SELECT farm.insurer_visible_units() AS units")["units"] or []


def _codes(category):
    return CATEGORY_PERMISSIONS[category] | CATEGORY_PERMISSIONS["PROFILE"]


def _lookup(service, actor):
    """身份级只读事务里取保险身份和此刻能看的单元。"""
    return service.run(actor, None, lambda tx: {"insurer": identity(tx), "units": visible_units(tx)})


def view(service, actor, unit_id: str, category: str, operation):
    """以保险查看替身读一口塘：operation(tx) 在该塘所属公司的只读事务里执行。
    tx.insurer_unit 是 insurer_visible_units 里这口塘的那一项（公司、基地名称、种类、结束日）。"""
    if category not in CATEGORY_PERMISSIONS:
        fail()
    try:
        wanted = str(UUID(str(unit_id)))
    except ValueError:
        fail()
    found = _lookup(service, actor)
    me = found["insurer"]
    unit = next((u for u in found["units"] if str(u["unit_id"]) == wanted), None) if me else None
    if not unit or category not in (unit.get("categories") or []):
        fail()

    def read(tx):
        tx.insurer_unit = unit
        return operation(tx)

    return service.run(
        actor,
        unit["organization_id"],
        read,
        insurer_view=InsurerView(str(me["insurer_id"]), (wanted,), _codes(category)),
    )


def view_by_company(service, actor, category: str, operation) -> list:
    """开放了 category 的单元按公司分组，每家公司一个只读替身事务；
    operation(tx, units) 的结果按公司顺序（insurer_visible_units 的排序）收集成列表。"""
    if category not in CATEGORY_PERMISSIONS:
        fail()
    found = _lookup(service, actor)
    me = found["insurer"]
    if not me:
        return []
    by_company: dict[str, list[dict]] = {}
    for unit in found["units"]:
        if category in (unit.get("categories") or []):
            by_company.setdefault(str(unit["organization_id"]), []).append(unit)
    results = []
    for organization_id, units in by_company.items():
        results.append(
            service.run(
                actor,
                organization_id,
                lambda tx, units=units: operation(tx, units),
                insurer_view=InsurerView(
                    str(me["insurer_id"]), tuple(str(u["unit_id"]) for u in units), _codes(category)
                ),
            )
        )
    return results
