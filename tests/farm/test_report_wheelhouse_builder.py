import hashlib
import tarfile

import pytest

from scripts.build_report_wheelhouse_candidate import build


def make_fixture(tmp_path):
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    rows = []
    for index in range(36):
        filename = f"sample{index:02}-1.0-py3-none-any.whl"
        data = f"合成{index}".encode()
        (wheelhouse / filename).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        rows.append(f"{filename}\t{digest}\thttps://files.pythonhosted.org/{filename}\n")
    manifest = tmp_path / "manifest.tsv"
    manifest.write_text("".join(rows))
    return wheelhouse, manifest


def test_candidate_archive_is_reproducible_and_never_overwrites(tmp_path):
    wheelhouse, manifest = make_fixture(tmp_path)
    first, second = tmp_path / "first.tar.gz", tmp_path / "second.tar.gz"
    digest = build(manifest, wheelhouse, first)
    assert build(manifest, wheelhouse, second) == digest
    assert first.read_bytes() == second.read_bytes()
    with tarfile.open(first, "r:gz") as archive:
        names = archive.getnames()
        assert len(names) == 38
        assert "wheelhouse/SHA256SUMS" in names
    with pytest.raises(FileExistsError):
        build(manifest, wheelhouse, first)
    assert hashlib.sha256(first.read_bytes()).hexdigest() == digest


def test_candidate_archive_rejects_tampered_or_missing_wheels(tmp_path):
    wheelhouse, manifest = make_fixture(tmp_path)
    wheel = wheelhouse / "sample00-1.0-py3-none-any.whl"
    output = tmp_path / "bad.tar.gz"
    wheel.write_bytes(b"changed")
    with pytest.raises(ValueError, match="哈希"):
        build(manifest, wheelhouse, output)
    assert not output.exists()
    wheel.unlink()
    with pytest.raises(ValueError, match="不存在"):
        build(manifest, wheelhouse, output)
    assert not output.exists()
