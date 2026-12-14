"""Explicit worker entry points; importing or installing routes never starts a scheduler."""

from __future__ import annotations

import hashlib
import json
import logging
import signal
import stat
import threading
from uuid import UUID

from psycopg.types.json import Jsonb

from huahai_billing.meter import billing_call

from . import pond_map_service as maps
from .pond_map_provider import (
    PROCESSING_VERSION,
    QUALITY_REVIEW_REQUIRED,
    PondMapProviderError,
    PondMapVisionProvider,
)
from .pond_map_response_archive import PondMapResponseArchive, ResponseArchiveError
from .repository import FarmError, fail, serializable


def run_forever(service, *, stop_event=None):
    """Consume queued work only when explicitly invoked; saved job state remains authoritative."""
    if service.pond_map_provider is None:
        raise RuntimeError("塘图识别服务未配置，常驻任务未启动")
    stopping = stop_event if stop_event is not None else threading.Event()
    previous_handlers = {}

    def stop(*_):
        stopping.set()

    try:
        if stop_event is None:
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, stop)
        while not stopping.is_set():
            try:
                processed = run_once(service)
            except Exception:
                logging.getLogger(__name__).error("塘图任务暂未处理完成，请检查任务状态")
                stopping.wait(5)
            else:
                if processed:
                    logging.getLogger(__name__).info("塘图任务已处理，请核对任务结果")
                else:
                    stopping.wait(5)
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


def _rpc(service, job, operation, body=None):
    return service.repository.run(
        None,
        None,
        lambda tx: tx.one(
            "SELECT farm.pond_map_transition(%s,%s,%s,%s) AS value",
            (job["job_id"], job["lease_token"], operation, Jsonb(body or {})),
        )["value"],
    )


def _as_initiator(service, job, operation):
    # Keep the original authentication chain; a linked administrator is not proof
    # that the job came through IAM, and saved role booleans are never replayed.
    return service.repository.run(
        job["created_by"],
        job["organization_id"],
        operation,
        admin_id=job["admin_user_id"] if job["auth_origin"] == "IAM" else None,
    )


def _authorize(tx, job):
    maps.member(tx)
    tx.require("pond_maps.analyze")
    current = tx.one(
        """SELECT 1 FROM farm.pond_map_jobs WHERE organization_id=%s AND job_id=%s AND lease_token=%s AND
        lease_until>clock_timestamp() AND state IN ('RUNNING','SUCCEEDED')""",
        (tx.org, job["job_id"], job["lease_token"]),
    )
    if not current:
        fail("POND_MAP_LEASE_CONFLICT", "任务租约已变化，旧执行者不得继续", 409)
    source = maps.document(tx, job["map_id"])
    maps.station(tx, source["station_id"], write=True)
    if (str(source["asset_id"]), source["image_sha256"], source["version"]) != (
        str(job["input_asset_id"]),
        job["image_sha256"],
        job["input_map_version"],
    ):
        fail("POND_MAP_RESULT_BINDING_INVALID", "任务原图依据已变化", 409)
    return source


def _prepare(tx, job):
    _authorize(tx, job)
    asset = tx.one(
        """SELECT asset_id,sha256,byte_size,content_type FROM farm.media_assets WHERE organization_id=%s
        AND asset_id=%s AND upload_purpose='POND_MAP' AND upload_state='VERIFIED'""",
        (tx.org, job["input_asset_id"]),
    )
    if (
        not asset
        or asset["sha256"] != job["image_sha256"]
        or asset["byte_size"] > maps.MAX_IMAGE_BYTES
        or asset["content_type"] not in {"image/png", "image/jpeg"}
    ):
        fail("POND_MAP_INPUT_INVALID", "任务图件尚未验证或不符合限额", 422)
    return asset


def _auto_item(tx, job, item_id):
    source = _authorize(tx, job)
    item = tx.one(
        "SELECT * FROM farm.pond_map_items WHERE organization_id=%s AND item_id=%s AND job_id=%s FOR UPDATE",
        (tx.org, item_id, job["job_id"]),
    )
    if not item or item["state"] != "NEEDS_REVIEW":
        return
    code = item["normalized_code"]
    if code:
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"pond-map-code:{tx.org}:{source['station_id']}:{code}",),
        )
    existing = maps.matched_unit(tx, item)
    reasons = [*item["reason_codes"], "USER_CONFIRMATION_REQUIRED"]
    # 实图已发现自报清晰但数值错误；旧保存结果同样不能绕过当前质量门。
    if job["provider_code"] == "POND_MAP_BAILIAN_V1":
        reasons.append(QUALITY_REVIEW_REQUIRED)
    selected, state = existing, "NEEDS_REVIEW"
    if existing:
        if existing["unit_type"] != "POND":
            reasons.append("STRUCTURE_TYPE_CONFLICT")
        elif existing["area_value"] != item["area_value"] or existing["area_unit"] != item["area_unit"]:
            reasons.append("AREA_CONFLICT")
    updated = tx.one(
        """UPDATE farm.pond_map_items SET state=%s,matched_unit_id=%s,reason_codes=%s,version=version+1
        WHERE organization_id=%s AND item_id=%s AND version=%s RETURNING *""",
        (
            state,
            selected["unit_id"] if selected else None,
            Jsonb(list(dict.fromkeys(reasons))),
            tx.org,
            item_id,
            item["version"],
        ),
    )
    if updated:
        tx.insert(
            "pond_map_decisions",
            {
                "organization_id": tx.org,
                "item_id": item_id,
                "actor_id": tx.actor,
                "decision": "AUTO_EVALUATE",
                "payload": Jsonb({"job_id": str(job["job_id"])}),
                "before_value": Jsonb(serializable(item)),
                "after_value": Jsonb(serializable(updated)),
            },
        )


