"""受控出口候选仅作无网络并发验证。"""

import os
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4

import pytest

import huahai_iot_farm.lab_external_egress_candidate as candidate
from huahai_iot_farm.lab_external_egress_candidate import (
    CandidateEgress,
    DefinitiveSettingRejection,
    EgressUnavailable,
)

ACTOR = uuid4()
TRUSTED_OPENER = candidate._open_trusted_lock


@pytest.fixture(autouse=True)
def simulated_lock_directory(monkeypatch):
    # 只模拟信任的预创建文件；真实 root 控制目录另用隔离容器验证。
    monkeypatch.setattr(candidate, "_open_trusted_lock", lambda path: os.open(
        path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600
    ))


def make_gate(tmp_path, settings=None):
    settings = settings if settings is not None else {}

    def write(company, actor, value, version, command):
        assert version == 1
        assert actor == ACTOR
        assert command
        settings[company] = value
        return {"enabled": value}

    return CandidateEgress(tmp_path / "gateway.lock", settings.get, write), settings


def test_absent_closed_read_failure_and_bad_identity_do_not_transmit(tmp_path):
    company, calls = uuid4(), []
    gate, settings = make_gate(tmp_path)
    try:
        for value in (None, False, "true"):
            settings[company] = value
            with pytest.raises(EgressUnavailable):
                gate.send(company, lambda: calls.append(1))
        with pytest.raises(EgressUnavailable):
            gate.send("not-a-uuid", lambda: calls.append(1))
        gate._read_enabled = lambda _: (_ for _ in ()).throw(RuntimeError("private"))
        with pytest.raises(EgressUnavailable, match="无法确认"):
            gate.send(company, lambda: calls.append(1))
        assert calls == []
    finally:
        gate.shutdown()


def test_close_drains_existing_call_and_rejects_queued_until_reenabled(tmp_path):
    company, started, release, finished = uuid4(), threading.Event(), threading.Event(), threading.Event()
    gate, settings = make_gate(tmp_path, {company: True})
    results = []

    def in_flight():
        def transmit():
            started.set()
            assert release.wait(3)
            return "done"

        results.append(gate.send(company, transmit))

    def disable():
        gate.set_enabled(company, ACTOR, False, 1, uuid4())
        finished.set()

    sender = threading.Thread(target=in_flight)
    closer = threading.Thread(target=disable)
    try:
        sender.start()
        assert started.wait(3)
        closer.start()
        assert gate._companies[company].close_requested.wait(3)
        assert not finished.is_set()
        release.set()
        sender.join(3)
        closer.join(3)
        assert results == ["done"] and finished.is_set() and settings[company] is False
        with pytest.raises(EgressUnavailable):
            gate.send(company, lambda: results.append("unexpected"))
        gate.set_enabled(company, ACTOR, True, 1, uuid4())
        assert gate.send(company, lambda: "resumed") == "resumed"
    finally:
        release.set()
        sender.join(3)
        closer.join(3)
        gate.shutdown()


def test_close_failure_stays_fail_closed_and_other_company_is_independent(tmp_path):
    first, second = uuid4(), uuid4()
    entered, release = threading.Event(), threading.Event()
    gate, _ = make_gate(tmp_path, {first: True, second: True})
    thread = threading.Thread(target=lambda: gate.send(first, lambda: (entered.set(), release.wait(3))))
    try:
        thread.start()
        assert entered.wait(3)
        assert gate.send(second, lambda: "other-company") == "other-company"
        release.set()
        thread.join(3)
        gate._write_enabled = lambda *_: (_ for _ in ()).throw(RuntimeError("write failed"))
        with pytest.raises(RuntimeError):
            gate.set_enabled(first, ACTOR, False, 1, uuid4())
        with pytest.raises(EgressUnavailable):
            gate.send(first, lambda: None)
        assert gate.send(second, lambda: "still-enabled") == "still-enabled"
    finally:
        release.set()
        thread.join(3)
        gate.shutdown()


def test_singleton_file_lock_and_symlink_rejected(tmp_path):
    gate, _ = make_gate(tmp_path)
    try:
        with pytest.raises(EgressUnavailable, match="已有"):
            make_gate(tmp_path)
    finally:
        gate.shutdown()
    second, _ = make_gate(tmp_path)
    second.shutdown()
    (tmp_path / "bad.lock").symlink_to(tmp_path / "gateway.lock")
    with pytest.raises(OSError):
        CandidateEgress(tmp_path / "bad.lock", lambda _: False, lambda *_: None)
    assert not os.path.islink(tmp_path / "gateway.lock")


def test_second_process_cannot_open_same_gateway_lock(tmp_path):
    gate, _ = make_gate(tmp_path)
    code = """\
from pathlib import Path
import sys
import os
sys.path.insert(0, sys.argv[2])
import huahai_iot_farm.lab_external_egress_candidate as candidate
from huahai_iot_farm.lab_external_egress_candidate import CandidateEgress, EgressUnavailable
candidate._open_trusted_lock = lambda path: os.open(path, os.O_RDWR | os.O_APPEND)
try:
    CandidateEgress(Path(sys.argv[1]), lambda _: False, lambda *_: None)
except EgressUnavailable:
    sys.exit(0)
sys.exit(1)
"""
    try:
        result = subprocess.run([sys.executable, "-c", code, str(tmp_path / "gateway.lock"),
                                 str(Path(__file__).resolve().parents[2] / "src")],
                                capture_output=True, timeout=5, check=False)
        assert result.returncode == 0, result.stderr.decode()
    finally:
        gate.shutdown()


