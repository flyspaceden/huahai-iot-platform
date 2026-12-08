"""锦鲤“鱼的视频”第 4 步：koi-routine 清除作废视频 / 已删鱼视频的文件（Review Focus 4）。

前提：本地专用测试库已执行 next/046。清理以系统任务账号（运行账号）执行；
作废 / 删鱼走真实接口，时间用库里实际的 voided_at / deleted_at 推算“59 分钟 / 61 分钟后”。
"""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from koi_fixtures import koi_clients, koi_company, owner  # noqa: F401
from test_farm_postgres import ROOT, I, clients, database  # noqa: F401
from test_koi_fish_photos_postgres import PHOTOS, env, jpeg, member, register, upload  # noqa: F401
from test_koi_fish_postgres import FISH
from test_koi_fish_records_postgres import fish_in, ponds, post  # noqa: F401
from test_koi_fish_video_postgres import register_video, video
from test_koi_summary import task_actor, task_service

from huahai_iot_farm import koi_fish_photos, koi_summary, runtime_tasks

UP = ROOT / "sql/baseline/next/046_koi_fish_video.sql"


@pytest.fixture(autouse=True)
def purge_grant():
    """整轮 -k koi 时 044 测试重跑会 REVOKE ALL，冲掉 046 的按列授权；这里补回（046 可重复执行）。"""
    with owner() as c:
        c.execute(UP.read_text())


def actor_of(database):
    return {"user_id": str(task_actor(database)), "_independent_runtime_task": True}


def purge(database, tmp_path, now, organization_id=None, actor=None):
    """本公司用系统任务账号跑；另一家公司用传入的成员身份跑（另一家公司未开农事，没有系统任务账号）。"""
    service = task_service(database, tmp_path)
    return service.run(actor or actor_of(database), organization_id or I["organization_id"],
                       lambda tx: koi_fish_photos.purge_video_files(
                           tx, storage_root=service.private_storage_root, now=now))


def files_of(tmp_path, data):
    """视频、封面、封面小图三个文件。"""
    return [Path(tmp_path) / str(data[k]) for k in ("asset_id", "cover_asset_id", "thumb_asset_id")]


def video_on(admin, env, fish_id, seed=0):
    data = register_video(admin, fish_id, list(video(admin, env, seed))).json()["data"]
    assert data["thumb_asset_id"] is not None
    return data


def photo_on(admin, env, fish_id):
    data = register(admin, fish_id, [upload(admin, env, jpeg(300, 300))]).json()["data"]
    return [Path(p) for p in (data["asset_id"], data["thumb_asset_id"])]


def stamp(sql, key):
    with owner() as c:
        return c.execute(sql, (key,)).fetchone()[0]


def voided(admin, data):
    post(admin, f"{PHOTOS}/{data['photo_id']}/voids")
    return stamp("SELECT voided_at FROM farm.koi_fish_photos WHERE photo_id=%s", data["photo_id"])


def purged_at(data):
    return stamp("SELECT files_purged_at FROM farm.koi_fish_photos WHERE photo_id=%s", data["photo_id"])


def test_purge_after_one_hour(database, tmp_path, koi_clients, env, monkeypatch):
    """作废 59 分钟时不删；61 分钟时 koi-routine 删掉三个文件、记 files_purged_at；同一鱼的照片文件仍在。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = [tmp_path / p for p in photo_on(admin, env, fish_id)]
    data = video_on(admin, env, fish_id)
    files = files_of(tmp_path, data)
    assert all(p.exists() for p in files)
    at = voided(admin, data)
    monkeypatch.setattr(runtime_tasks.koi_alerts, "seed_unit_items", lambda tx: 0)
    monkeypatch.setattr(koi_summary, "run_once", lambda *a, **k: 0)
    monkeypatch.setattr(runtime_tasks.koi_monthly_worker, "run_once", lambda *a, **k: "none")  # 不出真月报
    service = task_service(database, tmp_path)

    def routine(now):
        return runtime_tasks.koi_routine_once(service, actor_of(database), I["organization_id"], now=now)

    assert routine(at + timedelta(minutes=59))["purged"] == 0
    assert all(p.exists() for p in files) and purged_at(data) is None
    assert routine(at + timedelta(minutes=61))["purged"] == 1
    assert not any(p.exists() for p in files) and purged_at(data) is not None
    assert all(p.exists() for p in photo)


def test_purge_deleted_fish_videos(database, tmp_path, koi_clients, env):
    """删鱼 1 小时后它的视频文件被删，照片文件仍在。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = [tmp_path / p for p in photo_on(admin, env, fish_id)]
    data = video_on(admin, env, fish_id)
    files = files_of(tmp_path, data)
    post(admin, f"{FISH}/{fish_id}/deletion", confirm_code="K-012")
    at = stamp("SELECT deleted_at FROM farm.koi_fish WHERE fish_id=%s", fish_id)
    assert purge(database, tmp_path, at + timedelta(minutes=59)) == 0
    assert all(p.exists() for p in files)
    assert purge(database, tmp_path, at + timedelta(minutes=61)) == 1
    assert not any(p.exists() for p in files) and purged_at(data) is not None
    assert all(p.exists() for p in photo)


