"""农贸市场公开数据导出：纯函数与一轮导出的不连库用例（只测主流程与公开边界）。"""

import json
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_farm import market_export

NOW = datetime(2026, 11, 26, 6, 35, 0, tzinfo=UTC)
NOW_MS = market_export.to_ms(NOW)


def row(**over):  # overview_iot 的一条读数
    return {"unit_id": "U1", "gateway_id": "G1", "channel_id": "c1", "metric_code": 41206, "unit": "mg/L",
            "value_text": "6.82", "observed_at": "2026-11-26T06:34:00+00:00", "quality": "SUSPECT",
            "source_type": "DEVICE", "calibration_state": "UNVERIFIED", "name": "张三的探头",
            "gateway_code": "SN-001"} | over


def test_reading_value_rules():
    value = market_export.reading_value
    assert value(row(), "mg/L", NOW) == (6.82, "2026-11-26T06:34:00Z")  # 未校准、SUSPECT 照常导出
    assert value(row(quality="GOOD", calibration_state="VERIFIED"), "mg/L", NOW)[0] == 6.82
    assert value(row(quality=None, source_type=None), "mg/L", NOW)[0] == 6.82
    for bad in (row(quality="BAD"), row(quality="MISSING"), row(source_type="TEST_GENERATOR"),
                row(source_type="MANUAL"), row(source_type="LAB"), row(source_type="AI_DERIVED"),
                row(unit="ppm"), row(value_text=""), row(value_text="ERR"), row(value_text="NaN"),
                row(value_text="inf"), row(observed_at=None), row(observed_at="2026-11-26T06:41:00+00:00"),
                None):
        assert value(bad, "mg/L", NOW) == (None, None)
    assert value(row(observed_at="2026-11-26T06:39:00+00:00"), "mg/L", NOW)[0] == 6.82  # 超前 4 分钟内容忍


def test_series_points_filter_and_order():
    def item(at, value, **o):
        return {"observed_at": at,
                "original": {"value_text": value, "quality": "SUSPECT", "source_type": "DEVICE"} | o}

    rows = [item("2026-11-26T06:10:00+00:00", "6.5"), item("2026-11-26T06:05:00+00:00", "6.4"),
            item("2026-11-26T06:15:00+00:00", "x"), item("2026-11-26T06:20:00+00:00", "6.6", quality="BAD"),
            item("2026-11-26T06:25:00+00:00", "6.7", source_type="TEST_GENERATOR"),
            item("2026-11-26T07:00:00+00:00", "9")]
    assert [v for _, v in market_export.series_points(rows, NOW_MS)] == [6.4, 6.5]
    assert market_export.series_points(None, NOW_MS) == []


def test_window_chunks_resume_merge():
    since, until = market_export.window("24h", NOW_MS)
    assert until == NOW_MS - NOW_MS % 300_000 and until - since == 86_400_000
    assert [(c[1] - c[0], c[2]) for c in market_export.chunks(since, until, 300_000)] == [(86_400_000, 288)]
    s30, u30 = market_export.window("30d", NOW_MS)
    parts = market_export.chunks(s30, u30, 14_400_000)
    assert len(parts) == 30 and all(p[2] == 6 for p in parts) and parts[0][0] == s30 and parts[-1][1] == u30
    assert market_export.chunks(until, until, 300_000) == []
    previous = [[since - 1, 1.0], [since + 10, 2.0], [since + 600_010, 3.0]]
    assert market_export.resume_from(previous, since, 300_000) == since + 900_000
    assert market_export.resume_from([], since, 300_000) == since
    assert market_export.resume_from([[since - 5, 1.0]], since, 300_000) == since
    fresh = [(since + 900_020, 4.0), (since + 900_050, 5.0), (until + 5, 6.0)]
    merged = market_export.merge_points(previous, fresh, since, until, 300_000)
    # 窗口外的丢掉；同一段只留最晚的
    assert merged == [[since + 10, 2.0], [since + 600_010, 3.0], [since + 900_050, 5.0]]


