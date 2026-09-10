import importlib.util
import json
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/build_mqtt_certificate_payload.py"
spec = importlib.util.spec_from_file_location("certificate_payload_builder", SCRIPT)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def fake_git(argv, **_):
    if argv[1] == "rev-parse":
        return ("a" * 40 + "\n").encode()
    return ("# committed " + argv[-1]).encode()


def test_exact_members_and_reproducible_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.subprocess, "check_output", fake_git)
    first, second = tmp_path / "first", tmp_path / "second"
    result = builder.build("aaaaaaa", first)
    assert builder.build("aaaaaaa", second) == result
    assert (first / "receiver.tar.gz").read_bytes() == (second / "receiver.tar.gz").read_bytes()
    with tarfile.open(first / "receiver.tar.gz") as archive:
        members = archive.getmembers()
        assert len(members) == 7
        assert "mqtt_image_identity.py" in {m.name for m in members}
        assert all(m.isfile() and not m.name.startswith("._") and not m.pax_headers for m in members)
    assert set(json.loads((first / "manifest.json").read_text())) == set(builder.FILES)


def test_existing_artifact_is_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.subprocess, "check_output", fake_git)
    with pytest.raises(FileExistsError):
        builder.build("aaaaaaa", tmp_path)


@pytest.mark.parametrize("bad", ["main", "--help", "../secrets", "aaaaaaa; pwd"])
def test_requires_explicit_commit(tmp_path, bad):
    with pytest.raises(ValueError):
        builder.build(bad, tmp_path / "output")
