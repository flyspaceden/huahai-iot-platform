import hashlib
import io
import socket
import struct
import threading
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from PIL import Image

from huahai_iot_farm import lab_source
from huahai_iot_farm import lab_source_handoff as handoff
from huahai_iot_farm.lab_document_pages import PageRenderError
from huahai_iot_farm.lab_document_provider import LabDocumentVisionProvider


@pytest.fixture
def accepted(tmp_path):
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), "white").save(stream, format="PNG")
    raw = stream.getvalue()
    asset = {"asset_id": uuid4(), "sha256": hashlib.sha256(raw).hexdigest(),
             "byte_size": len(raw), "content_type": "image/png"}
    path = tmp_path / str(asset["asset_id"])
    path.write_bytes(raw)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    request = handoff.SourceRequest(organization_id=uuid4(), job_id=uuid4(), accepted_version=1)
    record = {**request.model_dump(), "source_asset_id": asset["asset_id"], "source_sha256": asset["sha256"],
              "byte_size": len(raw), "content_type": "image/png", "evidence_sha256": seal.evidence_sha256,
              "source_evidence": seal.model_dump(mode="json")}
    return tmp_path, raw, path, request, record


def database(record, identity=None):
    queries = []
    identity = identity or {"allowed": True, "rolsuper": False, "rolbypassrls": False}

    class Connection:
        def execute(self, query, params=()):
            queries.append((query, params))
            self.last = query
            return self

        def fetchone(self):
            return identity if "pg_roles" in self.last else record

    @contextmanager
    def connect():
        yield Connection()

    return connect, queries


def test_snapshot_reads_only_matching_accepted_company_source_and_remains_fixed(accepted):
    storage, raw, path, request, record = accepted
    connect, queries = database(record)
    got = handoff.snapshot(connect, storage, request)
    path.write_bytes(b"replaced after handoff")
    assert got.raw == raw
    assert queries[0][0] == "SET TRANSACTION READ ONLY"
    assert queries[-1][1] == (request.organization_id, request.job_id, 1)
    assert "d.current_version=g.accepted_version" in queries[-1][0]
    assert "s.enabled" in queries[-1][0]
    assert not any("business_users" in query or "memberships" in query for query, _ in queries)
    evidence = got.evidence
    evidence["source"]["sha256"] = "0" * 64
    assert got.evidence["source"]["sha256"] == record["source_sha256"]
    with pytest.raises(FrozenInstanceError):
        got.raw = b"changed"
    assert "sha256" not in repr(got)


@pytest.mark.parametrize("identity", [
    {"allowed": False, "rolsuper": False, "rolbypassrls": False},
    {"allowed": True, "rolsuper": True, "rolbypassrls": False},
    {"allowed": True, "rolsuper": False, "rolbypassrls": True},
    {"allowed": True, "rolcreaterole": True},
    {"allowed": True, "rolcreatedb": True},
    {"allowed": True, "rolreplication": True},
    {"allowed": True, "unsafe_membership": True},
])
def test_untrusted_database_identity_does_not_lookup_source(accepted, identity):
    storage, _, _, request, record = accepted
    connect, queries = database(record, identity)
    with pytest.raises(handoff.HandoffUnavailable, match="独立的后台受理身份"):
        handoff.snapshot(connect, storage, request)
    assert len(queries) == 2


@pytest.mark.parametrize("change", ["missing", "sha", "asset", "size", "evidence", "file", "symlink"])
def test_changed_or_unaccepted_source_cannot_be_handed_off(accepted, change):
    storage, _, path, request, record = accepted
    if change == "missing":
        record = None
    elif change == "file":
        path.write_bytes(b"changed source")
    elif change == "symlink":
        other = storage / "other"
        path.rename(other)
        path.symlink_to(other)
    else:
        key = {"sha": "source_sha256", "asset": "source_asset_id", "size": "byte_size",
               "evidence": "evidence_sha256"}[change]
        record[key] = uuid4() if change == "asset" else 1 if change == "size" else "0" * 64
    connect, _ = database(record)
    with pytest.raises((handoff.HandoffUnavailable, PageRenderError)):
        handoff.snapshot(connect, storage, request)


def test_received_copy_uses_existing_render_limits_without_reopening_original(accepted):
    storage, raw, path, request, record = accepted
    connect, _ = database(record)
    source = handoff.snapshot(connect, storage, request)
    provider = LabDocumentVisionProvider(
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        allowed_origin="https://dashscope.aliyuncs.com", model="qwen3-vl-plus",
        key_file="/never-used", approved=True,
        token_loader=lambda *_: pytest.fail("交接和准备不能读取密钥"),
        transport=lambda *_: pytest.fail("交接和准备不能外发"),
    )
    original = provider.prepare(path, source.evidence)
    path.unlink()
    copy = provider.prepare_bytes(source.raw, source.evidence)
    assert copy == original and source.raw == raw


