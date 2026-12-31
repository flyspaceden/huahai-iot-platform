"""盒子联网方式 Task 11：盒子报联网状态、取设置的地址。只测主流程和权限安全。

前面几条用假仓库；最后一条在不提交的事务里执行迁移 157，走真的数据库函数。
"""

import contextlib
import json
import logging
import os
import sys
import time
from base64 import b64encode
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_gateway_network_settings_157_postgres import INTAKE, SSID, owner, report, row, save, scene, view
from test_network_secret import keypair

from huahai_iot.config_control_service import FileControlKeyVault
from huahai_iot_farm import camera_intake_app, network_secret
from huahai_iot_farm.camera_intake_app import create_camera_intake_app
from huahai_iot_farm.camera_intake_repository import CameraIntakeRepository
from huahai_iot_farm.camera_signing import sign

__all__ = ["owner", "scene"]  # 夹具

NODE = "test-node-01"
KEY = bytes(range(32))
GATEWAY = UUID("3f2b8c1a-0d4e-4f5a-9b6c-7d8e9f0a1b2c")
PASSWORD = "test pass-1234"
KEY_FILE = "HUAI_CAMERA_INTAKE_NETWORK_PRIVATE_KEY_FILE"
LOGGER = "huahai_iot_farm.camera_intake_app"


@pytest.fixture(scope="module")
def pems(tmp_path_factory):
    root = tmp_path_factory.mktemp("network-keys")
    private, public = root / "private.pem", root / "public.pem"
    keypair.create_keypair(private, public)
    return private, public.read_bytes()


class FakeRepository:
    def __init__(self):
        self.settings = None
        self.reports, self.unreadable = [], []
        self.purged = 0

    def network_exchange(self, node, nonce, body):
        self.reports.append((node, nonce, body))
        return {"gateway_id": str(GATEWAY), "desired_version": 4, "settings": self.settings}

    def network_unreadable(self, gateway_id, version):
        self.unreadable.append((gateway_id, version))

    def network_purge(self):
        self.purged += 1
        return 0

    def preview_purge(self, limit):
        return []


def _settings(sealed):
    return {
        "schema": "HH-NETWORK-SETTINGS-v1",
        "version": 4,
        "primary": "LTE",
        "backup": True,
        "lte": {"apn": ""},
        "wifi": {"ssid_hex": SSID, "wifi_password_sealed": sealed and b64encode(sealed).decode()},
    }


@pytest.fixture
def start(tmp_path, monkeypatch, pems):
    monkeypatch.setenv(KEY_FILE, str(pems[0]))

    def build(repository, node=NODE):
        keys, photos = tmp_path / "keys", tmp_path / "photos"
        keys.mkdir(mode=0o700, exist_ok=True)
        photos.mkdir(mode=0o750, exist_ok=True)
        (keys / f"{node}.key").write_text(KEY.hex())
        (keys / f"{node}.key").chmod(0o600)
        return TestClient(
            create_camera_intake_app(repository, key_vault=FileControlKeyVault(keys), storage_root=photos)
        )

    return build


def _send(client, payload, node=NODE, key=KEY):
    """返回（回复，本次的随机数）。"""
    path = f"/api/iot/control/v1/devices/{node}/network-settings"
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    signed_at, nonce = int(time.time() * 1000), uuid4().hex
    headers = {
        "X-HH-Signed-At": str(signed_at),
        "X-HH-Nonce": nonce,
        "X-HH-Signature": sign(key, "POST", path, node, signed_at, nonce, body),
    }
    return client.post(path, content=body, headers=headers), nonce


def _wifi(nonce, password=PASSWORD, node=NODE, version=4):
    enc = password and network_secret.mask_password(KEY, node, nonce, version, password)
    return {"ssid_hex": SSID, "password_enc": enc}


def _opened(response, nonce, node=NODE):
    """照盒子的做法：先核对回执，再解开设置那段文本。"""
    answer = response.json()
    text = answer["settings"]
    assert answer["ack"] == network_secret.ack(KEY, node, nonce, answer["desired_version"], text)
    assert PASSWORD not in response.text and PASSWORD.encode().hex() not in response.text
    return text if text is None else json.loads(text)


def _refusal(sent):
    return sent[0].status_code, sent[0].json()["error"]["reason_code"]


