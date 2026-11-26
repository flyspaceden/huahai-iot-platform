"""锦鲤通道第 8 步：鱼池每日摘要（模型可用时 AI 写，否则规则文字）。

纯函数用例不连库；带 postgres 的用例要求本地专用测试库已执行 next/042，
夹具把演练公司临时改成锦鲤，结束改回水产养殖。
"""

import json
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit, owner  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, database, unit  # noqa: F401

from huahai_iot_farm import koi_board, koi_summary
from huahai_iot_farm.koi_summary import (
    PROMPT_VERSION,
    BailianKoiSummary,
    build_facts,
    build_from_environment,
    fallback_text,
    run_once,
    validate_text,
)
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository

LOCAL = ZoneInfo("Asia/Shanghai")
FACTS = {"coverage_hours": 24, "indicators": {"do": {"name": "溶解氧", "unit": "mg/L", "min": 5.8, "min_at": "05:10",
         "max": 8.4, "max_at": "15:20", "mean": 7.1, "level_worst": "WARN"}}, "alerts": []}


# ---------------------------------------------------------------- 纯函数

def test_prompt_version():
    assert PROMPT_VERSION == "KOI_DAILY_SUMMARY_1"


def test_validate_accepts_grounded_text():
    assert validate_text("水质整体优。凌晨 05:10 溶解氧降到 5.8 mg/L，建议夜间加开增氧。", FACTS)


def test_validate_rejects_invented_number():
    assert not validate_text("溶解氧最低降到 4.2 mg/L，建议夜间加开增氧，注意观察鱼的状态。", FACTS)


def test_validate_rejects_drug_name():
    assert not validate_text("溶解氧降到 5.8 mg/L，建议全池泼洒高锰酸钾并加开增氧。", FACTS)


def test_validate_rejects_invented_time_and_bad_length():
    assert not validate_text("凌晨 04:10 溶解氧降到 5.8 mg/L，建议夜间加开增氧，注意观察。", FACTS)
    assert not validate_text("溶解氧 5.8。", FACTS)  # 太短
    assert not validate_text("溶解氧 5.8 mg/L，" + "注意观察鱼的状态" * 40, FACTS)  # 太长
    assert not validate_text(None, FACTS) and not validate_text(123, FACTS)


def test_validate_accepts_rounding_hour_count_and_coverage():
    facts = {**FACTS, "coverage_hours": 20.5,
             "indicators": {"do": {**FACTS["indicators"]["do"], "mean": 7.0833}}}
    # 两位小数写法、时间的小时数、需要留意的指标个数、覆盖小时数
    assert validate_text("过去 20.5 小时有 1 项需要留意：溶解氧平均 7.08 mg/L，5 点前后最低，建议增氧。", facts)
    assert validate_text("溶解氧平均 7.1 mg/L，凌晨 5 点降到 5.8 mg/L，建议夜间加开增氧并观察。", facts)
    assert not validate_text("溶解氧平均 7.12 mg/L，凌晨降到 5.8 mg/L，建议夜间加开增氧并观察。", facts)


def test_fallback_texts():
    assert fallback_text({**FACTS, "coverage_hours": 5}) == "数据不足，暂无摘要。"
    calm = {"coverage_hours": 24, "indicators": {"do": {**FACTS["indicators"]["do"], "level_worst": "GREAT"}}, "alerts": []}
    assert fallback_text(calm) == "过去 24 小时各项指标都在正常范围。"
    assert fallback_text(FACTS).startswith("过去 24 小时有 1 项指标需要留意：溶解氧")


def test_fallback_text_lists_each_attention_item():
    facts = {"coverage_hours": 24, "alerts": [], "indicators": {
        "do": FACTS["indicators"]["do"],
        "ph": {"name": "pH", "unit": "", "min": 7.2, "min_at": "06:00", "max": 9.3, "max_at": "16:00",
               "mean": 8.1, "level_worst": "DANGER"},
        "temp": {"name": "水温", "unit": "℃", "min": 19, "min_at": "06:00", "max": 22, "max_at": "15:00",
                 "mean": 20.5, "level_worst": "GREAT"},
    }}
    assert fallback_text(facts) == (
        "过去 24 小时有 2 项指标需要留意：溶解氧最低到 5.8 mg/L（注意）；pH最高到 9.3（危险）。"
    )


