"""显式35003审计库：owner-origin降会话API，真实并发写/首次bootstrap；不改角色和原始事实。"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from test_history_projection_postgres import database as database
from test_history_projection_postgres import set_scope

from huahai_iot_admin import screen_ponds
from huahai_iot_farm import history_projection
from huahai_iot_farm.history_projection_worker import process_once
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository, Tx
from huahai_iot_farm.service import FarmService


def test_owner_origin_api_readonly_survives_concurrent_derived_writer_and_commits_first_bootstrap(
    database, tmp_path
):
    assert database["target"]["database_oid"] == 35003
    report = {
        "scope": "local35003 owner-origin SET SESSION AUTHORIZATION API; not a normal API password LOGIN",
        "raw_or_business_or_sql_role_changes": False,
        "phases": [],
        "writer_commits": 0,
        "sqlstates": [],
    }
    with psycopg.connect(**database["owner"]) as owner:
        set_scope(owner, database)
        assert owner.execute("SELECT farm._history_contract_ok()").fetchone()[0]
        raw_before = owner.execute("SELECT count(*) FROM iot.channel_ingest").fetchone()[0]
        gateway, earliest = owner.execute(
            "SELECT gateway_id,min(observed_at_ms) FROM farm.history_sample_projection WHERE unit_id=%s "
            "AND state='RESOLVED' AND source_type='DEVICE' GROUP BY gateway_id "
            "ORDER BY count(*) DESC LIMIT 1",
            (database["unit"],),
        ).fetchone()
        event, observed = owner.execute(
            "SELECT e.event_id,e.observed_at_ms FROM iot.channel_ingest e "
            "LEFT JOIN farm.history_projection_coverage c ON c.organization_id=%s "
            "AND c.gateway_id=e.gateway_id "
            "AND c.utc_hour_index=floor(e.observed_at_ms::numeric/3600000)::bigint "
            "WHERE e.gateway_id=%s AND e.state='STORED' AND e.stored_at IS NOT NULL "
            "AND e.observed_at_ms<%s AND c.gateway_id IS NULL "
            "ORDER BY e.observed_at_ms DESC,e.event_id LIMIT 1",
            (database["org"], gateway, earliest),
        ).fetchone()
        expected = owner.execute(
            "SELECT farm.screen_pond_history_channels(%s,%s,%s)", (database["unit"], observed, observed + 1)
        ).fetchone()[0]
        assert expected, "fixture must contain a proven source, not an empty window"
    report.update(event_id=str(event), since_ms=observed, until_ms=observed + 1)

    def connect_api():
        connection = psycopg.connect(**database["owner"], autocommit=True)
        assert (
            connection.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
            == 35003
        )
        connection.execute("SET SESSION AUTHORIZATION huahai_farm_api")
        connection.autocommit = False
        return connection

    def concurrent_writer():
        with psycopg.connect(**database["owner"]) as writer:
            writer.execute("SET LOCAL lock_timeout='500ms'")
            writer.execute("SET LOCAL statement_timeout='5s'")
            # A real concurrent row-version write without changing any head value or source fact.
            writer.execute(
                "UPDATE farm.history_projection_heads SET updated_at=updated_at "
                "WHERE organization_id=%s AND gateway_id=%s",
                (database["org"], gateway),
            )
        report["writer_commits"] += 1

    class ObservedRepository(PostgresFarmRepository):
        legacy_read = False
        inject_writer = True

        def run(self, actor, org, operation, **options):
            def observed_operation(tx):
                original = tx.one
                identity = original(
                    "SELECT session_user,current_user,current_setting('transaction_isolation') AS isolation,"
                    "current_setting('transaction_read_only') AS readonly"
                )
                assert identity["session_user"] == identity["current_user"] == "huahai_farm_api"
                report["phases"].append({"org": str(org) if org else None, **identity})

                def one(sql, parameters=()):
                    row = original(sql, parameters)
                    if (
                        self.inject_writer
                        and (options.get("read_only") or self.legacy_read)
                        and "SELECT farm.history_index_catalog(" in sql
                        and isinstance(row, dict)
                        and row.get("value", {}).get("state") == "BUILDING"
                    ):
                        concurrent_writer()
                    return row

                tx.one = one
                try:
                    return operation(tx)
                except psycopg.Error as error:
                    report["sqlstates"].append(error.sqlstate)
                    raise

            return super().run(actor, org, observed_operation, **options)

    repo = ObservedRepository(connect_api)
    service = FarmService(
        repo, private_storage_root=tmp_path / "storage", load_alert_provider_from_environment=False
    )
    user = SimpleNamespace(user_id=database["admin"])
    station = SimpleNamespace(
        station_id=database["station"],
        organization_id=database["org"],
        data_truth="FIELD_UNVERIFIED",
        source_type="DEVICE",
        truth_label="local clone",
    )
    config = {"modules": ["trends"], "metric_codes": [], "channel_refs": []}
    first = datetime.fromtimestamp(observed / 1000, UTC)

    def read():
        return screen_ponds.history_channels(
            service,
            user,
            station,
            "local-readonly-audit",
            config,
            database["unit"],
            start=first,
            end=first + timedelta(milliseconds=1),
        )

    def legacy(service, user, station, revision, config, unit, operation):
        return service.run(screen_ponds._actor(service, user, station), station.organization_id, operation)

    repo.legacy_read = True
    with patch.object(screen_ponds, "_run_history_read", legacy):
        try:
            read()
        except FarmError as error:
            report["old_serializable_result"] = {"code": error.code, "status": error.status}
        else:
            report["old_serializable_result"] = {"unexpected_success": True}
    assert report["old_serializable_result"] == {"code": "RETRYABLE_UNAVAILABLE", "status": 503}, report
    assert report["sqlstates"] == ["40001"] * 3, report

    try:
        repo.legacy_read = False
        result = read()
        assert result["module_status"] == "UPDATING" and result["complete"] is False and result["items"] == []
        with psycopg.connect(**database["owner"]) as owner:
            assert (
                owner.execute(
                    "SELECT count(*) FROM farm.history_projection_tasks WHERE kind='BOOTSTRAP' "
                    "AND organization_id=%s AND gateway_id=%s AND since_ms<=%s AND until_ms>%s",
                    (database["org"], gateway, observed, observed),
                ).fetchone()[0]
                == 1
            )
        assert any(p["isolation"] == "read committed" and p["readonly"] == "on" for p in report["phases"])
        report["new_readonly_result"] = {
            "module_status": result["module_status"],
            "complete": result["complete"],
        }
    finally:
        repo.inject_writer = False
        with psycopg.connect(**database["indexer"], autocommit=True) as indexer:
            for _number in range(2000):
                batch = process_once(indexer, 32)
                assert batch["state"] != "CONTRACT_MISMATCH" and batch.get("errors", 0) == 0
                if batch["state"] == "IDLE":
                    break
            else:
                raise AssertionError("local derived bootstrap did not drain")
            report["indexer_calls"] = _number + 1
    final = read()
    assert final["complete"] is True and final["module_status"] == "OK" and final["items"]
    with psycopg.connect(**database["owner"]) as owner:
        assert owner.execute("SELECT count(*) FROM iot.channel_ingest").fetchone()[0] == raw_before
        assert owner.execute("SELECT farm._history_contract_ok()").fetchone()[0]
    report.update(
        raw_rows_preserved=raw_before,
        final_sources=len(final["items"]),
        old_raw_canonical_sources=len(expected),
        final_complete=True,
    )
    (tmp_path / "screen-readonly-pg-receipt.json").write_text(json.dumps(report, indent=2, default=str))


def test_actual_sql_zero_on_contract_drift_is_rejected_by_public_probe(database, tmp_path):
    """仅本地事务临时改一条派生合同期望；原定义/权限/事实均不改，最终ROLLBACK。"""
    assert database["target"]["database_oid"] == 35003
    signature = "farm._history_classify_batch(uuid[])"
    with psycopg.connect(**database["owner"]) as c:
        try:
            set_scope(c, database)
            original = c.execute(
                "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature=%s",
                (signature,),
            ).fetchone()[0]
            assert (
                c.execute(
                    "UPDATE farm.history_projection_contract SET expected_fingerprint=repeat('0',32) "
                    "WHERE signature=%s",
                    (signature,),
                ).rowcount
                == 1
            )
            c.execute("SET LOCAL SESSION AUTHORIZATION huahai_farm_api")
            assert c.execute("SELECT session_user,current_user").fetchone() == (
                "huahai_farm_api",
                "huahai_farm_api",
            )
            assert (
                c.execute(
                    "SELECT has_function_privilege(current_user,'farm._history_contract_ok()','EXECUTE')"
                ).fetchone()[0]
                is False
            )
            c.row_factory = psycopg.rows.dict_row
            tx = Tx(c, database["actor"], database["org"])
            tx.iam_stations = [str(database["station"])]
            observed = database["template"]["observed_at_ms"]
            actual = tx.one(
                "SELECT farm.history_request_window(%s,%s,%s) AS queued",
                (database["unit"], observed, observed + 1),
            )
            assert actual == {"queued": 0}
            try:
                history_projection.request_window(tx, database["unit"], observed, observed + 1)
            except FarmError as error:
                assert (error.code, error.status) == ("HISTORY_INDEX_UNAVAILABLE", 503)
            else:
                raise AssertionError("contract mismatch zero must not become UPDATING")
        finally:
            c.rollback()
    with psycopg.connect(**database["owner"]) as fresh:
        assert (
            fresh.execute(
                "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature=%s",
                (signature,),
            ).fetchone()[0]
            == original
        )
        assert fresh.execute("SELECT farm._history_contract_ok()").fetchone()[0]
    (tmp_path / "screen-zero-contract-pg-receipt.json").write_text(
        json.dumps(
            {
                "scope": "local35003 owner-origin LOCAL SESSION AUTHORIZATION API; not normal password LOGIN",
                "actual_sql_request_return": 0,
                "private_contract_execute_privilege": False,
                "public_1ms_probe_rejected_contract_mismatch": True,
                "status": 503,
                "temporary_contract_data_change_rolled_back": True,
                "fresh_contract_restored": True,
                "source_function_or_schema_or_role_or_business_changes": False,
            },
            indent=2,
        )
    )