REGISTRY = {"company_name": "华海公司", "bases": [{
    "code": "yx", "name": "阳江永兴基地", "province": "广东省", "city": "阳江市", "district": "",
    "address": "某路 1 号", "lat": 21.75, "lng": 111.85, "ponds": [{
        "code": "yx-00", "name": "永兴 0 号塘", "unit_id": "U1", "area_value": 5, "area_unit": "亩",
        "readings": [
            {"key": "r1", "label": "溶解氧 · 1 号探头", "metric_name": "溶解氧", "unit": "mg/L",
             "gateway_id": "G1", "channel_id": "c1", "metric_code": 41206},
            {"key": "r2", "label": "水温 · 1 号探头", "metric_name": "水温", "unit": "℃",
             "gateway_id": "G1", "channel_id": "c2", "metric_code": 41201}]}]}]}


def test_build_index_is_whitelist_only():
    index = market_export.build_index(REGISTRY, [row(), row(unit_id="U9", value_text="1")], NOW)  # U9 没登记
    assert set(index) == {"schema", "generated_at", "company", "bases"} and index["schema"] == 1
    assert index["generated_at"] == "2026-11-26T06:35:00Z" and index["company"] == {"name": "华海公司"}
    (base,) = index["bases"]
    (pond,) = base["ponds"]
    r1, r2 = pond["readings"]
    assert set(base) == {"code", "name", "province", "city", "district", "address", "lat", "lng", "ponds"}
    assert set(pond) == {"code", "name", "area_value", "area_unit", "readings"}
    assert r1 == {"key": "r1", "label": "溶解氧 · 1 号探头", "metric_name": "溶解氧", "unit": "mg/L",
                  "value": 6.82, "observed_at": "2026-11-26T06:34:00Z"}
    assert r2 == {"key": "r2", "label": "水温 · 1 号探头", "metric_name": "水温", "unit": "℃",
                  "value": None, "observed_at": None}  # 这一路没有读数
    text = json.dumps(index, ensure_ascii=False)
    for secret in ("U1", "G1", "c1", "41206", "张三", "SN-001", "UNVERIFIED", "SUSPECT"):
        assert secret not in text
    renamed = market_export.build_index(REGISTRY, [], NOW, company_name="华海农科")
    assert renamed["company"] == {"name": "华海农科"}
    assert market_export.build_index({"company_name": "华海公司", "bases": []}, [], NOW)["bases"] == []
    long_address = [{**REGISTRY["bases"][0], "address": "x" * 121}]
    cut = market_export.build_index({**REGISTRY, "bases": long_address}, [], NOW)
    assert cut["bases"][0]["address"] == "x" * 120  # 地址超长截断，不加省略号
    with pytest.raises(ValueError):  # 名称超长仍报错：登记时就该改公开名
        long_name = [{**REGISTRY["bases"][0], "name": "x" * 61}]
        market_export.build_index({**REGISTRY, "bases": long_name}, [], NOW)


def test_build_pond_shape():
    series = {"24h": [{"key": "r1", "points": [[1, 2.0]]}], "7d": [], "30d": []}
    pond = market_export.build_pond("yx-00", series, NOW)
    assert pond == {"schema": 1, "generated_at": "2026-11-26T06:35:00Z", "pond": "yx-00",
                    "series": {"24h": [{"key": "r1", "points": [[1, 2.0]]}], "7d": [], "30d": []}}


def test_write_json_atomic_and_readable(tmp_path):
    market_export.write_json(tmp_path, "index.json", {"a": "中"})
    assert (tmp_path / "index.json").read_text(encoding="utf-8") == '{"a":"中"}'
    assert stat.S_IMODE((tmp_path / "index.json").stat().st_mode) == 0o644
    with pytest.raises(ValueError):
        market_export.write_json(tmp_path, "index.json", {"a": float("nan")})
    assert (tmp_path / "index.json").read_text(encoding="utf-8") == '{"a":"中"}'  # 失败不动旧文件
    assert [p.name for p in tmp_path.iterdir()] == ["index.json"]  # 不留临时文件
    with pytest.raises(OSError):
        market_export.write_json(tmp_path / "missing", "index.json", {})


