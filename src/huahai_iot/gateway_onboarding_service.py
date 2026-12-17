"""Private local onboarding worker/delivery. Never runs with browser admin credentials."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from .mqtt_identity import ApprovedIdentity, broker_has_client

NODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


def private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or info.st_size > 8192
        ):
            raise ValueError("PRIVATE_FILE_INVALID")
        if info.st_uid != os.geteuid() and os.geteuid() != 0:
            raise ValueError("PRIVATE_FILE_OWNER_INVALID")
        return json.loads(os.read(fd, 8193))
    finally:
        os.close(fd)


def control_key(directory, node, *, create=False):
    if not NODE.fullmatch(node):
        raise ValueError("NODE_INVALID")
    root = Path(directory)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("PRIVATE_DIRECTORY_INVALID")
    if info.st_uid != os.geteuid() and os.geteuid() != 0:
        raise ValueError("PRIVATE_DIRECTORY_OWNER_INVALID")
    path = root / (node + ".key")
    if create and not path.exists():
        fd, name = tempfile.mkstemp(dir=root, prefix=".onboarding-")
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_hex(32))
                stream.flush()
                os.fsync(stream.fileno())
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            with suppress(FileExistsError):
                os.link(name, path, follow_symlinks=False)
        finally:
            os.unlink(name)
        fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        item = os.fstat(fd)
        if (
            not stat.S_ISREG(item.st_mode)
            or item.st_nlink != 1
            or item.st_mode & 0o077
            or item.st_uid != info.st_uid
        ):
            raise ValueError("CONTROL_KEY_FILE_INVALID")
        raw = os.read(fd, 67).strip()
        if not re.fullmatch(rb"[0-9a-f]{64}", raw):
            raise ValueError("CONTROL_KEY_INVALID")
        return raw.decode("ascii")
    finally:
        os.close(fd)


def validate_install_files(files):
    if not isinstance(files, list) or not 1 <= len(files) <= 40:
        raise ValueError("INSTALL_FILES_INVALID")
    seen, size = set(), 0
    for item in files:
        path = item["path"]
        allowed_root = {"main.py", "app_slots.py", "config_store.py", "isrgrootx1.pem"}
        if (
            not isinstance(path, str)
            or path.startswith("/")
            or any(part in ("", ".", "..") for part in path.split("/"))
            or "\\" in path
            or not re.fullmatch(r"[A-Za-z0-9_./-]{1,160}", path)
            or (
                path not in allowed_root
                and not path.startswith(("ed1/support/", "ed1/apps/candidate/"))
                and path != "ed1/manifest.json"
            )
            or path in seen
        ):
            raise ValueError("INSTALL_PATH_INVALID")
        seen.add(path)
        raw = base64.b64decode(item["body_b64"], validate=True)
        if len(raw) != item["size"] or len(raw) > 98304 or hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("INSTALL_FILE_HASH_INVALID")
        size += len(raw)
    if (
        size > 393216
        or not {"main.py", "app_slots.py", "config_store.py", "isrgrootx1.pem", "ed1/manifest.json"} <= seen
    ):
        raise ValueError("INSTALL_PACKAGE_INVALID")
    return files


def install_digest(manifest, files):
    bound = {
        "files": sorted(
            ({"path": f["path"], "size": f["size"], "sha256": f["sha256"]} for f in files),
            key=lambda f: f["path"],
        ),
        "package_sha256": manifest["package_sha256"],
        "template_sha256": manifest["template_sha256"],
        "allowed_factory_main_sha256": manifest.get("allowed_factory_main_sha256", []),
    }
    return hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class OnboardingWorker:
    def __init__(self, connect, *, control_directory):
        self.connect, self.control_directory = connect, control_directory

    def process_once(self):
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT id,gateway_id FROM iot.gateway_onboardings WHERE
next_attempt_at<=now() AND (phase IN
('PROVISIONING','CANCEL_PENDING') OR (expires_at<=now() AND phase
NOT IN ('READY','CANCELLED','EXPIRED'))) ORDER BY
next_attempt_at,created_at LIMIT 20"""
            ).fetchall()
            conn.commit()
            for sid, gateway in rows:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,73211))", (str(gateway),))
                    row = conn.execute(
                        """SELECT s.phase,s.expires_at,q.status,i.status,i.sync_status,
i.credential_version,g.node_id FROM iot.gateway_onboardings s
JOIN iot.gateways g USING(gateway_id) LEFT JOIN
iot.mqtt_admin_requests q ON q.id=s.mqtt_request_id LEFT JOIN
iot.mqtt_identities i ON i.gateway_id=s.gateway_id WHERE s.id=%s
FOR UPDATE OF s""",
                        (sid,),
                    ).fetchone()
                    if not row or row[0] in ("READY", "CANCELLED", "EXPIRED"):
                        continue
                    conn.execute(
                        """UPDATE iot.gateway_onboardings SET next_attempt_at=now()+interval
'10 seconds' WHERE id=%s""",
                        (sid,),
                    )
                    if row[0] == "CANCEL_PENDING" or row[1] <= datetime.now(UTC):
                        conn.execute(
                            """UPDATE iot.gateway_onboardings SET
phase='CANCEL_PENDING',delivery_hash=NULL WHERE id=%s""",
                            (sid,),
                        )
                        if row[2] in ("PENDING_REVIEW", "APPROVED"):
                            conn.execute(
                                """UPDATE iot.mqtt_admin_requests SET
status='CANCELLED',version=version+1 WHERE id=(SELECT
mqtt_request_id FROM iot.gateway_onboardings WHERE id=%s)""",
                                (sid,),
                            )
                        continue
                    if row[0] != "PROVISIONING":
                        continue
                    if row[2:5] != ("APPLIED", "ACTIVE", "SYNCED"):
                        if row[2] in ("FAILED", "REJECTED", "CANCELLED"):
                            conn.execute(
                                """UPDATE iot.gateway_onboardings SET
error_code='MQTT_REQUEST_FAILED' WHERE id=%s""",
                                (sid,),
                            )
                        continue
                    control_key(self.control_directory, row[6], create=True)
                    conn.execute(
                        """UPDATE iot.gateway_onboardings SET
phase='INSTALL_READY',credential_version=%s,version=version+1,error_code=NULL
WHERE id=%s""",
                        (row[5], sid),
                    )
                    return {"session_id": str(sid), "phase": "INSTALL_READY"}
        return None


