from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")
POSTGRES_SQL = (ROOT / "sql" / "postgresql" / "001_schema.sql").read_text(
    encoding="utf-8"
)
TDENGINE_SQL = (ROOT / "sql" / "tdengine" / "001_schema.sql").read_text(
    encoding="utf-8"
)
DEMO_SEED_SQL = (ROOT / "sql" / "postgresql" / "002_demo_seed.sql").read_text(
    encoding="utf-8"
)
GENERATOR_DEPLOY = (ROOT / "scripts" / "deploy_demo_generator_update.sh").read_text(
    encoding="utf-8"
)
PRIVATE_RELAY_INSTALL = (ROOT / "scripts" / "install_private_api_relay.sh").read_text(
    encoding="utf-8"
)
SCREEN_API_DEPLOY = (ROOT / "scripts" / "deploy_screen_api_stage.sh").read_text(
    encoding="utf-8"
)
SCREEN_API_HARDEN = (ROOT / "scripts" / "harden_screen_api_stage.sh").read_text(
    encoding="utf-8"
)


def test_database_images_are_pinned_and_community_tdengine_is_used() -> None:
    assert "image: postgres:16.15-bookworm" in COMPOSE
    assert "image: tdengine/tsdb:3.4.1.6" in COMPOSE
    assert COMPOSE.count("platform: linux/amd64") == 2
    assert "tsdb-ee" not in COMPOSE
    assert not re.search(r"image:\s*\S*:latest(?:\s|$)", COMPOSE)


def test_database_ports_default_to_loopback_and_never_wildcard() -> None:
    expected = (
        "127.0.0.1:${POSTGRES_HOST_PORT:-5432}:5432",
        "127.0.0.1:${TDENGINE_NATIVE_HOST_PORT:-6030}:6030",
        "127.0.0.1:${TDENGINE_REST_HOST_PORT:-6041}:6041",
    )
    for mapping in expected:
        assert mapping in COMPOSE
    assert "0.0.0.0" not in COMPOSE


def test_data_mounts_and_health_checks_match_demo_design() -> None:
    expected_fragments = (
        "${POSTGRES_DATA_DIR:-/data/postgresql}:/var/lib/postgresql/data",
        "${TDENGINE_DATA_DIR:-/data/tdengine/data}:/var/lib/taos",
        "${TDENGINE_LOG_DIR:-/data/tdengine/log}:/var/log/taos",
        "../sql/tdengine/001_schema.sql:/docker-entrypoint-initdb.d/001_schema.sql:ro",
        "../sql/postgresql/002_demo_seed.sql:/docker-entrypoint-initdb.d/002_demo_seed.sql:ro",
        "../sql/postgresql/003_create_runtime_role.sh:/docker-entrypoint-initdb.d/003_create_runtime_role.sh:ro",
        "pg_isready",
        "curl --fail --silent --show-error --netrc-file",
        'POSTGRES_INITDB_ARGS: --auth-host=scram-sha-256 --auth-local=scram-sha-256',
        "no-new-privileges:true",
        "cap_drop:",
    )
    for fragment in expected_fragments:
        assert fragment in COMPOSE
    assert 'user: "999:999"' in COMPOSE
    assert 'TAOS_ADAPTER_UPLOAD_KEEPER_ENABLE: "false"' in COMPOSE


def test_secrets_are_file_backed_not_hardcoded() -> None:
    assert "POSTGRES_PASSWORD_FILE: /run/secrets/postgres_superuser_password" in COMPOSE
    assert "TAOS_ROOT_PASSWORD_FILE: /run/secrets/tdengine_root_password" in COMPOSE
    assert "POSTGRES_PASSWORD:" not in COMPOSE
    assert "TAOS_ROOT_PASSWORD:" not in COMPOSE
    assert "postgres_superuser_password" in ENV_EXAMPLE
    assert "postgres_runtime_password" in ENV_EXAMPLE
    assert (
        "POSTGRES_CONTAINER_PASSWORD_FILE=/opt/huahai-iot/container-secrets/postgres_superuser_password"
        in ENV_EXAMPLE
    )
    assert (
        "POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE=/opt/huahai-iot/container-secrets/postgres_runtime_password"
        in ENV_EXAMPLE
    )
    assert "POSTGRES_CONTAINER_PASSWORD_FILE:?" in COMPOSE
    assert "POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE:?" in COMPOSE
    assert "tdengine_root_password" in ENV_EXAMPLE
    assert "taosdata" not in (COMPOSE + ENV_EXAMPLE).lower()
    assert "HUAI_ENABLE_CONTROL_API=false" in ENV_EXAMPLE


