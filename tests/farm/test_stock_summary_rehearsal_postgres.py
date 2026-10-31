"""只在显式指定的临时审计库验证026；不读取或初始化日常联调库。"""

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from huahai_iot_farm import production
from huahai_iot_farm.models import ProductionEvent
from huahai_iot_farm.repository import Tx


def rehearsal_dsns():
    names = ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]
    if not all(os.environ.get(name) for name in names):
        pytest.skip("仅在显式指定的临时审计库运行")
    dsns = [Path(os.environ[name]).read_text().strip() for name in names]
    settings = [conninfo_to_dict(dsn) for dsn in dsns]
    for setting in settings:
        assert setting.get("host") == "127.0.0.1", "必须使用本机临时审计库"
        assert setting.get("port") == os.environ.get("HUAI_FARM_REHEARSAL_PORT", "55461"), "必须使用显式本地隔离PostgreSQL端口"
        assert setting.get("dbname", "").startswith("huahai_farm_audit_"), "禁止访问日常联调库"
    assert settings[0]["dbname"] == settings[1]["dbname"], "两种身份必须连接同一临时审计库"
    return dsns


@pytest.fixture
def stock_audit_tx():
    owner_dsn, runtime_dsn = rehearsal_dsns()
    keys = ["organization", "station", "actor", "species", "group", "unit"]
    ids = {key: uuid4() for key in keys}
    with psycopg.connect(owner_dsn) as owner:
        owner.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'首放更正临时审计公司')",
            (ids["organization"],),
        )
        owner.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'首放更正临时基地','AQUACULTURE')",
            (ids["station"], ids["organization"], "STOCK-AUDIT-" + str(uuid4())),
        )
        owner.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' "
            "WHERE station_id=%s",
            (ids["station"],),
        )
        owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'临时审计员工')", (ids["actor"],)
        )
        owner.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','ALL_COMPANY')",
            (ids["organization"], ids["actor"]),
        )
        owner.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai')",
            (ids["station"], ids["organization"]),
        )
        owner.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'临时审计组')",
            (ids["group"], ids["organization"], ids["station"]),
        )
        owner.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','临时审计塘')",
            (ids["unit"], ids["organization"], ids["station"], ids["group"]),
        )
        owner.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE','临时审计鱼种',%s,'尾')",
            (ids["species"], ids["organization"], str(uuid4())),
        )
    with psycopg.connect(runtime_dsn, row_factory=dict_row) as connection:
        try:
            connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            assert (
                connection.execute("SELECT current_user AS name").fetchone()["name"] == "huahai_farm_runtime"
            )
            connection.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                (str(ids["actor"]), str(ids["organization"])),
            )
            yield Tx(connection, ids["actor"], ids["organization"]), ids
        finally:
            connection.rollback()


@pytest.mark.parametrize("count,weight", [("90", None), (None, "12.5")])
def test_stock_summary_matches_current_revision_and_trigger_stays_narrow(stock_audit_tx, count, weight):
    tx, ids = stock_audit_tx
    first = ProductionEvent(
        client_command_id=uuid4(),
        event_type="STOCK",
        unit_id=ids["unit"],
        species_id=ids["species"],
        count="100",
        occurred_at=datetime(2026, 10, 15, 8, tzinfo=UTC),
    )
    original = production.post(tx, first)
    batch_id = original["batch_id"]
    opened = tx.cycle(original["cycle_id"])["opened_at"]
    with pytest.raises(psycopg.Error, match="current correction evidence"), tx.connection.transaction():
        tx.execute("UPDATE iot.production_batches SET initial_quantity=91 WHERE batch_id=%s", (batch_id,))
    changed = first.model_copy(
        update={
            "client_command_id": uuid4(),
            "cycle_id": original["cycle_id"],
            "batch_id": batch_id,
            "count": count,
            "weight_kg": weight,
            "occurred_at": datetime(2026, 10, 16, 18, tzinfo=UTC),
        }
    )
    corrected = production.post(
        tx, changed, old=tx.record(original["record_id"], True, True), reason="首放日期和数量核对更正"
    )
    summary = tx.one("SELECT * FROM iot.production_batches WHERE batch_id=%s", (batch_id,))
    assert summary["start_date"] == date(2026, 10, 17)
    assert summary["initial_quantity"] == (Decimal(count) if count else None)
    assert tx.balance(original["cycle_id"])["count"] == (Decimal(count) if count else None)
    assert tx.cycle(original["cycle_id"])["opened_at"] == changed.occurred_at
    boundary = tx.one(
        "SELECT * FROM farm.cycle_start_revisions WHERE trigger_revision_id=%s", (corrected["revision_id"],)
    )
    assert boundary["previous_opened_at"] == opened and boundary["opened_at"] == changed.occurred_at
    assert tx.record(original["record_id"])["current_revision_id"] == corrected["revision_id"]
    assert (
        len(tx.all("SELECT * FROM farm.record_revisions WHERE record_id=%s", (original["record_id"],))) == 2
    )
    for update in ["initial_quantity=92", "start_date='2026-10-18'"]:
        with pytest.raises(psycopg.Error, match="current correction evidence"), tx.connection.transaction():
            tx.execute("UPDATE iot.production_batches SET " + update + " WHERE batch_id=%s", (batch_id,))
    for update, message in [
        ("species='unauthorized'", "identity is immutable"),
        ("farm_managed=false", "ownership is immutable"),
        ("status='COMPLETED'", "lifecycle evidence is required"),
    ]:
        with pytest.raises(psycopg.Error, match=message), tx.connection.transaction():
            tx.execute("UPDATE iot.production_batches SET " + update + " WHERE batch_id=%s", (batch_id,))
