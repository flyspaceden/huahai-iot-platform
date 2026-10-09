import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from huahai_iot.network_settings import make_offer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "firmware/ed1_v2"))
from network_settings import NetworkSettings  # noqa: E402
from test_ed1_v2_application import KEY, NODE, Client, make_app, telemetry_event  # noqa: E402


def setup_app(tmp_path, events=None):
    app, clock, runtime, scheduler, outbox, store, applied = make_app(
        tmp_path, client=Client(), events=events
    )
    runtime.network_settings = NetworkSettings(
        str(tmp_path / "network"), dict(mode="LTE", ssid="", password="")
    )
    runtime.network_mode = "LTE"
    runtime.config = SimpleNamespace(WIFI_SSID="", WIFI_PASSWORD="")

    def switch(profile):
        runtime.network_mode = profile["mode"]
        runtime.config.WIFI_SSID = profile["ssid"]
        runtime.config.WIFI_PASSWORD = profile["password"]

    runtime.switch_profile = switch
    app.app_slots = SimpleNamespace(state=lambda: dict(status="HEALTHY"))
    app.clock_trusted = True
    return app, clock, runtime, scheduler, outbox


def offer(app, clock):
    from uuid import uuid4

    job = dict(
        request_id=str(uuid4()),
        node=NODE,
        mode="WIFI",
        ssid="test-router",
        password="test-only-password",
        epoch=1,
        nonce=app.boot_nonce,
        seq=4,
        expires_at_ms=clock.time() * 1000 + 180000,
    )
    raw, _ = make_offer(job, KEY)
    return raw


def test_upgrade_trial_and_uncommitted_credential_fallback_block_network(tmp_path):
    app, clock, runtime, _, _ = setup_app(tmp_path)
    raw = offer(app, clock)
    app.app_slots = SimpleNamespace(state=lambda: dict(status="TRIAL_BOOT"))
    app._handle_desired(raw)
    assert runtime.network_settings.state["pending"] is None
    app.app_slots = SimpleNamespace(state=lambda: dict(status="HEALTHY"))
    runtime.credential_store = SimpleNamespace(
        selected_pending=False, status=lambda: dict(request_id="migration", committed=False)
    )
    app._handle_desired(raw)
    assert runtime.network_settings.state["pending"] is None


def test_shared_sequence_uses_legacy_read_tombstone_and_never_new_kind(tmp_path):
    app, clock, runtime, _, _ = setup_app(tmp_path)
    markers = []
    app._sequence_accept = lambda envelope, kind, digest: markers.append(kind) or True
    app._handle_desired(offer(app, clock))
    assert markers == ["DIAGNOSTIC_READ"]
    assert runtime.network_settings.state["pending"] is not None


def test_pending_probe_result_prevents_network_from_replacing_its_nonce(tmp_path):
    app, clock, runtime, _, _ = setup_app(tmp_path)
    app._diagnostic_results.append(b"isolated-pending-result")
    app._handle_desired(offer(app, clock))
    assert runtime.network_settings.state["pending"] is None
    assert app.last_error == "NETWORK_CHANGE_UNAVAILABLE"


@pytest.mark.parametrize("phase", ["trial", "result"])
def test_network_trial_or_unconfirmed_result_never_executes_hardware_address_write(tmp_path, phase):
    from test_ed1_v2_application import AddressChangeRequest, signed_address_message

    app, clock, runtime, scheduler, _ = setup_app(tmp_path)
    app._sequence_accept = lambda *a: True
    app._handle_desired(offer(app, clock))
    if phase == "result":
        runtime.network_settings.finish(False)
    writes = []
    scheduler.address_change = lambda *a: writes.append(a)
    request = AddressChangeRequest(
        request_id="12478ebc-b614-49ed-af1f-000000000005",
        bus_id="rs485-1",
        profile_id="HK_TH_ID_000A_V1",
        old_address=1,
        new_address=4,
        expires_at_ms=clock.time() * 1000 + 90000,
        isolation_confirmed=True,
    )
    app._handle_desired(
        signed_address_message(request=request, node=NODE, epoch=1, nonce=app.boot_nonce, seq=5, key=KEY)
    )
    assert writes == [] and app.last_error == "NETWORK_CHANGE_BUSY"


def test_interface_and_rollback_storage_failure_do_not_exit_sampling(tmp_path, monkeypatch):
    app, clock, runtime, scheduler, outbox = setup_app(tmp_path, events=[telemetry_event()])
    app._sequence_accept = lambda *a: True
    app._handle_desired(offer(app, clock))
    clock.tick = 100000
    monkeypatch.setattr(
        runtime.network_settings, "_save", lambda *a: (_ for _ in ()).throw(OSError("test storage failure"))
    )
    runtime.switch_profile = lambda *a: (_ for _ in ()).throw(OSError("test interface failure"))
    result = app.step(clock.tick)
    assert runtime.prepare_calls == 1
    assert runtime.network_settings.profile()["mode"] == "LTE"
    assert "SCHEDULER_FAILED" not in result
    assert runtime.network_settings.rollback_pending


def test_old_link_connect_cannot_commit_candidate_when_rollback_write_failed(tmp_path, monkeypatch):
    app, clock, runtime, _, _ = setup_app(tmp_path)
    app._sequence_accept = lambda *a: True
    app._handle_desired(offer(app, clock))
    original = runtime.network_settings._save

    def fail_rollback(value):
        if value["result"] and value["result"]["status"] == "ROLLED_BACK":
            raise OSError("rollback write unavailable")
        return original(value)

    monkeypatch.setattr(runtime.network_settings, "_save", fail_rollback)
    clock.tick = 100000
    app._network_tick(clock.tick)
    assert runtime.network_mode == "LTE" and runtime.network_settings.rollback_pending
    assert runtime.network_settings.trial is False
    assert app._connect(clock.tick) == "CONNECTED"
    assert runtime.network_settings.state["active"]["mode"] == "LTE"
    assert runtime.network_settings.state["result"] is None
    assert runtime.network_settings.state["pending"] is not None


def test_completed_interface_retry_clears_due_before_later_clock_wrap(tmp_path):
    app, clock, runtime, _, _ = setup_app(tmp_path)
    app._network_change_requested = True
    app._network_interface_due_ms = 10
    clock.tick = 20
    app._network_tick(clock.tick)
    assert app._network_interface_due_ms is None
    half = 1 << 29
    period = 1 << 30
    clock.ticks_diff = lambda a, b: ((a - b + half) % period) - half
    clock.tick = half + 1000
    app._network_change_requested = True
    app._network_tick(clock.tick)
    assert app._network_change_requested is False