def test_demo_generator_deploy_is_confirmed_reversible_and_end_to_end_verified() -> None:
    assert "CONFIRM_DEMO_GENERATOR_UPDATE" in GENERATOR_DEPLOY
    assert "ENABLE_PROTOCOL_TEST_GENERATOR" in GENERATOR_DEPLOY
    assert "HUAI_UPDATE_SHA256" in GENERATOR_DEPLOY
    assert "before-source.tar.gz" in GENERATOR_DEPLOY
    assert "before.env" in GENERATOR_DEPLOY
    assert "existing_files" in GENERATOR_DEPLOY
    assert "new_files" in GENERATOR_DEPLOY
    assert 'unlink "$root/$file"' in GENERATOR_DEPLOY
    assert "systemctl restart huahai-iot.service" in GENERATOR_DEPLOY
    assert "source_type = '\\''TEST_GENERATOR'\\''" in GENERATOR_DEPLOY
    assert "HUAI_PROTOCOL_CADENCE_TEST_GENERATOR_DEPLOYED" in GENERATOR_DEPLOY


def test_private_relay_install_is_private_read_only_and_reversible() -> None:
    assert "CONFIRM_PRIVATE_API_RELAY" in PRIVATE_RELAY_INSTALL
    assert "INSTALL_PRIVATE_NGINX_RELAY" in PRIVATE_RELAY_INSTALL
    assert "listen ${iot_ip}:${relay_port}" in PRIVATE_RELAY_INSTALL
    assert "allow ${website_ip}" in PRIVATE_RELAY_INSTALL
    assert "deny all" in PRIVATE_RELAY_INSTALL
    assert "location = /api/iot/v1/ingest/test" in PRIVATE_RELAY_INSTALL
    assert "limit_except GET" in PRIVATE_RELAY_INSTALL
    assert "before" in PRIVATE_RELAY_INSTALL
    assert "nginx -t" in PRIVATE_RELAY_INSTALL
    assert "flock -n" in PRIVATE_RELAY_INSTALL
    assert "limit_req_zone" in PRIVATE_RELAY_INSTALL
    assert "limit_conn_zone" in PRIVATE_RELAY_INSTALL
    assert "location /api/iot/" in PRIVATE_RELAY_INSTALL
    assert "api/iot/v1/admin/stations" in PRIVATE_RELAY_INSTALL
    assert "HUAI_PRIVATE_API_RELAY_INSTALLED" in PRIVATE_RELAY_INSTALL
    assert PRIVATE_RELAY_INSTALL.index("rollback_required=0") < PRIVATE_RELAY_INSTALL.index(
        "config_existed=1"
    ) < PRIVATE_RELAY_INSTALL.index("rollback_required=1")
    assert "policy_touched=0" in PRIVATE_RELAY_INSTALL


def test_screen_api_deploy_is_separate_read_only_and_preserves_formal_screen() -> None:
    assert "CONFIRM_SCREEN_API_STAGE" in SCREEN_API_DEPLOY
    assert "DEPLOY_PRIVATE_DATA_STAGE" in SCREEN_API_DEPLOY
    assert "screen-api" in SCREEN_API_DEPLOY
    assert "172.17.228.115:18080" in SCREEN_API_DEPLOY
    assert "location = /api/iot/v1/ingest/test" in SCREEN_API_DEPLOY
    assert "limit_except GET" in SCREEN_API_DEPLOY
    assert "FORMAL_SCREEN_BEFORE" in SCREEN_API_DEPLOY
    assert "FORMAL_SCREEN_AFTER" in SCREEN_API_DEPLOY
    assert "flock -n" in SCREEN_API_DEPLOY
    assert "--no-same-owner --no-same-permissions" in SCREEN_API_DEPLOY
    assert "expected_entries" in SCREEN_API_DEPLOY
    assert "2097152" in SCREEN_API_DEPLOY
    assert "/root/huahai-screen-api-backups" in SCREEN_API_DEPLOY
    assert "SERVED_INDEX" in SCREEN_API_DEPLOY
    assert "SERVED_APP" in SCREEN_API_DEPLOY
    assert "huahai_public_iot_rest" in SCREEN_API_DEPLOY
    assert "huahai_public_iot_ws" in SCREEN_API_DEPLOY
    assert "00-huahai-iot-zones.conf" in SCREEN_API_DEPLOY
    assert "HUAI_SCREEN_API_STAGE_DEPLOYED_FORMAL_SCREEN_UNCHANGED" in SCREEN_API_DEPLOY
    assert SCREEN_API_DEPLOY.index("rollback_required=0") < SCREEN_API_DEPLOY.index(
        "proxy_existed=1"
    ) < SCREEN_API_DEPLOY.index("rollback_required=1")


