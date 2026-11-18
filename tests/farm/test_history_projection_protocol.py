"""薄适配协议；不连接数据库、供应商或文件凭据。"""

from copy import deepcopy

import pytest

from huahai_iot_farm.history_projection import (
    CATALOG_SIGNATURE,
    REQUEST_SIGNATURE,
    SERIES_SIGNATURE,
    read_catalog,
    read_series,
)
from huahai_iot_farm.repository import FarmError

HASH = "a" * 64
BUILDING = {
    "state": "BUILDING",
    "items": [],
    "reason_code": "HISTORY_INDEX_MISSING_COVERAGE",
    "contract_hash": HASH,
}


class Tx:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def one(self, statement, params=()):
        self.calls.append((statement, params))
        assert self.responses, "意外SQL调用，不能静默排队或回扫"
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def catalog(tx):
    return read_catalog(tx, "pond", 1000, 2000)


def series(tx):
    return read_series(
        tx,
        "pond",
        41104,
        1000,
        2000,
        gateway="gateway",
        channel="channel",
        point="point",
        asset="asset",
        buckets=48,
        output_unit="m/s",
        unregistered_source=True,
    )


@pytest.mark.parametrize("read,signature", [(catalog, CATALOG_SIGNATURE), (series, SERIES_SIGNATURE)])
def test_uninstalled_rpc_returns_unavailable_with_only_the_availability_read(read, signature):
    tx = Tx({"available": False})
    assert read(tx) == {
        "state": "UNAVAILABLE",
        "items": [],
        "reason_code": "HISTORY_INDEX_NOT_INSTALLED",
    }
    assert tx.calls == [("SELECT to_regprocedure(%s) IS NOT NULL AS available", (signature,))]


@pytest.mark.parametrize("read", [catalog, series])
def test_missing_coverage_queues_only_in_writable_transaction_and_stays_building(read):
    initial = deepcopy(BUILDING)
    tx = Tx(
        {"available": True},
        {"value": initial},
        {"writable": True},
        {"available": True},
        {"queued": {"state": "READY", "tasks": 99, "items": ["not a result"]}},
    )
    assert read(tx) == BUILDING
    assert initial == BUILDING
    assert tx.calls[-2] == ("SELECT to_regprocedure(%s) IS NOT NULL AS available", (REQUEST_SIGNATURE,))
    assert tx.calls[-1] == (
        "SELECT farm.history_request_window(%s,%s,%s) AS queued",
        ("pond", 1000, 2000),
    )
    assert not tx.responses


@pytest.mark.parametrize("read", [catalog, series])
def test_readonly_transaction_never_checks_or_calls_the_queue_rpc(read):
    tx = Tx({"available": True}, {"value": BUILDING}, {"writable": False})
    assert read(tx) == BUILDING
    assert len(tx.calls) == 3 and not tx.responses
    assert not any(REQUEST_SIGNATURE in params for _, params in tx.calls)


@pytest.mark.parametrize("read", [catalog, series])
def test_readonly_missing_coverage_records_only_exact_bootstrap_context(read):
    tx = Tx({"available": True}, {"value": BUILDING}, {"writable": False})
    tx.history_bootstrap_requests = []
    assert read(tx) == BUILDING
    assert tx.history_bootstrap_requests == [("pond", 1000, 2000)]
    assert len(tx.calls) == 3 and not tx.responses
    assert not any("history_request_window(" in statement for statement, _ in tx.calls)


def test_missing_queue_rpc_does_not_try_undefined_function_or_claim_ready():
    tx = Tx({"available": True}, {"value": BUILDING}, {"writable": True}, {"available": False})
    assert catalog(tx) == BUILDING
    assert len(tx.calls) == 4 and not tx.responses


@pytest.mark.parametrize("state", ["STALE", "CONTRACT_MISMATCH", "UNAVAILABLE"])
def test_other_states_do_not_queue_or_call_the_original_canonical_reader(state):
    expected = {"state": state, "items": [], "reason_code": "HISTORY_INDEX_OTHER"}
    tx = Tx({"available": True}, {"value": expected})
    assert catalog(tx) == expected
    assert len(tx.calls) == 2 and not tx.responses


def test_other_building_reason_does_not_request_bootstrap():
    expected = {**BUILDING, "reason_code": "HISTORY_INDEX_METADATA_DIRTY"}
    tx = Tx({"available": True}, {"value": expected})
    assert catalog(tx) == expected and len(tx.calls) == 2


def test_ready_preserves_bad_original_items_and_does_not_expose_internal_fields():
    items = [{"telemetry_id": "channel-event", "original": {"quality": "BAD", "value_text": "NaN"}}]
    tx = Tx(
        {"available": True},
        {
            "value": {
                "state": "READY",
                "items": items,
                "contract_hash": HASH,
                "private_pending_event_ids": ["secret"],
            }
        },
    )
    assert series(tx) == {"state": "READY", "items": items, "contract_hash": HASH}
    assert len(tx.calls) == 2
    assert tx.calls[1][1] == (
        "pond",
        41104,
        1000,
        2000,
        "gateway",
        "channel",
        "point",
        None,
        "asset",
        48,
        "m/s",
        True,
    )
    assert "false" in tx.calls[1][0]


@pytest.mark.parametrize(
    "value",
    [
        None,
        {"state": "UNKNOWN", "items": []},
        {**BUILDING, "items": ["partial"]},
        {"state": "UNAVAILABLE", "items": [], "reason_code": "HISTORY_INDEX_NOT_INSTALLED"},
        {"state": "READY", "items": [], "contract_hash": "x" * 64},
    ],
)
def test_invalid_or_partial_protocol_cannot_become_a_complete_response(value):
    tx = Tx({"available": True}, {"value": value})
    with pytest.raises(FarmError) as error:
        catalog(tx)
    assert error.value.code == "HISTORY_INDEX_RESPONSE_INVALID" and error.value.status == 503
    assert len(tx.calls) == 2


def test_queue_permission_failure_is_not_masked_as_successful_enqueue_or_ready():
    denied = FarmError("SCOPE_FORBIDDEN", "范围已撤销", 403)
    tx = Tx({"available": True}, {"value": BUILDING}, {"writable": True}, {"available": True}, denied)
    with pytest.raises(FarmError) as error:
        catalog(tx)
    assert error.value is denied