class PrivateDelivery:
    def __init__(self, connect, *, mqtt_directory, control_directory, config_templates):
        self.connect, self.mqtt_directory, self.control_directory = (
            connect,
            Path(mqtt_directory),
            control_directory,
        )
        # 每个安装包登记时记下所用模板的指纹；下发时按指纹取模板，新旧包可以并存。
        self.config_templates = {
            hashlib.sha256(text.encode()).hexdigest(): text for text in config_templates
        }
        info = self.mqtt_directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("MQTT_VAULT_DIRECTORY_INVALID")

    def report_templates(self):
        """启动时打印已加载的模板指纹，并提示哪些已登记安装包缺模板；只提示，任何失败都不影响服务。"""
        try:
            for fingerprint in self.config_templates:
                print("CONFIG_TEMPLATE_LOADED", fingerprint, flush=True)
            with self.connect() as conn:
                conn.execute("SET LOCAL statement_timeout='5s'")
                rows = conn.execute(
                    """SELECT r.version,b.hardware,b.manifest->>'template_sha256'
FROM iot.gateway_install_bundles b JOIN iot.sensor_app_releases r USING(release_id)
ORDER BY r.version,b.hardware"""
                ).fetchall()
            for version, hardware, fingerprint in rows:
                if fingerprint not in self.config_templates:
                    print(
                        "WARNING CONFIG_TEMPLATE_MISSING",
                        f"version={version} hardware={hardware} template_sha256={fingerprint}",
                        flush=True,
                    )
        except Exception:
            with suppress(Exception):
                print("CONFIG_TEMPLATE_CHECK_SKIPPED", flush=True)

    def deliver(self, session_id, token):
        sid = UUID(session_id)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.connect() as conn:
            # Recheck while holding the same gateway lock as cancellation and READY.
            gateway = conn.execute(
                "SELECT gateway_id FROM iot.gateway_onboardings WHERE id=%s", (sid,)
            ).fetchone()
            if not gateway:
                raise ValueError("DELIVERY_NOT_ALLOWED")
            conn.commit()
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,73211))", (str(gateway[0]),))
                row = conn.execute(
                    """SELECT
s.phase,s.delivery_hash,s.delivery_expires_at,s.expires_at,s.credential_version,
s.install_nonce,s.control_epoch,s.mqtt_request_id,s.probe,g.node_id,i.username,i.client_id,i.credential_version,
i.status,i.sync_status,q.approved_expires_at,q.source_policy,b.files,b.manifest,r.version,
b.hardware,b.vendor_firmware,m.network_mode
FROM iot.gateway_onboardings s JOIN iot.gateways g
USING(gateway_id) JOIN iot.mqtt_identities i USING(gateway_id)
JOIN iot.mqtt_admin_requests q ON q.id=s.mqtt_request_id JOIN
iot.gateway_install_bundles b USING(bundle_id) JOIN
iot.gateway_hardware_models m ON m.hardware=b.hardware JOIN
iot.sensor_app_releases r ON r.release_id=b.release_id WHERE
s.id=%s FOR UPDATE OF s""",
                    (sid,),
                ).fetchone()
                now = datetime.now(UTC)
                if (
                    not row
                    or row[0] not in ("INSTALLING", "WAITING_DEVICE")
                    or not row[1]
                    or not hmac.compare_digest(digest, row[1])
                    or row[2] <= now
                    or row[3] <= now
                    or row[4] != row[12]
                    or row[13:15] != ("ACTIVE", "SYNCED")
                ):
                    raise ValueError("DELIVERY_NOT_ALLOWED")
                manifest = row[18]
                config = self.config_templates.get(manifest.get("template_sha256"))
                if config is None:
                    raise ValueError("REVIEWED_INSTALL_BUNDLE_MISMATCH")
                desired = ApprovedIdentity(
                    gateway[0],
                    row[7],
                    row[9],
                    row[10],
                    row[11],
                    row[12],
                    row[15],
                    active=True,
                    source_policy=row[16],
                )
                binding = asdict(desired)
                if row[16] == "TEST_ONLY":
                    binding.pop("source_policy")
                expected = hashlib.sha256(
                    json.dumps(binding, sort_keys=True, default=str).encode()
                ).hexdigest()
                secret = private_json(self.mqtt_directory / (str(row[7]) + ".json"))
                if secret.get("binding") != expected:
                    raise ValueError("CREDENTIAL_BINDING_INVALID")
                key = control_key(self.control_directory, row[9])
                values = {
                    "NODE_ID": row[9],
                    "APP_VERSION": row[19],
                    "HARDWARE": row[20],
                    "VENDOR_FIRMWARE": row[21],
                    "NETWORK_MODE": row[22],
                    "WIFI_SSID": "",
                    "WIFI_PASSWORD": "",
                    "MQTT_CLIENT_ID": row[11],
                    "MQTT_USERNAME": row[10],
                    "MQTT_PASSWORD": secret["credential"],
                    "CONTROL_KEY_HEX": key,
                    "CONTROL_EPOCH": row[6],
                    "UPLOAD_ENABLED": True,
                }
                for name, value in values.items():
                    config, count = re.subn(
                        r"^" + name + r"\s*=.*$",
                        lambda m, name=name, value=value: name + " = " + repr(value),
                        config,
                        count=1,
                        flags=re.M,
                    )
                    if count != 1:
                        raise ValueError("CONFIG_TEMPLATE_INVALID")
                config += (
                    "\nMQTT_CREDENTIAL_VERSION = " + repr(row[12])
                    + "\nCREDENTIAL_MIGRATION_ENABLED = " + repr(any(
                        item["path"] == "ed1/support/credential_store.py" for item in row[17]))
                    + "\nONBOARDING_SESSION_ID = "
                    + repr(str(sid))
                    + "\nONBOARDING_INSTALL_NONCE = "
                    + repr(row[5])
                    + "\n"
                )
                compile(config, "device_config.py", "exec")
                files = validate_install_files(row[17])
                if install_digest(manifest, files) != manifest.get("install_sha256"):
                    raise ValueError("REVIEWED_INSTALL_BUNDLE_MISMATCH")
                conn.execute(
                    """UPDATE iot.gateway_onboardings SET
delivered_at=coalesce(delivered_at,now()) WHERE id=%s""",
                    (sid,),
                )
                return {
                    "session_id": str(sid),
                    "hardware_uid": row[8]["uid"],
                    "previous_session_id": row[8].get("previous_session_id"),
                    "files": files,
                    "device_config_b64": base64.b64encode(config.encode()).decode(),
                    "install_nonce": row[5],
                    "manifest": row[18],
                }


