"""显式audit库两事务回归；保留合成空塘，归属绑定清理并排空，原始观测不改。"""

import json
import time
from uuid import uuid4

import psycopg
from test_history_projection_postgres import database as database
from test_history_projection_postgres import set_scope

from huahai_iot_farm.history_projection_worker import process_once


def test_metadata_commit_during_uncommitted_bootstrap_keeps_canonical_B_complete(database, tmp_path):
    target, owner = database["target"], database["owner"]
    UNIT = str(database["unit"])
    HERE = tmp_path
    binding = publisher = None

    def scope(c):
        set_scope(c, database)
        return database["org"], database["station"]

    def login_settings():
        return database["indexer"]

    def drain(c):
        counts = dict(processed=0, queued=0, errors=0, advanced=0)
        for number in range(3000):
            value = process_once(c, 32)
            assert value["state"] != "CONTRACT_MISMATCH"
            for key in counts:
                counts[key] += value.get(key, 0)
            assert counts["errors"] == 0
            if value["state"] == "IDLE":
                return {**counts, "calls": number + 1}
        raise AssertionError("bounded bootstrap did not drain")

    report = {
        "target": target["target"],
        "scope": "normal LOGIN process_batch + concurrent committed metadata; raw unchanged",
    }
    with psycopg.connect(**owner) as c:
        org, station = scope(c)
        assert (
            c.execute("SELECT count(*) FROM farm.history_projection_tasks WHERE phase<>'DONE'").fetchone()[0]
            == 0
        )
        group = c.execute("SELECT group_id FROM farm.production_units WHERE unit_id=%s", (UNIT,)).fetchone()[
            0
        ]
        row = c.execute(
            "SELECT e.event_id,e.gateway_id,e.observed_at_ms,e.frozen->>'point_id',"
            "e.frozen->>'channel_id',(e.frozen->>'metric_code')::integer FROM iot.channel_ingest e "
            "JOIN iot.measurement_points m ON m.point_id::text=e.frozen->>'point_id' "
            "AND m.station_id=e.station_id LEFT JOIN farm.history_projection_coverage h "
            "ON h.organization_id=%s AND h.gateway_id=e.gateway_id "
            "AND h.utc_hour_index=floor(e.observed_at_ms::numeric/3600000)::bigint "
            "WHERE e.station_id=%s AND e.state='STORED' AND e.stored_at IS NOT NULL "
            "AND h.gateway_id IS NULL AND NOT EXISTS(SELECT 1 FROM farm.unit_point_bindings b "
            "WHERE b.organization_id=%s AND b.point_id=m.point_id "
            "AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0) "
            "AND(b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))) "
            "ORDER BY e.observed_at_ms DESC,e.event_id LIMIT 1",
            (org, station, org),
        ).fetchone()
        assert row is not None
        event, gw, first, point, channel, metric = row
        last = first + 1
        before = c.execute(
            "SELECT to_jsonb(r) FROM farm.screen_pond_channel_rows(%s,%s,%s,false,%s,%s,%s) r "
            "WHERE event_id=%s",
            (UNIT, first, last, gw, channel, metric, event),
        ).fetchone()
        assert before and before[0]["provenance"]["basis"] == "LEGACY_CONFIRMED"
        unit_b = uuid4()
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND',%s)",
            (unit_b, org, station, group, "150 race fixture B " + str(unit_b)[:8]),
        )
        assert c.execute("SELECT farm.can_read_unit(%s)", (unit_b,)).fetchone()[0]
        assert (
            c.execute("SELECT farm.history_request_window(%s,%s,%s)", (UNIT, first, last)).fetchone()[0] > 0
        )
        report.update(
            event_id=str(event),
            unit_a=UNIT,
            unit_b=str(unit_b),
            since_ms=first,
            until_ms=last,
            before_A_basis=before[0]["provenance"]["basis"],
        )
    try:
        publisher = psycopg.connect(**login_settings())
        publisher.execute("SET LOCAL statement_timeout='5s'")
        report["publisher_batch"] = publisher.execute("SELECT farm.history_process_batch(32)").fetchone()[0]
        assert report["publisher_batch"]["processed"] > 0 and report["publisher_batch"]["errors"] == 0
        with psycopg.connect(**owner) as metadata:
            scope(metadata)
            assert (
                metadata.execute(
                    "SELECT count(*) FROM farm.history_sample_projection WHERE event_id=%s", (event,)
                ).fetchone()[0]
                == 0
            )
            assert (
                metadata.execute(
                    "SELECT count(*) FROM farm.history_projection_tasks WHERE event_id=%s", (event,)
                ).fetchone()[0]
                == 0
            )
            began = time.monotonic()
            binding = metadata.execute(
                "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,"
                "valid_from,valid_until) VALUES(%s,%s,%s,%s,to_timestamp(%s/1000.0),"
                "to_timestamp(%s/1000.0)) RETURNING binding_id",
                (org, station, unit_b, point, first, last),
            ).fetchone()[0]
            report["metadata_range_tasks"] = metadata.execute(
                "SELECT count(*) FROM farm.history_projection_tasks WHERE kind='RANGE' AND gateway_id=%s "
                "AND since_ms<=%s AND until_ms>%s",
                (gw, first, first),
            ).fetchone()[0]
        report["metadata_commit_seconds"] = time.monotonic() - began
        publisher.commit()
        publisher.close()
        publisher = None
        with psycopg.connect(**login_settings(), autocommit=True) as worker:
            report["drain"] = drain(worker)
        with psycopg.connect(**owner) as c:
            scope(c)
            actual = c.execute(
                "SELECT farm.history_index_catalog(%s,%s,%s)", (unit_b, first, last)
            ).fetchone()[0]
            expected = c.execute(
                "SELECT farm.screen_pond_history_channels(%s,%s,%s)", (unit_b, first, last)
            ).fetchone()[0]
            assert expected, "fixture must prove B nonempty via actual canonical"
            selected = next(x for x in expected if x["channel_id"] == channel and x["metric_code"] == metric)
            series_args = (
                unit_b,
                metric,
                first,
                last,
                False,
                selected["gateway_id"],
                channel,
                selected["point_id"],
                selected["physical_asset_id"],
                selected["asset_id"],
                48,
                selected["unit"],
                selected["physical_asset_id"] is None,
            )
            series = c.execute(
                "SELECT farm.history_index_series(" + ",".join(["%s"] * 13) + ")", series_args
            ).fetchone()[0]
            canonical_series = c.execute(
                "SELECT farm.screen_pond_telemetry(" + ",".join(["%s"] * 13) + ")", series_args
            ).fetchone()[0]
            assert canonical_series
            report.update(
                canonical_B_sources=len(expected),
                actual_B_state=actual["state"],
                actual_B_sources=len(actual["items"]),
                canonical_equals_actual=actual["items"] == expected,
                actual_B_items=actual["items"],
                canonical_B_items=expected,
                canonical_B_points=len(canonical_series),
                actual_B_points=len(series["items"]),
                series_json_equal=series["items"] == canonical_series,
            )
            assert (
                report["metadata_range_tasks"] > 0
                and actual["state"] == "READY"
                and actual["items"] == expected
            )
            assert series["state"] == "READY" and series["items"] == canonical_series
            report["result"] = "GREEN_CANONICAL_B_COMPLETE"
    finally:
        if publisher is not None:
            publisher.rollback()
            publisher.close()
        if binding is not None:
            with psycopg.connect(**owner) as c:
                scope(c)
                c.execute("DELETE FROM farm.unit_point_bindings WHERE binding_id=%s", (binding,))
            with psycopg.connect(**login_settings(), autocommit=True) as worker:
                report["cleanup_drain"] = drain(worker)
        report["binding_removed_after_case"] = binding is not None
        output = HERE / ("150-bootstrap-race-green-" + str(time.time_ns()) + ".json")
        output.write_text(json.dumps(report, indent=2))
        output.chmod(0o600)
    print(json.dumps({k: v for k, v in report.items() if not k.endswith("_items")}), flush=True)
