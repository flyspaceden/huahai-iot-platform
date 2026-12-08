"""锦鲤月度报告：鱼群部分——在养加减式、进出明细、换池、生长、品相、照片参赛、附表（计划约定 B）。

- read(tx, start, end)：只读 SQL 取原始行，不调 tx.require、不经过 koi_fish 的函数
  （例行任务的系统账号没有 photos.read / koi.fish.manage）；公司边界靠行级安全；
- build(rows, start, end, opening)：纯函数，按录入时间记账：
  流水看 recorded_at、建档看 created_at、删档看 deleted_at，不看 effective_date；
  某时刻 T 在养 = created_at < T、T 前没删档、T 前最后一条 STATUS 流水的 to_value 为 KEEPING
  （没有流水即在养）；opening + created − sold − culled − dead + restored − deleted
  必须等于独立数出的 closing，否则抛 LedgerMismatch；
- 已删档（月底前）的鱼只进加减式，不进生长、品相、照片、参赛、附表；
- 日期一律北京时间。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .koi_board import _natural_key
from .koi_fish import VARIETY_LABELS
from .koi_scores import _current_model, _stale, service_state

TZ = ZoneInfo("Asia/Shanghai")
KEEPING = "KEEPING"
GONE_KINDS = ("SOLD", "CULLED", "DEAD")
BANDS = ("TOP10", "TOP25", "TOP50", "REST")
TOP_N = 5
SPLIT_BELOW = 10  # 可比的鱼少于这么多条时，最快 / 最慢按前后两半分，不重叠


class LedgerMismatch(Exception):
    """月初 + 本月增减 ≠ 月底在养数。"""


# ---------------------------------------------------------------- 取数

def read(tx, start: datetime, end: datetime) -> dict:
    """只读取数（行级安全已限定本公司）。"""
    org = tx.org
    fish = tx.all(
        """SELECT fish_id, code, variety, sex, birth_year, unit_id, created_at, deleted_at
 FROM farm.koi_fish WHERE organization_id=%s AND created_at < %s""",
        (org, end),
    )
    events = tx.all(
        """SELECT event_id, fish_id, kind, from_value, to_value, effective_date, recorded_at
 FROM farm.koi_fish_events WHERE organization_id=%s AND recorded_at < %s
 ORDER BY recorded_at, event_id""",
        (org, end),
    )
    photos = tx.all(
        """SELECT photo_id, fish_id, media_kind, taken_at, length_cm
 FROM farm.koi_fish_photos WHERE organization_id=%s AND voided_at IS NULL""",
        (org,),
    )
    scores = tx.all(
        """SELECT score_id, photo_id, fish_id, model_version, length_cm, score, band, finished_at
 FROM farm.koi_photo_scores WHERE organization_id=%s AND state='SUCCEEDED'""",
        (org,),
    )
    shows = tx.all(
        """SELECT show_id, fish_id, show_name, show_year, class_name, "placing", recorded_at, voided_at
 FROM farm.koi_fish_shows WHERE organization_id=%s AND recorded_at < %s""",
        (org, end),
    )
    ponds = tx.all("SELECT unit_id, name FROM farm.production_units WHERE organization_id=%s", (org,))
    # 评分服务现在的模型（与小程序“当前模型”同一口径；服务没报到过为 None，此时都算当前）
    service = service_state(tx)
    return {
        "service": service,
        "fish": fish,
        "events": events,
        "photos": photos,
        "scores": scores,
        "shows": shows,
        "ponds": {str(p["unit_id"]): p["name"] for p in ponds},
    }


# ---------------------------------------------------------------- 小工具

def _day(value: datetime) -> date:
    return value.astimezone(TZ).date()


def _length(value) -> float | None:
    return None if value is None else float(round(Decimal(value), 1))


def _within(value, start, end) -> bool:
    return value is not None and start <= value < end


class _Fish:
    """一条鱼的时间线（流水已按 recorded_at 排好）。"""

    def __init__(self, row, events, ponds):
        self.row = row
        self.id = str(row["fish_id"])
        self.code = row["code"]
        self.variety = VARIETY_LABELS.get(row["variety"], row["variety"])
        self.status_events = [e for e in events if e["kind"] == "STATUS"]
        self.moves = [e for e in events if e["kind"] == "MOVE"]
        self.ponds = ponds

    def status_at(self, t) -> str:
        last = KEEPING
        for e in self.status_events:
            if e["recorded_at"] >= t:
                break
            last = e["to_value"]
        return last

    def alive_at(self, t) -> bool:
        """t 时刻已建档且未删档。"""
        deleted = self.row["deleted_at"]
        return self.row["created_at"] < t and (deleted is None or deleted >= t)

    def keeping_at(self, t) -> bool:
        return self.alive_at(t) and self.status_at(t) == KEEPING

    def pond_at(self, t) -> str | None:
        unit = str(self.moves[0]["from_value"]) if self.moves else str(self.row["unit_id"])
        for e in self.moves:
            if e["recorded_at"] >= t:
                break
            unit = str(e["to_value"])
        return self.ponds.get(unit)

    def base(self, t) -> dict:
        return {"code": self.code, "variety": self.variety, "pond": self.pond_at(t)}


def _change(f, kind, at, effective, month_days):
    item = {"kind": kind, **f.base(at), "recorded_on": _day(at).isoformat(),
            "effective_on": None, "backfilled": False}
    if effective is not None:
        item["effective_on"] = effective.isoformat()
        item["backfilled"] = not (month_days[0] <= effective < month_days[1])
    return at, item


# ---------------------------------------------------------------- 加减式

def _stock(fishes, start, end, opening):
    month_days = (_day(start), _day(end))
    counts = dict.fromkeys(("created", *(k.lower() for k in GONE_KINDS), "restored", "deleted"), 0)
    changes, moves, gone = [], [], set()
    for f in fishes:
        created = f.row["created_at"]
        if _within(created, start, end):
            counts["created"] += 1
            changes.append(_change(f, "CREATED", created, None, month_days))
        previous = KEEPING
        for e in f.status_events:
            to = e["to_value"]
            if _within(e["recorded_at"], start, end):
                if previous == KEEPING and to in GONE_KINDS:
                    counts[to.lower()] += 1
                    gone.add(f.id)
                    changes.append(_change(f, to, e["recorded_at"], e["effective_date"], month_days))
                elif previous != KEEPING and to == KEEPING:
                    counts["restored"] += 1
                    changes.append(_change(f, "RESTORED", e["recorded_at"], None, month_days))
            previous = to
        deleted = f.row["deleted_at"]
        if _within(deleted, start, end) and f.keeping_at(deleted):
            counts["deleted"] += 1
            changes.append(_change(f, "DELETED", deleted, None, month_days))
        for e in f.moves:
            if _within(e["recorded_at"], start, end):
                eff = e["effective_date"]
                moves.append((e["recorded_at"], {
                    "code": f.code, "variety": f.variety,
                    "from": f.ponds.get(str(e["from_value"])), "to": f.ponds.get(str(e["to_value"])),
                    "recorded_on": _day(e["recorded_at"]).isoformat(), "effective_on": eff.isoformat(),
                    "backfilled": not (month_days[0] <= eff < month_days[1]),
                }))
    if opening is None:
        opening = sum(1 for f in fishes if f.keeping_at(start))
    closing = sum(1 for f in fishes if f.keeping_at(end))
    expected = (opening + counts["created"] - counts["sold"] - counts["culled"] - counts["dead"]
                + counts["restored"] - counts["deleted"])
    if expected != closing:
        raise LedgerMismatch(f"在养加减式对不上：按增减算 {expected}，月底实数 {closing}")
    order = lambda pair: (pair[0], _natural_key(pair[1]["code"]), pair[1]["code"])  # noqa: E731
    return {
        "opening": opening, **counts, "closing": closing,
        "changes": [item for _, item in sorted(changes, key=order)],
        "moves": [item for _, item in sorted(moves, key=order)],
    }, gone


# ---------------------------------------------------------------- 生长、品相

def _growth(fishes, photos_by_fish, start, end):
    rows = []
    for f in fishes:
        sized = [p for p in photos_by_fish.get(f.id, [])
                 if p["media_kind"] == "PHOTO" and p["length_cm"] is not None]
        before = [p for p in sized if p["taken_at"] < start]
        after = [p for p in sized if start <= p["taken_at"] < end]
        if not before or not after:
            continue
        b = Decimal(max(before, key=lambda p: p["taken_at"])["length_cm"])
        a = Decimal(max(after, key=lambda p: p["taken_at"])["length_cm"])
        rows.append((f.id, {**f.base(end), "before": _length(b), "after": _length(a),
                            "delta": _length(a - b)}))
    growth = {fid: r["delta"] for fid, r in rows}
    rows = [r for _, r in rows]
    by_variety: dict[str, list[float]] = {}
    for r in rows:
        by_variety.setdefault(r["variety"], []).append(r["delta"])
    ranked = sorted(rows, key=lambda r: (-r["delta"], _natural_key(r["code"])))
    if len(rows) < SPLIT_BELOW:
        # 鱼少时最快取前 ceil(n/2) 条、最慢取后 floor(n/2) 条，同一条鱼不会两边都出现
        half = (len(rows) + 1) // 2
        fastest = ranked[:half]
        slowest = sorted(ranked[half:], key=lambda r: (r["delta"], _natural_key(r["code"])))
    else:
        fastest = ranked[:TOP_N]
        slowest = sorted(rows, key=lambda r: (r["delta"], _natural_key(r["code"])))[:TOP_N]
    return {
        "comparable": len(rows),
        "mean": round(sum(r["delta"] for r in rows) / len(rows), 2) if rows else None,
        "by_variety": [
            {"variety": v, "count": len(ds), "mean": round(sum(ds) / len(ds), 2)}
            for v, ds in sorted(by_variety.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ],
        "fastest": fastest,
        "slowest": slowest,
    }, growth


def _scores(fishes, photos, scores, start, end, service=None):
    """只认成功的、当前模型的、体长没改过的评分（设计稿 §7.6，与小程序显示口径一致）。"""
    by_photo = {str(p["photo_id"]): p for p in photos if p["media_kind"] == "PHOTO"}
    valid: dict[str, list[tuple]] = {}
    for s in scores:
        p = by_photo.get(str(s["photo_id"]))
        if p is None or _stale(s, p["length_cm"]) or not _current_model(s, service):
            continue
        valid.setdefault(str(p["fish_id"]), []).append((p["taken_at"], s["finished_at"] or p["taken_at"], s))
    latest, rows = {}, []
    bands = dict.fromkeys(BANDS, 0)
    for f in fishes:
        mine = valid.get(f.id, [])
        now = [x for x in mine if start <= x[0] < end]
        if not now:
            continue
        cur = max(now, key=lambda x: x[:2])[2]
        latest[f.id] = cur
        bands[cur["band"]] = bands.get(cur["band"], 0) + 1
        old = [x for x in mine if x[0] < start]
        if old:
            prev = max(old, key=lambda x: x[:2])[2]
            if prev["model_version"] == cur["model_version"]:
                rows.append({**f.base(end), "before": prev["score"], "after": cur["score"],
                             "delta": cur["score"] - prev["score"]})
    return {
        "scored": len(latest),
        "bands": bands,
        "improved": sorted((r for r in rows if r["delta"] > 0),
                           key=lambda r: (-r["delta"], _natural_key(r["code"])))[:TOP_N],
        "declined": sorted((r for r in rows if r["delta"] < 0),
                           key=lambda r: (r["delta"], _natural_key(r["code"])))[:TOP_N],
    }, latest


# ---------------------------------------------------------------- 组装

def build(rows: dict, start: datetime, end: datetime, opening: int | None) -> dict:
    """返回约定 B 的 stock / growth / scores / media / appendix。"""
    ponds = {str(k): v for k, v in rows["ponds"].items()}
    events_by_fish: dict[str, list] = {}
    for e in sorted(rows["events"], key=lambda e: e["recorded_at"]):
        events_by_fish.setdefault(str(e["fish_id"]), []).append(e)
    everyone = [_Fish(r, events_by_fish.get(str(r["fish_id"]), []), ponds)
                for r in rows["fish"] if r["created_at"] < end]
    stock, gone = _stock(everyone, start, end, opening)

    # 月底仍未删档的鱼才进生长、品相、照片、参赛、附表
    fishes = [f for f in everyone if f.alive_at(end)]
    ids = {f.id for f in fishes}
    photos = [p for p in rows["photos"] if str(p["fish_id"]) in ids]
    photos_by_fish: dict[str, list] = {}
    for p in photos:
        photos_by_fish.setdefault(str(p["fish_id"]), []).append(p)
    growth, growth_of = _growth(fishes, photos_by_fish, start, end)
    scores, score_of = _scores(fishes, photos, rows["scores"], start, end, rows.get("service"))

    month_photos = [p for p in photos if p["media_kind"] == "PHOTO" and start <= p["taken_at"] < end]
    by_id = {f.id: f for f in fishes}
    shows = sorted(
        (s for s in rows["shows"]
         if str(s["fish_id"]) in ids and s.get("voided_at") is None and start <= s["recorded_at"] < end),
        key=lambda s: (s["recorded_at"], str(s.get("show_id", ""))),
    )
    media = {
        "photos": len(month_photos),
        "fish_with_photos": len({str(p["fish_id"]) for p in month_photos}),
        "videos": sum(1 for p in photos if p["media_kind"] == "VIDEO" and start <= p["taken_at"] < end),
        "shows": [{"code": by_id[str(s["fish_id"])].code, "show_name": s["show_name"],
                   "show_year": s["show_year"], "class_name": s["class_name"], "placing": s["placing"]}
                  for s in shows],
    }

    appendix = []
    for f in fishes:
        if not (f.keeping_at(end) or f.id in gone):
            continue
        # 体长 = 本月最后一次量的；本月没量过为 None（附表写“—”）
        sized = [p for p in photos_by_fish.get(f.id, [])
                 if p["media_kind"] == "PHOTO" and p["length_cm"] is not None
                 and start <= p["taken_at"] < end]
        cur = score_of.get(f.id)
        appendix.append({
            "code": f.code, "variety": f.variety, "sex": f.row["sex"], "birth_year": f.row["birth_year"],
            "pond": f.pond_at(end), "status": f.status_at(end),
            "length": _length(max(sized, key=lambda p: p["taken_at"])["length_cm"]) if sized else None,
            "growth": growth_of.get(f.id),
            "score": cur["score"] if cur else None, "band": cur["band"] if cur else None,
            "photos": sum(1 for p in month_photos if str(p["fish_id"]) == f.id),
        })
    appendix.sort(key=lambda a: (_natural_key(a["pond"]), a["pond"] or "",
                                 _natural_key(a["code"]), a["code"]))
    return {"stock": stock, "growth": growth, "scores": scores, "media": media, "appendix": appendix}
