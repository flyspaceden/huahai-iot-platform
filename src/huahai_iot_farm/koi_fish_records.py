"""锦鲤通道：鱼的换池、改状态、参赛记录、删除鱼档案。

- 每个接口第一步 require_koi（非锦鲤公司 409 KOI_ONLY，先于 403 / 404），
  再要“管理鱼档案（锦鲤）”（koi.fish.manage）；
- 鱼在命令里加锁读取（visible_fish(lock=True)），不在本人范围 / 已删除一律 404；改鱼时 version 加一；
- 换池、改状态各写一条只增不改的流水（farm.koi_fish_events）；删除不写流水；
- 只有在养的鱼能换池（R5）；参赛记录不限状态；
- 日期（换池日期、状态日期）不能晚于鱼池所在基地业务时区的今天（tx.station_day）；
- 作废参赛记录：本人录的可作废，别人录的要“撤销照片”（photos.void，R10）；
- 删除（R4）：软删除，只改 deleted_at / deleted_by，照片和参赛记录行不动；
  要 photos.void，并且 confirm_code 等于编号；
- 所有检查都在 tx.command 的 apply 里做：同一命令编号重放（哪怕鱼已换池 / 已删除）总能拿回原回执。
"""

from __future__ import annotations

from datetime import UTC, datetime

from .koi_board import POND
from .koi_fish import DELETE, MANAGE, STATUS_LABELS, visible_fish
from .koi_manual import require_koi
from .repository import fail

KEEPING = "KEEPING"
YEAR_MIN = 1980
SHOW_NAME_MAX = 60
CLASS_NAME_MAX = 40
PLACING_MAX = 40
NOT_KEEPING = "这条鱼已经不在养了"


def _today(tx, unit) -> object:
    """鱼池所在基地业务时区的今天。"""
    return tx.station_day(unit["station_id"], datetime.now(UTC))


def _not_after_today(tx, unit, value, label):
    if value > _today(tx, unit):
        fail("VALIDATION_FAILED", f"{label}不能晚于今天", 422)


def _unit_of(tx, unit_id):
    return tx.one(
        "SELECT * FROM farm.production_units WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id)
    )


def _event(tx, fish_id, kind, from_value, to_value, effective_date):
    tx.execute(
        """INSERT INTO farm.koi_fish_events
 (organization_id,fish_id,kind,from_value,to_value,effective_date,recorded_by)
 VALUES(%s,%s,%s,%s,%s,%s,%s)""",
        (tx.org, fish_id, kind, from_value, to_value, effective_date, tx.actor),
    )


def _required_text(value, label, limit):
    text = (value or "").strip()
    if not 1 <= len(text) <= limit:
        fail("VALIDATION_FAILED", f"{label}去掉首尾空格后须为 1–{limit} 个字", 422)
    return text


def _optional_text(value, label, limit):
    text = (value or "").strip()
    if len(text) > limit:
        fail("VALIDATION_FAILED", f"{label}最多 {limit} 个字", 422)
    return text or None


# ---------------------------------------------------------------- 换池


