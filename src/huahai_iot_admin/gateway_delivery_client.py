"""Admin-to-private-service Unix socket client; no filesystem secret access."""

import http.client
import json
import socket


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=15)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class GatewayDeliveryClient:
    def __init__(self, path):
        self.path = path

    def deliver(self, session, token):
        conn = UnixConnection(self.path)
        try:
            conn.request(
                "POST",
                "/delivery",
                json.dumps({"session_id": session, "token": token}),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            raw = response.read(600001)
            if response.status != 200 or len(raw) > 600000:
                raise ValueError("PRIVATE_DELIVERY_UNAVAILABLE")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError("PRIVATE_DELIVERY_INVALID")
            return value
        finally:
            conn.close()
