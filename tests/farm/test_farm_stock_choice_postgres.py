"""养殖重做第一期：放苗遇未结束轮次必须明确选择；期初建账与规格。"""

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
from test_farm_postgres import (  # noqa: F401  复用专用库夹具
    I,
    ORG_PATH,
    clients,
    command,
    database,
    event,
    post,
    unit,
)

from huahai_iot_farm import models as m


def stock_body(unit_id, when="2026-10-15T08:00:00+08:00", **extra):
    fields = {"event_type": "STOCK", "occurred_at": when, "unit_id": unit_id, "species_id": I["species_id"], "count": "100"}
    return command(**{**fields, **extra})


def test_stock_into_open_cycle_requires_explicit_choice(clients):
    u = unit(clients)
    first = post(clients["farmer"], "/production/events", stock_body(u))
    response = clients["farmer"].post(
        ORG_PATH + "/production/events", json=stock_body(u, "2026-10-16T08:00:00+08:00")
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["reason_code"] == "OPEN_CYCLE_EXISTS"
    assert "先结束上一轮" in error["message"] and "加入本轮" in error["message"]

    joined = post(
        clients["farmer"], "/production/events", stock_body(u, "2026-10-16T08:00:00+08:00", join_open_cycle=True)
    )
    assert joined["cycle_id"] == first["cycle_id"]


def test_legacy_client_with_explicit_cycle_id_keeps_old_behavior(clients):
    # 0.3.13 小程序放苗时显式带 cycle_id：同轮仍可加入，异轮仍为原 409，不因新规则中断。
    u = unit(clients)
    first = post(clients["farmer"], "/production/events", stock_body(u))
    same = post(
        clients["farmer"], "/production/events", stock_body(u, "2026-10-16T08:00:00+08:00", cycle_id=first["cycle_id"])
    )
    assert same["cycle_id"] == first["cycle_id"]
    other = clients["farmer"].post(
        ORG_PATH + "/production/events", json=stock_body(u, "2026-10-16T09:00:00+08:00", cycle_id=str(uuid4()))
    )
    assert other.status_code == 409 and other.json()["error"]["reason_code"] != "OPEN_CYCLE_EXISTS"


def test_close_previous_then_stock_opens_new_cycle(clients):
    u = unit(clients)
    first = post(clients["farmer"], "/production/events", stock_body(u))
    event(clients, "CLOSE_CYCLE", first["cycle_id"], when="2026-10-20T08:00:00+08:00")
    second = post(clients["farmer"], "/production/events", stock_body(u, "2026-10-21T08:00:00+08:00"))
    assert second["cycle_id"] != first["cycle_id"]


def test_opening_balance_stock_with_estimate_and_size(clients):
    u = unit(clients)
    body = stock_body(
        u, opening_balance=True, measurement_basis="ESTIMATED", fish_per_jin="4", count="2000", weight_kg="250"
    )
    created = post(clients["farmer"], "/production/events", body)
    assert created["cycle_id"]
    owner = (Path(__file__).resolve().parents[2] / ".local/farm-dev/owner-dsn").read_text().strip()
    with psycopg.connect(owner) as connection:
        row = connection.execute(
            """SELECT e.opening_balance, e.fish_per_jin FROM farm.production_events e
            JOIN farm.business_records b ON b.current_revision_id=e.revision_id WHERE b.record_id=%s""",
            (created["record_id"],),
        ).fetchone()
    assert row == (True, Decimal("4.000"))


def test_new_fields_rejected_on_wrong_event_types(clients):
    u = unit(clients)
    for extra in ({"opening_balance": True}, {"join_open_cycle": True}):
        response = clients["farmer"].post(
            ORG_PATH + "/production/events",
            json=command(event_type="MORTALITY", occurred_at="2026-10-15T09:00:00+08:00", unit_id=u, count="1", **extra),
        )
        assert response.status_code == 422, response.text


def test_legacy_command_digest_unchanged_without_new_fields():
    body = m.ProductionEvent.model_validate(
        {
            "client_command_id": str(uuid4()),
            "event_type": "STOCK",
            "occurred_at": "2026-10-15T08:00:00+08:00",
            "unit_id": str(uuid4()),
            "species_id": str(uuid4()),
            "count": "1",
        }
    )
    dumped = body.model_dump(mode="json")
    assert not {"opening_balance", "join_open_cycle", "fish_per_jin"} & dumped.keys()
