import hashlib
import hmac
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.config_control import ControlEnvelope, verify_control_envelope
from huahai_iot.network_settings import canonical, make_offer, parse_result, validate_profile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
from network_settings import NetworkSettings

KEY = b"network-switch-test-key-32-bytes!"
NOW = 1791512000000


def job(mode="WIFI"):
    return dict(
        request_id=str(uuid4()),
        node="test-node",
        mode=mode,
        ssid="现场测试" if mode == "WIFI" else "",
        password="test-password" if mode == "WIFI" else "",
        epoch=1,
        nonce="old-nonce",
        seq=7,
        expires_at_ms=NOW + 180000,
    )


def stage(store, j):
    raw, digest = make_offer(j, KEY)
    offer = json.loads(raw)
    envelope = ControlEnvelope.from_mapping(offer["envelope"])
    payload = offer["payload"].encode()
    verify_control_envelope(
        envelope,
        control_key=KEY,
        expected_node=j["node"],
        expected_epoch=1,
        current_nonce="old-nonce",
        min_seq=7,
        expected_kind="NETWORK_CHANGE",
        payload=payload,
    )
    store.stage(envelope, payload, 0, NOW, lambda now, delay: now + delay)
    return dict(j, payload_sha256=digest)


def confirm_raw(body):
    receipt = {k: body[k] for k in ("node", "epoch", "nonce", "request_id", "payload_sha256", "status")}
    receipt["schema"] = "HH-NETWORK-CONFIRMED-v1"
    receipt["signature"] = hmac.new(KEY, canonical(receipt), hashlib.sha256).hexdigest()
    return canonical(receipt)


def test_real_store_trial_commit_and_cloud_confirmation(tmp_path):
    default = dict(mode="LTE", ssid="", password="")
    store = NetworkSettings(str(tmp_path / "network"), default)
    j = stage(store, job())
    assert store.profile()["mode"] == "WIFI"
    assert store.state["active"] == default
    assert store.result("test-node", "fresh-nonce", "same-boot", KEY) is None
    store.finish(True)
    raw = store.result("test-node", "fresh-nonce", "same-boot", KEY)
    body = parse_result(raw, KEY, j)
    assert body["mode"] == "WIFI" and body["status"] == "APPLIED"
    assert "password" not in raw.decode() and "ssid" not in raw.decode()
    store.confirm(confirm_raw(body), "test-node", "fresh-nonce", KEY)
    assert store.state["result"] is None
    restarted = NetworkSettings(str(tmp_path / "network"), default)
    assert restarted.profile()["ssid"] == "现场测试"


def test_power_failure_rolls_back_never_commits_candidate(tmp_path):
    default = dict(mode="LTE", ssid="", password="")
    store = NetworkSettings(str(tmp_path / "network"), default)
    j = stage(store, job())
    restarted = NetworkSettings(str(tmp_path / "network"), default)
    assert restarted.profile() == default
    body = parse_result(restarted.result("test-node", "new-nonce", "new-boot", KEY), KEY, j)
    assert body["status"] == "ROLLED_BACK" and body["mode"] == "LTE"


def test_timeout_and_forged_confirmation_keep_old_profile(tmp_path):
    default = dict(mode="LTE", ssid="", password="")
    store = NetworkSettings(str(tmp_path / "network"), default)
    j = stage(store, job())
    assert store.deadline == 90000
    store.finish(False)
    raw = store.result("test-node", "new-nonce", "boot", KEY)
    body = parse_result(raw, KEY, j)
    bad = json.loads(confirm_raw(body))
    bad["signature"] = "0" * 64
    with pytest.raises(ValueError):
        store.confirm(canonical(bad), "test-node", "new-nonce", KEY)
    with pytest.raises(ValueError):
        store.confirm(confirm_raw(body), "test-node", "old-nonce", KEY)
    assert store.profile() == default and store.state["result"] is not None
    forged = json.loads(raw)
    forged["status"] = "APPLIED"
    forged["mode"] = "WIFI"
    with pytest.raises(ValueError):
        parse_result(canonical(forged), KEY, j)


@pytest.mark.parametrize(
    "mode,ssid,password",
    [
        ("AUTO", "", ""),
        ("WIFI", "测试", "short"),
        ("WIFI", "名" * 11, "test-password"),
        ("LTE", "router", ""),
        ("LTE", "", "test-password"),
        ("WIFI", "router\n", "test-password"),
    ],
)
def test_profile_rejects_invalid_without_echo(mode, ssid, password):
    with pytest.raises(ValueError) as caught:
        validate_profile(mode, ssid, password)
    assert "test-password" not in str(caught.value)


def test_expiry_busy_and_write_failure_never_make_applied(tmp_path, monkeypatch):
    default = dict(mode="LTE", ssid="", password="")
    store = NetworkSettings(str(tmp_path / "network"), default)
    j = job()
    j["expires_at_ms"] = NOW
    with pytest.raises(ValueError):
        stage(store, j)
    j = stage(store, job())
    with pytest.raises(ValueError):
        stage(store, job())
    monkeypatch.setattr(store.store, "commit", lambda *a, **k: (_ for _ in ()).throw(OSError("disk failure")))
    with pytest.raises(OSError):
        store.finish(True)
    assert store.state["active"] == default and store.state["pending"] is not None


def test_trial_deadline_is_limited_to_remaining_command_ttl(tmp_path):
    store = NetworkSettings(str(tmp_path / "network"), dict(mode="LTE", ssid="", password=""))
    request = job()
    request["expires_at_ms"] = NOW + 1000
    stage(store, request)
    assert store.deadline == 1000


def test_boot_pending_write_failure_still_selects_old_network(tmp_path, monkeypatch):
    default = dict(mode="LTE", ssid="", password="")
    store = NetworkSettings(str(tmp_path / "network"), default)
    stage(store, job())
    monkeypatch.setattr(NetworkSettings, "_save", lambda *a: (_ for _ in ()).throw(OSError("disk failure")))
    recovered = NetworkSettings(str(tmp_path / "network"), default)
    assert recovered.profile() == default and recovered.rollback_pending
