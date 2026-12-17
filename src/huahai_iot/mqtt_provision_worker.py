"""Apply persisted, independently reviewed MQTT requests; never mints approvals."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .mqtt_identity import (
    ApprovedIdentity,
    Credential,
    DynamicSecurityBroker,
    MqttIdentityLifecycle,
    broker_has_client,
)
from .runtime import postgres_connection_factory, read_secret_file


class FileCredentialVault:
    """Local operator-delivery secret, created once BEFORE any Broker mutation."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Credential directory must be private and owned by this service")

    def get_or_create(self, desired):
        binding_data = asdict(desired)
        if desired.source_policy == "TEST_ONLY":
            binding_data.pop("source_policy")  # preserve existing vault bindings
        raw = json.dumps(binding_data, sort_keys=True, default=str)
        binding = hashlib.sha256(raw.encode()).hexdigest()
        path = self.directory / (str(desired.approval_id) + ".json")
        if path.exists() or path.is_symlink():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r") as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_size > 4096
                    or info.st_nlink != 1
                ):
                    raise ValueError("Unsafe credential file")
                data = json.load(stream)
            if data.get("binding") != binding:
                raise ValueError("Credential file does not match frozen approval")
            credential = Credential(data["credential"])
        else:
            credential = Credential.generate()
            fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=self.directory)
            try:
                with os.fdopen(fd, "w") as stream:
                    json.dump({"binding": binding, "credential": credential.value}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Atomic no-overwrite publication; a crash never exposes a
                # partially written final credential. Gateway lock serializes
                # ordinary writers; link also protects against accidental races.
                os.link(temporary, path, follow_symlinks=False)
            finally:
                os.unlink(temporary)
            directory_fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return credential


class MQTTProvisionWorker:
    def __init__(self, connect, broker, vault, *, control_enabled=False, migration_service=None):
        if type(control_enabled) is not bool:
            raise ValueError("control_enabled must be boolean")
        self.connect, self.broker, self.vault = connect, broker, vault
        self.control_enabled = control_enabled
        self.migration_service = migration_service

    def process_once(self):
        if self.migration_service is not None:
            try:
                migrated = self.migration_service.sweep_one()
                if migrated is not None:
                    return migrated
            except Exception:
                return {"status": "RETRY"}  # sanitized; durable task remains pending
        with self.connect() as connection:
            if os.getenv("HUAI_GATEWAY_ONBOARDING_ENABLED") == "true":
                from .gateway_onboarding_service import cleanup_onboarding

                cleaned = cleanup_onboarding(connection, self.broker)
                if cleaned is not None:
                    return cleaned
            waiting_filter = (
                ""
                if self.migration_service is None
                else """ AND NOT EXISTS(
                SELECT 1 FROM iot.mqtt_credential_migrations m WHERE m.request_id=q.id
                AND m.phase IN ('WAITING_DEVICE','DEVICE_CONFIRMED','COMMITTED'))"""
            )
            candidates = connection.execute(
                """SELECT id,gateway_id FROM iot.mqtt_admin_requests q
                WHERE status IN ('APPROVED','APPLYING') AND coalesce(next_attempt_at,created_at)<=now()
                """
                + waiting_filter
                + " ORDER BY created_at LIMIT 20"
            ).fetchall()
            connection.commit()
            for request_id, gateway_id in candidates:
                locked = connection.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s,73211))", (str(gateway_id),)
                ).fetchone()[0]
                connection.commit()
                if not locked:
                    continue
                try:
                    return self._apply(connection, request_id, gateway_id)
                finally:
                    connection.rollback()
                    connection.execute(
                        "SELECT pg_advisory_unlock(hashtextextended(%s,73211))", (str(gateway_id),)
                    )
                    connection.commit()
        return None

    def _apply(self, connection, request_id, gateway_id):
        row = connection.execute(
            """SELECT status,version,actor_id,reviewer_id,action,
            expected_version,approved_expires_at,station_id,source_policy,
            iot.mqtt_request_review_valid(id) FROM iot.mqtt_admin_requests
            WHERE id=%s FOR UPDATE""",
            (request_id,),
        ).fetchone()
        if not row or row[0] not in ("APPROVED", "APPLYING"):
            connection.rollback()
            return None
        remote_attempted = False
        try:
            if row[3] is None or row[9] is not True or row[6] is None:
                raise ValueError("Request lacks valid approval")
            if row[6] <= datetime.now(UTC) and not (row[0] == "APPLYING" and row[4] == "REVOKE"):
                raise ValueError("Approved operation expired")
            initial_retry = False
            if row[4] == "ROTATE" and row[8] == "DEVICE":
                registered = connection.execute(
                    "SELECT to_regprocedure('iot.mqtt_initial_retry_authorized(uuid)') IS NOT NULL"
                ).fetchone()[0]
                if registered:
                    initial_retry = connection.execute(
                        "SELECT iot.mqtt_initial_retry_authorized(%s)", (request_id,)
                    ).fetchone()[0]
                if initial_retry:
                    old = connection.execute(
                        "SELECT username,client_id,credential_version FROM "
                        "iot.mqtt_identities WHERE gateway_id=%s",
                        (gateway_id,),
                    ).fetchone()
                    # 换到一半断在“删旧建新”之间时，旧账号已经不在了，等同停用。
                    if old[2] == row[5] and broker_has_client(self.broker, old[0]):
                        client = self.broker.request("getClient", username=old[0])["data"]["client"]
                        if client.get("disabled") is not True or client.get("clientid") != old[1]:
                            raise ValueError("First install retry requires disabled old identity")
                elif registered and connection.execute(
                    """SELECT 1 FROM iot.gateway_onboardings s WHERE s.mqtt_request_id=%s
                    AND s.gateway_id=%s AND s.phase='CANCEL_PENDING' AND NOT EXISTS(
                      SELECT 1 FROM iot.gateway_onboardings r
                      WHERE r.gateway_id=s.gateway_id AND r.ready_at IS NOT NULL)""",
                    (request_id, gateway_id),
                ).fetchone():
                    # 从没上线过的盒子，换凭据中断后又取消：到此为止，交给收尾去停用。
                    connection.execute(
                        "UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,"
                        "last_error='ONBOARDING_CANCELLED',next_attempt_at=NULL WHERE id=%s",
                        (request_id,),
                    )
                    connection.commit()
                    return {"request_id": str(request_id), "status": "FAILED"}
            if row[4] == "ROTATE" and row[8] == "DEVICE" and not initial_retry:
                # A direct Broker password replacement strands a working box.
                # Fail before touching its identity, vault, or Broker. DEVICE
                # rotation is exclusively handled by the migration service.
                if self.migration_service is None:
                    connection.execute(
                        "UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,"
                        "last_error='DEVICE_MIGRATION_REQUIRED',next_attempt_at=NULL WHERE id=%s",
                        (request_id,),
                    )
                    connection.commit()
                    return {"request_id": str(request_id), "status": "FAILED"}
                connection.rollback()
                remote_attempted = True
                return self.migration_service.process_on_connection(connection, request_id)
            gateway = connection.execute(
                "SELECT node_id,station_id FROM iot.gateways WHERE gateway_id=%s", (gateway_id,)
            ).fetchone()
            if not gateway or gateway[1] != row[7]:
                raise ValueError("Gateway binding changed")
            current = connection.execute(
                """SELECT username,client_id,credential_version,approval_id
                FROM iot.mqtt_identities WHERE gateway_id=%s""",
                (gateway_id,),
            ).fetchone()
            target_version = row[5] + 1
            if current:
                if current[2] != row[5] and not (
                    row[0] == "APPLYING" and current[2] == target_version and current[3] == request_id
                ):
                    raise ValueError("Identity version changed")
                username, client_id = current[0], current[1]
            else:
                if row[4] != "ENROLL" or row[5] != 0:
                    raise ValueError("Existing identity is required")
                username = client_id = "hh-" + gateway_id.hex
            desired = ApprovedIdentity(
                gateway_id,
                request_id,
                gateway[0],
                username,
                client_id,
                target_version,
                row[6],
                active=row[4] != "REVOKE",
                source_policy=row[8],
            )
            desired.validate()
            credential = self.vault.get_or_create(desired) if desired.active else None
            connection.execute(
                """UPDATE iot.mqtt_admin_requests SET status='APPLYING',
                version=version+1,apply_started_at=now(),last_error=NULL WHERE id=%s""",
                (request_id,),
            )
            connection.commit()

            @contextmanager
            def same_connection():
                # Lifecycle uses the same advisory key. Reenter on this session,
                # not a second connection that would deadlock on our held lock.
                yield connection

            remote_attempted = True
            MqttIdentityLifecycle(same_connection, self.broker, control_enabled=self.control_enabled).apply(
                desired, credential
            )
            connection.execute(
                """UPDATE iot.mqtt_admin_requests SET status='APPLIED',version=version+1,
                applied_at=now(),last_error=NULL,next_attempt_at=NULL WHERE id=%s AND status='APPLYING'""",
                (request_id,),
            )
            if desired.source_policy == "DEVICE":
                connection.execute("SELECT iot.mqtt_finalize_device_admission(%s)", (request_id,))
            connection.commit()
            return {"request_id": str(request_id), "status": "APPLIED"}
        except Exception as error:
            connection.rollback()
            maintenance_required = str(error) == "DEVICE_MIGRATION_UPGRADE_REQUIRED"
            if maintenance_required:
                remote_attempted = False
            if remote_attempted:
                connection.execute(
                    """UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=version+1,
                    last_error='PROVISIONING_RETRY',next_attempt_at=now()+interval '30 seconds'
                    WHERE id=%s AND status IN ('APPROVED','APPLYING')""",
                    (request_id,),
                )
            else:
                connection.execute(
                    """UPDATE iot.mqtt_admin_requests SET status='FAILED',version=version+1,
                    last_error=%s WHERE id=%s AND status IN ('APPROVED','APPLYING')""",
                    (
                        "DEVICE_MIGRATION_UPGRADE_REQUIRED"
                        if maintenance_required
                        else "PROVISIONING_FAILED",
                        request_id,
                    ),
                )
            connection.commit()
            return {"request_id": str(request_id), "status": "RETRY" if remote_attempted else "FAILED"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--ca-file", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--credential-directory", required=True)
    args = parser.parse_args()
    broker = None
    try:
        connect = postgres_connection_factory(
            os.getenv("HUAI_MQTT_PROVISIONER_DSN", ""), os.getenv("HUAI_MQTT_PROVISIONER_PASSWORD_FILE")
        )
        password = read_secret_file(args.password_file, label="MQTT provisioning")
        broker = DynamicSecurityBroker(
            args.host, args.port, args.ca_file, args.username, password, args.client_id
        )
        vault = FileCredentialVault(args.credential_directory)
        migration = None
        if os.getenv("HUAI_CREDENTIAL_MIGRATION_ENABLED") == "true":
            from .credential_migration import CredentialMigration

            migration = CredentialMigration(
                connect, broker, vault, control_enabled=os.getenv("HUAI_SENSOR_CONFIG_ENABLED") == "true"
            )
        result = MQTTProvisionWorker(
            connect,
            broker,
            vault,
            control_enabled=os.getenv("HUAI_SENSOR_CONFIG_ENABLED") == "true",
            migration_service=migration,
        ).process_once()
        print(json.dumps(result or {"status": "IDLE"}))
        return 1 if result and result["status"] == "FAILED" else 0
    except Exception:
        print(json.dumps({"status": "UNAVAILABLE"}))
        return 1
    finally:
        if broker:
            broker.close()


if __name__ == "__main__":
    raise SystemExit(main())
