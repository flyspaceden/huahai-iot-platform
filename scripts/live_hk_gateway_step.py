"""Scoped operator steps using normal admin login; never prints credentials.

Default is read-only inspection. Explicit flags select one supported operation.
This script does not alter vendor firmware, identity, private config or queues.
"""

import argparse
import contextlib
import http.cookiejar
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from uuid import UUID, uuid4

ORIGIN = "https://iot-admin.huahainongke.com"
BASE = ORIGIN + "/api/iot/admin/v1"
GATEWAY = "365aab14-1781-4dfe-9a8a-ea06abe81923"
PACKAGE = "5cbd343698d33847f1439369c19747f4c95f9b1243b527d61db00f5a4492420b"


class Admin:
    csrf = None

    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def call(self, path, body=None, *, key=None):
        headers = {"Origin": ORIGIN, "Accept": "application/json"}
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(
            BASE + path, headers=headers, data=None if body is None else json.dumps(body).encode()
        )
        with self.opener.open(request, timeout=15) as response:
            return json.load(response)["data"]

    def login(self):
        book = Path("/Users/jamesheden/Desktop/华海农业物联网/华海物联网密码本.md").read_text()
        section = book.split("### 管理后台登录凭据", 1)[1].split("## 5.", 1)[0]

        def field(name):
            return re.search(r"^- " + name + r"[：:]\s*(.+)$", section, re.M).group(1).strip().strip("`* ")

        login = self.call("/auth/login", {
            "login_name": field("登录账号"), "password": field("登录密码"),
        })
        self.csrf = login["csrf_token"]

    def close(self):
        if self.csrf:
            self.call("/auth/logout", {})


def main():
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--upgrade", action="store_true")
    action.add_argument("--read-settings", action="store_true")
    action.add_argument("--address-write", action="store_true")
    action.add_argument("--inspect-request", choices=("diagnostic-reads", "address-changes"))
    parser.add_argument("--isolation-confirmed", action="store_true")
    parser.add_argument("--key")
    parser.add_argument("--request-id")
    args = parser.parse_args()
    api = Admin()
    try:
        api.login()
        app = api.call(f"/gateways/{GATEWAY}/application-state")
        config = api.call(f"/gateways/{GATEWAY}/configuration")
        print("APP", json.dumps({k: app.get(k) for k in (
            "active_version", "desired_version", "deployment_version", "status", "cloud_confirmation",
            "capability_ready", "deployment_id",
        )}))
        print("CONFIG", json.dumps({k: config.get(k) for k in (
            "desired_revision", "reported_revision", "sync_status",
        )}))
        if args.inspect_request:
            identifier = str(UUID(args.request_id))
            result = api.call(f"/gateways/{GATEWAY}/{args.inspect_request}/{identifier}")
            print("REQUEST_RESULT", json.dumps({k: result.get(k) for k in (
                "request_id", "status", "raw_frame_hex", "error_code", "old_address", "new_address",
                "before_hex", "write_echo_hex", "after_hex", "probe_hex", "reconciled_address",
            )}))
            return 0
        if not (args.upgrade or args.read_settings or args.address_write):
            return 0
        body = json.loads(config["payload"])
        assert config["desired_revision"] == config["reported_revision"] == 8
        assert config["sync_status"] == "APPLIED"
        assert not any(d.get("enabled", True) and d["modbus_address"] in (1, 4) for d in body["devices"])
        key = args.key or "hk-20261009-" + str(uuid4())
        if args.upgrade:
            assert app["status"] == "HEALTHY" and app["active_version"] == "1.1.0"
            assert app["capability_ready"] is True and app["deployment_version"] == 0
            releases = api.call("/gateway-app-releases")
            assert any(r["version"] == "1.1.1" and r["package_sha256"] == PACKAGE for r in releases)
            result = api.call("/gateway-app-deployments", {
                "gateway_id": GATEWAY, "release_version": "1.1.1", "expected_version": 0,
            }, key=key)
            print("UPGRADE_TARGET", json.dumps({k: result.get(k) for k in (
                "deployment_id", "gateway_id", "status", "deployment_version", "release_version",
            )}), "KEY", key)
        elif args.read_settings:
            identifier = str(UUID(args.request_id)) if args.request_id else str(uuid4())
            print("READ_ONLY_ID", identifier)
            result = api.call(f"/gateways/{GATEWAY}/diagnostic-reads", {
                "request_id": identifier, "bus_id": "rs485-1", "address": 1,
                "function": 3, "start": 10, "count": 2,
            })
            print("READ_ONLY_REQUEST", json.dumps({k: result.get(k) for k in (
                "request_id", "status", "expires_at",
            )}))
        else:
            assert args.isolation_confirmed, "PHYSICAL_ISOLATION_CONFIRMATION_REQUIRED"
            assert app["status"] == "HEALTHY" and app["active_version"] == "1.1.1"
            identifier = str(UUID(args.request_id)) if args.request_id else str(uuid4())
            print("SINGLE_ADDRESS_ID", identifier)
            result = api.call(f"/gateways/{GATEWAY}/address-changes", {
                "request_id": identifier, "bus_id": "rs485-1", "profile_id": "HK_TH_ID_000A_V1",
                "old_address": 1, "new_address": 4, "isolation_confirmed": True,
            })
            print("SINGLE_ADDRESS_REQUEST", json.dumps({k: result.get(k) for k in (
                "request_id", "status", "expires_at",
            )}))
        return 0
    except urllib.error.HTTPError as error:
        try:
            payload = json.loads(error.read())
            print("HTTP_ERROR", error.code, payload.get("error", {}).get("reason_code"))
        except Exception:
            print("HTTP_ERROR", error.code)
        return 1
    except Exception as error:
        print("STEP_STOPPED", type(error).__name__)
        return 1
    finally:
        with contextlib.suppress(Exception):
            api.close()


if __name__ == "__main__":
    raise SystemExit(main())
