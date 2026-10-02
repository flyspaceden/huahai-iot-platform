"""Register a verified public first-install bundle; release must already be reviewed."""

import argparse
import base64
import hashlib
import json
from pathlib import Path

from psycopg.types.json import Jsonb

from huahai_iot.gateway_onboarding_service import install_digest, validate_install_files
from huahai_iot.runtime import postgres_connection_factory


def load_bundle(root):
    root = Path(root).resolve(strict=True)
    manifest = json.loads((root / "manifest.json").read_bytes())
    if (
        manifest["target_hardware"] != "ED1-V2"
        or manifest["vendor_firmware_min"] != "2.1.6"
        or manifest["vendor_firmware_max"] != "2.1.6"
    ):
        raise ValueError("Reviewed V2.1.6 profile required")
    entries = []
    for section, prefix in [
        ("root", ""),
        ("support", "ed1/support/"),
        ("apps/candidate", "ed1/apps/candidate/"),
    ]:
        folder = root / section
        for file in sorted(folder.rglob("*")):
            if file.is_dir():
                continue
            if file.is_symlink():
                raise ValueError("Symlink rejected")
            rel = file.relative_to(folder).as_posix()
            if section == "root" and rel == "config.example.py":
                continue
            raw = file.read_bytes()
            entries.append(
                dict(
                    path=prefix + rel,
                    size=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(),
                    body_b64=base64.b64encode(raw).decode(),
                )
            )
    raw = (root / "manifest.json").read_bytes()
    entries.append(
        dict(
            path="ed1/manifest.json",
            size=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            body_b64=base64.b64encode(raw).decode(),
        )
    )
    validate_install_files(entries)
    by_path = {i["path"]: i for i in entries}
    for item in manifest["files"]:
        candidate = by_path["ed1/apps/candidate/" + item["path"]]
        if (candidate["size"], candidate["sha256"]) != (item["size"], item["sha256"]):
            raise ValueError("Application manifest mismatch")
    digest = hashlib.sha256(raw).hexdigest()
    manifest["package_sha256"] = digest
    manifest["template_sha256"] = hashlib.sha256((root / "root/config.example.py").read_bytes()).hexdigest()
    manifest["allowed_factory_main_sha256"] = []
    manifest["install_sha256"] = install_digest(manifest, entries)
    return manifest, entries, digest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle-dir", required=True)
    p.add_argument("--dsn", required=True)
    p.add_argument("--password-file", required=True)
    p.add_argument("--factory-main-sha256", action="append", default=[])
    p.add_argument("--reviewed-install-sha256")
    p.add_argument("--review-evidence-sha256")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    manifest, files, digest = load_bundle(a.bundle_dir)
    import re

    if any(not re.fullmatch(r"[0-9a-f]{64}", v) for v in a.factory_main_sha256):
        raise ValueError("Factory main hash invalid")
    manifest["allowed_factory_main_sha256"] = a.factory_main_sha256
    manifest["package_sha256"] = digest
    manifest["install_sha256"] = install_digest(manifest, files)
    if a.apply and (
        a.reviewed_install_sha256 != manifest["install_sha256"]
        or not a.review_evidence_sha256
        or not re.fullmatch(r"[0-9a-f]{64}", a.review_evidence_sha256)
    ):
        raise ValueError("Complete installer hash and separate review evidence are required")
    manifest["review_evidence_sha256"] = a.review_evidence_sha256
    print("INSTALL_SHA256", manifest["install_sha256"])
    connect = postgres_connection_factory(a.dsn, a.password_file)
    with connect() as conn:
        conn.execute(
            "SELECT operator_rpc.gateway_install_bundle_register(%s,%s,%s)",
            (Jsonb(manifest), Jsonb(files), a.apply),
        ).fetchone()
    print("REGISTERED" if a.apply else "VERIFIED_NOT_REGISTERED")


if __name__ == "__main__":
    main()
