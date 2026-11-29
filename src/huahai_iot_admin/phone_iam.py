"""SMS onboarding remains separate from business sessions and IAM approval."""

from __future__ import annotations

import base64
import secrets
from datetime import timedelta
from typing import Any

from .iam_management import effective_user
from .models import SystemRole, UserStatus
from .phone_auth import PhoneAuthError, normalize_phone
from .security import hash_admin_password, matching_totp_counter


class PhoneIamService:
    def __init__(self, repo, store, otp, clock, require_mfa: bool = True):
        self.repo, self.store, self.otp, self.clock = repo, store, otp, clock
        # 与 AdminSettings.require_login_mfa 一致；install_phone_routes 会按设置覆盖。
        self.require_mfa = require_mfa
        if isinstance(store, MemoryPhoneIdentityStore):
            store.proof_store = otp.store

    @property
    def require_mfa(self):
        return self._require_mfa

    @require_mfa.setter
    def require_mfa(self, value):
        self._require_mfa = value
        # 内存演示存储与数据库 iam.mfa_required() 同口径：开关关着时换手机号不要验证器
        if isinstance(self.store, MemoryPhoneIdentityStore):
            self.store.require_mfa = value

    def user_for_phone_hash(self, phone_hash):
        """手机号 + 密码登录：按手机号摘要找短信账号（以手机号身份为准）；找不到返回 None。"""
        return self.store.user_for_phone_hash(phone_hash)

    def ensure_member_account(self, phone):
        """手机号还没有短信账号时（只在短信登录、验证码通过后调用）：这个人在某公司是在用成员 →
        按需建成员影子账号（初始密码随机、谁也不知道，本人短信登录后可自行设置），返回账号编号；
        不是在用成员、或当前存储不支持（内存演示）→ None，与改动前一样不能登录。"""
        ensure = getattr(self.store, "ensure_member_shadow_account", None)
        if ensure is None:
            return None
        phone = normalize_phone(phone)
        return ensure(phone, self.otp.phone_hash(phone), hash_admin_password(secrets.token_urlsafe(32)))

    def ensure_insurer_account(self, phone):
        """扫码确认人不是养殖成员时：这个人是保险在用人员 → 按需建保险电脑账号（不挂任何公司范围，
        登记进 iam.insurer_screen_accounts，只能进保险接口），返回账号编号；不是 / 存储不支持 → None。"""
        ensure = getattr(self.store, "ensure_insurer_shadow_account", None)
        if ensure is None:
            return None
        phone = normalize_phone(phone)
        return ensure(phone, self.otp.phone_hash(phone), hash_admin_password(secrets.token_urlsafe(32)))

    def _call(self, op, **payload):
        result = self.store.identity(op, payload)
        if result.get("error"):
            raise PhoneAuthError(result["error"])
        return result

    def invite(
        self, *, actor_id, phone, display_name, organization_id, station_ids, role, reason, command_factory,
        valid_until=None,
    ):
        role = SystemRole(role)
        if valid_until is not None and (valid_until.tzinfo is None or valid_until <= self.clock()):
            raise PhoneAuthError("CHANGE_REQUEST_EXPIRY_INVALID")
        actor = self.repo.get_user(actor_id)
        if actor:
            actor = effective_user(actor, self.clock())
        if not actor or actor.status is not UserStatus.ACTIVE:
            raise PhoneAuthError("ROLE_FORBIDDEN")
        platform = SystemRole.PLATFORM_SUPER_ADMIN in actor.roles
        if valid_until is not None and not platform:
            raise PhoneAuthError("SCOPE_FORBIDDEN")
        if not platform and (
            SystemRole.ORG_ADMIN not in actor.roles
            or role not in {SystemRole.VIEWER, SystemRole.STATION_OPERATOR}
            or organization_id not in actor.organization_scopes
            or (
                getattr(actor, "has_station_scope_limit", bool(actor.station_scopes))
                and (not station_ids or not set(station_ids) <= actor.station_scopes)
            )
        ):
            raise PhoneAuthError("SCOPE_FORBIDDEN")
        phone_hash = self.otp.phone_hash(phone)
        login = "sms_" + phone_hash
        identity = self._call(
            "lookup", phone_hash=phone_hash, organization_id=organization_id, actor_id=actor_id
        )
        if identity.get("organization_id") not in (None, organization_id):
            raise PhoneAuthError("PHONE_PLATFORM_REVIEW_REQUIRED")
        user = self.repo.get_user(identity["user_id"]) if identity.get("user_id") else None
        user = user or self.repo.find_user_by_login(login)
        if user is None:
            user = self.repo.create_managed_user(
                actor_id=actor_id,
                login_name=login,
                display_name=display_name,
                password_hash=hash_admin_password(secrets.token_urlsafe(64)),
                organization_ids=frozenset() if platform else frozenset({organization_id}),
                station_ids=frozenset() if platform else frozenset(station_ids),
                command=command_factory("iam.phone.user.create", {"phone_hash": phone_hash}, login),
            ).value
            user = self.repo.get_user(user.user_id)
        pending_identity = (platform and not user.roles and not user.organization_scopes
                            and (user.status is UserStatus.PENDING or (
                                user.status is UserStatus.ACTIVE and identity.get("organization_id") == organization_id)))
        if user.organization_scopes != frozenset({organization_id}) and not pending_identity:
            raise PhoneAuthError("PHONE_PLATFORM_REVIEW_REQUIRED")
        change = self.repo.create_user_role_change_request(
            user.user_id,
            actor_id=actor_id,
            role=role,
            organization_ids=frozenset({organization_id}),
            station_ids=frozenset(station_ids),
            valid_until=valid_until,
            reason=reason,
            base_version=user.version,
            expires_at=self.clock() + timedelta(days=7),
            command=command_factory(
                "iam.phone.invite",
                {
                    "phone_hash": phone_hash,
                    "role": role.value,
                    "organization_id": organization_id,
                    "station_ids": sorted(station_ids),
                },
                user.user_id,
            ),
        ).value
        return self._call(
            "invite",
            user_id=user.user_id,
            phone_hash=phone_hash,
            change_request_id=change.request_id,
            organization_id=organization_id,
            actor_id=actor_id,
            expires_at=(self.clock() + timedelta(days=7)).timestamp(),
        )

    def begin(self, phone_hash, browser_binding, *, proof_id):
        token = secrets.token_urlsafe(32)
        result = self._call(
            "begin",
            phone_hash=phone_hash,
            proof_id=proof_id,
            token_hash=self.otp.digest("onboarding", token),
            browser_hash=self.otp.digest("browser", browser_binding),
        )
        return dict(result, token=token)

    def _credential(self, token, browser_binding):
        return dict(
            token_hash=self.otp.digest("onboarding", token),
            browser_hash=self.otp.digest("browser", browser_binding),
        )

    def status(self, token, browser_binding):
        result = self._call("status", **self._credential(token, browser_binding))
        user = self.repo.get_user(result["user_id"])
        if not user or user.status in {UserStatus.DISABLED, UserStatus.LOCKED}:
            raise PhoneAuthError("PHONE_ACCOUNT_UNAVAILABLE")
        user = effective_user(user, self.clock())
        multi_company = len(user.organization_scopes) > 1
        if self.require_mfa and multi_company and SystemRole.PLATFORM_SUPER_ADMIN not in user.roles:
            raise PhoneAuthError("PHONE_PLATFORM_REVIEW_REQUIRED")
        ready = (
            bool(user.organization_scopes or user.has_global_read_scope)
            and bool(result.get("authorized"))
            and bool(user.roles)
            and user.status is UserStatus.ACTIVE
        )
        return dict(
            result,
            status="READY" if ready else "ONBOARDING_REQUIRED",
            mfa_enrollment_required=bool(
                self.require_mfa
                and (user.requires_mfa or result.get("pending_mfa_required"))
                and not user.mfa_enabled
            ),
        )

    def accept(self, token, browser_binding, invitation_id):
        self._call("accept", **self._credential(token, browser_binding), invitation_id=invitation_id)
        return self.status(token, browser_binding)

    def complete(self, token, browser_binding):
        status = self.status(token, browser_binding)
        if status["status"] != "READY" or status["mfa_enrollment_required"]:
            raise PhoneAuthError("ONBOARDING_REQUIRED")
        user = effective_user(self.repo.get_user(status["user_id"]), self.clock())
        self._call("consume", **self._credential(token, browser_binding))
        return user

    def change_phone(self, *, user, session_hash, proof, mfa_challenge_hash=None, phone=None):
        """phone：已由接口核对过摘要的新手机号明文（可空）；账号关联了人时 SQL 用它同步农事手机号。"""
        if proof.get("purpose") != "CHANGE_PHONE":
            raise PhoneAuthError("INVALID_CHALLENGE")
        result = self._call(
            "change_phone",
            mfa_challenge_hash=mfa_challenge_hash,
            session_hash=session_hash,
            user_id=user.user_id,
            phone_hash=proof["phone_hash"],
            proof_id=proof["proof_id"],
            phone=phone,
        )
        return dict(result, status="SIGN_IN_REQUIRED")

    def mfa_start(self, token, browser_binding):
        status = self.status(token, browser_binding)
        if not (status.get("authorized") or status.get("mfa_enrollment_authorized")) or not status["mfa_enrollment_required"]:
            raise PhoneAuthError("MFA_ENROLLMENT_NOT_ALLOWED")
        secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        self.store.enroll(self._credential(token, browser_binding), secret)
        return {"secret": secret, "algorithm": "SHA1", "digits": 6, "period_seconds": 30}

    def mfa_confirm(self, token, browser_binding, code):
        credential = self._credential(token, browser_binding)
        secret, enrollment_id = self.store.pending_secret(credential)
        counter = matching_totp_counter(secret, code, at=self.clock()) if secret else None
        # The persistent store limits confirmations even when code validation fails.
        self._call("mfa_confirm", **credential, counter=counter, enrollment_id=enrollment_id)
        return self.status(token, browser_binding)


