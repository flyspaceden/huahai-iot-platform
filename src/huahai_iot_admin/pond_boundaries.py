"""独立塘界档案CAS存储，复用大屏的身份/基地配置权限与数据库审计。"""

import fcntl
import os
import stat
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from threading import RLock

from psycopg.types.json import Jsonb

from .metadata_repository import MetadataRepositoryError


class MemoryPondStore:
    def __init__(self):
        self.rows = {}
        self.lock = RLock()
        self.audit = []

    def get(self, station, scope):
        with self.lock:
            return deepcopy(self.rows.get((station.station_id, scope)))

    def publication_guard(self):
        return nullcontext()

    def checks(self, station, scope, pond_id):
        return {"latest": None, "events": []}

    def save(self, station, scope, expected, state):
        with self.lock:
            key = (station.station_id, scope)
            old = self.rows.get(key)
            if (old or {}).get("storage_version", 0) != expected:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "Reload before saving.")
            state = deepcopy(state) | {"storage_version": expected + 1}
            self.rows[key] = state
            self.audit.append({"scope": scope, "before": deepcopy(old), "after": deepcopy(state)})
            return deepcopy(state)


class PostgresPondStore:
    def __init__(self, repository):
        self.repo = repository

    @contextmanager
    def publication_guard(self):
        try:
            descriptor = os.open("/run/huahai-remote-sensing-import.lock", os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as stream:
                meta = os.fstat(stream.fileno())
                if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0:
                    raise OSError("Invalid publication lock")
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                yield
        except OSError as error:
            raise MetadataRepositoryError(
                503, "REMOTE_PUBLICATION_BUSY", "影像发布中，请稍后重试。"
            ) from error

    def get(self, station, scope):
        return self.repo._protected_rpc(
            "station.read",
            "SELECT admin_rpc.pond_boundaries_get(%s::uuid,%s)",
            (station.station_id, scope),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def checks(self, station, scope, pond_id):
        return self.repo._protected_rpc(
            "station.read",
            "SELECT admin_rpc.pond_standard_checks(%s::uuid,%s,%s::uuid)",
            (station.station_id, scope, pond_id),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def save(self, station, scope, expected, state):
        for attempt in range(3):
            try:
                return self.repo._protected_rpc(
                    "screen.configure",
                    "SELECT admin_rpc.pond_boundaries_save(%s::uuid,%s,%s,%s)",
                    (station.station_id, scope, expected, Jsonb(state)),
                    write=True,
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                )
            except MetadataRepositoryError as error:
                if error.reason_code != "SERIALIZATION_CONFLICT" or attempt == 2:
                    raise
