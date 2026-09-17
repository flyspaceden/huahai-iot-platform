import hashlib
import hmac
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/capability_probe.py"
spec = importlib.util.spec_from_file_location("capability_probe", path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def test_hmac_vectors_and_long_key():
    for key, data in [
        (b"\x0b" * 20, b"Hi There"),
        (b"Jefe", b"what do ya want for nothing?"),
        (b"\xaa" * 131, b"long-key"),
    ]:
        assert probe.hmac_sha256(hashlib, key, data) == hmac.new(key, data, hashlib.sha256).digest()


def test_host_probe_does_not_import_or_claim_hardware(capsys):
    probe.run()
    assert "NOT_DEVICE_NO_HARDWARE_CLAIM" in capsys.readouterr().out
