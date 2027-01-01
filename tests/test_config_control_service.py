import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from huahai_iot import config_control_service
from huahai_iot.config_control_service import (
    CAMERA_REFRESH,
    NETWORK_REFRESH,
    ControlHandler,
    FileControlKeyVault,
    create_download_app,
)
from huahai_iot.config_dispatch import TrustedCompiledTarget
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def test_download_requires_bound_bearer_grant_and_never_redirects_or_echoes_token():
    calls = []

    class Repository:
        def get_download(self, node, revision, digest):
            calls.append((node, revision, digest))
            return TrustedCompiledTarget("gateway", node, revision, b"{}", hashlib.sha256(b"{}").hexdigest())

    client = TestClient(create_download_app(Repository()))
    path = "/api/iot/control/v1/devices/node-1/configuration/1/payload"
    assert client.get(path).status_code == 401
    token = "a" * 43
    response = client.get(path, headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200 and response.content == b"{}"
    assert response.headers["cache-control"] == "no-store"
    assert calls == [("node-1", 1, hashlib.sha256(token.encode()).hexdigest())]
    assert token not in str(response.headers)


def test_unavailable_download_does_not_echo_backend_details():
    class Repository:
        def get_download(self, *_):
            raise MetadataRepositoryError(503, "DB", "private db detail")

    response = TestClient(create_download_app(Repository())).get(
        "/api/iot/control/v1/devices/node-1/configuration/1/payload",
        headers={"Authorization": "Bearer " + "a" * 43},
    )
    assert response.status_code == 503
    assert "private" not in response.text


def test_key_vault_rejects_symlinks_shared_files_and_non_node_paths(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "node-1.key"
    path.write_text("ab" * 32)
    path.chmod(0o600)
    vault = FileControlKeyVault(tmp_path)
    assert vault.get_control_key("node-1") == bytes.fromhex("ab" * 32)
    with pytest.raises(ValueError):
        vault.get_control_key("../node-1")
    path.chmod(0o644)
    with pytest.raises(RuntimeError):
        vault.get_control_key("node-1")
    path.chmod(0o600)
    (tmp_path / "node-2.key").symlink_to(path)
    with pytest.raises(OSError):
        vault.get_control_key("node-2")


def test_control_parse_rejects_retained_or_duplicate_fields_without_running_service(caplog):
    calls = []
    service = SimpleNamespace(
        handle_hello=lambda *_: calls.append("hello"), handle_ack=lambda *_: calls.append("ack")
    )
    handler = ControlHandler(service)
    handler.process(
        SimpleNamespace(topic="huahai/control/v1/devices/node-1/hello", qos=1, retain=True, payload=b"{}")
    )
    handler.process(
        SimpleNamespace(
            topic="huahai/control/v1/devices/node-1/hello",
            qos=1,
            retain=False,
            payload=b'{"node":"secret","node":"another"}',
        )
    )
    assert not calls and "secret" not in caplog.text


def test_combined_control_handler_registers_hello_once_prioritizes_app_and_routes_reports():
    calls = []
    state = object()
    service = SimpleNamespace(
        repository=SimpleNamespace(
            register_hello=lambda hello: calls.append(("register", hello.node)) or state
        ),
        handle_hello=lambda *args, **kw: calls.append(("config", kw["state"])),
        handle_ack=lambda *_: calls.append(("config-ack",)),
    )
    release = SimpleNamespace(
        handle_hello=lambda *args, **kw: (
            calls.append(("app", kw["state"])) or SimpleNamespace(reason_code="NO_PENDING_RELEASE")
        ),
        handle_ack=lambda *_: calls.append(("app-ack",)),
    )
    reports = SimpleNamespace(handle_reported=lambda *args: calls.append(("reported",)))
    handler = ControlHandler(service, release, reports)
    body = dict(
        node="node-1",
        epoch=1,
        boot_nonce="nonce-1",
        boot_id="boot-1",
        reported_revision=None,
        reported_hash=None,
        capabilities={},
    )

    def send(suffix, body):
        handler.process(
            SimpleNamespace(
                topic=f"huahai/control/v1/devices/node-1/{suffix}",
                qos=1,
                retain=False,
                payload=json.dumps(body).encode(),
            )
        )

    send("hello", body)
    assert calls == [("register", "node-1"), ("app", state), ("config", state)]
    release.handle_hello = lambda *args, **kw: SimpleNamespace(reason_code="RELEASE_OFFER_PUBLISHED")
    calls.clear()
    send("hello", body)
    assert calls == [("register", "node-1")]
    send("ack", {"package_sha256": "a" * 64})
    send("ack", {})
    send("reported", {})
    assert calls[-3:] == [("app-ack",), ("config-ack",), ("reported",)]
    calls.clear()
    send("hello", {**body, "node": "other-node"})
    assert calls == []


def test_application_download_only_fixed_node_version_file_and_hashed_bearer():
    calls = []
    release = SimpleNamespace(
        get_manifest=lambda *args: calls.append(("manifest", args)) or SimpleNamespace(manifest_raw=b"{}"),
        get_file=lambda *args: calls.append(("file", args)) or b"pass\n",
    )
    client = TestClient(create_download_app(object(), release))
    path = "/api/iot/control/v1/devices/node-1/app-releases/1.0.0"
    headers = {"Authorization": "Bearer " + "a" * 43}
    assert client.get(path + "/manifest").status_code == 401
    response = client.get(path + "/manifest", headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    response = client.get(path + "/files/application.py", headers=headers)
    assert response.content == b"pass\n"
    assert calls[-1] == (
        "file",
        ("node-1", "1.0.0", "application.py", hashlib.sha256(("a" * 43).encode()).hexdigest()),
    )
    count = len(calls)
    assert client.get(path + "/files/main.py", headers=headers).status_code == 403
    assert len(calls) == count


def test_control_flood_budget_is_bounded_per_node_and_refills(monkeypatch):
    import huahai_iot.config_control_service as control

    now = [100.0]
    monkeypatch.setattr(control.time, "monotonic", lambda: now[0])
    handler = ControlHandler(object())
    topic = "huahai/control/v1/devices/node-1/hello"
    assert all(not handler.cooling(topic) for _ in range(16))
    assert handler.cooling(topic)
    assert not handler.cooling("huahai/control/v1/devices/node-2/hello")
    now[0] += 1.0
    assert not handler.cooling(topic)
    assert handler.cooling("invalid/topic")
    for index in range(1200):
        handler.cooling(f"huahai/control/v1/devices/other-{index}/hello")
    assert len(handler._budgets) == 1024
    now[0] += 61
    assert not handler.cooling("huahai/control/v1/devices/new-node/hello")


@pytest.mark.parametrize("node", [[], {}, 1, None, True])
def test_invalid_credential_proof_node_rejects_without_database_or_runner_failure(node, caplog):
    from huahai_iot.credential_migration import PROOF_FIELDS, CredentialProofHandler

    def unavailable():
        raise AssertionError("Invalid frame must not reach database")

    receiver = CredentialProofHandler(unavailable, None, None)
    handler = ControlHandler(SimpleNamespace(), credential_proof_handler=receiver)
    body = dict.fromkeys(PROOF_FIELDS, "a")
    body.update(
        request_id="11111111-1111-1111-1111-111111111111",
        node_id=node,
        control_epoch=1,
        sequence=2,
        credential_version=2,
        observed_at_ms=1,
        signature="a" * 64,
    )
    handler.process(
        SimpleNamespace(
            topic="huahai/identity/v1/devices/node-1/2/proof",
            qos=1,
            retain=False,
            payload=json.dumps(body).encode(),
        )
    )
    assert "Invalid control frame rejected" in caplog.text


def _reported(handler):
    handler.process(
        SimpleNamespace(
            topic="huahai/control/v1/devices/node-1/reported", qos=1, retain=False, payload=b"{}"
        )
    )


def test_reports_are_counted_by_outcome_and_flushed_before_a_database_failure_stops_the_service(caplog):
    outcomes = [
        SimpleNamespace(accepted=True, duplicate=False),
        SimpleNamespace(accepted=True, duplicate=True),
        MetadataRepositoryError(409, "REPORT_SEQUENCE_REPLAY", "x"),
        MetadataRepositoryError(503, "DB", "private db detail"),
    ]

    def handle(*_):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    handler = ControlHandler(SimpleNamespace(), None, SimpleNamespace(handle_reported=handle))
    assert handler.cooling("huahai/control/v1/devices/node-1/reported") is False
    for _ in range(3):
        _reported(handler)
    with pytest.raises(MetadataRepositoryError):
        _reported(handler)
    line = next(r.getMessage() for r in caplog.records if "运行报告链路分钟计数" in r.getMessage())
    counts = {key: value for key, value in json.loads(line.split(" ", 1)[1]).items() if value}
    assert counts == {
        "RECEIVED": 1, "ACCEPTED": 1, "DUPLICATE": 1, "SEQUENCE_REJECTED": 1, "RPC_UNAVAILABLE": 1
    }
    assert "private" not in caplog.text


def test_invalid_local_settings_exit_78_so_systemd_does_not_restart_in_a_loop(monkeypatch):
    def broken():
        raise FileNotFoundError("password file")

    monkeypatch.setattr(config_control_service, "_main", broken)
    with pytest.raises(SystemExit) as stopped:
        config_control_service.main()
    assert stopped.value.code == 78


def test_hello_tells_box_to_fetch_waiting_network_settings():
    sent, asked = [], []

    def waiting(node):
        asked.append(node)
        if answer is None:
            raise MetadataRepositoryError(503, "CONFIG_DISPATCH_UNAVAILABLE", "没有这个函数")
        return answer

    service = SimpleNamespace(
        repository=SimpleNamespace(network_settings_waiting=waiting),
        publisher=SimpleNamespace(publish=lambda *args, **kw: sent.append((args, kw))),
        handle_hello=lambda *_: None,
    )
    handler = ControlHandler(service)

    def hello(**capabilities):
        body = dict(node="node-1", epoch=1, boot_nonce="nonce-1", boot_id="boot-1", reported_revision=None,
                    reported_hash=None, capabilities=capabilities)  # fmt: skip
        handler.process(SimpleNamespace(topic="huahai/control/v1/devices/node-1/hello", qos=1, retain=False,
                                        payload=json.dumps(body).encode()))  # fmt: skip

    answer = True
    hello(network_switch_v1=True)  # 旧程序不认识，不发也不查
    assert not sent and not asked
    hello(network_refresh_v1=True)
    topic = "huahai/control/v1/devices/node-1/desired"
    assert sent == [((topic, NETWORK_REFRESH), {"qos": 1, "retain": False})]
    answer = False
    hello(network_refresh_v1=True)
    answer = None  # 查不了也不让服务停
    hello(network_refresh_v1=True)
    assert len(sent) == 1 and len(asked) == 3


def test_hello_asks_box_to_fetch_changed_camera_plan_only_when_supported():
    sent, asked = [], []
    answer = True

    def waiting(node):
        asked.append(node)
        if answer is None:
            raise MetadataRepositoryError(503, "CONFIG_DISPATCH_UNAVAILABLE", "没有这个函数")
        return answer

    handler = ControlHandler(SimpleNamespace(
        repository=SimpleNamespace(camera_plan_waiting=waiting),
        publisher=SimpleNamespace(publish=lambda *args, **kw: sent.append((args, kw))),
        handle_hello=lambda *_: None,
    ))

    def hello(**capabilities):
        body = dict(node="node-1", epoch=1, boot_nonce="nonce-1", boot_id="boot-1", reported_revision=None,
                    reported_hash=None, capabilities=capabilities)  # fmt: skip
        handler.process(SimpleNamespace(topic="huahai/control/v1/devices/node-1/hello", qos=1, retain=False,
                                        payload=json.dumps(body).encode()))  # fmt: skip

    hello(camera_ptz_v1=True)  # 旧程序不认识，不发也不查
    assert not sent and not asked
    hello(camera_times_v1=True)
    topic = "huahai/control/v1/devices/node-1/desired"
    assert sent == [((topic, CAMERA_REFRESH), {"qos": 1, "retain": False})]
    firmware = (Path(__file__).parents[1] / "firmware/ed1_v2/camera_worker.py").read_text()
    assert f"REFRESH = {CAMERA_REFRESH!r}\n" in firmware  # 两边一字不差
    for answer in (False, None):  # 没有要取的、或查不了：不发，也不让服务停
        hello(camera_times_v1=True)
    assert len(sent) == 1 and len(asked) == 3
