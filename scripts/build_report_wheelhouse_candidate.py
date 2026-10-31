#!/usr/bin/env python3
"""Build the offline candidate archive from already downloaded, pinned wheels."""

import argparse
import gzip
import hashlib
import io
import os
import re
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

MANIFEST = Path(__file__).resolve().parents[1] / "deploy/farm/report-runtime-wheelhouse.candidate.tsv"


def build(manifest: Path, wheelhouse: Path, output: Path) -> str:
    entries = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        filename, digest, url = line.split("\t")
        parsed = urlsplit(url)
        if (
            Path(filename).name != filename
            or not filename.endswith(".whl")
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or parsed.scheme != "https"
            or parsed.netloc != "files.pythonhosted.org"
            or parsed.path.rsplit("/", 1)[-1] != filename
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("轮子清单无效")
        path = wheelhouse / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError("轮子不存在或是符号链接")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("轮子哈希不一致")
        entries.append((filename, digest, data))
    entries.sort()
    if len(entries) != 36 or len({name for name, _, _ in entries}) != 36:
        raise ValueError("轮子清单数量不正确")

    sums = "".join(f"{digest}  {name}\n" for name, digest, _ in entries).encode()
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".wheelhouse-", delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            with (
                gzip.GzipFile(filename="", mode="wb", fileobj=tmp, mtime=0) as zipped,
                tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as archive,
            ):
                def add(name: str, data: bytes, mode: int = 0o644, kind: bytes = tarfile.REGTYPE) -> None:
                    info = tarfile.TarInfo(name)
                    info.size, info.mode, info.mtime = len(data), mode, 0
                    info.uid = info.gid = 0
                    info.uname = info.gname = "root"
                    info.type = kind
                    archive.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)

                add("wheelhouse/", b"", 0o755, tarfile.DIRTYPE)
                add("wheelhouse/SHA256SUMS", sums)
                for name, _, data in entries:
                    add("wheelhouse/" + name, data)
            tmp.flush()
            digest = hashlib.sha256(temp.read_bytes()).hexdigest()
            os.link(temp, output)
            return digest
        finally:
            temp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("wheelhouse", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build(MANIFEST, args.wheelhouse, args.output))


if __name__ == "__main__":
    main()
