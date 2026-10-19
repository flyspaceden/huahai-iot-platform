#!/usr/bin/env python3
"""Run only against this task's isolated PostgreSQL database and loopback port."""
from __future__ import annotations

import argparse
import os
import stat
from pathlib import Path

import psycopg
import uvicorn

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm import create_farm_app

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / ".local" / "farm-dev"
DATABASE = "huahai_farm_local_20261015"


def local_dsn(role: str) -> str:
    path = PRIVATE / f"{role}-dsn"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("Local DSN must be a private, service-owned regular file")
    value = path.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(value)
    if parsed.get("dbname") != DATABASE or parsed.get("host") != "127.0.0.1" or parsed.get("port") != "55461":
        raise RuntimeError("This runner refuses any other database or address")
    if role == "runtime" and parsed.get("user") != "huahai_farm_runtime":
        raise RuntimeError("The API must use the restricted farm runtime role")
    if role == "admin" and parsed.get("user") != "huahai_admin_login":
        raise RuntimeError("The IAM API must use the restricted admin login role")
    return value


def weather_options() -> dict:
    import json

    from huahai_iot_farm.tencent_weather import TencentCurrentWeather

    def read(name):
        path = PRIVATE / name
        if not path.exists():
            return None
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError("Weather settings must be private, service-owned regular files")
        if info.st_size > 1_000_000:
            raise RuntimeError("Weather settings exceed the local limit")
        return path.read_text().strip()

    key, raw_proofs = read("tencent-weather-key"), read("weather-location-proofs.json")
    proofs = json.loads(raw_proofs) if raw_proofs else []
    if not isinstance(proofs, list) or not all(isinstance(proof, dict) for proof in proofs):
        raise RuntimeError("Weather location proofs must be a list of base-specific objects")
    index = {(str(proof.get("organization_id")), str(proof.get("station_id"))): proof for proof in proofs}
    if len(index) != len(proofs) or any(
        None in (proof.get("organization_id"), proof.get("station_id")) for proof in proofs
    ):
        raise RuntimeError("Weather location proofs require unique company and base IDs")
    return {
        "weather_provider": TencentCurrentWeather(key=key),
        "weather_coordinate_proof": lambda station: index.get(
            (str(station["organization_id"]), str(station["station_id"]))
        ),
    }


def wechat_options() -> dict:
    import json

    from huahai_iot_farm.wechat_auth import WechatCodeExchange

    path = PRIVATE / "wechat-login.json"
    if not path.exists() and not path.is_symlink():
        return {}
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_size > 4096
    ):
        raise RuntimeError("WeChat settings must be small, private, service-owned regular files")
    try:
        values = json.loads(path.read_text())
        if (
            not isinstance(values, dict)
            or set(values) != {"appid", "app_secret"}
            or values["appid"] != "wx3532523752fe7543"
        ):
            raise ValueError("Invalid settings")
        exchange = WechatCodeExchange(appid=values["appid"], app_secret=values["app_secret"])
    except (ValueError, TypeError, UnicodeError):
        raise RuntimeError("WeChat settings are invalid or do not match this local mini-program") from None
    return {"wechat_code_exchange": exchange}


def pond_map_options() -> dict:
    import json

    from huahai_iot_farm.pond_map_provider import PondMapVisionProvider, build_pond_map_provider_from_env

    path = PRIVATE / "pond-map-provider.json"
    if not path.exists() and not path.is_symlink():
        try:
            provider = build_pond_map_provider_from_env()
        except (ValueError, TypeError, UnicodeError):
            raise RuntimeError("Pond-map shared provider settings are invalid or unapproved") from None
        return {"pond_map_provider": provider} if provider is not None else {}
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_size > 8192):
        raise RuntimeError("Pond-map settings must be small, private, service-owned regular files")
    try:
        values = json.loads(path.read_text())
        if not isinstance(values, dict) or set(values) != {"api", "endpoint", "allowed_origin", "model", "approved"}:
            raise ValueError("Invalid settings")
        provider = PondMapVisionProvider(**values, key_file=PRIVATE / "pond-map-provider-key")
    except (ValueError, TypeError, UnicodeError):
        raise RuntimeError("Pond-map provider settings are invalid or unapproved") from None
    return {"pond_map_provider": provider}


