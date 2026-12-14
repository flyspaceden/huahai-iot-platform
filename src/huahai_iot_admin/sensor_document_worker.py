"""Dedicated service-RPC worker for deferred sensor-document extraction.

The browser/admin repository must not be reused by this worker: it requires an
authenticated admin session and would make a background job depend on a human
cookie.  ``SensorDocumentWorkerRepository`` uses only fixed ``service_rpc``
functions and a caller-supplied connection factory for the dedicated
NOLOGIN worker role.  A successful extraction stores a durable draft payload
through the service RPC.  The authenticated catalog API later creates the
human-attributed DRAFT; this worker never creates or publishes a template.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import signal
import ssl
import stat
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from huahai_billing import meter
from huahai_billing.client import Usage
from huahai_iot.metric_catalog import MetricCatalogError, load_snapshot

from .metadata_repository import MetadataRepositoryError
from .sensor_catalog import draft_payload
from .sensor_documents import (
    MAX_DOCUMENT_BYTES,
    MAX_PROVIDER_RESPONSE_BYTES,
    DocumentExtractionProvider,
    ExtractionWorker,
    FixedVisionProvider,
    SensorDocumentBatch,
    SensorDocumentError,
)

SERVICE_ROLE = "huahai_sensor_document_worker"
_REASON_RE = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_PROVIDER_CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
_MODEL_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


def _response_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            ) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise MetadataRepositoryError(503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。")


def _completion_payload(draft):
    payload = draft_payload(draft)
    # SQL's optional candidate contract uses an omitted key, not JSON null.
    # Keep incomplete, issue-bearing results reviewable without inventing rules.
    if payload.get("candidate") is None:
        payload.pop("candidate", None)
    return payload


class SensorDocumentWorkerRepository:
    """Fixed service-RPC adapter for job claim/content/CAS completion."""

    service_role = SERVICE_ROLE
    requires_metric_catalog = True

    def __init__(self, connect_factory: Callable[[], Any]) -> None:
        if not callable(connect_factory):
            raise ValueError("worker connection factory is required")
        self._connect = connect_factory

    def _rpc(self, statement: str, params: tuple[object, ...] = ()) -> object:
        try:
            with self._connect() as connection:
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            message = str(exc)
            matched = _REASON_RE.search(message)
            reason = matched.group(1) if matched else "DOCUMENT_WORKER_UNAVAILABLE"
            status = (
                409
                if reason
                in {
                    "DOCUMENT_LEASE_INVALID",
                    "DOCUMENT_JOB_STATE_CONFLICT",
                    "DOCUMENT_WORKER_CAS_CONFLICT",
                    "DOCUMENT_VERSION_CONFLICT",
                    "EXTRACTION_PROVIDER_CONTEXT_CONFLICT",
                }
                else 503
            )
            raise MetadataRepositoryError(status, reason, "文档工作服务暂不可用。") from exc

    @staticmethod
    def _uuid(value: UUID | str | None, reason: str) -> UUID:
        if isinstance(value, UUID):
            return value
        if type(value) is not str:
            raise SensorDocumentError(reason)
        try:
            return UUID(value)
        except ValueError as exc:
            raise SensorDocumentError(reason) from exc

    @staticmethod
    def _attempt(value: int) -> int:
        if type(value) is not int or not 1 <= value <= 5:
            raise SensorDocumentError("DOCUMENT_ATTEMPT_INVALID")
        return value

    def claim_extraction_job(self, worker_id: str) -> object | None:
        if type(worker_id) is not str or not _TOKEN_RE.fullmatch(worker_id):
            raise SensorDocumentError("WORKER_ID_INVALID")
        return self._rpc(
            "SELECT service_rpc.sensor_document_extraction_claim(%s::text)",
            (worker_id,),
        )

    def runtime_metric_catalog(self):
        def read():
            value = self._rpc("SELECT service_rpc.runtime_metric_catalog()")
            if not isinstance(value, list):
                raise MetricCatalogError("METRIC_CATALOG_UNAVAILABLE")
            return value

        return load_snapshot(read, supported_source_families=("WATER", "WEATHER_OBSERVED"))

    def get_claimed_document(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
    ) -> tuple[object, bytes]:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        value = self._rpc(
            "SELECT service_rpc.sensor_document_extraction_document(%s::uuid,%s::integer,%s::uuid)",
            (job, attempt, token),
        )
        item = _response_mapping(value)
        document = item.get("document")
        raw = item.get("content_base64")
        if type(raw) is not str:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            )
        try:
            content = base64.b64decode(raw, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            ) from exc
        return document, content

    def get_claimed_batch(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
    ) -> tuple[object, tuple[bytes, ...]]:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        value = self._rpc(
            "SELECT service_rpc.sensor_document_extraction_batch(%s::uuid,%s::integer,%s::uuid)",
            (job, attempt, token),
        )
        item = _response_mapping(value)
        raw_batch = item.get("batch")
        raw_documents = item.get("documents")
        raw_contents = item.get("contents_base64")
        if not isinstance(raw_documents, list) or not isinstance(raw_contents, list):
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            )
        if not 2 <= len(raw_documents) <= 8 or len(raw_documents) != len(raw_contents):
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            )
        contents = []
        total = 0
        for encoded_content in raw_contents:
            if type(encoded_content) is not str:
                raise MetadataRepositoryError(
                    503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
                )
            try:
                content = base64.b64decode(encoded_content, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise MetadataRepositoryError(
                    503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
                ) from exc
            total += len(content)
            if total > MAX_DOCUMENT_BYTES:
                raise MetadataRepositoryError(
                    503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
                )
            contents.append(content)
        try:
            batch = SensorDocumentBatch.model_validate(raw_batch)
        except Exception as exc:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            ) from exc
        if batch.item_count != len(raw_documents) or batch.total_bytes != total:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            )
        # Validate the complete child metadata before handing it to the domain
        # worker; it will repeat hash/size checks against the returned bytes.
        try:
            batch_payload = batch.model_dump(mode="json")
            batch_payload["documents"] = raw_documents
            parsed_batch = SensorDocumentBatch.model_validate(batch_payload)
        except Exception as exc:
            raise MetadataRepositoryError(
                503, "DOCUMENT_WORKER_RESPONSE_INVALID", "文档工作服务返回无效结果。"
            ) from exc
        return parsed_batch, tuple(contents)

    def complete_claimed_extraction(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
        draft,
        *,
        draft_id: UUID | str | None = None,
        provider_code: str | None = None,
    ) -> object:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        parsed_draft_id = None if draft_id is None else self._uuid(draft_id, "DRAFT_ID_INVALID")
        if parsed_draft_id is not None:
            # A worker completion cannot truthfully claim ownership of a
            # catalog row.  The authenticated catalog API creates that row
            # from this durable payload and then may associate its own id.
            raise SensorDocumentError("DRAFT_ID_NOT_ALLOWED")
        if provider_code is not None and (
            type(provider_code) is not str or not _PROVIDER_CODE_RE.fullmatch(provider_code)
        ):
            raise SensorDocumentError("EXTRACTION_PROVIDER_CODE_INVALID")
        return self._rpc(
            (
                "SELECT service_rpc.sensor_document_extraction_complete("
                "%s::uuid,%s::integer,%s::uuid,%s::jsonb,%s::uuid,%s::text)"
            ),
            (job, attempt, token, Jsonb(_completion_payload(draft)), parsed_draft_id, provider_code),
        )

    def mark_provider_context(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
        provider_code: str,
        provider_model: str | None = None,
    ) -> object:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        if type(provider_code) is not str or not _PROVIDER_CODE_RE.fullmatch(provider_code):
            raise SensorDocumentError("EXTRACTION_PROVIDER_CODE_INVALID")
        if provider_model is not None and (
            type(provider_model) is not str or not _MODEL_RE.fullmatch(provider_model)
        ):
            raise SensorDocumentError("EXTRACTION_PROVIDER_MODEL_INVALID")
        return self._rpc(
            "SELECT service_rpc.sensor_document_extraction_mark_provider("
            "%s::uuid,%s::integer,%s::uuid,%s::text,%s::text)",
            (job, attempt, token, provider_code, provider_model),
        )

    def complete_claimed_batch(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
        draft,
        *,
        provider_code: str | None = None,
    ) -> object:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        if provider_code is not None and (
            type(provider_code) is not str or not _PROVIDER_CODE_RE.fullmatch(provider_code)
        ):
            raise SensorDocumentError("EXTRACTION_PROVIDER_CODE_INVALID")
        return self._rpc(
            "SELECT service_rpc.sensor_document_extraction_batch_complete("
            "%s::uuid,%s::integer,%s::uuid,%s::jsonb,%s::text)",
            (job, attempt, token, Jsonb(_completion_payload(draft)), provider_code),
        )

    def fail_claimed_extraction(
        self,
        job_id: UUID | str,
        attempt: int,
        lease_token: UUID | str | None,
        error_code: str,
        *,
        retryable: bool,
    ) -> object:
        job = self._uuid(job_id, "EXTRACTION_JOB_ID_INVALID")
        attempt = self._attempt(attempt)
        token = self._uuid(lease_token, "DOCUMENT_LEASE_INVALID")
        if type(error_code) is not str or not re.fullmatch(r"[A-Z0-9_]{1,128}", error_code):
            raise SensorDocumentError("EXTRACTION_ERROR_CODE_INVALID")
        if type(retryable) is not bool:
            raise SensorDocumentError("EXTRACTION_RETRY_FLAG_INVALID")
        return self._rpc(
            "SELECT service_rpc.sensor_document_extraction_fail("
            "%s::uuid,%s::integer,%s::uuid,%s::text,%s::boolean)",
            (job, attempt, token, error_code, retryable),
        )


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject provider redirects instead of following a user-controlled hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SensorDocumentError("AI_PROVIDER_REDIRECT_DENIED")


class HttpsJsonTransport:
    """Bounded HTTPS JSON transport used only when explicitly configured."""

    def __init__(self, *, path: str = "/v1/extract") -> None:
        if type(path) is not str or not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("AI_PROVIDER_PATH_INVALID")
        self.path = path
        self._context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            NoRedirectHandler(), urllib.request.HTTPSHandler(context=self._context)
        )

    def __call__(self, origin: str, token: str, request_body: bytes, timeout_seconds: float) -> bytes:
        url = origin.rstrip("/") + self.path
        request = urllib.request.Request(
            url,
            data=request_body,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout_seconds) as response:
                declared = response.headers.get("Content-Length")
                if declared is not None and (
                    not declared.isdigit() or int(declared) > MAX_PROVIDER_RESPONSE_BYTES
                ):
                    raise SensorDocumentError("AI_PROVIDER_RESPONSE_TOO_LARGE")
                body = response.read(MAX_PROVIDER_RESPONSE_BYTES + 1)
                if len(body) > MAX_PROVIDER_RESPONSE_BYTES:
                    raise SensorDocumentError("AI_PROVIDER_RESPONSE_TOO_LARGE")
                return body
        except SensorDocumentError:
            raise
        except urllib.error.HTTPError as exc:
            raise SensorDocumentError("AI_PROVIDER_REQUEST_FAILED") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SensorDocumentError("AI_PROVIDER_REQUEST_FAILED") from exc


def _secure_token(path: Path) -> str:
    if not path.is_absolute():
        raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
    descriptor = None
    try:
        descriptor = os.open(
            str(path),
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        info = os.fstat(descriptor)
    except OSError as exc:
        raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from exc
    try:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or not 1 <= info.st_size <= 4096
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        try:
            raw = os.read(descriptor, 4097)
            token = raw.decode("utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from exc
        if not 1 <= len(token) <= 4096 or any(
            ord(character) < 33 or ord(character) > 126 for character in token
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        return token
    finally:
        if descriptor is not None:
            os.close(descriptor)


def build_provider_from_environment(
    *,
    environ: Mapping[str, str] | None = None,
    transport=None,
) -> DocumentExtractionProvider:
    """Build a provider only with explicit origin/model/token/opt-in settings."""

    env = dict(os.environ if environ is None else environ)
    api = env.get("HUAI_SENSOR_VISION_API", "").strip().casefold()
    if api in {"responses", "bailian"}:
        # Approved vision adapters live in the runtime package so the
        # admin process can share its capability gate without reading a key.
        # Import lazily: an unconfigured worker must not initialize provider
        # networking or credentials.
        if (
            env.get("HUAI_SENSOR_VISION_ENABLED", "").strip().casefold() != "true"
            or env.get("HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED", "").strip().casefold() != "true"
        ):
            raise SensorDocumentError("AI_NOT_CONFIGURED")
        endpoint = env.get("HUAI_SENSOR_VISION_ENDPOINT", "").strip()
        allowed_origin = env.get("HUAI_SENSOR_VISION_ALLOWED_ORIGIN", "").strip()
        model = env.get("HUAI_SENSOR_VISION_MODEL", "").strip()
        key_file = env.get("HUAI_SENSOR_VISION_KEY_FILE", "").strip()
        if not endpoint or not allowed_origin or not model or not key_file:
            raise SensorDocumentError("AI_NOT_CONFIGURED")
        try:
            from huahai_iot.vision_provider import bounded_https, build_vision_provider_from_env

            provider = build_vision_provider_from_env(
                environ=env,
                transport=transport if transport is not None else bounded_https,
            )
            if provider is None:
                raise SensorDocumentError("AI_NOT_CONFIGURED")
            return provider
        except SensorDocumentError:
            raise
        except ValueError as exc:
            raise SensorDocumentError("AI_NOT_CONFIGURED") from exc
    if api:
        raise SensorDocumentError("AI_NOT_CONFIGURED")
    if env.get("HUAI_DOCUMENT_EXTERNAL_PROCESSING", "").strip() != "1":
        raise SensorDocumentError("AI_NOT_CONFIGURED")
    origin = env.get("HUAI_DOCUMENT_PROVIDER_ORIGIN", "").strip()
    model = env.get("HUAI_DOCUMENT_PROVIDER_MODEL", "").strip()
    token_path = env.get("HUAI_DOCUMENT_PROVIDER_TOKEN_FILE", "").strip()
    allowlisted = frozenset(
        item.strip().rstrip("/")
        for item in env.get("HUAI_DOCUMENT_PROVIDER_ALLOWLIST", "").split(",")
        if item.strip()
    )
    if not origin or not model or not token_path or not allowlisted:
        raise SensorDocumentError("AI_NOT_CONFIGURED")
    return FixedVisionProvider(
        origin=origin,
        allowlisted_origins=allowlisted,
        token_file=Path(token_path),
        token_loader=_secure_token,
        transport=transport if transport is not None else HttpsJsonTransport(),
        model=model,
    )


def build_document_worker(
    connect_factory: Callable[[], Any],
    *,
    worker_id: str,
    environ: Mapping[str, str] | None = None,
    transport=None,
    provider: DocumentExtractionProvider | None = None,
) -> ExtractionWorker:
    if provider is None:
        provider = build_provider_from_environment(environ=environ, transport=transport)
    repository = SensorDocumentWorkerRepository(connect_factory)
    return ExtractionWorker(
        repository, provider=provider, worker_id=worker_id,
        metric_catalog_loader=repository.runtime_metric_catalog,
    )


def vision_usage(raw: bytes) -> Usage | None:
    """百炼（OpenAI 兼容）回应读 prompt/completion_tokens；Responses 回应读 input/output_tokens。"""
    try:
        usage = meter.openai_usage(raw)
        if usage is not None and (usage.input_tokens is not None or usage.output_tokens is not None):
            return usage
        value = json.loads(raw)
        fields = value.get("usage") if isinstance(value, dict) else None
        if not isinstance(fields, dict):
            return usage

        def count(item):
            return item if type(item) is int and item >= 0 else None

        return Usage(
            input_tokens=count(fields.get("input_tokens")),
            output_tokens=count(fields.get("output_tokens")),
        )
    except Exception:  # noqa: BLE001 - 用量读不出只少记 token，不影响识别
        return None


def metered_vision_transport(environ: Mapping[str, str] | None = None):
    """bailian / responses 接口给真实 bounded_https 包一层计量；其他接口返回 None，保持原 transport。"""
    env = os.environ if environ is None else environ
    try:
        if env.get("HUAI_SENSOR_VISION_API", "").strip().casefold() not in {"bailian", "responses"}:
            return None
        from huahai_iot.vision_provider import bounded_https

        return meter.metered_transport(bounded_https, read_usage=vision_usage)
    except Exception as exc:  # noqa: BLE001 - 计量装配失败按不计量处理
        logging.getLogger(__name__).error("billing transport unavailable: %s", type(exc).__name__)
        return None


def main():
    from huahai_iot.runtime import postgres_connection_factory

    if os.getenv("HUAI_SENSOR_CONFIG_ENABLED") != "true":
        logging.getLogger(__name__).info("Document worker disabled; manual templates remain available")
        return
    # 计量配置有误只记日志、按不计量处理；没设 HUAI_BILLING_URL 时包过的 transport 原样透传。
    meter.configure_from_env()
    transport = metered_vision_transport()
    try:
        provider = build_provider_from_environment(transport=transport)
    except SensorDocumentError as error:
        if error.reason_code == "AI_NOT_CONFIGURED":
            logging.getLogger(__name__).warning("Document provider not configured; worker not started")
            return
        raise
    factory = postgres_connection_factory(
        os.getenv("HUAI_DOCUMENT_POSTGRES_DSN", ""), os.getenv("HUAI_DOCUMENT_POSTGRES_PASSWORD_FILE")
    )
    worker = build_document_worker(
        factory,
        worker_id=os.getenv("HUAI_DOCUMENT_WORKER_ID", "document-worker-1"),
        provider=provider,
    )
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    while not stopping.is_set():
        try:
            if worker.run_once() is None:
                stopping.wait(2)
        except Exception:
            logging.getLogger(__name__).error("Document extraction did not complete; inspect job state")
            stopping.wait(5)


__all__ = [
    "SERVICE_ROLE",
    "HttpsJsonTransport",
    "NoRedirectHandler",
    "SensorDocumentWorkerRepository",
    "build_document_worker",
    "build_provider_from_environment",
]

if __name__ == "__main__":
    main()
