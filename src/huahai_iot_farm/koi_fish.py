"""锦鲤通道：鱼档案（我的鱼）——选项、列表、建档、详情、改资料。

- 每个接口第一步 require_koi（非锦鲤公司 409 KOI_ONLY，先于 403 / 404）；
- 看（选项 / 列表 / 详情）要“看记录”（photos.read）；建档、改资料要“管理鱼档案（锦鲤）”（koi.fish.manage），
  并且鱼（或要建档的鱼池）在本人负责范围内，不在范围一律 404；
- 一条鱼的可见范围跟着它当前所在的鱼池走（tx.scope_sql("unit")），不看鱼池是否停用；
- 已删除（deleted_at 非空，软删除）的鱼在这里一律当作不存在；
- 编号入库前去首尾空白（str.strip），去完 1–32 字；同公司未删除的鱼编号不分大小写唯一，撞了回 409 KOI_FISH_CODE_TAKEN；
- 写接口按命令编号幂等（tx.command）。
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg

from .koi_board import POND, _natural_key
from .koi_manual import require_koi
from .repository import fail

READ = "photos.read"
MANAGE = "koi.fish.manage"
DELETE = "photos.void"

VARIETIES: tuple[tuple[str, str], ...] = (
    ("KOHAKU", "紅白"),
    ("SANKE", "大正三色"),
    ("SHOWA", "昭和三色"),
    ("SHIRO_UTSURI", "白写"),
    ("SHUSUI", "秋翠"),
    ("ASAGI", "浅黄"),
    ("BEKKO", "别甲"),
    ("KOROMO", "衣"),
    ("GOSHIKI", "五色"),
    ("HIKARI_MUJI", "光无地"),
    ("HIKARI_UTSURI", "光写"),
    ("HIKARI_MOYO", "光模样"),
    ("TANCHO", "丹顶"),
    ("KINGINRIN", "金银鳞"),
    ("DOITSU", "德国鲤"),
    ("KAWARIGOI", "变种鲤"),
    ("OTHER", "其他"),
)
STATUSES: tuple[tuple[str, str], ...] = (
    ("KEEPING", "在养"),
    ("SOLD", "已出售"),
    ("CULLED", "已淘汰"),
    ("DEAD", "已死亡"),
)
SEXES: tuple[tuple[str, str], ...] = (("MALE", "雄"), ("FEMALE", "雌"))
ORIGINS: tuple[tuple[str, str], ...] = (("SELF_BRED", "自繁"), ("PURCHASED", "购入"))

VARIETY_LABELS = dict(VARIETIES)
STATUS_LABELS = dict(STATUSES)
GONE = ("SOLD", "CULLED", "DEAD")
LIST_FILTERS = {"KEEPING": ("KEEPING",), "GONE": GONE, "ALL": tuple(STATUS_LABELS)}
CODE_MAX = 32
BIRTH_YEAR_MIN = 1980
PAGE_DEFAULT = 50  # 列表每批缺省条数
PAGE_MAX = 100  # 列表每批最多条数（没有总数上限）
BUSINESS_TZ = ZoneInfo("Asia/Shanghai")
CODE_TAKEN = "这个编号已经用过了"
CODE_INDEX = "koi_fish_code_key"  # 迁移 044：(organization_id, lower(code)) WHERE deleted_at IS NULL


def _choices(pairs):
    return [{"code": code, "label": label} for code, label in pairs]


def _number(value):
    return float(value) if isinstance(value, Decimal) else value


def _visible_sql(tx, fish_alias="f", unit_alias="u"):
    """本公司未删除、且当前鱼池在本人范围内的鱼：返回 (FROM…WHERE 片段, 参数)。"""
    scope, params = tx.scope_sql("unit", unit_alias)
    return (
        f"""farm.koi_fish {fish_alias} JOIN farm.production_units {unit_alias}
 ON {unit_alias}.organization_id={fish_alias}.organization_id AND {unit_alias}.unit_id={fish_alias}.unit_id
 WHERE {fish_alias}.organization_id=%s AND {fish_alias}.deleted_at IS NULL AND ({scope})""",
        [tx.org, *params],
    )


def visible_fish(tx, fish_id, *, lock=False) -> dict:
    """按公司和本人鱼池范围取一条（未删除的）鱼；取不到 404。lock=True 时锁住这条鱼。"""
    source, params = _visible_sql(tx)
    row = tx.one(
        f"SELECT f.* FROM {source} AND f.fish_id=%s" + (" FOR UPDATE OF f" if lock else ""),
        [*params, fish_id],
    )
    if not row:
        fail("NOT_FOUND", "没有找到这条鱼", 404)
    return row


def fish_row(tx, rows) -> list[dict]:
    """把 koi_fish 库行整理成 FishRow（补池名、鱼池是否在用、照片数、视频数、最近体长、封面），保持传入顺序。

    photo_count、封面（cover）、最近体长只看照片（media_kind='PHOTO'），video_count 数有效视频。

    补充字段只按未删除的鱼取；某行取不到（例如刚被删除）就跳过，不报错。"""
    if not rows:
        return []
    extra = {
        str(r["fish_id"]): r
        for r in tx.all(
            """SELECT f.fish_id,u.name AS unit_name,(u.status='ACTIVE' AND st.status='ACTIVE') AS unit_active,
 (SELECT count(*) FILTER (WHERE p.media_kind='PHOTO') FROM farm.koi_fish_photos p
   WHERE p.organization_id=f.organization_id AND p.fish_id=f.fish_id AND p.voided_at IS NULL) AS photo_count,
 (SELECT count(*) FILTER (WHERE p.media_kind='VIDEO') FROM farm.koi_fish_photos p
   WHERE p.organization_id=f.organization_id AND p.fish_id=f.fish_id AND p.voided_at IS NULL) AS video_count,
 (SELECT p.length_cm FROM farm.koi_fish_photos p
   WHERE p.organization_id=f.organization_id AND p.fish_id=f.fish_id AND p.voided_at IS NULL
     AND p.media_kind='PHOTO' AND p.length_cm IS NOT NULL
   ORDER BY p.taken_at DESC, p.recorded_at DESC LIMIT 1) AS latest_length_cm,
 c.photo_id AS cover_photo_id,c.asset_id AS cover_asset_id,c.thumb_asset_id AS cover_thumb_asset_id,
 c.taken_at AS cover_taken_at
 FROM farm.koi_fish f
 JOIN farm.production_units u ON u.organization_id=f.organization_id AND u.unit_id=f.unit_id
 JOIN iot.stations st ON st.station_id=u.station_id
 LEFT JOIN LATERAL (SELECT p.photo_id,p.asset_id,p.thumb_asset_id,p.taken_at FROM farm.koi_fish_photos p
   WHERE p.organization_id=f.organization_id AND p.fish_id=f.fish_id AND p.voided_at IS NULL
     AND p.media_kind='PHOTO'
   ORDER BY p.taken_at DESC, p.recorded_at DESC LIMIT 1) c ON TRUE
 WHERE f.organization_id=%s AND f.fish_id=ANY(%s::uuid[]) AND f.deleted_at IS NULL""",
            (tx.org, [str(r["fish_id"]) for r in rows]),
        )
    }
    result = []
    for r in rows:
        e = extra.get(str(r["fish_id"]))
        if e is None:
            continue
        cover = None
        if e["cover_photo_id"] is not None:
            cover = {
                "photo_id": e["cover_photo_id"],
                "asset_id": e["cover_asset_id"],
                "thumb_asset_id": e["cover_thumb_asset_id"],
                "taken_at": e["cover_taken_at"],
            }
        result.append(
            {
                "fish_id": r["fish_id"],
                "code": r["code"],
                "variety": r["variety"],
                "variety_label": VARIETY_LABELS.get(r["variety"], r["variety"]),
                "birth_year": r["birth_year"],
                "sex": r["sex"],
                "unit_id": r["unit_id"],
                "unit_name": e["unit_name"],
                "unit_active": bool(e["unit_active"]),
                "status": r["status"],
                "status_label": STATUS_LABELS[r["status"]],
                "status_date": r["status_date"],
                "photo_count": int(e["photo_count"]),
                "video_count": int(e["video_count"]),
                "latest_length_cm": _number(e["latest_length_cm"]),
                "cover": cover,
            }
        )
    return result


# ---------------------------------------------------------------- 校验


def _code(value: str) -> str:
    code = (value or "").strip()
    if not 1 <= len(code) <= CODE_MAX:
        fail("VALIDATION_FAILED", f"编号去掉首尾空格后须为 1–{CODE_MAX} 个字", 422)
    return code


def _variety(value: str) -> str:
    if value not in VARIETY_LABELS:
        fail("VALIDATION_FAILED", "不认识这个品种，请从列表里选", 422)
    return value


def _birth_year(value):
    if value is None:
        return None
    this_year = datetime.now(BUSINESS_TZ).year
    if not BIRTH_YEAR_MIN <= value <= this_year:
        fail("VALIDATION_FAILED", f"出生年份须在 {BIRTH_YEAR_MIN}–{this_year} 之间", 422)
    return value


def _text(value):
    """可选文字：去首尾空白，空串当作没填。长度由请求体模型限定。"""
    if value is None:
        return None
    value = value.strip()
    return value or None


def _pond(tx, unit_id):
    """建档 / 换池的目标鱼池：须在本人范围内（否则 404），且是在用的塘（否则 422）。"""
    unit = tx.resource("unit", unit_id)
    station = tx.one("SELECT status FROM iot.stations WHERE station_id=%s", (unit["station_id"],))
    if (
        unit["unit_type"] != POND
        or unit["status"] != "ACTIVE"
        or not station
        or station["status"] != "ACTIVE"
    ):
        fail("VALIDATION_FAILED", "请选择一个在用的鱼池", 422)
    return unit


def _write_unique(tx, sql, params):
    """写入时撞上编号唯一索引 → 409 KOI_FISH_CODE_TAKEN（用保存点，不让整个事务失效）。

    只认编号那个部分唯一索引；其它唯一约束照常抛出。"""
    try:
        with tx.connection.transaction():
            return tx.one(sql, params)
    except psycopg.errors.UniqueViolation as e:
        if e.diag.constraint_name != CODE_INDEX:
            raise
        fail("KOI_FISH_CODE_TAKEN", CODE_TAKEN, 409)


# ---------------------------------------------------------------- 接口


def options(tx) -> dict:
    """建档 / 改资料 / 筛选用的选项：品种、性别、来源、状态，以及我看得到的在用鱼池。"""
    require_koi(tx)
    tx.require(READ)
    scope, params = tx.scope_sql("unit", "u")
    ponds = tx.all(
        f"""SELECT u.unit_id,u.name FROM farm.production_units u JOIN iot.stations st ON st.station_id=u.station_id
 WHERE u.organization_id=%s AND u.unit_type=%s AND u.status='ACTIVE' AND st.status='ACTIVE' AND ({scope})""",
        [tx.org, POND, *params],
    )
    ponds.sort(key=lambda u: (_natural_key(u["name"]), u["name"] or "", str(u["unit_id"])))
    return {
        "varieties": _choices(VARIETIES),
        "sexes": _choices(SEXES),
        "origins": _choices(ORIGINS),
        "statuses": _choices(STATUSES),
        "pools": [{"unit_id": u["unit_id"], "name": u["name"]} for u in ponds],
        "can_manage": MANAGE in tx.permissions(),
    }


def _uuid_or_none(value):
    if value is None or value == "":
        return None
    try:
        return UUID(str(value))
    except ValueError:
        fail("VALIDATION_FAILED", "鱼池编号格式不对", 422)


def _page_int(value, name, default, low, high):
    """分批参数：缺省用 default；不是整数或超出 [low, high]（high=None 不设上限）→ 422。"""
    if value is None or value == "":
        return default
    text = str(value).strip()
    number = int(text) if re.fullmatch(r"-?[0-9]{1,9}", text) else None
    if number is None or number < low or (high is not None and number > high):
        rule = f"{low}–{high} 的整数" if high is not None else f"不小于 {low} 的整数"
        fail("VALIDATION_FAILED", f"{name} 须为{rule}", 422)
    return number


# 除了按编号排，还能按这三样排；没有的一律排在最后，同值再按编号
_SORT_KEYS = {
    "photo": """(SELECT max(p.taken_at) FROM farm.koi_fish_photos p WHERE p.organization_id=f.organization_id
 AND p.fish_id=f.fish_id AND p.voided_at IS NULL)""",
    "length": """(SELECT p.length_cm FROM farm.koi_fish_photos p WHERE p.organization_id=f.organization_id
 AND p.fish_id=f.fish_id AND p.voided_at IS NULL AND p.media_kind='PHOTO' AND p.length_cm IS NOT NULL
 ORDER BY p.taken_at DESC,p.recorded_at DESC LIMIT 1)""",
    "birth_year": "f.birth_year",
}


def listing(tx, *, status="KEEPING", unit_id=None, variety=None, q=None, offset=None, limit=None, sort=None) -> dict:
    """我看得到的鱼：按状态、鱼池、品种、编号关键字筛选，编号自然排序后分批返回。
    sort 不给按编号；photo 最近拍照、length 最近体长、birth_year 出生年份，前面加 - 是从大到小。"""
    require_koi(tx)
    tx.require(READ)
    status = status or "KEEPING"
    if status not in LIST_FILTERS:
        fail("VALIDATION_FAILED", "status 只能是 KEEPING、GONE 或 ALL", 422)
    unit_id = _uuid_or_none(unit_id)
    variety = _variety(variety) if variety not in (None, "") else None
    q = (q or "").strip() or None
    offset = _page_int(offset, "offset", 0, 0, None)
    limit = _page_int(limit, "limit", PAGE_DEFAULT, 1, PAGE_MAX)
    name, descending = (sort or "").removeprefix("-"), (sort or "").startswith("-")
    if sort and name not in _SORT_KEYS:
        fail("VALIDATION_FAILED", "排序方式无效", 422)
    source, params = _visible_sql(tx)
    candidates = tx.all(
        f"""SELECT f.*{f",{_SORT_KEYS[name]} AS sort_value" if sort else ""} FROM {source} AND f.status=ANY(%s::text[])
 AND (%s::uuid IS NULL OR f.unit_id=%s::uuid) AND (%s::text IS NULL OR f.variety=%s::text)
 AND (%s::text IS NULL OR strpos(lower(f.code),lower(%s::text))>0)""",
        [*params, list(LIST_FILTERS[status]), unit_id, unit_id, variety, variety, q, q],
    )
    # 自然排序在 Python 里做（复用 koi_board），所以先取全部候选再切片
    candidates.sort(key=lambda r: (_natural_key(r["code"].casefold()), r["code"], str(r["fish_id"])))
    if sort:
        valued = [r for r in candidates if r["sort_value"] is not None]
        valued.sort(key=lambda r: r["sort_value"], reverse=descending)
        candidates = valued + [r for r in candidates if r["sort_value"] is None]
    page = candidates[offset : offset + limit]
    end = offset + len(page)
    counts = tx.one(
        f"SELECT count(*) FILTER (WHERE f.status='KEEPING') AS keeping,count(*) AS total FROM {source}",
        params,
    )
    return {
        "items": fish_row(tx, page),
        "total": len(candidates),
        "next_offset": end if end < len(candidates) else None,
        "counts": {"keeping": int(counts["keeping"]), "total": int(counts["total"])},
        "can_manage": MANAGE in tx.permissions(),
    }


def create(tx, body) -> dict:
    """建一条鱼档案（在养）。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        # 鱼池检查放在命令里：同一命令编号重放时（哪怕鱼池后来停用 / 移出范围）总能拿回原回执
        _pond(tx, body.unit_id)
        row = _write_unique(
            tx,
            """INSERT INTO farm.koi_fish(organization_id,code,variety,birth_year,sex,origin,breeder,note,unit_id,created_by)
 VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING fish_id,version""",
            (
                tx.org,
                _code(body.code),
                _variety(body.variety),
                _birth_year(body.birth_year),
                body.sex,
                body.origin,
                _text(body.breeder),
                _text(body.note),
                body.unit_id,
                tx.actor,
            ),
        )
        return {"fish_id": row["fish_id"], "version": row["version"]}

    return tx.command("koi-fish-create", body, apply)


