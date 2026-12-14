#!/usr/bin/env python3
"""运维用：把某公司某月的锦鲤月度报告重置回排队，下一轮 koi-routine 重新生成。

用法：
  python scripts/koi_monthly_report_reset.py --dsn-file <属主 DSN 文件> \
      --organization <公司 uuid> --month YYYY-MM

- 行改回 state='QUEUED'、attempts=0、next_attempt_at=now()、error=NULL，
  清空 asset_id / pdf_sha256 / payload / closing_keeping / generated_at / 租约；
- 原文件登记（media_assets）改成 upload_state='FAILED'：旧文件不再可下载（月报文件只认 READY 行当前的文件）；
- 只能重置当前应出的那个月（北京时间本月 1 日 06:00 以后的上个月，即 koi_monthly_worker.due_month(现在)）：
  生成任务只出这个月，重置更早的月份会让报告永远停在排队、旧文件却已作废；月份不符（或本月 1 日 06:00 以前）
  报错退出（退出码 3），什么都不改。
- 没有这一行就报错退出（退出码 1），什么都不改。
- DSN 只从文件读，不接受命令行明文；输出里不打印 DSN。
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import psycopg

from huahai_iot_farm.koi_monthly_worker import due_month


def _month(text: str) -> date:
    try:
        year, month = (int(part) for part in text.split("-"))
        return date(year, month, 1)
    except ValueError as error:
        raise argparse.ArgumentTypeError("月份格式应为 YYYY-MM") from error


def reset(connection, organization: UUID, month: date) -> UUID | None:
    """在一个事务里重置；返回原文件编号（没有文件时 None）。没有这一行抛 LookupError。"""
    with connection.transaction():
        # 表开启并强制了行级安全（organization_id = farm.company()），先声明本事务所属公司
        connection.execute("SELECT set_config('farm.organization_id', %s, true)", (str(organization),))
        row = connection.execute(
            """SELECT report_id, asset_id FROM farm.koi_monthly_reports
 WHERE organization_id=%s AND month=%s FOR UPDATE""",
            (organization, month),
        ).fetchone()
        if row is None:
            raise LookupError("没有这一行")
        report_id, asset_id = row
        connection.execute(
            """UPDATE farm.koi_monthly_reports
 SET state='QUEUED', attempts=0, next_attempt_at=now(), error=NULL,
     asset_id=NULL, pdf_sha256=NULL, payload=NULL, closing_keeping=NULL, generated_at=NULL,
     lease_token=NULL, lease_until=NULL
 WHERE report_id=%s""",
            (report_id,),
        )
        if asset_id is not None:
            connection.execute(
                "UPDATE farm.media_assets SET upload_state='FAILED' WHERE organization_id=%s AND asset_id=%s",
                (organization, asset_id),
            )
    return asset_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="把锦鲤月度报告重置回排队")
    parser.add_argument("--dsn-file", required=True, type=Path,
                        help="属主账号 DSN 所在文件（不接受命令行明文）")
    parser.add_argument("--organization", required=True, type=UUID, help="公司编号（uuid）")
    parser.add_argument("--month", required=True, type=_month, help="报告月份 YYYY-MM")
    args = parser.parse_args(argv)
    due = due_month(datetime.now(UTC))
    if due != args.month:
        allowed = f"{due:%Y-%m}" if due else "无（北京时间本月 1 日 06:00 以前）"
        print(f"只能重置当前应出的那个月：{allowed}；收到 {args.month:%Y-%m}，未做任何修改", file=sys.stderr)
        return 3
    dsn = args.dsn_file.read_text().strip()
    if not dsn:
        print("DSN 文件为空", file=sys.stderr)
        return 2
    with psycopg.connect(dsn) as connection:
        try:
            asset_id = reset(connection, args.organization, args.month)
        except LookupError:
            print(f"没有找到报告：公司 {args.organization} 月份 {args.month:%Y-%m}，未做任何修改",
                  file=sys.stderr)
            return 1
    print(f"已重置为排队：公司 {args.organization} 月份 {args.month:%Y-%m}"
          + (f"；原文件 {asset_id} 已标记为 FAILED" if asset_id else "；原来没有文件"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
