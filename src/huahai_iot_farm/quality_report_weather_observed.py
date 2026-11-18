"""已配置气象来源测点的受治理环境参数；全量归档，不扩散塘水质。"""

import gzip
import hashlib
import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg

from huahai_iot.metrics import METRIC_REGISTRY

from .quality_report_analysis import SamplingAnalysis, comparison_identity, instant, number
from .quality_report_facts import _stream, epoch_ms_ceil
from .repository import fail, serializable

ENVIRONMENT_CODES = frozenset(
    {41101, 41102, 41103, 41104, 41105, 41107, 41108, 41111, 41112, 41115, 41116, 41117, 41118, 41119, 41120}
)
LINEAR_CODES = ENVIRONMENT_CODES - {41115, 41116, 41117, 41118, 41119}
RAW_NOTES = {
    41115: "保留方向原值及最后有效值，未计算圆周均值或方向振幅",
    41116: "保留风力等级原值及最后有效等级，不将等级均值换算为风速",
    41117: "雨量累计、增量及清零周期未明确；保留原值，不计算时段总雨量",
    41118: "保留分贝原值及最后有效值，未计算等效声级或噪声暴露量",
    41119: "保留罗盘角度原值及最后有效值，未计算圆周均值或方向振幅",
}
RAW_DEFAULT_NOTE = "该新增环境指标尚未指定汇总口径，保留原值及最后有效值，不猜测均值或振幅"
EXECUTION_KEYS = frozenset(
    {"measurement_object", "measurement_basis", "source_family", "wire_schema", "decoder"}
)


def _metric_policy(frame, context):
    code = frame.get("metric_code")
    if type(code) is int and code in ENVIRONMENT_CODES and frame.get("unit") == METRIC_REGISTRY[code].unit:
        return "CANONICAL_ENVIRONMENT", None
    proof = context.get("metric_governance")
    contract = proof.get("execution_contract") if isinstance(proof, dict) else None
    if (
        type(code) is not int
        or not 40000 <= code <= 49999
        or code in METRIC_REGISTRY
        or not isinstance(proof, dict)
        or proof.get("code") != code
        or proof.get("unit") != frame.get("unit")
        or proof.get("value_type") != "NUMBER"
        or not isinstance(frame.get("unit"), str)
        or not frame["unit"].strip()
        or not isinstance(contract, dict)
        or set(contract) != EXECUTION_KEYS
        or any(not isinstance(v, str) or not 0 < len(v.strip()) <= 200 for v in contract.values())
        or contract["source_family"] != "WEATHER_OBSERVED"
        or contract["wire_schema"] != "HH-MQTT-v2"
        or contract["decoder"] != "MODBUS_RTU_NUMERIC_V1"
        or frame.get("metric_source_family") != "WEATHER_OBSERVED"
        or not isinstance(frame.get("rule_sources"), list)
        or "WEATHER_OBSERVED" not in frame["rule_sources"]
        or type(proof.get("version_no")) is not int
        or proof["version_no"] < 1
    ):
        fail("DEPENDENCY_NOT_READY", "气象实测指标缺少已批准的环境计量口径", 503)
    try:
        UUID(str(proof["version_id"]))
        UUID(str(frame["metric_version_id"]))
        if type(frame.get("metric_version")) is not int or frame["metric_version"] < 1:
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError):
        fail("DEPENDENCY_NOT_READY", "气象实测指标版本依据不完整", 503)
    return "APPROVED_WEATHER_FAMILY", contract


def _zone(value):
    try:
        return ZoneInfo(value) if value else None
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None


