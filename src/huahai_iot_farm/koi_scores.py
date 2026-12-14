"""锦鲤通道：照片品相评分——发起评分、读结果、鱼详情里的分数（计划约定 A、E）。

- 每个接口第一步 require_koi（非锦鲤公司 409 KOI_ONLY，先于 403 / 404）；
  发起评分要“管理鱼档案（锦鲤）”（koi.fish.manage），看结果要“看记录”（photos.read）；
  照片须未作废、所在的鱼未删除且在本人范围（visible_fish），否则 404；
- 发起评分的检查和插入都在 tx.command 的 apply 里（照片行加锁）：业务报错（404 / 422 / 503 / 409）时
  整个事务回滚、不留回执，同一命令编号再发会重新检查；成功时回执存 ScoreView；
- 只插 QUEUED 行；鱼、品种取照片所属的鱼，体长取照片此刻的体长；模型版本取评分进程报到的版本；
- 同照片、同模型、同体长已有非 FAILED 记录时直接返回那条，不新建（失败的可以重评）；
- 分数按建任务时的体长算：照片体长之后改了（含清空），旧分数标 length_stale，按新体长可再评；
- 照片的“当前 / 最新”评分先取和照片现在体长、现在模型相符的非 FAILED 记录（体长改回去时就是去重返回的那条），
  没有再按发起时间取最新；
- 只给品相分（0–99）和档位，不给任何得奖概率；原始分（raw_score）不出接口。
"""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from .koi_fish import BUSINESS_TZ, MANAGE, READ, VARIETY_LABELS, _number, visible_fish
from .koi_fish_photos import VIDEO, _photo
from .koi_manual import require_koi
from .repository import FarmError, fail

QUEUE_LIMIT = 5  # 每个公司同时排队（QUEUED + RUNNING）最多 5 张

# 约定 A：评分器拒评的原因码和给用户看的文字（后端唯一来源）
REASON_TEXT: dict[str, str] = {
    "NO_FISH": "照片里没有找到鱼",
    "TOUCHES_BORDER": "鱼没有拍完整，碰到了照片边缘",
    "AREA_SMALL": "鱼在画面里太小，请靠近一些",
    "AREA_LARGE": "鱼在画面里太大，请离远一些",
    "FRAGMENTS": "背景太乱，没法把鱼分出来",
    "NOT_ELONGATED": "看起来不是正上方俯拍",
    "HEAD_UNCERTAIN": "看不出鱼头方向",
    "UNREADABLE": "这张照片打不开，请重新拍一张",
    "REFERENCE_TOO_FEW": "这个尺寸的参照鱼太少，暂不支持评分",
    "VARIETY_UNSUPPORTED": "这个品种暂不支持评分",
}
REASON_FALLBACK = "这张照片暂时没法评分，请换一张再试"  # 评分器给了表外的码（正常不会出现）
FAILURE_TEXT = "评分没有完成，请稍后重试"  # 所有失败码（TIMEOUT / INTERRUPTED / ...）对用户统一这句

BAND_LABEL: dict[str, str] = {"TOP10": "前 10%", "TOP25": "前 25%", "TOP50": "前 50%", "REST": "后 50%"}


def band_of(score: int) -> str:
    """档位：≥90 TOP10，≥75 TOP25，≥50 TOP50，其余 REST。"""
    if score >= 90:
        return "TOP10"
    if score >= 75:
        return "TOP25"
    if score >= 50:
        return "TOP50"
    return "REST"


def service_state(tx) -> dict | None:
    """评分进程报到情况：没报到过 None，否则 {model_version, supported, ready}（ready = 120 秒内有心跳）。"""
    return tx.one("SELECT farm.koi_score_service() AS s")["s"]


def _available(service) -> bool:
    return bool(service and service.get("ready") is True)


def _current_model(row, service) -> bool:
    """评分时的模型是不是评分服务现在的模型；服务没报到过时按是。"""
    return service is None or row["model_version"] == service.get("model_version")


def _stale(row, photo_length) -> bool:
    """照片现在的体长和评分时的不同（含被清空）。"""
    return photo_length is None or Decimal(photo_length) != Decimal(row["length_cm"])


