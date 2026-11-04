"""Explicit IAM fixtures for the task-only database, never application startup."""
import base64
import json
import secrets
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from huahai_iot_admin.security import hash_admin_password
from huahai_iot_farm.local_fixture import LOCAL_IDS, LOCAL_PROFILES


def prepare_local_admin(connection, private: Path):
    if connection.info.dbname != "huahai_farm_local_20261015":
        raise RuntimeError("IAM fixture refuses any other database")
    path = private / "local-admin.json"
    if path.exists():
        settings = json.loads(path.read_text())
    else:
        settings = {"database_password": secrets.token_hex(32), "totp_key": secrets.token_hex(32), "profiles": {}}
        for number, (profile, role) in enumerate([
            ("platform", "PLATFORM_SUPER_ADMIN"), ("owner", "ORG_ADMIN"),
            ("viewer", "VIEWER"), ("screen", "VIEWER"), ("other_owner", "ORG_ADMIN"),
        ], 1):
            settings["profiles"][profile] = {
                "user_id": f"91000000-0000-4000-8000-{number:012d}",
                "login_name": "local-farm-" + profile,
                "password": secrets.token_urlsafe(24), "role": role,
                "totp_secret": base64.b32encode(secrets.token_bytes(20)).decode(),
            }
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2))
        path.chmod(0o600)
    connection.execute(psycopg.sql.SQL("ALTER ROLE huahai_admin_login LOGIN PASSWORD {}")
                       .format(psycopg.sql.Literal(settings["database_password"])))
    connection.execute("ALTER ROLE huahai_admin_login NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS")
    ids = LOCAL_IDS
    for profile, account in settings["profiles"].items():
        uid = account["user_id"]
        connection.execute("""INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status)
            VALUES(%s,%s,%s,%s,'ACTIVE','ENROLLED') ON CONFLICT DO NOTHING""",
            (uid, account["login_name"], "隔离本地 " + profile, hash_admin_password(account["password"])))
        if not connection.execute("SELECT 1 FROM iam.admin_mfa_credentials WHERE user_id=%s", (uid,)).fetchone():
            connection.execute("""INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at)
                VALUES(%s,public.pgp_sym_encrypt(%s,%s),'farm-local',now())""",
                (uid, account["totp_secret"], settings["totp_key"]))
        if not connection.execute("SELECT 1 FROM iam.user_roles WHERE user_id=%s", (uid,)).fetchone():
            connection.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                               (uid, account["role"]))
        organizations = [] if profile == "platform" else [ids["other_organization_id"]] if profile == "other_owner" else [ids["organization_id"]]
        for org in organizations:
            if not connection.execute("SELECT 1 FROM iam.user_organization_scopes WHERE user_id=%s AND organization_id=%s", (uid, org)).fetchone():
                connection.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org))
        if profile == "screen":
            connection.execute("""INSERT INTO iam.function_permission_sets(user_id,organization_id,version,grants,surface_mode,updated_by)
                VALUES(%s,%s,1,%s,'SCREEN_ONLY',%s) ON CONFLICT DO NOTHING""",
                (uid, ids["organization_id"], Jsonb([]), settings["profiles"]["owner"]["user_id"]))
        if profile in {"owner", "other_owner"}:
            company = ids["organization_id"] if profile == "owner" else ids["other_organization_id"]
            connection.execute("""INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by)
                VALUES(%s,%s,'ACTIVE',%s) ON CONFLICT DO NOTHING""",
                (company, uid, settings["profiles"]["platform"]["user_id"]))
        business_id = {"owner": LOCAL_PROFILES["admin"], "viewer": LOCAL_PROFILES["farmer"]}.get(profile)
        if business_id is None:
            business_id = uid
            connection.execute("INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                               (business_id, "隔离IAM " + profile, uid))
        else:
            connection.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (uid, business_id))
    dsn_path = private / "admin-dsn"
    dsn_path.write_text(psycopg.conninfo.make_conninfo(host="127.0.0.1", port="55461",
        dbname="huahai_farm_local_20261015", user="huahai_admin_login", password=settings["database_password"]))
    dsn_path.chmod(0o600)
    print("Prepared isolated IAM profiles; credentials remain in the private local-admin.json file.")