def test_screen_api_hardening_has_lock_allowlist_recovery_and_external_backups() -> None:
    assert "flock -n" in SCREEN_API_HARDEN
    assert "location /api/iot/ { return 404; }" in SCREEN_API_HARDEN
    assert "api/iot/v1/admin/stations" in SCREEN_API_HARDEN
    assert "scheduleLiveRetry" in SCREEN_API_HARDEN
    assert "this.socket.onopen" in SCREEN_API_HARDEN
    assert "/root/huahai-screen-api-backups" in SCREEN_API_HARDEN
    assert "huahai_public_iot_rest" in SCREEN_API_HARDEN
    assert "huahai_public_iot_ws" in SCREEN_API_HARDEN
    assert "00-huahai-iot-zones.conf" in SCREEN_API_HARDEN
    assert "HUAI_SCREEN_API_STAGE_HARDENED" in SCREEN_API_HARDEN


def test_postgresql_schema_has_required_reliable_and_domain_tables() -> None:
    required_tables = {
        "organizations",
        "stations",
        "gateways",
        "sensors",
        "metric_definitions",
        "production_batches",
        "ingest_messages",
        "ingest_rejections",
        "observation_events",
        "inspection_records",
        "inspection_assets",
        "alerts",
        "decision_advice",
        "decision_evidence",
        "advice_reviews",
        "feeding_plans",
        "feeding_commands",
        "feeding_executions",
        "integration_outbox",
        "audit_logs",
    }
    for table_name in required_tables:
        pattern = rf"CREATE TABLE IF NOT EXISTS\s+{re.escape(table_name)}\s*\("
        assert re.search(pattern, POSTGRES_SQL, flags=re.IGNORECASE), table_name

    assert "fingerprint CHAR(64) NOT NULL UNIQUE" in POSTGRES_SQL
    assert "observation_key CHAR(64) NOT NULL UNIQUE" in POSTGRES_SQL
    assert "ingest_message_id UUID NOT NULL UNIQUE REFERENCES ingest_messages(message_id)" in POSTGRES_SQL
    assert "source_type IN ('DEVICE', 'TEST_GENERATOR'" in POSTGRES_SQL
    assert POSTGRES_SQL.count("time_source VARCHAR(24) NOT NULL") == 2
    assert "PENDING_REVIEW" in POSTGRES_SQL
    assert "'INFO', 'WARNING', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'" in POSTGRES_SQL
    from huahai_iot.metrics import METRIC_REGISTRY
    from scripts.register_weather_metric_catalog import WEATHER_CODES

    assert POSTGRES_SQL.count('registry_status":') == len(METRIC_REGISTRY.keys() - set(WEATHER_CODES))
    assert "ON CONFLICT (code) DO NOTHING" in POSTGRES_SQL
    assert "SET valid_min = ranges.valid_min" in POSTGRES_SQL
    assert "(41206, 0.0, 1000.0)" in POSTGRES_SQL
    assert "advice_id VARCHAR(96) PRIMARY KEY" in POSTGRES_SQL
    assert "plan_id VARCHAR(96) PRIMARY KEY" in POSTGRES_SQL
    assert "command_id VARCHAR(96) PRIMARY KEY" in POSTGRES_SQL
    assert "duration_sec DOUBLE PRECISION NOT NULL" in POSTGRES_SQL
    assert "CHECK (code = 30212)" in POSTGRES_SQL
    assert "duration_sec > 0 AND duration_sec <= 3600" in POSTGRES_SQL
    assert "'APPROVED', 'REJECTED', 'DISPATCHED'" in POSTGRES_SQL
    assert "enforce_advice_review_transition" in POSTGRES_SQL
    assert "enforce_feeding_plan_transition" in POSTGRES_SQL
    assert "DISPATCHED requires a dispatched command" in POSTGRES_SQL
    assert "decision advice initial status must be PENDING_REVIEW" in POSTGRES_SQL
    assert "feeding plan initial status must be DRAFT" in POSTGRES_SQL
    assert "invalid advice review transition" in POSTGRES_SQL
    assert "review.reviewed_at <= now()" in POSTGRES_SQL
    assert "review.reviewer <> NEW.generated_by" in POSTGRES_SQL
    assert "invalid advice action transition" in POSTGRES_SQL
    assert "BEFORE INSERT ON decision_advice" in POSTGRES_SQL
    assert "BEFORE INSERT ON feeding_plans" in POSTGRES_SQL
    assert "feeding command target must match an active, unexpired approved plan station" in POSTGRES_SQL
    assert "feeding command payload must exactly match v2.1 30212 envelope" in POSTGRES_SQL
    assert "feeding execution initial result must be PENDING" in POSTGRES_SQL
    assert "approved_by IS NULL OR (btrim(approved_by) <> '' AND approved_by <> submitted_by)" in POSTGRES_SQL
    assert "feeding command identity and payload are immutable" in POSTGRES_SQL
    assert "invalid feeding command status transition" in POSTGRES_SQL
    assert "feeding execution identity is immutable" in POSTGRES_SQL
    assert "feeding plan evidence and target are immutable" in POSTGRES_SQL
    assert "PENDING execution cannot contain completion evidence" in POSTGRES_SQL
    assert "feeding plan approval identity is immutable outside approval" in POSTGRES_SQL
    assert "execution requires device and manual confirmation" in POSTGRES_SQL
    assert "jsonb_typeof(NEW.payload -> 'code') <> 'number'" in POSTGRES_SQL
    assert "CHECK (expires_at > created_at)" in POSTGRES_SQL
    assert "plan_id VARCHAR(96) NOT NULL UNIQUE REFERENCES feeding_plans(plan_id)" in POSTGRES_SQL
    assert "resolve API station code or gateway node_id" in POSTGRES_SQL
    assert "reject_audit_mutation" in POSTGRES_SQL
    assert "audit_logs is append-only" in POSTGRES_SQL
    assert "MVP permits only one ACTIVE sensor per station and metric" in POSTGRES_SQL
    assert "pg_advisory_xact_lock" in POSTGRES_SQL
    assert "metric is not allowed for the gateway station type" in POSTGRES_SQL
    assert "command.status = 'SUCCEEDED'" in POSTGRES_SQL
    assert "feeding execution requires a dispatched command" in POSTGRES_SQL
    assert "PENDING feeding command cannot have dispatched_at" in POSTGRES_SQL
    assert "allowed_station_types = CASE" in POSTGRES_SQL


