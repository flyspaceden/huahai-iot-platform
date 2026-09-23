"""Guarded phase-1 screen runtime overlay; does not enable screens or SMS."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import install_sensor_runtime_release as runtime_release

STAGE = Path("/data/releases/huahai-screens-20260923")
MANIFEST = STAGE / "runtime-phase1-manifest.json"
MANIFEST_SHA256 = "1bbaae0e711376f6a74c33cf0e6788ca270b2f0301974e67ddefa68b2c234af0"
REVIEW_ARCHIVE_SHA256 = "298bde512b84b2d6525099210295b843dda9276f91babb01b6a00fcf85c610c4"
MIGRATION_LOG_SHA256 = "1b92ad8ab5aeabc416e59bcaa1c54475592caf74bbff6d806e3b7b6df9dd87b5"
DATABASE_BACKUP_SHA256 = "6a0c3de37012ba5fba5c140bcd916911515838105ad11b145b64603f50fa82b2"
PRIOR_BACKUP = Path("/data/backups/huahai-screens-pilot-20260923T024445Z")
RUNTIME_BACKUP = Path("/data/backups/huahai-screens-runtime-phase1-20260923T0320Z")
RUNTIME_FILES = frozenset(
    (
        "src/huahai_iot/api.py",
        "src/huahai_iot/config.py",
        "src/huahai_iot_admin/api.py",
        "src/huahai_iot_admin/production.py",
        "src/huahai_iot_admin/postgres_repository.py",
        "src/huahai_iot_admin/models.py",
        "src/huahai_iot_admin/iam_management.py",
        "src/huahai_iot_admin/phone_api.py",
        "src/huahai_iot_admin/phone_auth.py",
        "src/huahai_iot_admin/phone_iam.py",
        "src/huahai_iot_admin/phone_runtime.py",
        "src/huahai_iot_admin/screens.py",
        "src/huahai_iot_admin/screens_channels.py",
        "src/huahai_iot_admin/screens_repository.py",
    )
)


def digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise runtime_release.ReleaseError("REQUIRED_FILE_MISSING")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def env_values(*paths: Path) -> dict[str, str]:
    values = {}
    for path in paths:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"')
    return values


def preflight() -> None:
    checks = (
        (STAGE / "candidate-review.tar.gz", REVIEW_ARCHIVE_SHA256),
        (MANIFEST, MANIFEST_SHA256),
        (PRIOR_BACKUP / "migration-apply.log", MIGRATION_LOG_SHA256),
        (PRIOR_BACKUP / "huahai_iot.dump", DATABASE_BACKUP_SHA256),
    )
    for path, expected in checks:
        if digest(path) != expected:
            raise runtime_release.ReleaseError("RELEASE_EVIDENCE_MISMATCH")
    feature_env = Path("/etc/huahai-sensor-config/feature.env")
    admin_env = env_values(
        Path("/etc/huahai-iot-admin/admin.env"),
        Path("/etc/huahai-iot-admin/document-vision.env"),
        feature_env,
    )
    public_env = env_values(Path("/opt/huahai-iot-platform/deploy/.env"), feature_env)
    if admin_env.get("HUAHAI_PHONE_CONFIG_FILE") or admin_env.get("HUAI_SCREENS_ENABLED") == "true":
        raise runtime_release.ReleaseError("SCREEN_NOT_DORMANT")
    if public_env.get("HUAI_PUBLIC_DASHBOARD_ENABLED") == "false":
        raise runtime_release.ReleaseError("LEGACY_SCREEN_ALREADY_DISABLED")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        preflight()
        runtime_release.SERVICES = ("huahai-iot.service", "huahai-iot-admin.service")
        runtime_release.TIMERS = ()
        runtime_release.ONESHOTS = ()
        config = runtime_release.ReleaseConfig(
            stage_src=STAGE / "unpacked/src",
            backup_dir=RUNTIME_BACKUP,
            manifest=MANIFEST,
            manifest_sha256=MANIFEST_SHA256,
            required_paths=RUNTIME_FILES,
        )
        print(json.dumps(runtime_release.install(config, apply=args.apply), sort_keys=True))
        return 0
    except runtime_release.ReleaseError as error:
        print(json.dumps({"status": error.status, "reason": error.code}, sort_keys=True))
        return 3 if error.status == "REQUIRES_ATTENTION" else 2


if __name__ == "__main__":
    sys.exit(main())
