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
    # 固定向量：盒子端 net_switch.ack_of 用同一组输入，结果必须一字不差
    key = derive_upload_key(bytes(range(32)))
    assert key.hex() == "0623297ebfefdff88069d3a055d63350cd9a489d4f9696d840586d6d9ea334db"
    nonce = "AbCdEfGhIjKlMnOpQrStUv"
    assert network_secret.ack(key, "test-node-01", nonce, 4) == (
        "ff31f20a224e6203b6f99308fbb7570cb8abeec2fb4b0cc5e76f100f25fe4776"
    )
    assert network_secret.ack(key, "test-node-01", nonce, 0) == (
        "4daa7363b040ce4702b4bb79bf48cf6b89d65f7f0de96c483c46db33045677e5"
    )


@pytest.mark.parametrize("existing", ["private.pem", "public.pem"])
def test_keypair_script_refuses_to_overwrite(tmp_path, capsys, existing):
    (tmp_path / existing).write_bytes(b"keep")
    args = ["--private", str(tmp_path / "private.pem"), "--public", str(tmp_path / "public.pem")]
    assert keypair.main(args) == 1
    assert [path.name for path in tmp_path.iterdir()] == [existing]
    assert (tmp_path / existing).read_bytes() == b"keep"
    assert "BEGIN" not in "".join(capsys.readouterr())
