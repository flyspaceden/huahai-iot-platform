"""独立出口的本机原件交接；不发模型请求，不开放媒体目录或普通用户接口。"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import socketserver
import stat
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot.mqtt_payload_adapter import _reject_constant, _unique_object

from .lab_document_evidence import MAX_OUTPUT_BYTES
from .lab_document_pages import _plan, _read_source
from .lab_models import SourceEvidence
from .lab_source import read_evidence


class HandoffUnavailable(RuntimeError):
    """只返回固定中文错误，不暴露路径、数据库连接或原件内容。"""


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    organization_id: UUID
    job_id: UUID
    accepted_version: int = Field(strict=True, ge=1)


@dataclass(frozen=True)
class SourceSnapshot:
    raw: bytes = field(repr=False)
    evidence_json: bytes = field(repr=False)

    @property
    def evidence(self):
        return _json(self.evidence_json)


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def require_source_identity(connection):
    identity = connection.execute(
        "SELECT coalesce(pg_has_role(session_user,"
        "to_regrole('huahai_lab_api_authority'),'MEMBER'),false) "
        "AND to_regclass('farm.lab_dispatch_authorizations') IS NOT NULL "
        "AND has_table_privilege(current_user,to_regclass('farm.lab_dispatch_authorizations'),'SELECT') "
        "AS allowed,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb,rolreplication,"
        "EXISTS(SELECT 1 FROM pg_roles elevated WHERE elevated.rolname<>session_user "
        "AND (elevated.rolsuper OR elevated.rolbypassrls OR elevated.rolcreaterole "
        "OR elevated.rolcreatedb OR elevated.rolreplication OR elevated.rolname IN "
        "('pg_read_all_data','pg_write_all_data','pg_read_server_files',"
        "'pg_write_server_files','pg_execute_server_program')) "
        "AND pg_has_role(session_user,elevated.oid,'MEMBER')) AS unsafe_membership "
        "FROM pg_roles WHERE rolname=session_user"
    ).fetchone()
    if not identity or not identity["allowed"] or any(identity.get(key) for key in (
        "rolsuper", "rolbypassrls", "rolcreaterole", "rolcreatedb", "rolreplication", "unsafe_membership",
    )):
        raise HandoffUnavailable("原件交接须使用独立的后台受理身份")


def snapshot(connect_factory, storage: Path, request: SourceRequest):
    """仅依据独立后台已受理的当前版本取源，不按上传者的后续在职状态取消公司任务。"""
    with connect_factory() as connection:
        connection.row_factory = dict_row
        connection.execute("SET TRANSACTION READ ONLY")
        require_source_identity(connection)
        connection.execute("SELECT set_config('farm.organization_id',%s,true)",
                           (str(request.organization_id),))
        record = connection.execute(
            "SELECT g.*,j.source_evidence FROM farm.lab_dispatch_authorizations g "
            "JOIN farm.lab_extraction_jobs j USING(organization_id,job_id) "
            "JOIN farm.lab_documents d ON d.organization_id=g.organization_id "
            "AND d.document_id=g.document_id "
            "JOIN farm.lab_document_versions v ON v.organization_id=g.organization_id "
            "AND v.document_id=g.document_id AND v.version=g.accepted_version "
            "JOIN farm.media_assets a ON a.organization_id=g.organization_id "
            "AND a.asset_id=g.source_asset_id "
            "JOIN farm.lab_external_settings s ON s.organization_id=g.organization_id AND s.enabled "
            "JOIN iot.organizations o ON o.organization_id=g.organization_id AND o.status='ACTIVE' "
            "WHERE g.organization_id=%s AND g.job_id=%s AND g.accepted_version=%s "
            "AND d.status='ACTIVE' AND d.current_version=g.accepted_version "
            "AND j.status='PENDING' AND j.document_id=g.document_id AND j.target_version=g.accepted_version "
            "AND j.source_generation=g.source_generation AND j.source_asset_id=g.source_asset_id "
            "AND j.source_sha256=g.source_sha256 AND j.byte_size=g.byte_size "
            "AND j.content_type=g.content_type "
            "AND j.source_evidence->>'evidence_sha256'=g.evidence_sha256 "
            "AND j.source_evidence->>'state'='VISUAL_REQUIRED' "
            "AND v.payload->'source'->>'generation'=g.source_generation::text "
            "AND v.payload->'source'->>'asset_id'=g.source_asset_id::text "
            "AND v.payload->'source'->>'sha256'=g.source_sha256 "
            "AND v.payload->'source'->>'evidence_sha256'=g.evidence_sha256 "
            "AND a.upload_state='VERIFIED' AND a.upload_purpose='LAB_REPORT' "
            "AND a.sha256=g.source_sha256 AND a.byte_size=g.byte_size AND a.content_type=g.content_type",
            (request.organization_id, request.job_id, request.accepted_version),
        ).fetchone()
        if record is None:
            raise HandoffUnavailable("原件尚未受理、已变化或公司图片识别已暂停")
        seal = SourceEvidence.model_validate(record["source_evidence"])
        if (seal.asset_id != record["source_asset_id"] or seal.source_sha256 != record["source_sha256"]
                or seal.byte_size != record["byte_size"] or seal.content_type != record["content_type"]
                or seal.evidence_sha256 != record["evidence_sha256"]):
            raise HandoffUnavailable("原件证据与受理记录不一致")
        evidence = read_evidence(storage, seal)
        raw = _read_source(storage / str(seal.asset_id), evidence["source"])
        # 固定字节交接；源文件此后变化不会改变已经生成的副本。
        return SourceSnapshot(raw, _canonical(evidence))


def peer_uid(connection):
    if not hasattr(socket, "SO_PEERCRED"):
        raise HandoffUnavailable("本机原件交接需要支持进程身份校验的系统")
    return struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def _receive(connection, size):
    parts = bytearray()
    while len(parts) < size:
        chunk = connection.recv(min(size - len(parts), 65536))
        if not chunk:
            raise HandoffUnavailable("原件交接未完整返回，请稍后核对")
        parts.extend(chunk)
    return bytes(parts)


def _receive_json(connection, maximum):
    size = struct.unpack("!I", _receive(connection, 4))[0]
    if not 0 < size <= maximum:
        raise HandoffUnavailable("原件交接内容超过限额")
    return _json(_receive(connection, size))


def _send_json(connection, value):
    raw = _canonical(value)
    connection.sendall(struct.pack("!I", len(raw)) + raw)


def handle(connection, *, egress_uid, connect_factory, storage):
    connection.settimeout(15)
    try:
        if peer_uid(connection) != egress_uid:
            raise HandoffUnavailable("当前进程无原件交接权限")
        message = _receive_json(connection, 512)
        if type(message) is dict and message == {"check": True} and type(message["check"]) is bool:
            with connect_factory() as database:
                database.row_factory = dict_row
                database.execute("SET TRANSACTION READ ONLY")
                require_source_identity(database)
            _send_json(connection, {"ok": True})
            return
        request = SourceRequest.model_validate(message)
        source = snapshot(connect_factory, storage, request)
        header = {"ok": True, **request.model_dump(mode="json"), "evidence": source.evidence}
    except Exception:
        _send_json(connection, {"ok": False, "message": "原件暂不能交接，请核对资料及公司识别设置"})
        return
    # 发送开始后出错只中断连接，不能追加一份错误消息冒充剩余的原件字节。
    _send_json(connection, header)
    connection.sendall(source.raw)


def available(socket_path: Path, *, publisher_uid):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(str(socket_path))
            if peer_uid(connection) != publisher_uid:
                return False
            _send_json(connection, {"check": True})
            result = _receive_json(connection, 128)
            return (type(result) is dict and set(result) == {"ok"} and result["ok"] is True
                    and not connection.recv(1))
    except Exception:
        return False


def fetch(socket_path: Path, grant, *, publisher_uid):
    """grant 必须来自独立数据库只读队列，不能接受普通worker提交的范围或路径。"""
    request = SourceRequest.model_validate({key: grant[key] for key in SourceRequest.model_fields})
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(15)
        try:
            connection.connect(str(socket_path))
            if peer_uid(connection) != publisher_uid:
                raise HandoffUnavailable("原件交接服务身份不匹配")
            _send_json(connection, request.model_dump(mode="json"))
            header = _receive_json(connection, MAX_OUTPUT_BYTES + 4096)
            if (type(header) is not dict or set(header) != {"ok", "evidence", *SourceRequest.model_fields}
                    or header["ok"] is not True
                    or any(header[key] != value for key, value in request.model_dump(mode="json").items())):
                raise HandoffUnavailable("原件暂不能交接，请核对资料及公司识别设置")
            evidence = header["evidence"]
            evidence_json = _canonical(evidence)
            expected = {"sha256": grant["source_sha256"], "byte_size": grant["byte_size"],
                        "content_type": grant["content_type"]}
            _plan(evidence)
            if (evidence["source"] != expected or evidence["state"] != "VISUAL_REQUIRED"
                    or hashlib.sha256(evidence_json).hexdigest() != grant["evidence_sha256"]):
                raise HandoffUnavailable("交接证据与受理记录不一致")
            raw = _receive(connection, expected["byte_size"])
            if connection.recv(1) or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
                raise HandoffUnavailable("交接原件与受理记录不一致")
            return SourceSnapshot(raw, evidence_json)
        except (OSError, ValueError, KeyError, TypeError):
            raise HandoffUnavailable("原件交接未完成，请稍后核对") from None


def serve(socket_path: Path, *, egress_uid, connect_factory, storage):
    """同机专用Unix套接字；目录由部署预建，不清理或覆盖已存在的套接字。"""
    if (not hasattr(socket, "SO_PEERCRED") or type(egress_uid) is not int
            or egress_uid <= 0 or os.geteuid() == 0 or egress_uid == os.geteuid()):
        raise HandoffUnavailable("原件交接须由与识别出口不同的非管理员系统账号运行")
    storage, socket_path = Path(storage), Path(socket_path)
    info = storage.lstat()
    parent = socket_path.parent.lstat()
    if (not storage.is_absolute() or storage.resolve() != storage or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
            or not socket_path.is_absolute() or socket_path.parent.resolve() != socket_path.parent
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022):
        raise HandoffUnavailable("原件目录或交接目录权限不安全")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            handle(self.request, egress_uid=egress_uid, connect_factory=connect_factory, storage=storage)

    class Server(socketserver.UnixStreamServer):
        def handle_error(self, request, client_address):
            print("原件交接连接已中断，请稍后核对", file=sys.stderr)

    # 单连接有界处理，不把整个媒体目录授予出口账号。
    with Server(str(socket_path), Handler) as server:
        socket_path.chmod(0o660)
        server.serve_forever(poll_interval=0.5)


def main():
    import psycopg

    from .runtime import protected_file

    try:
        if os.getenv("HUAI_FARM_LAB_SOURCE_ENABLED", "false") != "true":
            raise HandoffUnavailable("原件交接服务尚未启用")
        dsn = protected_file("HUAI_FARM_POSTGRES_DSN_FILE", maximum_bytes=4096).decode().strip()
        password = protected_file(
            "HUAI_FARM_POSTGRES_PASSWORD_FILE", maximum_bytes=4096,
        ).decode().rstrip("\r\n")
        settings = psycopg.conninfo.conninfo_to_dict(dsn)
        if (settings.get("user") != "huahai_farm_api"
                or any(not settings.get(key) for key in ("host", "port", "dbname"))
                or any(settings.get(key) for key in (
                    "password", "passfile", "hostaddr", "service", "servicefile", "options"))
                or any(os.getenv(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
                or any("," in settings[key] for key in ("host", "port"))
                or settings["dbname"].startswith(("postgres://", "postgresql://"))
                or settings["host"] not in {"127.0.0.1", "localhost", "::1"}
                and settings.get("sslmode") != "verify-full"
                or not password or "\n" in password or "\r" in password):
            raise HandoffUnavailable("原件交接数据库身份或连接配置无效")

        def connect():
            return psycopg.connect(dsn, password=password, autocommit=False, connect_timeout=3)

        serve(Path(os.environ["HUAI_FARM_LAB_SOURCE_SOCKET"]),
              egress_uid=int(os.environ["HUAI_FARM_LAB_EGRESS_UID"]), connect_factory=connect,
              storage=Path(os.environ["HUAI_FARM_PRIVATE_STORAGE_ROOT"]))
    except Exception:
        print("原件交接服务未启动或已停止，请检查专用账号、目录及数据库配置", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
