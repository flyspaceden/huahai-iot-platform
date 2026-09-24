"""Build the credential-free ED1 V2 boot handoff with UTF-8 ZIP filenames."""

import hashlib
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

SOURCE = Path(__file__).resolve().parents[2] / "交付/ED1-V2-开机切换-20260924"
OUTPUT = SOURCE.parent / "ED1-V2-开机切换包-20260924.zip"
EXPECTED = {
    "app_slots_v101.py": "be46a74b7a9f685274c2ee6b48de6ee192a12a40502ba5f47a3bd84c15e679e2",
    "config_store_v101.py": "e0c8151c497daf0a1cdc17f98e9451472fba6ab4ab1c46af43a1cf7255a51f28",
    "ED1-V2-开机切换.py": "5f1ca0c762ce82f6ec9dc5b1d18fd71728e517be65d1a398b30d9ceb8caed579",
    "ED1-V2-回退V1.py": "7658b016f2925557b01695eb77afe6ca60601aeb14f9051839d7c9f5e5f46b4d",
    "安装说明.md": "4703f716a2e52b7e4966f2de97e26f727493c0194591795820c571a398b714eb",
}


def build():
    if OUTPUT.exists() or OUTPUT.is_symlink():
        raise ValueError("OUTPUT_ALREADY_EXISTS")
    names = set(EXPECTED)
    if {item.name for item in SOURCE.iterdir()} != names:
        raise ValueError("HANDOFF_FILE_SET_CHANGED")
    files = {}
    for name in names:
        target = SOURCE / name
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 128 * 1024:
            raise ValueError("HANDOFF_FILE_INVALID:" + name)
        files[name] = target.read_bytes()
        if hashlib.sha256(files[name]).hexdigest() != EXPECTED[name]:
            raise ValueError("HANDOFF_FILE_HASH_CHANGED:" + name)
    with OUTPUT.open("xb") as stream, ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for name in sorted(files):
            archive.writestr(SOURCE.name + "/" + name, files[name])
    with ZipFile(OUTPUT) as archive:
        infos = archive.infolist()
        if {item.filename for item in infos} != {SOURCE.name + "/" + name for name in names}:
            raise ValueError("ZIP_MEMBER_SET_CHANGED")
        if any(not item.flag_bits & 0x800 for item in infos):
            raise ValueError("ZIP_UTF8_FLAG_MISSING")
        for name, data in files.items():
            if archive.read(SOURCE.name + "/" + name) != data:
                raise ValueError("ZIP_CONTENT_CHANGED")
    print("ED1_V2_BOOT_HANDOFF_READY", OUTPUT, hashlib.sha256(OUTPUT.read_bytes()).hexdigest())


if __name__ == "__main__":
    build()
