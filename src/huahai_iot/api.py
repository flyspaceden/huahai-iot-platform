"""FastAPI surface for demo ingestion, raw telemetry, advice, and feeding.

The public surface is intentionally read-only apart from the explicitly named
``/ingest/test`` route.  Review and control routes require the file-backed demo
admin guard; real device identity is not accepted over HTTP in this MVP.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import (
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .advice import AdviceError, AdviceStatus, is_dashboard_visible
from .auth import DemoAdminGuard, Principal, TestIngestGuard
from .channel_read import ChannelReadError, ChannelReadRepository
from .config import Settings
from .database import TDengineQueryError
from .demo_generator import ProtocolCadenceGenerator
from .feeding import (
    FeederCalibration,
    FeedingControlContext,
    FeedingError,
    FeedingFactors,
    FeedingPlanStatus,
    FeedingPolicy,
)
from .metrics import iter_metrics, physical_sanity_range, require_metric
from .persistent_repository import DurableDomainStorageUnavailable
from .protocol import ProtocolValidationError, SourceType
from .repository import InMemoryPlatformRepository, PlatformRepository
from .runtime import DatabaseRuntime, build_database_runtime
from .service import (
    ApplicationError,
    ConflictError,
    NotFoundError,
    PlatformService,
    serializable,
    telemetry_view,
)
from .worker import WorkerRunResult

_PUBLIC_DASHBOARD_EVENT_FIELDS = {
    "stream.gap": frozenset({"event", "dropped_events", "recovery"}),
    "telemetry.accepted": frozenset(
        {
            "event",
            "trace_id",
            "telemetry_id",
            "node_id",
            "code",
            "metric",
            "value",
            "unit",
            "timestamp",
            "quality",
            "source_type",
        }
    ),
    "telemetry.persisted": frozenset(
        {
            "event",
            "trace_id",
            "node_id",
            "code",
            "metric",
            "value",
            "unit",
            "timestamp",
            "quality",
            "source_type",
            "time_source",
        }
    ),
    "observation.persisted": frozenset(
        {
            "event",
            "trace_id",
            "node_id",
            "code",
            "metric",
            "value",
            "unit",
            "timestamp",
            "quality",
            "source_type",
            "time_source",
        }
    ),
    "advice.approved": frozenset(
        {"event", "advice_id", "station_id", "status", "severity"}
    ),
}


def _public_dashboard_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """Allowlist public event types and fields before WebSocket serialization."""

    event_name = event.get("event")
    fields = _PUBLIC_DASHBOARD_EVENT_FIELDS.get(event_name)
    if fields is None:
        return None
    return {key: event[key] for key in fields if key in event}


def _record_worker_result(state: dict[str, Any], result: WorkerRunResult) -> None:
    """Keep readiness fail-closed after an item-level worker failure."""

    state["last_result"] = {
        "claimed": result.claimed,
        "processed": result.processed,
        "retried": result.retried,
        "dead": result.dead,
        "lost_lease": result.lost_lease,
        "persisted_events": len(result.persisted),
    }
    state["retried_total"] += result.retried
    state["dead_total"] += result.dead
    state["lost_lease_total"] += result.lost_lease
    if result.dead:
        state["last_error_type"] = "WorkerDeadLetter"
    elif result.retried:
        state["last_error_type"] = "WorkerRetryPending"
    elif result.lost_lease:
        state["last_error_type"] = "WorkerLeaseLost"
    elif not any(
        state[name] for name in ("retried_total", "dead_total", "lost_lease_total")
    ):
        state["last_error_type"] = None


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WaterAdviceRequest(StrictRequest):
    batch_id: str | None = None
    validity_minutes: int = Field(default=15, ge=1, le=1440)


class AdviceReviewRequest(StrictRequest):
    decision: AdviceStatus
    comment: str | None = Field(default=None, max_length=2000)


class FeedingFactorsRequest(StrictRequest):
    water_temperature: float = Field(default=1.0, ge=0.0, le=2.0)
    dissolved_oxygen: float = Field(default=1.0, ge=0.0, le=2.0)
    water_quality: float = Field(default=1.0, ge=0.0, le=2.0)
    climate: float = Field(default=1.0, ge=0.0, le=2.0)
    feeding_activity: float = Field(default=1.0, ge=0.0, le=2.0)


class FeedingPlanRequest(StrictRequest):
    batch_id: str = Field(min_length=1, max_length=128)
    species: str = Field(min_length=1, max_length=128)
    growth_stage: str = Field(min_length=1, max_length=128)
    policy_version: str = Field(min_length=1, max_length=64)
    base_feed_rate: float = Field(gt=0.0, le=1.0)
    already_fed_today_kg: float = Field(default=0.0, ge=0.0)
    remaining_windows: int = Field(default=1, ge=1, le=24)
    machine_and_batch_limit_kg: float = Field(gt=0.0)
    valid_minutes: int = Field(default=15, ge=1, le=1440)
    factors: FeedingFactorsRequest = Field(default_factory=FeedingFactorsRequest)


class FeedingTransitionRequest(StrictRequest):
    target: FeedingPlanStatus
    comment: str | None = Field(default=None, max_length=2000)


class FeedingCommandRequest(StrictRequest):
    machine_id: str = Field(min_length=1, max_length=128)
    calibration_version: str = Field(min_length=1, max_length=64)
    rate_kg_per_sec: float = Field(gt=0.0, le=100.0)
    calibrated_at: datetime
    fed_or_reserved_today_kg: float = Field(default=0.0, ge=0.0)


def _parse_codes(raw: str | None) -> list[int] | None:
    if raw is None or not raw.strip():
        return None
    try:
        values = [int(value.strip()) for value in raw.split(",") if value.strip()]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="codes must be comma-separated integers") from exc
    try:
        for value in values:
            require_metric(value)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    values = list(dict.fromkeys(values))
    if len(values) > 12:
        raise HTTPException(status_code=422, detail="at most 12 metric codes per query")
    return values


def _timestamp_param(value: datetime | None, field: str) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise HTTPException(
            status_code=422, detail=f"{field} must include a timezone"
        )
    return int(value.astimezone(UTC).timestamp())


def create_app(
    *,
    settings: Settings | None = None,
    repository: PlatformRepository | None = None,
    service: PlatformService | None = None,
) -> FastAPI:
    current_settings = settings or Settings.from_env()
    database_runtime: DatabaseRuntime | None = None
    if service is not None:
        if repository is not None and service.repository is not repository:
            raise RuntimeError("service and repository must reference the same repository")
        current_repository = service.repository
        platform = service
    else:
        if repository is None and current_settings.storage_backend == "database":
            database_runtime = build_database_runtime(current_settings)
            current_repository = database_runtime.repository
            platform = PlatformService(
                current_settings,
                current_repository,
                rejection_sink=database_runtime.rejection_sink,
            )
        else:
            current_repository = repository or InMemoryPlatformRepository()
            platform = PlatformService(current_settings, current_repository)
    channel_read_enabled = os.getenv("HUAI_SENSOR_CONFIG_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    channel_reader = None
    if channel_read_enabled:
        channel_reader = (
            getattr(current_repository, "channel_read_repository", None)
            or getattr(current_repository, "channel_public_read_repository", None)
            or getattr(current_repository, "channel_reader", None)
        )
        if channel_reader is None and database_runtime is not None:
            # The database runtime already owns the password-free connection
            # factory.  Reuse it; the deployment DSN must resolve to
            # huahai_runtime, which has only the fixed read RPC privilege.
            channel_reader = ChannelReadRepository(
                database_runtime.inbox._connection_factory  # noqa: SLF001
            )
    guard = DemoAdminGuard(current_settings)
    test_ingest_guard = TestIngestGuard(current_settings)
    worker_state: dict[str, Any] = {
        "running": False,
        "last_error_type": None,
        "last_result": None,
        "retried_total": 0,
        "dead_total": 0,
        "lost_lease_total": 0,
    }
    generator_state: dict[str, Any] = {
        "enabled": current_settings.demo_generator_enabled,
        "profile": current_settings.demo_generator_profile,
        "running": False,
        "last_error_type": None,
        "last_result": None,
        "accepted_total": 0,
        "duplicate_total": 0,
    }

    async def worker_loop(runtime: DatabaseRuntime, stop: asyncio.Event) -> None:
        worker_state["running"] = True
        while not stop.is_set():
            try:
                result = await asyncio.to_thread(runtime.worker.process_once)
                _record_worker_result(worker_state, result)
                for persisted in result.persisted:
                    await platform.events.publish(
                        {
                            "event": persisted.event,
                            "node_id": persisted.station_id,
                            "code": persisted.code,
                            "metric": persisted.metric,
                            "value": persisted.value,
                            "unit": persisted.unit,
                            "timestamp": persisted.timestamp,
                            "quality": persisted.quality,
                            "source_type": persisted.source_type,
                            "time_source": persisted.time_source,
                            "trace_id": persisted.trace_id,
                        }
                    )
            except Exception as exc:
                worker_state["last_error_type"] = type(exc).__name__
                result = None
            if result is None or result.claimed == 0:
                with suppress(TimeoutError):
                    await asyncio.wait_for(
                        stop.wait(), timeout=current_settings.worker_poll_seconds
                    )
        worker_state["running"] = False

    def record_generation_result(result) -> None:
        generator_state["last_error_type"] = None
        generator_state["last_result"] = asdict(result)
        generator_state["accepted_total"] += result.accepted
        generator_state["duplicate_total"] += result.duplicates

    async def generator_loop(
        generator: ProtocolCadenceGenerator, stop: asyncio.Event
    ) -> None:
        while not stop.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=current_settings.demo_generator_tick_seconds,
                )
            if stop.is_set():
                break
            try:
                result = await generator.emit_due()
                record_generation_result(result)
            except Exception as exc:
                generator_state["last_error_type"] = type(exc).__name__
        generator_state["running"] = False

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.platform = platform
        app.state.database_runtime = database_runtime
        app.state.worker_state = worker_state
        worker_task: asyncio.Task[None] | None = None
        generator_task: asyncio.Task[None] | None = None
        stop_worker = asyncio.Event()
        stop_generator = asyncio.Event()
        if hasattr(current_repository, "readiness"):
            readiness = await asyncio.to_thread(current_repository.readiness)
            if not readiness.ready:
                raise RuntimeError("PostgreSQL/TDengine readiness check failed")
        if database_runtime is not None:
            worker_task = asyncio.create_task(
                worker_loop(database_runtime, stop_worker),
                name="huahai-iot-worker",
            )
            await asyncio.sleep(0)
        if current_settings.demo_generator_enabled:
            generator = ProtocolCadenceGenerator(
                platform,
                profile=current_settings.demo_generator_profile,
            )
            try:
                record_generation_result(await generator.emit_due())
            except Exception as exc:
                generator_state["last_error_type"] = type(exc).__name__
                raise RuntimeError("initial demo generator cycle failed") from exc
            generator_state["running"] = True
            generator_task = asyncio.create_task(
                generator_loop(generator, stop_generator),
                name="huahai-iot-demo-generator",
            )
        try:
            yield
        finally:
            stop_worker.set()
            stop_generator.set()
            if worker_task is not None:
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task
            if generator_task is not None:
                generator_task.cancel()
                with suppress(asyncio.CancelledError):
                    await generator_task

    app = FastAPI(
        title="华海农业物联网 API",
        version="0.1.0",
        description="v2.1遥测、原始查询、审核建议和受控投喂MVP",
        lifespan=lifespan,
    )
    app.state.platform = platform
    app.state.database_runtime = database_runtime
    app.state.worker_state = worker_state
    app.state.generator_state = generator_state

    @app.exception_handler(ProtocolValidationError)
    async def protocol_error(_, exc: ProtocolValidationError):
        return JSONResponse(
            status_code=422,
            content={"status": "REJECTED", "reason_code": exc.reason_code, "detail": exc.detail},
        )

    @app.exception_handler(NotFoundError)
    async def not_found(_, exc: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ConflictError)
    async def conflict(_, exc: ConflictError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ApplicationError)
    async def application_error(_, exc: ApplicationError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(AdviceError)
    async def advice_error(_, exc: AdviceError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.middleware("http")
    async def legacy_dashboard_boundary(request: Request, call_next):
        # 独立大屏上线时同时封闭旧接口，不能只隐藏旧 HTML 入口。
        path = request.url.path
        if (not current_settings.public_dashboard_enabled
                and request.method in {"GET", "HEAD"}
                and (path == "/api/iot/v1/stations"
                     or path.startswith(("/api/iot/v1/stations/", "/api/iot/v1/dashboard/")))):
            return JSONResponse(status_code=404, content={"detail": "Not found"},
                                headers={"Cache-Control": "no-store"})
        return await call_next(request)

    @app.exception_handler(FeedingError)
    async def feeding_error(_, exc: FeedingError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(DurableDomainStorageUnavailable)
    async def durable_domain_unavailable(_, exc: DurableDomainStorageUnavailable):
        return JSONResponse(
            status_code=503,
            content={"reason_code": "durable_domain_storage_unavailable", "detail": str(exc)},
        )

    @app.exception_handler(TDengineQueryError)
    async def tdengine_query_unavailable(_, exc: TDengineQueryError):
        return JSONResponse(
            status_code=503 if exc.retryable else 502,
            content={"reason_code": "tdengine_query_failed", "detail": str(exc)},
        )

    @app.exception_handler(ValueError)
    async def invalid_request(_, exc: ValueError):
        return JSONResponse(
            status_code=422,
            content={"reason_code": "invalid_request", "detail": str(exc)},
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "environment": current_settings.environment}

    @app.get("/readyz")
    async def readyz():
        response: dict[str, Any] = {
            "status": "ready",
            "environment": current_settings.environment,
            "storage_backend": platform.storage_mode,
        }
        if hasattr(current_repository, "readiness"):
            readiness = await asyncio.to_thread(current_repository.readiness)
            response["dependencies"] = {
                "postgres": readiness.postgres,
                "tdengine": readiness.tdengine,
            }
            response["worker"] = dict(worker_state)
            if not readiness.ready or (
                database_runtime is not None
                and (
                    not worker_state["running"]
                    or worker_state["last_error_type"] is not None
                )
            ):
                raise HTTPException(status_code=503, detail=response)
        response["test_generator"] = dict(generator_state)
        if current_settings.demo_generator_enabled and (
            not generator_state["running"]
            or generator_state["last_error_type"] is not None
        ):
            raise HTTPException(status_code=503, detail=response)
        return response

    @app.get("/api/iot/v1/metrics")
    async def metrics():
        values = []
        for metric in iter_metrics():
            payload = serializable(metric)
            sanity_range = physical_sanity_range(metric.code)
            payload["valid_min"] = None if sanity_range is None else sanity_range[0]
            payload["valid_max"] = None if sanity_range is None else sanity_range[1]
            values.append(payload)
        return values

    @app.post("/api/iot/v1/ingest/test")
    async def ingest_test(
        http_request: Request,
        payload: Annotated[dict[str, Any], Body()],
        _authorized: None = Depends(test_ingest_guard.require),  # noqa: B008
    ):
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        receipt = await platform.ingest_line(
            line,
            source_type=SourceType.TEST_GENERATOR,
            remote_address=http_request.client.host if http_request.client else None,
        )
        return asdict(receipt)

    @app.get("/api/iot/v1/dashboard/overview")
    async def overview():
        return await asyncio.to_thread(platform.overview)

    @app.get("/api/iot/v1/stations")
    async def stations():
        if hasattr(platform.repository, "station_summaries"):
            values = await asyncio.to_thread(platform.repository.station_summaries)
            return [
                serializable(item)
                for item in values
            ]
        station_ids = await asyncio.to_thread(platform.repository.station_ids)
        return [{"station_id": station_id} for station_id in station_ids]

    @app.get("/api/iot/v1/stations/{station_id}/aquaculture")
    async def aquaculture_snapshot(station_id: str):
        read = getattr(platform.repository, "aquaculture_snapshot", None)
        if read is None:
            raise HTTPException(status_code=503, detail="AQUACULTURE_UNAVAILABLE")
        try:
            value = await asyncio.to_thread(read, station_id)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="AQUACULTURE_UNAVAILABLE") from exc
        return JSONResponse(content=value, headers={"Cache-Control": "no-store"})

    @app.get("/api/iot/v1/stations/{station_id}/inspections")
    async def inspections(
        station_id: str,
        limit: int = Query(default=100, ge=1, le=500),
    ):
        if not hasattr(platform.repository, "inspections"):
            return []
        values = await asyncio.to_thread(
            platform.repository.inspections, station_id, limit=limit
        )
        return [
            serializable(item)
            for item in values
        ]

    @app.get("/api/iot/v1/stations/{station_id}/latest")
    async def latest(station_id: str, codes: str | None = None):
        values = await asyncio.to_thread(
            platform.latest, station_id, _parse_codes(codes)
        )
        return [
            telemetry_view(item)
            for item in values
        ]

    @app.get("/api/iot/v1/stations/{station_id}/channels")
    async def channel_read(
        station_id: str,
        max_points_per_channel: Annotated[int, Query(ge=1, le=120)] = 120,
    ):
        if not channel_read_enabled:
            raise HTTPException(status_code=404, detail="CHANNEL_READ_DISABLED")
        if channel_reader is None or not callable(getattr(channel_reader, "read", None)):
            raise HTTPException(status_code=503, detail="CHANNEL_READ_UNAVAILABLE")
        try:
            value = await asyncio.to_thread(
                channel_reader.read,
                station_id,
                max_points_per_channel=max_points_per_channel,
            )
        except ChannelReadError as error:
            raise HTTPException(status_code=error.status_code, detail=error.reason_code) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail="CHANNEL_READ_UNAVAILABLE") from error
        return JSONResponse(content=value, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/iot/v1/stations/{station_id}/series")
    async def series(
        station_id: str,
        codes: str | None = None,
        limit: Annotated[int, Query(ge=1, le=5000)] = 500,
        start_at: Annotated[datetime | None, Query()] = None,
        end_at: Annotated[datetime | None, Query()] = None,
        max_points_per_code: Annotated[
            int | None, Query(ge=1, le=500)
        ] = None,
        scan_limit_per_code: Annotated[int, Query(ge=1, le=4999)] = 2000,
    ):
        parsed_codes = _parse_codes(codes)
        if max_points_per_code is not None and not parsed_codes:
            raise HTTPException(
                status_code=422,
                detail="codes are required when max_points_per_code is used",
            )
        values = await asyncio.to_thread(
            platform.series,
            station_id,
            parsed_codes,
            limit=limit,
            start_timestamp=_timestamp_param(start_at, "start_at"),
            end_timestamp=_timestamp_param(end_at, "end_at"),
            max_points_per_code=max_points_per_code,
            scan_limit_per_code=scan_limit_per_code,
        )
        return [serializable(item) for item in values]

    @app.post("/api/iot/v1/stations/{station_id}/decision-advice/water-quality")
    async def create_advice(
        station_id: str,
        request: WaterAdviceRequest,
        _principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        advice = await platform.create_water_advice(
            station_id,
            batch_id=request.batch_id,
            validity_minutes=request.validity_minutes,
        )
        return serializable(advice)

    @app.get("/api/iot/v1/stations/{station_id}/decision-advice")
    async def list_advice(station_id: str):
        advice_values = await asyncio.to_thread(
            platform.repository.advice_for_station, station_id
        )
        return [
            serializable(item)
            for item in advice_values
            if is_dashboard_visible(item)
        ]

    @app.get("/api/iot/v1/admin/stations/{station_id}/decision-advice")
    async def list_advice_for_review(
        station_id: str,
        _principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        advice_values = await asyncio.to_thread(
            platform.repository.advice_for_station, station_id
        )
        return [
            serializable(item)
            for item in advice_values
        ]

    @app.post("/api/iot/v1/decision-advice/{advice_id}/review")
    async def review(
        advice_id: str,
        request: AdviceReviewRequest,
        principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        advice = await platform.review_water_advice(
            advice_id,
            decision=request.decision,
            reviewer=principal.subject,
            comment=request.comment,
        )
        return serializable(advice)

    @app.post("/api/iot/v1/stations/{station_id}/feeding-plans")
    async def create_plan(
        station_id: str,
        request: FeedingPlanRequest,
        principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        factors = FeedingFactors(**request.factors.model_dump())
        policy = FeedingPolicy(
            species=request.species,
            growth_stage=request.growth_stage,
            version=request.policy_version,
            base_feed_rate=request.base_feed_rate,
            approved_by=principal.subject,
        )
        plan = await platform.create_feed_plan(
            station_id,
            # The demo model deliberately derives the executable node instead
            # of accepting a caller-selected cross-station target.  Production
            # will replace this one-to-one mapping with the device registry.
            node_id=station_id,
            batch_id=request.batch_id,
            policy=policy,
            already_fed_today_kg=request.already_fed_today_kg,
            remaining_windows=request.remaining_windows,
            machine_and_batch_limit_kg=request.machine_and_batch_limit_kg,
            valid_minutes=request.valid_minutes,
            factors=factors,
        )
        submitted = await platform.transition_feed_plan(
            plan.plan_id,
            target=FeedingPlanStatus.PENDING_REVIEW,
            actor="rule-engine",
            comment="generated plan submitted for independent review",
        )
        return serializable(submitted)

    @app.post("/api/iot/v1/feeding-plans/{plan_id}/transition")
    async def transition_plan(
        plan_id: str,
        request: FeedingTransitionRequest,
        principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        user_allowed_targets = {
            FeedingPlanStatus.APPROVED,
            FeedingPlanStatus.REJECTED,
            FeedingPlanStatus.CANCELLED,
        }
        if request.target not in user_allowed_targets:
            raise ApplicationError(
                "execution states require a dedicated sender or authenticated receipt"
            )
        plan = await platform.transition_feed_plan(
            plan_id,
            target=request.target,
            actor=principal.subject,
            comment=request.comment,
        )
        return serializable(plan)

    @app.post("/api/iot/v1/feeding-plans/{plan_id}/command")
    async def create_command(
        plan_id: str,
        request: FeedingCommandRequest,
        _principal: Principal = Depends(guard.require),  # noqa: B008
    ):
        now = datetime.now(UTC)
        calibration = FeederCalibration(
            machine_id=request.machine_id,
            version=request.calibration_version,
            rate_kg_per_sec=request.rate_kg_per_sec,
            calibrated_at=request.calibrated_at,
        )
        context = FeedingControlContext(
            fed_or_reserved_today_kg=request.fed_or_reserved_today_kg,
        )
        command = await platform.build_feed_command(
            plan_id, calibration=calibration, context=context, now=now
        )
        return {
            "command_status": "PENDING_NOT_DISPATCHED",
            "command": serializable(command),
            "wire_message": command.to_protocol_message(),
        }

    @app.websocket("/api/iot/v1/dashboard/stream")
    async def dashboard_stream(websocket: WebSocket):
        if not current_settings.public_dashboard_enabled:
            await websocket.close(code=1008, reason="legacy dashboard disabled")
            return
        origin = websocket.headers.get("origin")
        host = websocket.headers.get("host")
        if origin and host and urlsplit(origin).netloc.lower() != host.lower():
            await websocket.close(code=1008, reason="cross-origin stream denied")
            return
        await websocket.accept()
        try:
            async with platform.events.subscribe() as queue:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=30)
                    except TimeoutError:
                        event = {
                            "event": "stream.heartbeat",
                            "timestamp": int(datetime.now(UTC).timestamp()),
                        }
                        await websocket.send_json(event)
                        continue
                    public_event = _public_dashboard_event(event)
                    if public_event is not None:
                        await websocket.send_json(public_event)
        except WebSocketDisconnect:
            return

    return app


app = create_app()


__all__ = ["app", "create_app"]
