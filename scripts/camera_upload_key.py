#!/usr/bin/env python3
"""装机用（root 运行）：由设备钥匙派生“上传专用钥匙”，装进收图服务的钥匙目录。

用法：
  python scripts/camera_upload_key.py --control-dir <设备钥匙目录> --camera-dir <上传专用钥匙目录> \
      --owner huahai-camera-intake <盒子编号>

- 已有相同内容的文件算成功；内容不同就报错退出（退出码 1），不覆盖。
- 只输出装好的文件路径，不输出任何钥匙内容。
"""

from __future__ import annotations

import argparse
import hmac
import os
import pwd
import stat
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from huahai_iot.gateway_onboarding_service import control_key
from huahai_iot_farm.camera_signing import derive_upload_key


def install_upload_key(
    control_dir: Path, camera_dir: Path, node: str, *, owner_uid: int | None = None
) -> Path:
    # control_key 会核对盒子编号、目录和文件的属主与权限、钥匙格式
    upload_key = derive_upload_key(bytes.fromhex(control_key(control_dir, node))).hex()
    root = Path(camera_dir)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("CAMERA_DIRECTORY_INVALID")
    # 收图服务要求目录和文件都属于它自己，属主不对时装了也读不了
    if info.st_uid != (os.geteuid() if owner_uid is None else owner_uid):
        raise ValueError("CAMERA_DIRECTORY_OWNER_INVALID")
    path = root / (node + ".key")
    fd, name = tempfile.mkstemp(dir=root, prefix=".camera-key-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(upload_key)
            stream.flush()
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            os.fsync(stream.fileno())
        with suppress(FileExistsError):
            os.link(name, path, follow_symlinks=False)
    finally:
        os.unlink(name)
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    # 不管是刚装的还是原来就有的，都按收图服务读取的同一套要求核对一遍
    try:
        installed = control_key(root, node)
    except ValueError:
        raise ValueError("UPLOAD_KEY_FILE_INVALID") from None
    if not hmac.compare_digest(installed, upload_key):
        raise ValueError("UPLOAD_KEY_CONFLICT")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="派生并安装摄像头上传专用钥匙")
    parser.add_argument("--control-dir", type=Path, required=True)
    parser.add_argument("--camera-dir", type=Path, required=True)
    parser.add_argument("--owner", required=True, help="收图服务系统账号")
    parser.add_argument("node")
    args = parser.parse_args()
    try:
        owner_uid = pwd.getpwnam(args.owner).pw_uid
    except KeyError:
        print("OWNER_NOT_FOUND", file=sys.stderr)
        return 1
    try:
        path = install_upload_key(args.control_dir, args.camera_dir, args.node, owner_uid=owner_uid)
    except (OSError, ValueError) as error:
        print(f"装钥匙失败：{error}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
