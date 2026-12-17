"""One-shot expiry reconciliation for a dedicated local/systemd timer.

每轮：先给快到期、最近联系过的盒子续一年，再停掉到期的，最后把到期后又延长的账号重新启用。
Does not create credentials, grant approvals or enable new devices.
"""

from __future__ import annotations

import argparse
import json
import os

from .mqtt_identity import DynamicSecurityBroker, MqttIdentityLifecycle
from .runtime import postgres_connection_factory, read_secret_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--ca-file", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--password-file", required=True)
    args = parser.parse_args()
    dsn = os.getenv("HUAI_MQTT_PROVISIONER_DSN", "")
    password_file = os.getenv("HUAI_MQTT_PROVISIONER_PASSWORD_FILE")
    broker = None
    try:
        connect = postgres_connection_factory(dsn, password_file)
        # 续期只动数据库，放在连 MQTT 服务器之前：服务器连不上也不耽误续；续失败也不耽误下面处理到期
        try:
            renewed, failed = MqttIdentityLifecycle(connect, None).renew()
        except Exception:
            renewed, failed = [], ["renew"]
        password = read_secret_file(args.password_file, label="MQTT provisioning")
        broker = DynamicSecurityBroker(
            args.host, args.port, args.ca_file, args.username, password, args.client_id
        )
        lifecycle = MqttIdentityLifecycle(connect, broker)
        failed += lifecycle.expire()
        failed += lifecycle.enable_recovered()
        print(
            json.dumps(
                {"operation": "mqtt_expiry", "failed_count": len(failed), "renewed_count": len(renewed)}
            )
        )
        return 1 if failed else 0
    except Exception:
        print(json.dumps({"operation": "mqtt_expiry", "status": "unavailable"}))
        return 1
    finally:
        if broker is not None:
            broker.close()


if __name__ == "__main__":
    raise SystemExit(main())
