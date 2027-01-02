"""AI 拍照识别：识别配置、建任务 / 重新识别、记录列表与详情、判断对错、识别照片授权。

库里（迁移 090）只核公司成员关系与查看口径；“只看”“只看大屏”也是成员，路由权限表对这些资源返回 None，
所以权限全在这里、在本次请求的事务内判断：
- 发起 / 重新识别 / 上传照片要 kb_recognition.create；平台超管一律 403 KB_RECOGNITION_PLATFORM_READONLY，
  且先于任何库调用；
- 配置 / 列表 / 详情 / 照片要 create 或 review 之一（或平台超管）；
- 列表 scope=all、判对错要 review（或平台超管）。
查看口径 p_view：平台超管 PLATFORM；有 review 的 COMPANY；只有 create 的 MINE。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field

from . import kb_recognition_knowledge as kb
from . import koi_manual
from . import models as m
from .ai_gate import AiGate
from .repository import FarmError, fail

CREATE = "kb_recognition.create"
REVIEW = "kb_recognition.review"
MAX_IMAGES = 3
NOTE_MAX = 200
ANSWER_NAME_MAX = 60
LIMIT_DEFAULT, LIMIT_MAX = 20, 50
STATES = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED_BEFORE_ATTEMPT", "UNKNOWN", "INVALID_RESULT")
STATE_LABELS = {
    "QUEUED": "排队中",
    "RUNNING": "识别中",
    "SUCCEEDED": "已完成",
    "FAILED_BEFORE_ATTEMPT": "识别失败",
    "UNKNOWN": "结果未知",
    "INVALID_RESULT": "识别失败",
}
FALLBACK_MESSAGE = "第一次识别没有成功，正在换用备用模型再识别一次"
CODE_MESSAGES = {
    "KB_RECOGNITION_PERMISSION_CHANGED": "发起人的识别权限已变化，未调用识别",
    "KB_RECOGNITION_INPUT_INVALID": "照片文件校验未通过，请重新上传后识别",
    # 识别进程被 AI 会员拒绝（库里错误码须 KB_RECOGNITION_ 开头）
    "KB_RECOGNITION_AI_NOT_ENTITLED": "还没开通 AI 会员",
    "KB_RECOGNITION_AI_EXPIRED": "AI 会员已到期",
    "KB_RECOGNITION_AI_QUOTA_EXHAUSTED": "本周 AI 额度已用完，周一 0 点重置",
}
# 只有 AI 会员被拒这三个码对外给 error_code，两端按代码判断（不认中文提示）；其他内部码一律回 null
PUBLIC_ERROR_CODES = frozenset({
    "KB_RECOGNITION_AI_NOT_ENTITLED", "KB_RECOGNITION_AI_EXPIRED", "KB_RECOGNITION_AI_QUOTA_EXHAUSTED",
})
STATE_MESSAGES = {
    "FAILED_BEFORE_ATTEMPT": "识别没有开始",
    "UNKNOWN": "识别结果未知",
    "INVALID_RESULT": "识别结果不合格",
}
# 只有当前这个人此刻能重新识别（caps.retry）时才在失败提示后面加这句，避免开关关着或没权限时提示与按钮不一致
RETRY_HINT = "，可以重新识别"
# 库函数 HUAI_REASON:<码> → 接口错误
DB_ERRORS = {
    "KB_RECOGNITION_PLATFORM_READONLY": ("平台管理员只能查看和判断识别结果，不能发起识别", 403),
    "KB_RECOGNITION_UNIT_NOT_FOUND": ("塘口或地块不存在，或当前不可见", 404),
    "RESOURCE_NOT_FOUND": ("识别记录不存在或当前不可见", 404),
    "KB_RECOGNITION_NOT_REVIEWABLE": ("只有识别完成的记录可以判断对错", 409),
    "COMMAND_PAYLOAD_CONFLICT": ("相同请求编号的内容不同", 409),
    "KB_RECOGNITION_SPECIES_INVALID": ("不支持这个品种", 422),
    "KB_RECOGNITION_ASSET_INVALID": ("照片无效：须是本人上传并校验过的识别照片，1～3 张且不重复", 422),
    "KB_RECOGNITION_NOTE_TOO_LONG": ("备注最多 200 字", 422),
    "KB_RECOGNITION_ANSWER_INVALID": ("判断的答案不符合要求", 422),
    "SCOPE_FORBIDDEN": ("当前账号没有这项操作权限，请联系公司超级管理员", 403),
}


class JobCreate(m.Input):
    client_job_id: UUID
    species_key: str
    # 张数（1～3）、重复在服务里按约定报 KB_RECOGNITION_ASSET_INVALID；这里只挡明显超量的请求
    asset_ids: list[UUID] = Field(max_length=20)
    unit_id: UUID | None = None
    # 长度在服务里查（超 200 → KB_RECOGNITION_NOTE_TOO_LONG），不靠这里报 VALIDATION_FAILED
    note: str = ""


class JobRetry(m.Input):
    client_job_id: UUID


class Answer(m.Input):
    type: Literal["ENTRY", "NOT_IN_LIBRARY", "UNCLEAR"]
    species_key: str | None = None
    entry_id: str | None = None
    name: str | None = None


class ReviewCreate(m.Input):
    client_command_id: UUID
    verdict: Literal["CORRECT", "WRONG"]
    answer: Answer | None = None


# ── 权限与口径 ──────────────────────────────────────────────────────────────────


def _platform(tx) -> bool:
    # 保险查看替身即使由平台超管发起也不算平台口径（保险方一律看不到识别）
    return getattr(tx, "platform_super_admin", False) is True and getattr(tx, "insurer_units", None) is None


def _perms(tx) -> frozenset[str]:
    if getattr(tx, "insurer_units", None) is not None:
        return frozenset()
    tx.membership()
    return frozenset(tx.permissions())


def caps(tx) -> dict:
    platform, perms = _platform(tx), _perms(tx)
    return {"create": CREATE in perms and not platform, "review": REVIEW in perms or platform}


def _view(tx, *, company_wide=False) -> tuple[str, frozenset[str]]:
    """company_wide：列表 scope=all 与判对错，只有 review（或平台超管）可以。"""
    perms = _perms(tx)
    if _platform(tx):
        return "PLATFORM", perms
    if REVIEW in perms:
        return "COMPANY", perms
    if CREATE in perms and not company_wide:
        return "MINE", perms
    fail("SCOPE_FORBIDDEN", "当前账号没有查看识别记录的权限，请联系公司超级管理员", 403)


def _require_create(tx, service):
    if _platform(tx):
        fail("KB_RECOGNITION_PLATFORM_READONLY", DB_ERRORS["KB_RECOGNITION_PLATFORM_READONLY"][0], 403)
    perms = _perms(tx)
    if CREATE not in perms:
        fail("SCOPE_FORBIDDEN", "当前账号没有 AI 识别病虫害的权限，请联系公司超级管理员", 403)
    settings = getattr(service, "kb_recognition_settings", None)
    if settings is None:
        error = FarmError("KB_RECOGNITION_DISABLED", "AI 识别暂未开放", 503)
        error.retryable = True
        raise error
    return settings, perms


def _call(tx, sql, params):
    """调用 090 的定义者函数，把 HUAI_REASON 换成接口错误；其他数据库错误（含串行化冲突）原样抛出。"""
    try:
        return tx.one(sql, params)["v"]
    except psycopg.Error as error:
        diag = getattr(error, "diag", None)
        primary = (getattr(diag, "message_primary", None) or str(error)).strip()
        code = primary.removeprefix("HUAI_REASON:").split(":", 1)[0].strip()
        if primary.startswith("HUAI_REASON:") and code in DB_ERRORS:
            message, status = DB_ERRORS[code]
            fail(code, message, status)
        raise


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ── Job 输出 ───────────────────────────────────────────────────────────────────


class _Knowledge:
    """一次请求内的知识库查询缓存（列表里多条记录共用）。"""

    def __init__(self):
        self._names = None
        self._entries: dict[tuple[str, str], bool] = {}

    def species_name(self, key):
        if self._names is None:
            try:
                # 记录上的品种名与当前公司类型无关：全部品种（含锦鲤）的名称表
                self._names = kb.species_names()
            except Exception:
                self._names = {}
        return self._names.get(key, kb.KOI_NAME if key == kb.KOI else key)

    def available(self, species_key, entry_id):
        key = (species_key, entry_id)
        if key not in self._entries:
            self._entries[key] = kb.find_entry(species_key, entry_id) is not None
        return self._entries[key]


def _seconds(value):
    """库给的 UTC 微秒时间 → 约定 §4 的秒级 "YYYY-MM-DDTHH:MM:SSZ"。"""
    if not value:
        return None
    return str(value)[:19] + "Z"


def _message(row, can_retry: bool = False) -> str:
    state = row.get("state")
    if state in {"QUEUED", "RUNNING"}:
        return FALLBACK_MESSAGE if row.get("attempt_no") == 2 else ""
    if state == "SUCCEEDED":
        return ""
    coded = CODE_MESSAGES.get(row.get("error_code") or "")
    if coded:
        return coded
    base = STATE_MESSAGES.get(state, "")
    return base + RETRY_HINT if base and can_retry else base


def _result(row, knowledge, include_reasons, koi):
    stored = row.get("result")
    if row.get("state") != "SUCCEEDED" or not stored:
        return None
    candidates = []
    for item in stored.get("candidates") or []:
        # 锦鲤候选只有锦鲤公司能点进详情（公司改成水产后留下的旧记录不给详情和缩略图）
        available = (koi or item.get("species_key") != kb.KOI) and knowledge.available(
            item.get("species_key"), item.get("entry_id"))
        candidate = {
            "species_key": item.get("species_key"),
            "entry_id": item.get("entry_id"),
            "name": item.get("name"),
            "latin": item.get("latin"),
            "likelihood": item.get("likelihood"),
            "likelihood_label": kb.LIKELIHOOD_LABELS.get(item.get("likelihood"), ""),
        }
        if include_reasons:
            candidate["reason"] = item.get("reason")
        candidate["thumb"] = item.get("thumb") if available else None
        candidate["detail_available"] = available
        candidates.append(candidate)
    return {
        "outcome": stored.get("outcome"),
        "image_kind": stored.get("image_kind"),
        "candidates": candidates,
        "no_match_reason": stored.get("no_match_reason"),
        # 黄框只在详情给，按存库的原始候选算；列表恒为 null
        "report_notice": kb.report_notice(stored.get("candidates") or []) if include_reasons else None,
    }


def species_allowed(species_key: str, koi: bool) -> bool:
    """当前公司能不能用这个品种发起 / 重新识别：锦鲤公司只能用锦鲤（12-07），其他公司不能用锦鲤。"""
    return species_key == kb.KOI if koi else species_key != kb.KOI


def job_view(row: dict, *, actor, view: str, perms: frozenset[str], enabled: bool, include_reasons: bool,
             knowledge: _Knowledge | None = None, koi: bool = False) -> dict:
    """koi：当前公司是否锦鲤公司；品种不在本公司清单里的记录不能重新识别（锦鲤公司的旧鱼类记录、
    非锦鲤公司的锦鲤记录），锦鲤记录在非锦鲤公司候选不给详情。"""
    knowledge = knowledge or _Knowledge()
    platform = view == "PLATFORM"
    state = row["state"]
    review = row.get("review")
    can_retry = bool(enabled and CREATE in perms and not platform and species_allowed(row["species_key"], koi))
    output = {
        "job_id": row["job_id"],
        "species_key": row["species_key"],
        "species_name": knowledge.species_name(row["species_key"]),
        "unit_id": row.get("unit_id"),
        "unit_name": row.get("unit_name"),
        "note": row.get("note") or "",
        "origin": row["origin"],
        "state": state,
        "state_label": STATE_LABELS.get(state, ""),
        "message": _message(row, can_retry),
        "error_code": row.get("error_code") if row.get("error_code") in PUBLIC_ERROR_CODES else None,
        "created_at": _seconds(row.get("created_at")),
        "finished_at": _seconds(row.get("finished_at")),
        "created_by": {"name": row.get("creator_name"), "is_me": str(row.get("created_by")) == str(actor)},
        "retry_of": row.get("retry_of"),
        "images": [
            {"index": i["index"], "asset_id": i["asset_id"], "width": i["width"], "height": i["height"]}
            for i in row.get("images") or []
        ],
        "result": _result(row, knowledge, include_reasons, koi),
        "review": None if not review else {
            "verdict": review.get("verdict"),
            "answer": review.get("answer"),
            "reviewer_origin": review.get("reviewer_origin"),
            "reviewer_name": review.get("reviewer_name"),
            "reviewed_at": _seconds(review.get("reviewed_at")),
        },
        "caps": {
            "retry": can_retry,
            "review": bool((REVIEW in perms or platform) and state == "SUCCEEDED"),
        },
    }
    if platform:
        # 平台口径多一个 model（最后一次尝试的模型）；主 / 后备 / 第几次一律不对外
        output["model"] = row.get("model")
    return output


def _get(tx, view, job_id):
    return _call(tx, "SELECT farm.kb_recognition_get(%s,%s) AS v", (view, job_id))


def _show(tx, service, view, perms, job_id):
    row = _get(tx, view, job_id)
    if not row:
        fail("RESOURCE_NOT_FOUND", DB_ERRORS["RESOURCE_NOT_FOUND"][0], 404)
    return job_view(
        row, actor=tx.actor, view=view, perms=perms, enabled=_enabled(service), include_reasons=True,
        koi=koi_manual.is_koi(tx),
    )


def _enabled(service) -> bool:
    return getattr(service, "kb_recognition_settings", None) is not None


# ── 接口 ───────────────────────────────────────────────────────────────────────


def config(tx, service) -> dict:
    allowed = caps(tx)
    if not allowed["create"] and not allowed["review"]:
        fail("SCOPE_FORBIDDEN", "当前账号没有 AI 识别病虫害的权限，请联系公司超级管理员", 403)
    return {
        "enabled": _enabled(service),
        "max_images": MAX_IMAGES,
        # 锦鲤公司只有锦鲤一项；其他公司与原来相同（原 6 个品种）
        "species": kb.species_options(koi=koi_manual.is_koi(tx)),
        "disclaimer": kb.DISCLAIMER,
        "caps": allowed,
    }


def _image_sizes(tx, asset_ids, service) -> list[dict]:
    """先在库里核“本公司、本人上传、已校验的识别照片”，再读文件头取宽高（不解码像素）。"""
    from PIL import Image

    asset_invalid = DB_ERRORS["KB_RECOGNITION_ASSET_INVALID"][0]
    if not 1 <= len(asset_ids) <= MAX_IMAGES or len(set(asset_ids)) != len(asset_ids):
        fail("KB_RECOGNITION_ASSET_INVALID", asset_invalid, 422)
    ids = [str(value) for value in asset_ids]
    found = tx.one(
        """SELECT count(*) AS n FROM farm.media_assets WHERE organization_id=%s AND asset_id=ANY(%s::uuid[])
        AND uploaded_by=%s AND upload_purpose='KB_RECOGNITION' AND upload_state='VERIFIED'""",
        (tx.org, ids, tx.actor),
    )
    if not found or found["n"] != len(ids):
        fail("KB_RECOGNITION_ASSET_INVALID", asset_invalid, 422)
    images = []
    for asset_id in ids:
        try:
            with Image.open(service.private_storage_root / asset_id) as image:
                width, height = image.width, image.height
        except Exception:
            fail("KB_RECOGNITION_ASSET_INVALID", asset_invalid, 422)
        images.append({"asset_id": asset_id, "width": width, "height": height})
    return images


def _ai_gate(service) -> AiGate:
    return getattr(service, "ai_gate", None) or AiGate(None)


def _unit_type(tx, unit_id):
    """只为 AI 会员提示语分“塘 / 地块”；库函数已核过可见性，这里只取类型。"""
    if not unit_id:
        return None
    row = tx.one(
        "SELECT unit_type FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    return row["unit_type"] if row else None


def create_job(tx, body: JobCreate, service) -> tuple[dict, bool]:
    settings, perms = _require_create(tx, service)
    note = body.note or ""
    if len(note) > NOTE_MAX:
        fail("KB_RECOGNITION_NOTE_TOO_LONG", DB_ERRORS["KB_RECOGNITION_NOTE_TOO_LONG"][0], 422)
    if body.species_key not in kb.SPECIES_KEYS:
        fail("KB_RECOGNITION_SPECIES_INVALID", DB_ERRORS["KB_RECOGNITION_SPECIES_INVALID"][0], 422)
    # 绕过界面硬发清单外品种（非锦鲤公司发锦鲤 / 锦鲤公司发其他品种）：在调库之前拒绝
    # （非锦鲤公司发锦鲤，库函数 093 也会再查一次）
    if not species_allowed(body.species_key, koi_manual.is_koi(tx)):
        fail("KB_RECOGNITION_SPECIES_INVALID", DB_ERRORS["KB_RECOGNITION_SPECIES_INVALID"][0], 422)
    unit = None
    if body.unit_id is not None:
        try:
            unit = tx.resource("unit", body.unit_id)
        except FarmError as error:
            # 塘不存在或看不到一律 404（小程序把公司接口的 403 当成授权失效）
            if error.status in {403, 404}:
                fail("KB_RECOGNITION_UNIT_NOT_FOUND", DB_ERRORS["KB_RECOGNITION_UNIT_NOT_FOUND"][0], 404)
            raise
    images = _image_sizes(tx, body.asset_ids, service)
    request_hash = _hash({
        "species_key": body.species_key,
        "asset_ids": [str(value) for value in body.asset_ids],
        "unit_id": str(body.unit_id) if body.unit_id else None,
        "note": note,
    })
    created = _call(
        tx,
        "SELECT farm.kb_recognition_create(%s,%s,%s,%s,%s,%s,%s,%s) AS v",
        (body.client_job_id, body.species_key, body.unit_id, note, settings.model,
         settings.fallback_model or "", Jsonb(images), request_hash),
    )
    # 同号重发直接回原记录；新建的才问 AI 会员。被拒抛 402，整个事务回滚，新行不落库
    if not created["replayed"]:
        _ai_gate(service).require(
            "KB_RECOGNITION", str(tx.org), [str(body.unit_id)] if body.unit_id else [],
            unit_type=(unit or {}).get("unit_type"),
        )
    view = "COMPANY" if REVIEW in perms else "MINE"
    return _show(tx, service, view, perms, created["job_id"]), bool(created["replayed"])


def retry_job(tx, job_id, body: JobRetry, service) -> tuple[dict, bool]:
    settings, perms = _require_create(tx, service)
    view = "COMPANY" if REVIEW in perms else "MINE"
    # 原记录品种不在本公司清单里（锦鲤公司的旧鱼类记录等）不能重新识别；看不到的记录交给库函数报 404
    original = _get(tx, view, job_id)
    if original and not species_allowed(original["species_key"], koi_manual.is_koi(tx)):
        fail("KB_RECOGNITION_SPECIES_INVALID", DB_ERRORS["KB_RECOGNITION_SPECIES_INVALID"][0], 422)
    # 含原记录编号：库里重新识别的重放只比摘要，不比 retry_of；也与新建的摘要区分开
    request_hash = _hash({"retry_of": str(job_id)})
    created = _call(
        tx,
        "SELECT farm.kb_recognition_retry(%s,%s,%s,%s,%s,%s) AS v",
        (view, job_id, body.client_job_id, settings.model, settings.fallback_model or "", request_hash),
    )
    # 同号重发直接回原记录；新建的才问 AI 会员（沿用原记录的塘）。被拒抛 402，整个事务回滚
    if not created["replayed"]:
        unit_id = (original or {}).get("unit_id")
        _ai_gate(service).require(
            "KB_RECOGNITION", str(tx.org), [str(unit_id)] if unit_id else [],
            unit_type=_unit_type(tx, unit_id),
        )
    return _show(tx, service, view, perms, created["job_id"]), bool(created["replayed"])


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        fail("VALIDATION_FAILED", "编号格式不正确", 422)


def _date(value):
    try:
        if len(value) != 10:
            raise ValueError(value)
        parsed = date.fromisoformat(value)
        # 库里按“to + 1 天”取上界，最后一天会溢出
        if parsed >= date.max:
            raise ValueError(value)
        return parsed.isoformat()
    except (ValueError, TypeError):
        fail("VALIDATION_FAILED", "日期格式应为 YYYY-MM-DD", 422)


def _encode_cursor(row) -> str:
    # 用库给的微秒级 created_at，不能用 job_view 里截到秒的值（同一秒内的记录会被跳过）
    raw = json.dumps({"created_at": row["created_at"], "job_id": str(row["job_id"])}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(value) -> dict:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or set(parsed) != {"created_at", "job_id"}:
            raise ValueError("cursor")
        created_at = datetime.fromisoformat(parsed["created_at"])
        if created_at.tzinfo is None:
            raise ValueError("cursor")
        return {"created_at": created_at.isoformat(), "job_id": str(UUID(parsed["job_id"]))}
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        fail("VALIDATION_FAILED", "翻页游标无效，请从第一页重新加载", 422)


def list_jobs(tx, params: Mapping[str, str], service) -> dict:
    scope = params.get("scope") or "mine"
    if scope not in {"mine", "all"}:
        fail("VALIDATION_FAILED", "scope 只能是 mine 或 all", 422)
    view, perms = _view(tx, company_wide=scope == "all")
    filters = {}
    if params.get("species_key"):
        if params["species_key"] not in kb.SPECIES_KEYS:
            fail("VALIDATION_FAILED", "不支持这个品种", 422)
        filters["species_key"] = params["species_key"]
    if params.get("state"):
        if params["state"] not in STATES:
            fail("VALIDATION_FAILED", "状态不正确", 422)
        filters["state"] = params["state"]
    if params.get("reviewed"):
        if params["reviewed"] not in {"yes", "no"}:
            fail("VALIDATION_FAILED", "reviewed 只能是 yes 或 no", 422)
        filters["reviewed"] = params["reviewed"]
    if params.get("unit_id"):
        filters["unit_id"] = _uuid(params["unit_id"])
    for key in ("from", "to"):
        if params.get(key):
            filters[key] = _date(params[key])
    limit = LIMIT_DEFAULT
    if params.get("limit"):
        try:
            limit = int(params["limit"])
        except ValueError:
            fail("VALIDATION_FAILED", "limit 应为 1～50 的整数", 422)
        if limit < 1:
            fail("VALIDATION_FAILED", "limit 应为 1～50 的整数", 422)
        limit = min(limit, LIMIT_MAX)
    after = _decode_cursor(params["cursor"]) if params.get("cursor") else None
    rows = _call(
        tx,
        "SELECT farm.kb_recognition_list(%s,%s,%s,%s,%s) AS v",
        (view, scope == "mine", Jsonb(filters), Jsonb(after) if after else None, limit + 1),
    ) or []
    next_cursor = _encode_cursor(rows[limit - 1]) if len(rows) > limit else None
    knowledge = _Knowledge()
    enabled = _enabled(service)
    koi = koi_manual.is_koi(tx)  # 整页只查一次
    return {
        "items": [
            job_view(row, actor=tx.actor, view=view, perms=perms, enabled=enabled, include_reasons=False,
                     knowledge=knowledge, koi=koi)
            for row in rows[:limit]
        ],
        "next_cursor": next_cursor,
    }


def get_job(tx, job_id, service) -> dict:
    view, perms = _view(tx)
    return _show(tx, service, view, perms, job_id)


def _invalid_answer():
    fail("KB_RECOGNITION_ANSWER_INVALID", DB_ERRORS["KB_RECOGNITION_ANSWER_INVALID"][0], 422)


def _entry_answer(candidate) -> dict:
    return {"type": "ENTRY", "species_key": candidate["species_key"], "entry_id": candidate["entry_id"],
            "name": candidate["name"]}


def resolve_answer(row, verdict, answer: Answer | None, *, koi: bool = False) -> dict:
    """把判断请求换成存库的答案（约定 §3.6）；不合格一律 KB_RECOGNITION_ANSWER_INVALID。

    koi：当前公司是否锦鲤公司；“说错了”选条目时，锦鲤公司只能选锦鲤条目（12-07），非锦鲤公司不能选锦鲤条目。
    “说对了”确认的是记录自己的候选，不受公司类型限制。
    """
    stored = row.get("result") or {}
    outcome = stored.get("outcome")
    candidates = stored.get("candidates") or []
    if verdict == "CORRECT":
        if outcome == "CANDIDATES":
            if answer is None:
                if not candidates:
                    _invalid_answer()
                return _entry_answer(candidates[0])
            if answer.type != "ENTRY":
                _invalid_answer()
            wanted = (answer.species_key, answer.entry_id)
            for candidate in candidates:
                if (candidate.get("species_key"), candidate.get("entry_id")) == wanted:
                    return _entry_answer(candidate)
            _invalid_answer()
        if answer is not None:
            _invalid_answer()
        if outcome == "NO_MATCH":
            return {"type": "NOT_IN_LIBRARY", "name": None}
        if outcome == "UNCLEAR":
            return {"type": "UNCLEAR"}
        _invalid_answer()
    if answer is None:
        _invalid_answer()
    if answer.type == "ENTRY":
        # 知识库任一品种的条目，不限于发起时选的品种；名称取当前知识库快照
        if not answer.species_key or not answer.entry_id:
            _invalid_answer()
        if not species_allowed(answer.species_key, koi):
            _invalid_answer()
        entry = kb.find_entry(answer.species_key, answer.entry_id)
        if entry is None:
            _invalid_answer()
        return {"type": "ENTRY", "species_key": answer.species_key, "entry_id": entry.entry_id,
                "name": entry.name}
    if answer.type == "NOT_IN_LIBRARY":
        name = (answer.name or "").strip()
        if not 1 <= len(name) <= ANSWER_NAME_MAX:
            _invalid_answer()
        return {"type": "NOT_IN_LIBRARY", "name": name}
    return {"type": "UNCLEAR"}


def add_review(tx, job_id, body: ReviewCreate, service) -> dict:
    view, perms = _view(tx, company_wide=True)
    row = _get(tx, view, job_id)
    if not row:
        fail("RESOURCE_NOT_FOUND", DB_ERRORS["RESOURCE_NOT_FOUND"][0], 404)
    if row["state"] != "SUCCEEDED":
        fail("KB_RECOGNITION_NOT_REVIEWABLE", DB_ERRORS["KB_RECOGNITION_NOT_REVIEWABLE"][0], 409)
    answer = resolve_answer(row, body.verdict, body.answer, koi=koi_manual.is_koi(tx))
    request_hash = _hash({
        "verdict": body.verdict,
        "answer": body.answer.model_dump() if body.answer is not None else None,
    })
    _call(
        tx,
        "SELECT farm.kb_recognition_add_review(%s,%s,%s,%s,%s,%s) AS v",
        (view, job_id, body.client_command_id, body.verdict, Jsonb(answer), request_hash),
    )
    return _show(tx, service, view, perms, job_id)


def authorize_asset(tx, row) -> dict:
    """识别照片：能看引用它的识别记录的人就能看；建任务前，本人（有 create）可预览自己刚传的照片。"""
    platform, perms = _platform(tx), _perms(tx)
    if not platform and not perms & {CREATE, REVIEW}:
        fail("SCOPE_FORBIDDEN", "当前账号没有查看识别照片的权限", 403)
    view = "PLATFORM" if platform else ("COMPANY" if REVIEW in perms else "MINE")
    visible = tx.one("SELECT farm.kb_recognition_asset_visible(%s,%s) AS v", (view, row["asset_id"]))
    if visible and visible["v"]:
        return row
    if not platform and CREATE in perms and str(row["uploaded_by"]) == str(tx.actor):
        return row
    # 有识别权限码但看不到这条记录：404（约定 403 只用于缺权限码与平台只读；小程序遇 403 会锁住公司会话）
    fail("RESOURCE_NOT_FOUND", "识别照片不存在或当前不可见", 404)