def test_closing_rejects_call_queued_behind_in_flight(tmp_path):
    company, started, release, queued, denied = (uuid4(), threading.Event(), threading.Event(),
                                                 threading.Event(), threading.Event())
    gate, _ = make_gate(tmp_path, {company: True})
    first = threading.Thread(target=lambda: gate.send(company, lambda: (started.set(), release.wait(3))))

    def send_queued():
        queued.set()
        try:
            gate.send(company, lambda: pytest.fail("关闭中不能开始新的发送"))
        except EgressUnavailable:
            denied.set()

    waiter = threading.Thread(target=send_queued)
    closer = threading.Thread(target=lambda: gate.set_enabled(company, ACTOR, False, 1, uuid4()))
    try:
        first.start()
        assert started.wait(3)
        waiter.start()
        assert queued.wait(3)
        closer.start()
        assert gate._companies[company].close_requested.wait(3)
        release.set()
        for thread in (first, waiter, closer):
            thread.join(3)
        assert denied.is_set() and not any(thread.is_alive() for thread in (first, waiter, closer))
    finally:
        release.set()
        for thread in (first, waiter, closer):
            if thread.ident:
                thread.join(3)
        gate.shutdown()


def test_shutdown_rejects_new_requests(tmp_path):
    company = uuid4()
    gate, _ = make_gate(tmp_path, {company: True})
    gate.shutdown()
    with pytest.raises(EgressUnavailable):
        gate.send(company, lambda: None)
    with pytest.raises(EgressUnavailable):
        gate.set_enabled(company, ACTOR, True, 1, uuid4())


@pytest.mark.parametrize("status", [403, 409])
def test_definite_rejection_restores_previous_authority(tmp_path, status):
    company = uuid4()
    gate, _ = make_gate(tmp_path, {company: True})
    gate._write_enabled = lambda *_: (_ for _ in ()).throw(DefinitiveSettingRejection(str(status)))
    try:
        with pytest.raises(DefinitiveSettingRejection):
            gate.set_enabled(company, ACTOR, False, 1, uuid4())
        assert gate.send(company, lambda: "still permitted") == "still permitted"
        assert company not in gate._pending
    finally:
        gate.shutdown()


def test_read_failure_after_definite_rejection_is_retryable(tmp_path):
    company = uuid4()
    gate, _ = make_gate(tmp_path, {company: True})
    calls = []

    def read(_):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("temporary read failure")
        return True

    gate._read_enabled = read
    gate._write_enabled = lambda *_: (_ for _ in ()).throw(DefinitiveSettingRejection("409"))
    try:
        with pytest.raises(DefinitiveSettingRejection):
            gate.set_enabled(company, ACTOR, False, 1, uuid4())
        assert gate._companies[company].restore_pending
        assert gate.send(company, lambda: "resumed") == "resumed"
        assert not gate._companies[company].restore_pending
    finally:
        gate.shutdown()


def test_restore_retry_cannot_clear_an_in_progress_close(tmp_path):
    company = uuid4()
    read_started, read_release, denied = threading.Event(), threading.Event(), threading.Event()
    gate, settings = make_gate(tmp_path, {company: True})
    state = gate._company(company)
    state.closing.set()
    state.restore_pending = True

    def read(_):
        read_started.set()
        assert read_release.wait(3)
        return settings[company]

    gate._read_enabled = read

    def send():
        try:
            gate.send(company, lambda: pytest.fail("关闭中不能发送"))
        except EgressUnavailable:
            denied.set()

    sender = threading.Thread(target=send)
    closer = threading.Thread(target=lambda: gate.set_enabled(company, ACTOR, False, 1, uuid4()))
    try:
        sender.start()
        assert read_started.wait(3)
        closer.start()
        assert state.close_requested.wait(3)
        read_release.set()
        sender.join(3)
        closer.join(3)
        assert denied.is_set() and not sender.is_alive() and not closer.is_alive()
        assert settings[company] is False
    finally:
        read_release.set()
        sender.join(3)
        if closer.ident:
            closer.join(3)
        gate.shutdown()


def test_close_during_authorization_read_prevents_transmit(tmp_path):
    company, read_started, read_release = uuid4(), threading.Event(), threading.Event()
    denied, sent = threading.Event(), []
    gate, settings = make_gate(tmp_path, {company: True})

    def read(_):
        read_started.set()
        assert read_release.wait(3)
        return settings[company]

    gate._read_enabled = read

    def send():
        try:
            gate.send(company, lambda: sent.append(True))
        except EgressUnavailable:
            denied.set()

    sender = threading.Thread(target=send)
    closer = threading.Thread(target=lambda: gate.set_enabled(company, ACTOR, False, 1, uuid4()))
    try:
        sender.start()
        assert read_started.wait(3)
        closer.start()
        assert gate._companies[company].close_requested.wait(3)
        read_release.set()
        sender.join(3)
        closer.join(3)
        assert denied.is_set() and sent == [] and settings[company] is False
        assert not sender.is_alive() and not closer.is_alive()
    finally:
        read_release.set()
        sender.join(3)
        if closer.ident:
            closer.join(3)
        gate.shutdown()