def test_build_facts_shape():
    now = datetime(2026, 11, 25, 22, 30, tzinfo=UTC)  # 上海 11-26 06:30
    items = [
        {"key": "do", "name": "溶解氧", "unit": "mg/L", "state": "OK", "level": "OK", "value": 6.5,
         "source": "PROBE"},
        {"key": "kh", "name": "KH 碱度", "unit": "mg/L", "state": "OK", "level": "DANGER", "value": 40.0,
         "source": "MANUAL"},
        {"key": "gh", "name": "GH 硬度", "unit": "mg/L", "state": "NOT_MEASURED", "level": None,
         "value": None, "source": None},
    ]
    day = {"do": {"min": 5.8, "min_at": now - timedelta(hours=2), "max": 8.4, "max_at": now - timedelta(hours=16),
                  "mean": 7.123456, "warn_minutes": 30, "danger_minutes": 0}}
    alerts = [{"name": "溶解氧", "level": "WARNING", "at": now - timedelta(hours=1), "active": True}]
    facts = build_facts(items, day, alerts, 23.97)
    assert facts["coverage_hours"] == 24.0 and facts["window_hours"] == 24
    do = facts["indicators"]["do"]
    assert do["min_at"] == "04:30" and do["max_at"] == "14:30" and do["mean"] == 7.12
    assert do["level_worst"] == "WARN" and do["warn_minutes"] == 30
    assert facts["indicators"]["kh"] == {"name": "KH 碱度", "unit": "mg/L", "value": 40.0, "level_worst": "DANGER"}
    assert "gh" not in facts["indicators"]
    assert facts["alerts"] == [{"name": "溶解氧", "level": "WARNING", "at": "05:30", "active": True}]
    json.dumps(facts)  # 能直接存 jsonb


# ---------------------------------------------------------------- 模型客户端（不联网）

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def model_client(tmp_path, response):
    key = tmp_path / "key"
    key.write_text("sk-test")
    key.chmod(0o600)
    sent = []

    def transport(endpoint, token, body, timeout):
        sent.append(json.loads(body))
        return json.dumps(response, ensure_ascii=False).encode()

    client = BailianKoiSummary(endpoint=ENDPOINT, allowed_origin="https://dashscope.aliyuncs.com",
                               model="qwen3.8-flash", key_file=str(key), transport=transport)
    return client, sent


def chat(content):
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}]}


def test_model_client_returns_text_and_prompt_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(koi_summary, "protected_model_key", lambda path: "sk-test")
    text = "凌晨 05:10 溶解氧降到 5.8 mg/L，建议夜间加开增氧。"
    client, sent = model_client(tmp_path, chat(json.dumps({"text": text}, ensure_ascii=False)))
    assert client.summarize(FACTS) == text
    system = sent[0]["messages"][0]["content"]
    for phrase in ("3", "5", "只用", "换水", "增氧", "遮光", "滤材", "停喂", "药"):
        assert phrase in system
    assert json.loads(sent[0]["messages"][1]["content"])["facts"] == FACTS


@pytest.mark.parametrize("response", [chat(""), chat("not json"), chat(json.dumps({"x": 1})), {"error": "x"},
                                      {"choices": []}])
def test_model_client_rejects_bad_responses(tmp_path, monkeypatch, response):
    monkeypatch.setattr(koi_summary, "protected_model_key", lambda path: "sk-test")
    client, _ = model_client(tmp_path, response)
    with pytest.raises(ValueError):
        client.summarize(FACTS)


def test_build_from_environment_needs_three_switches(tmp_path):
    env = {"HUAI_FARM_KOI_SUMMARY_LLM_ENABLED": "true", "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED": "true",
           "HUAI_SENSOR_VISION_API": "bailian", "HUAI_SENSOR_VISION_ENDPOINT": ENDPOINT,
           "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
           "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash", "HUAI_SENSOR_VISION_KEY_FILE": str(tmp_path / "key")}
    assert isinstance(build_from_environment(environ=env), BailianKoiSummary)
    for name in ("HUAI_FARM_KOI_SUMMARY_LLM_ENABLED", "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED",
                 "HUAI_SENSOR_VISION_API"):
        assert build_from_environment(environ={**env, name: "false"}) is None, name
    assert build_from_environment(environ={**env, "HUAI_SENSOR_VISION_MODEL": ""}) is None
    assert build_from_environment(environ={}) is None
    with pytest.raises(ValueError):  # 开关都开但连接配置不对：启动时报错，不悄悄退回
        build_from_environment(environ={**env, "HUAI_SENSOR_VISION_MODEL": "gpt-x"})