def exchange(monkeypatch, accepted, tmp_path, respond=None, *, client_uid=21002, publisher_uid=21001):
    storage, _, _, request, grant = accepted
    connect, queries = database(grant)
    socket_dir = TemporaryDirectory(prefix="lab-source-", dir="/tmp")
    path = Path(socket_dir.name) / "s"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    errors = []

    def server():
        try:
            with listener, listener.accept()[0] as connection:
                if respond:
                    respond(connection, request, grant)
                else:
                    handoff.handle(connection, egress_uid=21002, connect_factory=connect, storage=storage)
        except (OSError, handoff.HandoffUnavailable) as error:
            errors.append(type(error).__name__)

    monkeypatch.setattr(handoff, "peer_uid", lambda *_: client_uid if threading.current_thread() is thread
                        else publisher_uid)
    thread = threading.Thread(target=server)
    thread.start()
    try:
        return handoff.fetch(path, grant, publisher_uid=21001), queries
    finally:
        thread.join(timeout=3)
        assert not thread.is_alive()
        socket_dir.cleanup()


def test_unix_protocol_cross_checks_received_source_and_keeps_bytes_private(accepted, tmp_path, monkeypatch):
    got, queries = exchange(monkeypatch, accepted, tmp_path)
    assert got.raw == accepted[1] and queries[-1][1] == tuple(accepted[3].model_dump().values())


@pytest.mark.parametrize("side", ["client", "publisher"])
def test_wrong_os_identity_is_refused_before_any_source_read(accepted, tmp_path, monkeypatch, side):
    monkeypatch.setattr(handoff, "snapshot", lambda *_: pytest.fail("身份不符不能读原件"))
    with pytest.raises(handoff.HandoffUnavailable):
        exchange(monkeypatch, accepted, tmp_path, client_uid=999 if side == "client" else 21002,
                 publisher_uid=999 if side == "publisher" else 21001)


@pytest.mark.parametrize("change", ["request", "evidence", "bytes", "truncated", "extra", "oversized"])
def test_client_rejects_mismatched_or_partial_handoff(accepted, tmp_path, monkeypatch, change):
    def respond(connection, request, record):
        handoff._receive_json(connection, 512)
        source = handoff.snapshot(database(record)[0], accepted[0], request)
        header = {"ok": True, **request.model_dump(mode="json"), "evidence": source.evidence}
        raw = source.raw
        if change == "request":
            header["job_id"] = str(uuid4())
        elif change == "evidence":
            header["evidence"]["pages"][0]["text"] = "untrusted"
        elif change == "bytes":
            raw = b"X" * len(raw)
        elif change == "truncated":
            raw = raw[:-1]
        elif change == "extra":
            raw += b"X"
        else:
            connection.sendall(struct.pack("!I", handoff.MAX_OUTPUT_BYTES + 4097))
            return
        handoff._send_json(connection, header)
        connection.sendall(raw)

    with pytest.raises(handoff.HandoffUnavailable):
        exchange(monkeypatch, accepted, tmp_path, respond=respond)


def test_request_cannot_include_arbitrary_paths_or_actor_scope():
    request = {"organization_id": str(uuid4()), "job_id": str(uuid4()), "accepted_version": 1}
    for extra in ({"path": "/private/original"}, {"actor_id": str(uuid4())}, {"accepted_version": True}):
        with pytest.raises(ValueError):
            handoff.SourceRequest.model_validate({**request, **extra})


def test_peer_credentials_are_real_kernel_credentials_when_available():
    if not hasattr(socket, "SO_PEERCRED"):
        pytest.skip("内核身份检查在隔离Linux验收")
    import os

    first, second = socket.socketpair()
    with first, second:
        assert handoff.peer_uid(first) == os.getuid()


def test_platform_without_kernel_peer_credentials_cannot_start(monkeypatch, tmp_path):
    monkeypatch.delattr(handoff.socket, "SO_PEERCRED", raising=False)
    with pytest.raises(handoff.HandoffUnavailable):
        handoff.serve(tmp_path / "source.sock", egress_uid=21002, connect_factory=None, storage=tmp_path)


def test_cli_is_default_off_and_does_not_read_credentials(monkeypatch, capsys):
    from huahai_iot_farm import runtime

    monkeypatch.delenv("HUAI_FARM_LAB_SOURCE_ENABLED", raising=False)
    monkeypatch.setattr(runtime, "protected_file", lambda *_a, **_k: pytest.fail("默认关闭不能读凭据"))
    assert handoff.main() == 1
    assert "原件交接服务未启动" in capsys.readouterr().err


@pytest.mark.parametrize("dsn", [
    b"host=127.0.0.1 port=5432 dbname=local user=huahai_farm_runtime",
    b"host=127.0.0.1 port=5432 dbname=local user=huahai_farm_api password=never-log-this",
    b"host=untrusted.example port=5432 dbname=local user=huahai_farm_api",
])
def test_cli_refuses_wrong_identity_inline_credentials_or_unverified_remote(monkeypatch, capsys, dsn):
    from huahai_iot_farm import runtime

    monkeypatch.setenv("HUAI_FARM_LAB_SOURCE_ENABLED", "true")
    monkeypatch.setattr(runtime, "protected_file", lambda name, **_: dsn if name.endswith("DSN_FILE")
                        else b"synthetic-password")
    monkeypatch.setattr(handoff, "serve", lambda *_a, **_k: pytest.fail("错误配置不得启动交接"))
    assert handoff.main() == 1
    stderr = capsys.readouterr().err
    assert "原件交接服务未启动" in stderr and "never-log-this" not in stderr