def test_previous_file_handling(tmp_path):
    assert market_export.load_previous(tmp_path, "yx-00") is None
    (tmp_path / "pond-yx-00.json").write_text("{broken", encoding="utf-8")
    assert market_export.load_previous(tmp_path, "yx-00") is None
    empty = market_export.build_pond("yx-00", {"24h": [], "7d": [], "30d": []}, NOW)
    market_export.write_json(tmp_path, "pond-yx-00.json", empty)
    previous = market_export.load_previous(tmp_path, "yx-00")
    assert previous["pond"] == "yx-00" and market_export.load_previous(tmp_path, "yx-01") is None
    assert market_export.needs_full_rebuild(None, NOW) is True
    assert market_export.needs_full_rebuild(previous, NOW) is False
    assert market_export.needs_full_rebuild(previous, NOW + timedelta(days=1)) is True
    (tmp_path / "pond-yx-07.json").write_text("{}")
    (tmp_path / "notes.txt").write_text("x")
    assert market_export.remove_unlisted(tmp_path, {"yx-00"}) == ["pond-yx-07.json"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt", "pond-yx-00.json"]


# ---------------------------------------------------------------- 取数与一轮导出（假 service，不连库）

def test_reading_series_full_then_incremental(monkeypatch):
    calls = []

    def fake_chunk(tx, unit_id, reading, since_ms, until_ms, buckets):
        calls.append((since_ms, until_ms, buckets))
        at = datetime.fromtimestamp((until_ms - 1000) / 1000, UTC).isoformat()
        original = {"value_text": "6.5", "quality": "GOOD", "source_type": "DEVICE"}
        return [{"observed_at": at, "original": original}]

    monkeypatch.setattr(market_export, "read_chunk", fake_chunk)

    def run(fn):
        return fn(None)

    reading = REGISTRY["bases"][0]["ponds"][0]["readings"][0]
    full = market_export.reading_series(run, "U1", reading, [], "7d", NOW_MS, True)
    assert len(calls) == 7 and all(c[2] == 24 for c in calls) and len(full) == 7
    calls.clear()
    again = market_export.reading_series(run, "U1", reading, full, "7d", NOW_MS, False)
    assert calls == [] and again == full  # 没有新的整段，不查
    later = market_export.reading_series(run, "U1", reading, full, "7d", NOW_MS + 3_600_000, False)
    assert len(calls) == 1 and calls[0][2] == 1 and len(later) == 8  # 只补新出现的那一段
    assert later[0][0] >= market_export.window("7d", NOW_MS + 3_600_000)[0]


class FakeService:
    def __init__(self, registry, analysis_row=None):
        self.registry = registry
        self.registry_error = None
        self.analysis_row = analysis_row
        self.analysis_error = None
        self.analysis_reads = []

    def run(self, actor, org, fn):
        return fn(self)

    def one(self, sql, params=()):
        if "market_public_registry" in sql:
            if self.registry_error:
                raise self.registry_error
            return {"registry": self.registry}
        if "overview_iot" in sql:
            return {"facts": {"readings": [row()], "alerts": [{"title": "预警"}]}}
        if "farm.pond_water_analysis_read" in sql:
            self.analysis_reads.append(params[0])
            if self.analysis_error:
                raise self.analysis_error
            return {"analysis": self.analysis_row}
        raise AssertionError(sql)


MARKET_VIEW = {"status": "OK", "analyzed_at": "2026-11-26T06:30:00Z", "level": "LOW", "items": [
    {"key": "tan", "label": "氨氮", "unit": "mg/L", "value": "0.2", "low": "0.1", "high": "0.4"}]}
OK_PAYLOAD = {  # 存表结果（结构 v1 的主要键），导出只能留下 market_view 的内容
    "status": "OK", "reason": None, "analyzed_at": "2026-11-26T06:30:00Z", "method_version": 1, "level": "LOW",
    "fraction_text": "6.5%", "conclusion": "结论文字", "advice": "建议文字", "inputs": [], "fraction_hours": [],
    "limitation": "限制说明",
    "items": [
        {"key": "tan", "label": "氨氮", "unit": "mg/L", "grade": "ROUGH", "value": 0.2, "value_text": "0.2",
         "low": 0.1, "low_text": "0.1", "high": 0.4, "high_text": "0.4"},
        {"key": "nh3", "label": "有毒氨（非离子氨）", "unit": "mg/L", "grade": "ROUGH", "value": 0.01,
         "value_text": "0.01", "low": 0.005, "low_text": "0.005", "high": 0.02, "high_text": "0.02",
         "extra_text": "占氨氮 6.5%"},
        {"key": "tan_limit", "label": "氨氮警戒线", "unit": "mg/L", "grade": "FIRM", "value": 1.5,
         "value_text": "1.5"}]}


def only_pond(index):
    (base,) = index["bases"]
    (pond,) = base["ponds"]
    return pond


def test_build_index_adds_analysis_only_when_present():
    pond = only_pond(market_export.build_index(REGISTRY, [row()], NOW, analyses={"U1": MARKET_VIEW}))
    assert pond["analysis"] == MARKET_VIEW
    assert set(pond) == {"code", "name", "area_value", "area_unit", "readings", "analysis"}
    # 没有分析时完全不出现这个键（官网取回脚本会整份拒收 "analysis": null）
    assert "analysis" not in only_pond(market_export.build_index(REGISTRY, [row()], NOW, analyses={"U1": None}))
    assert "analysis" not in only_pond(market_export.build_index(REGISTRY, [row()], NOW, analyses={"U9": MARKET_VIEW}))
    assert "analysis" not in only_pond(market_export.build_index(REGISTRY, [row()], NOW))


def test_export_reads_analysis_per_registered_pond(tmp_path, monkeypatch):
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    row_ok = {"computed_at": "2026-11-26T06:30:00Z", "status": "OK", "method_version": 1, "payload": OK_PAYLOAD}
    service = FakeService(REGISTRY, analysis_row=row_ok)
    market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert service.analysis_reads == ["U1"]
    text = (tmp_path / "index.json").read_text(encoding="utf-8")
    analysis = only_pond(json.loads(text))["analysis"]
    assert analysis["status"] == "OK" and [i["key"] for i in analysis["items"]] == ["tan"]
    assert analysis["items"][0] == {"key": "tan", "label": "氨氮", "unit": "mg/L",
                                    "value": "0.2", "low": "0.1", "high": "0.4"}
    for hidden in ("conclusion", "advice", "结论文字", "建议文字", "有毒氨", "警戒线", "limitation"):
        assert hidden not in text
    # 结果过期 → NO_DATA；塘没有分析行 → 不出现 analysis 键
    later = NOW + timedelta(hours=2)
    market_export.export_company(service, actor, "C", tmp_path, now=later)
    stale = only_pond(json.loads((tmp_path / "index.json").read_text(encoding="utf-8")))["analysis"]
    assert stale == {"status": "NO_DATA", "items": [{"key": "tan", "label": "氨氮", "unit": "mg/L"}]}
    service.analysis_row = None
    market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert "analysis" not in only_pond(json.loads((tmp_path / "index.json").read_text(encoding="utf-8")))


def test_analysis_read_failure_does_not_block_export(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    service = FakeService(REGISTRY)
    service.analysis_error = RuntimeError("function farm.pond_water_analysis_read does not exist")
    result = market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert result["processed"] and result["ponds"] == 1 and result["failed_series"] == 0
    pond = only_pond(json.loads((tmp_path / "index.json").read_text(encoding="utf-8")))
    assert "analysis" not in pond and pond["readings"][0]["value"] == 6.82  # 实测读数照常
    assert (tmp_path / "pond-yx-00.json").exists()
    assert "yx-00" in caplog.text and "RuntimeError" in caplog.text and "does not exist" not in caplog.text


def test_oversized_analysis_falls_back_to_index_without_analysis(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    row_ok = {"computed_at": "2026-11-26T06:30:00Z", "status": "OK", "method_version": 1, "payload": OK_PAYLOAD}
    service = FakeService(REGISTRY, analysis_row=row_ok)
    plain = len(market_export._encode(market_export.build_index(REGISTRY, [row()], NOW)))
    monkeypatch.setattr(market_export, "INDEX_LIMIT", plain + 10)  # 不带分析放得下，带上就超
    result = market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert result["processed"] and result["failed_series"] == 0
    pond = only_pond(json.loads((tmp_path / "index.json").read_text(encoding="utf-8")))
    assert "analysis" not in pond and pond["readings"][0]["value"] == 6.82
    assert "超过大小上限" in caplog.text


def test_stop_signal_stops_reading_analyses():
    stopping = threading.Event()
    stopping.set()
    reads = []
    registry = {"bases": [{"ponds": [{"code": "yx-00", "unit_id": "U1"}]}]}
    assert market_export._read_analyses(lambda fn: reads.append(fn), registry, NOW, stopping) == {}
    assert reads == []


def good_chunk(tx, unit_id, reading, since_ms, until_ms, buckets):
    at = datetime.fromtimestamp((until_ms - 1000) / 1000, UTC).isoformat()
    original = {"value_text": "6.5", "quality": "SUSPECT", "source_type": "DEVICE"}
    return [{"observed_at": at, "unit": reading["unit"], "original": original}]


def pond_series(path, key):
    data = json.loads(path.read_text(encoding="utf-8"))
    return {r: [s["points"] for s in data["series"][r] if s["key"] == key] for r in market_export.RANGES}


def test_export_company_keeps_previous_series_when_a_query_fails(tmp_path, monkeypatch):
    service = FakeService(REGISTRY)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    first = market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert first["processed"] and first["ponds"] == 1 and first["failed_series"] == 0
    pond = tmp_path / "pond-yx-00.json"
    before = pond_series(pond, "r1")
    assert all(len(points) == 1 and points[0] for points in before.values())

    def failing_chunk(tx, unit_id, reading, since_ms, until_ms, buckets):
        if reading["key"] == "r1":
            raise RuntimeError("查询失败")
        return good_chunk(tx, unit_id, reading, since_ms, until_ms, buckets)

    monkeypatch.setattr(market_export, "read_chunk", failing_chunk)
    later = NOW + timedelta(minutes=5)
    second = market_export.export_company(service, actor, "C", tmp_path, now=later)
    assert second["failed_series"] == 1 and pond_series(pond, "r1") == before
    index = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert index["generated_at"] == market_export.iso_utc(later)
    assert "alerts" not in (tmp_path / "index.json").read_text(encoding="utf-8")

    service.registry = {"company_name": "华海公司", "bases": []}
    third = market_export.export_company(service, actor, "C", tmp_path, now=later)
    assert third["removed"] == ["pond-yx-00.json"] and not pond.exists()
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["bases"] == []


def point_at(high):
    at = datetime.fromtimestamp((high - 1000) / 1000, UTC).isoformat()
    original = {"value_text": "6.5", "quality": "GOOD", "source_type": "DEVICE"}
    return [{"observed_at": at, "original": original}]


IDENTITY = "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED"


def test_reading_series_skips_failed_chunk_and_splits_identity_conflicts(monkeypatch):
    reading = REGISTRY["bases"][0]["ponds"][0]["readings"][0]
    since, _ = market_export.window("7d", NOW_MS)

    def run(fn):
        return fn(None)

    def one_bad_day(tx, unit_id, reading, low, high, buckets):
        if low == since + 2 * market_export.CHUNK_MS:
            raise RuntimeError("段查询失败")
        return point_at(high)

    monkeypatch.setattr(market_export, "read_chunk", one_bad_day)
    failures = []
    points = market_export.reading_series(run, "U1", reading, [], "7d", NOW_MS, True, failures=failures)
    assert len(points) == 6 and failures == ["RuntimeError"]  # 坏的一段跳过，其余照常

    calls = []

    def conflict_above_6(tx, unit_id, reading, low, high, buckets):
        calls.append(buckets)
        if buckets > 6:
            raise RuntimeError(IDENTITY)
        return point_at(high)

    monkeypatch.setattr(market_export, "read_chunk", conflict_above_6)
    failures = []
    points = market_export.reading_series(run, "U1", reading, [], "7d", NOW_MS, True, failures=failures)
    assert len(points) == 28 and min(calls) == 6 and failures == []  # 每天 24 段对半拆到 6 段

    calls.clear()

    def always_conflict(tx, unit_id, reading, low, high, buckets):
        calls.append(buckets)
        raise RuntimeError(IDENTITY)

    monkeypatch.setattr(market_export, "read_chunk", always_conflict)
    failures = []
    assert market_export.reading_series(run, "U1", reading, [], "24h", NOW_MS, True, failures=failures) == []
    assert min(calls) == 1 and len(failures) == 288  # 拆到一个段宽仍失败就跳过


def test_export_company_watermark_avoids_rereading_and_resets_on_change(tmp_path, monkeypatch):
    calls = []

    def empty(tx, unit_id, reading, low, high, buckets):
        calls.append((reading["key"], buckets))
        return []

    monkeypatch.setattr(market_export, "read_chunk", empty)
    service = FakeService(REGISTRY)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    marks = {}

    def export(now):
        market_export.export_company(service, actor, "C", tmp_path, now=now, watermarks=marks)

    export(NOW)
    assert len(calls) == 2 * 38  # 首轮：24h 1 段 + 7d 7 段 + 30d 30 段
    calls.clear()
    export(NOW + timedelta(minutes=5))
    assert sorted(calls) == [("r1", 1), ("r2", 1)]  # 没有点也不从头重读，只读新出现的 5 分钟段
    calls.clear()
    changed = json.loads(json.dumps(REGISTRY))
    changed["bases"][0]["ponds"][0]["readings"][0]["channel_id"] = "c9"
    service.registry = changed
    export(NOW + timedelta(minutes=10))
    assert len([c for c in calls if c[0] == "r1"]) == 38  # 登记的通道变了：这一项整条重读
    assert [c for c in calls if c[0] == "r2"] == [("r2", 1)]
    calls.clear()
    export(NOW + timedelta(days=1))
    assert len(calls) == 2 * 38  # 每天整体重读


def test_failed_reading_keeps_previous_points_trimmed_to_window(tmp_path, monkeypatch, caplog):
    service = FakeService(REGISTRY)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    pond = tmp_path / "pond-yx-00.json"
    assert [len(p[0]) for p in pond_series(pond, "r1").values()] == [1, 7, 30]

    def broken(*args, **kwargs):
        raise KeyError("意外错误")

    monkeypatch.setattr(market_export, "reading_series", broken)
    result = market_export.export_company(service, actor, "C", tmp_path, now=NOW + timedelta(hours=25))
    assert result["failed_series"] == 2
    after = pond_series(pond, "r1")
    assert after["24h"] == [] and len(after["7d"][0]) == 6 and len(after["30d"][0]) == 29  # 旧点按新窗口裁剪
    assert "KeyError" in caplog.text


def two_ponds():
    registry = json.loads(json.dumps(REGISTRY))
    second = json.loads(json.dumps(registry["bases"][0]["ponds"][0]))
    second.update(code="yx-01", name="永兴 1 号塘", unit_id="U2")
    registry["bases"][0]["ponds"].append(second)
    return registry


def test_one_pond_failure_does_not_stop_the_round(tmp_path, monkeypatch, caplog):
    service = FakeService(two_ponds())
    actor = {"user_id": "A", "_independent_runtime_task": True}
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    (tmp_path / "pond-yx-07.json").write_text("{}")
    real_write = market_export.write_json

    def write(directory, name, payload):
        if name == "pond-yx-00.json":
            raise OSError("磁盘满")
        real_write(directory, name, payload)

    monkeypatch.setattr(market_export, "write_json", write)
    result = market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    assert result["processed"] and result["failed_ponds"] == ["yx-00"]
    assert result["removed"] == ["pond-yx-07.json"]  # 取消公开只依赖登记结果，先于写曲线文件
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index.json", "pond-yx-01.json"]
    assert "OSError" in caplog.text


def test_stop_signal_ends_round_between_ponds_and_startup_clears_temporary_files(tmp_path, monkeypatch):
    stopping = threading.Event()

    def chunk_then_stop(tx, unit_id, reading, low, high, buckets):
        stopping.set()  # 第一口塘处理中收到停止信号
        return good_chunk(tx, unit_id, reading, low, high, buckets)

    monkeypatch.setattr(market_export, "read_chunk", chunk_then_stop)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    result = market_export.export_company(FakeService(two_ponds()), actor, "C", tmp_path, now=NOW,
                                          stopping=stopping)
    assert result["stopped"] is True
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index.json", "pond-yx-00.json"]

    (tmp_path / ".index.json.abc123.tmp").write_text("半个文件")
    seen = []

    def fake_export(service, company_id, output_dir, **kwargs):
        seen.append(sorted(p.name for p in Path(output_dir).iterdir()))
        kwargs["stopping"].set()
        return {"processed": True}

    monkeypatch.setattr(market_export, "export_once", fake_export)
    market_export.run_forever(fake_service(), "C", tmp_path, interval_seconds=0, stopping=threading.Event())
    assert seen == [["index.json", "pond-yx-00.json"]]


def test_export_company_registry_failure_leaves_files_untouched(tmp_path, monkeypatch):
    service = FakeService(REGISTRY)
    actor = {"user_id": "A", "_independent_runtime_task": True}
    monkeypatch.setattr(market_export, "read_chunk", good_chunk)
    market_export.export_company(service, actor, "C", tmp_path, now=NOW)
    files = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    service.registry_error = RuntimeError("登记读不到")
    with pytest.raises(RuntimeError):
        market_export.export_company(service, actor, "C", tmp_path, now=NOW + timedelta(minutes=5))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == files


# ---------------------------------------------------------------- 命令行入口与常驻循环

def fake_service():
    return SimpleNamespace(repository=SimpleNamespace(run=lambda *args, **kwargs: {"allowed": True}))


def cli(tmp_path, *extra):
    return ["--company-id", str(uuid4()), "--output-dir", str(tmp_path), "--interval-seconds", "300", *extra]


def test_main_check_only_writes_nothing(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(market_export, "export_once", lambda *a, **k: calls.append(1))
    assert market_export.main(cli(tmp_path), service_factory=lambda **kw: fake_service()) == 0
    assert list(tmp_path.iterdir()) == [] and calls == []
    assert "检查通过" in capsys.readouterr().out


def test_main_once_returns_1_when_not_processed(tmp_path, monkeypatch):
    monkeypatch.setattr(market_export, "export_once",
                        lambda *a, **k: {"processed": False, "state": "SCOPE_UNAVAILABLE"})
    code = market_export.main(cli(tmp_path, "--execute", "--once"),
                              service_factory=lambda **kw: fake_service())
    assert code == 1


def test_main_rejects_bad_arguments(tmp_path):
    factory = lambda **kw: fake_service()  # noqa: E731
    bad_company = ["--company-id", "x", "--output-dir", str(tmp_path), "--interval-seconds", "300"]
    assert market_export.main(bad_company, service_factory=factory) != 0
    short = ["--company-id", str(uuid4()), "--output-dir", str(tmp_path), "--interval-seconds", "30"]
    assert market_export.main(short, service_factory=factory) != 0
    missing = tmp_path / "missing"
    assert market_export.main(cli(missing), service_factory=factory) != 0 and not missing.exists()


def test_main_print_does_not_touch_output_dir(tmp_path, monkeypatch, capsys):
    def fake_export(service, company_id, output_dir, **kwargs):
        market_export.write_json(output_dir, "index.json", market_export.build_index(REGISTRY, [row()], NOW))
        return {"processed": True}

    monkeypatch.setattr(market_export, "export_once", fake_export)
    code = market_export.main(cli(tmp_path, "--execute", "--print"),
                              service_factory=lambda **kw: fake_service())
    assert code == 0 and list(tmp_path.iterdir()) == []
    assert json.loads(capsys.readouterr().out)["schema"] == 1


def test_run_forever_survives_one_failed_round(tmp_path, monkeypatch):
    stopping = threading.Event()
    calls = []

    def fake_export(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("第一轮失败")
        stopping.set()
        return {"processed": True}

    monkeypatch.setattr(market_export, "export_once", fake_export)
    market_export.run_forever(fake_service(), "C", tmp_path, interval_seconds=0, stopping=stopping)
    assert len(calls) == 2


def test_main_hides_exception_text(tmp_path, capsys):
    def factory(**kwargs):
        raise RuntimeError("postgresql://user:secret@host")

    assert market_export.main(cli(tmp_path, "--execute", "--once"), service_factory=factory) == 1
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err


def test_unitless_placeholder_matches_empty_registered_unit():
    from huahai_iot_farm.market_export import same_unit
    assert same_unit("—", "") and same_unit("-", "") and same_unit("", "")
    assert same_unit("mg/L", "mg/L")
    assert not same_unit("—", "mg/L") and not same_unit("mg/L", "") and not same_unit(None, "")
