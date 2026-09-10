"""Export the complete seven-member receiver source dependency closure."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "mqtt_certificate_ssh_entry.sh",
    "mqtt_certificate_receive_wrapper.sh",
    "receive_mqtt_certificate.py",
    "mqtt_certificate_rotation.py",
    "mqtt_certificate_broker.py",
    "mqtt_image_identity.py",
    "validate_mqtt_certificate.py",
)


def build(revision: str, destination: Path):
    if not re.fullmatch(r"[0-9a-f]{7,40}", revision):
        raise ValueError("Specify a reviewed Git commit hash, not a branch or path")
    sha = (
        subprocess.check_output(["git", "rev-parse", "--verify", revision + "^{commit}"], cwd=ROOT)
        .decode()
        .strip()
    )
    sources = {
        name: subprocess.check_output(["git", "show", sha + ":scripts/" + name], cwd=ROOT) for name in FILES
    }
    manifest = {name: hashlib.sha256(value).hexdigest() for name, value in sorted(sources.items())}
    buffer = io.BytesIO()
    with (
        gzip.GzipFile(filename="", fileobj=buffer, mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive,
    ):
        for name, content in sorted(sources.items()):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.mode = 0o755 if name.endswith(".sh") else 0o644
            member.uid = member.gid = member.mtime = 0
            archive.addfile(member, io.BytesIO(content))
    payload = buffer.getvalue()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        members = archive.getmembers()
        if len(members) != len(FILES) or {m.name for m in members} != set(FILES):
            raise ValueError("Unexpected archive members")
        for member in members:
            if (
                not member.isfile()
                or hashlib.sha256(archive.extractfile(member).read()).hexdigest() != manifest[member.name]
            ):
                raise ValueError("Archive content mismatch")
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    result = {
        "revision": sha,
        "members": len(FILES),
        "archive_sha256": hashlib.sha256(payload).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    for name, content in (
        ("receiver.tar.gz", payload),
        ("manifest.json", manifest_bytes),
        ("provenance.json", (json.dumps(result, indent=2) + "\n").encode()),
    ):
        with (destination / name).open("xb") as stream:
            stream.write(content)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.revision, args.output)))


if __name__ == "__main__":
    main()
