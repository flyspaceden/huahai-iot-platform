"""小程序首次登录：填姓名和手机号，短信验证一次；之后微信直接登录。

验证码只存 HMAC 摘要；5 分钟有效、最多试 5 次；同一人 60 秒内不能重发、每天最多 10 条；
同一手机号每小时最多 5 条。一个手机号只属于一个人。

验证通过时按手机号认领 / 换绑 / 合并（迁移 012 的 farm.claim_person_by_phone，规则见设计 §5.7）：
认领、换绑后当前微信改挂到那个人身上，姓名改为本次提交的姓名（一键填入的微信昵称），接口随即为那个人
签发新会话；双方都有历史时拒绝。
已验证过手机号的人不再走这里改号（PHONE_ALREADY_VERIFIED），换号走 change：短信验证新号后由迁移 019 的
farm.change_own_phone 按 §5.7“不是空白时”表处理，并同步电脑登录用的手机号（第四期 F14 / F15）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from psycopg.errors import RaiseException

from .repository import fail

CODE_TTL = timedelta(minutes=5)
MAX_ATTEMPTS = 5
RESEND_AFTER = timedelta(seconds=60)
DAILY_LIMIT = 10
PHONE_HOURLY_LIMIT = 5
CONFLICT = ("PHONE_BELONGS_TO_OTHER", "这个手机号已属于另一位用户，请联系管理员", 409)
ALREADY_VERIFIED = ("PHONE_ALREADY_VERIFIED", "换手机号请到‘我的账号’里更换", 409)


def normalize_phone(value):
    value = re.sub(r"[\s()-]", "", str(value or ""))
    if re.fullmatch(r"1[3-9]\d{9}", value):
        value = "+86" + value
    if not re.fullmatch(r"\+861[3-9]\d{9}", value):
        fail("VALIDATION_FAILED", "请填写正确的 11 位手机号", 422)
    return value


def mask(phone):
    return phone[:6] + "****" + phone[-4:] if phone else None


class PhoneBinding:
    """sender: 具有 send(phone=, code=, idempotency_key=) 的短信发送器；secret: ≥32 字节。"""

    def __init__(self, sender, secret: bytes):
        if len(secret) < 32:
            raise ValueError("phone HMAC secret must contain at least 32 bytes")
        self.sender, self.secret = sender, secret

    def digest(self, challenge_id, code):
        return hmac.new(self.secret, f"bind:{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


class LocalTestSender:
    """仅本机演练：不发真实短信，记住最后一个验证码供测试读取。"""

    def __init__(self):
        self.sent = []

    def send(self, *, phone, code, idempotency_key):
        self.sent.append({"phone": phone, "code": code, "id": idempotency_key})


def from_environment():
    """复用后台已开通的短信配置文件（HUAHAI_PHONE_CONFIG_FILE）；未配置时返回 None。"""
    path = os.environ.get("HUAHAI_PHONE_CONFIG_FILE")
    if not path:
        return None
    fd = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError("SMS configuration requires owner-only regular file")
        with os.fdopen(fd, "r") as stream:
            fd = -1
            config = json.load(stream)
    finally:
        if fd >= 0:
            os.close(fd)
    if config.get("provider") != "aliyun":
        raise ValueError("unsupported SMS provider")
    from huahai_iot_admin.phone_runtime import AliyunSmsSender

    secret = base64.b64decode(config["hmac_secret_base64"], validate=True)
    return PhoneBinding(AliyunSmsSender(**config["aliyun"]), secret)


def status(tx):
    user = tx.one(
        "SELECT user_id,display_name,phone,phone_verified_at,linked_admin_user_id FROM farm.business_users WHERE user_id=%s",
        (tx.actor,),
    )
    if not user:
        fail("AUTH_REQUIRED", "请重新登录", 401)
    return {
        "user_id": user["user_id"],
        "display_name": user["display_name"],
        "phone": mask(user["phone"]),
        "phone_verified": user["phone_verified_at"] is not None,
        # 后台账号身份由后台手机号登录管理，不走小程序绑定。
        "binding_required": user["phone_verified_at"] is None and user["linked_admin_user_id"] is None,
    }


# 数据库拒绝认领时（迁移 012）：属主不能绕过行级策略 → 暂不可用；没有本人刚用过的验证码 → 按验证码失效处理
CLAIM_UNAVAILABLE = ("CLAIM_UNAVAILABLE", "暂时无法核对这个手机号，请稍后再试", 503)
PROOF_REQUIRED = ("CODE_EXPIRED", "验证码已失效，请重新获取", 422)


def _claim_refusal(error):
    text = str(error)
    if "HUAI_REASON:CLAIM_UNAVAILABLE" in text:
        fail(*CLAIM_UNAVAILABLE)
    if "HUAI_REASON:PHONE_PROOF_REQUIRED" in text:
        fail(*PROOF_REQUIRED)


def claim_outcome(tx, phone):
    """NEW / CLAIM / MERGE / REBIND / CONFLICT（只返回判定，不暴露对方是谁）。"""
    try:
        return tx.one("SELECT farm.phone_claim_outcome(%s) AS outcome", (phone,))["outcome"]
    except RaiseException as error:
        _claim_refusal(error)
        raise


def request_code(tx, binding, raw_phone, *, now=None):
    if binding is None:
        fail("SMS_UNAVAILABLE", "短信服务暂未开通，请联系管理员", 503)
    now = now or datetime.now(UTC)
    phone = normalize_phone(raw_phone)
    # 预建未认领、可换绑、可合并的号码照常发验证码；只有双方都有历史时才拒绝且不发短信。
    if claim_outcome(tx, phone) == "CONFLICT":
        fail(*CONFLICT)
    recent = tx.all(
        "SELECT created_at FROM farm.phone_bind_challenges WHERE user_id=%s AND created_at>%s ORDER BY created_at DESC",
        (tx.actor, now - timedelta(days=1)),
    )
    if recent and now - recent[0]["created_at"] < RESEND_AFTER:
        fail("SMS_TOO_FREQUENT", "验证码刚发过，请 1 分钟后再试", 429)
    if len(recent) >= DAILY_LIMIT or tx.one("SELECT farm.phone_bind_recent_sends(%s) AS n", (phone,))["n"] >= PHONE_HOURLY_LIMIT:
        fail("SMS_TOO_FREQUENT", "今天发送次数太多了，请明天再试", 429)
    challenge_id = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(1_000_000):06d}"
    tx.insert("phone_bind_challenges", {
        "challenge_id": challenge_id, "user_id": tx.actor, "phone": phone,
        "code_hash": binding.digest(challenge_id, code), "expires_at": now + CODE_TTL,
    })
    try:
        binding.sender.send(phone=phone, code=code, idempotency_key=challenge_id)
    except Exception:
        fail("SMS_UNAVAILABLE", "短信没有发出去，请稍后再试", 503)
    tx.execute("UPDATE farm.phone_bind_challenges SET delivered=true WHERE challenge_id=%s", (challenge_id,))
    return {"challenge_id": challenge_id, "phone": mask(phone), "expires_in": int(CODE_TTL.total_seconds())}


def _consume_code(tx, binding, phone, body, now):
    """核对并消费本人这条验证码；错误次数要保存，返回 {"_error": …} 由接口在提交后再报错，成功返回 None。"""
    row = tx.one(
        """SELECT * FROM farm.phone_bind_challenges WHERE challenge_id=%s AND user_id=%s AND phone=%s
        FOR UPDATE""",
        (body.challenge_id, tx.actor, phone),
    )
    if not row or row["consumed_at"] or row["expires_at"] <= now:
        fail("CODE_EXPIRED", "验证码已失效，请重新获取", 422)
    if row["attempts"] >= MAX_ATTEMPTS:
        fail("CODE_EXPIRED", "错误次数太多，请重新获取验证码", 422)
    if not hmac.compare_digest(row["code_hash"], binding.digest(row["challenge_id"], body.code.strip())):
        tx.execute(
            "UPDATE farm.phone_bind_challenges SET attempts=attempts+1 WHERE challenge_id=%s",
            (row["challenge_id"],),
        )
        return {"_error": ("CODE_WRONG", "验证码不对，请再看一下短信", 422)}
    tx.execute(
        "UPDATE farm.phone_bind_challenges SET consumed_at=%s WHERE challenge_id=%s",
        (now, row["challenge_id"]),
    )
    return None


def sync_shadow_name(tx, user_id):
    """小程序写了姓名（首登 / 认领 / 换绑 / 合并用微信昵称）后，
    同步到这个人的成员影子账号显示名（只影子账号）。"""
    tx.one("SELECT farm.sync_shadow_display_name(%s) AS done", (user_id,))


def change(tx, binding, body, phone_hash, *, now=None):
    """本人换手机号（第四期 F14）：验证新号的短信验证码 → farm.change_own_phone（NEW / MERGE / RETIRE；
    号码属于另一位有历史的人 → 409）；关联了电脑账号时同步电脑登录手机号（旧号不能再登录）。
    phone_hash 由接口用 huahai_iot_admin.phone_auth 的摘要算法算好传入（摘要密钥不进库）。"""
    if binding is None or phone_hash is None:
        fail("SMS_UNAVAILABLE", "短信服务暂未开通，请联系管理员", 503)
    now = now or datetime.now(UTC)
    phone = normalize_phone(body.phone)
    wrong = _consume_code(tx, binding, phone, body, now)
    if wrong:
        return wrong
    try:
        outcome = tx.one("SELECT farm.change_own_phone(%s,%s) AS v", (phone, phone_hash))["v"]["outcome"]
    except RaiseException as error:
        text = str(error)
        if "HUAI_REASON:PHONE_BELONGS_TO_OTHER" in text or "HUAI_REASON:PHONE_IDENTITY_CONFLICT" in text:
            fail(*CONFLICT)
        if "HUAI_REASON:AUTH_REQUIRED" in text:
            fail("AUTH_REQUIRED", "请重新登录", 401)
        if "HUAI_REASON:LEGACY_ADMIN_PHONE" in text:
            fail("LEGACY_ADMIN_PHONE", "这个账号的手机号请在电脑后台“我的账号”里更换", 409)
        _claim_refusal(error)
        raise
    return {"phone_masked": mask(phone), "phone_verified": True, "outcome": outcome}


def bind(tx, binding, body, *, now=None):
    if binding is None:
        fail("SMS_UNAVAILABLE", "短信服务暂未开通，请联系管理员", 503)
    me = tx.one("SELECT phone_verified_at FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    if me and me["phone_verified_at"] is not None:
        # 已验证过手机号的人不在这里静默改号、改名（第四期 F15）
        fail(*ALREADY_VERIFIED)
    now = now or datetime.now(UTC)
    phone = normalize_phone(body.phone)
    row = tx.one(
        """SELECT * FROM farm.phone_bind_challenges WHERE challenge_id=%s AND user_id=%s AND phone=%s
        FOR UPDATE""",
        (body.challenge_id, tx.actor, phone),
    )
    if not row or row["consumed_at"] or row["expires_at"] <= now:
        fail("CODE_EXPIRED", "验证码已失效，请重新获取", 422)
    if row["attempts"] >= MAX_ATTEMPTS:
        fail("CODE_EXPIRED", "错误次数太多，请重新获取验证码", 422)
    if not hmac.compare_digest(row["code_hash"], binding.digest(row["challenge_id"], body.code.strip())):
        tx.execute("UPDATE farm.phone_bind_challenges SET attempts=attempts+1 WHERE challenge_id=%s", (row["challenge_id"],))
        # 错误次数必须保存：先正常提交本事务，由接口在提交后再返回错误。
        return {"_error": ("CODE_WRONG", "验证码不对，请再看一下短信", 422)}
    if claim_outcome(tx, phone) == "CONFLICT":
        fail(*CONFLICT)
    tx.execute("UPDATE farm.phone_bind_challenges SET consumed_at=%s WHERE challenge_id=%s", (now, row["challenge_id"]))
    try:
        target = tx.one("SELECT farm.claim_person_by_phone(%s) AS user_id", (phone,))["user_id"]
    except RaiseException as error:
        if "HUAI_REASON:PHONE_BELONGS_TO_OTHER" in str(error):
            fail(*CONFLICT)
        _claim_refusal(error)
        raise
    if str(target) != str(tx.actor):
        # 认领 / 换绑：当前（空白）记录已退役、会话已作废。姓名改为本人这次填的（一键填入的微信昵称，
        # 设计 §11-18），不再保留开通时填的姓名；行级策略只允许写本人行，故本事务内临时以对方身份写入再切回。
        tx.execute("SELECT set_config('farm.actor_id',%s,true)", (str(target),))
        tx.execute("UPDATE farm.business_users SET display_name=%s,version=version+1 WHERE user_id=%s",
                   (body.display_name, target))
        tx.execute("SELECT set_config('farm.actor_id',%s,true)", (str(tx.actor),))
        # 电脑上的成员影子账号显示同一个名字（只改影子账号，须在上面改名之后）
        sync_shadow_name(tx, target)
        return {"user_id": target, "display_name": body.display_name, "phone": mask(phone),
                "phone_verified": True, "claimed_user_id": target}
    # 新号码，或已把无历史的预建空壳合并到本人：写本人手机号与姓名
    user = tx.one(
        """UPDATE farm.business_users SET phone=%s,phone_verified_at=%s,display_name=%s,version=version+1
        WHERE user_id=%s RETURNING user_id,display_name,phone,version""",
        (phone, now, body.display_name, tx.actor),
    )
    sync_shadow_name(tx, tx.actor)
    return {"user_id": user["user_id"], "display_name": user["display_name"], "phone": mask(user["phone"]),
            "phone_verified": True}
