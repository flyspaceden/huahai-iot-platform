import hashlib
import hmac

import pytest

from huahai_iot_farm.camera_signing import SignatureError, derive_upload_key, sign, verify

PATH = "/api/iot/control/v1/devices/test-node-01/camera-uploads"
NODE = "test-node-01"
NONCE = "n" * 16
SIGNED_AT = 1_000_000


def test_sign_and_verify_round_trip():
    key = derive_upload_key(bytes(range(32)))
    assert key == hmac.new(bytes(range(32)), b"camera-upload", hashlib.sha256).digest()
    s = sign(key, "POST", PATH, NODE, SIGNED_AT, NONCE, b"{}")
    # 按约定 B 逐行手拼一遍：盒子端照这个格式实现
    text = "\n".join(
        ["HH-CAMERA-UPLOAD-v1", "POST", PATH, NODE, "1000000", NONCE, hashlib.sha256(b"{}").hexdigest()]
    )
    assert s == hmac.new(key, text.encode("ascii"), hashlib.sha256).hexdigest()
    verify(key, s, "POST", PATH, NODE, SIGNED_AT, NONCE, b"{}", now_ms=SIGNED_AT + 299_000)

    def code(*, signature=s, method="POST", path=PATH, nonce=NONCE, body=b"{}", now_ms=SIGNED_AT):
        with pytest.raises(SignatureError) as caught:
            verify(key, signature, method, path, NODE, SIGNED_AT, nonce, body, now_ms=now_ms)
        return caught.value.code

    assert code(body=b"{ }") == "BAD_SIGNATURE"
    assert code(path=PATH + "x") == "BAD_SIGNATURE"
    assert code(method="PUT") == "BAD_SIGNATURE"
    assert code(signature="签名") == "BAD_SIGNATURE"
    assert code(now_ms=SIGNED_AT + 300_001) == "SIGNATURE_EXPIRED"
    assert code(now_ms=SIGNED_AT - 300_001) == "SIGNATURE_EXPIRED"
    assert code(nonce="短") == "BAD_NONCE"