class ObservedWeatherAnalysis:
    """按基地/测点/探头/实际归属版本分列，不伪造气象站安装在目标塘。"""

    def __init__(self, station_id, time_zone, starts, ends, *, comparison=False):
        self.station, self.zone = str(station_id), _zone(time_zone)
        self.starts, self.ends = instant(starts), instant(ends)
        self.channels = {}
        self.count = self.valid = self.excluded = self.automatically_checked = 0
        self.comparison = comparison

    def add(self, row):
        frame, context, proof = row.get("frozen"), row.get("source_context"), row.get("provenance")
        if not all(isinstance(value, dict) for value in (frame, context, proof)):
            fail("DEPENDENCY_NOT_READY", "气象实测回包缺少冻结来源", 503)
        if (
            str(context.get("station_id")) != self.station
            or proof.get("resolution_state") != "RESOLVED"
            or str(proof.get("business_station_id")) != self.station
        ):
            fail("DEPENDENCY_NOT_READY", "气象实测基地或历史归属不匹配", 503)
        code = frame.get("metric_code")
        governance_basis, execution_contract = _metric_policy(frame, context)
        at = datetime.fromtimestamp(row["observed_at_ms"] / 1000, UTC)
        if not self.starts <= at < self.ends:
            fail("DEPENDENCY_NOT_READY", "气象实测超出冻结时段", 503)
        identity = {
            "station_id": self.station,
            "source_version": context.get("source_version"),
            **{
                key: frame.get(key)
                for key in ("gateway_id", "point_id", "asset_id", "channel_id", "metric_code", "unit")
            },
            "physical_asset_id": proof.get("physical_asset_id"),
            "effective_from": proof.get("effective_from"),
            "config_revision": frame.get("config_revision"),
            "binding_revision": frame.get("binding_revision"),
            "metric_version_id": frame.get("metric_version_id"),
            "governance_basis": governance_basis,
            "execution_contract": execution_contract,
        }
        compared = None
        if self.comparison:
            from . import point_profiles

            # 基地环境沿采集归属的位置锚点；配置版号和派生period ID不是实际位置。
            position = point_profiles.resolve_profile(self.station, frame.get("point_id"), at, {}, proof)
            compared = comparison_identity(row, self.station, position, scope_key="business_station_id")
            identity.update({key: frame.get(key) for key in ("metric_semantic_hash", "metric_version")})
            identity.update(
                {
                    key: proof.get(key)
                    for key in (
                        "deployment_period_id",
                        "deployment_version",
                        "installation_period_id",
                        "installation_version",
                    )
                }
            )
        segment = {"segment": identity, "comparison_identity": compared} if self.comparison else identity
        key = hashlib.sha256(json.dumps(serializable(segment), sort_keys=True).encode()).hexdigest()
        if key not in self.channels:
            self.channels[key] = {
                **identity,
                **({"comparison_identity": compared} if self.comparison else {}),
                "key": key,
                "label": frame.get("metric_name")
                or (METRIC_REGISTRY[code].name if code in METRIC_REGISTRY else "环境指标 " + str(code)),
                "sample_count": 0,
                "valid_count": 0,
                "excluded_count": 0,
                "excluded_reasons": Counter(),
                "bucket": SamplingAnalysis._bucket(),
                "daily": {},
                "last_seen": None,
                "last_value": None,
                "last_at": None,
            }
        channel = self.channels[key]
        if channel["last_seen"] is not None and at < channel["last_seen"]:
            fail("DEPENDENCY_NOT_READY", "气象样本未按采集时间顺序读取", 503)
        channel["last_seen"] = at
        self.count += 1
        channel["sample_count"] += 1
        testing = (
            frame.get("test_only") is True
            or frame.get("data_truth") == "TEST_ONLY"
            or frame.get("station_data_truth_at_ingest") == "TEST_ONLY"
            or frame.get("station_source_type_at_ingest") == "TEST_GENERATOR"
            or frame.get("registry_status") == "TEST_ONLY"
            or frame.get("source_type") in {"TEST_GENERATOR", "TEST_ONLY"}
        )
        value = number(frame.get("value"))
        reason = (
            "测试来源，未纳现场统计"
            if testing
            else "设备来源未确认"
            if frame.get("source_type") not in {"DEVICE", "WEATHER_OBSERVED"}
            else "采集质量待核"
            if frame.get("quality") != "GOOD"
            else "标定未确认"
            if frame.get("calibration_state") not in {"VERIFIED", "NOT_APPLICABLE", "AUTO_CHECKED"}
            else "数值未完整"
            if value is None
            else None
        )
        aggregates = []
        if self.zone:
            local = at.astimezone(self.zone)
            day = channel["daily"].setdefault(
                local.date().isoformat(),
                {
                    "raw_count": 0,
                    "first_at": at,
                    "count": 0,
                    "last_value": None,
                    "last_at": None,
                    "bucket": SamplingAnalysis._bucket(),
                    "hours": {},
                },
            )
            hour = local.strftime("%H时（%z）")
            period = day["hours"].setdefault(
                hour,
                {
                    "raw_count": 0,
                    "first_at": at,
                    "count": 0,
                    "last_value": None,
                    "last_at": None,
                    "bucket": SamplingAnalysis._bucket(),
                },
            )
            aggregates = [day, period]
            for aggregate in aggregates:
                aggregate["raw_count"] += 1
        if reason:
            self.excluded += 1
            channel["excluded_count"] += 1
            channel["excluded_reasons"][reason] += 1
            return
        self.valid += 1
        if frame.get("calibration_state") == "AUTO_CHECKED":
            self.automatically_checked += 1
        channel["valid_count"] += 1
        channel["last_value"], channel["last_at"] = frame["value"], at
        if code in LINEAR_CODES:
            SamplingAnalysis._add(channel["bucket"], value)
        for aggregate in aggregates:
            aggregate["count"] += 1
            aggregate["last_value"], aggregate["last_at"] = frame["value"], at
            if code in LINEAR_CODES:
                SamplingAnalysis._add(aggregate["bucket"], value)

    @staticmethod
    def _summary(values, linear):
        result = (
            SamplingAnalysis._values(values["bucket"])
            if linear
            else {"minimum": None, "maximum": None, "mean": None, "range": None}
        )
        return {
            **result,
            "sample_count": values["raw_count"],
            "valid_count": values["count"],
            "excluded_count": values["raw_count"] - values["count"],
            "last_value": values["last_value"],
            "last_at": values["last_at"].isoformat() if values["last_at"] else None,
        }

    def finish(self):
        channels = []
        for row in self.channels.values():
            code = row["metric_code"]
            linear = code in LINEAR_CODES
            values = (
                SamplingAnalysis._values(row["bucket"])
                if linear
                else {"minimum": None, "maximum": None, "mean": None, "range": None}
            )
            channels.append(
                {
                    **{
                        key: value
                        for key, value in row.items()
                        if key not in {"bucket", "daily", "last_seen", "last_at"}
                    },
                    **values,
                    "sample_count": row["sample_count"],
                    "last_at": row["last_at"].isoformat() if row["last_at"] else None,
                    "last_observed_at": row["last_seen"].isoformat(),
                    "statistic_kind": "SAMPLE_VALUES" if linear else "RAW_LAST_ONLY",
                    "statistic_note": "样本均值，不是时间加权均值；未补缺测"
                    if linear
                    else RAW_NOTES.get(code, RAW_DEFAULT_NOTE),
                    "rainfall_total": None,
                    "direction_amplitude": None,
                    "daily": [
                        {
                            "date": date,
                            **self._summary(day, linear),
                            "hours": [
                                {"name": hour, **self._summary(value, linear)}
                                for hour, value in sorted(
                                    day["hours"].items(), key=lambda pair: pair[1]["first_at"]
                                )
                            ],
                        }
                        for date, day in sorted(row["daily"].items(), key=lambda pair: pair[1]["first_at"])
                    ],
                }
            )
        return serializable(
            {
                "sample_count": self.count,
                "valid_samples": self.valid,
                "automatically_checked_samples": self.automatically_checked,
                "excluded_samples": self.excluded,
                "daily_state": "KNOWN" if self.zone else "TIME_ZONE_UNKNOWN",
                "channels": channels,
            }
        )


