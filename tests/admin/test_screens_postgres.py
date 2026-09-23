"""Real PostgreSQL contract checks; requires a disposable migrated test DB."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.screens import ScreenConfig
from huahai_iot_admin.screens_repository import PostgresScreenStore
from huahai_iot_admin.security import hash_admin_password


def test_postgres_screens_persistence_cas_immutable_and_rpc_only():
    dsn = os.getenv("HUAI_SCREEN_PG_TEST_DSN")
    if not dsn:
        pytest.skip("HUAI_SCREEN_PG_TEST_DSN must point to disposable migrated database")
    assert psycopg.conninfo.conninfo_to_dict(dsn)["dbname"].startswith("huahai_admin_adapter_test_")

    def connect():
        return psycopg.connect(psycopg.conninfo.make_conninfo(dsn, user="huahai_admin_login"))

    repo = PostgresAdminRepository(connect_factory=connect)
    now = datetime.now(UTC)
    with psycopg.connect(dsn, autocommit=True) as c:
        org = c.execute(
            "INSERT INTO iot.organizations(name,status) VALUES('screen-org','INACTIVE') RETURNING "
            "organization_id"
        ).fetchone()[0]
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        station = c.execute(
            "INSERT INTO iot.stations(organization_id,station_code,name,station_type,status) "
            "VALUES(%s,%s,'Screen base','AQUACULTURE','INACTIVE') RETURNING station_id",
            (org, "S-" + uuid4().hex[:12]),
        ).fetchone()[0]
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        uid = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,'Screen admin',%s,'ACTIVE','ENROLLED') RETURNING user_id",
            ("screen-" + uuid4().hex, hash_admin_password("test-only-screen-password!")),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE "
            "role_code='ORG_ADMIN'",
            (uid,),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org)
        )
        c.execute(
            "INSERT INTO "
            "iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,public.pgp_sym_encrypt('JBSWY3DPEHPK3PXP','fixture'),'test',now())",
            (uid,),
        )
    token = uuid4().hex * 2
    repo.create_session(
        AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=str(uid),
            user_version=1,
            token_hash=token,
            csrf_hash="a" * 64,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(hours=1),
            absolute_expires_at=now + timedelta(hours=8),
            auth_time=now,
            mfa_assurance=True,
        )
    )
    repo._current_token_hash.set(token)
    store = PostgresScreenStore(repo)
    state = {
        "storage_version": 0,
        "screen": {
            "station_id": str(station),
            "organization_id": str(org),
            "station_name": "Screen base",
            "slug": str(station),
            "status": "ACTIVE",
            "version": 0,
            "published_revision_id": None,
        },
        "draft": {"version": 1, "config": ScreenConfig().model_dump()},
        "revisions": [],
        "idempotency": {},
    }
    with psycopg.connect(dsn, autocommit=True) as c:
        if c.execute("SELECT to_regclass('iot.sensor_configuration_versions')").fetchone()[0]:
            gateway = c.execute(
                "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) "
                "VALUES(%s,%s,%s,%s,'PENDING') RETURNING gateway_id",
                (station, "GW-" + uuid4().hex[:10], "NODE-" + uuid4().hex[:10], uuid4().hex),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,"
                "valid_from,valid_until,created_by) VALUES(%s,1,%s,'test',now()-interval '1 day',"
                "now()+interval '1 day',%s)",
                (gateway, "1" * 64, uid),
            )
            c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
            node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
            payload = json.dumps(
                {
                    "devices": [
                        {
                            "asset_id": "asset",
                            "point_id": "point",
                            "enabled": True,
                            "channels": [
                                {
                                    "channel_id": "temperature",
                                    "channel_key": "temp",
                                    "binding_revision": 1,
                                    "enabled": True,
                                }
                            ],
                            "template": {
                                "outputs": [{"channel_key": "temp", "metric_code": 42403, "unit": "C"}]
                            },
                        }
                    ]
                }
            )
            c.execute(
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
                "canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
                (gateway, node, station, payload, "2" * 64, uid),
            )
            c.execute(
                "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
                "reported_hash,sync_status) VALUES(%s,2,1,%s,'WAITING_DEVICE')",
                (gateway, "2" * 64),
            )
            from huahai_iot_admin.screens_channels import ScreenChannelReader

            catalog = ScreenChannelReader(repo).catalog(repo.get_station(str(station)))
            assert len(catalog) == 1 and catalog[0]["config_revision"] == 1
            assert catalog[0]["channel_id"] == "temperature"
            state["draft"]["config"]["channel_refs"] = [
                {"gateway_id": str(gateway), "channel_id": "temperature"}
            ]
            if c.execute(
                "SELECT to_regprocedure('admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint)')"
            ).fetchone()[0]:
                from psycopg.types.json import Jsonb

                frozen = {
                    "channel_id": "temperature",
                    "metric_code": 42403,
                    "config_revision": 1,
                    "binding_revision": 1,
                    "observed_at_ms": int(now.timestamp() * 1000),
                    "value": 24.5,
                    "quality": "SUSPECT",
                    "unit": "C",
                }
                c.execute(
                    "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
                    "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
                    "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
                    (
                        gateway,
                        station,
                        uuid4().hex,
                        "4" * 64,
                        Jsonb(frozen),
                        uuid4().hex * 2,
                        frozen["observed_at_ms"],
                        frozen["observed_at_ms"],
                    ),
                )
                actual = ScreenChannelReader(repo).observations(str(gateway), "temperature")
                assert len(actual) == 1 and actual[0]["value"] == 24.5

    result = store.save("station", str(station), 0, state, action="screen.configure", reason="test draft")
    store.validate_contract()
    assert result["storage_version"] == 1
    assert PostgresScreenStore(repo).get("station", str(station)) == result
    with pytest.raises(MetadataRepositoryError, match="database rejected") as error:
        store.save("station", str(station), 0, state, action="screen.configure", reason="stale")
    assert error.value.reason_code == "VERSION_CONFLICT"
    revision = {
        "revision_id": str(uuid4()),
        "revision_no": 1,
        "config": ScreenConfig(title="Published").model_dump(),
        "published_by": str(uid),
        "published_at": now.isoformat(),
        "hash": "test",
    }
    state = deepcopy(result)
    state["revisions"].append(revision)
    state["screen"].update(version=1, published_revision_id=revision["revision_id"])
    result = store.save("station", str(station), 1, state, action="screen.publish", reason="test publish")
    corrupt = deepcopy(result)
    corrupt["revisions"][0]["config"]["title"] = "tampered"
    with pytest.raises(MetadataRepositoryError) as error:
        store.save("station", str(station), 2, corrupt, action="screen.configure", reason="tamper")
    assert error.value.reason_code == "SCREEN_REVISION_IMMUTABLE"
    invalid = deepcopy(result)
    invalid["draft"]["config"]["title"] = None
    with pytest.raises(MetadataRepositoryError) as invalid_error:
        store.save("station", str(station), 2, invalid, action="screen.configure", reason="invalid")
    assert invalid_error.value.reason_code == "SCREEN_CONFIG_INVALID"

    def concurrent_save(index):
        independent = PostgresAdminRepository(connect_factory=connect)
        independent._current_token_hash.set(token)
        current = deepcopy(result)
        current["draft"]["config"]["title"] = f"writer {index}"
        try:
            PostgresScreenStore(independent).save(
                "station", str(station), 2, current, action="screen.configure", reason="race"
            )
            return "ok"
        except MetadataRepositoryError as error:
            return error.reason_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(concurrent_save, (1, 2)))
    assert outcomes.count("ok") == 1
    assert outcomes.count("VERSION_CONFLICT") == 1

    profile = {
        "storage_version": 0,
        "version": 1,
        "config": ScreenConfig(company_name="Company brand").model_dump(),
        "revisions": [],
        "idempotency": {},
        "published_revision_id": None,
    }
    company = store.save(
        "organization", str(org), 0, profile, action="screen.template.configure", reason="company draft"
    )
    company_revision = {
        "revision_id": str(uuid4()),
        "revision_no": 1,
        "config": profile["config"],
        "published_by": str(uid),
        "published_at": now.isoformat(),
        "hash": "test",
    }
    company["revisions"].append(company_revision)
    company["published_revision_id"] = company_revision["revision_id"]
    company["version"] = 2
    saved_company = store.save(
        "organization", str(org), 1, company, action="screen.template.publish", reason="company publish"
    )
    assert saved_company["published_revision_id"] == company_revision["revision_id"]
    with pytest.raises(MetadataRepositoryError):
        repo._protected_rpc("organization.update", "SELECT true", organization_id=str(org), write=True)
    with psycopg.connect(dsn, autocommit=True) as owner:
        foreign_org = owner.execute(
            "INSERT INTO iot.organizations(name,status) VALUES('foreign','INACTIVE') "
            "RETURNING organization_id"
        ).fetchone()[0]
        owner.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (foreign_org,))
    with pytest.raises(MetadataRepositoryError):
        store.save(
            "organization",
            str(foreign_org),
            0,
            profile,
            action="screen.template.configure",
            reason="forbidden",
        )

    with connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM iot.screen_configuration_state")
    with psycopg.connect(dsn, autocommit=True) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM iot.audit_logs WHERE object_type='screen' AND object_id=%s",
                (str(station),),
            ).fetchone()[0]
            == 3
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until) "
            "VALUES(%s,%s,now()-interval '2 days',now()-interval '1 day')",
            (uid, station),
        )
    with pytest.raises(MetadataRepositoryError):
        store.get("station", str(station))