def test_demo_seed_is_explicit_and_matches_supplied_generator_identity() -> None:
    assert "demo-only" in DEMO_SEED_SQL
    assert "aquaculture_station_01" in DEMO_SEED_SQL
    assert "haas506-ed1-demo-01" in DEMO_SEED_SQL
    assert "DEMO-NOT-A-REAL-SERIAL" in DEMO_SEED_SQL
    assert "batch-demo-01" in DEMO_SEED_SQL
    assert "'湖北省', '武汉市', 30.5928, 114.3055" in DEMO_SEED_SQL
    for station_code in (
        "crop_station_01",
        "poultry_station_01",
        "livestock_station_01",
        "aquaculture_station_01",
        "mixed_station_01",
    ):
        assert station_code in DEMO_SEED_SQL
    assert "they are not surveyed farm coordinates" in DEMO_SEED_SQL
    assert "'AQUACULTURE' = ANY(allowed_station_types)" in DEMO_SEED_SQL
    for public_name in (
        "武汉水产养殖基地",
        "长沙农作物种植基地",
        "喀什禽类养殖基地",
        "长沙畜类养殖基地",
        "番禺综合种养基地",
    ):
        assert public_name in DEMO_SEED_SQL


def test_postgresql_schema_declares_no_login_service_roles_and_grants() -> None:
    for role_name in (
        "huahai_ingest",
        "huahai_worker",
        "huahai_api",
        "huahai_ai",
        "huahai_inspection",
        "huahai_control",
        "huahai_backup",
    ):
        assert f"CREATE ROLE {role_name} NOLOGIN" in POSTGRES_SQL
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM PUBLIC" in POSTGRES_SQL
    assert "GRANT INSERT ON ingest_messages, ingest_rejections TO huahai_ingest" in POSTGRES_SQL
    assert "SELECT (fingerprint, message_id, trace_id, status, observation_key)" in POSTGRES_SQL
    assert "GRANT UPDATE (last_seen_at) ON gateways TO huahai_worker" in POSTGRES_SQL
    assert "GRANT UPDATE (review_status, action_status, feedback) ON decision_advice" in POSTGRES_SQL


