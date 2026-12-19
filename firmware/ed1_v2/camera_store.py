"""ED2 相机照片存 TF 卡（挂在 /sd，根目录 /sd/cam）。只打进 ED2 的程序包。

tmp/<n>.part 正在收；q/<id>.jpg + q/<id>.json 拍好待传，两个都在才算数；
done/YYYYMMDD/<id>.jpg 已传完；state.json 这一轮的进度。
写入顺序保证断电只会多留垃圾、不会丢没传的照片：开机 recover() 整理。
盒子上没有 os.replace：一律“删旧再改名”。
"""

import binascii
import hashlib
import json

GB = 1024 * 1024 * 1024
KEEP_FREE = GB  # 剩余空间低于这个就删 done/ 里最旧的一天
MIN_FREE = 100 * 1024 * 1024  # 删光仍低于这个就不拍


class CardError(OSError):
    """卡不可用。只带 reason_code，不调内置错误类的 __init__（盒子上没有）。"""

    reason_code = "CARD_FULL"


def _card_error(reason):
    error = CardError()
    error.reason_code = reason
    return error


def empty_state():
    return {"round_at": None, "done_targets": [], "failures": [], "auth_locked": {}, "clock_set_day": None}


def _photo_id(meta):
    # "2026-12-18T09:00:41+08:00" -> "20261218090041_<相机号>_<预置位或0>"
    at = meta["captured_at"]
    stamp = at[0:4] + at[5:7] + at[8:10] + at[11:13] + at[14:16] + at[17:19]
    preset = meta.get("preset")
    return stamp + "_" + str(meta["camera_no"]) + "_" + str(preset if preset is not None else 0)


class PhotoWriter:
    def __init__(self, store, part_path):
        self.store = store
        self.part_path = part_path
        self.file = open(part_path, "wb")  # noqa: SIM115 - 边收边写，commit/abort 关
        self.hash = hashlib.sha256()
        self.size = 0

    def write(self, chunk):
        """写卡失败抛 CardError(CARD_FULL)，和相机那边 socket 的 OSError 分开。"""
        try:
            self.file.write(chunk)
        except OSError:
            raise _card_error("CARD_FULL") from None
        self.hash.update(chunk)
        self.size += len(chunk)

    def _close(self):
        file, self.file = self.file, None
        if file is not None:
            file.close()

    def abort(self):
        """出错路径上用：自己不抛错，part 一定删。"""
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            self._close()
        except OSError:
            pass
        self.store._remove(self.part_path)

    def commit(self, meta):
        """part -> q/<id>.jpg -> q/<id>.json.tmp -> q/<id>.json。完整性由调用方先核对。

        任何一步失败：删掉这张留下的所有文件，抛 CardError(CARD_FULL)；
        调用方记了失败，就不能再有一张照片被开机整理补回来。
        """
        store = self.store
        info = dict(meta)
        info["byte_size"] = self.size
        info["sha256"] = binascii.hexlify(self.hash.digest()).decode()
        if "tries" not in info:
            info["tries"] = 0
        photo_id = _photo_id(info)
        try:
            self._close()
            store._sync()
            store._move(self.part_path, store._q(photo_id, ".jpg"))
            store._write_json(store._q(photo_id, ".json"), info)
        except OSError:
            for path in (
                self.part_path,
                store._q(photo_id, ".jpg"),
                store._q(photo_id, ".json.tmp"),
                store._q(photo_id, ".json"),
            ):
                store._remove(path)
            raise _card_error("CARD_FULL") from None
        return photo_id


