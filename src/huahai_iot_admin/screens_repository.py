"""CAS storage for independent screens. Production uses protected RPCs only."""

from copy import deepcopy
from threading import RLock

from psycopg.types.json import Jsonb

from .metadata_repository import MetadataRepositoryError


class MemoryScreenStore:
    def __init__(self):
        self._rows = {}
        self._lock = RLock()
        self.audit = []

    def get(self, kind, target):
        with self._lock:
            return deepcopy(self._rows.get((kind, target)))

    def save(self, kind, target, expected, state, *, action, reason):
        with self._lock:
            current = self._rows.get((kind, target))
            if (current or {}).get("storage_version", 0) != expected:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "Reload before saving.")
            state = deepcopy(state)
            state["storage_version"] = expected + 1
            self._rows[kind, target] = state
            self.audit.append({"kind": kind, "target": target, "action": action, "reason": reason})
            return deepcopy(state)


class PostgresScreenStore:
    def __init__(self, repository):
        self.repository = repository

    def validate_contract(self):
        available = self.repository._rpc(
            "SELECT to_regprocedure('admin_rpc.screen_get(text,uuid)') IS NOT NULL "
            "AND to_regprocedure('admin_rpc.screen_channels(uuid)') IS NOT NULL "
            "AND to_regprocedure('admin_rpc.screen_channel_summary("
            "uuid,uuid,text,bigint,bigint,integer)') IS NOT NULL "
            "AND to_regprocedure('admin_rpc.screen_save(text,uuid,bigint,jsonb,text,text)') IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='iot' AND c.relname='screen_configuration_state' "
            "AND NOT has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE'))"
        )
        if available is not True:
            raise RuntimeError("POSTGRES_SCREEN_RPC_CONTRACT_UNAVAILABLE")

    def _scope(self, kind, target):
        if kind == "organization":
            return {"organization_id": target}
        station = self.repository.get_station(target)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "Screen is unavailable.")
        return {"organization_id": station.organization_id, "station_id": target}

    def get(self, kind, target):
        return self.repository._protected_rpc(
            "station.read" if kind == "station" else "organization.read",
            "SELECT admin_rpc.screen_get(%s,%s::uuid)",
            (kind, target),
            **self._scope(kind, target),
        )

    def get_for_station(self, station):
        """Reuse the station read by this request; SQL rechecks its current scope."""
        return self.repository._protected_rpc(
            "station.read",
            "SELECT admin_rpc.screen_get(%s,%s::uuid)",
            ("station", station.station_id),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def published_context(self, station_id):
        value = self.repository._protected_rpc(
            "screen.read",
            "WITH frame AS MATERIALIZED (SELECT admin_rpc.get_station(%s::text) AS station) "
            "SELECT jsonb_build_object('station',station, "
            "'organization',CASE WHEN station IS NULL THEN NULL ELSE "
            "admin_rpc.get_organization((station->>'organization_id')::uuid) END, "
            "'state',CASE WHEN station IS NULL THEN NULL ELSE "
            "admin_rpc.screen_get('station',%s::uuid) END) FROM frame",
            (station_id, station_id),
        )
        station = self.repository._station(value["station"]) if value["station"] is not None else None
        organization = self.repository._organization(value["organization"]) if value["organization"] is not None else None
        return station, organization, value["state"]

    def directory_stations(self):
        values = self.repository._protected_rpc(
            "station.read",
            "SELECT COALESCE(jsonb_agg(value ORDER BY station_id),'[]'::jsonb) "
            "FROM admin_rpc.screen_directory_stations()",
        )
        return [self.repository._station(value) for value in values]

    def directory_states(self, stations):
        if not stations:
            return {}
        # 一次授权读取当前页候选；每个基地仍通过原有的大屏权限检查。
        values = self.repository._protected_rpc(
            "station.read",
            "SELECT COALESCE(jsonb_object_agg(target::text, "
            "admin_rpc.screen_get('station',target)->'screen'),'{}'::jsonb) "
            "FROM unnest(%s::uuid[]) AS target",
            ([station.station_id for station in stations],),
        )
        return {key: {"screen": value} if value is not None else None for key, value in values.items()}

    def save(self, kind, target, expected, state, *, action, reason):
        for attempt in range(3):
            try:
                return self.repository._protected_rpc(
                    "screen.publish" if action in {"screen.publish", "screen.rollback", "screen.status", "screen.template.publish"}
                    else "screen.configure" if kind == "station" else "screen.template.manage",
                    "SELECT admin_rpc.screen_save(%s,%s::uuid,%s,%s,%s,%s)",
                    (kind, target, expected, Jsonb(state), action, reason),
                    write=True,
                    **self._scope(kind, target),
                )
            except MetadataRepositoryError as exc:
                if exc.reason_code != "SERIALIZATION_CONFLICT" or attempt == 2:
                    raise