def test_tdengine_schema_matches_authoritative_numeric_super_table() -> None:
    assert re.search(
        r"CREATE DATABASE IF NOT EXISTS huahai_telemetry\s+"
        r"PRECISION 'ms' KEEP 730 DURATION 10 BUFFER 64;",
        TDENGINE_SQL,
        flags=re.IGNORECASE,
    )
    assert "CREATE STABLE IF NOT EXISTS telemetry_numeric" in TDENGINE_SQL
    for field in (
        "`value` DOUBLE",
        "received_at TIMESTAMP",
        "quality TINYINT",
        "source_type TINYINT",
        "time_source TINYINT",
        "raw_value VARCHAR(64)",
        "trace_id VARCHAR(64)",
        "metric_code INT",
    ):
        assert field in TDENGINE_SQL


def test_backup_scripts_use_strict_mode_and_fail_closed_on_oss_placeholder() -> None:
    for relative_path in (
        "scripts/backup_postgresql.sh",
        "scripts/backup_tdengine.sh",
    ):
        script_path = ROOT / relative_path
        script = script_path.read_text(encoding="utf-8")
        assert "set -Eeuo pipefail" in script
        assert "umask 077" in script
        assert "flock -n" in script
        assert "sha256sum" in script
        assert "OSS_UPLOAD_ENABLED" in script
        assert "exit 78" in script
        assert "eval " not in script
        assert "--password=" not in script
        subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_runtime_role_init_script_is_file_secret_backed() -> None:
    script_path = ROOT / "sql" / "postgresql" / "003_create_runtime_role.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "/run/secrets/postgres_runtime_password" in script
    assert "CREATE ROLE huahai_runtime LOGIN INHERIT" in script
    assert "GRANT huahai_ingest, huahai_worker, huahai_api" in script
    assert "set -x" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_database_e2e_smoke_script_has_safe_cleanup_and_syntax() -> None:
    script_path = ROOT / "scripts" / "smoke_database_e2e.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "mktemp -d /tmp/huahai-iot-smoke." in script
    assert 'find "$SMOKE_DIR" -depth -delete' in script
    assert "rm -rf" not in script
    assert "build_database_runtime" in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_postgres_secret_copy_smoke_is_isolated_and_safe() -> None:
    script_path = ROOT / "scripts" / "smoke_postgres_secret_copy.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "mktemp -d /tmp/huahai-pg-secret-smoke." in script
    assert 'find "$SMOKE_DIR" -depth -delete' in script
    assert "POSTGRES_CONTAINER_PASSWORD_FILE" in script
    assert "POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE" in script
    assert 'chmod 0600 "$SMOKE_DIR/pg-super"' in script
    assert 'chmod 0444 "$SMOKE_DIR/pg-super-container"' in script
    assert "compose up -d postgres" in script
    assert "iot.stations" in script
    assert "huahai_runtime" in script
    assert "HUAI_POSTGRES_CONTAINER_SECRET_COPY_SMOKE_PASSED" in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_ecs_database_provision_script_is_fail_closed_and_official() -> None:
    script_path = ROOT / "scripts" / "provision_ecs_databases.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "expected Ubuntu 22.04" in script
    assert "EXPECTED_DATA_DEVICE:-/dev/vdb" in script
    assert "findmnt -rn -o FSTYPE" in script
    assert "UUID=$mount_uuid $DATA_MOUNT ext4" in script
    assert "https://download.docker.com/linux/ubuntu/gpg" in script
    assert "docker-ce docker-ce-cli containerd.io" in script
    assert "curl | sh" not in script
    assert "usermod" not in script
    assert "rm -rf" not in script
    assert "postgres:16.15-bookworm" not in script
    assert "tdengine/tsdb:3.4.1.6" not in script
    assert 'image.endswith(":latest")' in script
    assert '"127.0.0.1"' in script
    assert 'ALLOW_IMAGE_PULL="${ALLOW_IMAGE_PULL:-0}"' in script
    assert 'EXPECTED_IMAGE_ARCH="${EXPECTED_IMAGE_ARCH:-amd64}"' in script
    assert "ensure_fixed_images_available" in script
    assert "config --images" in script
    assert "config --format json" in script
    assert '"postgres": {("127.0.0.1", 5432, "5432", "tcp")}' in script
    assert '("127.0.0.1", 6030, "6030", "tcp")' in script
    assert '("127.0.0.1", 6041, "6041", "tcp")' in script
    assert "actual_ports != expected_ports" in script
    assert 'service.get("platform") != "linux/amd64"' in script
    assert "image has wrong architecture after pull" in script
    assert "registry pull skipped" in script
    assert "CONTAINER_SECRET_DIR" in script
    assert 'install -o 999 -g 999 -m 0400' in script
    assert '"$CONTAINER_SECRET_DIR/postgres_superuser_password"' in script
    assert '"$CONTAINER_SECRET_DIR/postgres_runtime_password"' in script
    assert "fixed images are missing and registry pull is disabled" in script
    assert "up -d --pull never" in script
    assert "HUAI_DATABASES_READY" in script
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_wrong_arch_recovery_script_is_guarded_and_preserves_audit_evidence() -> None:
    script_path = ROOT / "scripts" / "recover_wrong_arch_containers.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_FAILED_CONTAINER_RENAME" in script
    assert "RENAME_AND_START_AMD64" in script
    assert "failed-arm64-20260831" in script
    assert "container_architecture" in script
    assert "rename_with_rollback" in script
    assert "trap rollback_rename ERR" in script
    assert "docker rename" in script
    assert "docker rm" not in script
    assert "rm -rf" not in script
    assert "EXPECTED_IMAGE_ARCH=amd64" in script
    assert "ALLOW_IMAGE_PULL=0" in script
    assert "HUAI_AMD64_DATABASES_STARTED_AFTER_AUDIT_RENAME" in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_postgres_secret_remediation_is_guarded_audited_and_fail_closed() -> None:
    script_path = ROOT / "scripts" / "remediate_postgres_container_secret.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_POSTGRES_CONTAINER_SECRET_COPY" in script
    assert "CREATE_COPY_AND_RECREATE_POSTGRES" in script
    assert "/data/audit/postgres-secret-permission-20260831" in script
    assert "container-inspect.json" in script
    assert "container.log" in script
    assert "SHA256SUMS" in script
    assert 'install -o 999 -g 999 -m 0400' in script
    assert "root:root:600" in script
    assert "999:999:400" in script
    assert "--force-recreate --pull never postgres" in script
    assert "127\\.0\\.0\\.1:5432" in script
    assert "iot.stations" in script
    assert "huahai_runtime" in script
    assert "HUAI_POSTGRES_SECRET_REMEDIATION_COMPLETE" in script
    assert "docker rm" not in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_database_foundation_verifier_covers_health_schema_secrets_and_ports() -> None:
    script_path = ROOT / "scripts" / "verify_database_foundation.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert 'findmnt -rn -o SOURCE /data' in script
    assert 'findmnt -rn -o FSTYPE /data' in script
    assert "amd64/linux" in script
    assert "PostgreSQL is not healthy" in script
    assert "TDengine is not healthy" in script
    assert "root:root:600" in script
    assert "999:999:400" in script
    assert "sha256sum --check SHA256SUMS" in script
    assert "127\\\\.0\\\\.0\\\\.1:$port" in script
    assert "0\\.0\\.0\\.0" in script
    assert "iot.stations" in script
    assert "iot.ingest_messages" in script
    assert "huahai_runtime" in script
    assert "count(*) = 48" in script
    assert "SHOW huahai_telemetry.STABLES" in script
    assert "telemetry_numeric" in script
    assert "HUAI_DATABASE_FOUNDATION_VERIFIED" in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_offline_python_runtime_provision_is_pinned_guarded_and_no_network() -> None:
    script_path = ROOT / "scripts" / "provision_python_runtime.sh"
    script = script_path.read_text(encoding="utf-8")
    lock = (ROOT / "deploy/farm/requirements-report-runtime.candidate.lock").read_text(encoding="utf-8")
    manifest = (ROOT / "deploy/farm/report-runtime-wheelhouse.candidate.tsv").read_text(
        encoding="utf-8"
    )
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_PYTHON_RUNTIME_INSTALL" in script
    assert "INSTALL_OFFLINE_PYTHON_3_12" in script
    assert "cpython-3.12.14-amd64.tar.gz" in script
    assert "7ce4a71285d913955a76053cc7605ea96da8ecada54dba9cf395245961816421" in script
    assert "32ae5aefdb169b2b68f474c0fe74abc467e250ce3f60bc1e6f734b0c2a8bd9ef" in script
    assert 'scripts/validate_candidate_runtime_archives.py' in script
    assert 'deploy/farm/requirements-report-runtime.candidate.lock' in script
    assert "sha256sum --check SHA256SUMS" in script
    assert "--no-index" in script
    assert "--require-hashes" in script
    assert "/etc/ssl/certs/ca-certificates.crt" in script
    assert 'cert_store_stats()["x509_ca"] > 0' in script
    assert "/usr/share/zoneinfo/Asia/Shanghai" in script
    assert 'ZoneInfo("Asia/Shanghai")' in script
    assert "--no-build-isolation" in script
    assert "--editable" in script
    assert "pip check" in script
    assert 'find "$PYTHON_ROOT" -type d -exec chmod 0555' in script
    assert 'find "$VENV_ROOT" -type d -exec chmod 0755' in script
    assert "HUAI_OFFLINE_PYTHON_RUNTIME_INSTALLED" in script
    assert "curl " not in script
    assert "wget " not in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    for requirement in (
        "fastapi==0.141.1",
        "argon2-cffi==23.1.0",
        "argon2-cffi-bindings==21.2.0",
        "cffi==2.1.1",
        "pydantic==2.13.5",
        "psycopg-binary==3.3.4",
        "pycparser==2.22",
        "uvicorn==0.52.4",
        "setuptools==84.0.0",
        "wheel==0.48.0",
        "pillow==13.0.0",
        "pypdf==6.21.4",
        "cryptography==50.0.2",
    ):
        assert requirement in lock
    assert len([line for line in manifest.splitlines() if line.strip()]) == 36
    assert all(line.count("\t") == 2 for line in manifest.splitlines() if line.strip())
    assert all(
        line.split("\t")[2].startswith("https://files.pythonhosted.org/")
        for line in manifest.splitlines()
        if line.strip()
    )
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_service_installer_is_guarded_loopback_only_and_audited() -> None:
    script_path = ROOT / "scripts" / "install_huahai_service.sh"
    script = script_path.read_text(encoding="utf-8")
    env_example = (ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_HUAHAI_SERVICE_INSTALL" in script
    assert "CREATE_USER_AND_START_LOOPBACK_SERVICE" in script
    assert "useradd --system" in script
    assert "/usr/sbin/nologin" in script
    assert "secret-metadata-before.txt" in script
    assert "deployment-files-before.sha256" in script
    assert "HUAI_API_HOST=127.0.0.1" in script
    assert "HUAI_TCP_HOST=127.0.0.1" in script
    assert "HUAI_ENABLE_CONTROL_API=false" in script
    assert "systemd-analyze verify" in script
    assert "systemctl enable --now huahai-iot.service" in script
    assert "http://127.0.0.1:8080/healthz" in script
    assert "http://127.0.0.1:8080/readyz" in script
    assert "127\\.0\\.0\\.1:10010" in script
    assert "HUAI_LOOPBACK_APPLICATION_SERVICE_STARTED" in script
    assert "docker group" not in script.lower()
    assert "rm -rf" not in script
    assert "HUAI_API_HOST=127.0.0.1" in env_example
    assert "HUAI_API_PORT=8080" in env_example
    assert "HUAI_TCP_HOST=127.0.0.1" in env_example
    assert "HUAI_TCP_PORT=10010" in env_example
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_application_secret_remediation_separates_canonical_and_runtime_files() -> None:
    script_path = ROOT / "scripts" / "remediate_application_secrets.sh"
    script = script_path.read_text(encoding="utf-8")
    env_example = (ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_APPLICATION_SECRET_REMEDIATION" in script
    assert "CREATE_APP_COPIES_AND_RESTART" in script
    assert "/opt/huahai-iot/app-secrets" in script
    assert "secret-metadata-before-app-copy.txt" in script
    assert 'install -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0600' in script
    assert "chown root:root" in script
    assert "root:root:600" in script
    assert "$SERVICE_USER:$SERVICE_USER:600" in script
    assert "TDengine health did not recover" in script
    assert "systemctl start huahai-iot.service" in script
    assert "HUAI_APPLICATION_SECRETS_ISOLATED_SERVICE_READY" in script
    assert "rm -rf" not in script
    assert "HUAI_POSTGRES_PASSWORD_FILE=/opt/huahai-iot/app-secrets/postgres_runtime_password" in env_example
    assert "HUAI_TDENGINE_PASSWORD_FILE=/opt/huahai-iot/app-secrets/tdengine_root_password" in env_example
    assert "HUAI_TEST_INGEST_TOKEN_FILE=/opt/huahai-iot/app-secrets/test_ingest_token" in env_example
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_application_data_path_verifier_covers_durable_end_to_end_flow() -> None:
    script_path = ROOT / "scripts" / "verify_application_data_path.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_TEST_DATA_PATH" in script
    assert "INGEST_TEST_DATA" in script
    assert "systemctl is-active huahai-iot.service" in script
    assert "http://127.0.0.1:8080/readyz" in script
    assert "seed-demo" in script
    assert "X-Huai-Test-Token" not in script
    assert "len(rows) == 10" in script
    assert 'row["source_type"] == "TEST_GENERATOR"' in script
    assert "iot.ingest_messages" in script
    assert "status = 'PROCESSED'" in script
    assert "SELECT COUNT(*) FROM telemetry_numeric" in script
    assert "data[\"data\"][0][0] >= 10" in script
    assert "5432 6030 6041 8080 10010" in script
    assert "HUAI_APPLICATION_DATA_PATH_VERIFIED" in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_runtime_permission_remediation_is_guarded_audited_and_loopback() -> None:
    script_path = ROOT / "scripts" / "remediate_runtime_permissions.sh"
    script = script_path.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in script
    assert "CONFIRM_RUNTIME_PERMISSION_REMEDIATION" in script
    assert "FIX_AND_RESTART_SERVICE" in script
    assert "runtime-permissions-before.txt" in script
    assert 'find "$PYTHON_ROOT" -type d -exec chmod 0555' in script
    assert 'find "$PYTHON_ROOT" -type f -perm /u=x -exec chmod 0555' in script
    assert 'find "$VENV_ROOT" -type d -exec chmod 0755' in script
    assert 'find "$VENV_ROOT" -type f -perm /u=x -exec chmod 0755' in script
    assert "runuser -u huahai-iot" in script
    assert "systemctl reset-failed" in script
    assert "http://127.0.0.1:8080/healthz" in script
    assert "http://127.0.0.1:8080/readyz" in script
    assert "127\\.0\\.0\\.1:10010" in script
    assert "HUAI_RUNTIME_PERMISSIONS_FIXED_SERVICE_READY" in script
    assert "rm -rf" not in script
    assert script_path.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(script_path)], check=True)


def test_deployment_guide_states_demo_and_no_false_production_claim() -> None:
    deployment = (ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "演示单 ECS" in deployment
    assert "不是高可用生产方案" in deployment
    assert "不证明网关、接入、AI、大屏或自动投喂链路已经完成" in deployment
    assert "OSS 接口占位" in deployment
    assert "-o 999 -g 999 -m 0700 /data/postgresql" in deployment
    assert "/data/tdengine/data /data/tdengine/log" in deployment
    assert "不要手工创建 `.docker-entrypoint-inited`" in deployment
