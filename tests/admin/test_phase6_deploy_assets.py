from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from huahai_iot_admin import AdminSettings, PostgresAdminRepository, create_admin_app
from huahai_iot_admin.production import create_production_admin_app

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy" / "huahai-iot-admin.service.example"
NGINX_HTTP_CONTEXT = ROOT / "deploy" / "nginx-admin-http-context.conf.example"
NGINX_EDGE = ROOT / "deploy" / "nginx-admin-edge-vhost.conf.example"
NGINX_RELAY = ROOT / "deploy" / "nginx-admin-relay-vhost.conf.example"
NGINX_DEPRECATED = ROOT / "deploy" / "nginx-admin-vhost.conf.example"
ROUTE_MAP = ROOT / "deploy" / "nginx-admin-route-map.conf.example"
INSTALL = ROOT / "scripts" / "install_huahai_admin_service.sh"
RELEASE_APPLY = ROOT / "scripts" / "deploy_admin_release_ecs.sh"
DOC = ROOT / "docs" / "admin" / "DEPLOYMENT.md"


def test_phase6_files_are_the_only_new_deploy_assets() -> None:
    paths = (
        UNIT,
        NGINX_HTTP_CONTEXT,
        NGINX_EDGE,
        NGINX_RELAY,
        NGINX_DEPRECATED,
        ROUTE_MAP,
        INSTALL,
        RELEASE_APPLY,
        DOC,
    )
    for path in paths:
        assert path.is_file(), path


def test_admin_unit_is_loopback_nonroot_hardened_and_not_auto_started() -> None:
    text = UNIT.read_text(encoding="utf-8")
    required = (
        "User=huahai-iot-admin",
        "Group=huahai-iot-admin",
        "EnvironmentFile=/etc/huahai-iot-admin/admin.env",
        "HUAI_ADMIN_REPOSITORY=postgresql",
        "huahai_iot_admin.production:create_production_admin_app",
        "--host 127.0.0.1 --port 8081",
        "Restart=on-failure",
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "ProtectProc=invisible",
        "RestrictNamespaces=true",
        "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
        "CapabilityBoundingSet=",
        "StateDirectory=huahai-iot-admin",
        "StateDirectoryMode=0700",
        "LogsDirectory=huahai-iot-admin",
        "LogsDirectoryMode=0700",
    )
    for fragment in required:
        assert fragment in text
    assert "0.0.0.0" not in text
    assert "--port 8080" not in text
    assert "PASSWORD=" not in text
    assert "systemctl enable" not in text
    assert "systemctl start" not in text


def test_nginx_has_exact_hostname_private_hop_same_origin_static_root_and_security_headers() -> None:
    http_context = NGINX_HTTP_CONTEXT.read_text(encoding="utf-8")
    edge = NGINX_EDGE.read_text(encoding="utf-8")
    relay = NGINX_RELAY.read_text(encoding="utf-8")
    deprecated = NGINX_DEPRECATED.read_text(encoding="utf-8")
    required = (
        "server_name iot-admin.huahainongke.com;",
        "root /var/www/huahai-iot-admin/dist/api;",
        "proxy_pass http://172.17.228.115:18081;",
        "Content-Security-Policy",
        "frame-ancestors 'none'",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Referrer-Policy",
        "Strict-Transport-Security",
        "Cross-Origin-Opener-Policy",
        "Cross-Origin-Resource-Policy",
        "Permissions-Policy",
        'if ($host != "iot-admin.huahainongke.com") { return 444; }',
        "disable_symlinks on from=/var/www/huahai-iot-admin;",
        "client_max_body_size 256k;",
        "limit_req zone=huahai_admin_requests burst=40 nodelay;",
        "limit_conn huahai_admin_connections 30;",
        "limit_req_status 429;",
        "limit_conn_status 429;",
        "location ^~ /api/iot/admin/",
        "return 404;",
        "limit_except GET POST PATCH",
    )
    for fragment in required:
        assert fragment in edge
    relay_required = (
        "listen 172.17.228.115:18081;",
        "allow 172.17.228.114;",
        "deny all;",
        "proxy_pass http://127.0.0.1:8081;",
        "client_max_body_size 256k;",
        "limit_req zone=huahai_admin_requests burst=40 nodelay;",
        "limit_conn huahai_admin_connections 30;",
    )
    for fragment in relay_required:
        assert fragment in relay
    assert "limit_req_zone $binary_remote_addr zone=huahai_admin_requests:10m rate=10r/s;" in http_context
    assert "limit_conn_zone $binary_remote_addr zone=huahai_admin_connections:10m;" in http_context
    assert not re.search(r"^\s*(server|listen)\s", http_context, re.MULTILINE)
    assert "listen 172.17.228.115:18081;" not in edge
    assert "proxy_pass http://127.0.0.1:8081;" not in edge
    assert "ssl_certificate" not in relay
    assert "root /var/www/huahai-iot-admin" not in relay
    assert "server_name iot-admin.huahainongke.com;" not in relay
    assert not re.search(r"^\s*(server|listen)\s", deprecated, re.MULTILINE)
    for text in (edge, relay):
        assert "0.0.0.0" not in text
        assert "proxy_pass http://127.0.0.1:8080" not in text
        assert "location /screen" not in text
        assert "listen 5432" not in text
        assert "listen 6030" not in text
        assert "listen 6041" not in text
        assert "limit_except DELETE" not in text
        assert "$huahai_admin_route_allowed" in text
        assert text.count("client_max_body_size 256k;") == 1


