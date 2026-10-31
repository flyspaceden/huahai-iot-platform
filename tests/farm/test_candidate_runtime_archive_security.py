import io
import subprocess
import tarfile

import pytest

from scripts.validate_candidate_runtime_archives import validate


def make_archive(path, entries):
    with tarfile.open(path, "w:gz") as archive:
        for name, kind, target in entries:
            entry = tarfile.TarInfo(name)
            entry.mode = 0o755 if kind == "dir" else 0o644
            if kind == "file":
                data = target.encode()
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
            else:
                entry.type = {"dir": tarfile.DIRTYPE, "sym": tarfile.SYMTYPE,
                              "hard": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE}[kind]
                entry.linkname = target
                archive.addfile(entry)


def test_internal_symlink_chain_and_hardlink_can_be_extracted(tmp_path):
    archive = tmp_path / "safe.tar.gz"
    make_archive(archive, [("python", "dir", ""), ("python/bin", "dir", ""),
                           ("python/bin/python3.12", "file", "synthetic"),
                           ("python/bin/python3", "sym", "python3.12"),
                           ("python/bin/python", "sym", "python3"),
                           ("python/bin/copy", "hard", "python/bin/python3.12")])
    validate(str(archive), "python")
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(tmp_path)], check=True)
    assert (tmp_path / "python/bin/python").read_text() == "synthetic"
    assert (tmp_path / "python/bin/copy").read_text() == "synthetic"


@pytest.mark.parametrize("entries", [
    [("python/../escape", "file", "x")],
    [("/python/escape", "file", "x")],
    [("python/link", "sym", "../../escape")],
    [("python/link", "sym", "/tmp/escape")],
    [("python/one", "sym", "two"), ("python/two", "sym", "../escape")],
    [("python/one", "sym", "two"), ("python/two", "sym", "one")],
    [("python/dir", "sym", "safe"), ("python/dir/file", "file", "x")],
    [("python/file", "file", "x"), ("python/file/nested", "file", "y")],
    [("python/file/", "file", "x")],
    [("python/file/.", "file", "x")],
    [("python/copy", "hard", "/etc/passwd")],
    [("python/file", "file", "x"), ("python/copy", "hard", "python/file/.")],
    [("python/file", "file", "x"), ("python/copy", "hard", "python/file/")],
    [("python/copy", "hard", "python/file"), ("python/file", "file", "x")],
    [("python/copy", "hard", "python/sub/../file"), ("python/file", "file", "x")],
    [("python/link", "sym", "file"), ("python/file", "file", "x"),
     ("python/copy", "hard", "python/link")],
    [("python/file", "file", "x"), ("python/file", "file", "y")],
    [("python/fifo", "fifo", "")],
])
def test_candidate_runtime_archive_rejects_escape_and_link_attacks(tmp_path, entries):
    archive = tmp_path / "unsafe.tar.gz"
    make_archive(archive, entries)
    with pytest.raises(ValueError):
        validate(str(archive), "python")
