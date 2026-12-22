"""受保护公司范围的有界轮转；具体任务仍使用原领取、租约及外呼规则。"""

import logging
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import ContextVar
from uuid import UUID

PAGE_SIZE = 32
WORKERS = 2
TASKS = frozenset({
    "quality-reports", "lab-documents", "evaluate", "notifications", "weather", "koi-routine", "ai-reports",
    "camera-routine", "camera-ai",
})
current_scope = ContextVar("farm_runtime_task_scope", default=None)
_clock = time.monotonic  # 一遍用时的计时（测试可替换）


def human_member_sql(tx):
    # 旧库仍可读取原员工目录；技术身份只按154受保护映射识别，不按姓名猜测。
    installed = tx.one("SELECT to_regprocedure('farm.runtime_task_member(uuid)') AS fn", ())
    return "NOT farm.runtime_task_member(m.membership_id)" if installed["fn"] else "true"


def check(service):
    service.repository.run(
        None, None, lambda tx: tx.one("SELECT farm.runtime_task_session() AS allowed"), read_only=True
    )


def page(service, task, cursor=None):
    company, station = cursor or (None, None)
    rows = service.repository.run(
        None,
        None,
        lambda tx: tx.all(
            "SELECT * FROM farm.runtime_task_scopes(%s,%s,%s,%s)",
            (task, company, station, PAGE_SIZE),
        ),
        read_only=True,
    )
    previous = (UUID(str(company)), UUID(str(station)) if station else UUID(int=0)) if company else None
    if len(rows) > PAGE_SIZE:
        raise RuntimeError("任务公司范围超出分页限制")
    for row in rows:
        key = (
            UUID(str(row["organization_id"])),
            UUID(str(row["station_id"])) if row["station_id"] else UUID(int=0),
        )
        if previous is not None and key <= previous:
            raise RuntimeError("任务公司分页未前进")
        previous = key
    return rows


def execute(service, row, operation):
    company = row["organization_id"]
    actor = service.repository.run(
        None, None, lambda tx: tx.one("SELECT farm.ensure_runtime_task_actor(%s) AS actor_id", (company,))
    )["actor_id"]
    if actor is None:
        return {"processed": False, "state": "SCOPE_UNAVAILABLE"}
    token = current_scope.set((str(company), str(actor)))
    try:
        return operation(actor, company, row["station_id"])
    finally:
        current_scope.reset(token)


def _result(future):
    try:
        result = future.result()
        if result.get("status") in {"FAILED", "PENDING"} or result.get("state") == "SCOPE_UNAVAILABLE":
            logging.getLogger(__name__).warning("公司任务本轮未完成，请核对持久状态")
        return result
    except Exception:
        logging.getLogger(__name__).error("公司任务本轮失败，其他公司继续轮转")
        return {"status": "FAILED"}


def run_once(service, task, operation):
    rows = page(service, task)
    with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="farm-task") as pool:
        results = [
            _result(future) for future in [pool.submit(execute, service, row, operation) for row in rows]
        ]
    return {
        "processed": any(result.get("processed") for result in results),
        "failed": sum(
            result.get("status") == "FAILED" or result.get("state") == "SCOPE_UNAVAILABLE"
            for result in results
        ),
        "pending": sum(
            result.get("status") in {"PENDING", "FETCHING", "STALE"}
            or result.get("state") in {"NOT_CONFIGURED", "PREFLIGHT_WAIT"}
            or bool(result.get("company_rules", {}).get("deferred_rules"))
            for result in results
        ),
        "has_more": len(rows) == PAGE_SIZE,
        "scopes": len(rows),
    }


def run_forever(service, task, operation, *, interval_seconds, stopping, on_pass=None):
    # 只保留一页范围和两个在途任务；慢公司不占满其他公司的下一轮。
    # on_pass(秒)：每走完一整遍公司范围回报这一遍用时（不含其后的等待），
    # 同一公司两次执行的实际间隔 ≈ 这一遍用时 + interval_seconds（评价器心跳据此判断停摆）。
    cursor, rows, running = None, [], {}
    pass_started = _clock()
    with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="farm-" + task) as pool:
        while not stopping.is_set():
            for future in list(running):
                if future.done():
                    _result(future)
                    del running[future]
            if len(running) == WORKERS:
                wait(running, timeout=0.25, return_when=FIRST_COMPLETED)
                continue
            if not rows:
                try:
                    rows = page(service, task, cursor)
                except Exception:
                    logging.getLogger(__name__).error("任务公司范围暂不可读，保留游标等待恢复")
                    stopping.wait(interval_seconds)
                    continue
                if not rows:
                    cursor = None
                    if on_pass is not None:
                        on_pass(_clock() - pass_started)
                    stopping.wait(interval_seconds)
                    pass_started = _clock()
                    continue
            row = rows.pop(0)
            cursor = (row["organization_id"], row["station_id"])
            key = tuple(str(value) for value in cursor)
            if key in running.values():
                continue
            future = pool.submit(execute, service, row, operation)
            running[future] = key
        for future in running:
            _result(future)