def test_callback_entry_does_not_prove_a_real_network_send_started(tmp_path):
    company = uuid4()
    callback_started, release, close_done = threading.Event(), threading.Event(), threading.Event()
    wire = []
    gate, _ = make_gate(tmp_path, {company: True})

    def callback():
        callback_started.set()
        assert release.wait(3)
        wire.append("simulated first byte")

    sender = threading.Thread(target=lambda: gate.send(company, callback))

    def close():
        gate.set_enabled(company, ACTOR, False, 1, uuid4())
        close_done.set()

    closer = threading.Thread(target=close)
    try:
        sender.start()
        assert callback_started.wait(3)
        closer.start()
        assert gate._companies[company].close_requested.wait(3)
        assert wire == [] and not close_done.is_set()
        release.set()
        sender.join(3)
        closer.join(3)
        assert wire == ["simulated first byte"] and close_done.is_set()
    finally:
        release.set()
        sender.join(3)
        if closer.ident:
            closer.join(3)
        gate.shutdown()


def test_unknown_setting_result_blocks_after_restart_until_original_receipt(tmp_path):
    company, command = uuid4(), uuid4()
    settings = {company: True}
    gate, _ = make_gate(tmp_path, settings)
    gate._write_enabled = lambda *_: (_ for _ in ()).throw(TimeoutError("unknown"))
    with pytest.raises(TimeoutError):
        gate.set_enabled(company, ACTOR, False, 1, command)
    with pytest.raises(EgressUnavailable):
        gate.send(company, lambda: pytest.fail("未知写入结果不能发送"))
    gate.shutdown()
    restarted, _ = make_gate(tmp_path, settings)
    try:
        with pytest.raises(EgressUnavailable):
            restarted.send(company, lambda: pytest.fail("重启后不能放行未知结果"))
        with pytest.raises(EgressUnavailable):
            restarted.resolve(company, ACTOR, command, lambda *_: "UNKNOWN")
        with pytest.raises(EgressUnavailable):
            restarted.resolve(company, ACTOR, uuid4(), lambda *_: "APPLIED")
        with pytest.raises(EgressUnavailable):
            restarted.resolve(company, uuid4(), command, lambda *_: "APPLIED")
        assert restarted.resolve(company, ACTOR, command, lambda *_: "REJECTED") == "REJECTED"
        assert restarted.send(company, lambda: "resumed") == "resumed"
    finally:
        restarted.shutdown()


def test_unknown_enable_result_also_blocks(tmp_path):
    company = uuid4()
    gate, _ = make_gate(tmp_path, {company: True})
    gate._write_enabled = lambda *_: (_ for _ in ()).throw(TimeoutError("unknown"))
    try:
        with pytest.raises(TimeoutError):
            gate.set_enabled(company, ACTOR, True, 1, uuid4())
        with pytest.raises(EgressUnavailable):
            gate.send(company, lambda: pytest.fail("未知开启结果不能发送"))
    finally:
        gate.shutdown()


def test_original_retry_reuses_actor_company_body_and_command_after_restart(tmp_path):
    company, command = uuid4(), uuid4()
    settings, calls = {company: True}, []
    gate, _ = make_gate(tmp_path, settings)

    def unknown(*args):
        calls.append(args)
        raise TimeoutError("unknown")

    gate._write_enabled = unknown
    with pytest.raises(TimeoutError):
        gate.set_enabled(company, ACTOR, False, 1, command)
    gate.shutdown()
    restarted, _ = make_gate(tmp_path, settings)

    def resumed(*args):
        calls.append(args)
        settings[company] = False
        return "committed"

    restarted._write_enabled = resumed
    try:
        with pytest.raises(EgressUnavailable):
            restarted.continue_original(company, uuid4(), command)
        with pytest.raises(EgressUnavailable):
            restarted.continue_original(uuid4(), ACTOR, command)
        assert restarted.continue_original(company, ACTOR, command) == "committed"
        assert calls == [(company, ACTOR, False, 1, command)] * 2
        with pytest.raises(EgressUnavailable):
            restarted.send(company, lambda: pytest.fail("关闭后不能发送"))
    finally:
        restarted.shutdown()


def test_actual_untrusted_directory_is_rejected(tmp_path):
    lock = tmp_path / "gateway.lock"
    lock.touch(mode=0o600)
    with pytest.raises((EgressUnavailable, OSError)):
        TRUSTED_OPENER(lock)


def test_incomplete_journal_blocks_start(tmp_path):
    (tmp_path / "gateway.lock").write_bytes(b'{"event":"begin"')
    with pytest.raises(EgressUnavailable, match="损坏"):
        make_gate(tmp_path)
