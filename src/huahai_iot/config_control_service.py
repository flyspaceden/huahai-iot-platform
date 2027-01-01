"""Explicitly enabled MQTT control dispatcher and token-scoped HTTPS download app."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.camera_ptz_repository import ControlCameraPtzRepository
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_address_repository import ControlAddressRepository
from huahai_iot_admin.sensor_diagnostic_repository import ControlDiagnosticRepository
from huahai_iot_admin.sensor_report_repository import SensorReportRepository

from .app_release import AppReleaseService, fixed_release_manifest_path, validate_package_path
from .camera_ptz_control import RESULT_SCHEMA as CAMERA_PTZ_RESULT_SCHEMA
from .camera_ptz_service import CameraPtzControlService
from .config import _env_bool
from .config_dispatch import (
    ConfigDispatchError,
    ConfigDispatchService,
    DownloadGrant,
    GatewayHello,
    control_topic,
    parse_control_topic,
)
from .mqtt_ingest import MQTTIngestRunner, create_client
from .mqtt_payload_adapter import _reject_constant, _unique_object
from .runtime import postgres_connection_factory
from .sensor_address_service import AddressControlService
from .sensor_diagnostic_service import DiagnosticControlService


class FileControlKeyVault:
    """Separate node keys, read-only; never shares MQTT/admin credentials."""

    def __init__(self, directory):
        self.directory = Path(directory)
        info = self.directory.lstat()
        if (
            not self.directory.is_absolute()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise RuntimeError("private owned control-key directory required")

    def get_control_key(self, node):
        control_topic(node, "desired")  # validates a single safe node token
        descriptor = os.open(self.directory / (node + ".key"), os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
                or not 64 <= info.st_size <= 66
            ):
                raise RuntimeError("control key material unavailable")
            raw = os.read(descriptor, 67).strip()
            if not re.fullmatch(rb"[0-9a-f]{64}", raw):
                raise RuntimeError("control key material unavailable")
            return bytes.fromhex(raw.decode("ascii"))
        finally:
            os.close(descriptor)


class EphemeralGrantIssuer:
    def issue(self, *, node, revision, payload_sha256):
        return DownloadGrant(
            token=secrets.token_urlsafe(32), expires_at=datetime.now(UTC) + timedelta(minutes=5)
        )


def service_connection_factory():
    if not _env_bool("HUAI_SENSOR_CONFIG_ENABLED", False):
        raise RuntimeError("remote configuration is not enabled")
    factory = postgres_connection_factory(
        os.getenv("HUAI_CONFIG_POSTGRES_DSN", ""), os.getenv("HUAI_CONFIG_POSTGRES_PASSWORD_FILE")
    )
    return factory


def service_repository():
    return ConfigDispatchRepository(service_connection_factory())


def create_download_app(repository=None, release_repository=None):
    if repository is None:
        factory = service_connection_factory()
        repository = ConfigDispatchRepository(factory)
        release_repository = release_repository or AppReleaseRepository(connect_factory=factory)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/api/iot/control/v1/devices/{node}/configuration/{revision}/payload")
    async def download(request: Request, node: str, revision: int):
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Bearer "):
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=401)
        token = authorization[7:]
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=401)
        try:
            control_topic(node, "desired")
            if not 1 <= revision <= 2**63 - 1:
                raise ValueError("invalid revision")
            target = await asyncio.to_thread(
                repository.get_download, node, revision, hashlib.sha256(token.encode()).hexdigest()
            )
        except (ConfigDispatchError, ValueError):
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=403)
        except MetadataRepositoryError as error:
            status = 503 if error.status_code >= 500 else 403
            return JSONResponse({"error": "DOWNLOAD_UNAVAILABLE"}, status_code=status)
        if target is None or target.node != node or target.revision != revision:
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=403)
        return Response(
            target.payload,
            media_type="application/json",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "ETag": '"' + target.payload_sha256 + '"',
            },
        )

    async def release_download(request, node, version, path=None):
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Bearer ") or not re.fullmatch(
            r"[A-Za-z0-9_-]{32,256}", authorization[7:]
        ):
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=401)
        if release_repository is None:
            return JSONResponse({"error": "RELEASE_DOWNLOAD_UNAVAILABLE"}, status_code=503)
        digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
        try:
            fixed_release_manifest_path(node, version)
            if path is None:
                release = await asyncio.to_thread(release_repository.get_manifest, node, version, digest)
                content = release.manifest_raw if release else None
                media_type = "application/json"
            else:
                validate_package_path(path)
                content = await asyncio.to_thread(release_repository.get_file, node, version, path, digest)
                media_type = "application/octet-stream"
        except ValueError:
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=403)
        except MetadataRepositoryError as error:
            return JSONResponse(
                {"error": "RELEASE_DOWNLOAD_UNAVAILABLE"},
                status_code=503 if error.status_code >= 500 else 403,
            )
        if content is None:
            return JSONResponse({"error": "DOWNLOAD_NOT_AUTHORIZED"}, status_code=403)
        return Response(
            content,
            media_type=media_type,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/iot/control/v1/devices/{node}/app-releases/{version}/manifest")
    async def manifest(request: Request, node: str, version: str):
        return await release_download(request, node, version)

    @app.get("/api/iot/control/v1/devices/{node}/app-releases/{version}/files/{path:path}")
    async def file(request: Request, node: str, version: str, path: str):
        return await release_download(request, node, version, path)

    return app


# 通知盒子马上来取联网设置。里面什么都不带：设置只走盒子自己发起、有签名的那条连接，
# 所以这句不用签名，假的也只会让盒子早问一次。和 firmware/ed1_v2/net_switch.py 的 REFRESH 一字不差。
NETWORK_REFRESH = b'{"schema":"HH-NETWORK-REFRESH-v1"}'
# 通知盒子马上来取拍照清单，道理同上。和 firmware/ed1_v2/camera_worker.py 的 REFRESH 一字不差。
CAMERA_REFRESH = b'{"schema":"HH-CAMERA-REFRESH-v1"}'


class ControlHandler:
    def __init__(
        self,
        service,
        release_service=None,
        report_repository=None,
        diagnostic_service=None,
        address_service=None,
        onboarding_service=None,
        credential_proof_handler=None,
        camera_ptz_service=None,
    ):
        self.service = service
        self.release_service, self.report_repository = release_service, report_repository
        self.diagnostic_service = diagnostic_service
        self.address_service = address_service
        self.onboarding_service = onboarding_service
        self.credential_proof_handler = credential_proof_handler
        self.camera_ptz_service = camera_ptz_service
        self._budgets = {}
        self._report_lock = Lock()
        self._report_window_at = time.monotonic()
        self._report_counts = dict.fromkeys((
            "RECEIVED", "TOPIC_DROPPED", "BUDGET_DROPPED", "FRAME_INVALID",
            "INPUT_REJECTED", "IDENTITY_REJECTED", "SESSION_REJECTED",
            "SEQUENCE_REJECTED", "CONFIG_REJECTED", "BUSINESS_REJECTED",
            "RPC_UNAVAILABLE", "ACCEPTED", "DUPLICATE", "OTHER_RESULT",
        ), 0)

    def _count_report(self, reason):
        with self._report_lock:
            self._report_counts[reason] += 1

    def flush_report_counts(self, force=False):
        now = time.monotonic()
        with self._report_lock:
            if not force and now - self._report_window_at < 60:
                return
            counts = self._report_counts.copy()
            self._report_counts = dict.fromkeys(counts, 0)
            self._report_window_at = now
        logging.getLogger(__name__).warning(
            "运行报告链路分钟计数 %s", json.dumps(counts, sort_keys=True, separators=(",", ":"))
        )

    def cooling(self, topic):
        # Network-thread admission only: bounded per-node control traffic.
        # Dropping a repeated hello is not an APPLIED/STORED business ACK;
        # desired state stays durable and the device periodically asks again.
        is_report = topic.endswith("/reported")
        if is_report:
            self._count_report("RECEIVED")
        try:
            proof_topic = re.fullmatch(
                r"huahai/identity/v1/devices/([A-Za-z0-9_-]{1,128})/[1-9][0-9]{0,9}/proof", topic
            )
            node = proof_topic[1] if proof_topic else parse_control_topic(topic).node
        except (ValueError, ConfigDispatchError):
            if is_report:
                self._count_report("TOPIC_DROPPED")
            return True
        now = time.monotonic()
        previous = self._budgets.get(node)
        if previous is None:
            if len(self._budgets) >= 1024:
                self._budgets = {key: value for key, value in self._budgets.items() if now - value[1] < 60}
                if len(self._budgets) >= 1024:
                    if is_report:
                        self._count_report("BUDGET_DROPPED")
                    return True
            tokens = 16.0
        else:
            tokens = min(16.0, previous[0] + max(0.0, now - previous[1]) * 2.0)
        permitted = tokens >= 1.0
        self._budgets[node] = (tokens - 1.0 if permitted else tokens, now)
        if is_report and not permitted:
            self._count_report("BUDGET_DROPPED")
        return not permitted

    def _refresh_network(self, hello):
        """有等着取的联网设置，就叫盒子现在来取。没叫成也不要紧，盒子每 10 分钟自己会来。"""
        if hello.capabilities.get("network_refresh_v1") is not True:
            return  # 旧程序不认识这句
        try:
            if self.service.repository.network_settings_waiting(hello.node):
                self.service.publisher.publish(
                    control_topic(hello.node, "desired"), NETWORK_REFRESH, qos=1, retain=False
                )
        except Exception:
            logging.getLogger(__name__).warning("Network settings notice skipped")

    def _refresh_camera(self, hello):
        """拍照时间刚改过、或点了“马上拍一次”，就叫盒子现在来取清单。没叫成，盒子每 10 分钟自己会来。"""
        if hello.capabilities.get("camera_times_v1") is not True:
            return  # 旧程序不认识这句
        try:
            if self.service.repository.camera_plan_waiting(hello.node):
                self.service.publisher.publish(
                    control_topic(hello.node, "desired"), CAMERA_REFRESH, qos=1, retain=False
                )
        except Exception:
            logging.getLogger(__name__).warning("Camera plan notice skipped")

    def process(self, message):
        is_report = message.topic.endswith("/reported")
        try:
            if (
                message.qos != 1
                or message.retain
                or type(message.payload) is not bytes
                or len(message.payload) > 4096
            ):
                raise ConfigDispatchError("INVALID_CONTROL_FRAME")
            body = json.loads(
                message.payload, object_pairs_hook=_unique_object, parse_constant=_reject_constant
            )
            if not isinstance(body, dict):
                raise ConfigDispatchError("INVALID_CONTROL_FRAME")
            if (
                message.topic.startswith("huahai/identity/v1/devices/")
                and self.credential_proof_handler is not None
            ):
                self.credential_proof_handler.handle(message.topic, body)
            elif message.topic.endswith("/hello"):
                parsed_hello = GatewayHello.from_mapping(
                    body, expected_node=parse_control_topic(message.topic).node
                )
                if self.onboarding_service is not None:
                    self.onboarding_service.handle_hello(message.topic, body)
                if self.release_service is not None:
                    state = self.service.repository.register_hello(parsed_hello)
                    released = self.release_service.handle_hello(message.topic, body, state=state)
                    if released.reason_code == "NO_PENDING_RELEASE":
                        self.service.handle_hello(message.topic, body, state=state)
                else:
                    self.service.handle_hello(message.topic, body)
                self._refresh_network(parsed_hello)
                self._refresh_camera(parsed_hello)
            elif message.topic.endswith("/ack"):
                if "package_sha256" in body and self.release_service is not None:
                    self.release_service.handle_ack(message.topic, body)
                else:
                    self.service.handle_ack(message.topic, body)
            elif message.topic.endswith("/reported") and self.report_repository is not None:
                result = self.report_repository.handle_reported(message.topic, message.payload)
                self._count_report(
                    ("DUPLICATE" if result.duplicate else "ACCEPTED")
                    if getattr(result, "accepted", None) is True else "OTHER_RESULT"
                )
            elif message.topic.endswith("/diagnostic"):
                if body.get("schema") == CAMERA_PTZ_RESULT_SCHEMA:
                    # 调球机回报只交给调球机服务；没开就丢，不落到试读服务里
                    if self.camera_ptz_service is None:
                        raise ConfigDispatchError("UNSUPPORTED_CONTROL_FRAME")
                    self.camera_ptz_service.handle_result(message.topic, message.payload)
                elif body.get("schema") == "HH-ADDRESS-RESULT-v1" and self.address_service is not None:
                    self.address_service.handle_result(message.topic, message.payload)
                elif self.diagnostic_service is not None:
                    self.diagnostic_service.handle_result(message.topic, message.payload)
                else:
                    raise ConfigDispatchError("UNSUPPORTED_CONTROL_FRAME")
            else:
                raise ConfigDispatchError("UNSUPPORTED_CONTROL_FRAME")
        except (ConfigDispatchError, ValueError, UnicodeError, RecursionError):
            if is_report:
                self._count_report("FRAME_INVALID")
            # Never echo the manifest/grant or raw document/device data.
            logging.getLogger(__name__).warning("Invalid control frame rejected")
        except MetadataRepositoryError as error:
            if is_report:
                reason = (
                    "RPC_UNAVAILABLE" if error.status_code >= 500 else
                    "INPUT_REJECTED" if error.status_code == 422 else
                    "IDENTITY_REJECTED" if error.reason_code == "DEVICE_NOT_ADMITTED" else
                    "SESSION_REJECTED" if error.reason_code in {
                        "REPORT_SESSION_MISMATCH", "REPORT_EPOCH_MISMATCH",
                        "REPORT_BOOT_MISMATCH", "REPORT_NONCE_MISMATCH",
                    } else
                    "SEQUENCE_REJECTED" if error.reason_code in {
                        "REPORT_SEQUENCE_REPLAY", "REPORT_ID_CONFLICT",
                    } else
                    "CONFIG_REJECTED" if error.reason_code in {
                        "REPORT_CONFIG_NOT_FOUND", "REPORT_CHANNEL_NOT_CONFIGURED",
                        "REPORT_CHANNEL_DUPLICATE", "REPORT_CHANNEL_LIMIT",
                    } else "BUSINESS_REJECTED"
                )
                self._count_report(reason)
                if error.status_code >= 500:
                    # 服务即将退出，先保存本窗口计数；不输出数据库异常或设备标识。
                    self.flush_report_counts(force=True)
            if error.status_code >= 500:
                raise
            logging.getLogger(__name__).warning("Unauthorized control frame rejected")


class ControlRunner(MQTTIngestRunner):
    def __init__(
        self,
        client,
        service,
        release_service=None,
        report_repository=None,
        diagnostic_service=None,
        address_service=None,
        onboarding_service=None,
        credential_proof_handler=None,
        camera_ptz_service=None,
    ):
        super().__init__(client, None)
        self.handler = ControlHandler(
            service,
            release_service,
            report_repository,
            diagnostic_service,
            address_service,
            onboarding_service,
            credential_proof_handler,
            camera_ptz_service,
        )
        self._last_diagnostic_poll = 0.0

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.failed.set()
            return
        channels = ["hello", "ack"]
        if self.handler.report_repository is not None:
            channels.append("reported")
        if any(
            service is not None
            for service in (
                self.handler.diagnostic_service,
                self.handler.address_service,
                self.handler.camera_ptz_service,
            )
        ):
            channels.append("diagnostic")
        subscriptions = [(f"huahai/control/v1/devices/+/{suffix}", 1) for suffix in channels]
        if self.handler.credential_proof_handler is not None:
            subscriptions.append(("huahai/identity/v1/devices/+/+/proof", 1))
        code, _ = client.subscribe(subscriptions)
        if code != 0:
            self.failed.set()

    def flush_receipts(self):
        self.handler.flush_report_counts()
        if (
            self.handler.diagnostic_service is None
            and self.handler.address_service is None
            and self.handler.camera_ptz_service is None
        ):
            return None
        now = time.monotonic()
        if now - self._last_diagnostic_poll >= 1.0:
            self._last_diagnostic_poll = now
            if self.handler.diagnostic_service is not None:
                self.handler.diagnostic_service.dispatch_one()
            if self.handler.address_service is not None:
                self.handler.address_service.dispatch_one()
            if self.handler.camera_ptz_service is not None:
                self.handler.camera_ptz_service.dispatch_one()


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--ca-file", type=Path)
    args = parser.parse_args()
    if _env_bool("HUAI_SENSOR_ADDRESS_ENABLED", False) and not _env_bool(
        "HUAI_SENSOR_DIAGNOSTIC_ENABLED", False
    ):
        raise RuntimeError("SENSOR_ADDRESS_REQUIRES_DIAGNOSTIC")
    factory = service_connection_factory()
    repository = ConfigDispatchRepository(factory)
    vault = FileControlKeyVault(os.environ["HUAI_CONTROL_KEY_DIRECTORY"])
    client = create_client(**vars(args))
    service = ConfigDispatchService(
        repository, key_vault=vault, publisher=client, download_grant_issuer=EphemeralGrantIssuer()
    )
    release_service = AppReleaseService(
        AppReleaseRepository(connect_factory=factory),
        key_vault=vault,
        publisher=client,
        download_grant_issuer=EphemeralGrantIssuer(),
    )
    diagnostic_service = (
        DiagnosticControlService(ControlDiagnosticRepository(factory), vault, client)
        if _env_bool("HUAI_SENSOR_DIAGNOSTIC_ENABLED", False)
        else None
    )
    address_service = (
        AddressControlService(ControlAddressRepository(factory), vault, client)
        if _env_bool("HUAI_SENSOR_ADDRESS_ENABLED", False)
        else None
    )
    camera_ptz_service = (
        CameraPtzControlService(ControlCameraPtzRepository(factory), vault, client)
        if _env_bool("HUAI_CAMERA_PTZ_ENABLED", False)
        else None
    )
    onboarding_service = None
    if _env_bool("HUAI_GATEWAY_ONBOARDING_ENABLED", False):
        from .gateway_onboarding_service import OnboardingProofReceiver

        onboarding_factory = postgres_connection_factory(
            os.environ["HUAI_ONBOARDING_POSTGRES_DSN"], os.environ["HUAI_ONBOARDING_POSTGRES_PASSWORD_FILE"]
        )
        onboarding_service = OnboardingProofReceiver(
            onboarding_factory, control_directory=os.environ["HUAI_CONTROL_KEY_DIRECTORY"]
        )
    credential_proof_handler = None
    if _env_bool("HUAI_CREDENTIAL_MIGRATION_ENABLED", False):
        from .credential_migration import CredentialProofHandler

        credential_proof_handler = CredentialProofHandler(factory, vault, client)
    runner = ControlRunner(
        client,
        service,
        release_service,
        SensorReportRepository(factory),
        diagnostic_service,
        address_service,
        onboarding_service,
        credential_proof_handler,
        camera_ptz_service,
    )
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: runner.stopping.set())
    try:
        runner.run(args.host, args.port)
    except Exception:
        logging.getLogger(__name__).error("Control service stopped; pending targets remain durable")
        raise SystemExit(1) from None


def main():
    try:
        _main()
    except (ValueError, RuntimeError, FileNotFoundError, PermissionError):
        logging.getLogger(__name__).error("控制服务配置无效，请检查本机配置；未发送设备指令")
        raise SystemExit(78) from None


if __name__ == "__main__":
    main()
