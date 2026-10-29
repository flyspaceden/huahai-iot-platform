"""仅引用已保存的历史天气背景；预报与实测分开，不联网补历史。"""

import gzip
import hashlib
import json
import os
from pathlib import Path

from .quality_report_analysis import instant, number, text
from .repository import serializable


def extract(tx, unit_ids, time_from, time_to, data_cutoff_at, *, archive_path=None):
    from .quality_report_facts import _stream

    start, end, cutoff = map(instant, (time_from, time_to, data_cutoff_at))
    stations = tx.all(
        "SELECT DISTINCT u.station_id,s.name FROM farm.production_units u JOIN iot.stations s "
        "ON s.station_id=u.station_id AND s.organization_id=u.organization_id "
        "WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) ORDER BY u.station_id",
        (tx.org, unit_ids),
    )
    station_ids = [row["station_id"] for row in stations]
    sources = [row["source"] for row in tx.all(
        "WITH versioned AS (SELECT v.*,lead(updated_at,1,'infinity'::timestamptz) OVER "
        "(PARTITION BY organization_id,station_id ORDER BY updated_at,version) AS next_at "
        "FROM farm.alert_weather_source_versions v WHERE organization_id=%s "
        "AND station_id=ANY(%s::uuid[]) AND updated_at<=%s) "
        "SELECT to_jsonb(v)-'next_at' AS source FROM versioned v "
        "WHERE updated_at<%s AND next_at>%s ORDER BY station_id,version",
        (tx.org, station_ids, cutoff, end, start),
    )]
    digest = hashlib.sha256()
    count = points = invalid = 0
    minimum = maximum = None
    refs = []
    archive = None
    path = Path(archive_path) if archive_path is not None else None
    raw = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") if path else None
    compressed = gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) if raw else None

    def freeze(kind, row):
        line = json.dumps({"kind": kind, "value": serializable(row)}, ensure_ascii=False,
                          sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        digest.update(line)
        if compressed is not None:
            compressed.write(line)

    try:
        for source in sources:
            freeze("WEATHER_SOURCE_VERSION", source)
        for row in _stream(tx,
            "SELECT b.*,to_jsonb(v) AS source_version_snapshot FROM farm.alert_weather_batches b "
            "LEFT JOIN farm.alert_weather_source_versions v ON v.organization_id=b.organization_id "
            "AND v.station_id=b.station_id AND v.version=b.source_version "
            "WHERE b.organization_id=%s AND b.station_id=ANY(%s::uuid[]) "
            "AND b.received_at<=%s AND b.issued_at<=%s AND b.issued_at<%s "
            "AND b.valid_from<%s AND b.valid_until>=%s "
            "ORDER BY b.station_id,b.issued_at,b.batch_id",
            (tx.org, station_ids, cutoff, cutoff, end, end, start),
        ):
            freeze("SAVED_FORECAST_BATCH", row)
            count += 1
            refs.append({"id": "weather:" + str(row["batch_id"]), "kind": "WEATHER",
                         "label": "历史保存预报", "source_id": str(row["batch_id"]),
                         "revision_id": None})
            payload = row.get("payload")
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                invalid += 1
                continue
            for item in items:
                try:
                    at = instant(item["valid_at"])
                except (TypeError, ValueError, KeyError):
                    invalid += 1
                    continue
                if not start <= at < end or at < instant(row["issued_at"]):
                    continue
                points += 1
                value = number(item.get("temperature_c"))
                if value is None:
                    invalid += 1
                    continue
                minimum = value if minimum is None else min(minimum, value)
                maximum = value if maximum is None else max(maximum, value)
        if compressed is not None:
            compressed.close()
            raw.close()
            with path.open("rb") as file:
                archive = {"file": path.name, "sha256": hashlib.file_digest(file, "sha256").hexdigest()}
    except Exception:
        if compressed is not None:
            compressed.close()
            raw.close()
            path.unlink(missing_ok=True)
        raise
    observed = any(source.get("observed_point_ids") and instant(source["updated_at"]) < end
                   for source in sources)
    issues = []
    if observed:
        issues.append({"code": "WEATHER_OBSERVED_NOT_AGGREGATED",
                       "message": "已有气象站来源配置，本报告尚未提供其完整实测汇总"})
    if invalid:
        issues.append({"code": "WEATHER_FORECAST_FIELDS_MISSING", "message": "部分历史预报字段不完整"})
    if count and not archive:
        issues.append({"code": "WEATHER_ARCHIVE_NOT_FROZEN", "message": "历史预报原始资料尚未冻结"})
    return {
        "summary": {"state": "SAVED_FORECAST" if count else "NO_SAVED_FORECAST",
                    "station_count": len(station_ids), "forecast_batches": count,
                    "forecast_points": points, "invalid_fields": invalid,
                    "temperature_min_c": text(minimum), "temperature_max_c": text(maximum),
                    "basis": "已保存预报的数值范围，不代表实际发生的天气",
                    "observed_state": "NOT_AGGREGATED" if observed else "NO_CONFIGURED_SOURCE",
                    "issues": issues},
        "basis": {"version": "saved-weather-v1", "content_sha256": digest.hexdigest(),
                  "time_from": start.isoformat(), "time_to": end.isoformat(),
                  "forecast_batches": count, "source_version_count": len(sources)},
        "evidence": refs, "archive": archive,
    }
