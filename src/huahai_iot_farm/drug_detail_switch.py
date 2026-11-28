"""全平台“详细用药”开关的农事侧读取（迁移 next/047 的 farm.pathogen_drug_detail_enabled()）。

不做进程内缓存：每次请求在当前事务里查一次，切换后所有进程立即一致。
读不到（缺设置行 / 出错）一律按关闭处理，宁可少给剂量；串行化冲突 / 死锁照常抛出给外层重试。
"""

from __future__ import annotations

import logging
from contextlib import nullcontext

import psycopg

log = logging.getLogger(__name__)

SQL = "SELECT farm.pathogen_drug_detail_enabled() AS enabled"


def enabled(tx) -> bool:
    connection = getattr(tx, "connection", None)
    try:
        # 有真实连接时包一层保存点：查询失败不把外层事务弄成中止状态
        with connection.transaction() if connection is not None else nullcontext():
            row = tx.one(SQL)
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except psycopg.Error as error:
        log.warning("详细用药开关读取失败，按关闭处理 (%s)", type(error).__name__)
        return False
    return row is not None and row.get("enabled") is True
