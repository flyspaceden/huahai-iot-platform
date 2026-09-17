"""Explicit one-node rollout under the existing shared release lock. Dry-run default."""

import argparse
import fcntl
import json
import os
import stat

from huahai_iot.control_acl import enable_device_control
from huahai_iot.mqtt_identity import DynamicSecurityBroker
from huahai_iot.runtime import postgres_connection_factory, read_secret_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "dsn",
        "password-file",
        "node",
        "host",
        "ca-file",
        "username",
        "client-id",
        "broker-password-file",
    ):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    lock = broker = None
    try:
        lock = os.open("/run/huahai-aquaculture-release.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise ValueError("unsafe release lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        factory = postgres_connection_factory(args.dsn, args.password_file)
        with factory() as connection:
            # Shared fixed RPC checks source policy, DEVICE admission and
            # revocation, not just the existence of a working broker login.
            identity = connection.execute(
                "SELECT service_rpc.sensor_control_require_identity(%s)", (args.node,)
            ).fetchone()
            row = connection.execute(
                """SELECT i.gateway_id,i.username,i.client_id,i.credential_version
                FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
                JOIN iot.stations s ON s.station_id=g.station_id
                JOIN iot.organizations o ON o.organization_id=s.organization_id
                WHERE i.node_id=%s AND g.node_id=i.node_id AND i.status='ACTIVE'
                  AND i.sync_status='SYNCED' AND i.expires_at>now() AND g.auth_status='ACTIVE'
                  AND s.status='ACTIVE' AND o.status='ACTIVE' FOR SHARE OF i,g,s,o""",
                (args.node,),
            ).fetchone()
            if row is None or identity is None or row[0] != identity[0]:
                raise ValueError("target identity not active")
            broker = DynamicSecurityBroker(
                args.host,
                8883,
                args.ca_file,
                args.username,
                read_secret_file(args.broker_password_file, label="Broker control"),
                args.client_id,
            )
            result = enable_device_control(
                broker,
                gateway_id=row[0],
                node_id=args.node,
                username=row[1],
                client_id=row[2],
                credential_version=row[3],
                apply=args.apply,
            )
        print(json.dumps(result))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "CONTROL_ACL_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1
    finally:
        if broker is not None:
            broker.close()
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