def prepare() -> None:
    from local_admin_fixture import prepare_local_admin

    from huahai_iot_farm.local_fixture import seed_local_fixture

    base = ROOT / "sql" / "postgresql"
    files = [base / "001_schema.sql"]
    files += sorted(p for p in (base / "migrations").glob("*.sql")
                    if 4 <= int(p.name[:3]) <= 15 and "rollback" not in p.name)
    files += [base / name for name in [
        "sensor_config/001_configuration_journal.sql", "sensor_config/002_template_catalog.sql", "mqtt/001_mqtt_ingress.sql",
        "sensor_config/004_channel_telemetry.sql", "sensor_config/005_measurement_points.sql",
        "sensor_config/009_channel_public_read.sql",
        "screens/000_iam_isolation.sql", "screens/001_screens.sql",
        "migrations/020_admin_advice_ingest_visibility.sql", "migrations/021_aquaculture_alerts.sql",
        "migrations/022_aquaculture_live_configs.sql", "migrations/023_disease_demo_control.sql",
        "migrations/024_water_monitor_commissioning.sql", "migrations/025_water_monitor_defaults.sql",
        "migrations/026_water_sensor_channels.sql",
    ]]
    farm_migrations = sorted((base / "farm").glob("*.sql"))
    files += [path for path in farm_migrations if int(path.name[:3]) < 17]
    files += sorted((base / "permissions").glob("*.sql"))
    # 设备移动的配置导入沿原严格配置/准入链；不以关闭资格校验替代依赖安装。
    files += [base / name for name in [
        "mqtt/003_identity_lifecycle.sql", "mqtt/004_receipt_delivery.sql",
        "mqtt/005_admin_requests.sql", "mqtt/006_request_approval.sql", "mqtt/007_device_admission_records.sql",
        "sensor_config/003_control_dispatch.sql", "sensor_config/006_sensor_documents.sql",
        "sensor_config/007_app_releases.sql", "sensor_config/008_runtime_reports.sql",
        "sensor_config/011_app_commissioning.sql", "sensor_config/012_sensor_document_batches.sql",
        "sensor_config/019_configuration_metric_preflight.sql", "sensor_config/020_category_independent_collection.sql",
        "screens/005_unified_channel_telemetry.sql", "screens/006_channel_query_generic_plan.sql",
        "screens/007_channel_query_no_jit.sql", "screens/008_channel_summary_stream_index.sql",
    ]]
    files += [path for path in farm_migrations if int(path.name[:3]) >= 17]
    with psycopg.connect(local_dsn("owner")) as connection:
        connection.execute("""DO $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_runtime') THEN
                CREATE ROLE huahai_farm_runtime LOGIN NOINHERIT NOBYPASSRLS
                    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
            END IF;
        END $$""")
        connection.execute("ALTER ROLE huahai_farm_runtime LOGIN NOINHERIT NOBYPASSRLS "
                           "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION")
        connection.execute("CREATE TABLE IF NOT EXISTS public.farm_local_migrations(name text PRIMARY KEY)")
        connection.commit()
        for path in files:
            name = str(path.relative_to(base))
            if connection.execute("SELECT 1 FROM public.farm_local_migrations WHERE name=%s", (name,)).fetchone():
                continue
            sql = "\n".join(line for line in path.read_text().splitlines() if not line.startswith("\\"))
            connection.execute(sql)
            connection.execute("INSERT INTO public.farm_local_migrations VALUES(%s)", (name,))
            connection.commit()
            print("Applied local schema:", name)
        password = (PRIVATE / "runtime-password").read_text().strip()
        connection.execute(psycopg.sql.SQL("ALTER ROLE huahai_farm_runtime LOGIN PASSWORD {}")
                           .format(psycopg.sql.Literal(password)))
        seed_local_fixture(connection)
        prepare_local_admin(connection, PRIVATE)
    print("Local test company and identities prepared; no opening stock or production imported.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--prepare", action="store_true", help="Explicitly install schema and test-only directory fixtures"
    )
    mode.add_argument(
        "--admin", action="store_true", help="Run combined local IAM and farm APIs on port 8942"
    )
    mode.add_argument(
        "--pond-map-worker-once", action="store_true", help="Explicit single worker step; no daemon"
    )
    mode.add_argument(
        "--pond-map-worker", action="store_true", help="Explicit continuous map worker; no API server"
    )
    args = parser.parse_args()
    if args.prepare:
        prepare()
        return
    worker_options = None
    if args.pond_map_worker:
        worker_options = pond_map_options()
        if worker_options.get("pond_map_provider") is None:
            parser.error("塘图识别服务未配置，常驻任务未启动")
    dsn = local_dsn("runtime")
    def connect():
        return psycopg.connect(dsn)

    with connect() as connection:
        role = connection.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        if role != (False, False):
            raise RuntimeError("Local API role must not bypass row security")
    if args.pond_map_worker_once or args.pond_map_worker:
        from huahai_iot_farm import FarmService, PostgresFarmRepository
        from huahai_iot_farm.pond_map_worker import run_forever, run_once

        service = FarmService(PostgresFarmRepository(connect), private_storage_root=PRIVATE / "media",
                              **(worker_options if worker_options is not None else pond_map_options()))
        if args.pond_map_worker:
            run_forever(service)
            return
        processed = run_once(service)
        print("塘图任务单步已结束；是否处理任务：", processed)
        return
    if args.admin:
        import json

        from huahai_iot_admin.api import AdminSettings, create_admin_app
        from huahai_iot_admin.function_permissions import FunctionPermissionService
        from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
        from huahai_iot_farm import FarmService, PostgresFarmRepository

        def admin_connect():
            return psycopg.connect(local_dsn("admin"))
        material = json.loads((PRIVATE / "local-admin.json").read_text())
        repository = PostgresAdminRepository(connect_factory=admin_connect,
            totp_decryptor=PostgresPgpTotpDecryptor(admin_connect, {"farm-local": material["totp_key"]}))
        farm = FarmService(PostgresFarmRepository(connect), private_storage_root=PRIVATE / "media",
                           iot_reader=FarmIotReader(connect), **weather_options(), **wechat_options(), **pond_map_options())
        app = create_admin_app(repository=repository, farm_service=farm,
            function_permission_service=FunctionPermissionService(repository),
            settings=AdminSettings(allowed_origins=frozenset({"http://127.0.0.1:4191", "http://127.0.0.1:4192"}),
                cookie_secure=False, allow_insecure_loopback=True, session_cookie_name="huahai_admin_session",
                mfa_cookie_name="huahai_admin_mfa", require_login_mfa=False, screens_enabled=True,
                disease_demo_enabled=True, sensor_config_enabled=True))
        from huahai_iot_admin.production import _disable_unimplemented_routes

        _disable_unimplemented_routes(app, repository.capabilities)
    else:
        app = create_farm_app(connect, private_storage_root=PRIVATE / "media", local_test_mode=True,
                              iot_reader=FarmIotReader(connect), **weather_options(), **wechat_options(), **pond_map_options())
    uvicorn.run(app, host="127.0.0.1", port=8942 if args.admin else 8941, access_log=False)


if __name__ == "__main__":
    main()