class OnboardingProofReceiver:
    def __init__(self, connect, *, control_directory):
        self.connect, self.control_directory = connect, control_directory

    def handle_hello(self, topic, hello):
        proof = hello.get("capabilities", {}).get("onboarding_proof")
        if not isinstance(proof, dict):
            return False
        try:
            sid = UUID(proof["session_id"])
            node = hello["node"]
            if topic != "huahai/control/v1/devices/" + node + "/hello" or not NODE.fullmatch(node):
                return False
            caps = hello["capabilities"]
            parts = [
                "HH-GATEWAY-ONBOARDING-v1",
                str(sid),
                proof["install_nonce"],
                node,
                str(hello["epoch"]),
                hello["boot_id"],
                hello["boot_nonce"],
                caps["app_version"],
                caps["app_package_sha256"],
                str(caps["max_devices"]),
                str(caps["max_channels"]),
                str(proof["observed_at_ms"]),
                caps["local_health"],
            ]
            if any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", p) for p in parts):
                return False
            if (
                type(proof["observed_at_ms"]) is not int
                or abs(int(datetime.now(UTC).timestamp() * 1000) - proof["observed_at_ms"]) > 120000
            ):
                return False
            expected = hmac.new(
                bytes.fromhex(control_key(self.control_directory, node)),
                "\n".join(parts).encode(),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(expected, proof["signature"]) or caps["local_health"] != "HEALTHY":
                return False
            with self.connect() as conn:
                gateway = conn.execute(
                    "SELECT gateway_id FROM iot.gateway_onboardings WHERE id=%s", (sid,)
                ).fetchone()
                if not gateway:
                    return False
                conn.commit()
                with conn.transaction():
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s,73211))", (str(gateway[0]),)
                    )
                    row = conn.execute(
                        """SELECT
s.phase,s.expires_at,s.install_nonce,s.control_epoch,s.delivered_at,
s.credential_version,g.node_id,i.credential_version,i.status,i.sync_status,
r.version,r.package_sha256,r.release_id,b.hardware,b.vendor_firmware FROM
iot.gateway_onboardings s JOIN iot.gateways g USING(gateway_id)
JOIN iot.mqtt_identities i USING(gateway_id) JOIN
iot.gateway_install_bundles b USING(bundle_id) JOIN
iot.sensor_app_releases r ON r.release_id=b.release_id WHERE
s.id=%s FOR UPDATE OF s""",
                        (sid,),
                    ).fetchone()
                    if (
                        not row
                        or row[0] not in ("INSTALLING", "WAITING_DEVICE")
                        or row[1] <= datetime.now(UTC)
                        or row[2] != proof["install_nonce"]
                        or row[3] != hello["epoch"]
                        or row[4] is None
                        or row[5] != row[7]
                        or row[6] != node
                        or row[8:10] != ("ACTIVE", "SYNCED")
                        or row[10] != caps["app_version"]
                        or row[11] != caps["app_package_sha256"]
                    ):
                        return False
                    context = conn.execute(
                        """SELECT
g.station_id,st.organization_id,i.source_policy,i.approval_id,
s.station_id FROM iot.gateways g JOIN iot.stations st
USING(station_id) JOIN iot.mqtt_identities i USING(gateway_id)
JOIN iot.gateway_onboardings s USING(gateway_id) WHERE s.id=%s""",
                        (sid,),
                    ).fetchone()
                    if context[0] != context[4]:
                        return False
                    if context[2] == "DEVICE":
                        conn.execute("SELECT service_rpc.sensor_control_require_identity(%s)", (node,))
                        devices, channels = caps.get("max_devices"), caps.get("max_channels")
                        if (
                            type(devices) is not int
                            or type(channels) is not int
                            or devices < 1
                            or channels < 1
                        ):
                            return False
                        conn.execute(
                            """INSERT INTO iot.sensor_app_gateway_baselines(
gateway_id,station_id,organization_id,node_id,release_id,version,package_sha256,
hardware,vendor_firmware,config_schema,launcher_version,max_devices,max_channels,
runtime_capabilities_sha256,credential_version,approval_id,confirmation_sha256,commissioned_by)
VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'HH-CONFIG-v1','1.0.0',%s,%s,%s,%s,%s,%s,'ONBOARDING_PROOF')""",
                            (
                                gateway[0],
                                context[0],
                                context[1],
                                node,
                                row[12],
                                row[10],
                                row[11],
                                row[13],
                                row[14],
                                min(devices, 16),
                                min(channels, 64),
                                hashlib.sha256(json.dumps(caps, sort_keys=True).encode()).hexdigest(),
                                row[5],
                                context[3],
                                proof["signature"],
                            ),
                        )
                    conn.execute(
                        """UPDATE iot.gateway_onboardings SET
phase='READY',version=version+1,ready_at=now(),proof_boot_id=%s,delivery_hash=NULL
WHERE id=%s""",
                        (hello["boot_id"], sid),
                    )
                    conn.execute(
                        """INSERT INTO iot.sensor_app_gateway_capabilities
(gateway_id,hardware,vendor_firmware,config_schema,launcher_version)
VALUES(%s,%s,%s,'HH-CONFIG-v1','1.0.0') ON CONFLICT(gateway_id)
DO UPDATE SET hardware=EXCLUDED.hardware,vendor_firmware=EXCLUDED.vendor_firmware,
config_schema=EXCLUDED.config_schema,launcher_version=EXCLUDED.launcher_version,updated_at=now()""",
                        (gateway[0], row[13], row[14]),
                    )
                    conn.execute(
                        """INSERT INTO iot.sensor_app_gateway_state
(gateway_id,active_release_id,status,local_health,cloud_confirmation)
VALUES(%s,%s,'HEALTHY','HEALTHY',true) ON CONFLICT(gateway_id) DO
UPDATE SET active_release_id=EXCLUDED.active_release_id,
status='HEALTHY',local_health='HEALTHY',cloud_confirmation=true,updated_at=now()
WHERE iot.sensor_app_gateway_state.status='EMPTY'""",
                        (gateway[0], row[12]),
                    )
                    return True
        except (KeyError, TypeError, ValueError, OSError):
            return False


