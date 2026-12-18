"""塘和地块里现在装着哪些盒子。

这是业务规则要用的事实，不按操作人有没有设备权限过滤；要显示给人看时由调用方另查权限。"""

from . import device_facts


def cancelled(tx, gateway_ids) -> set[str]:
    """最近一次接入已取消，并且平台从没收到过它的联系和读数：等于没装过。"""
    ids = sorted({str(value) for value in gateway_ids})
    if not ids:
        return set()
    rows = tx.all(
        "SELECT l.gateway_id::text AS gateway_id,l.onboarding_phase,l.last_contact_at,"
        "d.last_seen_at,d.last_observed_at"
        " FROM farm.device_gateway_link(%s::uuid[]) l"
        " JOIN farm.device_last_data(%s::uuid[]) d USING(gateway_id)",
        (ids, ids),
    )
    return {
        row["gateway_id"] for row in rows
        if device_facts.never_arrived(
            row["onboarding_phase"], row["last_contact_at"], row["last_seen_at"], row["last_observed_at"]
        )
    }


def in_unit(tx, unit_id) -> list[dict]:
    """现在装在这里的盒子（含只登记了目标塘、还没有部署记录的），不含取消接入且从没上报过的。"""
    catalog = tx.all(
        "SELECT e.value->>'gateway_id' AS gateway_id,e.value->>'name' AS name"
        " FROM farm.collection_gateway_catalog() e(value) ORDER BY 2,1"
    )
    placed = device_facts.deployments(tx, [row["gateway_id"] for row in catalog])
    boxes = [
        {"gateway_id": row["gateway_id"], "name": row["name"]}
        for row in catalog
        if str((placed[row["gateway_id"]] or {}).get("unit_id")) == str(unit_id)
    ]
    skipped = cancelled(tx, [box["gateway_id"] for box in boxes])
    return [box for box in boxes if box["gateway_id"] not in skipped]
