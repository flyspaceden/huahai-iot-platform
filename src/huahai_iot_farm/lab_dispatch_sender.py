"""独立出口：受理来源、固定副本、先持久登记再单次发送、单独保存响应。"""

from __future__ import annotations

import hashlib
import os
import signal
import socket
import sys
import threading
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from huahai_billing.meter import BillingDenied, billing_call

from . import billing_meter
from .ai_denial import denial_code
from .lab_dispatch_queue import pending
from .lab_document_pages import PageRenderError
from .lab_document_provider import (
    MAX_RESPONSE_BYTES,
    LabVisionError,
    build_lab_document_provider_from_env,
    require_https_trust,
)
from .lab_source_handoff import HandoffUnavailable, fetch
from .pond_map_provider import bounded_https


def _require_writer(connection):
    identity = connection.execute(
        "SELECT coalesce(pg_has_role(session_user,"
        "to_regrole('huahai_lab_egress_writer'),'MEMBER'),false) AND coalesce(pg_has_role(session_user,"
        "to_regrole('huahai_lab_egress_reader'),'MEMBER'),false) "
        "AND current_setting('fsync')='on' AND current_setting('full_page_writes')='on' "
        "AND to_regprocedure('farm.lab_dispatch_begin(uuid,uuid,integer,text,text,text,"
        "text,text,text,text)') "
        "IS NOT NULL AND to_regprocedure('farm.lab_dispatch_finish(uuid,text,bytea,jsonb)') IS NOT NULL "
        "AND to_regprocedure('farm.lab_dispatch_in_flight(uuid)') IS NOT NULL "
        "AND to_regprocedure('farm.lab_dispatch_preflight_wait(uuid,uuid,integer,text)') IS NOT NULL "
        "AND (SELECT count(*)=2 FROM pg_class c WHERE c.oid IN "
        "(to_regclass('farm.lab_dispatch_attempts'),to_regclass('farm.lab_dispatch_receipts')) "
        "AND c.relrowsecurity AND c.relforcerowsecurity AND EXISTS(SELECT 1 FROM pg_trigger t "
        "WHERE t.tgrelid=c.oid AND t.tgname='immutable_history' AND NOT t.tgisinternal "
        "AND t.tgenabled IN('O','A') AND t.tgfoid=to_regprocedure('farm.reject_history_mutation()')) "
        "AND NOT has_table_privilege('huahai_farm_runtime',c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE') "
        "AND NOT has_any_column_privilege('huahai_farm_runtime',c.oid,'INSERT,UPDATE') "
        "AND NOT has_table_privilege('huahai_farm_api',c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE') "
        "AND NOT has_any_column_privilege('huahai_farm_api',c.oid,'INSERT,UPDATE')) "
        "AS allowed,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb,rolreplication,"
        "(pg_has_role(session_user,'huahai_farm_runtime','MEMBER') OR "
        "pg_has_role(session_user,'huahai_lab_api_authority','MEMBER')) AS unsafe_business,"
        "EXISTS(SELECT 1 FROM pg_roles elevated WHERE elevated.rolname<>session_user "
        "AND (elevated.rolsuper OR elevated.rolbypassrls OR elevated.rolcreaterole "
        "OR elevated.rolcreatedb OR elevated.rolreplication OR elevated.rolname IN "
        "('pg_read_all_data','pg_write_all_data','pg_read_server_files',"
        "'pg_write_server_files','pg_execute_server_program')) "
        "AND pg_has_role(session_user,elevated.oid,'MEMBER')) AS unsafe_membership "
        "FROM pg_roles WHERE rolname=session_user"
    ).fetchone()
    if not identity or not identity["allowed"] or any(identity[key] for key in (
        "rolsuper", "rolbypassrls", "rolcreaterole", "rolcreatedb", "rolreplication",
        "unsafe_membership", "unsafe_business",
    )):
        raise RuntimeError("识别出口身份或数据库保护尚未准备好")


