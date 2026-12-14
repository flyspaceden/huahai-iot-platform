"""锦鲤月度报告：鱼群部分纯函数（加减式、补录、生长、品相）。手写行数据，时间带时区。"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm.koi_monthly_fish import LedgerMismatch, build

TZ = ZoneInfo("Asia/Shanghai")
POND = "u-1"


def month(text):
    y, m = map(int, text.split("-"))
    return datetime(y, m, 1, tzinfo=TZ)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


NOV, DEC, JAN = month("2026-11"), month("2026-12"), month("2027-01")


def fish(fid, code, created="2026-10-05 09:00", deleted=None, variety="KOHAKU"):
    return {"fish_id": fid, "code": code, "variety": variety, "sex": None, "birth_year": None,
            "unit_id": POND, "created_at": at(created), "deleted_at": at(deleted) if deleted else None}


def status(fid, frm, to, recorded, effective=None):
    return {"fish_id": fid, "kind": "STATUS", "from_value": frm, "to_value": to,
            "effective_date": date.fromisoformat(effective or recorded[:10]), "recorded_at": at(recorded)}


def photo(pid, fid, taken, length):
    return {"photo_id": pid, "fish_id": fid, "media_kind": "PHOTO", "taken_at": at(taken),
            "length_cm": None if length is None else Decimal(str(length))}


def score(pid, fid, value, model, length, finished):
    return {"photo_id": pid, "fish_id": fid, "model_version": model, "length_cm": Decimal(str(length)),
            "score": value, "band": "TOP25" if value >= 75 else "TOP50", "finished_at": at(finished)}


def rows(fishes=(), events=(), photos=(), scores=()):
    return {"fish": list(fishes), "events": list(events), "photos": list(photos), "scores": list(scores),
            "shows": [], "ponds": {POND: "1 号池"}}


def test_backfilled_death_counts_in_month_recorded():
    data = rows([fish("f1", "K-012")], [status("f1", "KEEPING", "DEAD", "2026-12-05 10:00", "2026-11-28")])
    nov = build(data, NOV, DEC, opening=None)["stock"]
    assert (nov["opening"], nov["dead"], nov["closing"]) == (1, 0, 1)
    dec = build(data, DEC, JAN, opening=nov["closing"])
    assert dec["stock"]["dead"] == 1 and dec["stock"]["closing"] == 0
    assert dec["stock"]["changes"] == [{"kind": "DEAD", "code": "K-012", "variety": "紅白", "pond": "1 号池",
        "recorded_on": "2026-12-05", "effective_on": "2026-11-28", "backfilled": True}]


def test_sold_then_restored_and_created_then_deleted_in_same_month():
    data = rows(
        [fish("a", "A"), fish("b", "B", created="2026-11-03 09:00", deleted="2026-11-20 09:00"),
         fish("c", "C", deleted="2026-11-21 09:00")],
        [status("a", "KEEPING", "SOLD", "2026-11-05 09:00"),
         status("a", "SOLD", "KEEPING", "2026-11-06 09:00"),
         status("c", "KEEPING", "SOLD", "2026-10-10 09:00")],
    )
    s = build(data, NOV, DEC, opening=None)["stock"]
    got = tuple(s[k] for k in ("opening", "created", "sold", "restored", "deleted", "closing"))
    assert got == (1, 1, 1, 1, 1, 1)


def test_wrong_opening_raises():
    with pytest.raises(LedgerMismatch):
        build(rows([fish("a", "A")]), NOV, DEC, opening=99)


def test_growth_needs_length_before_and_in_month():
    data = rows([fish("a", "A"), fish("b", "B")],
                photos=[photo("p1", "a", "2026-10-20 09:00", 30.0),
                        photo("p2", "a", "2026-11-25 09:00", 34.5),
                        photo("p3", "b", "2026-11-25 09:00", 20.0)])
    g = build(data, NOV, DEC, opening=None)["growth"]
    assert g["comparable"] == 1 and g["mean"] == 4.5
    assert g["fastest"][0]["delta"] == 4.5 and g["slowest"] == []


def _comparable(n):
    """n 条鱼都有可比体长，第 i 条长了 i 厘米。"""
    fishes = [fish(f"f{i}", f"K-{i:02d}") for i in range(1, n + 1)]
    photos = [p for i in range(1, n + 1) for p in (photo(f"b{i}", f"f{i}", "2026-10-20 09:00", 20.0),
                                                   photo(f"a{i}", f"f{i}", "2026-11-20 09:00", 20.0 + i))]
    return build(rows(fishes, photos=photos), NOV, DEC, opening=None)["growth"]


def test_growth_fastest_and_slowest_split_without_overlap_when_few():
    g = _comparable(7)
    assert [r["code"] for r in g["fastest"]] == ["K-07", "K-06", "K-05", "K-04"]
    assert [r["code"] for r in g["slowest"]] == ["K-01", "K-02", "K-03"]
    g = _comparable(12)  # 10 条及以上照旧各取 5 条
    assert [r["code"] for r in g["fastest"]] == ["K-12", "K-11", "K-10", "K-09", "K-08"]
    assert [r["code"] for r in g["slowest"]] == ["K-01", "K-02", "K-03", "K-04", "K-05"]


def test_scores_skip_stale_and_other_model():
    data = rows(
        [fish("a", "A"), fish("b", "B"), fish("c", "C")],
        photos=[photo("pa1", "a", "2026-10-10 09:00", 30), photo("pa2", "a", "2026-11-10 09:00", 32),
                photo("pb1", "b", "2026-10-10 09:00", 30), photo("pb2", "b", "2026-11-10 09:00", 32),
                photo("pc2", "c", "2026-11-10 09:00", 33)],
        scores=[score("pa1", "a", 70, "m1", 30, "2026-10-10 10:00"),
                score("pa2", "a", 82, "m1", 32, "2026-11-10 10:00"),
                score("pb1", "b", 60, "m0", 30, "2026-10-10 10:00"),
                score("pb2", "b", 75, "m1", 32, "2026-11-10 10:00"),
                score("pc2", "c", 80, "m1", 31, "2026-11-10 10:00")],
    )
    sc = build(data, NOV, DEC, opening=None)["scores"]
    assert sc["scored"] == 2 and [(i["code"], i["delta"]) for i in sc["improved"]] == [("A", 12)]
    assert sc["declined"] == []


def test_scores_only_count_current_model():
    # 评分服务现在是 m2：m1 的评分不计入档位，也不拿来比进步退步
    data = rows(
        [fish("a", "A"), fish("b", "B")],
        photos=[photo("pa1", "a", "2026-10-10 09:00", 30), photo("pa2", "a", "2026-11-10 09:00", 32),
                photo("pb2", "b", "2026-11-10 09:00", 33)],
        scores=[score("pa1", "a", 60, "m2", 30, "2026-10-10 10:00"),
                score("pa2", "a", 82, "m2", 32, "2026-11-10 10:00"),
                score("pb2", "b", 95, "m1", 33, "2026-11-10 10:00")],
    )
    data["service"] = {"model_version": "m2", "ready": True}
    result = build(data, NOV, DEC, opening=None)
    sc = result["scores"]
    assert sc["scored"] == 1 and sc["bands"]["TOP25"] == 1 and sc["bands"]["TOP10"] == 0
    assert [(i["code"], i["delta"]) for i in sc["improved"]] == [("A", 22)]
    assert {a["code"]: a["score"] for a in result["appendix"]} == {"A": 82, "B": None}


def test_appendix_length_is_this_month_only():
    data = rows([fish("a", "A"), fish("b", "B")],
                photos=[photo("p1", "a", "2026-10-20 09:00", 30.0),
                        photo("p2", "a", "2026-11-25 09:00", 34.5),
                        photo("p3", "b", "2026-10-20 09:00", 20.0)])
    appendix = build(data, NOV, DEC, opening=None)["appendix"]
    assert {a["code"]: a["length"] for a in appendix} == {"A": 34.5, "B": None}
