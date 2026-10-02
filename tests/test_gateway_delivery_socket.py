"""Unix socket ownership cleanup, including two processes racing to bind."""

import importlib.util
import os
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest


def service():
    source = Path(__file__).resolve().parents[1] / "scripts/run_gateway_onboarding_service.py"
    spec = importlib.util.spec_from_file_location("delivery_service", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def socket_root():
    # macOS sun_path is shorter than pytest's nested temporary directory names.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="hhgw-") as directory:
        yield Path(directory)


def test_bind_race_does_not_remove_socket_of_successful_process(tmp_path, socket_root, monkeypatch):
    module = service()
    path = socket_root / "delivery.sock"
    template = tmp_path / "template.py"
    template.write_text("")
    monkeypatch.setenv("HUAI_ONBOARDING_POSTGRES_DSN", "isolated-not-used")
    monkeypatch.setenv("HUAI_ONBOARDING_POSTGRES_PASSWORD_FILE", "isolated-not-used")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "delivery",
            "--socket",
            str(path),
            "--socket-group",
            "test",
            "--mqtt-directory",
            str(tmp_path),
            "--control-directory",
            str(tmp_path),
            "--config-template",
            str(template),
        ],
    )
    monkeypatch.setattr(module.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=os.getgid()))
    monkeypatch.setattr(module, "postgres_connection_factory", lambda *_: None)
    monkeypatch.setattr(module, "OnboardingWorker", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(module, "PrivateDelivery", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(module.signal, "signal", lambda *_: None)
    monkeypatch.setattr(module.os, "umask", lambda *_: None)
    winner = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    class LosingServer:
        def __init__(self, *_):
            winner.bind(str(path))  # Other instance wins after the initial path check.
            winner.listen(1)
            raise OSError("address already in use")

    monkeypatch.setattr(module.socketserver, "UnixStreamServer", LosingServer)
    try:
        with pytest.raises(OSError, match="address already in use"):
            module.main()
        assert path.exists()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(path))
    finally:
        winner.close()


def test_cleanup_only_removes_matching_inode(tmp_path):
    module = service()
    path = tmp_path / "delivery.sock"
    path.write_bytes(b"owned")
    original = path.stat()
    identity = (original.st_dev, original.st_ino)
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"other process")
    replacement.replace(path)
    module.cleanup_socket(path, identity)
    assert path.read_bytes() == b"other process"
    current = path.stat()
    module.cleanup_socket(path, (current.st_dev, current.st_ino))
    assert not path.exists()
