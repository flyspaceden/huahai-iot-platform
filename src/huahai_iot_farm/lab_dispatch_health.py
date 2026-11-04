"""只允许后台系统账号查询独立出口状态；不接收公司或模型发送指令。"""

import os
import socket
import socketserver
import stat
import sys
from pathlib import Path

from .lab_source_handoff import _receive_json, _send_json, peer_uid


def available(socket_path: Path, *, expected_uid):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(str(socket_path))
            if peer_uid(connection) != expected_uid:
                return False
            _send_json(connection, {"check": True})
            result = _receive_json(connection, 128)
            return type(result) is dict and set(result) == {"ready"} and result["ready"] is True
    except Exception:
        return False


def handle(connection, *, client_uid, readiness):
    connection.settimeout(3)
    ready = False
    try:
        if peer_uid(connection) == client_uid:
            message = _receive_json(connection, 128)
            if (type(message) is dict and message == {"check": True}
                    and type(message["check"]) is bool):
                ready = readiness() is True
    except Exception:
        pass
    _send_json(connection, {"ready": ready})


def server(socket_path: Path, *, client_uid, readiness):
    socket_path = Path(socket_path)
    parent = socket_path.parent.lstat()
    if (not hasattr(socket, "SO_PEERCRED") or os.geteuid() == 0 or type(client_uid) is not int
            or client_uid <= 0 or client_uid == os.geteuid() or not socket_path.is_absolute()
            or socket_path.parent.resolve() != socket_path.parent or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o022):
        raise RuntimeError("出口状态服务须使用独立系统账号和受保护的本机目录")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            handle(self.request, client_uid=client_uid, readiness=readiness)

    class Server(socketserver.UnixStreamServer):
        def handle_error(self, request, address):
            print("识别出口状态暂不可读取", file=sys.stderr)

    result = Server(str(socket_path), Handler)
    socket_path.chmod(0o660)
    return result
