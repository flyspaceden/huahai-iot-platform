"""收费第一期 Task 7：迁移 112——farm.koi_score_claim 的返回值多带鱼编号和鱼当前所在的池。

沿用 048 用例的夹具（属主连接建数据并提交、运行账号连接领任务，用例前后清空评分表）。
048 的夹具会重新执行 048（把领取函数恢复成 048 原文），所以这里每个用例开始时再执行一次 112。
回退用例结束时重新执行 112，库停在 112。只测主流程与重跑 / 回退。
"""

from pathlib import Path

import pytest
from test_koi_photo_scores_048_postgres import _claim, _insert, world  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/112_koi_score_claim_unit.sql"
DOWN = ROOT / "sql/baseline/next/rollback/112_koi_score_claim_unit_down.sql"


@pytest.fixture
def w(world):  # noqa: F811
    world.owner.execute(UP.read_text())
    return world


def _other_unit(c, p):
    """同公司里另一口已有的塘（本地演练公司有三口塘），不新建，用例结束不留数据。"""
    row = c.execute(
        "SELECT unit_id FROM farm.production_units WHERE organization_id=%s AND unit_id<>%s "
        "ORDER BY unit_id LIMIT 1",
        (p.org, p.unit),
    ).fetchone()
    if row is None:
        pytest.skip("演练公司只有一口塘")
    return row["unit_id"]


def test_claim_returns_fish_and_current_unit(w):
    c, rt, p = w.owner, w.runtime, w.a
    _insert(c, p)
    job = _claim(rt)
    assert job["fish_id"] == str(p.fish)
    assert job["unit_id"] == str(p.unit)
    # 原有的键一个不少
    assert {"score_id", "organization_id", "lease_token", "asset_id", "variety", "length_cm"} <= set(job)

    moved = _other_unit(c, p)
    c.execute(
        "UPDATE farm.koi_fish SET unit_id=%s WHERE organization_id=%s AND fish_id=%s", (moved, p.org, p.fish)
    )
    try:
        _insert(c, p, length=46.0)  # 同照片换体长，避开“同照片同模型同体长只留一条”
        job = _claim(rt)
        assert job["fish_id"] == str(p.fish)
        assert job["unit_id"] == str(moved)  # 返回鱼当前的池，不是拍照时的池
    finally:
        c.execute(
            "UPDATE farm.koi_fish SET unit_id=%s WHERE organization_id=%s AND fish_id=%s",
            (p.unit, p.org, p.fish),
        )


def test_112_reruns_and_down_restores(w):
    c, rt, p = w.owner, w.runtime, w.a
    c.execute(UP.read_text())  # 夹具已执行一遍，这里是第二、三遍
    c.execute(UP.read_text())
    try:
        c.execute(DOWN.read_text())
        c.execute(DOWN.read_text())  # 回退可重复执行
        _insert(c, p)
        job = _claim(rt)
        assert "unit_id" not in job and "fish_id" not in job
        assert job["asset_id"] == str(p.asset)
        # 回退后授权不变：运行账号仍能执行，PUBLIC 不能
        row = c.execute(
            "SELECT has_function_privilege('huahai_farm_runtime',oid,'EXECUTE') AS rt, "
            "has_function_privilege('public',oid,'EXECUTE') AS pub, "
            "pg_get_userbyid(proowner) AS owner, prosecdef AS secdef "
            "FROM pg_proc WHERE oid='farm.koi_score_claim(text,boolean)'::regprocedure"
        ).fetchone()
        assert row == {"rt": True, "pub": False, "owner": "huahai_owner", "secdef": True}
    finally:
        c.execute(UP.read_text())  # 结束时库停在 112
