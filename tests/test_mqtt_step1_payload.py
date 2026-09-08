import importlib.util
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("step1_builder", ROOT / "scripts/build_mqtt_step1_payload.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_exact_server_only_members_without_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.subprocess, "check_output", lambda argv, **_: ("# " + argv[-1]).encode())
    manifest = builder.build("a" * 40, tmp_path / "package")
    assert len(manifest["members"]) == 28
    assert not any(
        name.startswith(("admin-web/", "dashboard/")) or "certificate-sync" in name
        for name in manifest["members"]
    )
    with tarfile.open(tmp_path / "package/payload.tar.gz") as archive:
        entries = archive.getmembers()
        assert len(entries) == 28
        assert all(
            entry.isfile() and not entry.pax_headers and not entry.name.startswith("._") for entry in entries
        )


def test_only_explicit_full_sha_and_fresh_directory(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        builder.build("main", tmp_path / "package")
    monkeypatch.setattr(builder.subprocess, "check_output", lambda *_, **__: b"# fixed")
    with pytest.raises(FileExistsError):
        builder.build("a" * 40, tmp_path)
