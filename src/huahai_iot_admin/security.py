"""Password, opaque-token, CSRF, and RFC 6238 helpers."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import struct
from datetime import UTC, datetime

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65_536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


def hash_admin_password(password: str) -> str:
    """Return an Argon2id hash; plaintext is never retained by the repository."""

    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("admin passwords must contain at least 12 characters")
    return _PASSWORD_HASHER.hash(password)


def validate_new_admin_password(password: str) -> None:
    """Apply the production password policy without ever returning the secret."""

    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise ValueError("admin passwords must contain between 12 and 1024 characters")
    if any(character.isspace() for character in password):
        raise ValueError("admin passwords cannot contain whitespace")
    required = (
        any(character.islower() for character in password),
        any(character.isupper() for character in password),
        any(character.isdigit() for character in password),
        any(not character.isalnum() for character in password),
    )
    if not all(required):
        raise ValueError("admin passwords require lowercase, uppercase, digit, and symbol")


def verify_admin_password(password_hash: str, password: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError, TypeError):
        return False


def new_opaque_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def canonical_json_hash(value: object) -> str:
    """Hash a deterministic JSON representation for idempotency and approvals."""

    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=lambda item: item.isoformat() if isinstance(item, datetime) else str(item),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def user_agent_hash(user_agent: str | None) -> str | None:
    if not user_agent:
        return None
    return hashlib.sha256(user_agent.encode("utf-8")).hexdigest()


def login_hint(login_name: str) -> str:
    digest = hashlib.sha256(login_name.strip().casefold().encode("utf-8")).hexdigest()
    return f"login:{digest[:16]}"


def _decode_totp_secret(secret: str) -> bytes:
    normalized = "".join(secret.split()).upper()
    padding = "=" * ((8 - len(normalized) % 8) % 8)
    return base64.b32decode(normalized + padding, casefold=True)


def totp_at_counter(secret: str, counter: int, *, digits: int = 6) -> str:
    if counter < 0:
        raise ValueError("counter cannot be negative")
    key = _decode_totp_secret(secret)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary % (10**digits):0{digits}d}"


def generate_totp(
    secret: str,
    *,
    at: datetime | None = None,
    period_seconds: int = 30,
    digits: int = 6,
) -> str:
    current = at or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("TOTP time must include a timezone")
    counter = int(current.timestamp()) // period_seconds
    return totp_at_counter(secret, counter, digits=digits)


def matching_totp_counter(
    secret: str,
    code: str,
    *,
    at: datetime,
    period_seconds: int = 30,
    allowed_drift_steps: int = 1,
) -> int | None:
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("TOTP time must include a timezone")
    counter = int(at.timestamp()) // period_seconds
    matches: list[int] = []
    try:
        for candidate in range(counter - allowed_drift_steps, counter + allowed_drift_steps + 1):
            if candidate >= 0 and hmac.compare_digest(totp_at_counter(secret, candidate), code):
                matches.append(candidate)
    except (ValueError, TypeError, binascii.Error):
        return None
    return max(matches) if matches else None


__all__ = [
    "canonical_json_hash",
    "generate_totp",
    "hash_admin_password",
    "login_hint",
    "matching_totp_counter",
    "new_opaque_token",
    "token_hash",
    "user_agent_hash",
    "validate_new_admin_password",
    "verify_admin_password",
]