# ---------------------------------------------------------------- 带库

GATEWAY = str(uuid4())


def at_local(hhmm, day=None):
    hour, minute = (int(x) for x in hhmm.split(":"))
    day = day or datetime.now(LOCAL).date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=LOCAL)


def clear_summaries():
    with owner() as c:
        c.execute("DELETE FROM farm.koi_daily_summaries WHERE organization_id=%s", (I["organization_id"],))


@pytest.fixture
def koi_run(database, koi_company):
    def run(callback):
        return PostgresFarmRepository(database).run(LOCAL_PROFILES["admin"], I["organization_id"], callback)
    clear_summaries()
    yield run
    clear_summaries()  # 本用例生成的摘要（含“明天”的）不留给其他用例


@pytest.fixture
def koi_unit_with_data(koi_unit, monkeypatch):
    """溶解氧探头替身：最新读数 5.8，过去 24 小时每 5 分钟一个 5.8 的点（注意档）。"""

    def latest(tx, unit_ids, now):
        reading = {"value": 5.8, "observed_at": now - timedelta(minutes=1), "freshness_seconds": 60,
                   "display_seconds": 600, "gateway_id": GATEWAY, "channel_id": "ch-do"}
        return {str(u): {41206: [reading]} for u in unit_ids if str(u) == str(koi_unit)}

    def rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets):
        step = (until_ms - since_ms) / buckets
        return [
            {"observed_at": datetime.fromtimestamp((since_ms + step * (i + 0.5)) / 1000, UTC).isoformat(),
             "original": {"value_text": "5.8", "quality": "GOOD", "source_type": "DEVICE"}}
            for i in range(buckets)
        ]

    monkeypatch.setattr(koi_board, "_probe_readings", latest)
    monkeypatch.setattr(koi_board, "_telemetry_rows", rows)
    return koi_unit


