"""Phone proof only: SMS never grants IAM permissions or MFA assurance."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
from datetime import datetime
from typing import Any, Protocol


class PhoneAuthError(ValueError):
    pass


def normalize_phone(value: str) -> str:
    value = re.sub(r"[\s()-]", "", value)
    if re.fullmatch(r"1[3-9]\d{9}", value):
        value = "+86" + value
    if not re.fullmatch(r"\+861[3-9]\d{9}", value):
        raise PhoneAuthError("PHONE_REGION_UNSUPPORTED")
    return value


def hmac_phone_hash(secret: bytes, phone: str) -> str:
    """手机号摘要的唯一算法：HMAC-SHA256(secret, "phone:" + 规范化手机号)。"""
    return hmac.new(secret, ("phone:" + normalize_phone(phone)).encode(), hashlib.sha256).hexdigest()


# 短信账号的登录名恰为 sms_<64 位小写十六进制手机号摘要>（与数据库 011 的 '^sms_[0-9a-f]{64}$' 一致）；
# 只是以 sms_ 开头的普通登录名（如 sms_ops）不算。
_SMS_LOGIN_NAME = re.compile(r"sms_[0-9a-f]{64}")


def is_sms_login_name(login_name: str) -> bool:
    return bool(_SMS_LOGIN_NAME.fullmatch(login_name or ""))


class SmsSender(Protocol):
    def send(self, *, phone: str, code: str, idempotency_key: str) -> None: ...


class UnavailableSmsSender:
    def send(self, **kwargs: str) -> None:
        raise PhoneAuthError("SMS_UNAVAILABLE")


class PhoneStore(Protocol):
    def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]: ...


class PhoneAuthService:
    def __init__(self, store: PhoneStore, sender: SmsSender, secret: bytes):
        if len(secret) < 32:
            raise ValueError("phone HMAC secret must contain at least 32 bytes")
        self.store, self.sender, self.secret = store, sender, secret

    def digest(self, kind: str, value: str) -> str:
        return hmac.new(self.secret, (kind + ":" + value).encode(), hashlib.sha256).hexdigest()

    def phone_hash(self, phone: str) -> str:
        return hmac_phone_hash(self.secret, phone)

    def request(
        self, *, phone: str, purpose: str, browser_binding: str, client_key: str, now: datetime
    ) -> dict[str, Any]:
        phone = normalize_phone(phone)
        if purpose not in {"LOGIN", "CHANGE_PHONE"} or len(browser_binding) < 32 or not client_key:
            raise PhoneAuthError("INVALID_CHALLENGE")
        challenge_id = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1000000):06d}"
        payload = dict(
            challenge_id=challenge_id,
            phone_hash=self.phone_hash(phone),
            purpose=purpose,
            browser_hash=self.digest("browser", browser_binding),
            client_hash=self.digest("client", client_key),
            code_hash=self.digest("code", challenge_id + ":" + code),
            now=now.timestamp(),
        )
        result = self.store.call("request", payload)
        if result.get("error"):
            raise PhoneAuthError(result["error"])
        try:
            self.sender.send(phone=phone, code=code, idempotency_key=challenge_id)
        except Exception as exc:
            self.store.call("delivery", dict(challenge_id=challenge_id, success=False))
            raise PhoneAuthError("SMS_UNAVAILABLE") from exc
        self.store.call("delivery", dict(challenge_id=challenge_id, success=True))
        return {"challenge_id": challenge_id, "expires_in": 300}

    def verify(
        self,
        *,
        challenge_id: str,
        code: str,
        browser_binding: str,
        client_key: str,
        now: datetime,
        purpose: str = "LOGIN",
    ) -> dict[str, Any]:
        if len(challenge_id) > 128 or len(code) > 16:
            raise PhoneAuthError("INVALID_CODE")
        result = self.store.call(
            "verify",
            dict(
                challenge_id=challenge_id,
                code_hash=self.digest("code", challenge_id + ":" + code),
                purpose=purpose,
                browser_hash=self.digest("browser", browser_binding),
                client_hash=self.digest("client", client_key),
                now=now.timestamp(),
            ),
        )
        if result.get("error"):
            raise PhoneAuthError(result["error"])
        return result


class MemoryPhoneStore:
    """Isolated test implementation; never a production fallback."""

    def __init__(self):
        self.lock = threading.RLock()
        self.challenges: dict[str, dict[str, Any]] = {}
        self.proofs = {}
        self.budgets: dict[str, list[float]] = {}

    def _take(self, keys: list[tuple[str, int]], now: float) -> bool:
        for key, _ in keys:
            self.budgets[key] = [at for at in self.budgets.get(key, []) if at > now - 3600]
        if any(len(self.budgets[key]) >= limit for key, limit in keys):
            return False
        for key, _ in keys:
            self.budgets[key].append(now)
        return True

    def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            p = payload
            if operation == "consume_proof":
                proof = self.proofs.get(p.get("proof_id"))
                if (
                    not proof
                    or proof["consumed"]
                    or proof["expires_at"] <= p["now"]
                    or proof["phone_hash"] != p["phone_hash"]
                    or proof["purpose"] != p["purpose"]
                    or (p.get("browser_hash") is not None and proof["browser_hash"] != p["browser_hash"])
                ):
                    return {"error": "PHONE_PROOF_REQUIRED"}
                proof["consumed"] = True
                return {}
            if operation == "request":
                if any(
                    r["phone_hash"] == p["phone_hash"] and r["now"] > p["now"] - 60
                    for r in self.challenges.values()
                ):
                    return {"error": "RATE_LIMITED"}
                if not self._take(
                    [
                        ("send-phone:" + p["phone_hash"], 5),
                        ("send-client:" + p["client_hash"], 20),
                        ("send-global", 1000),
                    ],
                    p["now"],
                ):
                    return {"error": "RATE_LIMITED"}
                for row in self.challenges.values():
                    if row["phone_hash"] == p["phone_hash"] and row["purpose"] == p["purpose"]:
                        row["consumed"] = True
                self.challenges[p["challenge_id"]] = dict(p, delivered=False, consumed=False, attempts=0)
                return {}
            row = self.challenges.get(p["challenge_id"])
            if operation == "delivery":
                if row:
                    row["delivered"] = p["success"]
                    row["consumed"] = row["consumed"] or not p["success"]
                return {}
            if operation != "verify":
                raise ValueError("unsupported phone operation")
            keys = [("verify-client:" + p["client_hash"], 40)]
            if row:
                keys.append(("verify-phone:" + row["phone_hash"], 10))
            if not self._take(keys, p["now"]):
                return {"error": "RATE_LIMITED"}
            if row:
                row["attempts"] += 1
            if (
                not row
                or row["attempts"] > 5
                or row["consumed"]
                or not row["delivered"]
                or p["now"] >= row["now"] + 300
                or row["purpose"] != p["purpose"]
                or row["browser_hash"] != p["browser_hash"]
                or not hmac.compare_digest(row["code_hash"], p["code_hash"])
            ):
                return {"error": "INVALID_CODE"}
            row["consumed"] = True
            proof_id = secrets.token_urlsafe(32)
            self.proofs[proof_id] = dict(
                phone_hash=row["phone_hash"],
                purpose=row["purpose"],
                browser_hash=row["browser_hash"],
                consumed=False,
                expires_at=p["now"] + 300,
            )
            return {"phone_hash": row["phone_hash"], "purpose": row["purpose"], "proof_id": proof_id}


class PostgresPhoneStore:
    """RPC-only persistence; errors are returned so failed attempt budgets commit."""

    def __init__(self, connect_factory):
        self.connect = connect_factory

    def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        if operation not in {"request", "delivery", "verify"}:
            raise ValueError("unsupported phone operation")
        with self.connect() as conn, conn.transaction(), conn.cursor() as cursor:
            cursor.execute("SELECT admin_rpc.phone_challenge(%s, %s)", (operation, Jsonb(payload)))
            return cursor.fetchone()[0]