def test_exchange_returns_signed_settings_with_masked_password(start, pems):
    repository = FakeRepository()
    repository.settings = _settings(network_secret.seal(pems[1], GATEWAY, PASSWORD))
    client = start(repository)
    switch = {"at": 1798700000, "reason": "PRIMARY_DOWN", "from": "LTE", "to": "WIFI"}
    sent = report(rejected={"version": 3, "reason": "WIFI_AUTH_FAILED"}, last_switch=switch)
    response, nonce = _send(client, sent)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"ack", "desired_version", "settings"}
    assert response.json()["desired_version"] == 4
    assert _opened(response, nonce) == {
        "schema": "HH-NETWORK-SETTINGS-v1",
        "version": 4,
        "primary": "LTE",
        "backup": True,
        "lte": {"apn": ""},
        "wifi": _wifi(nonce),
    }
    assert repository.reports == [(NODE, nonce, sent)] and repository.unreadable == []
    # 没有密文：盒子沿用自己存的密码；不用 WiFi：wifi 是 null
    repository.settings = _settings(None)
    assert _opened(*_send(client, sent))["wifi"] == {"ssid_hex": SSID, "password_enc": None}
    repository.settings = {**_settings(None), "wifi": None}
    assert _opened(*_send(client, sent))["wifi"] is None


def test_private_key_parsed_once_at_start(start, pems, monkeypatch):
    parsed = []
    real = network_secret._load_private
    monkeypatch.setattr(network_secret, "_load_private", lambda pem: parsed.append(1) or real(pem))
    repository = FakeRepository()
    repository.settings = _settings(network_secret.seal(pems[1], GATEWAY, PASSWORD))
    client = start(repository)
    assert parsed == [1]
    for _ in range(2):
        response, nonce = _send(client, report())
        assert _opened(response, nonce)["wifi"] == _wifi(nonce)
    assert parsed == [1]


def test_bad_signature_refused(start):
    repository = FakeRepository()
    assert _refusal(_send(start(repository), report(), key=bytes(32))) == (401, "BAD_SIGNATURE")
    assert repository.reports == []


def test_unknown_box_403(start):
    repository = FakeRepository()
    refused = _refusal(_send(start(repository), report(), node="test-node-02"))
    assert refused == (403, "GATEWAY_NOT_IN_SERVICE") and repository.reports == []


def test_oversized_body_413(start):
    repository = FakeRepository()
    client = start(repository)
    body = json.dumps(report()).encode()
    assert _send(client, body.ljust(2048))[0].status_code == 200
    assert _refusal(_send(client, body.ljust(2049))) == (413, "TOO_LARGE")
    assert len(repository.reports) == 1


def test_unknown_field_refused(start):
    repository = FakeRepository()
    client = start(repository)
    for bad in (
        report(wifi_password="x"),
        report(rejected={"version": 3, "reason": "WIFI_FAILED", "note": "x"}),
        report(active_version="0"),
        b"[]",
    ):
        assert _refusal(_send(client, bad)) == (422, "VALIDATION_FAILED")
    assert repository.reports == []


def test_unreadable_password_marks_failed_and_returns_no_settings(start, pems, caplog):
    repository = FakeRepository()
    client = start(repository)
    other_box = network_secret.seal(pems[1], uuid4(), PASSWORD)
    # 换了盒子的密文；解得开但盒子用不了的密码
    unusable = [
        network_secret.seal(pems[1], GATEWAY, text) for text in ("short", "x" * 64, "示例密码一二三四")
    ]
    for sealed in (other_box, *unusable):
        repository.settings = _settings(sealed)
        response, nonce = _send(client, report())
        assert response.json() == {
            "ack": network_secret.ack(KEY, NODE, nonce, 4, None),
            "desired_version": 4,
            "settings": None,
        }
    assert repository.unreadable == [(GATEWAY, 4)] * 4
    assert f"node={NODE} reason=PASSWORD_UNREADABLE" in caplog.text


