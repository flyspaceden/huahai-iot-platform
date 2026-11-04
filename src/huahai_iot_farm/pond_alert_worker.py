"""显式启动的塘口预警评价进程；不导入即启动，不在数据库事务中调用通知服务。"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import stat
import threading
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict

from . import alert_rule_worker, pond_alerts
from .repository import PostgresFarmRepository


def _catalog_scope(service):
    from huahai_iot.metric_catalog import catalog_scope

    repository = getattr(service, "repository", None)
    return (catalog_scope(repository.runtime_metric_catalog())
            if getattr(repository, "metric_catalog_loader", None) else nullcontext())


def _base(service, actor, organization_id, *, now=None):
    with _catalog_scope(service):
        return service.run(actor, organization_id, lambda tx: pond_alerts.evaluate(tx, now=now))


def _rules(service, actor, organization_id, *, now=None, lane=None, stopping=None):
    with _catalog_scope(service):
        return alert_rule_worker.scan(service, actor, organization_id, now=now, lane=lane, stopping=stopping)


def run_once(service, actor, organization_id, *, now=None):
    if service.iot_reader is None:
        raise RuntimeError("物联网事实读取未配置，持续预警未启动")
    base = _base(service, actor, organization_id, now=now)
    extended = _rules(service, actor, organization_id, now=now)
    return {**base, "company_rules": extended}


def run_forever(service, actor, organization_id, *, interval_seconds=5, stop_event=None):
    if not 1 <= interval_seconds <= 30:
        raise ValueError("评价扫描间隔必须为1至30秒；实际发现延迟还取决于探头采集上传周期")
    if service.iot_reader is None:
        raise RuntimeError("物联网事实读取未配置，持续预警未启动")
    stopping = stop_event or threading.Event()
    handlers = {}
    if stop_event is None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, lambda *_: stopping.set())

    def loop(operation, **options):
        while not stopping.is_set():
            try:
                result = operation(service, actor, organization_id, **options)
            except Exception:
                logging.getLogger(__name__).error("塘口预警评价失败，请检查身份、规则和读取服务；旧预警保持")
                result = {}
            stopping.wait(0 if result.get("has_more") else interval_seconds)

    threads = [
        threading.Thread(target=loop, args=(_rules,), kwargs={"lane": lane, "stopping": stopping},
                         name=f"pond-alert-{lane}")
        for lane in ("short", "window")
    ]
    try:
        for thread in threads:
            thread.start()
        loop(_base)
    finally:
        stopping.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description="持续评价已明确配置的塘口预警，不派发设备控制或外部微信请求")
    parser.add_argument("--dsn-file", type=Path, required=True, help="本机私密连接文件，必须仅当前用户可读")
    parser.add_argument("--company-id", type=UUID, required=True)
    parser.add_argument(
        "--actor-id", type=UUID, required=True, help="正常有效成员，必须具有预警、数据读取及塘范围"
    )
    parser.add_argument("--private-storage-root", type=Path, required=True, help="隔离工作区私有存储路径")
    parser.add_argument("--interval-seconds", type=int, default=5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    path = args.dsn_file
    if (
        path.is_symlink()
        or not path.is_file()
        or not stat.S_ISREG(path.lstat().st_mode)
        or stat.S_IMODE(path.stat().st_mode) & 0o077
        or path.stat().st_uid != os.geteuid()
        or path.stat().st_size > 8192
    ):
        parser.error("连接文件必须是权限0600的普通私密文件")
    dsn = path.read_text().strip()
    cfg = conninfo_to_dict(dsn)
    if (
        cfg.get("host") != "127.0.0.1"
        or cfg.get("port") != "55461"
        or not cfg.get("dbname", "").startswith(("huahai_farm_audit_pond_alerts_", "huahai_farm_audit_rulecenter_"))
        or cfg.get("user") != "huahai_farm_runtime"
        or cfg.get("service")
        or cfg.get("hostaddr") not in {None, "127.0.0.1"}
        or os.environ.get("PGSERVICE")
        or os.environ.get("PGHOSTADDR") not in {None, "127.0.0.1"}
    ):
        parser.error("本地验收仅允许预警审计专库和受限运行账号，不允许原系统或远端数据库")
    from huahai_iot_admin.farm_read import FarmIotReader
    from huahai_iot_admin.runtime_metric_catalog import load_farm_metric_catalog

    from .service import FarmService

    factory = lambda: psycopg.connect(dsn, hostaddr="127.0.0.1")  # noqa: E731
    service = FarmService(
        PostgresFarmRepository(factory, metric_catalog_loader=load_farm_metric_catalog),
        private_storage_root=args.private_storage_root,
        iot_reader=FarmIotReader(factory),
    )
    actor = {"user_id": args.actor_id}
    if args.once:
        result = run_once(service, actor, args.company_id)
        print(f"已完成一次本地评价：{result['evaluated_units']}个塘，未启动外部通知")
    else:
        run_forever(service, actor, args.company_id, interval_seconds=args.interval_seconds)


if __name__ == "__main__":
    main()