def extract(tx, report, job, *, archive_path, heartbeat=None):
    """候选接口；所有取数只读，归档仅写新私有文件；调用方保持前后generation校验。"""
    start, end, cutoff = map(instant, (report["time_from"], report["time_to"], job["data_cutoff_at"]))
    if start >= end or not report["unit_ids"]:
        fail("VALIDATION_FAILED", "气象报告时段或对象无效", 422)
    stations = tx.all(
        """SELECT u.station_id,s.name,z.business_timezone,z.version AS timezone_version,
        array_agg(DISTINCT u.unit_id ORDER BY u.unit_id) AS target_unit_ids
        FROM farm.production_units u JOIN iot.stations s
        ON s.organization_id=u.organization_id AND s.station_id=u.station_id
        LEFT JOIN farm.site_settings z ON z.organization_id=u.organization_id AND z.station_id=u.station_id
        WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[])
        GROUP BY u.station_id,s.name,z.business_timezone,z.version ORDER BY u.station_id""",
        (tx.org, report["unit_ids"]),
    )
    if {str(unit) for row in stations for unit in row["target_unit_ids"]} != set(
        map(str, report["unit_ids"])
    ):
        fail("DEPENDENCY_NOT_READY", "报告基地范围未完整读取", 503)
    # 时区是报告快照；当前基地设置只归档，不能重分旧报告日期。
    frozen_zone = report.get("time_zone") if len(stations) == 1 else None
    used_zone = frozen_zone if _zone(frozen_zone) else None
    zone_basis = (
        "UNKNOWN_MULTIBASE_TIME_ZONES"
        if len(stations) != 1
        else "REPORT_SNAPSHOT"
        if used_zone
        else "UNKNOWN_REPORT_TIME_ZONE"
    )
    path = Path(archive_path)
    raw = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
    digest = hashlib.sha256()
    output = []

    def freeze(kind, value, semantic=None):
        line = (
            json.dumps(
                {"kind": kind, "value": serializable(value)},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            + b"\n"
        )
        stable = (
            json.dumps(
                {"kind": kind, "value": serializable(value if semantic is None else semantic)},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            + b"\n"
        )
        digest.update(stable)
        compressed.write(line)

    try:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            for station in stations:
                freeze(
                    "BASE_TIME_ZONE_SNAPSHOT",
                    {
                        "directory_at_query": station,
                        "used_time_zone": used_zone,
                        "time_zone_basis": zone_basis,
                    },
                    {
                        "station_id": station["station_id"],
                        "name": station["name"],
                        "used_time_zone": used_zone,
                        "time_zone_basis": zone_basis,
                    },
                )
                analysis = ObservedWeatherAnalysis(
                    station["station_id"],
                    used_zone,
                    start,
                    end,
                    comparison=report.get("comparison_spec") is not None,
                )
                versions = tx.all(
                    """WITH periods AS (
                    SELECT v.*,lead(updated_at,1,'infinity'::timestamptz) OVER(ORDER BY updated_at,version)
                    AS next_at
                    FROM farm.alert_weather_source_versions v
                    WHERE v.organization_id=%s AND v.station_id=%s AND v.updated_at<=%s)
                    SELECT to_jsonb(p)-'next_at' AS snapshot,
                    greatest(p.updated_at,%s) AS valid_from,least(p.next_at,%s) AS valid_until
                    FROM periods p WHERE p.updated_at<%s AND p.next_at>%s ORDER BY p.updated_at,p.version""",
                    (tx.org, station["station_id"], cutoff, start, end, end, start),
                )
                configured = 0
                windows = []
                for version in versions:
                    snapshot = version["snapshot"]
                    freeze("WEATHER_CONFIGURATION", version)
                    if not snapshot["observed_point_ids"]:
                        continue
                    configured += 1
                    first, last = instant(version["valid_from"]), instant(version["valid_until"])
                    windows.append(
                        {
                            "source_version": snapshot["version"],
                            "time_from": first.isoformat(),
                            "time_to": last.isoformat(),
                            "point_count": len(snapshot["observed_point_ids"]),
                        }
                    )
                    while first < last:
                        until = min(first + timedelta(days=31), last)
                        if heartbeat:
                            heartbeat()
                        try:
                            rows = _stream(
                                tx,
                                """SELECT * FROM farm.quality_report_weather_rows(%s,%s,%s,%s,%s,%s)
                                ORDER BY observed_at_ms,event_id""",
                                (
                                    job["job_id"],
                                    job["lease_token"],
                                    station["station_id"],
                                    snapshot["version"],
                                    epoch_ms_ceil(first),
                                    epoch_ms_ceil(until),
                                ),
                            )
                            for row in rows:
                                analysis.add(row)
                                policy = _metric_policy(row["frozen"], row["source_context"])
                                freeze(
                                    "WEATHER_OBSERVATION",
                                    row,
                                    {
                                        "event_id": row["event_id"],
                                        "observed_at_ms": row["observed_at_ms"],
                                        "frozen": row["frozen"],
                                        "source": {
                                            key: row["source_context"].get(key)
                                            for key in ("station_id", "source_version")
                                        },
                                        "metric_governance": {
                                            "basis": policy[0],
                                            "execution_contract": policy[1],
                                        },
                                        "provenance": {
                                            key: row["provenance"].get(key)
                                            for key in (
                                                "managed",
                                                "resolution_state",
                                                "business_station_id",
                                                "basis",
                                                "physical_asset_id",
                                                "effective_from",
                                            )
                                        },
                                    },
                                )
                                if heartbeat and analysis.count % 2000 == 0:
                                    heartbeat()
                        except psycopg.errors.RaiseException:
                            fail(
                                "DEPENDENCY_NOT_READY",
                                "气象历史来源或报告任务权限已变化，未将失败当无数据",
                                409,
                            )
                        first = until
                covered = start
                for window in windows:
                    if instant(window["time_from"]) > covered:
                        break
                    covered = max(covered, instant(window["time_to"]))
                summary = analysis.finish()
                summary["configured_windows"] = windows
                summary["source_coverage_state"] = (
                    "NOT_CONFIGURED" if not windows else "COMPLETE" if covered >= end else "PARTIAL"
                )
                summary["source_coverage_note"] = "仅表示来源配置生效窗覆盖，不代表采样无缺测"
                summary.update(
                    station_id=str(station["station_id"]),
                    station_name=station["name"],
                    business_timezone=used_zone,
                    time_zone_basis=zone_basis,
                    timezone_version=None,
                    source_versions=configured,
                    state="NO_CONFIGURED_SOURCE"
                    if not configured
                    else "NO_PROVABLE_OBSERVATIONS"
                    if not analysis.count
                    else "NO_VALID_OBSERVATIONS"
                    if not analysis.valid
                    else "AVAILABLE",
                )
                output.append(summary)
        raw.close()
    except Exception:
        raw.close()
        path.unlink(missing_ok=True)
        raise
    with path.open("rb") as archive:
        archive_sha = hashlib.file_digest(archive, "sha256").hexdigest()
    return {
        "summary": {
            "scope": "CONFIGURED_GOVERNED_ENVIRONMENT_METRICS",
            "stations": output,
            "sample_count": sum(row["sample_count"] for row in output),
            "valid_samples": sum(row["valid_samples"] for row in output),
            "automatically_checked_samples": sum(row["automatically_checked_samples"] for row in output),
            "basis": "各基地配置生效窗内可证归属的环境实测，不代表塘水质或预报",
        },
        "basis": {
            "version": "configured-environment-observed-v2",
            "content_sha256": digest.hexdigest(),
            "time_from": start.isoformat(),
            "time_to": end.isoformat(),
        },
        "archive": {"file": path.name, "sha256": archive_sha},
    }