def _view(row, photo_length, service) -> dict:
    """ScoreView（约定 E）。"""
    return {
        "score_id": row["score_id"],
        "photo_id": row["photo_id"],
        "state": row["state"],
        "score": row["score"],
        "band": row["band"],
        "band_label": BAND_LABEL.get(row["band"]) if row["band"] else None,
        "reference_count": row["reference_count"],
        "length_cm": _number(row["length_cm"]),
        "length_stale": _stale(row, photo_length),
        "model_version": row["model_version"],
        "current_model": _current_model(row, service),
        "reject_reasons": [
            {"code": code, "text": REASON_TEXT.get(code, REASON_FALLBACK)}
            for code in row["reject_reasons"] or []
        ],
        "failure_text": FAILURE_TEXT if row["state"] == "FAILED" else None,
        "requested_at": row["requested_at"],
        "finished_at": row["finished_at"],
    }


def _summary(row, photo_length, service) -> dict:
    """鱼详情照片项里的 score：最新一条记录的摘要。"""
    return {
        "score_id": row["score_id"],
        "state": row["state"],
        "score": row["score"],
        "band": row["band"],
        "band_label": BAND_LABEL.get(row["band"]) if row["band"] else None,
        "current_model": _current_model(row, service),
        "length_stale": _stale(row, photo_length),
    }


def _active_photo(tx, photo_id, *, lock=False):
    """未作废、鱼可见的照片（视频也取，调用方自己分）；取不到 404。"""
    photo = _photo(tx, photo_id, lock=lock)
    if photo["voided_at"] is not None:
        fail("NOT_FOUND", "没有找到这张照片", 404)
    return photo


# 照片“当前”那条评分的排序：先取和照片现在体长、评分服务现在模型都相符的非 FAILED 记录
# （发起评分去重时返回的就是它，可能比别的记录旧），再按发起时间取最新。服务没报到过时不比模型。
_CURRENT_FIRST = """(s.state<>'FAILED' AND s.length_cm IS NOT DISTINCT FROM {length}
 AND s.model_version=coalesce(%s, s.model_version)) DESC, s.requested_at DESC, s.score_id DESC"""


def _model_of(service):
    return service.get("model_version") if service else None


def _latest(tx, photo_id, length, service):
    order = _CURRENT_FIRST.format(length="%s::numeric")
    return tx.one(
        f"""SELECT s.* FROM farm.koi_photo_scores s WHERE s.organization_id=%s AND s.photo_id=%s
 ORDER BY {order} LIMIT 1""",
        (tx.org, photo_id, length, _model_of(service)),
    )


# ---------------------------------------------------------------- 发起评分


def request(tx, photo_id, body, ai_gate=None) -> dict:
    """给一张照片发起品相评分，返回 ScoreView（201）。检查顺序按约定 E 的表。

    ai_gate：AI 会员预查（被拒 402）；不给或收费服务连不上时放行。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        photo = _active_photo(tx, photo_id, lock=True)
        if photo["media_kind"] == VIDEO:
            fail("VALIDATION_FAILED", "视频不能评分", 422)
        service = service_state(tx)
        if not _available(service):
            fail("KOI_SCORING_UNAVAILABLE", "评分服务暂不可用，请稍后再试", 503)
        fish = visible_fish(tx, photo["fish_id"])
        ranges = (service.get("supported") or {}).get(fish["variety"])
        if not ranges:
            fail("KOI_SCORE_VARIETY_UNSUPPORTED", "这个品种暂不支持评分", 409)
        length = photo["length_cm"]
        if length is None:
            fail("KOI_SCORE_LENGTH_REQUIRED", "请先给这张照片补填体长", 409)
        if not any(Decimal(str(low)) <= length <= Decimal(str(high)) for low, high in ranges):
            fail("KOI_SCORE_SIZE_UNSUPPORTED", "这个尺寸的参照鱼太少，暂不支持评分", 409)
        model = service["model_version"]
        existing = tx.one(
            """SELECT * FROM farm.koi_photo_scores
 WHERE organization_id=%s AND photo_id=%s AND model_version=%s AND length_cm=%s AND state<>'FAILED'""",
            (tx.org, photo_id, model, length),
        )
        if existing:
            return _view(existing, length, service)
        queued = tx.one(
            """SELECT count(*) AS n FROM farm.koi_photo_scores
 WHERE organization_id=%s AND state IN ('QUEUED','RUNNING')""",
            (tx.org,),
        )
        if queued["n"] >= QUEUE_LIMIT:
            fail("KOI_SCORE_QUEUE_FULL", "评分排队中的照片太多，请稍后再试", 409)
        # 校验都过了、真要排一条新评分之前问 AI 会员（已有结果直接回，不算新用量）
        if ai_gate is not None:
            ai_gate.require("KOI_SCORING", str(tx.org), [str(fish["unit_id"])] if fish["unit_id"] else [])
        # 鱼和品种取照片所属的鱼、体长取照片此刻的值：不接受请求里带来的任何这几项；
        # 状态不写，取默认 QUEUED（运行账号只有这几列的 INSERT 权限）
        row = tx.one(
            """INSERT INTO farm.koi_photo_scores
 (organization_id,photo_id,fish_id,model_version,variety,length_cm,requested_by)
 VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (tx.org, photo_id, photo["fish_id"], model, fish["variety"], length, tx.actor),
        )
        return _view(row, length, service)

    return tx.command(f"koi-photo-score:{photo_id}", body, apply)


