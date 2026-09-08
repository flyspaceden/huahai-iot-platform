import fcntl
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_mqtt_certificate_delivery as health  # noqa: E402


@pytest.mark.parametrize(
    "scenario,stops",
    [("healthy", 0), ("near-expiry", 0), ("bad-tls", 1), ("blocked", 1), ("broken-state", 1)],
)
def test_health_checks_actual_tls_and_blocks_unverifiable_states(monkeypatch, scenario, stops):
    events = []
    monkeypatch.setattr(health, "load_config", lambda: {"broker_uid": 1, "broker_gid": 1})

    class Operations:
        def __init__(self, *_):
            pass

        def reload(self):
            pass

        def probe(self):
            if scenario == "bad-tls":
                raise ValueError("expired actual certificate")
            return "a" * 64

        def stop(self):
            events.append("stop")

    class Rotation:
        def __init__(self, *_, **__):
            pass

        def _load_state(self):
            if scenario == "broken-state":
                raise OSError("state unreadable")
            return {"phase": "BLOCKED_ROLLBACK_FAILED" if scenario == "blocked" else "VERIFIED"}

        def recover(self):
            if scenario in {"near-expiry", "bad-tls"}:
                raise ValueError("certificate margin too short")

    monkeypatch.setattr(health, "BrokerTLSOperations", Operations)
    monkeypatch.setattr(health, "CertificateRotation", Rotation)
    if scenario == "healthy":
        assert health.check()["status"] == "VERIFIED"
    else:
        with pytest.raises((ValueError, RuntimeError)):
            health.check()
    assert events.count("stop") == stops


def test_receiver_global_lock_defers_health_without_probe(tmp_path, monkeypatch):
    path = tmp_path / "receiver.lock"
    monkeypatch.setattr(health, "LOCK_FILE", path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(health.CheckDeferred), health.global_lock():
            pytest.fail("check must not run during receiver update")
    finally:
        os.close(fd)


def test_deferred_check_is_not_failed_or_stopping(monkeypatch, capsys):
    monkeypatch.setattr(health.os, "geteuid", lambda: 0)

    @contextmanager
    def busy():
        raise health.CheckDeferred()
        yield  # pragma: no cover

    monkeypatch.setattr(health, "global_lock", busy)
    monkeypatch.setattr(health, "check", lambda: pytest.fail("must not check or stop"))
    assert health.main() == 0
    assert "DEFERRED" in capsys.readouterr().out
