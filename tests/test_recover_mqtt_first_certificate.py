import contextlib
import importlib.util
import json
from pathlib import Path

import pytest
import test_mqtt_stage_b_switch as switch_tests

switch_scene = switch_tests.scene

spec = importlib.util.spec_from_file_location(
    "recover_first", Path(__file__).parents[1] / "scripts/recover_mqtt_first_certificate.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


@pytest.fixture
def event(switch_scene, tmp_path, monkeypatch):
    source, containers, calls, _ = switch_scene
    s = switch_tests.m
    source.prepare()
    source.rollback()
    monkeypatch.setattr(m, "SOURCE", source.attempt)
    monkeypatch.setattr(m, "NEW_ID", "d" * 64)
    monkeypatch.setattr(m, "STAGE", s.STAGE)
    monkeypatch.setattr(m, "JOURNALS", s.STATE.parent / "first-recovery")
    monkeypatch.setattr(s, "dependencies", lambda: (source.fs, source.transport))
    for name in source.fs.NEW:
        (s.RECEIVER / name).write_bytes(
            b"old-rotation" if name == "mqtt_certificate_rotation.py" else b"source"
        )
    (s.STAGE / "mqtt_certificate_rotation.py").write_bytes(b"fixed-rotation")
    monkeypatch.setattr(m, "OLD_ROTATION", s.digest(b"old-rotation"))
    monkeypatch.setattr(m, "FIXED_ROTATION", s.digest(b"fixed-rotation"))
    blocked = {"phase": "BLOCKED_FIRST_INSTALL", "target": m.TARGET, "previous": None}
    (s.CERTS / "state.json").write_text(json.dumps(blocked))
    e = m.Recovery("20260910T030000Z-1234abcd", s)
    # No running production processes; deterministic source health adapter.
    monkeypatch.setattr(e.source, "healthy", lambda: None)
    monkeypatch.setattr(e.source, "units", source.units)
    old_switch = s.Switch

    def make(*args):
        runtime = old_switch(*args)
        monkeypatch.setattr(runtime, "healthy", lambda: None)
        monkeypatch.setattr(runtime, "formal_fingerprint", lambda _: "b" * 64)
        monkeypatch.setattr(runtime, "units", source.units)
        return runtime

    monkeypatch.setattr(s, "Switch", make)
    events = []

    class Engine:
        def _locked(self):
            events.append("lock")
            return contextlib.nullcontext()

        def _load_state(self):
            return blocked.copy()

        def _check_generation(self, target):
            events.append("validate_generation")
            assert target == m.TARGET
            return {"fingerprint_sha256": "b" * 64}

        def _state(self, state):
            events.append(("state", state["phase"]))

        def _apply(self, state):
            events.append("actual_apply")
            containers["d" * 64]["State"]["Running"] = True
            return {"status": "VERIFIED", "generation": m.TARGET}

    monkeypatch.setattr(e, "engine", lambda: Engine())
    return e, source, containers, calls, events


def test_check_is_read_only(event):
    e, source, containers, calls, events = event
    previous = len(calls)
    e.check()
    assert len(calls) == previous and not e.journal.exists() and events == []


def test_recovery_reuses_container_and_old_journal_untouched(event):
    e, source, containers, calls, events = event
    original = {p.name: p.read_bytes() for p in source.journal.iterdir() if p.is_file()}
    before = len(calls)
    assert e.execute()["status"] == "PRIVATE_MQTT_VERIFIED"
    assert {p.name: p.read_bytes() for p in source.journal.iterdir() if p.is_file()} == original
    assert not any(c[:2] == ["docker", "create"] for c in calls[before:])
    assert events == ["lock", "validate_generation", ("state", "PENDING"), "actual_apply"]
    assert (e.journal / "resumed-from.json").exists()
    assert (e.journal / "finished.json").exists()
    with pytest.raises(e.sw.Refused, match="ALREADY_ATTEMPTED"):
        e.execute()


@pytest.mark.parametrize(
    "bad", ["oldname", "newname", "target", "current", "source", "original_file", "rotation"]
)
def test_preconditions_refuse_before_new_journal(event, bad):
    e, source, containers, calls, events = event
    s = e.sw
    if bad == "oldname":
        containers[s.OLD_ID]["Name"] = "/other"
    elif bad == "newname":
        containers[m.NEW_ID]["Name"] = "/other"
    elif bad == "target":
        (s.CERTS / "state.json").write_text(
            json.dumps({"phase": "BLOCKED_FIRST_INSTALL", "target": "a" * 64, "previous": None})
        )
    elif bad == "current":
        (s.CERTS / "current").symlink_to("generations/" + m.TARGET)
    elif bad == "source":
        (source.journal / "rolled-back.json").write_text("{}")
    elif bad == "original_file":
        (s.ETC / s.ENVFILES[0]).write_bytes(b"drift")
    else:
        (s.RECEIVER / "mqtt_certificate_rotation.py").write_bytes(b"drift")
    with pytest.raises(e.sw.Refused):
        e.execute()
    assert not e.journal.exists() and events == []


def test_validation_failure_does_not_fake_pending_or_verified(event, monkeypatch):
    e, source, containers, calls, events = event

    def validate(_):
        events.append("reject")
        raise ValueError("certificate invalid")

    engine = e.engine()
    engine._check_generation = validate
    monkeypatch.setattr(e, "engine", lambda: engine)
    with pytest.raises(e.sw.Refused, match="ROLLED_BACK"):
        e.execute()
    assert events == ["lock", "reject"]
    assert containers[e.sw.OLD_ID]["State"]["Running"] is True
    assert containers[m.NEW_ID]["State"]["Running"] is False
    assert (e.journal / "rolled-back.json").exists()


def test_already_fixed_rotation_not_rewritten(event, monkeypatch):
    e, source, containers, calls, events = event
    path = e.sw.RECEIVER / "mqtt_certificate_rotation.py"
    path.write_bytes(b"fixed-rotation")
    inode = path.stat().st_ino
    e.execute()
    assert path.stat().st_ino == inode
