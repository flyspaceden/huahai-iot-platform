"""Protocol-cadence server generator for an explicitly labelled test source.

Protocol telemetry values are encoded
as one v2.1 JSONL observation and enters :class:`PlatformService`, so protocol
validation, PostgreSQL inbox durability, metadata resolution and the TDengine
worker remain identical to the device path after authentication.

The multi-site profile additionally refreshes isolated PostgreSQL scenario
snapshots through its repository. These are not production protocol values.

The default aquaculture profile preserves the original single-site behavior.
The multi-site profile is enabled only together with governed PostgreSQL
TEST_GENERATOR metadata for the additional demonstration bases.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from typing import Protocol

from .metrics import MetricStatus, StorageTarget, require_metric
from .protocol import SourceType, TimeSource

AQUACULTURE_NODE_ID = "aquaculture_station_01"

# Exact display-data baseline from 展示数据说明 20260123. PostgreSQL-only
# computed/string facts are intentionally excluded from this periodic numeric
# telemetry generator; the station/batch catalog remains their authority.
AQUACULTURE_CODES = (
    41101,
    41102,
    41105,
    41107,
    41108,
    41201,
    41202,
    41203,
    41204,
    41206,
    41207,
    41208,
    41311,
    42401,
    42402,
    42403,
    42404,
    42406,
    42407,
    42411,
)

MULTI_SITE_CODES: dict[str, tuple[int, ...]] = {
    AQUACULTURE_NODE_ID: AQUACULTURE_CODES,
    "yangjiang_station_01": (
        41206,
        41201,
        41202,
        41203,
        41204,
        41207,
        41208,
        41101,
        41102,
        41105,
        41107,
        41108,
    ),
    "maoming_station_01": (
        41302,
        41301,
        41105,
        41101,
        41102,
        41107,
        41108,
        41303,
        41304,
        41307,
        41308,
        41309,
    ),
    "guizhou_station_01": (
        41101,
        41102,
        41302,
        41105,
        41107,
        41108,
        41301,
        41303,
        41304,
        41307,
        41308,
        41309,
    ),
    "guilin_station_01": (41201, 41302, 41102, 41101, 41105, 41107, 41202, 41206, 41207, 41301, 41303, 41304),
    "huizhou_station_01": (
        41302,
        41101,
        41206,
        41102,
        41105,
        41107,
        41201,
        41202,
        41207,
        41301,
        41303,
        41304,
    ),
    "crop_station_01": (41302, 41301, 41105, 41101, 41102, 41107, 41108, 41303, 41304, 41307, 41308, 41309),
    "mixed_station_01": (41206, 41302, 41101, 41102, 41105, 41107, 41201, 41202, 41207, 41301, 41303, 41304),
    "livestock_station_01": (42203, 42216, 41102, 41101, 41105, 41107, 41108, 42201, 42211, 42215),
    "poultry_station_01": (42301, 42310, 41102, 41101, 41105, 41107, 41108, 42304, 42305, 42306, 42312),
}


@dataclass(frozen=True, slots=True)
class ValueModel:
    baseline: float
    daily_amplitude: float
    short_amplitude: float
    minimum: float
    maximum: float
    digits: int
    integer: bool = False


VALUE_MODELS = {
    41101: ValueModel(25.5, 4.2, 0.4, -20.0, 55.0, 1),
    41102: ValueModel(70.0, 10.0, 1.5, 0.0, 100.0, 1),
    41105: ValueModel(28_000.0, 25_000.0, 1_200.0, 0.0, 120_000.0, 0),
    41107: ValueModel(620.0, 75.0, 18.0, 250.0, 2_500.0, 0),
    41108: ValueModel(5.0, 1.0, 0.4, 0.0, 50.0, 1),
    41201: ValueModel(24.6, 2.0, 0.25, 0.0, 45.0, 1),
    41202: ValueModel(7.42, 0.12, 0.03, 0.0, 14.0, 2),
    41203: ValueModel(10.0, 1.8, 0.6, 0.0, 2_000.0, 1),
    41204: ValueModel(720.0, 45.0, 12.0, 0.0, 100_000.0, 0),
    41206: ValueModel(6.82, 0.65, 0.18, 0.0, 30.0, 2),
    41207: ValueModel(0.20, 0.04, 0.015, 0.0, 20.0, 3),
    41208: ValueModel(0.05, 0.012, 0.005, 0.0, 20.0, 3),
    41311: ValueModel(120.0, 7.0, 2.0, 0.0, 100_000.0, 1),
    41301: ValueModel(24.8, 3.2, 0.35, -20.0, 70.0, 1),
    41302: ValueModel(61.0, 8.0, 1.2, 0.0, 100.0, 1),
    41303: ValueModel(1.25, 0.30, 0.08, 0.0, 20.0, 2),
    41304: ValueModel(6.65, 0.30, 0.06, 0.0, 14.0, 2),
    41307: ValueModel(85.0, 9.0, 2.0, 0.0, 200.0, 1),
    41308: ValueModel(28.0, 4.0, 1.0, 0.0, 100.0, 1),
    41309: ValueModel(145.0, 12.0, 3.0, 0.0, 300.0, 1),
    42201: ValueModel(95.0, 1.0, 0.2, 0.0, 500.0, 1),
    42203: ValueModel(300.0, 0.0, 0.0, 0.0, 10000.0, 0, True),
    42211: ValueModel(2400.0, 150.0, 30.0, 0.0, 10000.0, 1),
    42215: ValueModel(65.0, 12.0, 3.0, 0.0, 100.0, 1),
    42216: ValueModel(38.5, 0.3, 0.1, 35.0, 42.0, 1),
    42301: ValueModel(5000.0, 0.0, 0.0, 0.0, 100000.0, 0, True),
    42304: ValueModel(2.1, 0.12, 0.02, 0.0, 10.0, 2),
    # Egg count is derived from this test flock and its same-day rate below.
    42305: ValueModel(4400.0, 0.0, 0.0, 0.0, 5000.0, 0, True),
    42306: ValueModel(88.0, 4.0, 0.8, 0.0, 100.0, 1),
    42310: ValueModel(72.0, 10.0, 2.0, 0.0, 100.0, 1),
    42312: ValueModel(60.0, 15.0, 3.0, 0.0, 100.0, 1),
    42401: ValueModel(8.3, 0.35, 0.15, 0.0, 1_000.0, 2),
    42402: ValueModel(0.0, 0.0, 0.0, 0.0, 100_000.0, 0, True),
    42403: ValueModel(2_000.0, 2.0, 1.0, 0.0, 1_000_000_000.0, 0, True),
    42404: ValueModel(0.80, 0.025, 0.005, 0.0, 1_000.0, 3),
    42406: ValueModel(86.0, 7.0, 2.0, 0.0, 100.0, 1),
    42407: ValueModel(18.0, 3.5, 1.0, 0.0, 1_000.0, 1),
    42411: ValueModel(42.0, 4.0, 1.0, 0.0, 1_000_000.0, 1),
}


class IngestService(Protocol):
    async def ingest_line(
        self,
        line: bytes | str,
        *,
        source_type: SourceType,
        received_at: int | None = None,
        remote_address: str | None = None,
        time_source: TimeSource | str | None = None,
    ): ...


@dataclass(frozen=True, slots=True)
class GenerationResult:
    observed_at: int
    attempted: int
    accepted: int
    duplicates: int


def sampling_interval(code: int) -> int:
    """Return the approved dashboard display interval for a generated code."""

    metric = require_metric(code)
    if not any(target in metric.storage for target in (StorageTarget.TDENGINE, StorageTarget.POSTGRESQL)):
        raise ValueError(f"generated code {code} has no governed data store")
    if metric.status is MetricStatus.INSPECTION:
        raise ValueError(f"generated code {code} requires a governed inspection source")
    if metric.display_interval_seconds is None:
        raise ValueError(f"generated code {code} has no periodic display interval")
    return metric.display_interval_seconds


def generated_value(
    code: int,
    observed_at: int,
    node_id: str = AQUACULTURE_NODE_ID,
) -> float | int:
    """Return a deterministic, physically plausible value for one time bucket."""

    model = VALUE_MODELS.get(code)
    if model is None:
        raise KeyError(f"no governed test value model for {code}")
    if isinstance(observed_at, bool) or not isinstance(observed_at, int) or observed_at <= 0:
        raise ValueError("observed_at must be a positive integer Unix timestamp")
    if code == 42402:
        # Seed batch start_date is 2026-08-01 in Asia/Shanghai. Average age is a
        # center-computed daily fact, so it advances monotonically by local day
        # rather than oscillating like a sensor quantity.
        return max(0, (observed_at - 1_785_513_600) // 86_400)
    if code in (42305, 42306):
        # A test scenario, not a lab/field fact. The protocol defines rate
        # from integer egg count and flock size, not independent oscillators.
        population = generated_value(42301, observed_at, node_id)
        local_day = (observed_at + 8 * 3600) // 86_400
        node_phase = 2 * math.pi * ((sum(node_id.encode("utf-8")) % 31) / 31)
        eggs = round(population * (0.88 + 0.04 * math.sin(local_day / 7 + node_phase)))
        return eggs if code == 42305 else round(eggs / population * 100, 2)
    china_offset_seconds = 8 * 60 * 60
    local_day_seconds = (observed_at + china_offset_seconds) % 86_400
    day_angle = 2 * math.pi * (local_day_seconds / 86_400)
    short_angle = 2 * math.pi * ((observed_at % 21_600) / 21_600)
    phase = 2 * math.pi * ((code % 29) / 29)
    node_phase = (
        0.0 if node_id == AQUACULTURE_NODE_ID else (2 * math.pi * ((sum(node_id.encode("utf-8")) % 31) / 31))
    )
    value = (
        model.baseline
        + model.daily_amplitude * math.sin(day_angle + phase + node_phase)
        + model.short_amplitude * math.sin(short_angle + phase / 2 + node_phase)
    )
    if code in (41307, 41308, 41309, 42201, 42304):
        # Midnight buckets otherwise sample the same phase forever. This
        # slow test-only component allows daily metrics to change by day.
        local_day = (observed_at + china_offset_seconds) // 86_400
        value += model.daily_amplitude * 0.25 * math.sin(local_day / 7 + node_phase)
    value = min(model.maximum, max(model.minimum, value))
    if model.integer:
        return round(value)
    return round(value, model.digits)


def time_bucket(code: int, received_at: int) -> int:
    """Align sampling slots to Asia/Shanghai wall-clock boundaries."""

    interval = sampling_interval(code)
    china_offset_seconds = 8 * 60 * 60
    shifted = received_at + china_offset_seconds
    return shifted - (shifted % interval) - china_offset_seconds


def generated_payload(
    code: int,
    observed_at: int,
    node_id: str = AQUACULTURE_NODE_ID,
) -> dict[str, object]:
    sampling_interval(code)
    return {
        "code": code,
        "type": "json",
        "data": {
            "node_id": node_id,
            "timestamp": observed_at,
            "value": generated_value(code, observed_at, node_id),
        },
    }


class ProtocolCadenceGenerator:
    """Emit at most one observation per station/code/display-time bucket."""

    def __init__(
        self,
        service: IngestService,
        *,
        profile: str = "aquaculture",
        clock=time.time,
    ) -> None:
        if profile not in {"aquaculture", "multi_site"}:
            raise ValueError("unknown governed demo generator profile")
        self._service = service
        self._clock = clock
        self._profile = profile
        self._last_buckets: dict[tuple[str, int], int] = {}
        self._last_capability_minute: int | None = None

    async def emit_due(self, *, now: int | None = None) -> GenerationResult:
        received_at = int(self._clock()) if now is None else now
        if isinstance(received_at, bool) or not isinstance(received_at, int) or received_at <= 0:
            raise ValueError("now must be a positive integer Unix timestamp")
        attempted = accepted = duplicates = 0
        latest_bucket = 0
        stations = (
            {AQUACULTURE_NODE_ID: AQUACULTURE_CODES} if self._profile == "aquaculture" else MULTI_SITE_CODES
        )
        for node_id, codes in stations.items():
            for code in codes:
                bucket = time_bucket(code, received_at)
                latest_bucket = max(latest_bucket, bucket)
                key = (node_id, code)
                if self._last_buckets.get(key) == bucket:
                    continue
                payload = generated_payload(code, bucket, node_id)
                line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
                attempted += 1
                receipt = await self._service.ingest_line(
                    line,
                    source_type=SourceType.TEST_GENERATOR,
                    received_at=received_at,
                    time_source=TimeSource.SERVER_RECEIVE,
                )
                self._last_buckets[key] = bucket
                if receipt.duplicate:
                    duplicates += 1
                else:
                    accepted += 1
        refresh = getattr(getattr(self._service, "repository", None), "refresh_demo_capabilities", None)
        capability_minute = received_at // 60
        if (
            self._profile == "multi_site"
            and refresh is not None
            and self._last_capability_minute != capability_minute
        ):
            await asyncio.to_thread(refresh, received_at)
            self._last_capability_minute = capability_minute
        return GenerationResult(
            observed_at=latest_bucket,
            attempted=attempted,
            accepted=accepted,
            duplicates=duplicates,
        )


__all__ = [
    "AQUACULTURE_CODES",
    "AQUACULTURE_NODE_ID",
    "GenerationResult",
    "MULTI_SITE_CODES",
    "ProtocolCadenceGenerator",
    "generated_payload",
    "generated_value",
    "sampling_interval",
    "time_bucket",
]