class PostgresPhoneIdentityStore:
    def __init__(self, connect_factory, envelope, repo):
        self.connect, self.envelope, self.repo = connect_factory, envelope, repo

    def identity(self, operation: str, payload: dict[str, Any]):
        import psycopg
        from psycopg.errors import SerializationFailure
        from psycopg.types.json import Jsonb

        if operation in {"invite", "lookup"}:
            return self.repo._protected_rpc(
                "iam.user.create",
                "SELECT admin_rpc.phone_identity(%s,%s)",
                (operation, Jsonb(payload)),
                organization_id=payload["organization_id"],
                write=True,
            )
        for attempt in range(3):
            try:
                with self.connect() as conn, conn.transaction(), conn.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                    cursor.execute("SELECT admin_rpc.phone_identity(%s,%s)", (operation, Jsonb(payload)))
                    return cursor.fetchone()[0]
            except SerializationFailure as exc:
                if attempt == 2:
                    self.repo._raise_database_error(exc)
            except psycopg.Error as exc:
                self.repo._raise_database_error(exc)

    def user_for_phone_hash(self, phone_hash):
        return self.repo._user(self.repo._rpc("SELECT admin_rpc.find_user_by_phone_hash(%s)", (phone_hash,)))

    def ensure_member_shadow_account(self, phone, phone_hash, password_hash):
        value = self.repo._rpc(
            "SELECT admin_rpc.ensure_member_shadow_account(%s,%s,%s)",
            (phone, phone_hash, password_hash),
            write=True,
        )
        return None if value is None else str(value)

    def ensure_insurer_shadow_account(self, phone, phone_hash, password_hash):
        value = self.repo._rpc(
            "SELECT admin_rpc.ensure_insurer_shadow_account(%s,%s,%s)",
            (phone, phone_hash, password_hash),
            write=True,
        )
        return None if value is None else str(value)

    def enroll(self, credential, secret):
        if self.envelope is None:
            raise PhoneAuthError("MFA_ENVELOPE_UNAVAILABLE")
        ciphertext, version = self.envelope.encrypt(secret)
        result = self.identity(
            "mfa_start", dict(credential, ciphertext=ciphertext.hex(), key_version=version)
        )
        if result.get("error"):
            raise PhoneAuthError(result["error"])

    def pending_secret(self, credential):
        result = self.identity("mfa_pending", credential)
        if result.get("error"):
            raise PhoneAuthError(result["error"])
        if not result.get("ciphertext"):
            return None, None
        return (
            self.envelope(bytes.fromhex(result["ciphertext"]), result["key_version"]),
            result["enrollment_id"],
        )