def detail(tx, fish_id) -> dict:
    """一条鱼的档案页：资料、照片与视频（成长记录）、有效视频数、参赛记录、换池 / 状态流水，
    以及品相评分：评分服务是否可用（scoring）、
    每张照片最新一条评分（photos[i].score，视频恒为 null）、分数走势（score_trend）。"""
    require_koi(tx)
    tx.require(READ)
    from .koi_fish_photos import photos_of
    from .koi_fish_records import events_of, shows_of
    from .koi_scores import for_fish, service_state

    row = visible_fish(tx, fish_id)
    rows = fish_row(tx, [row])
    if not rows:  # 两条语句之间被并发删除
        fail("NOT_FOUND", "没有找到这条鱼", 404)
    fish = rows[0]
    fish.update(
        {"origin": row["origin"], "breeder": row["breeder"], "note": row["note"], "version": row["version"]}
    )
    permissions = tx.permissions()
    photos = photos_of(tx, fish_id)
    scores, trend = for_fish(tx, fish_id, photos)
    for photo in photos:
        photo["score"] = scores.get(str(photo["photo_id"]))
    service = service_state(tx)
    return {
        "fish": fish,
        "photos": photos,
        "scoring": {
            "available": bool(service and service.get("ready") is True),
            "model_version": service.get("model_version") if service else None,
        },
        "score_trend": trend,
        "video_count": fish["video_count"],
        "shows": shows_of(tx, fish_id),
        "events": events_of(tx, fish_id),
        "can_manage": MANAGE in permissions,
        # 删除接口要同时有“管理鱼档案”和“撤销照片”（koi_fish_records.delete_fish），这里口径一致
        "can_delete": MANAGE in permissions and DELETE in permissions,
    }


def update_profile(tx, fish_id, body) -> dict:
    """整体替换一条鱼的资料（编号、品种、出生年份、性别、来源、繁殖场、备注），版本号加一。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        # 鱼的范围 / 是否删除放在命令里查：同一命令编号重放（哪怕鱼后来换池 / 删除）总能拿回原回执
        current = visible_fish(tx, fish_id, lock=True)
        if current["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "这条鱼的资料刚被改过，已为你刷新，请核对后再改", 409)
        row = _write_unique(
            tx,
            """UPDATE farm.koi_fish SET code=%s,variety=%s,birth_year=%s,sex=%s,origin=%s,breeder=%s,note=%s,
 version=version+1 WHERE organization_id=%s AND fish_id=%s RETURNING fish_id,version""",
            (
                _code(body.code),
                _variety(body.variety),
                _birth_year(body.birth_year),
                body.sex,
                body.origin,
                _text(body.breeder),
                _text(body.note),
                tx.org,
                fish_id,
            ),
        )
        return {"fish_id": row["fish_id"], "version": row["version"]}

    return tx.command(f"koi-fish-profile:{fish_id}", body, apply)
