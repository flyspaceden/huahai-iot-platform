"""锦鲤“鱼的视频” Task 1：迁移 046（farm.koi_fish_photos 支持短视频）。

前提：本地专用测试库已执行 next/044。约束用例在一个事务里执行、结束回滚；
重跑 / 回退用例直接在本地测试库上执行迁移脚本（脚本自带 BEGIN/COMMIT，可重复执行），结束时库停在 046。
只测主要约定。
"""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_member_adjustments_postgres import ORG, add_member
from test_member_adjustments_postgres import database as tx_database

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/046_koi_fish_video.sql"
DOWN = ROOT / "sql/baseline/next/rollback/046_koi_fish_video_down.sql"
NEW_COLUMNS = {"media_kind", "duration_s", "cover_asset_id", "files_purged_at"}


def _owner():
    dsn = (ROOT / ".local/farm-dev/owner-dsn").read_text().strip()
    c = psycopg.connect(dsn, autocommit=True)
    assert c.info.dbname == "huahai_farm_local_20261015"
    return c


def _columns(c):
    rows = c.execute(
        "SELECT a.attname FROM pg_attribute a WHERE a.attrelid='farm.koi_fish_photos'::regclass "
        "AND a.attnum>0 AND NOT a.attisdropped"
    ).fetchall()
    return {r[0] for r in rows}


def _contract(c):
    return c.execute("SELECT farm._history_contract_ok(),farm._history_contract_hash()").fetchone()


def _asset(c, user, content_type="image/jpeg"):
    asset = uuid4()
    c.execute(
        "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,sha256,"
        "content_type,"
        "byte_size,upload_state) VALUES(%s,%s,%s,%s,%s,%s,1000,'VERIFIED')",
        (asset, ORG, user, uuid4(), "0" * 64, content_type),
    )
    return asset


def _fish_with_photo(c):
    """建一条鱼和一张照片（不写新列，模拟 046 之前的旧照片行），返回 (user, fish, unit, photo)。"""
    user, _ = add_member(c, "MANAGER")
    c.execute("RESET ROLE")
    unit = c.execute(
        "SELECT unit_id FROM farm.production_units WHERE organization_id=%s LIMIT 1", (ORG,)
    ).fetchone()["unit_id"]
    fish = c.execute(
        "INSERT INTO farm.koi_fish(organization_id,code,variety,unit_id,created_by) "
        "VALUES(%s,%s,'KOHAKU',%s,%s) RETURNING fish_id",
        (ORG, "V-" + uuid4().hex[:8], unit, user),
    ).fetchone()["fish_id"]
    photo = c.execute(
        "INSERT INTO farm.koi_fish_photos(organization_id,fish_id,asset_id,unit_id,taken_at,time_source,"
        "recorded_by) "
        "VALUES(%s,%s,%s,%s,clock_timestamp(),'DEVICE',%s) RETURNING photo_id",
        (ORG, fish, _asset(c, user), unit, user),
    ).fetchone()["photo_id"]
    return user, fish, unit, photo


def _insert(c, user, fish, unit, **extra):
    columns = {
        "organization_id": ORG,
        "fish_id": fish,
        "asset_id": _asset(c, user, "video/mp4"),
        "unit_id": unit,
        "taken_at": "2026-11-27T08:00:00Z",
        "time_source": "DEVICE",
        "recorded_by": user,
        **extra,
    }
    names = ",".join(columns)
    marks = ",".join(["%s"] * len(columns))
    return c.execute(
        f"INSERT INTO farm.koi_fish_photos({names}) VALUES({marks}) RETURNING photo_id",
        tuple(columns.values()),
    ).fetchone()["photo_id"]


def test_046_adds_video_columns_and_is_rerunnable():
    with _owner() as c:
        c.execute(UP.read_text())
        c.execute(UP.read_text())  # 第二次执行不报错
        assert _columns(c) >= NEW_COLUMNS
        # 运行账号多一列按列 UPDATE（files_purged_at），仍无整表 UPDATE / DELETE
        row = c.execute(
            "SELECT has_column_privilege('huahai_farm_runtime','farm.koi_fish_photos','files_purged_at',"
            "'UPDATE'),"
            "has_column_privilege('huahai_farm_runtime','farm.koi_fish_photos','media_kind','UPDATE'),"
            "has_table_privilege('huahai_farm_runtime','farm.koi_fish_photos','UPDATE'),"
            "has_table_privilege('huahai_farm_runtime','farm.koi_fish_photos','DELETE')"
        ).fetchone()
        assert row == (True, False, False, False)
    with tx_database() as c:
        _, _, _, photo = _fish_with_photo(c)
        row = c.execute(
            "SELECT media_kind,duration_s,cover_asset_id,files_purged_at FROM farm.koi_fish_photos "
            "WHERE photo_id=%s",
            (photo,),
        ).fetchone()
        assert row == {
            "media_kind": "PHOTO",
            "duration_s": None,
            "cover_asset_id": None,
            "files_purged_at": None,
        }


def test_046_kind_check():
    with tx_database() as c:
        user, fish, unit, _ = _fish_with_photo(c)
        bad = (
            {"media_kind": "VIDEO", "cover_asset_id": _asset(c, user)},  # 视频不带时长
            {"media_kind": "VIDEO", "duration_s": 12.5},  # 视频不带封面
            {"media_kind": "VIDEO", "duration_s": 12.5, "cover_asset_id": _asset(c, user), "length_cm": 30.0},
            {"media_kind": "PHOTO", "duration_s": 12.5},  # 照片带时长
        )
        for extra in bad:
            with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
                _insert(c, user, fish, unit, **extra)
        # 合规视频可以登记；同一封面不能给两段视频
        cover = _asset(c, user)
        _insert(c, user, fish, unit, media_kind="VIDEO", duration_s=29.8, cover_asset_id=cover)
        with pytest.raises(psycopg.errors.UniqueViolation), c.transaction():
            _insert(c, user, fish, unit, media_kind="VIDEO", duration_s=3.0, cover_asset_id=cover)


def test_046_contract_unchanged():
    with _owner() as c:
        before = _contract(c)
        c.execute(UP.read_text())
        assert _contract(c) == before


def test_046_rollback_refuses_with_videos():
    with tx_database() as c:
        user, fish, unit, _ = _fish_with_photo(c)
        _insert(c, user, fish, unit, media_kind="VIDEO", duration_s=10.0, cover_asset_id=_asset(c, user))
        # 回退脚本在安全闸处报错（COMMIT 之前），整个事务随用例结束回滚
        with pytest.raises(psycopg.errors.RaiseException, match="拒绝回退 046"):
            c.execute(DOWN.read_text())
    with _owner() as c:
        c.execute(DOWN.read_text())
        assert not (NEW_COLUMNS & _columns(c))
        c.execute(UP.read_text())
        assert _columns(c) >= NEW_COLUMNS
