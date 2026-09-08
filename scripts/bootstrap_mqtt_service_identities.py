#!/usr/bin/env python3
"""Bootstrap three isolated service identities on an existing loopback TLS Broker.

Never creates a container, opens a public listener, deletes identities, or changes
an existing role/password. All secret inputs are read from restricted files.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
from contextlib import suppress
from pathlib import Path

from huahai_iot.mqtt_identity import DynamicSecurityBroker

BOOTSTRAP = "huahai-mqtt-bootstrap"
SERVICES = ("huahai-mqtt-ingest", "huahai-mqtt-provision", "huahai-mqtt-expiry")
DEFAULT_ACLS = ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
CONTROL = "$CONTROL/dynamic-security/v1"


class ServiceBootstrapError(RuntimeError):
    """Only fixed non-secret error codes leave this script."""


def service_acls(username):
    if username == SERVICES[0]:
        entries = [
            ("subscribePattern", "huahai/v1/devices/+/telemetry"),
            ("publishClientReceive", "huahai/v1/devices/+/telemetry"),
            ("publishClientSend", "huahai/v1/devices/+/receipts"),
        ]
    elif username in SERVICES[1:]:
        entries = [
            ("publishClientSend", CONTROL),
            ("subscribeLiteral", CONTROL + "/response"),
            ("publishClientReceive", CONTROL + "/response"),
        ]
    else:
        raise ServiceBootstrapError("UNKNOWN_SERVICE")
    return [{"acltype": kind, "topic": topic, "allow": True, "priority": 0} for kind, topic in entries]


def _password(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                or info.st_uid not in (0, os.geteuid())
                or info.st_nlink != 1
            ):
                raise ServiceBootstrapError("UNSAFE_PASSWORD_FILE")
            data = stream.read(1025)
        value = data.decode("ascii").removesuffix("\n")
        if not 32 <= len(value) <= 512 or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise ServiceBootstrapError("INVALID_SERVICE_PASSWORD")
        return value
    except (OSError, UnicodeError):
        raise ServiceBootstrapError("UNREADABLE_PASSWORD_FILE") from None


def _names(items, key):
    names = [item if isinstance(item, str) else item[key] for item in items]
    if len(names) != len(set(names)):
        raise ServiceBootstrapError("AMBIGUOUS_BROKER_INVENTORY")
    return set(names)


def _acl_values(entries):
    result = []
    for entry in entries:
        if set(entry) - {"acltype", "topic", "allow", "priority"}:
            raise ServiceBootstrapError("ROLE_CONFLICT")
        if type(entry["allow"]) is not bool or type(entry.get("priority", 0)) is not int:
            raise ServiceBootstrapError("ROLE_CONFLICT")
        result.append((entry["acltype"], entry["topic"], entry["allow"], entry.get("priority", 0)))
    return sorted(result)


def _verify_role(broker, username):
    role = broker.request("getRole", rolename=username)["data"]["role"]
    if role.get("rolename") != username or _acl_values(role.get("acls", [])) != _acl_values(
        service_acls(username)
    ):
        raise ServiceBootstrapError("ROLE_CONFLICT")


def _verify_client(broker, username):
    client = broker.request("getClient", username=username)["data"]["client"]
    if (
        client.get("username") != username
        or client.get("clientid") != username
        or client.get("groups", [])
        or client.get("disabled", False)
        or client.get("roles") not in ([{"rolename": username}], [{"rolename": username, "priority": 0}])
    ):
        raise ServiceBootstrapError("CLIENT_CONFLICT")


def _defaults(broker):
    acls = broker.request("getDefaultACLAccess")["data"]["acls"]
    if (
        len(acls) != 4
        or {a["acltype"] for a in acls} != set(DEFAULT_ACLS)
        or any(a.get("allow") is not False for a in acls)
    ):
        raise ServiceBootstrapError("DEFAULT_ACLS_NOT_DENY_ALL")


def bootstrap_services(host, port, ca_file, password_files, *, broker_factory=DynamicSecurityBroker):
    if host not in ("localhost", "127.0.0.1") or type(port) is not int or not 1 <= port <= 65535:
        raise ServiceBootstrapError("LOOPBACK_BROKER_REQUIRED")
    if set(password_files) != {BOOTSTRAP, *SERVICES}:
        raise ServiceBootstrapError("FOUR_PASSWORD_FILES_REQUIRED")
    passwords = {name: _password(path) for name, path in password_files.items()}
    if len(set(passwords.values())) != 4:
        raise ServiceBootstrapError("SERVICE_PASSWORDS_MUST_DIFFER")
    connections = []
    try:

        def connect(username):
            connection = broker_factory(host, port, ca_file, username, passwords[username], username)
            connections.append(connection)
            return connection

        # Completed runs disable bootstrap. On a rerun the provision identity may
        # inspect exact existing state, but may never replace roles or passwords.
        try:
            admin = connect(BOOTSTRAP)
            admin_username = BOOTSTRAP
        except Exception:
            admin = connect(SERVICES[1])
            admin_username = SERVICES[1]
        clients = _names(admin.request("listClients", count=-1)["data"]["clients"], "username")
        roles = _names(admin.request("listRoles", count=-1)["data"]["roles"], "rolename")
        groups = admin.request("listGroups", count=-1)["data"]["groups"]
        if clients - {BOOTSTRAP, *SERVICES} or roles - {"admin", *SERVICES} or groups:
            raise ServiceBootstrapError("UNKNOWN_EXISTING_BROKER_IDENTITIES")
        if BOOTSTRAP not in clients or "admin" not in roles:
            raise ServiceBootstrapError("BOOTSTRAP_IDENTITY_MISSING")
        # Check every pre-existing service before mutating anything.
        for username in SERVICES:
            if username in roles:
                _verify_role(admin, username)
            if username in clients:
                if username not in roles:
                    raise ServiceBootstrapError("CLIENT_CONFLICT")
                _verify_client(admin, username)
        admin.request(
            "setDefaultACLAccess", acls=[{"acltype": kind, "allow": False} for kind in DEFAULT_ACLS]
        )
        _defaults(admin)
        for username in SERVICES:
            if username not in roles:
                admin.request("createRole", rolename=username, acls=service_acls(username))
            _verify_role(admin, username)
            if username not in clients:
                admin.request(
                    "createClient",
                    username=username,
                    clientid=username,
                    password=passwords[username],
                    roles=[{"rolename": username, "priority": 0}],
                )
            _verify_client(admin, username)
            if username != admin_username:
                admin.verify_login(username, passwords[username], username)
        provision = connect(SERVICES[1])
        expiry = connect(SERVICES[2])
        _defaults(provision)
        _defaults(expiry)
        for username in SERVICES:
            _verify_role(provision, username)
            _verify_client(provision, username)
        # Use the NEW provision connection so disabling bootstrap cannot kill
        # the requester before its command response is received.
        provision.request("disableClient", username=BOOTSTRAP)
        bootstrap = provision.request("getClient", username=BOOTSTRAP)["data"]["client"]
        if bootstrap.get("disabled") is not True:
            raise ServiceBootstrapError("BOOTSTRAP_DISABLE_NOT_VERIFIED")
        return {"status": "VERIFIED", "services": list(SERVICES), "bootstrap_disabled": True}
    except ServiceBootstrapError:
        raise
    except Exception:
        raise ServiceBootstrapError("BROKER_SERVICE_BOOTSTRAP_FAILED") from None
    finally:
        for connection in reversed(connections):
            with suppress(Exception):
                connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=["localhost", "127.0.0.1"], default="localhost")
    parser.add_argument("--port", type=int, default=18883)
    parser.add_argument("--ca-file", type=Path, required=True)
    for name in ("bootstrap", "ingest", "provision", "expiry"):
        parser.add_argument("--" + name + "-password-file", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.port != 18883:
        print(json.dumps({"error": "FIXED_LOOPBACK_PORT_REQUIRED"}))
        return 1
    files = {
        "huahai-mqtt-" + name: getattr(args, name + "_password_file")
        for name in ("bootstrap", "ingest", "provision", "expiry")
    }
    try:
        print(json.dumps(bootstrap_services(args.host, args.port, args.ca_file, files)))
        return 0
    except ServiceBootstrapError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