def test_nginx_route_map_exactly_matches_current_admin_openapi() -> None:
    text = ROUTE_MAP.read_text(encoding="utf-8")
    actual = {
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith('"~^')
    }
    expected: set[str] = set()
    app = create_admin_app(
        repository=PostgresAdminRepository(connect_factory=lambda: None),
        settings=AdminSettings(
            sensor_config_enabled=True,
            sensor_diagnostic_enabled=True,
            sensor_address_enabled=True,
            screens_enabled=True,
            disease_demo_enabled=True,
        ),
    )
    uuid_pattern = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api/iot/admin/v1"):
            continue
        if path.startswith("/api/iot/admin/v1/disease-demo/"):
            pattern = path.replace("{station_id}", uuid_pattern).replace("{sector}", "(aquaculture|plant)")
            for method in operations:
                expected.add(f'"~^{method.upper()}:{pattern}$" 1;')
            continue
        strict_uuid = (
            path.startswith("/api/iot/admin/v1/aquaculture/")
            and path.endswith(("/rule", "/ack", "/scenario"))
        ) or path.startswith("/api/iot/admin/v1/aquaculture-real/{")
        pattern = re.sub(r"\{[^}]+\}", uuid_pattern if strict_uuid else "[A-Za-z0-9_.:-]{1,128}", path)
        if path.endswith("/preview-page/{page_number}"):
            pattern = pattern.rsplit("/", 1)[0] + "/[0-9]{1,2}"
        for method in operations:
            expected.add(f'"~^{method.upper()}:{pattern}$" 1;')
    assert actual == expected
    assert not any(entry.startswith('"~^DELETE:') for entry in actual)


def test_install_script_is_syntax_checked_default_dry_run_and_reversible() -> None:
    syntax = subprocess.run(
        ["bash", "-n", str(INSTALL)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert syntax.returncode == 0, syntax.stderr
    text = INSTALL.read_text(encoding="utf-8")
    required = (
        "CONFIRM_HUAHAI_ADMIN_INSTALL",
        "INSTALL_HUAHAI_ADMIN_SERVICE",
        "HUAHAI_ADMIN_SERVICE_DRY_RUN",
        "flock -n 9",
        "/run/lock/huahai-iot-admin-install.lock",
        "/var/backups/huahai-iot-admin",
        "mktemp",
        "mv -f --",
        "userdel \"$SERVICE_USER\"",
        "dist/api",
        "nginx-admin-http-context.conf.example",
        "nginx-admin-edge-vhost.conf.example",
        "nginx-admin-relay-vhost.conf.example",
        "nginx-admin-vhost.conf.example",
        "huahai-admin-mode\" content=\"api",
        "huahai-admin-mode\" content=\"demo",
        "nginx-admin-route-map.conf.example",
        "HUAI_ADMIN_POSTGRES_DSN_FILE",
        "HUAI_ADMIN_POSTGRES_PASSWORD_FILE",
        "HUAI_ADMIN_TOTP_KEYS_FILE",
        "$SERVICE_USER:$SERVICE_GROUP:400",
        "5432",
        "6030",
        "6041",
        "useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin",
    )
    for fragment in required:
        assert fragment in text
    assert "systemctl daemon-reload" not in text
    assert "systemctl enable" not in text
    assert "systemctl start" not in text
    assert "apt-get" not in text
    assert text.index('flock -n 9') < text.rindex('ensure_service_identity')
    assert 'mktemp "$BACKUP_ROOT/huahai-iot-admin.service.' in text


def test_default_invocation_only_reports_dry_run() -> None:
    result = subprocess.run(
        ["bash", str(INSTALL)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "HUAHAI_ADMIN_SERVICE_DRY_RUN" in result.stdout
    assert "would not enable/start/reload systemd" in result.stdout


def test_admin_release_apply_is_backup_first_ordered_and_does_not_activate_services() -> None:
    text = RELEASE_APPLY.read_text(encoding="utf-8")
    assert "CONFIRM_HUAHAI_ADMIN_RELEASE=APPLY_ADMIN_RELEASE_004_014" in text
    assert "huahai_iot_20260903T175849Z.dump" in text
    assert "sha256sum --check" in text
    assert "ON_ERROR_STOP=1" in text
    assert '[[ "$after_counts" == "$before_counts" ]]' in text
    assert "code_before_admin_" in text
    assert 'if [[ -d "$PROJECT_ROOT/admin-web/dist/api" ]]' in text
    assert "backup_members+=(admin-web/dist/api)" in text
    assert 'for readable_tree in src deploy sql admin-web/dist/api' in text
    assert 'find "$PROJECT_ROOT/scripts" -type f -exec chmod 0755' in text
    assert 'chmod 0644 "$PROJECT_ROOT/pyproject.toml"' in text
    assert "HUAI_ADMIN_RELEASE_004_014_APPLIED" in text
    migration_names = [
        f"{number:03d}_{name}.sql"
        for number, name in (
            (4, "admin_foundation"),
            (5, "admin_rpc_rls"),
            (6, "admin_phase3_rpc"),
            (7, "admin_phase4_rpc"),
            (8, "admin_phase5_rpc"),
            (9, "admin_iam_management"),
            (10, "admin_operations_readonly"),
            (11, "admin_mfa_lifecycle"),
            (12, "admin_calibration_write"),
            (13, "admin_operations_bounded"),
            (14, "admin_ingest_scope_projection"),
        )
    ]
    offsets = [text.index(name) for name in migration_names]
    assert offsets == sorted(offsets)
    assert "systemctl" not in text
    assert "/etc/nginx" not in text
    assert "nginx -s" not in text
    assert "/screen/" not in text
    assert "rm -rf" not in text
    assert RELEASE_APPLY.stat().st_mode & 0o100
    syntax = subprocess.run(
        ["bash", "-n", str(RELEASE_APPLY)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert syntax.returncode == 0, syntax.stderr


def test_production_factory_refuses_memory_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_ADAPTER_NOT_IMPLEMENTED"):
        create_production_admin_app()