def _dispatch(connect_factory, grant, provider, prepared, ready, wire, denied=()):
    attempt = None
    # 公司锁保留到本次响应处理结束；关闭设置须等在途请求退出，不持有长数据库事务。
    with connect_factory() as connection:
        connection.autocommit = True
        connection.row_factory = dict_row
        connection.execute("SET synchronous_commit=on")
        _require_writer(connection)
        lock = (f"lab-external:{grant['organization_id']}",)
        if not connection.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS locked", lock,
        ).fetchone()["locked"]:
            return {"processed": False, "state": "WAITING"}
        try:
            attempt = connection.execute(
                "SELECT farm.lab_dispatch_begin(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS attempt_id",
                (grant["organization_id"], grant["job_id"], grant["accepted_version"],
                 prepared.request_profile, prepared.cache_profile, prepared.input_sha256,
                 hashlib.sha256(prepared.body).hexdigest(), provider.model,
                 prepared.source_sha256, grant["evidence_sha256"]),
            ).fetchone()["attempt_id"]
            if attempt is None:
                return {"processed": False, "state": "WAITING"}
            # 计量只记公司（本期不带塘）；拿到回应但识别不可用记 REJECTED，
            # 没回应由 transport 当场记 UNKNOWN/FAILED。
            with billing_call("LAB_DOCUMENT", tenant_id=str(grant["organization_id"]),
                              source_id=str(attempt)) as call:
                try:
                    result = provider.extract(prepared, ready=ready)
                    outcome = "SUCCEEDED"
                except Exception:
                    result = None
                    # 收费服务拒绝时请求确定没发出：按不可用收尾（之后走现有的本地文字 + 核对原件），
                    # 不当成结果未知
                    outcome = "UNUSABLE" if wire or denied else "UNKNOWN"
                    # 回应超限时 wire 为空但计量已收到回应，同样不被采用。
                    call.reject()
            response = wire[0] if wire else None
            connection.execute(
                "SELECT farm.lab_dispatch_finish(%s,%s,%s,%s)",
                (attempt, outcome, response, Jsonb(result) if result is not None else None),
            )
            done = {"processed": True, "state": outcome, "attempt_id": attempt, "job_id": grant["job_id"]}
            return {**done, "reason_code": denied[0]} if denied else done
        finally:
            try:
                if attempt is not None:
                    connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                                       (f"lab-attempt:{attempt}",))
                connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", lock)
            except Exception:
                # 连接关闭同样释放会话锁；已登记的尝试不会因此撤销或重新发送。
                connection.close()


def run_once(connect_factory, *, source_socket, publisher_uid,
             provider_factory=build_lab_document_provider_from_env, transport=bounded_https,
             fetch_source=fetch):
    """connect_factory为独立出口身份；模型和密钥均不交给普通worker。"""
    try:
        grants = pending(connect_factory)
    except Exception:
        return {"processed": False, "state": "UNAVAILABLE"}
    for grant in grants:
        if grant.get("guard_state") is not None:
            continue
        wire, denied = [], []

        def record_response(endpoint, token, body, timeout, responses=wire, denials=denied):
            # 识别提供方会把任何异常包成识别失败，这里先记下“被收费服务拒绝”
            try:
                raw = transport(endpoint, token, body, timeout)
            except BillingDenied as error:
                denials.append(denial_code(error.reason))
                raise
            if type(raw) is bytes and 0 < len(raw) <= MAX_RESPONSE_BYTES:
                responses.append(raw)
            return raw

        # 每次新处理读取当前配置，不用旧job的提取配置改写实际模型身份。
        try:
            provider = provider_factory(transport=record_response)
        except (LabVisionError, ValueError):
            return {"processed": False, "state": "UNAVAILABLE"}
        if provider is None:
            return {"processed": False, "state": "UNAVAILABLE"}
        try:
            source = fetch_source(source_socket, grant, publisher_uid=publisher_uid)
            prepared = provider.prepare_bytes(source.raw, source.evidence)
            if prepared is None:
                continue
            ready = provider._prepare_transmission(prepared, expected_source_sha256=grant["source_sha256"])
        except (HandoffUnavailable, PageRenderError, LabVisionError) as error:
            try:
                with connect_factory() as connection:
                    connection.autocommit = True
                    connection.row_factory = dict_row
                    connection.execute("SET synchronous_commit=on")
                    _require_writer(connection)
                    connection.execute(
                        "SELECT farm.lab_dispatch_preflight_wait(%s,%s,%s,%s)",
                        (grant["organization_id"], grant["job_id"], grant["accepted_version"],
                         str(error)[:1000] or "原件准备未完成，尚未发送，可按原件填写"),
                    )
            except Exception:
                return {"processed": False, "state": "UNAVAILABLE"}
            return {"processed": False, "state": "WAITING"}
        try:
            result = _dispatch(connect_factory, grant, provider, prepared, ready, wire, denied)
        except Exception:
            # 开始或完成事务的提交结果不确定时，只保留记录供核对；不在本次内重发请求。
            return {"processed": False, "state": "UNAVAILABLE"}
        if result["processed"]:
            return result
    return {"processed": False, "state": "WAITING" if grants else "IDLE"}


