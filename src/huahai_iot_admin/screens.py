"""Authenticated independent base screens and versioned configuration."""

import json
from collections import deque
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated, Literal
from secrets import token_bytes
from uuid import UUID, uuid4

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot.database import TDengineQueryError

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .screens_channels import ScreenChannelReader, channel_observation
from .screens_repository import MemoryScreenStore, PostgresScreenStore


class ChannelRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gateway_id: str = Field(min_length=1, max_length=128)
    channel_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class ScreenConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    title: str = Field(default="基地数据大屏", min_length=1, max_length=100)
    company_name: str = Field(default="", max_length=100)
    footer: str = Field(default="", max_length=200)
    theme: Literal["ocean", "forest", "slate"] = "ocean"
    font_size: Literal["normal", "large"] = "normal"
    layout: Literal["standard", "wide"] = "standard"
    modules: list[Literal["overview", "metrics", "trends", "devices", "alerts", "inspections", "advice"]] = (
        Field(default_factory=lambda: ["overview", "metrics", "trends", "devices", "alerts"], max_length=7)
    )
    channel_refs: list[ChannelRef] = Field(default_factory=list, max_length=64)
    metric_codes: list[int] = Field(default_factory=list, max_length=32)
    refresh_seconds: Literal[15, 30, 60] = 30
    trend_hours: Literal[1, 6, 24] = 24


class DraftPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    config: ScreenConfig


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_draft_version: int = Field(ge=1)
    expected_screen_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)


class Rollback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: str
    expected_screen_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)


class ScreenStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_screen_version: int = Field(ge=0)
    status: Literal["ACTIVE", "DISABLED"]
    reason: str = Field(min_length=1, max_length=500)


class ProfilePublish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=500)


READ_ROLES = {
    SystemRole.PLATFORM_SUPER_ADMIN,
    SystemRole.AUDITOR,
    SystemRole.ORG_ADMIN,
    SystemRole.STATION_OPERATOR,
    SystemRole.VIEWER,
}
WRITE_ROLES = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}


