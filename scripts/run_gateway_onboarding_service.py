"""Private Unix-socket delivery and control-key preparation. No public listener."""

import argparse
import grp
import json
import os
import signal
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from huahai_iot.gateway_onboarding_service import OnboardingWorker, PrivateDelivery
from huahai_iot.runtime import postgres_connection_factory


def cleanup_socket(path, identity):
    if identity is None:
        return
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino) == identity:
        path.unlink()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--socket", required=True)
    p.add_argument("--socket-group", required=True, help="Existing group shared with the admin service")
    p.add_argument("--mqtt-directory", required=True)
    p.add_argument("--control-directory", required=True)
    p.add_argument(
        "--config-template", action="append", required=True, help="Repeat once per reviewed template"
    )
    args = p.parse_args()
    path = Path(args.socket)
    if (
        not path.is_absolute()
        or not path.parent.is_dir()
        or path.parent.is_symlink()
        or path.parent.stat().st_mode & 0o022
    ):
        raise SystemExit("Socket requires an absolute path and an existing protected parent directory")
    socket_gid = grp.getgrnam(args.socket_group).gr_gid
    connect = postgres_connection_factory(
        os.environ["HUAI_ONBOARDING_POSTGRES_DSN"], os.environ["HUAI_ONBOARDING_POSTGRES_PASSWORD_FILE"]
    )
    worker = OnboardingWorker(connect, control_directory=args.control_directory)
    delivery = PrivateDelivery(
        connect,
        mqtt_directory=args.mqtt_directory,
        control_directory=args.control_directory,
        config_templates=[Path(item).read_text() for item in args.config_template],
    )
    if path.exists() or path.is_symlink():
        raise SystemExit("Socket already exists; operator must verify previous service has stopped")
    stop = threading.Event()

    def terminate(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)

    def work():
        delivery.report_templates()  # 放在后台线程：数据库慢或不可用都不耽误服务启动
        while not stop.is_set():
            try:
                worker.process_once()
            except Exception:
                print("ONBOARDING_WORKER_RETRY", flush=True)
            stop.wait(5)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, *_):
            pass  # No request bodies, delivery tokens or file payloads in logs.

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/delivery" or not 1 <= size <= 1024:
                    raise ValueError("invalid request")
                body = json.loads(self.rfile.read(size))
                result = delivery.deliver(body["session_id"], body["token"])
                raw = json.dumps(result).encode()
                self.send_response(200)
            except Exception:
                raw = b'{"error":"DELIVERY_NOT_ALLOWED"}'
                self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    socket_identity = None
    try:
        os.umask(0o077)
        with Server(str(path), Handler) as server:
            owned = path.lstat()
            socket_identity = (owned.st_dev, owned.st_ino)
            os.chown(path, -1, socket_gid)
            os.chmod(path, 0o660)
            threading.Thread(target=work, daemon=True).start()
            server.serve_forever(poll_interval=1)
    finally:
        stop.set()
        cleanup_socket(path, socket_identity)


if __name__ == "__main__":
    main()