def main():
    import psycopg

    from .runtime import protected_file

    try:
        if (os.getenv("HUAI_FARM_LAB_DISPATCH_ENABLED", "false") != "true"
                or not hasattr(socket, "SO_PEERCRED") or os.geteuid() == 0):
            raise RuntimeError("独立识别出口未启用或运行账号不正确")
        # 计量配置有误只记日志、按不计量处理，不影响出口启动；未启用的出口不读计量令牌。
        billing_meter.setup()
        publisher = int(os.environ["HUAI_FARM_LAB_SOURCE_PUBLISHER_UID"])
        source_socket = Path(os.environ["HUAI_FARM_LAB_SOURCE_SOCKET"])
        if publisher <= 0 or publisher == os.geteuid() or not source_socket.is_absolute():
            raise RuntimeError("原件交接身份或路径无效")
        dsn = protected_file("HUAI_FARM_POSTGRES_DSN_FILE", maximum_bytes=4096).decode().strip()
        password = protected_file(
            "HUAI_FARM_POSTGRES_PASSWORD_FILE", maximum_bytes=4096,
        ).decode().rstrip("\r\n")
        settings = psycopg.conninfo.conninfo_to_dict(dsn)
        if (any(not settings.get(key) for key in ("host", "port", "dbname", "user"))
                or any(settings.get(key) for key in (
                    "password", "passfile", "hostaddr", "service", "servicefile", "options"))
                or any(os.getenv(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
                or any("," in settings[key] for key in ("host", "port"))
                or settings["dbname"].startswith(("postgres://", "postgresql://"))
                or settings["host"] not in {"127.0.0.1", "localhost", "::1"}
                and settings.get("sslmode") != "verify-full"
                or not password or "\n" in password or "\r" in password):
            raise RuntimeError("独立识别出口数据库配置无效")

        def connect():
            return psycopg.connect(dsn, password=password, autocommit=False, connect_timeout=3)

        with connect() as connection:
            connection.row_factory = dict_row
            connection.execute("SET TRANSACTION READ ONLY")
            _require_writer(connection)
        if build_lab_document_provider_from_env() is None:
            raise RuntimeError("机构报告识别模型未配置")
        from . import lab_dispatch_health, lab_source_handoff

        def readiness():
            try:
                with connect() as connection:
                    connection.row_factory = dict_row
                    connection.execute("SET TRANSACTION READ ONLY")
                    _require_writer(connection)
                provider = build_lab_document_provider_from_env()
                if provider is None:
                    return False
                require_https_trust()
                token = provider.token_loader(provider.key_file)
                return (type(token) is str and bool(token)
                        and all(33 <= ord(char) <= 126 for char in token)
                        and lab_source_handoff.available(source_socket, publisher_uid=publisher))
            except Exception:
                return False

        status_server = lab_dispatch_health.server(Path(os.environ["HUAI_FARM_LAB_STATUS_SOCKET"]),
                                                  client_uid=publisher, readiness=readiness)
        status_thread = threading.Thread(target=status_server.serve_forever, daemon=True)
        status_thread.start()
        stopped = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stopped.set())
        transport = billing_meter.farm_transport()
        try:
            while not stopped.is_set():
                result = run_once(connect, source_socket=source_socket, publisher_uid=publisher,
                                  transport=transport)
                if result["state"] == "UNAVAILABLE":
                    print("机构报告识别暂不可用，请检查交接与回执服务", file=sys.stderr)
                stopped.wait(2)
        finally:
            status_server.shutdown()
            status_server.server_close()
            status_thread.join(timeout=3)
    except Exception:
        print("机构报告识别出口未启动或已停止，请检查专用账号和配置", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
