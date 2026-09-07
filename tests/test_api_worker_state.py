from huahai_iot.api import _record_worker_result
from huahai_iot.worker import WorkerItemFailure, WorkerRunResult


def _state():
    return {
        "last_error_type": None,
        "last_result": None,
        "retried_total": 0,
        "dead_total": 0,
        "lost_lease_total": 0,
    }


def _result(*, processed=0, retried=0, dead=0, lost_lease=0):
    failures = ()
    if retried or dead:
        failures = (
            WorkerItemFailure(
                message_id="message-1",
                error_type="DatabaseError",
                terminal=bool(dead),
            ),
        )
    return WorkerRunResult(
        claimed=processed + retried + dead + lost_lease,
        processed=processed,
        retried=retried,
        dead=dead,
        lost_lease=lost_lease,
        failures=failures,
        persisted=(),
    )


def test_clean_worker_batch_remains_ready() -> None:
    state = _state()
    _record_worker_result(state, _result(processed=2))
    assert state["last_error_type"] is None
    assert state["last_result"]["processed"] == 2


def test_item_retry_is_not_cleared_by_an_empty_poll() -> None:
    state = _state()
    _record_worker_result(state, _result(retried=1))
    assert state["last_error_type"] == "WorkerRetryPending"
    _record_worker_result(state, _result())
    assert state["last_error_type"] == "WorkerRetryPending"
    assert state["retried_total"] == 1


def test_dead_letter_and_lost_lease_fail_closed() -> None:
    dead_state = _state()
    _record_worker_result(dead_state, _result(dead=1))
    assert dead_state["last_error_type"] == "WorkerDeadLetter"

    lease_state = _state()
    _record_worker_result(lease_state, _result(lost_lease=1))
    assert lease_state["last_error_type"] == "WorkerLeaseLost"

