"""生成只读审查包；不连接服务器、不签发凭据、不执行迁移。"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = (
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
MIGRATIONS = (
    "sql/postgresql/screens/000_iam_isolation.sql",
    "sql/postgresql/screens/001_screens.sql",
    "sql/postgresql/screens/002_channel_trend_summary.sql",
    "sql/postgresql/phone_auth/001_phone_auth.sql",
)
EXPECTED_ONLINE_SHA256 = {
    "src/huahai_iot/api.py": "16f63d6253d6b37ddc56647b7657b8412c7c3d605ff0b4d52b91bfc93a6688d8",
    "src/huahai_iot/config.py": "f9ce8b33dd732676402d4747814361d18b9fe6f8d82b174771d0af0366af59b2",
    "src/huahai_iot_admin/api.py": "0b56be6319d8799db58ae81926d0cbab8d0f45b1b86b713f7fba4dbb7e0c8d42",
    "src/huahai_iot_admin/production.py": "133a108cf04de40f27a75b462ab2dfd5ab108313cc7bd4382cca134fc744673e",
    "src/huahai_iot_admin/postgres_repository.py": (
        "21496c973323f4d4ab5468afa33dbce9f" "766b2c01397b30855689064d989cacc"
    ),
    "src/huahai_iot_admin/models.py": "acc31db077326732ce43ef74f94b3013bc5c25ced6b7db36d74c6629f25aab49",
    "src/huahai_iot_admin/iam_management.py": (
        "76c09a86b1814b3280e6db6f6cd6562a4" "203aa5f4bf3195545be3fd1360a0f02"
    ),
}
EXPECTED_NGINX_SHA256 = {
    "edge_admin_globals": "b233f424529d42ab7db51b2aceea7a5a127500b3fe9792333f110b27360fd8fa",
    "iot_admin_route_map": "1cde14a7c1d6252b6129e5ebe70c93d0d22fc3d739d54a0bebfee6a087539d03",
    "website_public_api": "8738ea4837b511e36b961ef32fc90d08315fd92f8cec1a58a83c89a53b74b4c2",
    "website_screen_gate": "f8d10731c17ad03f12e7ac4339df97d59a9f48412ca20f242c403d2d2ad19c0b",
}
ROUTE_MAP = re.compile(
    r'^map "\$request_method:\$uri" \$huahai_admin_route_allowed \{[\s\S]*?^\}', re.MULTILINE
)
ALLOWED_PUBLIC_READS = (
    "location = /api/iot/v1/dashboard/stream {",
    "location = /api/iot/v1/dashboard/overview {",
    "location = /api/iot/v1/stations {",
)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read_regular(path: Path, *, max_bytes: int = 5_000_000) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > max_bytes:
        raise ValueError(f"REVIEW_SOURCE_INVALID:{path}")
    return path.read_bytes()


def replace_admin_map(live: str, reviewed: str) -> str:
    target = ROUTE_MAP.search(live)
    source = ROUTE_MAP.search(reviewed)
    if target is None or source is None or len(ROUTE_MAP.findall(live)) != 1:
        raise ValueError("ADMIN_ROUTE_MAP_SHAPE_CHANGED")
    old_entries = set(re.findall(r'"~\^[^\n]+?"\s+1;', target.group()))
    new_entries = set(re.findall(r'"~\^[^\n]+?"\s+1;', source.group()))
    if len(old_entries) != 151 or len(new_entries) != 175:
        raise ValueError("ADMIN_ROUTE_COUNT_CHANGED")
    removed = old_entries - new_entries
    if removed and not all("/aquaculture-real/" in item for item in removed):
        raise ValueError("EXISTING_ADMIN_ROUTE_REMOVED")
    if len(new_entries - old_entries) not in {24, 25}:
        raise ValueError("NEW_ADMIN_ROUTE_COUNT_CHANGED")
    return live[: target.start()] + source.group() + live[target.end() :]


def close_public_reads(live: str) -> str:
    lines = live.splitlines(keepends=True)
    output: list[str] = []
    changed = 0
    pos = 0
    while pos < len(lines):
        head = lines[pos].strip()
        if head in ALLOWED_PUBLIC_READS or head.startswith('location ~ "^/api/iot/v1/stations/'):
            end = pos + 1
            while end < len(lines) and lines[end].strip() != "}":
                end += 1
            if end == len(lines):
                raise ValueError("PUBLIC_LOCATION_UNCLOSED")
            output.append(lines[pos].rstrip("\r\n") + " return 404; }\n")
            changed += 1
            pos = end + 1
        else:
            output.append(lines[pos])
            pos += 1
    if changed != 4 or "location = /api/iot/v1/metrics {" not in live:
        raise ValueError("PUBLIC_ROUTE_SHAPE_CHANGED")
    return "".join(output)


def redirect_legacy_screen(live: str) -> str:
    expected = (
        "location = /screen-login {",
        "location = /screen {",
        "location = /screen-v2 {",
        "location ^~ /screen/ {",
        "location ^~ /screen-v2/ {",
    )
    if any(live.count(item) != 1 for item in expected):
        raise ValueError("SCREEN_GATE_SHAPE_CHANGED")
    return "\n".join(
        [
            "# 在新鉴权入口验证通过后，以精确旧路径替换原共享口令页面。",
            "location = /screen-login { return 302 https://iot-admin.huahainongke.com/screens; }",
            "location = /screen { return 302 https://iot-admin.huahainongke.com/screens; }",
            "location = /screen-v2 { return 302 https://iot-admin.huahainongke.com/screens; }",
            "location ^~ /screen/ { return 302 https://iot-admin.huahainongke.com/screens; }",
            "location ^~ /screen-v2/ { return 302 https://iot-admin.huahainongke.com/screens; }",
            # 旧静态副本及 webroot 内的历史备份目录不经过共享口令门禁。
            (
                "location ~ ^/(?:screen-api|screen[.]old[^/]*|screen[.]before[^/]*|"
                "[.]screen[^/]*|[.]eight-previous-screen[^/]*)(?:/|$) { return 404; }"
            ),
            "",
        ]
    )


def build(
    audit: Path,
    destination: Path,
    *,
    template_state: str,
    template_observed_at_utc: str,
    sign_user_accepted: bool,
) -> tuple[Path, dict[str, object]]:
    if destination.exists():
        raise ValueError("DESTINATION_EXISTS")
    if template_state not in {"PENDING", "APPROVED"}:
        raise ValueError("TEMPLATE_STATE_INVALID")
    observed_at = datetime.fromisoformat(template_observed_at_utc)
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("TEMPLATE_OBSERVATION_TIME_INVALID")
    files = {name: read_regular(ROOT / name) for name in RUNTIME_FILES + MIGRATIONS}
    static_root = ROOT / "admin-web/dist/api"
    static_files = sorted(path for path in static_root.rglob("*") if path.is_file())
    if not static_files or not (static_root / "index.html").is_file():
        raise ValueError("API_STATIC_BUILD_MISSING")
    for path in static_files:
        name = path.relative_to(ROOT).as_posix()
        files[name] = read_regular(path)
    audited = {
        "edge_admin_globals": audit / "edge-globals.conf",
        "iot_admin_route_map": audit / "relay-route-map.conf",
        "website_public_api": audit / "public-api.conf",
        "website_screen_gate": audit / "screen-password.conf",
    }
    checked: dict[str, str] = {}
    for name, path in audited.items():
        content = read_regular(path, max_bytes=100_000)
        checked[name] = digest(content)
        if checked[name] != EXPECTED_NGINX_SHA256[name]:
            raise ValueError(f"ONLINE_BASELINE_CHANGED:{name}")
    reviewed_map = read_regular(ROOT / "deploy/nginx-admin-route-map.conf.example").decode("utf-8")
    files["review/edge-admin-globals.conf"] = replace_admin_map(
        audited["edge_admin_globals"].read_text(), reviewed_map
    ).encode()
    files["review/iot-admin-route-map.conf"] = replace_admin_map(
        audited["iot_admin_route_map"].read_text(), reviewed_map
    ).encode()
    files["review/website-public-api.conf"] = close_public_reads(
        audited["website_public_api"].read_text()
    ).encode()
    files["review/website-screen-gate.conf"] = redirect_legacy_screen(
        audited["website_screen_gate"].read_text()
    ).encode()
    if any(name.endswith((".key", ".password", ".env")) for name in files):
        raise ValueError("SECRET_PATH_FORBIDDEN")

    manifest: dict[str, object] = {
        "kind": "review_only",
        "deployable": False,
        "base_worktree_head": "260457f",
        "built_at_utc": datetime.now(UTC).isoformat(),
        "template_code": "SMS_512630113",
        "template_review_state": template_state,
        "template_review_observed_at_utc": observed_at.astimezone(UTC).isoformat(),
        "sign_review_state": "USABLE_ABNORMAL",
        "sign_status_accepted_by_user_for_pilot": sign_user_accepted,
        "new_migration_order": list(MIGRATIONS),
        "expected_online_runtime_sha256": EXPECTED_ONLINE_SHA256,
        "expected_online_nginx_sha256": checked,
        "files_sha256": {name: digest(value) for name, value in sorted(files.items())},
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    files["manifest.json"] = manifest_bytes

    destination.mkdir(parents=True)
    archive = destination / "candidate-review.tar.gz"
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as bundle,
    ):
        for name, content in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o644
            info.uid = info.gid = 0
            info.mtime = 0
            bundle.addfile(info, io.BytesIO(content))
    (destination / "manifest.json").write_bytes(manifest_bytes)
    (destination / "archive.sha256").write_text(digest(archive.read_bytes()) + "  candidate-review.tar.gz\n")
    return archive, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a review-only Huahai screen/SMS candidate")
    parser.add_argument("--audit-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--template-state", required=True, choices=("PENDING", "APPROVED"))
    parser.add_argument("--template-observed-at-utc", required=True)
    parser.add_argument("--accept-sign-abnormal", action="store_true")
    args = parser.parse_args()
    archive, manifest = build(
        args.audit_dir,
        args.output,
        template_state=args.template_state,
        template_observed_at_utc=args.template_observed_at_utc,
        sign_user_accepted=args.accept_sign_abnormal,
    )
    print(json.dumps({"archive": str(archive), "file_count": len(manifest["files_sha256"]),
                      "archive_sha256": digest(archive.read_bytes()), "deployable": False}))


if __name__ == "__main__":
    main()
