"""果园摄像头：盒子请求收图服务的签名。异常只带错误码，不带钥匙、签名或请求内容。"""

from __future__ import annotations

import hashlib
import hmac
import re

UPLOAD_KEY_PURPOSE = b"camera-upload"
SIGNATURE_VERSION = "HH-CAMERA-UPLOAD-v1"
WINDOW_MS = 300_000
_NONCE = re.compile(r"[A-Za-z0-9_-]{16,64}")
_SIGNATURE = re.compile(r"[0-9a-f]{64}")


class SignatureError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def derive_upload_key(control_key: bytes) -> bytes:
    if len(control_key) != 32:
        raise ValueError("CONTROL_KEY_INVALID")
    return hmac.new(control_key, UPLOAD_KEY_PURPOSE, hashlib.sha256).digest()


def canonical(method: str, path: str, node: str, signed_at_ms: int, nonce: str, body_sha256: str) -> bytes:
    fields = (SIGNATURE_VERSION, method.upper(), path, node, str(signed_at_ms), nonce, body_sha256)
    if any("\n" in field for field in fields):
        raise ValueError("SIGNED_FIELD_INVALID")
    return "\n".join(fields).encode("ascii")


def sign(
    key: bytes, method: str, path: str, node: str, signed_at_ms: int, nonce: str, body: bytes
) -> str:
    message = canonical(method, path, node, signed_at_ms, nonce, hashlib.sha256(body).hexdigest())
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify(
    key: bytes,
    signature: str,
    method: str,
    path: str,
    node: str,
    signed_at_ms: int,
    nonce: str,
    body: bytes,
    *,
    now_ms: int,
) -> None:
    if not _NONCE.fullmatch(nonce):
        raise SignatureError("BAD_NONCE")
    if not _SIGNATURE.fullmatch(signature):
        raise SignatureError("BAD_SIGNATURE")
    try:
        expected = sign(key, method, path, node, signed_at_ms, nonce, body)
    except ValueError:  # 路径等含换行或非 ASCII，盒子不可能签出来
        raise SignatureError("BAD_SIGNATURE") from None
    if not hmac.compare_digest(expected, signature):
        raise SignatureError("BAD_SIGNATURE")
    if abs(now_ms - signed_at_ms) > WINDOW_MS:
        raise SignatureError("SIGNATURE_EXPIRED")
