import importlib.util
import stat
from pathlib import Path
from uuid import UUID

import pytest

from huahai_iot_farm import network_secret
from huahai_iot_farm.camera_signing import derive_upload_key

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "network_settings_keypair", ROOT / "scripts/network_settings_keypair.py"
)
keypair = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(keypair)

GATEWAY = UUID("3F2B8C1A-0D4E-4F5A-9B6C-7D8E9F0A1B2C")
OTHER = UUID("3f2b8c1a-0d4e-4f5a-9b6c-7d8e9f0a1b2d")
PASSWORD = "示例 pass-1234"
# 固定向量：和 tests/test_ed2_net_switch_exchange.py 里的一字不差，改一处要改两处
ENC = ("518c93964f7c1d1d43b3f47558b3ff0ef1f50cba649e5c52220132cb3baad803"
       "164e64af5b70f3e7094ab8c4d9f1b28f4ef267f8975dcf5b61d82eef4fcb69fa")
TEXT = ('{"schema":"HH-NETWORK-SETTINGS-v1","version":4,"primary":"LTE","backup":true,"lte":{"apn":""},'
        '"wifi":{"ssid_hex":"e7a4bae4be8b","password_enc":"' + ENC + '"}}')


@pytest.fixture(scope="module")
def pems(tmp_path_factory):
    root = tmp_path_factory.mktemp("network-keys")
    private, public = root / "private.pem", root / "public.pem"
    assert keypair.main(["--private", str(private), "--public", str(public)]) == 0
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    return private.read_bytes(), public.read_bytes()


def test_round_trip(pems):
    private, public = pems
    sealed = network_secret.seal(public, GATEWAY, PASSWORD)
    assert len(sealed) == 384
    assert network_secret.open_sealed(private, GATEWAY, sealed) == PASSWORD


def assert_unreadable(private, gateway, sealed):
    with pytest.raises(network_secret.SealError) as caught:
        network_secret.open_sealed(private, gateway, sealed)
    # 异常链会进日志，所以连底层异常也不能挂着
    assert caught.value.args == ("PASSWORD_UNREADABLE",)
    assert caught.value.__context__ is None


def test_wrong_gateway_cannot_open(pems):
    private, public = pems
    assert_unreadable(private, OTHER, network_secret.seal(public, GATEWAY, PASSWORD))


def test_tampered_sealed_raises(pems):
    private, public = pems
    sealed = network_secret.seal(public, GATEWAY, PASSWORD)
    assert_unreadable(private, GATEWAY, sealed[:-1] + bytes([sealed[-1] ^ 1]))
    assert_unreadable(private, GATEWAY, sealed[:-1])


def test_bad_key_file_is_not_reported_as_bad_password(pems):
    with pytest.raises(network_secret.SealError) as caught:
        network_secret.open_sealed(b"not a key", GATEWAY, bytes(384))
    assert caught.value.code == "SEAL_KEY_INVALID"
    assert caught.value.__context__ is None


def test_public_spki_is_plain_base64_der(pems):
    from base64 import b64decode

    from cryptography.hazmat.primitives.serialization import load_der_public_key

    loaded = load_der_public_key(b64decode(network_secret.public_spki_b64(pems[1]), validate=True))
    assert loaded.key_size == 3072


def test_ack_matches_firmware():
    key = derive_upload_key(bytes(range(32)))
    assert key.hex() == "0623297ebfefdff88069d3a055d63350cd9a489d4f9696d840586d6d9ea334db"
    nonce = "AbCdEfGhIjKlMnOpQrStUv"
    assert network_secret.ack(key, "test-node-01", nonce, 4, TEXT) == (
        "b3d4b00ba266fe48fc60323f8ee92f9c2bca52e694e5e622a9f5c5d967891680"
    )
    assert network_secret.ack(key, "test-node-01", nonce, 0, None) == (
        "62a957bbf0cf40669886776b608d1a06648b6c98a3ed3a2155dc93005bed6ea9"
    )
    assert network_secret.mask_password(key, "test-node-01", nonce, 4, "example-pass") == ENC


def test_masked_password_is_bound_to_request_and_hides_length():
    key, seen = derive_upload_key(bytes(range(32))), set()
    one, other = "n" * 16, "m" * 16
    for node, nonce, version in (("a", one, 4), ("b", one, 4), ("a", other, 4), ("a", one, 5)):
        for password in ("example-pass", "x" * 63):
            seen.add(network_secret.mask_password(key, node, nonce, version, password))
    assert len(seen) == 8 and {len(value) for value in seen} == {128}
    with pytest.raises(ValueError):
        network_secret.mask_password(key, "a", "n" * 16, 4, "x" * 65)


@pytest.mark.parametrize("existing", ["private.pem", "public.pem"])
def test_keypair_script_refuses_to_overwrite(tmp_path, capsys, existing):
    (tmp_path / existing).write_bytes(b"keep")
    args = ["--private", str(tmp_path / "private.pem"), "--public", str(tmp_path / "public.pem")]
    assert keypair.main(args) == 1
    assert [path.name for path in tmp_path.iterdir()] == [existing]
    assert (tmp_path / existing).read_bytes() == b"keep"
    assert "BEGIN" not in "".join(capsys.readouterr())