def install_screen_routes(
    app, *, repository, require_session, success, api_error, clock=None, store=None, channel_reader=None,
    farm_service=None,
):
    repo = repository
    now = clock or (lambda: datetime.now(UTC))
    store = store or (PostgresScreenStore(repo) if hasattr(repo, "_protected_rpc") else MemoryScreenStore())
    app.state.screen_store = store
    channel_reader = channel_reader or (
        ScreenChannelReader(repo) if isinstance(store, PostgresScreenStore) else None
    )
    data_slots = BoundedSemaphore(8)
    company_slots = {}
    station_slots = {}
    rate_lock = Lock()
    rate_windows = {}
    prefix = "/api/iot/admin/v1"

    def fail(code=404, reason="RESOURCE_NOT_FOUND"):
        message = (
            "请先选择塘口或地块后查看监测数据。" if reason == "POND_REQUIRED"
            else "大屏资源不存在或当前不可访问" if code == 404 else reason
        )
        raise api_error(code, reason, message)

    def call(fn):
        try:
            return fn()
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, exc.message) from exc

    def reply(request, value):
        response = success(request, value)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def actor(request, write=False):
        principal = call(
            lambda: require_session(request, csrf=write and request.method not in ("GET", "HEAD"))
        )
        expiry = dict(principal.user.role_valid_until)
        roles = {r for r in principal.user.roles if r not in expiry or expiry[r] > now()}
        if not roles & (WRITE_ROLES if write else READ_ROLES) and not getattr(
            request.state, "function_permission_granted", False
        ):
            fail(403, "SCREEN_PERMISSION_REQUIRED")
        with rate_lock:
            tick = monotonic()
            if len(rate_windows) > 10000:
                for key in list(rate_windows):
                    if not rate_windows[key] or rate_windows[key][-1] < tick - 60:
                        del rate_windows[key]
            window = rate_windows.setdefault(principal.user.user_id, deque())
            while window and window[0] < tick - 60:
                window.popleft()
            if len(window) >= 120:
                fail(429, "SCREEN_RATE_LIMITED")
            window.append(tick)
        return principal, roles

    def visible(user, roles, station, *, write=False, organizations=None):
        from .permission_context import has_company_full_access, permits_resource, pond_station_access

        if not permits_resource(user, station.organization_id):
            return False
        if station.status != "ACTIVE":
            return False
        organization = (
            organizations.get(station.organization_id)
            if organizations is not None
            else call(lambda: repo.get_organization(station.organization_id))
        )
        if organization is None or organization.status != "ACTIVE":
            return False
        org_expiry = dict(user.organization_scope_valid_until)
        station_expiry = dict(user.station_scope_valid_until)
        global_scope = SystemRole.PLATFORM_SUPER_ADMIN in roles or (not write and SystemRole.AUDITOR in roles)
        if not global_scope and (
            station.organization_id not in user.organization_scopes
            or org_expiry.get(station.organization_id, now() + timedelta(days=1)) <= now()
        ):
            return False
        restricted = getattr(user, "has_station_scope_limit", bool(user.station_scopes or station_expiry))
        if has_company_full_access(user, station.organization_id):
            return True
        scoped = pond_station_access(user, station.organization_id, station.station_id)
        if scoped is not None:
            return scoped
        return not restricted or (
            station.station_id in user.station_scopes
            and station_expiry.get(station.station_id, now() + timedelta(days=1)) > now()
        )

    def get_station(station_id):
        if isinstance(store, PostgresScreenStore):
            try:
                UUID(station_id)
            except ValueError:
                fail()
        return call(lambda: repo.get_station(station_id))

    def station_for(request, station_id, write=False):
        principal, roles = actor(request, write)
        station = get_station(station_id)
        if station is None or not visible(principal.user, roles, station, write=write):
            fail()
        return principal, station

    from .pond_boundaries import MemoryPondStore, PostgresPondStore
    from .remote_sensing import install_remote_sensing_routes

    def remote_station(user, roles, station_id):
        station = get_station(station_id)
        return station if station is not None and visible(user, roles, station) else None

    def remote_stations(user, roles):
        organizations = {o.organization_id: o for o in call(repo.list_organizations)}
        station_source = store.directory_stations if farm_service is not None and isinstance(store, PostgresScreenStore) else repo.list_stations
        return [s for s in call(station_source) if visible(user, roles, s, organizations=organizations)]

    install_remote_sensing_routes(
        app, actor=actor, reply=reply, fail=fail,
        station_for_dataset=remote_station,
        stations_for_jobs=remote_stations,
        boundary_store=(
            PostgresPondStore(repo) if isinstance(store, PostgresScreenStore) else MemoryPondStore()
        ),
        can_edit=lambda principal, roles, value: bool(roles & WRITE_ROLES) and bool(
            (station := remote_station(principal.user, roles, value["station_id"]))
            and visible(principal.user, roles, station, write=True)
        ),
        clock=now,
        channel_reader=channel_reader,
    )

    def station_json(station):
        value = {
            k: getattr(station, k)
            for k in [
                "station_id",
                "organization_id",
                "station_code",
                "data_truth",
                "truth_label",
                "source_type",
                "station_type",
                "province",
                "city",
                "district",
                "gateway_count",
                "sensor_count",
                "latitude",
                "longitude",
            ]
        } | {"station_name": station.name}
        if station.selection_only:
            for key in ("gateway_count", "sensor_count"):
                value.pop(key, None)
            value["selection_only"] = True
        return value

    def public_station(station):
        value = station_json(station)
        if farm_service is not None:
            value = {key: item for key, item in value.items() if key not in {"gateway_count", "sensor_count"}}
        return value

    def layout_snapshot(config, station):
        return {
            "revision_id": None, "layout_only": True,
            "mode": "LAYOUT_ONLY", "selection_state": "POND_SELECTION_REQUIRED",
            "observations": [], "devices": [], "alerts": [], "inspections": [], "advice": [],
            "channels": [], "history_channels": [], "legacy_observations": [], "legacy_alerts": [],
            "data_truth": station.data_truth, "truth_label": "布局预览，选塘或地块后查看数据",
            "module_status": {
                name: "POND_SELECTION_REQUIRED" if name in config["modules"] else "DISABLED"
                for name in ("overview", "metrics", "trends", "devices", "alerts", "inspections", "advice")
            } | {"legacy_alerts": "POND_SELECTION_REQUIRED" if "alerts" in config["modules"] else "DISABLED"
            },
            "retrieved_at": now().isoformat(),
        }

    def configuration_candidates(station):
        if farm_service is not None:
            return {"available_channels": [], "metrics": [], "candidate_state": "POND_SELECTION_REQUIRED"}
        codes = metrics(station)
        return {"available_channels": channels(station), "metrics": metric_details(codes)}

    def screen_metadata(station):
        return {
            "station_id": station.station_id,
            "organization_id": station.organization_id,
            "station_name": station.name,
            "slug": station.station_id,
            "status": "ACTIVE",
            "version": 0,
            "published_revision_id": None,
        }

    def directory_state(station):
        if isinstance(store, PostgresScreenStore):
            return call(lambda: store.get_for_station(station))
        return call(lambda: store.get("station", station.station_id))

    def initial(station):
        config = ScreenConfig(title=station.name).model_dump()
        profile = call(lambda: store.get("organization", station.organization_id))
        if profile and profile.get("published_revision_id"):
            config = deepcopy(
                next(
                    r["config"]
                    for r in profile["revisions"]
                    if r["revision_id"] == profile["published_revision_id"]
                )
            )
            config["title"] = station.name
        return {
            "storage_version": 0,
            "screen": screen_metadata(station),
            "draft": {"version": 0, "config": config},
            "revisions": [],
            "idempotency": {},
        }

    def state_for(station):
        return call(lambda station=station: store.get("station", station.station_id)) or initial(station)

    def metrics(station):
        gateways = {
            g.gateway_id
            for g in repo.list_gateways()
            if g.station_id == station.station_id and g.auth_status == "ACTIVE"
        }
        return {
            s.metric_code for s in repo.list_sensors() if s.gateway_id in gateways and s.status == "ACTIVE"
        }

    def metric_details(codes):
        return [
            {"code": item.code, "name": item.name, "unit": item.unit}
            for item in repo.list_metrics()
            if item.code in codes
        ]

    def channels(station):
        result = call(lambda: channel_reader.catalog(station)) if channel_reader else []
        if len(result) > 256:
            fail(422, "SCREEN_CHANNEL_LIMIT_EXCEEDED")
        return result

    def selected_channels(station, config):
        available = channels(station)
        refs = {(c["gateway_id"], c["channel_id"]) for c in config.get("channel_refs", [])}
        return [c for c in available if not refs or (c["gateway_id"], c["channel_id"]) in refs]

    def validate(config, station=None, *, current_resources=True):
        value = ScreenConfig.model_validate(config).model_dump()
        # Farm整合不枚举基地业务资源；实际保存仍由既有Postgres写RPC校验资源/发布范围。
        current_resources = current_resources and farm_service is None
        if len(set(value["modules"])) != len(value["modules"]) or len(set(value["metric_codes"])) != len(
            value["metric_codes"]
        ):
            fail(422, "SCREEN_DUPLICATE_RESOURCE")
        refs = [(item["gateway_id"], item["channel_id"]) for item in value["channel_refs"]]
        if len(set(refs)) != len(refs):
            fail(422, "SCREEN_RESOURCE_UNAVAILABLE")
        if station and current_resources and not set(value["metric_codes"]) <= metrics(station):
            fail(422, "SCREEN_RESOURCE_UNAVAILABLE")
        if station and current_resources:
            available = {(c["gateway_id"], c["channel_id"]) for c in channels(station)}
            if not set(refs) <= available:
                fail(422, "SCREEN_RESOURCE_UNAVAILABLE")
        if station is None and (value["metric_codes"] or value["channel_refs"]):
            fail(422, "TEMPLATE_STATION_RESOURCES_FORBIDDEN")
        return value

    def save(station, state, action, reason):
        return call(
            lambda: store.save(
                "station", station.station_id, state["storage_version"], state, action=action, reason=reason
            )
        )

    def published(request, slug, *, principal_roles=None, current_resources=True):
        principal, roles = principal_roles or actor(request)
        # Slugs are immutable station UUIDs in v1. Never resolve untrusted station codes.
        if farm_service is not None and isinstance(store, PostgresScreenStore):
            try:
                UUID(slug)
            except ValueError:
                fail()
            station, organization, state = call(lambda: store.published_context(slug))
            organizations = {organization.organization_id: organization} if organization is not None else {}
            if station is None or not visible(principal.user, roles, station, organizations=organizations):
                fail()
        else:
            station = get_station(slug)
            if station is None or not visible(principal.user, roles, station):
                fail()
            state = directory_state(station)
        if not state or state["screen"]["status"] != "ACTIVE" or not state["screen"]["published_revision_id"]:
            fail()
        revision = next(
            r for r in state["revisions"] if r["revision_id"] == state["screen"]["published_revision_id"]
        )
        validate(revision["config"], station, current_resources=current_resources)
        return station, state, revision

    def idem(request, state, payload):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key or len(key) > 256:
            fail(428, "IDEMPOTENCY_KEY_REQUIRED")
        key = sha256(key.encode()).hexdigest()
        digest = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        prior = state["idempotency"].get(key)
        if prior and prior["digest"] != digest:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return key, digest, prior

    def revision(config, state, user_id):
        return {
            "revision_id": str(uuid4()),
            "revision_no": len(state["revisions"]) + 1,
            "config": deepcopy(config),
            "published_by": user_id,
            "published_at": now().isoformat(),
            "hash": sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
        }

    def overview_value(page, total, limit, offset):
        return {
                "total": total,
                "offset": offset,
                "limit": limit,
                "items": [public_station(s) for s in page],
                "aggregation_scope": "filtered_page",
                "station_count": len(page),
                "test_station_count": sum(s.data_truth == "TEST_ONLY" for s in page),
                "field_station_count": sum(s.data_truth == "FIELD_VERIFIED" for s in page),
                "unknown_station_count": sum(
                    s.data_truth not in ("TEST_ONLY", "FIELD_VERIFIED") for s in page
                ),
                "gateway_count": None if farm_service is not None else sum(s.gateway_count for s in page),
                "sensor_count": None if farm_service is not None else sum(s.sensor_count for s in page),
            }

    @app.get(prefix + "/screens")
    def directory(
        request: Request,
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
        organization_id: str | None = None,
        station_type: str | None = None,
        source_type: str | None = None,
        include_overview: bool = False,
    ):
        principal, roles = actor(request)
        rows = []
        organizations = {o.organization_id: o for o in call(repo.list_organizations)}
        authorized = [
            s for s in (call(store.directory_stations) if farm_service is not None and isinstance(store, PostgresScreenStore) else call(repo.list_stations))
            if visible(principal.user, roles, s, organizations=organizations)
        ]
        candidates = [s for s in authorized
                      if (not organization_id or s.organization_id == organization_id)
                      and (not station_type or s.station_type == station_type)
                      and (not source_type or s.source_type == source_type)]
        station_by_id = {station.station_id: station for station in candidates}
        states = call(lambda: store.directory_states(candidates)) if isinstance(store, PostgresScreenStore) else None
        for station in candidates:
            can_configure = bool(roles & WRITE_ROLES) and visible(
                principal.user, roles, station, write=True, organizations=organizations
            )
            state = states.get(station.station_id) if states is not None else directory_state(station)
            if state and (
                can_configure
                or (state["screen"]["status"] == "ACTIVE" and state["screen"]["published_revision_id"])
            ):
                rows.append(
                    state["screen"]
                    | {
                        "station_type": station.station_type,
                        "source_type": station.source_type,
                        "data_truth": station.data_truth,
                        "can_configure": can_configure,
                    }
                )
            elif state is None and can_configure:
                rows.append(
                    screen_metadata(station)
                    | {
                        "station_type": station.station_type,
                        "source_type": station.source_type,
                        "data_truth": station.data_truth,
                        "can_configure": can_configure,
                    }
                )
        rows.sort(key=lambda r: r["station_id"])
        page_rows = rows[offset : offset + limit]
        data = {
                "items": page_rows,
                "total": len(rows),
                "offset": offset,
                "limit": limit,
                "filters": {
                    "organizations": [
                        {"organization_id": o.organization_id, "name": o.name}
                        for o in organizations.values()
                        if o.organization_id in {s.organization_id for s in authorized}
                    ],
                    "station_types": sorted({s.station_type for s in authorized}),
                    "source_types": sorted({s.source_type for s in authorized}),
                },
            }
        if include_overview:
            page = [station_by_id[row["station_id"]] for row in page_rows]
            data["overview"] = overview_value(page, len(rows), limit, offset)
        return reply(request, data)

    @app.get(prefix + "/screens/{slug}/bootstrap")
    def bootstrap(slug: str, request: Request):
        station, state, rev = published(request, slug)
        if farm_service is not None:
            public_revision = {
                **{key: rev.get(key) for key in ("revision_id", "revision_no", "published_at")},
                "config": {key: value for key, value in rev["config"].items() if key != "channel_refs"},
            }
            public_screen = {
                key: value for key, value in state["screen"].items()
                if key in {"station_id", "organization_id", "station_name", "slug", "status", "version",
                           "published_revision_id"}
            }
            return reply(request, {
                "station": public_station(station), "screen": public_screen, "revision": public_revision,
                "available_metric_codes": [], "available_channels": [], "metrics": [],
                "selection_state": "POND_SELECTION_REQUIRED",
                "capabilities": {"polling": False, "stream": False, "pond_selection_required": True},
            })
        available_codes = metrics(station)
        return reply(
            request,
            {
                "station": station_json(station),
                "screen": state["screen"],
                "revision": rev,
                "available_metric_codes": sorted(available_codes),
                "available_channels": channels(station),
                "metrics": metric_details(available_codes),
                "capabilities": {"polling": True, "stream": False},
            },
        )

    def public_observation(row):
        original = row.get("original") or {}
        overlay = row.get("effective_overlay") or {}
        return {
            k: row.get(k) for k in ["station_id", "gateway_id", "sensor_id", "metric_code", "observed_at"]
        } | {
            "value": overlay.get("display_value", original.get("value_text", row.get("value_text"))),
            "quality": overlay.get("quality", original.get("quality", row.get("quality"))),
            "invalidated": overlay.get("invalidated", False),
            "source_type": original.get("source_type", row.get("source_type")),
            "field_verified": original.get("field_verified", False),
        }

    @app.get(prefix + "/screens/{slug}/snapshot")
    def snapshot(slug: str, request: Request):
        station, state, rev = published(request, slug)
        return reply(request, snapshot_data(station, rev))

    def acquire_data(station):
        with rate_lock:
            company = company_slots.setdefault(station.organization_id, BoundedSemaphore(2))
            base = station_slots.setdefault(station.station_id, BoundedSemaphore(2))
        acquired = []
        for semaphore in (data_slots, company, base):
            if not semaphore.acquire(blocking=False):
                for held in reversed(acquired):
                    held.release()
                fail(429, "SCREEN_QUERY_BUSY")
            acquired.append(semaphore)

        def release():
            for held in reversed(acquired):
                held.release()

        return release

    def snapshot_data(station, rev):
        if farm_service is not None:
            fail(422, "POND_REQUIRED")
        release = acquire_data(station)
        try:
            return snapshot_data_inner(station, rev)
        finally:
            release()

    def snapshot_data_inner(station, rev):
        statuses = {}

        def module(name, reader):
            if name not in rev["config"]["modules"]:
                statuses[name] = "DISABLED"
                return []
            try:
                values = reader()
                statuses[name] = "OK" if values else "NO_DATA"
                return values
            except MetadataRepositoryError as exc:
                if exc.status_code in (401, 403, 404):
                    raise api_error(exc.status_code, exc.reason_code, exc.message) from exc
                if exc.status_code >= 500 or exc.reason_code in (
                    "CAPABILITY_UNAVAILABLE",
                    "TDENGINE_UNAVAILABLE",
                    "READ_PROXY_UNAVAILABLE",
                ):
                    statuses[name] = "UNAVAILABLE"
                    return []
                raise api_error(exc.status_code, exc.reason_code, exc.message) from exc
            except (TDengineQueryError, TimeoutError, ConnectionError, NotImplementedError):
                statuses[name] = "UNAVAILABLE"
                return []

        def legacy():
            if not metrics(station):
                return []
            query = getattr(repo, "query_latest_telemetry", None)
            if query is None:
                raise NotImplementedError("legacy telemetry reader unavailable")
            rows = query(station_ids=frozenset({station.station_id}), metric_code=None, observed_since=None)
            allowed = set(rev["config"]["metric_codes"]) or metrics(station)
            return [
                public_observation(r)
                for r in rows
                if r["station_id"] == station.station_id and r["metric_code"] in allowed
            ]

        observations = module("metrics", legacy)
        legacy_state = statuses.get("metrics")

        def v2():
            values = []
            selected = selected_channels(station, rev["config"])
            for gateway_id in sorted({c["gateway_id"] for c in selected}):
                context = {"station": station} if any(
                    c.get("collection_provenance") for c in selected if c["gateway_id"] == gateway_id
                ) else {}
                rows = channel_reader.observations(gateway_id, limit=1000, **context)
                for channel in (c for c in selected if c["gateway_id"] == gateway_id):
                    for row in rows:
                        item = channel_observation(row, channel, station)
                        if item is not None:
                            values.append(item)
            return values

        channel_values = module("metrics", v2)
        channel_state = statuses.get("metrics")
        observations += channel_values
        statuses["legacy_metrics"] = legacy_state
        statuses["channel_metrics"] = channel_state
        if "UNAVAILABLE" in (legacy_state, channel_state):
            statuses["metrics"] = "PARTIAL_UNAVAILABLE" if observations else "UNAVAILABLE"
        else:
            statuses["metrics"] = (
                "OK" if observations else ("DISABLED" if legacy_state == "DISABLED" else "NO_DATA")
            )
        alerts = module(
            "alerts",
            lambda: [
                {"alert_id": a.alert_id, "severity": a.severity, "status": a.status, "message": a.message}
                for a in repo.list_alerts()
                if a.station_id == station.station_id and a.status in ("OPEN", "ACKNOWLEDGED")
            ],
        )

        def inspections_read():
            batches = {b.batch_id for b in repo.list_batches() if b.station_id == station.station_id}
            return [
                {
                    "inspection_id": i.inspection_id,
                    "batch_id": i.batch_id,
                    "status": i.status,
                    "finalized_at": i.finalized_at.isoformat(),
                }
                for i in repo.list_inspections()
                if i.batch_id in batches and i.finalized_at and i.status in ("PASS", "FAIL", "INCONCLUSIVE")
            ]

        inspections = module("inspections", inspections_read)
        advices = module(
            "advice",
            lambda: [
                {
                    "advice_id": a.advice_id,
                    "title": a.title,
                    "content": a.content,
                    "severity": a.severity,
                    "valid_until": a.valid_until.isoformat() if a.valid_until else None,
                }
                for a in repo.list_advices()
                if a.station_id == station.station_id
                and a.review_status == "APPROVED"
                and a.valid_from <= now()
                and (a.valid_until is None or a.valid_until > now())
            ],
        )
        devices = module(
            "devices",
            lambda: [
                {
                    "gateway_id": g.gateway_id,
                    "gateway_code": g.gateway_code,
                    "auth_status": g.auth_status,
                    "online_status": "UNKNOWN",
                    "last_seen_at": None,
                }
                for g in repo.list_gateways()
                if g.station_id == station.station_id
            ],
        )
        return {
            "revision_id": rev["revision_id"],
            "devices": devices,
            "observations": observations,
            "alerts": alerts,
            "legacy_alerts": [],
            "inspections": inspections,
            "advice": advices,
            "module_status": {**statuses, "legacy_alerts": "DISABLED"},
            "data_truth": station.data_truth,
            "truth_label": station.truth_label,
            "retrieved_at": now().isoformat(),
        }

    @app.get(prefix + "/screens/{slug}/series")
    def series(
        slug: str,
        request: Request,
        time_from: datetime,
        time_to: datetime,
        metric_code: int | None = None,
        sensor_id: str | None = None,
        gateway_id: str | None = None,
        channel_id: str | None = None,
        buckets: int | None = Query(default=None, ge=12, le=96),
    ):
        station, state, rev = published(request, slug)
        if farm_service is not None:
            fail(422, "POND_REQUIRED")
        max_window = (
            timedelta(days=7) if gateway_id and channel_id and buckets is not None else timedelta(hours=24)
        )
        if not time_from.tzinfo or not time_to.tzinfo or not timedelta(0) < time_to - time_from <= max_window:
            fail(422, "SCREEN_QUERY_WINDOW_INVALID")
        if "trends" not in rev["config"]["modules"]:
            fail()
        if gateway_id or channel_id:
            if not gateway_id or not channel_id:
                fail(422, "SCREEN_CHANNEL_IDENTITY_REQUIRED")
            channel = next(
                (
                    c
                    for c in selected_channels(station, rev["config"])
                    if c["gateway_id"] == gateway_id and c["channel_id"] == channel_id
                ),
                None,
            )
            if channel is None:
                fail()
            if buckets is not None:
                release = acquire_data(station)
                try:
                    items = call(
                        lambda: channel_reader.summary(
                            station,
                            channel,
                            int(time_from.timestamp() * 1000),
                            int(time_to.timestamp() * 1000),
                            buckets,
                        )
                    )
                finally:
                    release()
                if not isinstance(items, list) or len(items) != buckets or any(
                    not isinstance(item, dict) or item.get("bucket_index") != index
                    for index, item in enumerate(items)
                ):
                    fail(503, "SCREEN_SUMMARY_INVALID")
                return reply(
                    request,
                    {
                        "revision_id": rev["revision_id"],
                        "items": items,
                        "aggregated": True,
                        "aggregation": "bucket_mean",
                        "sample_count": sum(int(item.get("sample_count", 0)) for item in items),
                        "data_truth": station.data_truth,
                    },
                )
            release = acquire_data(station)
            try:
                rows = call(
                    lambda: channel_reader.observations(
                        gateway_id,
                        channel_id,
                        since_ms=int(time_from.timestamp() * 1000),
                        until_ms=int(time_to.timestamp() * 1000),
                        limit=1000,
                        **({"station": station} if channel.get("collection_provenance") else {}),
                    )
                )
            finally:
                release()
            if len(rows) >= 1000:
                fail(422, "TELEMETRY_RESULT_TOO_LARGE")
            items = [channel_observation(r, channel, station) for r in rows]
            return reply(
                request, {"revision_id": rev["revision_id"], "items": [r for r in items if r is not None]}
            )
        if buckets is not None:
            fail(422, "SCREEN_SUMMARY_UNAVAILABLE")
        allowed = set(rev["config"]["metric_codes"]) or metrics(station)
        if metric_code not in allowed:
            fail()
        gateways = {g.gateway_id for g in repo.list_gateways() if g.station_id == station.station_id}
        matching = {
            s.sensor_id
            for s in repo.list_sensors()
            if s.gateway_id in gateways and s.metric_code == metric_code and s.status == "ACTIVE"
        }
        if sensor_id is not None and sensor_id not in matching:
            fail()
        if sensor_id is None and len(matching) > 1:
            fail(422, "SCREEN_SENSOR_IDENTITY_REQUIRED")
        release = acquire_data(station)
        try:
            rows = call(
                lambda: repo.query_telemetry_series(
                    station_ids=frozenset({station.station_id}),
                    metric_code=metric_code,
                    time_from=time_from,
                    time_to=time_to,
                )
            )
        finally:
            release()
        if len(rows) > 1000:
            fail(422, "TELEMETRY_RESULT_TOO_LARGE")
        return reply(
            request,
            {
                "revision_id": rev["revision_id"],
                "items": [
                    public_observation(r)
                    for r in rows
                    if r["station_id"] == station.station_id
                    and r["metric_code"] == metric_code
                    and (sensor_id is None or r["sensor_id"] == sensor_id)
                ],
            },
        )

    @app.get(prefix + "/screen-overview")
    def overview(
        request: Request,
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
        organization_id: str | None = None,
        station_type: str | None = None,
        source_type: str | None = None,
    ):
        principal, roles = actor(request)
        organizations = {o.organization_id: o for o in call(repo.list_organizations)}
        stations = [
            s
            for s in (call(store.directory_stations) if farm_service is not None and isinstance(store, PostgresScreenStore) else call(repo.list_stations))
            if visible(principal.user, roles, s, organizations=organizations)
            and (not organization_id or s.organization_id == organization_id)
            and (not station_type or s.station_type == station_type)
            and (not source_type or s.source_type == source_type)
        ]
        eligible = []
        needs_state = [station for station in stations if not (
            roles & WRITE_ROLES and visible(principal.user, roles, station, write=True, organizations=organizations)
        )]
        states = call(lambda: store.directory_states(needs_state)) if isinstance(store, PostgresScreenStore) else None
        for station in stations:
            if roles & WRITE_ROLES and visible(
                principal.user, roles, station, write=True, organizations=organizations
            ):
                eligible.append(station)
                continue
            state = states.get(station.station_id) if states is not None else directory_state(station)
            if state and state["screen"]["status"] == "ACTIVE" and state["screen"]["published_revision_id"]:
                eligible.append(station)
        stations = eligible
        stations.sort(key=lambda s: s.station_id)
        page = stations[offset : offset + limit]
        return reply(request, overview_value(page, len(stations), limit, offset))

    if farm_service is not None:
        from huahai_iot_farm.repository import FarmError

        from . import screen_pond_cameras, screen_pond_documents, screen_ponds

        document_page_key = token_bytes(32)

        def pond_frame(request, slug):
            principal, roles = actor(request)
            # 历史趋势仍受已发布白名单约束；设备移走不会抹除原塘的历史读取入口。
            station, state, rev = published(
                request, slug, principal_roles=(principal, roles), current_resources=False,
            )
            station_view = {key: value for key, value in station_json(station).items()
                            if key not in {"gateway_count", "sensor_count"}}
            screen_view = {key: state["screen"].get(key) for key in (
                "station_id", "organization_id", "station_name", "slug", "status", "version",
                "published_revision_id",
            )}
            config_view = {key: deepcopy(value) for key, value in rev["config"].items()
                           if key != "channel_refs"}
            frame = {"station": station_view, "screen": screen_view,
                     "revision": {
                         key: rev.get(key) for key in ("revision_id", "revision_no", "published_at")
                     },
                     "config": config_view}
            return principal, station, rev, frame

        def pond_reply(request, operation, frame=None):
            try:
                value = operation()
            except FarmError as error:
                raise api_error(error.status, error.code, error.message) from error
            return reply(request, {**(frame or {}), **value})

        @app.get(prefix + "/screens/{slug}/ponds")
        def pond_directory(slug: str, request: Request):
            principal, station, rev, frame = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.catalog(
                farm_service, principal.user, station, rev["revision_id"],
            ), frame)

        @app.get(prefix + "/screens/{slug}/pond-critical-alerts")
        def pond_critical(slug: str, request: Request, exclude_unit_id: UUID | None = None):
            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.critical(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], exclude_unit_id,
            ))

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/snapshot")
        def pond_snapshot(slug: str, unit_id: UUID, request: Request, include_history: bool = True, include_advice: bool = False):
            principal, station, rev, frame = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.snapshot(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], unit_id,
                repository=repo, include_history=include_history, advice_reader=channel_reader if include_advice else None,
            ), frame)

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/alerts/{alert_id}/explanation")
        def pond_alert_explanation(slug: str, unit_id: UUID, alert_id: UUID, request: Request):
            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.alert_explanation(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], unit_id, alert_id,
            ))

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/documents")
        def pond_documents(slug: str, unit_id: UUID, request: Request,
                           limit: int = Query(20, ge=1, le=50), cursor: str | None = Query(None, max_length=4096)):
            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_pond_documents.list_documents(
                farm_service, principal.user, station, rev["revision_id"], unit_id,
                page_key=document_page_key, cursor=cursor, limit=limit,
            ))

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/documents/{document_id}/versions/{version}/original")
        def pond_document_original(slug: str, unit_id: UUID, document_id: UUID, version: int, request: Request):
            from fastapi.responses import Response

            if version < 1:
                fail(422, "VALIDATION_FAILED")
            principal, station, rev, _ = pond_frame(request, slug)
            def read():
                metadata = screen_pond_documents.original_metadata(
                    farm_service, principal.user, station, rev["revision_id"], unit_id, document_id, version,
                )
                content = screen_pond_documents.original_bytes(farm_service, metadata)
                current_principal, current_station, current_rev, _ = pond_frame(request, slug)
                current = screen_pond_documents.original_metadata(
                    farm_service, current_principal.user, current_station, current_rev["revision_id"],
                    unit_id, document_id, version,
                )
                if any(current[key] != metadata[key] for key in (
                    "scope_fingerprint", "unit_id", "document_id", "version", "asset_id", "sha256", "byte_size", "content_type",
                )):
                    raise FarmError("SCREEN_POND_SCOPE_CHANGED", "资料或查看权限已变化，请重新读取", 409)
                return Response(content, media_type=current["content_type"],
                                headers=screen_pond_documents.original_headers(current))
            try:
                return read()
            except FarmError as error:
                raise api_error(error.status, error.code, error.message) from error

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/cameras")
        def pond_cameras(slug: str, unit_id: UUID, request: Request):
            principal, station, rev, frame = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_pond_cameras.views(
                farm_service, principal.user, station, rev["revision_id"], unit_id,
            ), frame)

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/cameras/{view_id}/photos")
        def pond_camera_photos(slug: str, unit_id: UUID, view_id: UUID, request: Request,
                               before: str | None = Query(None, max_length=200),
                               limit: int = Query(12, ge=1, le=50)):
            principal, station, rev, frame = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_pond_cameras.photos(
                farm_service, principal.user, station, rev["revision_id"], unit_id, view_id,
                before=before, limit=limit,
            ), frame)

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/camera-assets/{asset_id}")
        def pond_camera_asset(slug: str, unit_id: UUID, asset_id: UUID, request: Request):
            from fastapi.responses import Response

            principal, station, rev, _ = pond_frame(request, slug)

            def read():
                metadata = screen_pond_cameras.asset_metadata(
                    farm_service, principal.user, station, rev["revision_id"], unit_id, asset_id,
                )
                content = screen_pond_cameras.asset_bytes(farm_service, metadata)
                # 读完再核对一次：读文件期间大屏下线、权限或照片归属变了就不给
                current_principal, current_station, current_rev, _ = pond_frame(request, slug)
                current = screen_pond_cameras.asset_metadata(
                    farm_service, current_principal.user, current_station, current_rev["revision_id"],
                    unit_id, asset_id,
                )
                if any(current[key] != metadata[key] for key in ("scope_fingerprint", "unit_id", "asset_id")):
                    raise FarmError("SCREEN_POND_SCOPE_CHANGED", "照片或地块权限已变化，请重新读取", 409)
                return Response(content, media_type="image/jpeg",
                                headers=screen_pond_cameras.asset_headers(current))
            try:
                return read()
            except FarmError as error:
                raise api_error(error.status, error.code, error.message) from error

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/history-channels")
        def pond_history_channels(
            slug: str, unit_id: UUID, request: Request,
            time_from: datetime | None = None, time_to: datetime | None = None,
        ):
            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.history_channels(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], unit_id,
                start=time_from, end=time_to,
            ))

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/series")
        def pond_series(
            slug: str, unit_id: UUID, request: Request, time_from: datetime, time_to: datetime,
            gateway_id: UUID, point_id: Annotated[UUID, Query()],
            channel_id: str = Query(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"),
            metric_code: int = Query(ge=10000, le=99999),
            buckets: int = Query(48, ge=12, le=96),
            physical_asset_id: UUID | None = None,
            asset_id: str | None = Query(None, min_length=1, max_length=128),
            output_unit: str | None = Query(None, max_length=64),
            unregistered_source: bool = False,
        ):
            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_ponds.series(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], unit_id,
                start=time_from, end=time_to, gateway=gateway_id, channel=channel_id, point=point_id,
                metric=metric_code, buckets=buckets, physical=physical_asset_id, asset=asset_id,
                output_unit=output_unit, unregistered_source=unregistered_source,
            ))

        @app.get(prefix + "/screens/{slug}/ponds/{unit_id}/weather-series")
        def field_weather_series(
            slug: str, unit_id: UUID, request: Request, time_from: datetime, time_to: datetime,
            item: str = Query(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$"),
            buckets: int = Query(48, ge=12, le=96),
        ):
            from . import screen_fields

            principal, station, rev, _ = pond_frame(request, slug)
            return pond_reply(request, lambda: screen_fields.weather_series(
                farm_service, principal.user, station, rev["revision_id"], rev["config"], unit_id,
                item=item, start=time_from, end=time_to, buckets=buckets,
            ))

        @app.get(prefix + "/screen-overview/pond-alerts")
        def pond_alert_center(request: Request, organization_id: UUID | None = None,
                              station_id: UUID | None = None, unit_id: UUID | None = None):
            from .screen_pond_alerts import read as read_pond_alerts

            principal, roles = actor(request)
            organizations = {o.organization_id: o for o in call(repo.list_organizations)}
            stations = []
            for station in call(repo.list_stations):
                if organization_id and str(station.organization_id) != str(organization_id):
                    continue
                if station_id and str(station.station_id) != str(station_id):
                    continue
                if not visible(principal.user, roles, station, organizations=organizations):
                    continue
                if unit_id is None and roles & WRITE_ROLES and visible(
                    principal.user, roles, station, write=True, organizations=organizations
                ):
                    stations.append(station)
                    continue
                state = directory_state(station)
                if (
                    state and state["screen"]["status"] == "ACTIVE"
                    and state["screen"]["published_revision_id"]
                ):
                    stations.append(station)
            if (organization_id or station_id) and not stations:
                fail()
            return pond_reply(request, lambda: read_pond_alerts(
                farm_service, principal.user, stations, unit_id=unit_id,
            ))

    @app.get(prefix + "/stations/{station_id}/screen-draft")
    def get_draft(station_id: str, request: Request):
        _, station = station_for(request, station_id, True)
        state = state_for(station)
        return reply(
            request,
            {"screen": state["screen"], "draft": state["draft"], **configuration_candidates(station)},
        )

    @app.patch(prefix + "/stations/{station_id}/screen-draft")
    def patch_draft(station_id: str, body: DraftPatch, request: Request):
        _, station = station_for(request, station_id, True)
        state = state_for(station)
        if state["draft"]["version"] != body.expected_version:
            fail(409, "VERSION_CONFLICT")
        state["draft"] = {
            "version": body.expected_version + 1,
            "config": validate(body.config.model_dump(), station),
        }
        state = save(station, state, "screen.configure", "save draft")
        return reply(
            request,
            {"screen": state["screen"], "draft": state["draft"], **configuration_candidates(station)},
        )

    @app.post(prefix + "/stations/{station_id}/screen-preview")
    def preview(station_id: str, request: Request):
        principal, station = station_for(request, station_id, True)
        state = state_for(station)
        validate(state["draft"]["config"], station)
        return reply(
            request,
            {
                "screen": state["screen"],
                "draft": state["draft"],
                "station": public_station(station),
                "preview": True,
                "actor_id": principal.user.user_id,
                **(
                    {"layout_only": True, "mode": "LAYOUT_ONLY", "selection_state": "POND_SELECTION_REQUIRED"}
                    if farm_service is not None else {}
                ),
                "snapshot": layout_snapshot(state["draft"]["config"], station) if farm_service is not None
                else snapshot_data(station, {"revision_id": None, "config": state["draft"]["config"]}),
            },
        )

    @app.post(prefix + "/stations/{station_id}/screen-publish")
    def publish(station_id: str, body: Publish, request: Request):
        principal, station = station_for(request, station_id, True)
        state = state_for(station)
        key, digest, prior = idem(request, state, {"action": "publish", **body.model_dump()})
        if prior:
            return reply(request, prior["result"])
        if (
            state["draft"]["version"] != body.expected_draft_version
            or state["screen"]["version"] != body.expected_screen_version
        ):
            fail(409, "VERSION_CONFLICT")
        rev = revision(validate(state["draft"]["config"], station), state, principal.user.user_id)
        state["revisions"].append(rev)
        state["screen"].update(
            published_revision_id=rev["revision_id"], version=state["screen"]["version"] + 1
        )
        result = {"screen": deepcopy(state["screen"]), "revision": rev}
        state["idempotency"][key] = {"digest": digest, "result": result}
        save(station, state, "screen.publish", body.reason)
        return reply(request, result)

    @app.get(prefix + "/stations/{station_id}/screen-revisions")
    def history(station_id: str, request: Request):
        _, station = station_for(request, station_id, True)
        return reply(request, {"items": state_for(station)["revisions"]})

    @app.post(prefix + "/stations/{station_id}/screen-rollback")
    def rollback(station_id: str, body: Rollback, request: Request):
        principal, station = station_for(request, station_id, True)
        state = state_for(station)
        key, digest, prior = idem(request, state, {"action": "rollback", **body.model_dump()})
        if prior:
            return reply(request, prior["result"])
        if state["screen"]["version"] != body.expected_screen_version:
            fail(409, "VERSION_CONFLICT")
        old = next((r for r in state["revisions"] if r["revision_id"] == body.revision_id), None)
        if not old:
            fail()
        rev = revision(validate(old["config"], station), state, principal.user.user_id)
        state["revisions"].append(rev)
        state["screen"].update(
            published_revision_id=rev["revision_id"], version=state["screen"]["version"] + 1
        )
        result = {"screen": deepcopy(state["screen"]), "revision": rev}
        state["idempotency"][key] = {"digest": digest, "result": result}
        save(station, state, "screen.rollback", body.reason)
        return reply(request, result)

    @app.post(prefix + "/stations/{station_id}/screen-status")
    def status(station_id: str, body: ScreenStatus, request: Request):
        _, station = station_for(request, station_id, True)
        state = state_for(station)
        if state["screen"]["version"] != body.expected_screen_version:
            fail(409, "VERSION_CONFLICT")
        state["screen"].update(status=body.status, version=state["screen"]["version"] + 1)
        save(station, state, "screen.status", body.reason)
        return reply(request, state["screen"])

    def profile_for(request, organization_id, write=True):
        principal, roles = actor(request, write)
        expiry = dict(principal.user.organization_scope_valid_until)
        if SystemRole.PLATFORM_SUPER_ADMIN not in roles and (
            organization_id not in principal.user.organization_scopes
            or expiry.get(organization_id, now() + timedelta(days=1)) <= now()
        ):
            fail()
        org = repo.get_organization(organization_id)
        if org is None or org.status != "ACTIVE":
            fail()
        state = call(lambda: store.get("organization", organization_id)) or {
            "storage_version": 0,
            "version": 0,
            "config": ScreenConfig(company_name=org.name).model_dump(),
            "published_revision_id": None,
            "revisions": [],
            "idempotency": {},
        }
        return principal, state

    @app.get(prefix + "/organizations/{organization_id}/screen-profile")
    def get_profile(organization_id: str, request: Request):
        _, state = profile_for(request, organization_id)
        return reply(request, {k: v for k, v in state.items() if k not in ("storage_version", "idempotency")})

    @app.patch(prefix + "/organizations/{organization_id}/screen-profile")
    def patch_profile(organization_id: str, body: DraftPatch, request: Request):
        _, state = profile_for(request, organization_id)
        if state["version"] != body.expected_version:
            fail(409, "VERSION_CONFLICT")
        state.update(version=state["version"] + 1, config=validate(body.config.model_dump()))
        call(
            lambda: store.save(
                "organization",
                organization_id,
                state["storage_version"],
                state,
                action="screen.template.configure",
                reason="save company template",
            )
        )
        return reply(request, {k: v for k, v in state.items() if k not in ("storage_version", "idempotency")})

    @app.post(prefix + "/organizations/{organization_id}/screen-profile/publish")
    def publish_profile(organization_id: str, body: ProfilePublish, request: Request):
        principal, state = profile_for(request, organization_id)
        key, digest, prior = idem(request, state, body.model_dump())
        if prior:
            return reply(request, prior["result"])
        if state["version"] != body.expected_version:
            fail(409, "VERSION_CONFLICT")
        rev = revision(validate(state["config"]), state, principal.user.user_id)
        state["revisions"].append(rev)
        state.update(version=state["version"] + 1, published_revision_id=rev["revision_id"])
        result = {
            "version": state["version"],
            "revision": rev,
            "published_revision_id": rev["revision_id"],
            "config": state["config"],
        }
        state["idempotency"][key] = {"digest": digest, "result": result}
        call(
            lambda: store.save(
                "organization",
                organization_id,
                state["storage_version"],
                state,
                action="screen.template.publish",
                reason=body.reason,
            )
        )
        return reply(request, result)
