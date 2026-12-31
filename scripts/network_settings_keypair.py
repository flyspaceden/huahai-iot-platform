#!/usr/bin/env python3
"""装机用：生成盒子联网设置的 WiFi 密码钥匙对（RSA-3072）。

用法：
  python scripts/network_settings_keypair.py --private <路径> --public <路径>

- 私钥只给收图服务读（文件权限 0600，属主是运行本脚本的账号）；公钥给农事接口。
- 任何一个目标文件已存在就报错退出（退出码 1），不覆盖：换了钥匙，旧密文就再也解不开。
- 只输出文件路径，不输出任何钥匙内容。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _write_new(path: Path, data: bytes, mode: int) -> None:
    # O_EXCL：检查和创建是一步，也不会跟着符号链接写到别处
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def create_keypair(private: Path, public: Path) -> None:
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
    )

    for path in (private, public):
        if os.path.lexists(path):
            raise FileExistsError(f"文件已存在，不覆盖：{path}")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    _write_new(private, key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()), 0o600)
    try:
        _write_new(
            public,
            key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
            0o644,
        )
    except BaseException:
        private.unlink(missing_ok=True)  # 不留半对钥匙
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成盒子联网设置的钥匙对")
    parser.add_argument("--private", type=Path, required=True, help="私钥文件路径（必须不存在）")
    parser.add_argument("--public", type=Path, required=True, help="公钥文件路径（必须不存在）")
    args = parser.parse_args(argv)
    try:
        create_keypair(args.private, args.public)
    except OSError as error:
        print(f"生成钥匙失败：{error}", file=sys.stderr)
        return 1
    print(args.private)
    print(args.public)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
