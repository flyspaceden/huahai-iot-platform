"""Disposable PostgreSQL migration proof: source identity, same-metric rules and scope."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
from test_disease_demo_postgres import (
    read_sql,
    test_water_monitor_migration_scope_cas_and_config_history as prior,
)

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.water_monitor import MonitorRule, PostgresMonitorStore

ROOT = Path(__file__).resolve().parents[2]


def test_water_channels_migration_preserves_existing_state_and_scopes_multiple_ph():
    dsn = os.environ.get("WATER_MONITOR_TEST_DSN")
    if not dsn:
        pytest.skip("isolated WATER_MONITOR_TEST_DSN required")
    assert conninfo_to_dict(dsn)["dbname"].startswith("huahai_disease_demo_test_water_")
    prior()
    with psycopg.connect(dsn, autocommit=True) as db:
        original = db.execute(
            "SELECT station_id,config,state FROM iot.water_monitor_commissioning"
        ).fetchall()
        for file in [
            "sensor_config/001_configuration_journal.sql",
            "sensor_config/002_template_catalog.sql",
            "sensor_config/005_measurement_points.sql",
            "screens/000_iam_isolation.sql",
            "screens/001_screens.sql",
            "migrations/025_water_monitor_defaults.sql",
            "migrations/026_water_sensor_channels.sql",
            "migrations/026_water_sensor_channels.sql",
        ]:
            db.execute(read_sql(ROOT / "sql/postgresql" / file))
        assert (
            db.execute("SELECT station_id,config,state FROM iot.water_monitor_commissioning").fetchall()
            == original
        )
        org = db.execute(
            "SELECT organization_id FROM iot.stations WHERE station_code='aquaculture_station_01'"
        ).fetchone()[0]
        actor = db.execute(
            "SELECT user_id FROM iam.admin_users WHERE login_name='disease-demo-manager'"
        ).fetchone()[0]
        station = db.execute(
            "INSERT INTO iot.stations(organization_id,station_code,name,station_type,status,source_type) VALUES(%s,%s,'Freshwater','AQUACULTURE','INACTIVE','DEVICE') RETURNING station_id",
            (org, uuid4().hex),
        ).fetchone()[0]
        db.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        node = uuid4().hex
        gateway = db.execute(
            "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) VALUES(%s,%s,%s,%s,'PENDING') RETURNING gateway_id",
            (station, uuid4().hex, node, uuid4().hex),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until,created_by) VALUES(%s,1,%s,'test',now()-interval '1 day',now()+interval '1 day',%s)",
            (gateway, "1" * 64, actor),
        )
        db.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        devices = []
        for index, (model, code, unit) in enumerate(
            [("独立pH探头", 41202, "—"), ("氨氮三合一", 41202, "—"), ("蓝绿藻探头", 41209, "cells/mL")]
        ):
            template_id = "water-test-" + str(index)
            draft = db.execute(
                "INSERT INTO iot.sensor_template_drafts(organization_id,template_id,manufacturer,model_name,protocol_type,source_ref,created_by) VALUES(%s,%s,'test',%s,'MODBUS_RTU','test',%s) RETURNING draft_id",
                (org, template_id, model, actor),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufacturer,model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,source_draft_id,published_by) VALUES(%s,%s,1,'test',%s,'MODBUS_RTU','{}',%s,'[]','[]',%s,%s)",
                (org, template_id, model, hashlib.sha256(template_id.encode()).hexdigest(), draft, actor),
            )
            devices.append(
                {
                    "asset_id": str(uuid4()),
                    "point_id": str(uuid4()),
                    "bus_id": "rs485-1",
                    "modbus_address": index + 7,
                    "enabled": True,
                    "template": {
                        "template_id": template_id,
                        "version": 1,
                        "outputs": [{"channel_key": "value", "metric_code": code, "unit": unit}],
                    },
                    "channels": [
                        {
                            "channel_id": str(uuid4()),
                            "channel_key": "value",
                            "binding_revision": 1,
                            "enabled": True,
                        }
                    ],
                }
            )
        payload = json.dumps({"devices": devices})
        digest = hashlib.sha256(payload.encode()).hexdigest()
        db.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
            (gateway, node, station, payload, digest, actor),
        )
        db.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')",
            (gateway, digest),
        )
    login = make_conninfo(
        **{**conninfo_to_dict(dsn), "user": "huahai_admin_login", "password": "disease-demo-test-only"}
    )
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(login))
    now = datetime.now(UTC)
    token = uuid4().hex * 2
    repo.create_session(
        AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=str(actor),
            user_version=1,
            token_hash=token,
            csrf_hash="c" * 64,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(minutes=15),
            absolute_expires_at=now + timedelta(hours=8),
            auth_time=now,
            mfa_assurance=True,
        )
    )
    repo.resolve_session(token, now)
    target = SimpleNamespace(station_id=str(station), organization_id=str(org))
    store = PostgresMonitorStore(repo)
    channels = repo._protected_rpc(
        "station.read",
        "SELECT admin_rpc.screen_channels(%s::uuid)",
        (str(station),),
        organization_id=str(org),
        station_id=str(station),
    )
    assert {c["model_name"] for c in channels} == {"独立pH探头", "氨氮三合一", "蓝绿藻探头"}
    assert {c["modbus_address"] for c in channels} == {7, 8, 9}
    initial = store.initialize(target)
    assert len(initial["config"]["rules"]) == 1 and initial["config"]["rules"][0]["metric_code"] == 41209
    assert initial["config"]["rules"][0]["maximum"] is None
    rules = [
        {**MonitorRule(metric_code=c["metric_code"], channel_id=c["channel_id"]).model_dump(), "binding": c}
        for c in channels
    ]
    cfg = {
        "enabled": True,
        "unit_name": "test",
        "note": "test",
        "configured_at": now.isoformat(),
        "rules": rules,
    }

    def command(key):
        return WriteCommand(
            actor_id=str(actor),
            route_key="water-monitor.configure|test",
            request_hash=hashlib.sha256(key.encode()).hexdigest(),
            idempotency_key_hash=hashlib.sha256(key.encode()).hexdigest(),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=uuid4().hex,
                actor_hint=str(actor),
                action="water_monitor.configure",
                target_hint=str(station),
                result="SUCCESS",
                reason_code="WATER_MONITOR_CONFIGURED",
                occurred_at=now,
                organization_id=str(org),
                station_id=str(station),
            ),
        )

    saved = store.save(target, 1, cfg, command("three-channels"))
    assert len(saved["value"]["config"]["rules"]) == 3
    assert store.save(target, 1, cfg, command("three-channels"))["replayed"]
    for key, invalid in [
        ("duplicate", [rules[0], rules[0]]),
        ("stale", [{**rules[0], "binding": {**rules[0]["binding"], "config_revision": 99}}]),
        ("foreign", [{**rules[0], "binding": {**rules[0]["binding"], "gateway_id": str(uuid4())}}]),
    ]:
        with pytest.raises(MetadataRepositoryError):
            store.save(target, 2, {**cfg, "rules": invalid}, command(key))
    assert store.read(target)["version"] == 2
    with psycopg.connect(login, autocommit=True) as db:
        with pytest.raises(psycopg.Error):
            db.execute("SELECT admin_rpc.water_monitor_initialize(%s)", (station,))
