"""仅引用已保存的历史天气背景；预报与实测分开，不联网补历史。"""

import gzip
import hashlib
import json
import os
from pathlib import Path

from .quality_report_analysis import instant, number, text
from .repository import fail, serializable


def extract(
    tx,
    unit_ids,
    time_from,
    time_to,
    data_cutoff_at,
    *,
    archive_path=None,
    report=None,
    job=None,
    observed_archive_path=None,
    heartbeat=None,
):
    from .quality_report_facts import _stream

    start, end, cutoff = map(instant, (time_from, time_to, data_cutoff_at))
    with_observed = report is not None or job is not None or observed_archive_path is not None
    if with_observed and (
        not isinstance(report, dict)
        or not isinstance(job, dict)
        or observed_archive_path is None
        or set(map(str, report.get("unit_ids", []))) != set(map(str, unit_ids))
        or instant(report["time_from"]) != start
        or instant(report["time_to"]) != end
        or instant(job["data_cutoff_at"]) != cutoff
    ):
        fail("DEPENDENCY_NOT_READY", "气象实测与报告冻结范围不一致", 503)
    stations = tx.all(
        "SELECT DISTINCT u.station_id,s.name FROM farm.production_units u JOIN iot.stations s "
        "ON s.station_id=u.station_id AND s.organization_id=u.organization_id "
        "WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) ORDER BY u.station_id",
        (tx.org, unit_ids),
    )
    station_ids = [row["station_id"] for row in stations]
    sources = [
        row["source"]
        for row in tx.all(
            "WITH versioned AS (SELECT v.*,lead(updated_at,1,'infinity'::timestamptz) OVER "
            "(PARTITION BY organization_id,station_id ORDER BY updated_at,version) AS next_at "
            "FROM farm.alert_weather_source_versions v WHERE organization_id=%s "
            "AND station_id=ANY(%s::uuid[]) AND updated_at<=%s) "
            "SELECT to_jsonb(v)-'next_at' AS source FROM versioned v "
            "WHERE updated_at<%s AND next_at>%s ORDER BY station_id,version",
            (tx.org, station_ids, cutoff, end, start),
        )
    ]
    digest = hashlib.sha256()
    count = points = invalid = 0
    partial_batches = unknown_coverage_batches = 0
    missing_fields = set()
    minimum = maximum = None
    refs = []
    regional_stations = set()
    archive = None
    path = Path(archive_path) if archive_path is not None else None
    raw = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") if path else None
    compressed = gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) if raw else None

    def freeze(kind, row):
        line = (
            json.dumps(
                {"kind": kind, "value": serializable(row)},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            + b"\n"
        )
        digest.update(line)
        if compressed is not None:
            compressed.write(line)

    try:
        for source in sources:
            freeze("WEATHER_SOURCE_VERSION", source)
        for row in _stream(
            tx,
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
            location = (row.get("source_version_snapshot") or {}).get("location_proof") or {}
            if (location.get("basis") == "REGIONAL_REFERENCE"
                    or location.get("not_field_location_proof") is True):
                regional_stations.add(str(row["station_id"]))
            refs.append(
                {
                    "id": "weather:" + str(row["batch_id"]),
                    "kind": "WEATHER",
                    "label": "历史保存预报",
                    "source_id": str(row["batch_id"]),
                    "revision_id": None,
                }
            )
            payload = row.get("payload")
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                invalid += 1
                continue
            coverage = payload.get("coverage")
            coverage = coverage if isinstance(coverage, dict) else {}
            if (payload.get("state") == "PARTIAL" or coverage.get("complete") is False
                    or coverage.get("has_gaps") is True):
                partial_batches += 1
            elif payload.get("state") != "AVAILABLE" or coverage.get("complete") is not True:
                unknown_coverage_batches += 1
            declared_missing = payload.get("missing_fields")
            if isinstance(declared_missing, list):
                missing_fields.update(field for field in declared_missing if isinstance(field, str) and field)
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
    observed = any(
        source.get("observed_point_ids") and instant(source["updated_at"]) < end for source in sources
    )
    issues = []
    if observed:
        issues.append(
            {
                "code": "WEATHER_OBSERVED_NOT_AGGREGATED",
                "message": "已有气象站来源配置，本报告尚未提供其完整实测汇总",
            }
        )
    if invalid:
        issues.append({"code": "WEATHER_FORECAST_FIELDS_MISSING", "message": "部分历史预报字段不完整"})
    if partial_batches:
        issues.append({"code": "WEATHER_FORECAST_COVERAGE_PARTIAL", "message":
                       f"{partial_batches} 批已保存预报仅覆盖部分时段或有缺口，不代表完整24／48小时预报"})
    if unknown_coverage_batches:
        issues.append({"code": "WEATHER_FORECAST_COVERAGE_UNKNOWN", "message":
                       f"{unknown_coverage_batches} 批已保存预报未记录可核对的完整性，"
                       "不能据时点总数推定连续覆盖"})
    if missing_fields:
        labels = {"pressure_hpa": "气压", "rainfall_mm": "降水量", "wind_speed_ms": "风速",
                  "humidity_pct": "湿度"}
        missing = "、".join(sorted({labels.get(field, "其他字段") for field in missing_fields}))
        issues.append({"code": "WEATHER_FORECAST_PROVIDER_FIELDS_MISSING",
                       "message": "部分已保存预报未提供" + missing + "，未补零或推算"})
    if count and not archive:
        issues.append({"code": "WEATHER_ARCHIVE_NOT_FROZEN", "message": "历史预报原始资料尚未冻结"})
    result = {
        "summary": {
            "state": "SAVED_FORECAST" if count else "NO_SAVED_FORECAST",
            "station_count": len(station_ids),
            "forecast_batches": count,
            "forecast_points": points,
            "forecast_partial_batches": partial_batches,
            "forecast_coverage_unknown_batches": unknown_coverage_batches,
            "forecast_missing_fields": sorted(missing_fields),
            "invalid_fields": invalid,
            "temperature_min_c": text(minimum),
            "temperature_max_c": text(maximum),
            "basis": "已保存预报的数值范围，不代表实际发生的天气"
            + ("；包含区域参考位置的预报，不代表塘口现场测量" if regional_stations else ""),
            "regional_reference_station_ids": sorted(regional_stations),
            "observed_state": "NOT_AGGREGATED" if observed else "NO_CONFIGURED_SOURCE",
            "issues": issues,
        },
        "basis": {
            "version": "saved-weather-v2",
            "content_sha256": digest.hexdigest(),
            "time_from": start.isoformat(),
            "time_to": end.isoformat(),
            "forecast_batches": count,
            "source_version_count": len(sources),
        },
        "evidence": refs,
        "archive": archive,
    }
    if with_observed:
        from .quality_report_weather_observed import extract as extract_observed

        observed_result = extract_observed(
            tx, report, job, archive_path=observed_archive_path, heartbeat=heartbeat
        )
        observed_summary = observed_result["summary"]
        configured = any(station["source_versions"] for station in observed_summary["stations"])
        observed_state = (
            "AVAILABLE"
            if observed_summary["valid_samples"]
            else "NO_VALID_OBSERVATIONS"
            if observed_summary["sample_count"]
            else "NO_PROVABLE_OBSERVATIONS"
            if configured
            else "NO_CONFIGURED_SOURCE"
        )
        result["summary"]["observed"] = observed_summary
        result["summary"]["observed_state"] = observed_state
        result["summary"]["issues"] = [
            item for item in issues if item["code"] != "WEATHER_OBSERVED_NOT_AGGREGATED"
        ]
        if configured and not observed_summary["valid_samples"]:
            result["summary"]["issues"].append(
                {
                    "code": "WEATHER_OBSERVED_NO_VALID_SAMPLES",
                    "message": "已配置基地环境来源，暂无可证且有效的区间环境采样，不能据此判断现场环境",
                }
            )
        if any(station["source_coverage_state"] == "PARTIAL" for station in observed_summary["stations"]):
            result["summary"]["issues"].append(
                {
                    "code": "WEATHER_SOURCE_COVERAGE_INCOMPLETE",
                    "message": "部分基地环境来源配置未覆盖整个报告期间，配置覆盖不等于采样覆盖",
                }
            )
        if any(station["daily_state"] == "TIME_ZONE_UNKNOWN" for station in observed_summary["stations"]):
            result["summary"]["issues"].append(
                {
                    "code": "WEATHER_TIME_ZONE_UNKNOWN",
                    "message": "环境资料缺少可靠的冻结基地时区，保留全时段数值，未推定本地日期",
                }
            )
        result["basis"]["observed"] = observed_result["basis"]
        result["observed_archive"] = observed_result["archive"]
        for station in observed_summary["stations"]:
            for channel in station["channels"]:
                result["evidence"].append(
                    {
                        "id": "weather-observed:" + station["station_id"] + ":" + channel["key"],
                        "kind": "WEATHER_OBSERVED",
                        "label": station["station_name"] + "·" + channel["label"],
                        "source_id": channel["key"],
                        "revision_id": None,
                    }
                )
    return result