def summary_row(unit_id, day=None):
    with owner() as c:
        c.execute("SET row_security = off")
        cur = c.execute(
            "SELECT source,text,facts,model,prompt_version,summary_date FROM farm.koi_daily_summaries "
            "WHERE organization_id=%s AND unit_id=%s AND summary_date=%s",
            (I["organization_id"], unit_id, day or datetime.now(LOCAL).date()),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return dict(zip(["source", "text", "facts", "model", "prompt_version", "summary_date"], row, strict=True))


def test_run_once_uses_rule_when_model_fails(koi_run, koi_unit_with_data):
    class Broken:
        model = "qwen3.8-flash"

        def summarize(self, facts):
            raise TimeoutError()

    assert koi_run(lambda tx: run_once(tx, Broken(), at_local("06:30"))) >= 1
    row = summary_row(koi_unit_with_data)
    assert row["source"] == "RULE" and row["text"] and row["model"] is None
    assert row["text"].startswith("过去 24 小时有 1 项指标需要留意：溶解氧最低到 5.8 mg/L（注意）")
    assert row["prompt_version"] == PROMPT_VERSION and row["facts"]["indicators"]["do"]["min"] == 5.8
    assert koi_run(lambda tx: run_once(tx, Broken(), at_local("07:00"))) == 0     # 当天不重复生成


def test_run_once_waits_until_six(koi_run, koi_unit_with_data):
    assert koi_run(lambda tx: run_once(tx, None, at_local("05:30"))) == 0
    assert summary_row(koi_unit_with_data) is None


def test_run_once_uses_model_text_when_grounded(koi_run, koi_unit_with_data, koi_clients):
    seen = []

    class Good:
        model = "qwen3.8-flash"

        def summarize(self, facts):
            seen.append(facts)
            return "过去 24 小时溶解氧一直在 5.8 mg/L，偏低，建议夜间加开增氧，适当减少投喂。"

    class Invented(Good):
        def summarize(self, facts):
            return "溶解氧最低降到 3.1 mg/L，建议立即加开增氧并减少投喂，注意观察。"

    today = datetime.now(LOCAL).date()
    assert koi_run(lambda tx: run_once(tx, Good(), at_local("06:30", today))) >= 1
    row = summary_row(koi_unit_with_data, today)
    assert row["source"] == "AI" and row["model"] == "qwen3.8-flash" and row["text"].startswith("过去 24 小时溶解氧")
    assert seen and seen[0]["indicators"]["do"]["level_worst"] == "WARN"
    # 看板读当天的摘要
    board = koi_clients.farmer.get(f"{ORG_PATH}/units/{koi_unit_with_data}/koi/board").json()["data"]
    assert board["summary"]["source"] == "AI" and board["summary"]["date"] == today.isoformat()
    assert board["summary"]["text"] == row["text"] and board["summary"]["generated_at"]
    # 编造数字：改用规则文字（换一天，避免与上一条冲突）
    tomorrow = today + timedelta(days=1)
    koi_run(lambda tx: run_once(tx, Invented(), at_local("06:30", tomorrow)))
    assert summary_row(koi_unit_with_data, tomorrow)["source"] == "RULE"


def test_run_once_aquaculture_returns_zero(database, clients):
    unit_id = unit(clients)
    repo = PostgresFarmRepository(database)
    assert repo.run(LOCAL_PROFILES["admin"], I["organization_id"],
                    lambda tx: run_once(tx, None, at_local("06:30"))) == 0
    assert summary_row(unit_id) is None


def test_board_summary_null_before_generation(koi_clients, koi_unit):
    data = koi_clients.farmer.get(f"{ORG_PATH}/units/{koi_unit}/koi/board").json()["data"]
    assert data["summary"] is None


def test_summary_date_is_local_date():
    assert koi_summary.local_day(datetime(2026, 11, 25, 22, 30, tzinfo=UTC)) == date(2026, 11, 26)


def test_koi_routine_end_to_end_with_task_actor(database, koi_run, koi_unit_with_data, tmp_path, monkeypatch):
    """真实任务链路：公司范围函数挑出锦鲤公司 → 系统任务账号 → 先开默认预警、再补摘要（不调模型，规则文字）。"""
    from huahai_iot_farm import alert_settings, runtime_tasks
    from huahai_iot_farm.service import FarmService

    unit_id = koi_unit_with_data
    reading = {"unit_id": unit_id, "metric_code": 41206, "value_text": "5.8", "quality": "GOOD",
               "observed_at": "2026-11-26T08:00:00+00:00", "collection_provenance": {"resolution_state": "RESOLVED"}}
    monkeypatch.setattr(alert_settings, "_latest_readings", lambda tx, unit_ids, codes: {
        (str(unit_id), 41206): [reading]} if 41206 in codes else {})
    with owner() as c:
        c.execute("DELETE FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],))
    with database() as c:
        scopes = [r[0] for r in c.execute("SELECT organization_id FROM farm.runtime_task_scopes('koi-routine')")]
        assert I["organization_id"] in {str(s) for s in scopes}
        actor = c.execute("SELECT farm.ensure_runtime_task_actor(%s)", (I["organization_id"],)).fetchone()[0]
        c.commit()
    assert actor is not None
    service = FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path,
                          load_alert_provider_from_environment=False, load_alert_channels_from_environment=False)
    try:
        result = runtime_tasks.koi_routine_once(
            service, {"user_id": str(actor), "_independent_runtime_task": True}, I["organization_id"],
            now=at_local("06:30"),
        )
        assert result["seeded"] >= 1 and result["summaries"] >= 1
        assert summary_row(unit_id)["source"] == "RULE"
        with owner() as c:
            row = c.execute(
                "SELECT enabled,warn_low,crit_low,updated_by FROM farm.alert_items WHERE organization_id=%s "
                "AND unit_id=%s AND metric_code=41206", (I["organization_id"], unit_id),
            ).fetchone()
        assert row[0] is True and row[1] == 5 and row[2] is None and str(row[3]) == str(actor)
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s",
                      (I["organization_id"], unit_id))
            c.execute("DELETE FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],))
