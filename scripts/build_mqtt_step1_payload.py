"""Deterministic exact-member step-1 archive; excludes all secrets and websites."""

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
CODE = tuple(
    "src/huahai_iot/" + name + ".py"
    for name in (
        "mqtt_identity",
        "mqtt_identity_expiry",
        "mqtt_ingest",
        "mqtt_payload_adapter",
        "mqtt_provision_worker",
        "mqtt_rate_limit",
        "mqtt_storage",
        "runtime",
        "config",
    )
) + tuple("src/huahai_iot_admin/" + name + ".py" for name in ("api", "mqtt_admin", "mqtt_admin_repository"))
SQL = tuple(
    "sql/postgresql/mqtt/" + name
    for name in (
        "001_mqtt_ingress.sql",
        "002_rate_limit.sql",
        "003_identity_lifecycle.sql",
        "004_receipt_delivery.sql",
        "005_admin_requests.sql",
        "006_request_approval.sql",
    )
)
UNITS = tuple(
    "deploy/mqtt/" + name
    for name in (
        "huahai-mqtt-ingest.service",
        "huahai-mqtt-provision.service",
        "huahai-mqtt-provision.timer",
        "huahai-mqtt-expiry.service",
        "huahai-mqtt-expiry.timer",
    )
)
MEMBERS = (
    CODE
    + SQL
    + UNITS
    + (
        "scripts/apply_mqtt_migrations.py",
        "scripts/bootstrap_mqtt_service_identities.py",
        "deploy/mqtt/compose.step1.yaml",
        "deploy/mqtt/mosquitto-step1.conf",
        "deploy/mqtt-requirements.lock",
    )
)


def build(revision, output):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Full frozen commit required")
    sources = {
        name: subprocess.check_output(["git", "show", revision + ":" + name], cwd=ROOT)
        for name in sorted(MEMBERS)
    }
    data = io.BytesIO()
    with (
        gzip.GzipFile(filename="", fileobj=data, mode="wb", mtime=0) as stream,
        tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive,
    ):
        for name, raw in sources.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(raw), 0o644
            archive.addfile(info, io.BytesIO(raw))
    archive_bytes = data.getvalue()
    manifest = {
        "sha256": hashlib.sha256(archive_bytes).hexdigest(),
        "members": {name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()},
    }
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        members = archive.getmembers()
        if len(members) != len(MEMBERS) or {m.name for m in members} != set(MEMBERS):
            raise ValueError("Extra or missing archive members")
        for item in members:
            if (
                not item.isfile()
                or hashlib.sha256(archive.extractfile(item).read()).hexdigest()
                != manifest["members"][item.name]
            ):
                raise ValueError("Archive content mismatch")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    for name, raw in (
        ("payload.tar.gz", archive_bytes),
        ("payload-freeze.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()),
    ):
        with (output / name).open("xb") as stream:
            stream.write(raw)
    print(json.dumps({"revision": revision, "members": len(MEMBERS), "sha256": manifest["sha256"]}))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.revision, args.output)