# ---------------------------------------------------------------- 读结果


def current(tx, photo_id) -> dict:
    """一张照片的评分页：照片信息、评分服务是否可用、能否发起、最新一条评分（没有为 null）。"""
    require_koi(tx)
    tx.require(READ)
    photo = _active_photo(tx, photo_id)
    fish = visible_fish(tx, photo["fish_id"])
    service = service_state(tx)
    row = None if photo["media_kind"] == VIDEO else _latest(tx, photo_id, photo["length_cm"], service)
    return {
        "photo_id": photo["photo_id"],
        "fish_id": photo["fish_id"],
        "asset_id": photo["asset_id"],
        "thumb_asset_id": photo["thumb_asset_id"],
        "taken_at": photo["taken_at"],
        "variety_label": VARIETY_LABELS.get(fish["variety"], fish["variety"]),
        "length_cm": _number(photo["length_cm"]),
        "available": _available(service),
        "can_manage": MANAGE in tx.permissions(),
        "score": _view(row, photo["length_cm"], service) if row else None,
    }


# ---------------------------------------------------------------- 鱼详情


def _day(tx, station_id, taken_at, days):
    """拍摄时间在照片所在鱼池的基地业务时区的日期（同 koi_fish_photos._taken_while_keeping 的取法）。

    基地没配业务时区时按默认业务时区（Asia/Shanghai），不让整个鱼详情报错。"""
    key = (station_id, taken_at)
    if key not in days:
        try:
            days[key] = tx.station_day(station_id, taken_at)
        except FarmError:
            days[key] = taken_at.astimezone(BUSINESS_TZ).date()
    return days[key]


def for_fish(tx, fish_id, photos: list[dict]) -> tuple[dict, list[dict]]:
    """鱼详情用：返回（{photo_id: 照片项的 score}，score_trend）。调用方已核权限与范围。

    photos 是 photos_of 的结果（未作废）；只看其中的照片（视频恒为 null，不进走势）。
    “最新”先取和照片现在体长、现在模型相符的非 FAILED 记录，再按发起时间（同 _latest）。
    走势：每张照片最新一条 SUCCEEDED；按（模型版本，日期）分组，平均分四舍五入，
    档位按平均分重算，日期升序。"""
    photo_ids = [str(p["photo_id"]) for p in photos if p["media_kind"] != VIDEO]
    if not photo_ids:
        return {}, []
    service = service_state(tx)
    base = """SELECT DISTINCT ON (s.photo_id) s.*,p.length_cm AS photo_length,p.taken_at,u.station_id
 FROM farm.koi_photo_scores s
 JOIN farm.koi_fish_photos p ON p.organization_id=s.organization_id AND p.photo_id=s.photo_id
 JOIN farm.production_units u ON u.organization_id=p.organization_id AND u.unit_id=p.unit_id
 WHERE s.organization_id=%s AND p.fish_id=%s AND s.photo_id=ANY(%s::uuid[]) {extra}
 ORDER BY s.photo_id, {order}"""
    base = base.replace("{order}", _CURRENT_FIRST.format(length="p.length_cm"))
    params = (tx.org, fish_id, photo_ids, _model_of(service))
    latest = tx.all(base.format(extra=""), params)
    scores = {str(r["photo_id"]): _summary(r, r["photo_length"], service) for r in latest}

    groups = defaultdict(list)
    days = {}
    for r in tx.all(base.format(extra="AND s.state='SUCCEEDED'"), params):
        groups[(r["model_version"], _day(tx, r["station_id"], r["taken_at"], days))].append(r["score"])
    trend = []
    for (model, day), values in groups.items():
        score = int((Decimal(sum(values)) / len(values)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        band = band_of(score)
        trend.append(
            {
                "date": day.isoformat(),
                "score": score,
                "band": band,
                "band_label": BAND_LABEL[band],
                "photo_count": len(values),
                "model_version": model,
                "current_model": service is None or model == service.get("model_version"),
            }
        )
    trend.sort(key=lambda item: (item["date"], item["model_version"]))
    return scores, trend
