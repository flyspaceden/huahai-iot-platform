"""病虫害知识库 AI 拍照识别：后台识别进程的单轮处理（由 runtime_tasks 的 kb-recognition 任务调用）。

一次 run_once 最多领取一条任务、最多发出一次模型调用：
- 第 1 次用任务冻结的主模型；主模型“已开始”后没拿到合格结果，且任务冻结的后备等于本进程配置的后备、
  本进程有后备单价 → 记录回排队，
  由下一次 run_once 用后备模型调一次
  （库函数按 attempt_no 兜底：永远没有第 3 次、同一模型永远不调两次）。
- “已开始”之后的任何失败都不用同一模型重发；
  还没开始就失败的（权限变化、照片校验、知识库坏、密钥读不到）不换后备，
  例外只有主模型自身的配置问题（不在白名单 / 没单价）——有后备就直接换。
- AI 会员被拒（标“已开始”前预查被拒，或调模型时才被拒）：不换后备、不调模型，按原因码结束。
- 进程在“已开始”之后被杀：由认领函数的清扫按传入的可换后备（同上口径）决定换后备或终态，这里不做特殊处理。
日志不写照片内容、密钥、模型原文。
"""

from __future__ import annotations

import hashlib
import logging
import stat
import time
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from huahai_billing import meter
from huahai_billing.meter import BillingDenied, billing_call

from . import kb_recognition_knowledge as kb
from .ai_denial import denial_code
from .kb_recognition_provider import MODELS, KbProviderError, downscale
from .repository import FarmError, fail

log = logging.getLogger(__name__)

CREATE = "kb_recognition.create"
PROVIDER = "BAILIAN"
MAX_IMAGE_BYTES = 20_000_000
# 认领租约 90 秒（与 092 的 kb_recognition_claim 一致）；“已开始”不延长租约。
LEASE_SECONDS = 90
# 写“已开始”前至少还要剩 75 秒租约（单次外呼最长 60 秒 + 15 秒写结果的余量），
# 否则不开始：不写任何迁移，等租约到期由认领重新领取（未开始的任务可安全重领），
# 免得调用还没结束租约先到期、清扫又让后备模型并行调用一次。
MIN_LEASE_FOR_CALL = 75
_INT_MAX = 2**31 - 1
_LEASE_CONFLICT = "KB_RECOGNITION_LEASE_CONFLICT"


class _LeaseTooShort(Exception):
    """剩余租约不够一次外呼，不开始。"""


def _rpc(service, job, operation, body=None):
    return service.repository.run(
        None,
        None,
        lambda tx: tx.one(
            "SELECT farm.kb_recognition_transition(%s,%s,%s,%s) AS value",
            (job["job_id"], job["lease_token"], operation, Jsonb(body or {})),
        )["value"],
    )


def _as_initiator(service, job, operation):
    """以发起人身份（电脑后台来源带上原电脑账号）开事务；保存的角色不重放，现查现判。"""
    return service.repository.run(
        job["created_by"], job["organization_id"], operation, admin_id=job.get("admin_user_id") or None
    )


def _authorize(tx, job):
    """发起人此刻仍是有效成员（业务账号未停用）、仍有“AI 识别病虫害”、不是平台身份；
    电脑来源的后台身份仍可用；塘仍可见。"""
    try:
        # 与发起时同一口径：成员关系和业务账号都须为 ACTIVE（tx.membership() 不看业务账号停用）
        if not tx.one("SELECT farm.kb_recognition_member() AS value")["value"]:
            fail("SCOPE_FORBIDDEN", "发起人已不是有效成员", 403)
        tx.membership()
        if job["origin"] == "ADMIN_WEB":
            context = tx.one(
                "SELECT farm.pond_map_iam_context(%s,%s,%s) AS value",
                (tx.actor, job["admin_user_id"], tx.org),
            )["value"]
            if not context or context.get("platform_super_admin"):
                fail("SCOPE_FORBIDDEN", "后台身份已不可用", 403)
            tx.iam_stations = context.get("iam_stations")
        if getattr(tx, "platform_super_admin", False) or CREATE not in set(tx.permissions()):
            fail("SCOPE_FORBIDDEN", "发起人已没有识别权限", 403)
        if job.get("unit_id"):
            tx.resource("unit", job["unit_id"])
    except FarmError as error:
        if error.status not in (403, 404):
            raise
        raise FarmError(
            "KB_RECOGNITION_PERMISSION_CHANGED", "发起人的识别权限已变化，未调用识别", 403
        ) from None


