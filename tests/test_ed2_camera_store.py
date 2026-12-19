"""ED2 相机照片存 TF 卡：写入顺序、开机整理、挪走、空间规则、进度文件。用临时目录当 /sd/cam。"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
GB = 1024 * 1024 * 1024
MB = 1024 * 1024


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_store_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


camera_store = load("camera_store")


@pytest.fixture
def store(tmp_path):
    card = camera_store.CardStore(root=str(tmp_path / "cam"), os_module=os)
    card.recover()
    return card


def meta(captured_at, camera_no=1, preset=None):
    return {
        "camera_no": camera_no,
        "preset": preset,
        "kind": "DAY_ROUND",
        "round_at": captured_at[:14] + "00:00+08:00",
        "captured_at": captured_at,
        "width": 2560,
        "height": 1440,
    }


def shoot(store, captured_at, chunks, camera_no=1, preset=None):
    writer = store.begin_photo()
    for chunk in chunks:
        writer.write(chunk)
    return writer.commit(meta(captured_at, camera_no, preset))


def test_commit_order_and_pending_oldest_first(store, tmp_path):
    late = [b"\xff\xd8" + b"a" * 5000, b"b" * 3000 + b"\xff\xd9"]
    early = [b"\xff\xd8" + b"c" * 2000 + b"\xff\xd9"]
    late_id = shoot(store, "2026-12-18T09:00:41+08:00", late, camera_no=2)
    early_id = shoot(store, "2026-12-18T07:00:30+08:00", early, camera_no=5, preset=3)

    assert late_id == "20261218090041_2_0"
    assert early_id == "20261218070030_5_3"
    assert os.listdir(tmp_path / "cam/tmp") == []

    pending = store.pending()
    assert [item[0] for item in pending] == [early_id, late_id]
    for (photo_id, info), chunks in zip(pending, [early, late], strict=True):
        body = b"".join(chunks)
        assert (tmp_path / "cam/q" / (photo_id + ".jpg")).read_bytes() == body
        on_card = json.loads((tmp_path / "cam/q" / (photo_id + ".json")).read_text())
        assert on_card == info
        assert info["sha256"] == hashlib.sha256(body).hexdigest()
        assert info["byte_size"] == len(body)
        assert info["tries"] == 0
        with store.open_photo(photo_id) as photo:
            assert photo.read() == body
    assert store.pending(limit=1) == pending[:1]
    assert store.bump_tries(early_id) == 1
    assert store.pending()[0][1]["tries"] == 1


def test_recover_drops_half_written_files(store, tmp_path):
    root = tmp_path / "cam"
    shoot(store, "2026-12-18T09:00:41+08:00", [b"\xff\xd8zz\xff\xd9"], camera_no=1)  # 20261218090041_1_0 成对
    (root / "tmp/a.part").write_bytes(b"half")
    (root / "q/20261218080000_1_0.jpg").write_bytes(b"no json")
    (root / "q/20261218080000_2_0.json").write_text("{}")
    (root / "q/20261218070000_3_0.jpg").write_bytes(b"\xff\xd8bad\xff\xd9")
    (root / "q/20261218070000_3_0.json").write_text("{broken")  # 说明坏了：挪走，不一直挡在 q/
    store.begin_photo().write(b"cut")  # 拍到一半断电

    camera_store.CardStore(root=str(root), os_module=os).recover()

    assert os.listdir(root / "tmp") == []
    assert sorted(os.listdir(root / "q")) == ["20261218090041_1_0.jpg", "20261218090041_1_0.json"]
    assert os.listdir(root / "done/20261218") == ["20261218070000_3_0.jpg"]


def test_recover_keeps_unsent_photo_when_tries_rewrite_was_cut(store, tmp_path):
    root = tmp_path / "cam"
    photo_id = shoot(store, "2026-12-18T09:00:41+08:00", [b"\xff\xd8zz\xff\xd9"])
    info = json.loads((root / "q" / (photo_id + ".json")).read_text())
    # 改 tries 时旧 .json 已删、新的还在 .tmp：照片不能当半截删掉
    os.remove(root / "q" / (photo_id + ".json"))
    (root / "q" / (photo_id + ".json.tmp")).write_text(json.dumps(dict(info, tries=1)))

    store.recover()

    assert store.pending() == [(photo_id, dict(info, tries=1))]


class FailingRename:
    """真的 os，但改名到某个后缀时报卡错。"""

    def __init__(self, suffix):
        self.suffix = suffix

    def __getattr__(self, name):
        return getattr(os, name)

    def rename(self, source, target):
        if target.endswith(self.suffix):
            raise OSError(28, "no space")
        os.rename(source, target)


@pytest.mark.parametrize("suffix", [".jpg", ".json"])
def test_card_failure_raises_card_error_and_leaves_nothing(tmp_path, suffix):
    root = tmp_path / "cam"
    store = camera_store.CardStore(root=str(root), os_module=FailingRename(suffix))
    store.recover()
    writer = store.begin_photo()
    writer.write(b"\xff\xd8zz\xff\xd9")
    with pytest.raises(camera_store.CardError) as caught:
        writer.commit(meta("2026-12-18T09:00:41+08:00"))
    assert caught.value.reason_code == "CARD_FULL"
    assert os.listdir(root / "tmp") == []
    assert os.listdir(root / "q") == []


def test_write_failure_is_card_error_and_abort_cleans_up(store, tmp_path):
    class FullFile:
        def write(self, chunk):
            raise OSError(28, "no space")

        def close(self):
            raise OSError(5, "card gone")

    writer = store.begin_photo()
    writer.file.close()
    writer.file = FullFile()
    with pytest.raises(camera_store.CardError) as caught:
        writer.write(b"x")
    assert caught.value.reason_code == "CARD_FULL"
    writer.abort()  # 关文件出错也不抛，part 照删
    assert os.listdir(tmp_path / "cam/tmp") == []


def test_mark_sent_moves_to_day_dir_and_space_rule(store, tmp_path):
    root = tmp_path / "cam"
    sent = shoot(store, "2026-12-18T09:00:41+08:00", [b"\xff\xd8x\xff\xd9"])
    unsent = shoot(store, "2026-12-16T09:00:00+08:00", [b"\xff\xd8y\xff\xd9"])
    store.mark_sent(sent)
    assert sorted(os.listdir(root / "q")) == [unsent + ".jpg", unsent + ".json"]
    assert os.listdir(root / "done/20261218") == [sent + ".jpg"]

    (root / "done/20261217").mkdir()
    (root / "done/20261217/old.jpg").write_bytes(b"old")
    free = {"bytes": GB // 2}

    def free_bytes():
        days = os.listdir(root / "done")
        if "20261217" not in days:
            free["bytes"] = 2 * GB  # 删掉最旧的一天就够了
        return free["bytes"]

    assert store.ensure_space(free_bytes) is True
    assert os.listdir(root / "done") == ["20261218"]
    assert sorted(os.listdir(root / "q")) == [unsent + ".jpg", unsent + ".json"]

    assert store.ensure_space(lambda: 50 * MB) is False
    assert os.listdir(root / "done") == []
    assert sorted(os.listdir(root / "q")) == [unsent + ".jpg", unsent + ".json"]
    assert store.ensure_space(lambda: 500 * MB) is True  # 删光了但还有 100MB 以上，照拍


def test_state_roundtrip_survives_torn_write(store, tmp_path):
    root = tmp_path / "cam"
    assert store.load_state()["done_targets"] == []
    state = {
        "round_at": "2026-12-18T09:00:00+08:00",
        "done_targets": [[1, None], [4, 3]],
        "failures": [],
        "auth_locked": {"2": "abcd"},
        "clock_set_day": "20261218",
    }
    store.save_state(state)
    (root / "state.json.tmp").write_text('{"round_at": "2026-12-18T1')
    assert store.load_state() == state

    (root / "state.json").write_text("{broken")
    os.remove(root / "state.json.tmp")
    assert store.load_state() == camera_store.empty_state()