def move(tx, fish_id, body) -> dict:
    """把在养的鱼换到另一口在用的鱼池，记一条 MOVE 流水。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        fish = visible_fish(tx, fish_id, lock=True)
        if fish["status"] != KEEPING:
            fail("KOI_FISH_NOT_KEEPING", NOT_KEEPING, 409)
        target = tx.resource("unit", body.unit_id)  # 不在本人范围 / 不存在 → 404
        if str(target["unit_id"]) == str(fish["unit_id"]):
            fail("VALIDATION_FAILED", "这条鱼已经在这个鱼池里了", 422)
        if target["unit_type"] != POND:
            fail("VALIDATION_FAILED", "请选择一个鱼池", 422)
        station = tx.one("SELECT status FROM iot.stations WHERE station_id=%s", (target["station_id"],))
        if target["status"] != "ACTIVE" or not station or station["status"] != "ACTIVE":
            fail("VALIDATION_FAILED", "这个鱼池已停用", 422)
        _not_after_today(tx, target, body.moved_on, "换池日期")
        row = tx.one(
            """UPDATE farm.koi_fish SET unit_id=%s,version=version+1 WHERE organization_id=%s AND fish_id=%s
 RETURNING fish_id,unit_id,version""",
            (target["unit_id"], tx.org, fish_id),
        )
        _event(tx, fish_id, "MOVE", str(fish["unit_id"]), str(target["unit_id"]), body.moved_on)
        return {"fish_id": row["fish_id"], "unit_id": row["unit_id"], "version": row["version"]}

    return tx.command(f"koi-fish-move:{fish_id}", body, apply)


# ---------------------------------------------------------------- 改状态


def set_status(tx, fish_id, body) -> dict:
    """改鱼的状态（在养 / 已出售 / 已淘汰 / 已死亡），可以改回在养，记一条 STATUS 流水。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        fish = visible_fish(tx, fish_id, lock=True)
        if body.status == KEEPING and body.status_date is not None:
            fail("VALIDATION_FAILED", "改回在养时不用填日期", 422)
        if body.status != KEEPING and body.status_date is None:
            fail("VALIDATION_FAILED", f"请填写{STATUS_LABELS[body.status]}的日期", 422)
        if body.status == fish["status"]:
            fail("VALIDATION_FAILED", f"这条鱼已经是“{STATUS_LABELS[body.status]}”了", 422)
        unit = _unit_of(tx, fish["unit_id"])
        if body.status_date is not None:
            _not_after_today(tx, unit, body.status_date, "日期")
        effective = body.status_date or _today(tx, unit)
        row = tx.one(
            """UPDATE farm.koi_fish SET status=%s,status_date=%s,version=version+1
 WHERE organization_id=%s AND fish_id=%s RETURNING fish_id,status,version""",
            (body.status, body.status_date, tx.org, fish_id),
        )
        _event(tx, fish_id, "STATUS", fish["status"], body.status, effective)
        return {"fish_id": row["fish_id"], "status": row["status"], "version": row["version"]}

    return tx.command(f"koi-fish-status:{fish_id}", body, apply)


# ---------------------------------------------------------------- 参赛记录


def add_show(tx, fish_id, body) -> dict:
    """给一条鱼加参赛记录（不限鱼的状态：已出售的鱼也能补录）。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        fish = visible_fish(tx, fish_id, lock=True)
        this_year = _today(tx, _unit_of(tx, fish["unit_id"])).year
        if not YEAR_MIN <= body.show_year <= this_year:
            fail("VALIDATION_FAILED", f"比赛年份须在 {YEAR_MIN}–{this_year} 之间", 422)
        row = tx.one(
            """INSERT INTO farm.koi_fish_shows
 (organization_id,fish_id,show_name,show_year,class_name,"placing",recorded_by)
 VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING show_id""",
            (
                tx.org,
                fish_id,
                _required_text(body.show_name, "比赛名称", SHOW_NAME_MAX),
                body.show_year,
                _optional_text(body.class_name, "组别", CLASS_NAME_MAX),
                _required_text(body.placing, "名次", PLACING_MAX),
                tx.actor,
            ),
        )
        return {"show_id": row["show_id"]}

    return tx.command(f"koi-fish-show:{fish_id}", body, apply)


def void_show(tx, show_id, body) -> dict:
    """作废一条参赛记录：本人录的可作废，别人录的要“撤销照片”（photos.void）。已作废的再作废照常回已作废。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        show = tx.one(
            """SELECT show_id,fish_id,recorded_by FROM farm.koi_fish_shows
 WHERE organization_id=%s AND show_id=%s""",
            (tx.org, show_id),
        )
        if not show:
            fail("NOT_FOUND", "没有找到这条参赛记录", 404)
        visible_fish(tx, show["fish_id"])  # 鱼已删除 / 不在本人范围 → 404
        if str(show["recorded_by"]) != str(tx.actor) and DELETE not in tx.permissions():
            fail("SCOPE_FORBIDDEN", "只有录入人或能撤销照片的人可以作废这条参赛记录", 403)
        tx.execute(
            """UPDATE farm.koi_fish_shows SET voided_at=clock_timestamp(),voided_by=%s
 WHERE organization_id=%s AND show_id=%s AND voided_at IS NULL""",
            (tx.actor, tx.org, show_id),
        )
        return {"show_id": show_id, "voided": True}

    return tx.command(f"koi-fish-show-void:{show_id}", body, apply)