def _input_invalid():
    fail("KB_RECOGNITION_INPUT_INVALID", "照片文件校验未通过", 422)


def _read_images(service, job) -> list[bytes]:
    """逐张核对私有目录里的原图（普通文件、≤20MB、sha256 与任务一致），只在内存里生成缩小副本。"""
    images = job.get("images") or []
    if not 1 <= len(images) <= 3:
        _input_invalid()
    scaled = []
    for image in images:
        try:
            path = service.private_storage_root / str(UUID(str(image["asset_id"])))
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_IMAGE_BYTES:
                _input_invalid()
            with path.open("rb") as handle:
                content = handle.read(MAX_IMAGE_BYTES + 1)
        except (OSError, ValueError, KeyError, TypeError):
            _input_invalid()
        if len(content) > MAX_IMAGE_BYTES or hashlib.sha256(content).hexdigest() != image["sha256"]:
            _input_invalid()
        try:
            scaled.append(downscale(content))
        except Exception:
            _input_invalid()
    return scaled


def _count(value):
    return value if type(value) is int and 0 <= value <= _INT_MAX else None


def _usage(usage) -> dict:
    """只传库能接受的整数（int4 范围内的非负数），其余记 NULL，免得坏数据让迁移反复失败。"""
    if usage is None:
        return {"input_tokens": None, "image_tokens": None, "output_tokens": None}
    return {
        "input_tokens": _count(getattr(usage, "input_tokens", None)),
        "image_tokens": _count(getattr(usage, "image_tokens", None)),
        "output_tokens": _count(getattr(usage, "output_tokens", None)),
    }


def _log_fallback(job, code):
    log.warning(
        "kb recognition job %s falls back (%s): %s -> %s",
        job["job_id"], code, job["primary_model"], job["fallback_model"],
    )


def run_once(service) -> bool:
    provider = getattr(service, "kb_recognition_provider", None)
    if provider is None:
        return False
    settings = getattr(service, "kb_recognition_settings", None) or provider.settings
    claimed_at = time.monotonic()
    job = service.repository.run(
        None,
        None,
        lambda tx: tx.one(
            "SELECT farm.kb_recognition_claim(%s) AS value", (settings.switchable_fallbacks(),)
        )["value"],
    )
    if job is None:
        return False
    can_fallback = job["attempt_no"] == 1 and settings.fallback_usable(job["fallback_model"])
    try:
        # 1 权限 → 2 照片 → 3 模型配置：权限已变时一次都不调
        _as_initiator(service, job, lambda tx: _authorize(tx, job))
        images = _read_images(service, job)
        model = job["model"]
        config_error = (
            "KB_RECOGNITION_MODEL_INVALID" if model not in MODELS
            else "KB_RECOGNITION_PRICE_MISSING" if model not in settings.prices
            else None
        )
        if config_error is not None:
            if can_fallback:
                _rpc(service, job, "FALLBACK_BEFORE_ATTEMPT", {"error_code": config_error})
                _log_fallback(job, config_error)
                return True
            fail(config_error, "识别模型配置不可用", 503)
        try:
            snap = kb.snapshot(job["species_key"])
        except (kb.UnknownSpecies, kb.KnowledgeUnavailable):
            fail("KB_RECOGNITION_KNOWLEDGE_UNAVAILABLE", "知识库资料不可用", 503)
        prompt = kb.build_prompt(snap)
        price = settings.prices[model]
        object_ids = [str(job["unit_id"])] if job.get("unit_id") else []
        # 标“已开始”之前先问 AI 会员；被拒就按“没有开始”结束，不调后备（收费服务连不上时放行）
        decision = meter.check("KB_RECOGNITION", tenant_id=str(job["organization_id"]), object_ids=object_ids)
        if not decision.allowed:
            return _denied(service, job, decision.reason)

        def started():
            if time.monotonic() - claimed_at > LEASE_SECONDS - MIN_LEASE_FOR_CALL:
                raise _LeaseTooShort

            def commit(tx):
                _authorize(tx, job)
                return tx.one(
                    "SELECT farm.kb_recognition_transition(%s,%s,'STARTED',%s) AS value",
                    (job["job_id"], job["lease_token"], Jsonb({
                        "provider": PROVIDER,
                        "prompt_version": kb.PROMPT_VERSION,
                        "knowledge_version": snap.version,
                        "input_price": float(price.input),
                        "output_price": float(price.output),
                    })),
                )["value"]

            _as_initiator(service, job, commit)

        # 计量：模型回了但结果不合格记 REJECTED；拿到回应后这段里抛异常也记 REJECTED
        with billing_call(
            "KB_RECOGNITION",
            tenant_id=str(job["organization_id"]),
            source_id=str(job["job_id"]),
            attempt=job["attempt_no"],
            object_ids=object_ids,
        ) as call:
            reply = provider.recognize(model=model, prompt=prompt, images=images, on_attempt_started=started)
            usage = _usage(reply.usage)
            try:
                result = kb.validate(reply.content, snap)
            except kb.InvalidResult:
                call.reject()
                code = "KB_RECOGNITION_RESULT_INVALID"
                if can_fallback:
                    _rpc(service, job, "FALLBACK",
                         {"error_code": code, "usage_outcome": "SUCCEEDED", "usage": usage})
                    _log_fallback(job, code)
                else:
                    _rpc(service, job, "INVALID_RESULT", {"error_code": code, "usage": usage})
                return True
            image_kind = result.get("image_kind")
            image_clear = result.get("image_clear")
            _rpc(service, job, "SUCCEEDED", {
                "result": result,
                "image_kind": image_kind if image_kind in kb.IMAGE_KINDS else None,
                "image_clear": image_clear if type(image_clear) is bool else None,
                "usage": usage,
            })
        return True
    except _LeaseTooShort:
        log.warning("kb recognition job %s not started: lease too short, left for reclaim", job["job_id"])
        return True
    except BillingDenied as denied:
        # 预查放行、调模型时才被拒：模型没调用，同样不换后备
        return _denied(service, job, denied.reason)
    except Exception as error:
        return _settle(service, job, error, can_fallback)