class CardStore:
    def __init__(self, root="/sd/cam", os_module=None):
        if os_module is None:
            import os as os_module  # noqa: PLC0415 - 测试可换
        self.os = os_module
        self.root = root
        self._part_no = 0

    # ---- 小工具 ----

    def _path(self, *parts):
        return "/".join((self.root,) + parts)

    def _q(self, photo_id, suffix):
        return self._path("q", photo_id + suffix)

    def _sync(self):
        sync = getattr(self.os, "sync", None)
        if callable(sync):
            sync()

    def _remove(self, path):
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            self.os.remove(path)
        except OSError:
            pass

    def _mkdir(self, path):
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            self.os.mkdir(path)
        except OSError:
            pass  # 已经有了；真建不出来，后面的写入会报错
        self.os.stat(path)

    def _list(self, path):
        try:
            return self.os.listdir(path)
        except OSError:
            return []

    def _move(self, source, target):
        self._remove(target)
        self.os.rename(source, target)

    def _write_json(self, path, value):
        temporary = path + ".tmp"
        with open(temporary, "w") as handle:
            handle.write(json.dumps(value))
        self._sync()
        self._move(temporary, path)
        self._sync()

    def _read_json(self, path):
        try:
            with open(path) as handle:
                value = json.loads(handle.read())
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    # ---- 开机整理 ----

    def recover(self):
        """删 tmp/ 全部；q/ 里缺 .json 或缺 .jpg 的删掉。改 .json 断在半路的从 .tmp 补回。"""
        try:
            self._mkdir(self.root)
            for name in ("tmp", "q", "done"):
                self._mkdir(self._path(name))
        except OSError:
            raise _card_error("CARD_FULL") from None
        for name in self._list(self._path("tmp")):
            self._remove(self._path("tmp", name))
        names = set(self._list(self._path("q")))
        for name in list(names):
            if not name.endswith(".json.tmp"):
                continue
            photo_id = name[:-9]
            json_name = photo_id + ".json"
            if (
                json_name not in names
                and photo_id + ".jpg" in names
                and self._read_json(self._path("q", name)) is not None
            ):
                try:
                    self.os.rename(self._path("q", name), self._path("q", json_name))
                    names.add(json_name)
                    continue
                except OSError:
                    pass
            self._remove(self._path("q", name))
        for name in names:
            if name.endswith(".jpg"):
                partner = name[:-4] + ".json"
            elif name.endswith(".json"):
                partner = name[:-5] + ".jpg"
            else:
                continue
            if partner not in names:
                self._remove(self._path("q", name))
            elif name.endswith(".json") and self._read_json(self._path("q", name)) is None:
                # 说明读不出来就领不了单：照片挪进 done/ 留给人看，不在 q/ 里一直挡着
                try:  # noqa: SIM105 - MicroPython 没有 contextlib
                    self.mark_sent(name[:-5])
                except OSError:
                    pass

    # ---- 拍照 ----

    def begin_photo(self):
        self._part_no += 1
        try:
            return PhotoWriter(self, self._path("tmp", str(self._part_no) + ".part"))
        except OSError:
            raise _card_error("CARD_FULL") from None

    def pending(self, limit=20):
        """q/ 里成对的照片，按 id 从旧到新。"""
        names = set(self._list(self._path("q")))
        ids = sorted(name[:-4] for name in names if name.endswith(".jpg") and name[:-4] + ".json" in names)
        result = []
        for photo_id in ids:
            if len(result) >= limit:
                break
            info = self._read_json(self._q(photo_id, ".json"))
            if info is not None:
                result.append((photo_id, info))
        return result

    def open_photo(self, photo_id):
        return open(self._q(photo_id, ".jpg"), "rb")

    def mark_sent(self, photo_id):
        """先挪照片再删 .json：断在中间只剩孤儿 .json，开机会删。"""
        day = self._path("done", photo_id[:8])
        self._mkdir(day)
        self._move(self._q(photo_id, ".jpg"), day + "/" + photo_id + ".jpg")
        self._remove(self._q(photo_id, ".json"))
        self._sync()

    def bump_tries(self, photo_id):
        path = self._q(photo_id, ".json")
        info = self._read_json(path)
        if info is None:
            raise _card_error("CARD_FULL")
        info["tries"] = int(info.get("tries") or 0) + 1
        self._write_json(path, info)
        return info["tries"]

    # ---- 空间 ----

    def ensure_space(self, free_bytes):
        """剩余 < 1GB 就整天删 done/ 里最旧的，直到够了或删光；删光仍 < 100MB 就不拍。q/ 不动。"""
        try:
            free = free_bytes()
            if free >= KEEP_FREE:
                return True
            days = sorted(
                name for name in self._list(self._path("done")) if len(name) == 8 and name.isdigit()
            )
            for day in days:
                self._drop_day(day)
                free = free_bytes()
                if free >= KEEP_FREE:
                    return True
            return free >= MIN_FREE
        except OSError:
            return False

    def _drop_day(self, day):
        folder = self._path("done", day)
        for name in self._list(folder):
            self._remove(folder + "/" + name)
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            self.os.rmdir(folder)
        except OSError:
            pass
        self._sync()

    # ---- 这一轮的进度 ----

    def load_state(self):
        path = self._path("state.json")
        state = self._read_json(path)
        if state is None:
            # 改名时断电，旧文件已删、新内容在临时文件里
            state = self._read_json(path + ".tmp")
        if state is None:
            return empty_state()
        result = empty_state()
        result.update(state)
        return result

    def save_state(self, state):
        try:
            self._write_json(self._path("state.json"), state)
        except OSError:
            raise _card_error("CARD_FULL") from None