def test_purge_is_idempotent(database, tmp_path, koi_clients, env):
    """文件已手工删掉时照样记 files_purged_at、不报错；再跑一轮返回 0。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    data = video_on(admin, env, fish_id)
    files = files_of(tmp_path, data)
    for p in files:
        p.unlink()
    at = voided(admin, data)
    assert purge(database, tmp_path, at + timedelta(hours=2)) == 1
    assert purged_at(data) is not None
    assert purge(database, tmp_path, at + timedelta(hours=3)) == 0


def test_purge_other_company_untouched(database, tmp_path, koi_clients, env):
    """另一家公司这一轮清理不碰本公司的作废视频；本公司那一轮才删。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    data = video_on(admin, env, fish_id)
    files = files_of(tmp_path, data)
    at = voided(admin, data)
    later = at + timedelta(hours=2)
    _, outsider, *_ = member(database, tmp_path, env, organization_id=I["other_organization_id"])
    assert purge(database, tmp_path, later, I["other_organization_id"], {"user_id": outsider}) == 0
    assert all(p.exists() for p in files) and purged_at(data) is None
    assert purge(database, tmp_path, later) == 1
    assert not any(p.exists() for p in files)


def test_purge_keeps_file_still_used_by_farm_record(database, tmp_path, koi_clients, env):
    """作废视频的封面同时挂在一条农事记录附件上：清理后封面文件仍在，视频文件没了，照样记已清。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    data = video_on(admin, env, fish_id)
    video_file, cover_file, _ = files_of(tmp_path, data)
    revision = uuid4()

    def replica(sql, params):  # 附件表只增不改且有外键：只在造 / 删这一行时临时跳过触发器
        with owner() as c, c.transaction():
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(sql, params)

    replica(
        "INSERT INTO farm.record_media_links(revision_id,organization_id,asset_id,purpose,position) "
        "VALUES(%s,%s,%s,'PHOTO',1)",
        (revision, I["organization_id"], data["cover_asset_id"]),
    )
    try:
        at = voided(admin, data)
        assert purge(database, tmp_path, at + timedelta(hours=2)) == 1
        assert cover_file.exists() and not video_file.exists() and purged_at(data) is not None
    finally:
        replica("DELETE FROM farm.record_media_links WHERE revision_id=%s", (revision,))


def test_purge_skips_segment_when_unlink_fails(database, tmp_path, koi_clients, env, monkeypatch, caplog):
    """某段的文件删除报 OSError（非“文件已没有”）时只跳过这一段、记 warning；另一段照常清，不整批回滚。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    stuck, ok = video_on(admin, env, fish_id, seed=1), video_on(admin, env, fish_id, seed=2)
    at = max(voided(admin, stuck), voided(admin, ok))
    blocked = str(stuck["asset_id"])
    original = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name == blocked:
            raise PermissionError("只读")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert purge(database, tmp_path, at + timedelta(hours=2)) == 1
    assert purged_at(stuck) is None and purged_at(ok) is not None
    assert not any(p.exists() for p in files_of(tmp_path, ok))
    assert "锦鲤视频文件删除失败" in caplog.text