def _denied(service, job, reason) -> bool:
    """AI 会员被拒的收尾：不换后备、不调模型。

    库里错误码只收 KB_RECOGNITION_ 开头的（092），所以存 KB_RECOGNITION_AI_NOT_ENTITLED 这样的码。
    还没标“已开始”→ FAILED_BEFORE_ATTEMPT；已标（只有预查后又被拒才会）→ 库里只剩 UNKNOWN 一条路，
    用量记 FAILED（没有 token、不计费）。"""
    code = "KB_RECOGNITION_" + denial_code(reason)
    log.info("kb recognition job %s not run: %s", job["job_id"], code)
    try:
        current = _rpc(service, job, "READ")
    except psycopg.Error as read_error:
        if _LEASE_CONFLICT in str(read_error):
            log.warning("kb recognition job %s lease lost; left to the queue", job["job_id"])
            return True
        raise
    if current["state"] != "RUNNING":
        return True
    if current["attempt_started_at"] is None:
        _rpc(service, job, "FAILED_BEFORE_ATTEMPT", {"error_code": code})
    else:
        _rpc(service, job, "UNKNOWN", {"error_code": code, "usage_outcome": "FAILED", "usage": _usage(None)})
    return True


def _settle(service, job, error, can_fallback) -> bool:
    """失败收尾：以库里的“已开始”标记为准（不按异常类型猜），决定换后备 / 结果未知 / 发出前失败。"""
    try:
        current = _rpc(service, job, "READ")
    except psycopg.Error as read_error:
        if _LEASE_CONFLICT in str(read_error):
            # 租约已不归本进程（已被清扫或已换后备）：由持有者 / 清扫处理
            log.warning("kb recognition job %s lease lost; left to the queue", job["job_id"])
            return True
        raise
    if current["state"] != "RUNNING":
        return True
    began = current["attempt_started_at"] is not None or (
        isinstance(error, KbProviderError) and error.attempt_started
    )
    if began:
        if isinstance(error, KbProviderError):
            code, outcome, usage = error.code, error.usage_outcome, _usage(error.usage)
        else:
            code, outcome, usage = "KB_RECOGNITION_WORKER_FAILED", "UNKNOWN", _usage(None)
        body = {"error_code": code, "usage_outcome": outcome, "usage": usage}
        if can_fallback:
            _rpc(service, job, "FALLBACK", body)
            _log_fallback(job, code)
        else:
            _rpc(service, job, "UNKNOWN", body)
        return True
    code = getattr(error, "code", None) if isinstance(error, (KbProviderError, FarmError)) else None
    if not isinstance(code, str) or not code.startswith("KB_RECOGNITION_"):
        code = "KB_RECOGNITION_WORKER_FAILED"
        log.error("kb recognition job %s failed before attempt (%s)", job["job_id"], type(error).__name__)
    _rpc(service, job, "FAILED_BEFORE_ATTEMPT", {"error_code": code})
    return True
