"""Small HTTP seeder that marks all generated observations as test data."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib import request

DEMO_STATION = "aquaculture_station_01"


def demo_payloads(*, timestamp: int | None = None) -> list[dict[str, Any]]:
    observed_at = timestamp or int(time.time())
    values: tuple[tuple[int, float], ...] = (
        (41201, 24.6),
        (41202, 7.4),
        (41206, 6.8),
        (41207, 0.2),
        (41208, 0.05),
        (42401, 8.3),
        (42403, 2_000.0),
        (42404, 0.8),
        (42406, 86.0),
        (42407, 18.0),
    )
    return [
        {
            "code": code,
            "type": "json",
            "data": {
                "node_id": DEMO_STATION,
                "timestamp": observed_at,
                "value": value,
            },
        }
        for code, value in values
    ]


def seed_demo(
    base_url: str = "http://127.0.0.1:8080",
    *,
    token: str,
) -> list[dict[str, Any]]:
    endpoint = base_url.rstrip("/") + "/api/iot/v1/ingest/test"
    receipts: list[dict[str, Any]] = []
    for payload in demo_payloads():
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            endpoint,
            data=encoded,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Huai-Test-Token": token,
            },
        )
        with request.urlopen(req, timeout=10) as response:  # noqa: S310 - explicit local/admin URL
            receipts.append(json.loads(response.read().decode("utf-8")))
    return receipts


__all__ = ["DEMO_STATION", "demo_payloads", "seed_demo"]
