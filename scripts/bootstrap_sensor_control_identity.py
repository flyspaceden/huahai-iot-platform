"""Dry-run-first addition of the isolated MQTT configuration service identity.

Does not rotate or reconnect an existing service client, change default ACLs,
or grant Broker administration. Operate on verified private TLS under the shared lock.
All passwords must already exist in private operator-managed files.
The operator identity must be idle: pause its timer and let any existing run
finish before borrowing its fixed client ID. The target service is not connected.
"""

import argparse
import fcntl
import ipaddress
import json
import os
import socket
import stat

from huahai_iot.mqtt_identity import DynamicSecurityBroker

SERVICE = "huahai-config-control"


def acls(*, diagnostic=True, credential_migration=False):
    entries = [
        {
            "acltype": "publishClientSend",
            "topic": "huahai/control/v1/devices/+/desired",
            "allow": True,
            "priority": 0,
        }
    ]
    channels = ("hello", "ack", "reported", "diagnostic") if diagnostic else ("hello", "ack", "reported")
    for channel in channels:
        for kind in ("subscribePattern", "publishClientReceive"):
            entries.append(
                {
                    "acltype": kind,
                    "topic": f"huahai/control/v1/devices/+/{channel}",
                    "allow": True,
                    "priority": 0,
                }
            )
    if credential_migration:
        entries.append(
            dict(
                acltype="publishClientSend",
                topic="huahai/identity/v1/devices/+/+/result",
                allow=True,
                priority=0,
            )
        )
        for kind in ("subscribePattern", "publishClientReceive"):
            entries.append(
                dict(acltype=kind, topic="huahai/identity/v1/devices/+/+/proof", allow=True, priority=0)
            )
    return entries


def normalized(entries):
    return sorted(
        (item["acltype"], item["topic"], item["allow"], item.get("priority", 0)) for item in entries
    )


def reconcile(broker, password, *, apply=False, credential_migration=False):
    defaults = broker.request("getDefaultACLAccess")["data"]["acls"]
    if (
        len(defaults) != 4
        or any(item.get("allow") is not False for item in defaults)
        or {item.get("acltype") for item in defaults}
        != {"publishClientSend", "publishClientReceive", "subscribe", "unsubscribe"}
    ):
        raise ValueError("BROKER_DEFAULT_DENY_REQUIRED")

    def names(command, field, key):
        return {
            item if isinstance(item, str) else item[key]
            for item in broker.request(command, count=-1)["data"][field]
        }

    role_exists = SERVICE in names("listRoles", "roles", "rolename")
    client_exists = SERVICE in names("listClients", "clients", "username")
    current = (
        set(normalized(broker.request("getRole", rolename=SERVICE)["data"]["role"]["acls"]))
        if role_exists
        else set()
    )
    target_acls = acls(credential_migration=credential_migration)
    desired = set(normalized(target_acls))
    legacy = set(normalized(acls(diagnostic=False)))
    base = set(normalized(acls()))
    if role_exists and current not in (desired, legacy, base):
        raise ValueError("CONTROL_ROLE_CONFLICT")
    if client_exists:
        client = broker.request("getClient", username=SERVICE)["data"]["client"]
        if (
            not role_exists
            or client.get("clientid") != SERVICE
            or client.get("groups", [])
            or client.get("disabled", False)
            or client.get("roles") not in ([{"rolename": SERVICE}], [{"rolename": SERVICE, "priority": 0}])
        ):
            raise ValueError("CONTROL_CLIENT_CONFLICT")
        if current != desired:
            if not apply:
                return {
                    "status": "MIGRATION_ACL_READY_NOT_APPLIED"
                    if credential_migration
                    else "DIAGNOSTIC_ACL_READY_NOT_APPLIED",
                    "credential_unchanged": True,
                }
            try:
                for entry in target_acls:
                    if next(iter(normalized([entry]))) not in current:
                        broker.request("addRoleACL", rolename=SERVICE, **entry)
                actual = set(normalized(broker.request("getRole", rolename=SERVICE)["data"]["role"]["acls"]))
                if actual != desired:
                    raise ValueError("CONTROL_ROLE_CONFLICT")
            except Exception:
                actual = set(normalized(broker.request("getRole", rolename=SERVICE)["data"]["role"]["acls"]))
                for entry in target_acls:
                    value = next(iter(normalized([entry])))
                    if value in actual - current:
                        broker.request(
                            "removeRoleACL", rolename=SERVICE, acltype=entry["acltype"], topic=entry["topic"]
                        )
                raise
            return {
                "status": "MIGRATION_ACL_ENABLED" if credential_migration else "DIAGNOSTIC_ACL_ENABLED",
                "credential_unchanged": True,
            }
        return {"status": "ALREADY_CONFIGURED", "credential_tested": False, "credential_unchanged": True}
    if not apply:
        return {"status": "READY_NOT_APPLIED", "credential_tested": False}
    if not role_exists:
        broker.request("createRole", rolename=SERVICE, acls=target_acls)
    broker.request(
        "createClient", username=SERVICE, clientid=SERVICE, password=password, roles=[{"rolename": SERVICE}]
    )
    result = reconcile(broker, password, apply=True, credential_migration=credential_migration)
    return {**result, "status": "CONFIGURED_NOT_STARTED", "credential_created": True}


def secret(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or (os.geteuid() != 0 and info.st_uid != os.geteuid())
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise ValueError("PRIVATE_PASSWORD_REQUIRED")
        value = os.read(descriptor, 513).decode("ascii").strip()
        if not 43 <= len(value) <= 256 or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise ValueError("PRIVATE_PASSWORD_REQUIRED")
        return value
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--expected-private-address", required=True)
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--credential-migration", action="store_true")
    for name in (
        "ca-file",
        "operator-username",
        "operator-client-id",
        "operator-password-file",
        "service-password-file",
    ):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    lock = broker = None
    try:
        expected = ipaddress.ip_address(args.expected_private_address)
        if (
            not expected.is_private
            or expected.is_unspecified
            or expected.is_multicast
            or expected.is_link_local
        ):
            raise ValueError("PRIVATE_BROKER_REQUIRED")
        addresses = {
            str(ipaddress.ip_address(item[4][0])) for item in socket.getaddrinfo(args.host, args.port)
        }
        if addresses != {str(expected)}:
            raise ValueError("BROKER_PRIVATE_ADDRESS_MISMATCH")
        password = secret(args.service_password_file)
        operator_password = secret(args.operator_password_file)
        if password == operator_password:
            raise ValueError("SERVICE_PASSWORD_MUST_BE_DISTINCT")
        lock = os.open("/run/huahai-aquaculture-release.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise ValueError("UNSAFE_RELEASE_LOCK")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        broker = DynamicSecurityBroker(
            args.host,
            args.port,
            args.ca_file,
            args.operator_username,
            operator_password,
            args.operator_client_id,
        )
        print(
            json.dumps(
                reconcile(broker, password, apply=args.apply, credential_migration=args.credential_migration)
            )
        )
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "CONTROL_IDENTITY_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1
    finally:
        if broker is not None:
            broker.close()
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
