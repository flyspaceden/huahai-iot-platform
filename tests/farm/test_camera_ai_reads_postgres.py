"""果园摄像头第 2 期 Task 5：照片的 AI 结论、整季变化、存证核对（真 HTTP + 运行账号）。
前提：本机专用测试库已执行迁移 153。占位、结论、摘要照线上用运行账号写；时间和“被人动库”用属主改。"""

import hashlib
import logging
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from insurer_scene import _insurer, grant
from people_scene import PREFIX, command, data, error, new_phone, owner
from people_scene import scene as base_scene  # noqa: F401
from psycopg.types.json import Jsonb
from test_camera_section_postgres import at, s  # noqa: F401

from huahai_iot_farm import camera_ai_reads, camera_reads
from huahai_iot_farm.camera_ai_prompt import LEVEL_ORDER, PHENOLOGY_ORDER

ROWS = ("camera_evidence_days", "camera_ai_judgments", "camera_ai_claims", "camera_photos", "camera_rounds",
        "camera_views", "sample_trees", "cameras")


def tamper(sql, params=()):
    """属主绕过触发器改数据：把时间拨到以前，或模拟有人直接动库。"""
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        assert c.execute(sql, params).rowcount == 1


def result(phenology="GREEN_FRUIT", fruit="MEDIUM", flower=None):
    nothing = {"level": "NONE", "where": ""}
    return {"usable": True, "unusable_reason": None, "phenology": phenology, "flower": flower, "fruit": fruit,
            "leaf_drop": nothing, "dieback": nothing, "fruit_drop": nothing, "wind_damage": nothing,
            "diseases": [], "summary": "树冠完整"}


