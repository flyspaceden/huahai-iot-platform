"""AI 水质分析进程：选项、每轮分析、单塘失败、脏点过滤、增量读取（假 service，不连库，只测主流程）。"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from huahai_iot_farm import water_analysis as wa

FIX = json.loads((Path(__file__).parent / "fixtures" / "water_analysis_yx_10min.json").read_text())
LAST_MS = FIX["do"][-1][0]
NOW = datetime.fromtimestamp((LAST_MS + 300_000) / 1000, UTC)
NOW_MS = int(NOW.timestamp() * 1000)
COMPANY = "00000000-0000-0000-0000-000000000001"
ACTOR = {"user_id": "A", "_independent_runtime_task": True}
POND_A = "10000000-0000-0000-0000-00000000000a"
POND_B = "10000000-0000-0000-0000-00000000000b"
POND_KOI = "10000000-0000-0000-0000-00000000000c"
CODES = {41206: "do", 41201: "temp", 41202: "ph", 41210: "sal"}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def row(code, unit=POND_A, value="7", at=None, channel=None):  # overview_iot 的一条读数
    return {"unit_id": unit, "gateway_id": "20000000-0000-0000-0000-000000000001",
            "channel_id": channel or f"c{code}", "metric_code": code, "unit": "ppm" if code == 41210 else "",
            "value_text": value, "observed_at": at, "quality": "SUSPECT", "source_type": "DEVICE"}


def current_rows(unit):
    at = iso(NOW_MS - 120_000)
    return [row(code, unit, str(FIX[name][-1][1]), at) for code, name in CODES.items()]


READINGS = (current_rows(POND_A) + current_rows(POND_B) + [row(41208, POND_B)]
            + [r for r in current_rows(POND_KOI) if r["metric_code"] != 41202])
SERIES = {code: [(at, str(value)) for at, value in FIX[name]]
          for code, name in CODES.items() if name != "sal"}


def with_garbage(series):
    dirty = {code: list(points) for code, points in series.items()}
    for code in dirty:
        dirty[code] += [(LAST_MS - 60_000, "ERR"), (LAST_MS - 30_000, "NaN"), (NOW_MS + 3_600_000, "9")]
    return dirty


def garbage(at, value):  # 脏点每段都返回，验证会被过滤
    return at > NOW_MS or not value.replace(".", "").isdigit()


class FakeService:
    def __init__(self, units, readings, series, explode_on=None):
        self.units, self.readings, self.series, self.explode_on = units, readings, series, explode_on
        self.stores, self.clears, self.chunk_calls = [], [], []
        self.repository = self

    def run(self, actor, org, fn, read_only=False):
        return fn(self)

    def one(self, sql, params=()):
        if "ensure_runtime_task_actor" in sql:
            return {"actor_id": "A"}
        if "runtime_task_session" in sql:
            return {"allowed": True}
        if "pond_water_analysis_units" in sql:
            return {"units": [{"unit_id": unit} for unit in self.units]}
        if "overview_iot" in sql:
            units, codes = set(params[0]), set(params[1])
            return {"facts": {"readings": [r for r in self.readings
                                           if r["unit_id"] in units and r["metric_code"] in codes]}}
        if "koi_unit_telemetry" in sql:
            unit, code, low, high = params[:4]
            self.chunk_calls.append((unit, code, low, high, params[6]))
            if unit == self.explode_on:
                raise RuntimeError("查询失败")
            rows = [{"observed_at": iso(at), "original": {"value_text": value, "quality": "GOOD",
                                                          "source_type": "DEVICE"}}
                    for at, value in self.series.get(code, []) if low <= at < high or garbage(at, value)]
            return {"rows": rows}
        if "pond_water_analysis_store" in sql:
            payload = getattr(params[3], "obj", params[3])
            self.stores.append(Call(params[0], params[1], params[2], payload))
            return {"ok": None}
        if "pond_water_analysis_clear" in sql:
            self.clears.append(params[0])
            return {"ok": None}
        raise AssertionError(sql)


class Call:
    def __init__(self, unit, status, method, payload):
        self.unit, self.status, self.method, self.payload = unit, status, method, payload


def test_plan_unit_selects_items():
    base = [row(41201), row(41202), row(41206)]
    assert wa.plan_unit(base)["keys"] == ("tan", "no2", "nh3", "tan_limit")
    assert wa.plan_unit(base + [row(41207)])["keys"] == ("no2", "tan_limit")
    assert wa.plan_unit(base + [row(41208)])["keys"] == ("tan", "nh3", "tan_limit")
    assert wa.plan_unit(base + [row(41207), row(41208)]) is None
    assert wa.plan_unit([row(41201), row(41206)]) is None
    older = row(41206, at=iso(NOW_MS - 900_000), channel="old")
    newer = row(41206, at=iso(NOW_MS - 60_000), channel="new")
    plan = wa.plan_unit([row(41201), row(41202), older, newer, row(41206, channel="none")])
    assert plan["channels"]["do"]["channel_id"] == "new" and plan["channels"]["sal"] is None


def test_company_round_stores_each_eligible_pond():
    service = FakeService(units=[POND_A, POND_B, POND_KOI], readings=READINGS, series=SERIES)
    out = wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache={})
    assert out == {"units": 3, "stored": 2, "cleared": 1, "failed": 0}
    assert {call.unit for call in service.stores} == {POND_A, POND_B}
    assert service.stores[0].status in ("OK", "NO_DATA") and service.stores[0].method == 1
    assert service.clears == [POND_KOI]
    by_unit = {call.unit: call for call in service.stores}
    assert by_unit[POND_A].status == "OK"  # 真实曲线足够推算
    assert [i["key"] for i in by_unit[POND_B].payload["items"]] == ["tan", "nh3", "tan_limit"]


def test_one_pond_failure_does_not_stop_the_round():
    service = FakeService(units=[POND_A, POND_B], readings=READINGS, series=SERIES, explode_on=POND_A)
    out = wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache={})
    assert out["failed"] == 1 and out["stored"] == 1


def test_non_numeric_and_future_points_are_dropped():
    service, cache = FakeService(units=[POND_A], readings=READINGS, series=with_garbage(SERIES)), {}
    assert wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache=cache)["failed"] == 0
    for entry in cache.values():
        assert all(at <= NOW_MS + 300_000 and isinstance(value, float) for at, value in entry["points"])
    assert service.stores[0].status == "OK"


def test_second_round_reads_only_the_tail():
    service, cache = FakeService(units=[POND_A], readings=READINGS, series=SERIES), {}
    wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache=cache)
    first = len(service.chunk_calls)
    wa.analyse_company(service, ACTOR, COMPANY, now=NOW + timedelta(minutes=10), cache=cache)
    assert len(service.chunk_calls) - first <= 3      # 每个指标只补读最后一段


def test_print_mode_computes_without_writing(capsys):
    service = FakeService(units=[POND_A, POND_KOI], readings=READINGS, series=SERIES)
    code = wa.main(["--company-id", COMPANY, "--interval-seconds", "600", "--execute", "--print"],
                   service_factory=lambda **kwargs: service)
    assert code == 0 and service.stores == [] and service.clears == []
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert {line["unit_id"] for line in lines} == {POND_A, POND_KOI}
    assert any(line["analysis"] and line["analysis"]["limitation"] for line in lines)


def test_salinity_converted_to_ppm_by_channel_unit():
    entry = (9.5, NOW_MS - 60_000)
    assert wa.salinity_ppm(entry, {"unit": "‰"}, NOW_MS) == (9500.0, NOW_MS - 60_000)
    assert wa.salinity_ppm((9507.0, NOW_MS - 60_000), {"unit": "ppm"}, NOW_MS)[0] == 9507.0
    assert wa.salinity_ppm(entry, {"unit": "μS/cm"}, NOW_MS) is None  # 不认识的单位按 None（模型取 0）
    assert wa.salinity_ppm(entry, {"unit": ""}, NOW_MS) is None


def test_identity_conflict_split_to_one_bucket_is_skipped_with_warning(caplog):
    def run(operation):
        raise RuntimeError("HUAI_REASON:" + wa.IDENTITY_CONFLICT)

    reading = {"metric_code": 41206, "gateway_id": "g", "channel_id": "c"}
    with caplog.at_level("WARNING", logger=wa.log.name):
        assert wa._read_segment(run, POND_A, reading, 0, 4 * 600_000, 4) == []
    assert len(caplog.records) == 4  # 拆到一个桶仍冲突：每桶一行，只含塘与指标
    assert all(POND_A in r.getMessage() and "41206" in r.getMessage() for r in caplog.records)
