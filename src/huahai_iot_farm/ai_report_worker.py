"""承保基地 AI 分析报告的生成任务：按保险期排期、领任务、取数、AI 小结、出两份 PDF、登记文件并发布版本。

任务状态全部在库里（095 的 farm.ai_report_* 函数）：租约、模型是否已调用、版本号、失败重试都持久化，
进程随时中断，重领后不会重复调模型，也不会把半成品发布出去。
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from huahai_billing.meter import billing_call

from . import ai_report_facts, ai_report_llm, ai_report_pdf
from .ai_report_periods import LOCAL, due_months
from .repository import FarmError, digest, serializable

ENGINE_VERSION = "ai-report-engine-v3"
MAX_ATTEMPTS = 3
RETRY_SECONDS = 30
PURPOSES = {"INSURER": "AI_REPORT_INSURER", "COMPANY": "AI_REPORT_COMPANY"}
_REASON = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")

# 写进 ai_report_jobs.error 的说明：给后台看，不带异常原文
_MESSAGES = {
    "RETRY": "AI 分析报告生成暂未完成，将自动重试",
    "RESOURCE_NOT_FOUND": "授权、保险期或塘口已变化，本期报告不再生成",
    "VALIDATION_FAILED": "报告范围或文件与授权此刻不符，未发布",
    "OTHER": "AI 分析报告生成失败，请检查服务端诊断",
}

_log = logging.getLogger(__name__)


class _LeaseLost(FarmError):
    def __init__(self):
        super().__init__("REPORT_LEASE_CONFLICT", "报告任务租约已变化，旧执行者已停止", 409)


def _run(service, actor_id, organization_id, callback, *, read_only=False):
    options = {"read_only": True} if read_only else {}
    return service.repository.run(actor_id, organization_id, callback, **options)


def _value(tx, sql, params=()):
    return tx.one(sql, params)["value"]


def reason_code(error) -> str | None:
    """取出错误代码：FarmError 用 code；库函数 RAISE 的 HUAI_REASON:XXX 取 XXX。"""
    if isinstance(error, FarmError):
        return error.code
    if isinstance(error, psycopg.Error):
        diag = getattr(error, "diag", None)
        text = (getattr(diag, "message_primary", None) if diag is not None else None) or str(error)
        match = _REASON.search(text)
        return match.group(1) if match else None
    return None


_reason = reason_code


def _retryable(error) -> bool:
    return isinstance(error, (OSError, psycopg.OperationalError, psycopg.InterfaceError)) or (
        isinstance(error, FarmError) and error.status >= 500
    )


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _discard(paths):
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            _log.error("AI 分析报告临时文件删除失败，请人工清理：%s", path.name)


# ---------- 排期 ----------


def schedule(service, actor_id, organization_id, *, now=None) -> int:
    """给当前公司每条可出报告的授权、每个基地，把已到期的各月建成报告和定时任务；返回新建了几份。

    每一期各用一个事务：某条授权或某一期被库拒绝（期次超过 99、保险期起始太早等），只记日志跳过，
    不连累其他期。
    """
    at = now or datetime.now(LOCAL)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("排期时间必须带时区")
    grants = _run(
        service, actor_id, organization_id, lambda tx: _value(tx, "SELECT farm.ai_report_grants() AS value")
    )
    created = 0
    for grant in grants or []:
        try:
            periods = due_months(
                date.fromisoformat(grant["insured_from"]), date.fromisoformat(grant["insured_until"]), at
            )
        except (KeyError, TypeError, ValueError):
            _log.warning("AI 分析报告排期跳过一条授权（保险期无效）：%s", grant.get("grant_id"))
            continue
        for station_id in grant.get("station_ids") or []:
            for period in periods:
                params = (grant["grant_id"], station_id, period.kind, period.index, period.start, period.end)
                try:
                    # 已存在、未到期、不可出时库函数返回 NULL；同一期反复排也只建一次
                    report_id = _run(
                        service,
                        actor_id,
                        organization_id,
                        lambda tx, params=params: _value(
                            tx, "SELECT farm.ai_report_enqueue(%s,%s,%s,%s,%s,%s) AS value", params
                        ),
                    )
                except Exception as error:
                    _log.warning(
                        "AI 分析报告排期跳过一期：授权 %s 基地 %s 第 %s 期（%s）",
                        grant["grant_id"], station_id, period.index, _reason(error) or type(error).__name__,
                    )
                    continue
                created += report_id is not None
    return created


# ---------- 取数 ----------


def _heartbeat(service, actor_id, organization_id, job):
    """续租：每次单独开一个可写连接和事务提交，取数的只读事务（服务器端游标）一直开着不受影响。"""

    def beat():
        renewed = _run(
            service,
            actor_id,
            organization_id,
            lambda tx: _value(
                tx, "SELECT farm.ai_report_renew(%s,%s) AS value", (job["job_id"], job["lease_token"])
            ),
        )
        if renewed is not True:
            raise _LeaseLost()

    return beat


def _extract(service, actor_id, organization_id, job, heartbeat):
    def read(tx):
        # 版本里的 unit_ids 必须和快照里的塘口出自同一次读取：用 extract 自己读到的 context，不另读一次
        seen = {}
        payload = ai_report_facts.extract(tx, job, heartbeat=heartbeat, on_context=lambda value: seen.update(
            context=value))
        return {"payload": payload, "context": seen.get("context")}

    return _run(service, actor_id, organization_id, read, read_only=True)


# ---------- AI ----------


def _ai_failed(facts):
    """调用失败或结果不明：不再调模型，按 priority 兜底（系统生成）。"""
    return ai_report_llm.without_model(facts, "FAILED")


def _save_llm(service, actor_id, organization_id, job, input_sha256, result):
    _run(
        service,
        actor_id,
        organization_id,
        lambda tx: tx.one(
            "SELECT farm.ai_report_save_llm(%s,%s,%s,%s) AS value",
            (job["job_id"], job["lease_token"], input_sha256, None if result is None else Jsonb(result)),
        ),
    )


def _interpret(service, actor_id, organization_id, job, facts, unit_ids: list[str]):
    """返回快照里的 ai 块。模型最多调一次：先记“已尝试”再调，结果不明的不再调。"""
    provider = getattr(service, "ai_report_provider", None)
    if provider is None:
        # AI 未开启：不记、不调，ai.state = OFF，按 priority 兜底（系统生成）
        return ai_report_llm.interpret(facts, None)
    try:
        candidates = ai_report_llm.conclusions(facts)
    except Exception as error:
        # 候选句出错：按 AI 失败处理，报告照常生成（两处都没有条目，PDF 如实写一句），不调模型
        _log.warning("AI 分析候选句生成出错：%s", type(error).__name__)
        return _ai_failed(facts)
    if not candidates:
        # 没有候选句：interpret 不发请求，直接 REJECTED
        return ai_report_llm.interpret(facts, provider)
    # 摘要随提示词版本和候选句（id、类别、严重、原文）变：任何一处变了都重新调用
    sent = ai_report_llm.model_input(candidates)
    input_sha256 = digest({"prompt_version": ai_report_llm.PROMPT_VERSION, **sent})
    cached = job.get("llm_result")
    if cached is not None and job.get("llm_input_sha256") == input_sha256:
        return cached if isinstance(cached, dict) and cached.get("state") else _ai_failed(facts)
    if job.get("llm_attempted_at") is not None and cached is None:
        # 上次已发出请求但结果没记下（进程中断等）：不重复调用
        return _ai_failed(facts)
    _save_llm(service, actor_id, organization_id, job, input_sha256, None)
    # 计量：平台出钱的 AI 分析报告；模型回了但没挑出可用结论（state 不是 READY）记 REJECTED
    with billing_call(
        "AI_REPORT_INSURER",
        tenant_id=str(organization_id),
        source_id=str(job["job_id"]),
        attempt=job.get("attempts") or 1,
        object_ids=unit_ids,
    ) as call:
        result = ai_report_llm.interpret(facts, provider)
        if result.get("state") != "READY":
            call.reject()
    _save_llm(service, actor_id, organization_id, job, input_sha256, result)
    return result


# ---------- 发布 ----------


def content_sha256(payload, parties) -> str:
    """版本去重用的内容摘要；含出了哪几份，后来开通公司版时同样数据也会出新版（带公司版）。"""
    return digest(
        {
            "payload": payload,
            "engine": ENGINE_VERSION,
            "template": ai_report_pdf.TEMPLATE_VERSION,
            "parties": sorted(parties),
        }
    )


def _finish(tx, job, files, document):
    asset_ids = []
    for variant, item in files.items():
        tx.insert(
            "media_assets",
            {
                "asset_id": item["asset_id"],
                "organization_id": tx.org,
                "uploaded_by": tx.actor,
                "client_asset_id": uuid4(),
                "object_key": str(item["asset_id"]),
                "sha256": item["sha256"],
                "content_type": "application/pdf",
                "byte_size": item["byte_size"],
                "upload_state": "VERIFIED",
                "upload_purpose": PURPOSES[variant],
            },
        )
        asset_ids.append(item["asset_id"])
    version = _value(
        tx,
        "SELECT farm.ai_report_finish(%s,%s,%s) AS value",
        (job["job_id"], job["lease_token"], Jsonb(serializable(document))),
    )
    if version != job["next_version"]:
        # 内容没变，沿用旧版：运行账号不能删 media_assets，这两行改成 FAILED，不再指向任何可下载文件
        tx.execute(
            """UPDATE farm.media_assets SET upload_state='FAILED'
            WHERE organization_id=%s AND asset_id=ANY(%s::uuid[])""",
            (tx.org, asset_ids),
        )
    return version


def _render(service, job, context, payload, parties, written):
    root = Path(service.private_storage_root)
    generated_at = datetime.now(LOCAL)
    files = {}
    for variant in parties:
        asset_id = uuid4()
        path = root / str(asset_id)
        written.append(path)
        ai_report_pdf.render(
            payload,
            path,
            variant=variant,
            party=context["insurer_name"] if variant == "INSURER" else context["company_name"],
            report_no=job["insurer_no"] if variant == "INSURER" else job["company_no"],
            version=job["next_version"],
            generated_at=generated_at,
            regenerated=job["next_version"] > 1,
            photo_root=root,
        )
        path.chmod(0o600)
        files[variant] = {
            "asset_id": asset_id, "sha256": _file_sha256(path), "byte_size": path.stat().st_size,
        }
    return files


def _definite_rejection(error) -> bool:
    """库明确拒绝（HUAI_REASON:…）或 4xx：事务一定没提交。"""
    if isinstance(error, FarmError):
        return error.status < 500
    return isinstance(error, psycopg.Error) and reason_code(error) is not None


def _fail(service, actor_id, organization_id, job, error):
    code = _reason(error)
    retry = (
        RETRY_SECONDS * int(job["attempts"])
        if _retryable(error) and int(job["attempts"]) < MAX_ATTEMPTS
        else None
    )
    message = _MESSAGES["RETRY"] if retry is not None else _MESSAGES.get(code or "", _MESSAGES["OTHER"])
    try:
        _run(
            service,
            actor_id,
            organization_id,
            lambda tx: tx.one(
                "SELECT farm.ai_report_fail(%s,%s,%s,%s) AS value",
                (job["job_id"], job["lease_token"], message, retry),
            ),
        )
    except Exception as failure:
        if _reason(failure) == "REPORT_LEASE_CONFLICT":
            return  # 租约已归别人（或已过期被重领），失败由新的执行者负责
        _log.error("AI 分析报告任务失败状态未能写入：%s", job["job_id"])


def run_once(service, actor_id, organization_id, *, raise_errors=False) -> bool:
    """领一条任务做完；没有任务返回 False，领到了（不论成败）返回 True。"""
    job = _run(
        service, actor_id, organization_id, lambda tx: _value(tx, "SELECT farm.ai_report_claim() AS value")
    )
    if not job:
        return False
    written: list[Path] = []
    finishing = False
    try:
        heartbeat = _heartbeat(service, actor_id, organization_id, job)
        prepared = _extract(service, actor_id, organization_id, job, heartbeat)
        facts, context = prepared["payload"], prepared["context"]
        if facts is None:
            # 整期没有合格读数：报告 EMPTY，不调模型、不出文件
            _run(
                service,
                actor_id,
                organization_id,
                lambda tx: tx.one(
                    "SELECT farm.ai_report_empty(%s,%s) AS value", (job["job_id"], job["lease_token"])
                ),
            )
            return True
        if not isinstance(context, dict) or not context.get("units"):
            raise FarmError("DEPENDENCY_NOT_READY", "取数没有读到报告上下文", 500)
        heartbeat()
        unit_ids = [str(unit["unit_id"]) for unit in context["units"]]
        ai = _interpret(service, actor_id, organization_id, job, facts, unit_ids)
        heartbeat()
        payload = serializable({**facts, "ai": ai})
        parties = ["INSURER", "COMPANY"] if context.get("company_enabled") is True else ["INSURER"]
        files = _render(service, job, context, payload, parties, written)
        heartbeat()
        document = {
            "content_sha256": content_sha256(payload, parties),
            "payload": payload,
            "unit_ids": unit_ids,
            "insurer_asset_id": files["INSURER"]["asset_id"],
            "company_asset_id": files["COMPANY"]["asset_id"] if "COMPANY" in files else None,
            "insurer_pdf_sha256": files["INSURER"]["sha256"],
            "company_pdf_sha256": files["COMPANY"]["sha256"] if "COMPANY" in files else None,
            "llm_calls": int(ai.get("calls") or 0),
            "llm_input_tokens": int(ai.get("input_tokens") or 0),
            "llm_output_tokens": int(ai.get("output_tokens") or 0),
        }
        finishing = True
        version = _run(service, actor_id, organization_id, lambda tx: _finish(tx, job, files, document))
        if version != job["next_version"]:
            _discard(written)  # 内容没变：沿用旧版，刚写的文件不留
        return True
    except Exception as error:
        if finishing and not _definite_rejection(error):
            # 写版本的事务结果不明（提交时断线等）：可能已经发布，文件一律保留；多出孤儿文件可以接受，
            # 删掉已发布报告的文件不行
            _log.warning(
                "AI 分析报告写版本结果不明，保留文件：%s", "、".join(path.name for path in written)
            )
        else:
            _discard(written)
        if _reason(error) == "REPORT_LEASE_CONFLICT":
            # 租约丢了：任务已归别人，不记失败，静静停下
            _log.warning("AI 分析报告任务租约已变化，本执行者停止：%s", job["job_id"])
        else:
            _log.warning(
                "AI 分析报告任务未完成：%s（%s）", job["job_id"], _reason(error) or type(error).__name__
            )
            _fail(service, actor_id, organization_id, job, error)
        if raise_errors:
            raise
        return True
