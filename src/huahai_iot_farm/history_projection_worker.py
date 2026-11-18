"""专用历史索引进程；只调用数据库受控process_batch，不加载媒体或供应商配置。"""

import argparse
import json
import os
import stat
import time
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict


class WorkerConfigurationError(ValueError):
    pass


def connection_settings(path: Path):
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
        raise WorkerConfigurationError("索引DSN必须是当前独立服务账号拥有的0600普通文件")
    if any(
        os.getenv(key)
        for key in ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
    ) or os.environ.get("PGHOSTADDR") not in {None, "127.0.0.1"}:
        raise WorkerConfigurationError("索引进程拒绝数据库环境覆盖")
    try:
        settings = conninfo_to_dict(path.read_text().strip())
    except (psycopg.ProgrammingError, UnicodeError):
        raise WorkerConfigurationError("索引数据库配置无效") from None
    if (
        settings.get("host") not in {"127.0.0.1", "localhost"}
        or settings.get("hostaddr") not in {None, "127.0.0.1"}
        or settings.get("user") != "huahai_history_indexer"
        or "service" in settings
        or "options" in settings
        or (settings.get("port"), settings.get("dbname"))
        not in {
            ("5432", "huahai_iot"),
            ("55241", "huahai_pre_release_20261107"),
        }
    ):
        raise WorkerConfigurationError("索引进程只能使用专用LOGIN及批准的本机数据库")
    return {
        **settings,
        "hostaddr": "127.0.0.1",
        "connect_timeout": 5,
        "application_name": "huahai_history_indexer",
    }


def process_once(connection, maximum=8):
    if type(maximum) is not int or not 1 <= maximum <= 32:
        raise WorkerConfigurationError("索引批量须为1至32")
    with connection.transaction():
        actual = connection.execute("SELECT session_user,current_user").fetchone()
        if tuple(actual) != ("huahai_history_indexer", "huahai_history_indexer"):
            raise WorkerConfigurationError("索引连接不是独立LOGIN，拒绝代理或角色切换")
        connection.execute("SET LOCAL statement_timeout='5s'")
        connection.execute("SET LOCAL lock_timeout='250ms'")
        row = connection.execute("SELECT farm.history_process_batch(%s)", (maximum,)).fetchone()
        result = row[0] if row else None
        if not isinstance(result, dict) or result.get("state") not in {"READY", "IDLE", "CONTRACT_MISMATCH"}:
            raise WorkerConfigurationError("索引批处理返回格式无效")
        return {
            key: result[key]
            for key in ("state", "processed", "queued", "errors", "advanced", "contract_hash")
            if key in result
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn-file", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--idle-seconds", type=float, default=0.5)
    args = parser.parse_args(argv)
    if not 0.05 <= args.idle_seconds <= 5:
        parser.error("空闲间隔须为0.05至5秒")
    try:
        settings = connection_settings(args.dsn_file)
        with psycopg.connect(**settings, autocommit=True) as connection:
            while True:
                result = process_once(connection, args.batch_size)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                if result["state"] == "CONTRACT_MISMATCH":
                    return 78
                if args.once:
                    return 0
                time.sleep(
                    args.idle_seconds if not (result.get("processed") or result.get("advanced")) else 0.05
                )
    except WorkerConfigurationError as error:
        print(
            json.dumps({"state": "CONFIGURATION_ERROR", "message": str(error)}, ensure_ascii=False),
            flush=True,
        )
        return 78
    except (psycopg.Error, OSError) as error:
        # 不输出DSN、SQL参数、原始观测或认证错误中的连接详情。
        print(
            json.dumps({"state": "DATABASE_UNAVAILABLE", "sqlstate": getattr(error, "sqlstate", None)}),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
