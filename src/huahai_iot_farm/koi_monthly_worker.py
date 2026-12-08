"""锦鲤月度养殖报告：生成任务（排期、领任务、生成、登记、失败重试），由 koi-routine 每轮调一次。

一家公司一个月一行 farm.koi_monthly_reports（约定 A）：
1. 北京时间次月 1 日 06:00 以后才出上个月的报告（due_month）；
2. 领任务：没有这一行就插一行（QUEUED），再用租约（15 分钟）把 QUEUED 到点的、
   或 RUNNING 租约过期的改成 RUNNING；
   两个进程同时跑，只有一个能领到；接管过期租约算一次失败（进程反复被杀也会到 5 次上限，满了直接 FAILED）；
3. 取数（一个事务）：鱼群加减式（月初数接上月报告的月底数）、水质、拼快照；
4. 本月无数据 → EMPTY，不出文件；
5. 否则排 PDF（每次一个新的文件编号，0600）；
6. 登记（一个事务）：插文件登记、报告改 READY；租约被别人接走就整体回滚并删文件；
7. 第 3–6 步任何异常都算这次失败（读数据出错绝不当成“没有数据”）：删半成品，
   失败次数 +1，未满 5 次排重试（30 分钟、1、2、4 小时），第 5 次停在 FAILED。
   日志只记报告编号和异常类型，不记异常原文；error 列只写约定 D 的固定中文。

run_once 从不向外抛异常。离开 RUNNING 的每一步都同时清空 lease_token 和 lease_until（表上 CHECK 要求）。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from . import koi_monthly_facts, koi_monthly_fish, koi_monthly_pdf, koi_monthly_water

LOCAL = ZoneInfo("Asia/Shanghai")
MAX_ATTEMPTS = 5
RETRY_SECONDS = (1800, 3600, 7200, 14400)
LEASE_MINUTES = 15
GENERATE_HOUR = 6
PURPOSE = "KOI_MONTHLY_REPORT"
RETRY_ERROR = "月度报告生成暂未完成，将自动重试"
FINAL_ERROR = "月度报告生成失败，请检查服务端诊断"

log = logging.getLogger(__name__)


class LeaseLost(Exception):
    """租约已被别的进程接走：本进程这次的结果作废。"""


def due_month(now: datetime) -> date | None:
    """北京时间当月 1 日 06:00 以前为 None，否则为上个月 1 日。"""
    local = now.astimezone(LOCAL)
    if local.day == 1 and local.hour < GENERATE_HOUR:
        return None
    return (local.date().replace(day=1) - timedelta(days=1)).replace(day=1)


def _previous(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


# ---------------------------------------------------------------- 各步事务

def _claim(tx, month: date, token: str) -> dict | None:
    tx.execute(
        """INSERT INTO farm.koi_monthly_reports(organization_id, month) VALUES(%s,%s)
 ON CONFLICT (organization_id, month) DO NOTHING""",
        (tx.org, month),
    )
    queued = tx.one(
        """UPDATE farm.koi_monthly_reports
 SET state='RUNNING', lease_token=%s, lease_until=clock_timestamp() + make_interval(mins => %s)
 WHERE organization_id=%s AND month=%s AND state='QUEUED' AND next_attempt_at<=clock_timestamp()
 RETURNING report_id, attempts, state""",
        (token, LEASE_MINUTES, tx.org, month),
    )
    if queued:
        return queued
    # 接管过期租约：上一个进程没做完（多半被杀），算一次失败；满 5 次直接停在 FAILED，不再领
    return tx.one(
        """UPDATE farm.koi_monthly_reports
 SET attempts=attempts+1,
     state=CASE WHEN attempts+1>=%(max)s THEN 'FAILED' ELSE 'RUNNING' END,
     error=CASE WHEN attempts+1>=%(max)s THEN %(final)s ELSE error END,
     lease_token=CASE WHEN attempts+1>=%(max)s THEN NULL ELSE %(token)s::uuid END,
     lease_until=CASE WHEN attempts+1>=%(max)s THEN NULL
                      ELSE clock_timestamp() + make_interval(mins => %(lease)s) END
 WHERE organization_id=%(org)s AND month=%(month)s AND state='RUNNING' AND lease_until<=clock_timestamp()
 RETURNING report_id, attempts, state""",
        {"max": MAX_ATTEMPTS, "final": FINAL_ERROR, "token": token, "lease": LEASE_MINUTES,
         "org": tx.org, "month": month},
    )


def _gather(tx, month: date, now: datetime) -> dict:
    """取数并拼快照。

    fish.read 与 fish.build 必须在同一个事务回调里（service.run 会把返回值转成 JSON 形状）。"""
    start, end, _ = koi_monthly_facts.month_bounds(month)
    prior = tx.one(
        """SELECT closing_keeping FROM farm.koi_monthly_reports
 WHERE organization_id=%s AND month=%s AND state IN ('READY','EMPTY')""",
        (tx.org, _previous(month)),
    )
    opening = prior["closing_keeping"] if prior else None
    fish = koi_monthly_fish.build(koi_monthly_fish.read(tx, start, end), start, end, opening)
    water = koi_monthly_water.read(tx, start, end, now)
    payload = koi_monthly_facts.assemble(month, fish, water)
    company = tx.one("SELECT name FROM iot.organizations WHERE organization_id=%s", (tx.org,))
    return {"payload": payload, "company_name": company["name"] if company else ""}


def _set_empty(tx, report_id, token, closing: int, generated_at: datetime) -> None:
    row = tx.one(
        """UPDATE farm.koi_monthly_reports
 SET state='EMPTY', closing_keeping=%s, generated_at=%s, asset_id=NULL, pdf_sha256=NULL, payload=NULL,
     error=NULL, lease_token=NULL, lease_until=NULL
 WHERE report_id=%s AND lease_token=%s RETURNING report_id""",
        (closing, generated_at, report_id, token),
    )
    if not row:
        raise LeaseLost()


def _register(tx, report_id, token, asset: dict, payload: dict, generated_at: datetime) -> None:
    tx.insert(
        "media_assets",
        {
            "asset_id": asset["asset_id"],
            "organization_id": tx.org,
            "uploaded_by": tx.actor,
            "client_asset_id": uuid4(),
            "object_key": str(asset["asset_id"]),
            "sha256": asset["sha256"],
            "content_type": "application/pdf",
            "byte_size": asset["byte_size"],
            "upload_state": "VERIFIED",
            "upload_purpose": PURPOSE,
        },
    )
    row = tx.one(
        """UPDATE farm.koi_monthly_reports
 SET state='READY', asset_id=%s, pdf_sha256=%s, payload=%s, closing_keeping=%s, generated_at=%s,
     error=NULL, lease_token=NULL, lease_until=NULL
 WHERE report_id=%s AND lease_token=%s RETURNING report_id""",
        (asset["asset_id"], asset["sha256"], Jsonb(payload), payload["stock"]["closing"], generated_at,
         report_id, token),
    )
    if not row:
        raise LeaseLost()  # 事务回滚，文件登记也一起撤掉


def _record_failure(tx, report_id, token, attempts: int) -> None:
    failed = attempts + 1
    if failed < MAX_ATTEMPTS:
        tx.execute(
            """UPDATE farm.koi_monthly_reports
 SET attempts=%s, state='QUEUED', next_attempt_at=clock_timestamp() + make_interval(secs => %s), error=%s,
     lease_token=NULL, lease_until=NULL
 WHERE report_id=%s AND lease_token=%s""",
            (failed, RETRY_SECONDS[attempts], RETRY_ERROR, report_id, token),
        )
    else:
        tx.execute(
            """UPDATE farm.koi_monthly_reports
 SET attempts=%s, state='FAILED', error=%s, lease_token=NULL, lease_until=NULL
 WHERE report_id=%s AND lease_token=%s""",
            (failed, FINAL_ERROR, report_id, token),
        )


# ---------------------------------------------------------------- 文件

def _render(root: Path, payload: dict, company_name: str, generated_at: datetime, written: list) -> dict:
    asset_id = uuid4()  # 每次一个新文件编号：render 用 O_EXCL 新建，绝不复用旧路径
    path = root / str(asset_id)
    written.append(path)
    koi_monthly_pdf.render(payload, path, company_name=company_name, generated_at=generated_at)
    path.chmod(0o600)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return {"asset_id": asset_id, "sha256": digest.hexdigest(), "byte_size": path.stat().st_size}


def _discard(written: list) -> None:
    for path in written:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            log.error("锦鲤月报半成品文件删除失败：%s", Path(path).name)


# ---------------------------------------------------------------- 入口

def run_once(service, actor, company_id, *, now: datetime) -> str:
    """一轮：none（没到点 / 已有结果 / 没到重试时间 / 别人在做）、ready、empty、failed。从不抛异常。"""
    month = due_month(now)
    if month is None:
        return "none"
    root = getattr(service, "private_storage_root", None)
    if root is None:
        return "none"  # 没有私有存储目录就不领任务，免得白白耗掉重试次数
    root = Path(root)
    token = str(uuid4())
    try:
        claimed = service.run(actor, company_id, lambda tx: _claim(tx, month, token))
    except Exception as error:
        log.warning("锦鲤月报领任务失败，下一轮再试：公司 %s（%s）", company_id, type(error).__name__)
        return "none"
    if not claimed:
        return "none"
    if claimed["state"] == "FAILED":
        log.warning("锦鲤月报租约多次过期，已停在失败：报告 %s", claimed["report_id"])
        return "failed"
    report_id, attempts = claimed["report_id"], claimed["attempts"]

    written: list[Path] = []
    try:
        gathered = service.run(actor, company_id, lambda tx: _gather(tx, month, now))
        payload = gathered["payload"]
        generated_at = datetime.now(LOCAL)
        if koi_monthly_facts.is_empty(payload):
            closing = payload["stock"]["closing"]
            service.run(actor, company_id, lambda tx: _set_empty(tx, report_id, token, closing, generated_at))
            return "empty"
        asset = _render(root, payload, gathered["company_name"], generated_at, written)
        service.run(actor, company_id,
                    lambda tx: _register(tx, report_id, token, asset, payload, generated_at))
        return "ready"
    except LeaseLost:
        _discard(written)
        log.warning("锦鲤月报租约已被接走，本次结果作废：报告 %s", report_id)
        return "none"
    except Exception as error:
        _discard(written)
        log.warning("锦鲤月报生成失败：报告 %s（%s）", report_id, type(error).__name__)
        try:
            service.run(actor, company_id, lambda tx: _record_failure(tx, report_id, token, attempts))
        except Exception as inner:
            log.error("锦鲤月报失败记录未写入，租约到期后重领：报告 %s（%s）",
                      report_id, type(inner).__name__)
        return "failed"