@pytest.mark.parametrize(
    "broken", ["unset", "missing", "invalid", "shared", "symlink", "other_owner", "no_library"]
)
def test_platform_key_problem_does_not_blame_password(start, pems, tmp_path, monkeypatch, caplog, broken):
    sealed = network_secret.seal(pems[1], GATEWAY, PASSWORD)
    path = tmp_path / "private.pem"
    if broken == "unset":
        monkeypatch.delenv(KEY_FILE)
    else:
        monkeypatch.setenv(KEY_FILE, str(path))
    if broken in ("invalid", "shared"):
        path.write_bytes(b"not a key" if broken == "invalid" else pems[0].read_bytes())
        path.chmod(0o644 if broken == "shared" else 0o600)
    if broken == "symlink":
        path.symlink_to(pems[0])
    if broken in ("other_owner", "no_library"):
        monkeypatch.setenv(KEY_FILE, str(pems[0]))
    if broken == "no_library":
        monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.serialization", None)
    if broken == "other_owner":  # 造不出别人的文件，换成让服务以为自己是另一个账号，只在读私钥时换
        real = camera_intake_app._network_private_key

        def as_other():
            with monkeypatch.context() as patch:
                patch.setattr(os, "geteuid", lambda: os.stat(pems[0]).st_uid + 1)
                return real()

        monkeypatch.setattr(camera_intake_app, "_network_private_key", as_other)
    repository = FakeRepository()
    repository.settings = _settings(sealed)
    client = start(repository)
    code = {"unset": "SEAL_KEY_NOT_CONFIGURED", "no_library": "SEAL_LIBRARY_MISSING"}.get(
        broken, "SEAL_KEY_INVALID"
    )
    assert f"network private key unusable: reason={code}" in caplog.text  # 启动时就写明
    response, nonce = _send(client, report())
    assert response.status_code == 200 and response.json()["settings"] is None
    assert response.json()["ack"] == network_secret.ack(KEY, NODE, nonce, 4, None)
    assert repository.unreadable == []
    assert f"node={NODE} reason={code}" in caplog.text
    # 不带密码的照常给
    repository.settings = _settings(None)
    assert _opened(*_send(client, report()))["version"] == 4


def test_password_never_logged(start, pems, caplog):
    caplog.set_level(logging.DEBUG)
    repository = FakeRepository()
    client = start(repository)
    good = network_secret.seal(pems[1], GATEWAY, PASSWORD)
    bad = network_secret.seal(pems[1], GATEWAY, "示例" + PASSWORD)
    for sealed in (good, bad):
        repository.settings = _settings(sealed)
        assert _send(client, report(wifi_ssid_hex=SSID))[0].status_code == 200
    _send(client, report(wifi_password=PASSWORD))
    assert LOGGER in {record.name for record in caplog.records}
    logged = caplog.text + "".join(repr(record.__dict__) for record in caplog.records)
    for secret in (PASSWORD, b64encode(good).decode(), b64encode(bad).decode(), SSID, KEY.hex()):
        assert secret not in logged


def test_purge_runs_after_start(start):
    repository = FakeRepository()
    with start(repository):
        deadline = time.monotonic() + 5
        while not repository.purged and time.monotonic() < deadline:
            time.sleep(0.01)
    assert repository.purged == 1


def test_real_database_functions(start, scene, pems):
    """取到设置、换好、解不开，都走真的 157 函数，以收图账号的权限调用。不启动后台任务，免得抢同一个连接。"""
    s = scene

    @contextlib.contextmanager
    def intake():
        with s.c.transaction():
            s.c.execute("SET LOCAL ROLE " + INTAKE)
            yield s.c
            s.c.execute("RESET ROLE")

    node = s.farm.code
    repository = CameraIntakeRepository(intake)
    client = start(repository, node)

    def send(**extra):
        response, nonce = _send(client, report(**extra), node=node)
        assert response.status_code == 200, response.text
        return {**response.json(), "settings": _opened(response, nonce, node), "nonce": nonce}

    first = send()
    assert (first["desired_version"], first["settings"]) == (0, None)
    save(s, sealed=network_secret.seal(pems[1], s.farm.gateway, PASSWORD))
    given = send()
    version = row(s)["version"]
    assert given["desired_version"] == given["settings"]["version"] == version
    assert given["settings"]["wifi"] == _wifi(given["nonce"], node=node, version=version)
    assert row(s)["status"] == "FETCHED"
    done = send(active_version=version, link="LTE", role="PRIMARY", signal=23, wifi_ssid_hex=SSID)
    assert (done["desired_version"], done["settings"]) == (version, None)
    assert row(s)["status"] == "APPLIED"

    save(s, sealed=network_secret.seal(pems[1], uuid4(), PASSWORD))  # 别的盒子的密文
    assert send(active_version=version)["settings"] is None
    desired = view(s)["desired"]
    assert (desired["status"], desired["reason_code"]) == ("FAILED", "PASSWORD_UNREADABLE")
    assert row(s)["wifi_password_sealed"] is None

    unknown_reason = report(rejected={"version": 1, "reason": "NOT_A_REASON"})
    assert _refusal(_send(client, unknown_reason, node=node)) == (422, "VALIDATION_FAILED")
    assert repository.network_purge() == 0