class MemoryPhoneIdentityStore:
    def __init__(self, repo, clock):
        import threading

        self.repo, self.clock = repo, clock
        self.lock = threading.RLock()
        self.identities, self.invitations, self.tokens = {}, {}, {}
        self.trusted_legacy_users = set()
        self.enrollment_ids = {}
        self.used_stepups = set()
        self.proof_store = None
        self.repo._phone_role_apply_guard = self.guard_role_apply
        self.repo._phone_access_maintenance_guard = self.guard_access_maintenance
        self.verified_phone_changes = set()
        self.password_enabled_identities = set()
        self.require_mfa = True

    def user_for_phone_hash(self, phone_hash):
        from .phone_auth import is_sms_login_name

        with self.lock:
            user_id = self.identities.get(phone_hash)
        user = self.repo.get_user(user_id) if user_id else None
        return user if user is not None and is_sms_login_name(user.login_name) else None

    def guard_access_maintenance(self, user_id):
        target = self.repo.get_user(user_id)
        if not target:
            return False
        if not target.login_name.startswith("sms_"):
            return True
        phones = {phone for phone, user in self.identities.copy().items() if user == user_id}
        if any((user_id, phone) in self.verified_phone_changes for phone in phones):
            return True
        for row in tuple(self.invitations.values()):
            change = self.repo._change_requests.get(row["change_request_id"])
            if (row["user_id"] == user_id and row["phone_hash"] in phones and row["accepted"]
                and change and change.status.value == "APPLIED" and change.action == "iam.role.assign"
                and change.object_type == "admin_user" and change.object_id == user_id):
                return True
        return False

    def guard_role_apply(self, request_id):
        change = self.repo._change_requests.get(request_id)
        target = self.repo.get_user(change.object_id) if change else None
        rows = [r for r in self.invitations.values() if r["change_request_id"] == request_id]
        if rows:
            return all(r["accepted"] and r["expires_at"] > self.clock().timestamp() for r in rows)
        return not (target and target.login_name.startswith("sms_"))

    def identity(self, operation, p):
        from dataclasses import replace

        with self.lock:
            now = self.clock()
            if operation == "lookup":
                return {"user_id": self.identities.get(p["phone_hash"])}
            if operation in {"begin", "change_phone"}:
                if self.proof_store is None:
                    return {"error": "PHONE_PROOF_REQUIRED"}
                proof = self.proof_store.call(
                    "consume_proof",
                    dict(p, now=now.timestamp(), purpose="LOGIN" if operation == "begin" else "CHANGE_PHONE"),
                )
                if proof.get("error"):
                    return proof
            if operation == "change_phone":
                resolved = self.repo.resolve_session(p["session_hash"], now)
                if resolved.state.value != "ACTIVE" or resolved.user.user_id != p["user_id"]:
                    return {"error": "AUTH_SESSION_REQUIRED"}
                if resolved.user.requires_mfa and self.require_mfa:
                    stepup = self.repo.get_mfa_challenge(p.get("mfa_challenge_hash", ""))
                    if (
                        not stepup
                        or stepup.user_id != p["user_id"]
                        or not stepup.consumed_at
                        or stepup.consumed_at < now - timedelta(seconds=60)
                        or stepup.expires_at <= now
                        or stepup.challenge_hash in self.used_stepups
                    ):
                        return {"error": "AUTH_MFA_REQUIRED"}
                    self.used_stepups.add(stepup.challenge_hash)
                if not resolved.user.login_name.startswith("sms_"):
                    self.trusted_legacy_users.add(p["user_id"])
                previous = self.identities.get(p["phone_hash"])
                if previous and previous != p["user_id"]:
                    return {"error": "PHONE_IDENTITY_CONFLICT"}
                old_phones = {key for key, value in self.identities.items() if value == p["user_id"]}
                if not old_phones or p["user_id"] in self.password_enabled_identities or p["user_id"] in self.trusted_legacy_users:
                    self.password_enabled_identities.add(p["user_id"])
                    self.verified_phone_changes.add((p["user_id"], p["phone_hash"]))
                for invitation in self.invitations.values():
                    if invitation["user_id"] == p["user_id"] and invitation["phone_hash"] in old_phones:
                        invitation["phone_hash"] = p["phone_hash"]
                self.identities = {k: v for k, v in self.identities.items() if v != p["user_id"]}
                self.identities[p["phone_hash"]] = p["user_id"]
                for t in self.tokens.values():
                    if t["user_id"] == p["user_id"]:
                        t["consumed"] = True
                self.repo.revoke_user_sessions(p["user_id"], now)
                return {}
            if operation == "invite":
                existing = self.identities.get(p["phone_hash"])
                if existing and existing != p["user_id"]:
                    return {"error": "PHONE_IDENTITY_CONFLICT"}
                self.identities[p["phone_hash"]] = p["user_id"]
                identifier = secrets.token_urlsafe(24)
                row = dict(p, invitation_id=identifier, accepted=False)
                self.invitations[identifier] = row
                return {k: row[k] for k in ("invitation_id", "user_id", "change_request_id")}
            if operation == "begin":
                user_id = self.identities.get(p["phone_hash"])
                if not user_id:
                    return {"error": "PHONE_NOT_AUTHORIZED"}
                self.tokens[p["token_hash"]] = dict(
                    p, user_id=user_id, expires=now + timedelta(minutes=10), consumed=False, attempts=0
                )
                return {"user_id": user_id, "status": "ONBOARDING_REQUIRED"}
            token = self.tokens.get(p.get("token_hash"))
            if (
                not token
                or token["consumed"]
                or token["expires"] <= now
                or token["browser_hash"] != p.get("browser_hash")
            ):
                return {"error": "ONBOARDING_EXPIRED"}
            user_id = token["user_id"]
            rows = [r for r in self.invitations.values() if r["user_id"] == user_id]

            def applied(row):
                change = self.repo._change_requests.get(row["change_request_id"])
                return bool(change and change.status.value == "APPLIED")

            authorized = user_id in self.trusted_legacy_users or any(
                r["accepted"] and applied(r) for r in rows
            )
            if operation == "accept":
                row = self.invitations.get(p["invitation_id"])
                if not row or row["user_id"] != user_id or row["expires_at"] <= now.timestamp():
                    return {"error": "INVITATION_UNAVAILABLE"}
                change = self.repo._change_requests.get(row["change_request_id"])
                if not change or change.status.value in {"CANCELLED", "EXPIRED", "REJECTED", "FAILED"}:
                    return {"error": "INVITATION_UNAVAILABLE"}
                row["accepted"] = True
            if operation == "consume":
                if not authorized:
                    return {"error": "ONBOARDING_REQUIRED"}
                token["consumed"] = True
            if operation == "mfa_confirm":
                token["attempts"] += 1
                if (
                    token["attempts"] > 5
                    or p.get("counter") is None
                    or p.get("enrollment_id") != self.enrollment_ids.get(user_id)
                ):
                    return {"error": "AUTH_MFA_CODE_INVALID"}
                user = self.repo.get_user(user_id)
                if not authorized or not user.totp_secret or user.mfa_enabled:
                    return {"error": "MFA_ENROLLMENT_NOT_PENDING"}
                self.repo._users[user_id] = replace(
                    user, mfa_enabled=True, last_accepted_totp_counter=p["counter"], version=user.version + 1
                )
                self.repo.revoke_user_sessions(user_id, now)
            if operation not in {"status", "accept", "consume", "mfa_confirm"}:
                raise ValueError("unsupported identity operation")
            return {
                "user_id": user_id,
                "authorized": authorized,
                "invitations": [
                    {
                        "invitation_id": r["invitation_id"],
                        "change_request_id": r["change_request_id"],
                        "accepted": r["accepted"],
                        "status": "APPLIED" if applied(r) else "WAITING_AUTHORIZATION",
                    }
                    for r in rows
                ],
            }

    def enroll(self, credential, secret):
        from dataclasses import replace

        result = self.identity("status", credential)
        if not result.get("authorized"):
            raise PhoneAuthError("ONBOARDING_REQUIRED")
        user = self.repo.get_user(result["user_id"])
        if user.mfa_enabled:
            raise PhoneAuthError("MFA_ENROLLMENT_EXISTS")
        self.enrollment_ids[user.user_id] = secrets.token_urlsafe(16)
        self.repo._users[user.user_id] = replace(user, totp_secret=secret)

    def pending_secret(self, credential):
        result = self.identity("status", credential)
        if result.get("error"):
            raise PhoneAuthError(result["error"])
        user = self.repo.get_user(result["user_id"])
        return (None, None) if user.mfa_enabled else (user.totp_secret, self.enrollment_ids.get(user.user_id))
