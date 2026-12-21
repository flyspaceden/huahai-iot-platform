"""Dry-run-first provisioning of one fixed, least-privilege sensor DB login.

The caller supplies private password files and an exact database. Existing
accounts/passwords are never overwritten. A SCRAM verifier, not plaintext, is
sent to PostgreSQL. No services are started and no OS accounts are created.
"""

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat

from psycopg import sql

from huahai_iot.runtime import postgres_connection_factory

IDENTITIES = {
    "control": ("huahai_sensor_control_login", "huahai_config_dispatch"),
    "channel": ("huahai_sensor_channel_login", "huahai_worker"),
    "document": ("huahai_sensor_document_login", "huahai_sensor_document_worker"),
    "release": ("huahai_sensor_release_login", "huahai_release_operator"),
    "billing": ("huahai_billing_login", "huahai_billing_service"),
    "camera-intake": ("huahai_camera_intake_login", "huahai_camera_intake"),
    "stock-recognition": ("huahai_stock_recognition_login", "huahai_stock_recognition"),
}


def password_file(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_mode & 0o077
            or (os.geteuid() != 0 and info.st_uid != os.geteuid())
        ):
            raise ValueError("PRIVATE_PASSWORD_REQUIRED")
        value = os.read(descriptor, 513).decode("ascii").strip()
        if not 43 <= len(value) <= 256 or any(ord(c) < 33 or ord(c) > 126 for c in value):
            raise ValueError("PRIVATE_PASSWORD_REQUIRED")
        return value
    finally:
        os.close(descriptor)


def scram(password):
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, 4096)
    stored = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")

    def encode(value):
        return base64.b64encode(value).decode("ascii")

    return "SCRAM-SHA-256$4096:" + encode(salt) + "$" + encode(stored) + ":" + encode(server)


def provision(connection, service, expected_database, password=None, *, apply=False):
    login, group = IDENTITIES[service]
    marker = "huahai-sensor-login-v1:" + service
    with connection.transaction():
        if connection.execute("SELECT current_database()").fetchone()[0] != expected_database:
            raise ValueError("UNEXPECTED_TARGET_DATABASE")
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-sensor-logins-v1',0))")
        base = connection.execute(
            "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
            "FROM pg_roles WHERE rolname=%s",
            (group,),
        ).fetchone()
        if base is None or any(base):
            raise ValueError("REVIEWED_GROUP_ROLE_REQUIRED")
        existing = connection.execute(
            "SELECT rolcanlogin,rolinherit,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
            "FROM pg_roles WHERE rolname=%s",
            (login,),
        ).fetchone()
        if existing:
            owner_marker = connection.execute(
                "SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s", (login,)
            ).fetchone()[0]
            memberships = connection.execute(
                "SELECT parent.rolname,m.admin_option FROM pg_auth_members m "
                "JOIN pg_roles parent ON parent.oid=m.roleid "
                "JOIN pg_roles child ON child.oid=m.member WHERE child.rolname=%s",
                (login,),
            ).fetchall()
            if (
                owner_marker != marker
                or tuple(existing) != (True, True, False, False, False, False, False)
                or memberships != [(group, False)]
            ):
                raise ValueError("EXISTING_LOGIN_CONFLICT")
            can_connect = connection.execute(
                "SELECT has_database_privilege(%s,current_database(),'CONNECT')", (login,)
            ).fetchone()[0]
            if not can_connect:
                if not apply:
                    return {"status": "DATABASE_CONNECT_REQUIRED", "login": login, "role": group}
                connection.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                        sql.Identifier(expected_database), sql.Identifier(login)
                    )
                )
            return {"status": "ALREADY_CONFIGURED", "login": login, "role": group, "credential_tested": False}
        if not apply:
            return {"status": "READY_NOT_APPLIED", "login": login, "role": group}
        if not isinstance(password, str) or not 43 <= len(password) <= 256:
            raise ValueError("PRIVATE_PASSWORD_REQUIRED")
        # This explicit privileged provisioning path does not log a verifier
        # or bind parameters in statement/error logs for its own transaction.
        connection.execute("SET LOCAL log_statement='none'")
        connection.execute("SET LOCAL log_min_error_statement='panic'")
        connection.execute("SET LOCAL log_parameter_max_length_on_error=0")
        connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                "NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(sql.Identifier(login), sql.Literal(scram(password)))
        )
        connection.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(login)))
        connection.execute(
            sql.SQL("COMMENT ON ROLE {} IS {}").format(sql.Identifier(login), sql.Literal(marker))
        )
        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(expected_database), sql.Identifier(login)
            )
        )
        return {"status": "CONFIGURED_NOT_STARTED", "login": login, "role": group, "credential_tested": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=IDENTITIES, required=True)
    for name in ("dsn", "password-file", "expected-database", "service-password-file"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    lock = None
    try:
        password = password_file(args.service_password_file)
        factory = postgres_connection_factory(args.dsn, args.password_file)
        lock = os.open("/run/huahai-aquaculture-release.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise ValueError("UNSAFE_RELEASE_LOCK")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with factory() as connection:
            result = provision(connection, args.service, args.expected_database, password, apply=args.apply)
        print(json.dumps(result))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "SENSOR_LOGIN_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