# ---------------------------------------------------------------- 删除


def delete_fish(tx, fish_id, body) -> dict:
    """删除鱼档案（软删除）：要“撤销照片”（photos.void），confirm_code 须等于编号（忽略首尾空白和大小写）。"""
    require_koi(tx)
    tx.require(MANAGE)
    tx.require(DELETE)

    def apply():
        fish = visible_fish(tx, fish_id, lock=True)
        if (body.confirm_code or "").strip().casefold() != fish["code"].strip().casefold():
            fail("VALIDATION_FAILED", "编号不对，没有删除", 422)
        tx.execute(
            """UPDATE farm.koi_fish SET deleted_at=clock_timestamp(),deleted_by=%s,version=version+1
 WHERE organization_id=%s AND fish_id=%s""",
            (tx.actor, tx.org, fish_id),
        )
        return {"fish_id": fish["fish_id"], "deleted": True}

    return tx.command(f"koi-fish-deletion:{fish_id}", body, apply)


# ---------------------------------------------------------------- 详情页用


def shows_of(tx, fish_id) -> list[dict]:
    """未作废的参赛记录，年份倒序（同年按录入时间倒序）。调用方自己先核权限与范围。"""
    rows = tx.all(
        """SELECT show_id,show_name,show_year,class_name,"placing",recorded_by FROM farm.koi_fish_shows
 WHERE organization_id=%s AND fish_id=%s AND voided_at IS NULL ORDER BY show_year DESC, recorded_at DESC""",
        (tx.org, fish_id),
    )
    permissions = tx.permissions()
    can_manage, can_void_any = MANAGE in permissions, DELETE in permissions
    return [
        {
            "show_id": r["show_id"],
            "show_name": r["show_name"],
            "show_year": r["show_year"],
            "class_name": r["class_name"],
            "placing": r["placing"],
            "can_void": can_manage and (can_void_any or str(r["recorded_by"]) == str(tx.actor)),
        }
        for r in rows
    ]


def events_of(tx, fish_id) -> list[dict]:
    """换池 / 状态流水，最新的在前；标签翻成池名 / 状态中文。调用方自己先核权限与范围。"""
    rows = tx.all(
        """SELECT kind,from_value,to_value,effective_date,recorded_at FROM farm.koi_fish_events
 WHERE organization_id=%s AND fish_id=%s ORDER BY recorded_at DESC, effective_date DESC""",
        (tx.org, fish_id),
    )
    unit_ids = {v for r in rows if r["kind"] == "MOVE" for v in (r["from_value"], r["to_value"]) if v}
    names = (
        {
            str(u["unit_id"]): u["name"]
            for u in tx.all(
                """SELECT unit_id,name FROM farm.production_units
 WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])""",
                (tx.org, sorted(unit_ids)),
            )
        }
        if unit_ids
        else {}
    )

    def label(kind, value):
        if value is None:
            return None
        if kind == "MOVE":
            return names.get(value, "（已删除的鱼池）")
        return STATUS_LABELS.get(value, value)

    return [
        {
            "kind": r["kind"],
            "from_label": label(r["kind"], r["from_value"]),
            "to_label": label(r["kind"], r["to_value"]),
            "effective_date": r["effective_date"],
            "recorded_at": r["recorded_at"],
        }
        for r in rows
    ]