def run_once(service, *, job_id=None):
    provider = service.pond_map_provider
    claim_sql = (
        "SELECT farm.pond_map_claim(%s) AS value"
        if job_id is None
        else "SELECT farm.pond_map_claim(%s,%s) AS value"
    )
    claim_params = (
        (provider is not None,) if job_id is None else (provider is not None, str(UUID(str(job_id))))
    )
    job = service.repository.run(None, None, lambda tx: tx.one(claim_sql, claim_params)["value"])
    if job is None:
        return False
    try:
        if job["result_json"] is not None:
            return _apply_saved(service, job)
        if provider is None:
            fail("POND_MAP_PROVIDER_NOT_CONFIGURED", "塘图识别服务未配置", 503)
        if (job["provider_code"], job["model"], job["provider_profile"], job["processing_version"]) != (
            provider.provider_code,
            provider.model,
            provider.cache_profile,
            getattr(provider, "processing_version", PROCESSING_VERSION),
        ):
            fail("POND_MAP_PROVIDER_CHANGED", "服务配置与排队依据不同，未调用提供方", 409)
        asset = _as_initiator(service, job, lambda tx: _prepare(tx, job))
        path = service.private_storage_root / str(UUID(str(asset["asset_id"])))
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != asset["byte_size"]:
            fail("POND_MAP_INPUT_INVALID", "原图文件不符合冻结依据", 422)
        with path.open("rb") as image:
            content = image.read(maps.MAX_IMAGE_BYTES + 1)
        if len(content) != asset["byte_size"] or hashlib.sha256(content).hexdigest() != job["image_sha256"]:
            fail("POND_MAP_INPUT_INVALID", "原图内容与冻结摘要不同", 422)

        def started():
            def commit(tx):
                _authorize(tx, job)
                return tx.one(
                    "SELECT farm.pond_map_transition(%s,%s,'STARTED','{}'::jsonb) AS value",
                    (job["job_id"], job["lease_token"]),
                )["value"]

            _as_initiator(service, job, commit)

        archive = (PondMapResponseArchive(service.private_storage_root, job)
                   if isinstance(provider, PondMapVisionProvider) else None)
        # 计量：平台出钱，不带塘；不合格的分支都会抛异常，拿到回应后抛出即记 REJECTED
        with billing_call(
            "POND_MAP",
            tenant_id=str(job["organization_id"]),
            source_id=str(job["job_id"]),
            attempt=job.get("attempts") or 1,
        ):
            try:
                result = provider.extract(
                    content=content,
                    content_type=asset["content_type"],
                    sha256=job["image_sha256"],
                    on_attempt_started=started,
                    **({"response_sink": archive} if archive is not None else {}),
                )
            finally:
                # 关闭、落盘失败不能被业务成功回执掩盖；原响应不因后续SQL异常丢失。
                if archive is not None:
                    archive.close()
            if (result.image_sha256, result.provider_code, result.model, result.processing_version) != (
                job["image_sha256"],
                job["provider_code"],
                job["model"],
                job["processing_version"],
            ):
                fail("POND_MAP_RESULT_BINDING_INVALID", "识别结果与冻结输入不同", 503)
            payload = {
                "provider_code": result.provider_code,
                "model": result.model,
                "processing_version": result.processing_version,
                "image_sha256": result.image_sha256,
                "items": maps.extraction_items(result),
                "uncertainties": list(result.uncertainties),
            }
            if result.image_views is not None:
                payload["image_views"] = result.image_views
            if result.scan_report is not None:
                payload["scan_report"] = result.scan_report
            # 派生风险和观察报告可能放大响应，先守住SQL的2MB保存限额。
            if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > 1_000_000:
                fail("POND_MAP_RESULT_TOO_LARGE", "识别结果超出保存限额，需核对原图", 503)
            _rpc(service, job, "EXTRACTION", payload)
    except Exception as error:
        # The durable marker wins over an unreliable transport exception. A lost
        # response after this point never turns into an automatic paid retry.
        current = _rpc(service, job, "READ")
        if current["result_json"] is not None:
            return True
        began = current["attempt_started_at"] is not None or (
            isinstance(error, PondMapProviderError) and error.attempt_started
        )
        code = (
            error.code
            if isinstance(error, (PondMapProviderError, FarmError, ResponseArchiveError))
            else "POND_MAP_WORKER_FAILED"
        )
        _rpc(service, job, "UNKNOWN" if began else "FAILED_BEFORE_ATTEMPT", {"error_code": code})
        return True
    # 长调用可能已耗尽租约；只重新领取当前已保存结果，绝不领取新的付费任务。
    resumed = service.repository.run(
        None,
        None,
        lambda tx: tx.one(
            "SELECT farm.pond_map_claim(%s,%s) AS value", (False, job["job_id"])
        )["value"],
    )
    return _apply_saved(service, resumed or job)


def _apply_saved(service, job):
    try:
        rows = _as_initiator(
            service, job, lambda tx: (_authorize(tx, job), maps.item_rows(tx, job["job_id"]))[1]
        )
        for item in rows:
            _as_initiator(
                service, job, lambda tx, identifier=item["item_id"]: _auto_item(tx, job, identifier)
            )
        _rpc(service, job, "FINISH")
    except FarmError as error:
        if error.status not in {403, 404}:
            raise
        _rpc(service, job, "HELD_PERMISSION")
    return True
