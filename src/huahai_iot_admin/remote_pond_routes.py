"""塘界补画/确认与逐期观测；所有读写从原遥感资源授权入口进入。"""

import hashlib
from copy import deepcopy
from typing import Literal
from uuid import uuid4

from fastapi import Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot import pond_catalog as ponds
from huahai_iot import remote_sensing_store as store

from .metadata_repository import MetadataRepositoryError
from .pond_standards import measured_snapshot, remote_changes


class BoundaryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    label: str = Field(min_length=1, max_length=80)
    source_pond_id: str | None = Field(default=None, max_length=36)
    boundary: dict | None = None


class PondProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    pond_id: str = Field(min_length=36, max_length=36)
    water_type: Literal["UNCONFIRMED", "FRESH", "BRACKISH"]
    point_id: str | None = Field(default=None, max_length=36)


def install_pond_routes(
    app, *, resource, can_edit, station_for, boundary_store, reply, fail, clock, live_root, reader=None
):
    prefix = "/api/iot/admin/v1/remote-sensing/{dataset_id}"

    def write_lock(request: Request, dataset_id: str):
        resource(request, dataset_id, write=True)
        try:
            with boundary_store.publication_guard():
                yield
        except MetadataRepositoryError as error:
            fail(error.status_code, error.reason_code)

    def state_for(value, principal, roles):
        station = station_for(principal.user, roles, value["station_id"])
        if station is None:
            fail()
        try:
            state = boundary_store.get(station, ponds.scope_key(value))
        except MetadataRepositoryError as error:
            fail(error.status_code, error.reason_code)
        state = state or {"storage_version": 0, "entries": [], "idempotency": {}}
        state.setdefault("profiles", {})
        return station, state

    def idempotency(request, principal, state, body):
        raw_key = request.headers.get("Idempotency-Key", "").strip()
        if not raw_key or len(raw_key) > 256:
            fail(428, "IDEMPOTENCY_KEY_REQUIRED")
        key = hashlib.sha256((principal.user.user_id + "|" + raw_key).encode()).hexdigest()
        digest = store.digest(store.json_bytes(body.model_dump()))
        prior = state["idempotency"].get(key)
        if prior and prior["digest"] != digest:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return key, digest, prior

    def save(request, station, value, state, expected, key, digest, result):
        state["idempotency"][key] = {"digest": digest, "result": result}
        state["idempotency"] = dict(list(state["idempotency"].items())[-64:])
        try:
            boundary_store.save(station, ponds.scope_key(value), expected, state)
        except MetadataRepositoryError as error:
            if error.reason_code in {"VERSION_CONFLICT", "SERIALIZATION_CONFLICT"}:
                try:
                    latest = boundary_store.get(station, ponds.scope_key(value))
                except MetadataRepositoryError as read_error:
                    fail(read_error.status_code, read_error.reason_code)
                replay = (latest or {}).get("idempotency", {}).get(key)
                if replay:
                    if replay["digest"] != digest:
                        fail(409, "IDEMPOTENCY_CONFLICT")
                    return reply(request, replay["result"])
            fail(error.status_code, error.reason_code)
        return reply(request, result)

    def overlay(value, state):
        entries = {p["pond_id"]: deepcopy(p) for p in value["ponds"]}
        for record in state["entries"]:
            old = entries.get(record["pond_id"])
            entries[record["pond_id"]] = {
                **(old or {}),
                **{k: deepcopy(record[k]) for k in ("pond_id", "label", "boundary", "source")},
                "verification": "CONFIRMED",
                "first_seen_at": (old or {}).get("first_seen_at", record["created_at"]),
                "last_observed_at": (old or {}).get("last_observed_at"),
                "observation": (old or {}).get(
                    "observation",
                    {
                        "status": "NOT_EFFECTIVELY_OBSERVED",
                        "observed_at": value["observed_at"],
                        "water_area_m2": None,
                        "water_quality": None,
                        "reason": "AWAITING_OBSERVATION",
                    },
                ),
            }
        return [
            p
            | {
                "profile": state["profiles"].get(
                    p["pond_id"], {"water_type": "UNCONFIRMED", "point_id": None}
                )
            }
            for p in entries.values()
        ]

    def detail_extra(value, principal, roles):
        if not value.get("pond_catalog_version"):
            return {}
        _, state = state_for(value, principal, roles)
        return {
            "pond_catalog_version": value["pond_catalog_version"],
            "image_bbox_wgs84": value["image_bbox_wgs84"],
            "ponds": overlay(value, state),
            "boundary_version": state["storage_version"],
            "can_edit_boundaries": can_edit(principal, roles, value),
        }

    @app.post(prefix + "/pond-boundaries", dependencies=[Depends(write_lock)])
    def create_boundary(dataset_id: str, body: BoundaryCreate, request: Request):
        value, principal, roles = resource(request, dataset_id, write=True)
        if not value.get("pond_catalog_version") or not can_edit(principal, roles, value):
            fail(403, "SCREEN_PERMISSION_REQUIRED")
        station, state = state_for(value, principal, roles)
        key, digest, prior = idempotency(request, principal, state, body)
        if prior:
            return reply(request, prior["result"])
        if state["storage_version"] != body.expected_version:
            fail(409, "VERSION_CONFLICT")
        label = body.label.strip()
        if not label or bool(body.source_pond_id) == bool(body.boundary):
            fail(422, "POND_BOUNDARY_INVALID")
        if body.source_pond_id:
            source = next(
                (
                    p
                    for p in value["ponds"]
                    if p["pond_id"] == body.source_pond_id and not p.get("superseded_by")
                ),
                None,
            )
            if source is None:
                fail()
            boundary, identifier, kind = source["boundary"], source["pond_id"], "SATELLITE_CONFIRMED"
        else:
            boundary, identifier, kind = body.boundary, str(uuid4()), "MANUAL"
            if len(overlay(value, state)) >= ponds.MAX_PONDS:
                fail(409, "POND_CATALOG_FULL")
            try:
                ponds.validate_drawing(boundary, value["bbox_wgs84"])
            except (ValueError, TypeError, KeyError) as error:
                fail(422, str(error) if isinstance(error, ValueError) else "POND_BOUNDARY_INVALID")
        existing = next((p for p in state["entries"] if p["pond_id"] == identifier), None)
        if existing:
            fail(409, "POND_BOUNDARY_ALREADY_CONFIRMED")
        if any(p["boundary"] == boundary for p in state["entries"]):
            fail(409, "POND_BOUNDARY_ALREADY_CONFIRMED")
        record = {
            "pond_id": identifier,
            "label": label,
            "boundary": boundary,
            "source": kind,
            "created_at": store.utc_text(clock()),
            "created_by": principal.user.user_id,
        }
        state["entries"].append(record)
        try:
            ponds.validate_manual(state["entries"], value["bbox_wgs84"])
        except (ValueError, TypeError, KeyError):
            fail(422, "POND_BOUNDARY_INVALID")
        result = {"entry": record, "boundary_version": body.expected_version + 1}
        return save(request, station, value, state, body.expected_version, key, digest, result)

    @app.post(prefix + "/pond-profile", dependencies=[Depends(write_lock)])
    def update_profile(dataset_id: str, body: PondProfile, request: Request):
        value, principal, roles = resource(request, dataset_id, write=True)
        if not value.get("pond_catalog_version") or not can_edit(principal, roles, value):
            fail(403, "SCREEN_PERMISSION_REQUIRED")
        station, state = state_for(value, principal, roles)
        key, digest, prior = idempotency(request, principal, state, body)
        if prior:
            return reply(request, prior["result"])
        if state["storage_version"] != body.expected_version:
            fail(409, "VERSION_CONFLICT")
        if not any(p["pond_id"] == body.pond_id for p in state["entries"]):
            fail(422, "POND_CONFIRMATION_REQUIRED")
        channels = reader.catalog(station) if reader else []
        if body.point_id is not None and not any(c.get("point_id") == body.point_id for c in channels):
            fail(422, "POND_POINT_OUTSIDE_BASE")
        profile = {
            "water_type": body.water_type,
            "point_id": body.point_id,
            "updated_at": store.utc_text(clock()),
        }
        state["profiles"][body.pond_id] = profile
        state["profile_pond_id"] = body.pond_id
        result = {"pond_id": body.pond_id, "profile": profile, "boundary_version": body.expected_version + 1}
        return save(request, station, value, state, body.expected_version, key, digest, result)

    @app.get(prefix + "/pond-check/{pond_id}")
    def check_pond(dataset_id: str, pond_id: str, request: Request):
        value, principal, roles = resource(request, dataset_id)
        if not value.get("pond_catalog_version"):
            fail()
        station, state = state_for(value, principal, roles)
        if not any(p["pond_id"] == pond_id for p in overlay(value, state)):
            fail()
        profile = state["profiles"].get(pond_id, {"water_type": "UNCONFIRMED", "point_id": None})
        try:
            result = measured_snapshot(
                reader,
                station,
                profile,
                clock(),
                boundary_store.checks(station, ponds.scope_key(value), pond_id),
            )
        except MetadataRepositoryError as error:
            fail(error.status_code, error.reason_code)
        return reply(
            request,
            {
                "dataset_id": value["dataset_id"],
                "pond_id": pond_id,
                "station_id": station.station_id,
                **result,
            },
        )

    @app.get(prefix + "/pond-history/{pond_id}")
    def pond_history(
        dataset_id: str,
        pond_id: str,
        request: Request,
        cursor: str | None = Query(default=None, min_length=1, max_length=96),
        limit: int = Query(default=24, ge=1, le=60),
    ):
        value, principal, roles = resource(request, dataset_id)
        if not value.get("pond_catalog_version"):
            fail()
        _, saved = state_for(value, principal, roles)
        if not any(p["pond_id"] == pond_id for p in overlay(value, saved)):
            fail()
        try:
            current = store.load_state(live_root())
            row = current["regions"].get(store.dataset_region(value["dataset_id"])) if current else None
            head = (row or {}).get("history_head")
            if head is None:
                return reply(
                    request,
                    {
                        "dataset_id": value["dataset_id"],
                        "pond_id": pond_id,
                        "station_id": value["station_id"],
                        "items": [],
                        "risk_notes": ["尚无已发布历史观测。"],
                        "next_cursor": None,
                    },
                )
            if cursor is not None and store.dataset_region(cursor) != store.dataset_region(
                value["dataset_id"]
            ):
                fail()
            selected = next(p for p in overlay(value, saved) if p["pond_id"] == pond_id)
            since = min(store.timestamp(selected["first_seen_at"]), store.timestamp(value["observed_at"]))
            samples, visited, times = [], set(), set()
            started, next_cursor, ident = cursor is None, None, head
            newest = None
            while ident is not None:
                if len(visited) >= 10000 or ident in visited:
                    raise ValueError("Invalid observation history chain")
                visited.add(ident)
                index = store.read_history_index(
                    ident, live_root(), ponds.scope_key(value), value["station_id"]
                )
                at = store.timestamp(index["observed_at"])
                if newest is not None and at > newest:
                    raise ValueError("Observation history moved forward")
                newest = at
                if ident == cursor:
                    started = True
                parent = index["previous_dataset_id"]
                if at not in times and started:
                    if at < since:
                        break
                    historic = store.read_json(live_root() / "history" / (ident + ".json"))
                    if (
                        historic["dataset_id"] != ident
                        or store.digest(store.json_bytes(historic)) != index["observations_sha256"]
                    ):
                        raise ValueError("Observation history integrity differs")
                    found = next((p for p in historic["ponds"] if p["pond_id"] == pond_id), None)
                    if found:
                        samples.append(
                            {
                                "dataset_id": ident,
                                **found["observation"],
                                "risk_notes": found.get("risk_notes"),
                            }
                        )
                        if len(samples) == limit:
                            next_cursor = parent
                            break
                times.add(at)
                ident = parent
            if not started:
                fail()
        except (OSError, ValueError, KeyError, TypeError):
            fail(503, "REMOTE_HISTORY_UNAVAILABLE")
        return reply(
            request,
            {
                "dataset_id": value["dataset_id"],
                "pond_id": pond_id,
                "station_id": value["station_id"],
                "items": samples,
                "risk_notes": (samples[0].get("risk_notes") or remote_changes(samples))
                if samples and cursor is None
                else [],
                "next_cursor": next_cursor,
            },
        )

    return detail_extra
