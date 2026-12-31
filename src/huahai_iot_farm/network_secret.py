"""盒子联网设置：解开后台加密的 WiFi 密码、给盒子的回执签名、回给盒子前把密码遮住。

异常只带错误码，不带明文、密文或钥匙内容。cryptography 只在用到时导入，别的服务不装它也能启动。
"""

from __future__ import annotations

# cryptography 不在 pyproject 的主依赖里：由 documents 组（dev 组也有）的 pdfplumber → pdfminer.six 带来。
# 改依赖文件会让发布脚本拒绝发后端，所以不单列；动那两组依赖时要留住它。
import base64
import hashlib
import hmac
from contextlib import suppress
from uuid import UUID

ACK_VERSION = "HH-NETWORK-ACK-v2"
MASK_VERSION = "HH-NETWORK-PASSWORD-v1"
MASKED_BYTES = 64
SEAL_LABEL = "HH-NETWORK-SETTINGS-v1"
KEY_BITS = 3072
SEALED_BYTES = KEY_BITS // 8


class SealError(Exception):
    """PASSWORD_UNREADABLE：这段密文解不开；SEAL_KEY_INVALID：平台自己的钥匙文件不对。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _padding(gateway_id: UUID):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    # label 绑着盒子：把一台盒子的密文挪给另一台，解不开
    return padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()),
        algorithm=hashes.SHA256(),
        label=f"{SEAL_LABEL}\n{gateway_id}".encode("ascii"),
    )


def _load_private(pem: bytes):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        key = load_pem_private_key(pem, password=None)
    except (TypeError, ValueError, UnsupportedAlgorithm):
        return None
    return key if isinstance(key, RSAPrivateKey) and key.key_size == KEY_BITS else None


def _load_public(pem: bytes):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    try:
        key = load_pem_public_key(pem)
    except (ValueError, UnsupportedAlgorithm):
        key = None
    # 在 except 外面抛，底层异常不会挂在异常链上进日志
    if not isinstance(key, RSAPublicKey) or key.key_size != KEY_BITS:
        raise SealError("SEAL_KEY_INVALID")
    return key


def load_private(private_pem: bytes):
    """解析私钥，交给 open_with 反复用。解析一次要一百多毫秒，还占着全局锁，常驻服务只该做一次。"""
    key = _load_private(private_pem)
    if key is None:
        raise SealError("SEAL_KEY_INVALID")
    return key


def open_sealed(private_pem: bytes, gateway_id: UUID, sealed: bytes) -> str:
    return open_with(load_private(private_pem), gateway_id, sealed)


def open_with(key, gateway_id: UUID, sealed: bytes) -> str:
    """同 open_sealed；key 是 load_private 的结果。"""
    password = None
    if len(sealed) == SEALED_BYTES:
        # 含 UnicodeDecodeError，它带着明文，不能挂在异常链上
        with suppress(ValueError):
            password = key.decrypt(sealed, _padding(gateway_id)).decode("utf-8")
    if password is None:
        raise SealError("PASSWORD_UNREADABLE")
    return password


def seal(public_pem: bytes, gateway_id: UUID, password: str) -> bytes:
    """只给测试和本机验收用；线上由浏览器加密。"""
    return _load_public(public_pem).encrypt(password.encode("utf-8"), _padding(gateway_id))


def public_spki_b64(public_pem: bytes) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    der = _load_public(public_pem).public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii")


def _mac(key: bytes, *fields: str) -> bytes:
    if any("\n" in field for field in fields):
        raise ValueError("SIGNED_FIELD_INVALID")
    return hmac.new(key, "\n".join(fields).encode("ascii"), hashlib.sha256).digest()


def ack(key: bytes, node: str, nonce: str, version: int, settings: str | None) -> str:
    """settings 是原样回给盒子的那段文本，没有就是 None：连内容一起签，中间改了盒子不认。

    key 是派生后的收图钥匙（camera_signing.derive_upload_key），不是设备钥匙。
    """
    digest = hashlib.sha256((settings or "").encode("utf-8")).hexdigest()
    return _mac(key, ACK_VERSION, node, nonce, str(version), digest).hex()


def mask_password(key: bytes, node: str, nonce: str, version: int, password: str) -> str:
    """边缘到中继那一段是明文 http，密码不能原样放进去。补到定长，看不出有多长。

    随机数每次请求都不同、平台不收用过的，所以同一段遮盖不会用两次。
    """
    raw = password.encode("utf-8").ljust(MASKED_BYTES, b"\0")
    if len(raw) != MASKED_BYTES:
        raise ValueError("PASSWORD_TOO_LONG")
    stream = b"".join(_mac(key, MASK_VERSION, node, nonce, str(version), str(block)) for block in range(2))
    return bytes(left ^ right for left, right in zip(raw, stream, strict=True)).hex()
