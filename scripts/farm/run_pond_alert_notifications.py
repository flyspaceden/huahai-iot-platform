#!/usr/bin/env python3
"""本地独立通知进程；缺模板不发送，--send 才允许真实微信请求。"""

import argparse
import os
import signal
import stat
import threading
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict

from huahai_iot_farm.alert_notifications import build_from_environment, dispatch_once
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.service import FarmService


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地塘口预警微信通知；不包含电话或设备控制")
    parser.add_argument("--dsn-file", type=Path, required=True)
    parser.add_argument("--company-id", type=UUID, required=True)
    parser.add_argument("--actor-id", type=UUID, required=True)
    parser.add_argument("--private-storage-root", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--send", action="store_true", help="明确允许发出真实微信请求；否则只检查配置")
    args = parser.parse_args(argv)
    if not args.send:
        print("尚未启用真实微信发送；没有发出请求或消费授权")
        return
    path = args.dsn_file
    if (path.is_symlink() or not path.is_file() or path.stat().st_uid != os.geteuid()
            or stat.S_IMODE(path.stat().st_mode) & 0o077):
        parser.error("连接文件必须是私密普通文件")
    dsn = path.read_text().strip()
    cfg = conninfo_to_dict(dsn)
    if (
        cfg.get("host") != "127.0.0.1"
        or not cfg.get("dbname", "").startswith("huahai_farm_audit_pond_alerts_")
        or cfg.get("user") != "huahai_farm_runtime"
        or cfg.get("service")
        or cfg.get("hostaddr") not in {None, "127.0.0.1"}
        or os.environ.get("PGSERVICE")
        or os.environ.get("PGHOSTADDR") not in {None, "127.0.0.1"}
    ):
        parser.error("本脚本仅允许新建的本地预警审计库和受限运行账号")
    provider = build_from_environment()
    if provider is None:
        print("微信预警模板尚未配置；没有发出请求或消费授权")
        return
    service = FarmService(
        PostgresFarmRepository(lambda: psycopg.connect(dsn, hostaddr="127.0.0.1")),
        private_storage_root=args.private_storage_root,
        alert_notification_provider=provider,
    )
    stop = threading.Event()
    for sig in [signal.SIGINT, signal.SIGTERM]:
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            result = dispatch_once(service, {"user_id": args.actor_id}, args.company_id)
            print(f"本轮尝试{result['attempted']}条，微信接受{result['sent']}条；不代表用户已读")
        except Exception:
            print("通知处理失败；请检查本地配置与发送记录，未输出凭据或原始供应商错误")
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            break
        stop.wait(5)


if __name__ == "__main__":
    main()