def cleanup_onboarding(conn, broker):
    """Run as existing MQTT provisioner. Exact issued version only; preserve READY."""
    candidates = conn.execute(
        """SELECT id,gateway_id FROM iot.gateway_onboardings WHERE
phase='CANCEL_PENDING' ORDER BY next_attempt_at,created_at LIMIT
20"""
    ).fetchall()
    conn.commit()
    for sid, gateway in candidates:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,73211))", (str(gateway),))
            row = conn.execute(
                """SELECT s.phase,s.mqtt_request_id,s.credential_version,q.status,
i.username,i.credential_version,i.approval_id,s.expires_at,
s.previous_credential_version,s.previous_approval_id FROM
iot.gateway_onboardings s LEFT JOIN iot.mqtt_admin_requests q ON
q.id=s.mqtt_request_id LEFT JOIN iot.mqtt_identities i ON
i.gateway_id=s.gateway_id WHERE s.id=%s FOR UPDATE OF s""",
                (sid,),
            ).fetchone()
            if not row or row[0] != "CANCEL_PENDING":
                continue
            conn.execute(
                """UPDATE iot.gateway_onboardings SET next_attempt_at=now()+interval
'10 seconds' WHERE id=%s""",
                (sid,),
            )
            if row[3] in ("PENDING_REVIEW", "APPROVED", "APPLYING"):
                continue
            if row[4] is not None:
                # Provisioner may have finished before session worker recorded the version.
                if row[6] != row[1] and row[5] == row[8] and row[6] == row[9]:
                    # ROTATE never applied; the old Broker client is already disabled.
                    conn.execute(
                        """UPDATE iot.mqtt_identities SET status='REVOKED',sync_status='SYNCED'
WHERE gateway_id=%s AND credential_version=%s AND approval_id=%s""",
                        (gateway, row[8], row[9]),
                    )
                    conn.execute(
                        """UPDATE iot.gateway_onboardings SET phase='CANCELLED',version=version+1,
delivery_hash=NULL WHERE id=%s""",
                        (sid,),
                    )
                    return {"session_id": str(sid), "phase": "CLOSED"}
                if row[6] != row[1] or (row[2] is not None and row[5] != row[2]):
                    conn.execute(
                        """UPDATE iot.gateway_onboardings SET
error_code='CLEANUP_IDENTITY_CHANGED' WHERE id=%s""",
                        (sid,),
                    )
                    continue
                # 换凭据断在“删旧建新”之间时账号已经不在，不用再停。
                if broker_has_client(broker, row[4]):
                    broker.request("disableClient", username=row[4])
                    client = broker.request("getClient", username=row[4])["data"]["client"]
                    if client.get("disabled") is not True:
                        raise ValueError("CLEANUP_NOT_CONFIRMED")
                conn.execute(
                    """UPDATE iot.mqtt_identities SET
status='REVOKED',sync_status='SYNCED',synced_at=now() WHERE
gateway_id=%s AND credential_version=%s AND approval_id=%s""",
                    (gateway, row[5], row[1]),
                )
            conn.execute(
                """UPDATE iot.gateway_onboardings SET phase=CASE WHEN
expires_at<=now() THEN 'EXPIRED' ELSE 'CANCELLED'
END,credential_version=coalesce(credential_version,%s),version=version+1,delivery_hash=NULL WHERE id=%s""",
                (row[5], sid),
            )
            return {"session_id": str(sid), "phase": "CLOSED"}
    return None
