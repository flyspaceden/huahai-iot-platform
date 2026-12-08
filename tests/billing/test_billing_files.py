"""收费服务受保护文件读取：只认属主本人、0600 或更严、非空的普通文件。"""

import os

import pytest

from huahai_billing.files import read_protected, read_token


def write(path, content, mode=0o600):
    path.write_bytes(content)
    os.chmod(path, mode)
    return str(path)


def test_rejects_unprotected_files(tmp_path):
    good = write(tmp_path / "good", b"secret-value")
    link = tmp_path / "link"
    link.symlink_to(good)
    for bad in (
        write(tmp_path / "open", b"secret-value", 0o644),
        str(link),
        "relative/file",
        write(tmp_path / "empty", b""),
    ):
        with pytest.raises(ValueError) as caught:
            read_protected(bad)
        assert str(tmp_path) not in str(caught.value)


def test_reads_owner_only_file(tmp_path):
    assert read_protected(write(tmp_path / "good", b"secret-value")) == b"secret-value"


def test_read_token_requires_32_to_256_non_space_characters(tmp_path):
    assert read_token(write(tmp_path / "ok", b"  " + b"a" * 32 + b"\n")) == "a" * 32
    for content in (b"a" * 20 + b" " + b"a" * 20, b"a" * 31):
        with pytest.raises(ValueError):
            read_token(write(tmp_path / "bad", content))