@pytest.fixture
def ai(s):  # noqa: F811
    b, slots = s.s, {}
    repository = b.app.state.farm_service.repository
    b.person("负责人", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    b.person("只看大屏的人", "SCREEN_VIEWER", phone=new_phone(), scopes=[("station", s.ids.east)])

    def run(operation):
        return repository.run(b.ids.people["负责人"], b.ids.org, operation)

    def photo(view, captured, received=None):
        slot = captured.replace(minute=0, second=0)
        slots.setdefault(slot, None)
        slots[slot] = slots[slot] or s.rounds(slot, [view])
        made = s.photo(view, captured, slots[slot])
        sha = hashlib.sha256((b.app.state.farm_service.camera_storage_root / made["asset_id"]).read_bytes())
        tamper("UPDATE farm.camera_photos SET received_at=%s,sha256=%s WHERE photo_id=%s",
               (received or captured + timedelta(minutes=1), sha.hexdigest(), made["photo_id"]))
        return made

    def judge(made, pass_no=1, status="SUCCEEDED", **extra):
        row = {"organization_id": b.ids.org, "photo_id": made["photo_id"], "pass_no": pass_no,
               "role": "SCREEN" if pass_no == 1 else "REVIEW", "status": status,
               "model": "qwen3.8-flash" if pass_no == 1 else "qwen3.8-max-0902"}
        if status == "SUCCEEDED":
            row |= {"prompt_version": "camera-ai-v1", "knowledge_version": "crop:1", "cost_yuan": "0.0012",
                    "params": Jsonb({"temperature": 0}), "raw_text": "模型原话", "result": Jsonb(result())}
        else:
            row["error_code"] = "CAMERA_AI_TIMEOUT"
        row |= extra

        def write(tx):
            if status != "NOT_RUN":
                tx.execute("INSERT INTO farm.camera_ai_claims(photo_id,pass_no,organization_id) "
                           "VALUES(%s,%s,%s)", (made["photo_id"], pass_no, b.ids.org))
            return tx.one(f"INSERT INTO farm.camera_ai_judgments({','.join(row)}) "
                          f"VALUES({','.join(['%s'] * len(row))}) RETURNING judgment_id", list(row.values()))

        return run(write)["judgment_id"]

    def shown(client, view):
        items = data(client.get(s.url("camera-photos"),
                                params={"camera_id": view["camera_id"], "limit": 60}))["items"]
        return {item["photo_id"]: item["ai"] for item in items}

    yield SimpleNamespace(s=s, b=b, run=run, photo=photo, judge=judge, shown=shown, owner=b.client("负责人"),
                          screen=b.client("只看大屏的人"), season=s.url("camera-season"),
                          evidence=b.path("/camera-evidence"))
    # 照片、结论、摘要平时删不掉：测完由属主清掉这家公司的
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for table in ROWS:
            c.execute(f"DELETE FROM farm.{table} WHERE organization_id=%s", (b.ids.org,))


def test_photo_ai_states(ai):
    s = ai.s  # noqa: F811
    view = s.view(s.add(1), "北全景")
    yesterday, now = at(11) - timedelta(days=1), at(12) + timedelta(minutes=30)
    six, eight = now - timedelta(days=6), now - timedelta(days=8)

    def shot(received=None):
        return ai.photo(view, yesterday, received)

    fresh, stale, quota, screened, reviewed, failed = (shot(r) for r in (None, eight, None, None, None, None))
    waiting, missed, retry, lost = shot(six), shot(eight), shot(six), shot(eight)
    plain, intrusion = ai.photo(view, at(9)), s.photo(view, at(10))
    ai.judge(quota, status="NOT_RUN", error_code="CAMERA_AI_QUOTA_EXHAUSTED")
    ai.judge(screened)
    ai.judge(reviewed, next_step="REVIEW")
    ai.judge(reviewed, 2)
    ai.judge(failed, status="FAILED", next_step="REVIEW")
    ai.judge(failed, 2, status="FAILED")
    for made in (waiting, missed):
        ai.judge(made, next_step="REVIEW")
    for made in (retry, lost):
        ai.judge(made, status="FAILED", next_step="REVIEW")

    got = ai.shown(s.manager, view)
    keys = ("state", "reason", "final", "review")
    brief = {key: value and (*(value[k] for k in keys), len(value["passes"]))
             for key, value in got.items()}
    assert brief == {
        fresh["photo_id"]: ("WAITING", None, None, None, 0),
        stale["photo_id"]: ("NOT_RUN", None, None, None, 0),
        quota["photo_id"]: ("NOT_RUN", "CAMERA_AI_QUOTA_EXHAUSTED", None, None, 1),
        screened["photo_id"]: ("DONE", None, "SCREEN", None, 1),
        reviewed["photo_id"]: ("DONE", None, "REVIEW", None, 2),
        failed["photo_id"]: ("FAILED", None, None, None, 2),
        waiting["photo_id"]: ("DONE", None, "SCREEN", "WAITING", 1),
        missed["photo_id"]: ("DONE", None, "SCREEN", "MISSED", 1),
        retry["photo_id"]: ("WAITING", None, None, "WAITING", 1),
        lost["photo_id"]: ("FAILED", None, None, "MISSED", 1),
        plain["photo_id"]: None,
        intrusion["photo_id"]: None,
    }
    assert [p["role"] for p in got[reviewed["photo_id"]]["passes"]] == ["SCREEN", "REVIEW"]


def test_photo_ai_hides_raw_text_and_cost(ai):
    view = ai.s.view(ai.s.add(1), "北全景")
    made = ai.photo(view, at(11))
    ai.judge(made)
    shown = ai.shown(ai.s.manager, view)[made["photo_id"]]
    assert set(shown) == {"state", "reason", "final", "review", "passes"}
    (one,) = shown["passes"]
    assert set(one) == {"role", "status", "error_code", "model", "created_at", "result"}
    assert one["model"] == "qwen3.8-flash" and one["result"] == result()
    assert not any(word in str(shown) for word in ("raw_text", "模型原话", "cost_yuan", "params"))


def test_screen_and_insurer_have_no_ai(ai):
    s, b = ai.s, ai.b  # noqa: F811
    view = s.view(s.add(1), "北全景")
    made = ai.photo(view, at(11))
    ai.judge(made)
    urls = (ai.season, ai.evidence, f"{ai.evidence}/{at(11).date()}")
    five = {"photo_id", "captured_at", "kind", "asset_id", "thumb_asset_id"}

    page = ai.run(lambda tx: camera_reads.photos(tx, s.field, view["view_id"], before=None))
    assert [set(item) for item in page["items"]] == [five]

    # 保险公司就算有这块地的摄像头授权，也只有照片
    insurer, _, _, client = _insurer(b, b.ids.platform_admin, b.ids.platform_session, "保险查看")
    grant(SimpleNamespace(org=str(b.ids.org), admin=b.ids.platform_admin, insurer=insurer,
                          admin_session=b.ids.platform_session), [s.field], ["PROFILE", "CAMERA"])
    page = data(client.get(f"{PREFIX}/insurer/units/{s.field}/cameras/{view['view_id']}/photos"))
    assert [set(item) for item in page["items"]] == [five]
    for url in urls:
        refused = client.get(url)
        assert refused.status_code in (403, 404) and "data" not in refused.json()

    assert ai.shown(s.manager, view)[made["photo_id"]]["state"] == "DONE"
    assert ai.shown(ai.screen, view) == {made["photo_id"]: None}
    for url in urls:
        assert error(ai.screen.get(url), 403) == "SCOPE_FORBIDDEN"

    b.person("只管塘的人", "MANAGER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    assert error(b.client("只管塘的人").get(ai.season), 404) == "RESOURCE_NOT_FOUND"


def test_tally():
    green, young = "GREEN_FRUIT", "YOUNG_FRUIT"
    assert camera_ai_reads.tally([green, young, green, "UNKNOWN", green], PHENOLOGY_ORDER) == {
        "values": [green], "count": 3, "total": 5}
    assert camera_ai_reads.tally([green, young, young, green], PHENOLOGY_ORDER) == {
        "values": [young, green], "count": 2, "total": 4}
    assert camera_ai_reads.tally(["UNKNOWN", "UNKNOWN"], PHENOLOGY_ORDER) is None
    assert camera_ai_reads.tally([None, None], LEVEL_ORDER) is None


def test_season_prefers_trees(ai):
    s = ai.s  # noqa: F811
    trees = [data(s.manager.post(s.url("sample-trees"), json=command(code=code, name=name)))["tree_id"]
             for code, name in (("S01", "一号树"), ("S02", "二号树"))]
    ptz, wide = s.add(2, "PTZ"), s.view(s.add(1), "北全景")
    close = [s.view(ptz, f"特写{n}", n, purpose="TREE", sample_tree_id=tree)
             for n, tree in enumerate(trees, start=1)]
    both, only_wide = at(11) - timedelta(days=30), at(11) - timedelta(days=20)
    ai.judge(ai.photo(wide, both), result=Jsonb(result("COLORING", "MANY")))
    shots = [ai.photo(view, both) for view in close]
    ai.judge(shots[0])
    ai.judge(shots[1], result=Jsonb(result("UNKNOWN", None)))
    ai.judge(ai.photo(wide, only_wide), result=Jsonb(result("COLORING", "MANY")))

    got = data(s.manager.get(ai.season, params={"days": 90}))
    today = at(12).date()
    assert (got["from"], got["to"]) == (str(today - timedelta(days=89)), str(today))
    assert got["field"] == [
        {"day": str(both.date()), "basis": "TREE",
         "phenology": {"values": ["GREEN_FRUIT"], "count": 1, "total": 2}, "flower": None,
         "fruit": {"values": ["MEDIUM"], "count": 1, "total": 2}},
        {"day": str(only_wide.date()), "basis": "PANORAMA",
         "phenology": {"values": ["COLORING"], "count": 1, "total": 1}, "flower": None,
         "fruit": {"values": ["MANY"], "count": 1, "total": 1}},
    ]
    assert got["current"] is None
    assert got["trees"][0] == {"tree_id": trees[0], "code": "S01", "name": "一号树", "days": [
        {"day": str(both.date()), "phenology": "GREEN_FRUIT", "flower": None, "fruit": "MEDIUM",
         "photo_id": shots[0]["photo_id"]}]}
    assert [tree["code"] for tree in got["trees"]] == ["S01", "S02"]

    ai.judge(ai.photo(wide, at(11) - timedelta(days=2)))
    got = data(s.manager.get(ai.season))
    assert got["current"] == got["field"][-1] and got["current"]["basis"] == "PANORAMA"


def sealed_day(ai):
    """3 天前收到两张、看过一张，并算好摘要；返回 (日期, 两张照片, 结论编号)。"""
    view, then = ai.s.view(ai.s.add(1), "北全景"), at(11) - timedelta(days=3)
    shots = [ai.photo(view, then), ai.photo(view, then + timedelta(seconds=9))]
    judgment = ai.judge(shots[0])
    tamper("UPDATE farm.camera_ai_judgments SET created_at=%s WHERE judgment_id=%s",
           (then + timedelta(minutes=5), judgment))
    assert ai.run(lambda tx: tx.one("SELECT farm.camera_evidence_seal(31) AS n"))["n"] >= 2
    return then.date(), shots, judgment


def test_evidence_only_for_company_owner(ai):
    day, _, _ = sealed_day(ai)
    first = data(ai.owner.get(ai.evidence, params={"limit": 1}))
    assert len(first["items"]) == 1 and first["next_before"] == first["items"][0]["day"]
    rest = data(ai.owner.get(ai.evidence, params={"before": first["next_before"]}))
    assert rest["next_before"] is None and rest["items"][-1]["day"] == str(day)
    assert set(rest["items"][-1]) == {"day", "photo_count", "judgment_count", "digest", "sealed_at"}
    assert (rest["items"][-1]["photo_count"], rest["items"][-1]["judgment_count"]) == (2, 1)
    checked = data(ai.owner.get(f"{ai.evidence}/{day}"))
    assert set(checked) == {"day", "state", "digest", "recomputed", "broken_day", "photo_count",
                            "judgment_count", "sealed_at", "bad_files"}
    assert (checked["day"], checked["state"], checked["bad_files"]) == (str(day), "MATCH", 0)
    for url in (ai.evidence, f"{ai.evidence}/{day}"):
        assert error(ai.s.manager.get(url), 403) == "SCOPE_FORBIDDEN"
    for client, allowed in ((ai.owner, True), (ai.s.manager, False), (ai.screen, False)):
        assert data(client.get(ai.s.url("cameras")))["can_view_evidence"] is allowed


def test_evidence_check_finds_changes(ai, caplog):
    day, shots, judgment = sealed_day(ai)
    service = ai.b.app.state.farm_service
    root = service.camera_storage_root

    def check():
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            got = data(ai.owner.get(f"{ai.evidence}/{day}"))
        return got["state"], got["bad_files"], sum(r.levelno == logging.ERROR for r in caplog.records)

    assert check() == ("MATCH", 0, 0)
    change = "UPDATE farm.camera_ai_judgments SET raw_text=%s WHERE judgment_id=%s"
    tamper(change, ("改过", judgment))
    assert check() == ("CHANGED", 0, 1)
    tamper(change, ("模型原话", judgment))
    (root / shots[0]["asset_id"]).write_bytes(b"\xff\xd8\xff" + uuid4().bytes)
    assert check() == ("MATCH", 1, 1)
    (root / shots[1]["asset_id"]).unlink()
    assert check() == ("MATCH", 2, 1)
    (root / shots[1]["asset_id"]).mkdir()  # 位置上变成了目录：也算不见了，不能一直回 503
    assert check() == ("MATCH", 2, 1)
    # 目录没配置：说不准，既不能算通过也不能算被换
    service.camera_storage_root = None
    assert error(ai.owner.get(f"{ai.evidence}/{day}"), 503) == "CAMERA_STORAGE_UNAVAILABLE"
