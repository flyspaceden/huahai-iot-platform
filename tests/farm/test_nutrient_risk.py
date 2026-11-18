"""阈值全为合成夹具，只验间接风险合同，不是现场养殖建议。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import nutrient_risk as risk
from huahai_iot_farm import rule_engine as engine

NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
UNIT = str(uuid4())


def definition(code="AMMONIA"):
    value = next(t["definition"] for t in risk.templates() if t["code"] == code)
    value.update(
        unit_ids=[UNIT],
        risk_basis="仅供本地合成测试",
        sustain_seconds=60,
        recovery_seconds=60,
        stale_after_seconds=120,
    )
    value["condition"]["alignment_seconds"] = 60
    for leaf in value["condition"]["conditions"]:
        leaf["value"] = "8" if leaf["metric_code"] == 41202 else "25"
        if leaf["statistic"] != "LATEST":
            leaf.update(
                window_seconds=600, minimum_samples=3, max_gap_seconds=300, minimum_coverage_percent="100"
            )
            leaf["value"] = "2"
    return engine.validate_definition(value)


def reading(code, value, at=NOW, **extra):
    return {
        "unit_id": UNIT,
        "metric_code": code,
        "value_text": str(value),
        "observed_at": at.isoformat(),
        "source_type": "DEVICE",
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "point_id": "probe",
        "gateway_id": "gateway",
        "channel_id": str(code),
        **extra,
    }


def evaluate(value, rows, now=NOW):
    return center._result(value, rows, now=now, unit_id=UNIT)


@pytest.mark.parametrize("template", risk.templates())
def test_templates_are_incomplete_drafts_without_site_defaults(template):
    draft = template["definition"]
    assert engine.validate_draft_shape(draft) == draft
    assert not draft["unit_ids"] and "sustain_seconds" not in draft
    assert all(leaf["value"] == "" for leaf in draft["condition"]["conditions"])
    with pytest.raises(ValueError):
        engine.validate_definition(draft)


@pytest.mark.parametrize("code", list(risk.PROFILES))
def test_profiles_survive_normalization_and_emit_no_concentration(code):
    value = definition(code)
    assert engine.validate_definition(value) == value
    proof = risk.assessment(value)
    assert proof["nature"] == "INDIRECT_RISK" and "浓度" in proof["limitation"]
    assert "value" not in proof and "probability" not in proof


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d.update(severity="CRITICAL"),
        lambda d: d.update(risk_basis=""),
        lambda d: d.update(sustain_seconds=0),
        lambda d: d["condition"].update(op="any"),
        lambda d: d["condition"]["conditions"][0].update(metric_code=41204),
        lambda d: d["condition"]["conditions"][0].update(comparison="LTE"),
        lambda d: d["condition"]["conditions"][0].update(value="0"),
    ],
)
def test_risk_cannot_be_relabelled_single_ec_signal_or_emergency(mutation):
    value = definition()
    mutation(value)
    with pytest.raises(ValueError):
        engine.validate_definition(value)


def test_ammonia_needs_both_aligned_valid_same_pond_inputs():
    value = definition()
    rows = [reading(41202, 8.3), reading(41201, 28)]
    assert evaluate(value, rows)["truth"] == "TRUE"
    for changed in [
        reading(41201, 28, unit_id=str(uuid4())),
        reading(41201, 28, calibration_state="UNVERIFIED"),
        reading(41201, 28, NOW - timedelta(seconds=90)),
    ]:
        assert evaluate(value, [rows[0], changed])["truth"] == "UNKNOWN"
    assert evaluate(value, [reading(41202, 7), rows[1]])["truth"] == "FALSE"


def test_missing_input_cannot_close_existing_risk_even_if_other_condition_is_false():
    value = definition()
    matched = evaluate(value, [reading(41202, 8.3), reading(41201, 28)])
    state = {"active": True}
    missing = evaluate(value, [reading(41202, 7)])
    assert matched["truth"] == "TRUE" and missing["truth"] == "UNKNOWN"
    updated, changes = engine.transition(
        state,
        missing,
        now=NOW,
        effective_at=NOW,
        sustain_seconds=60,
        recovery_seconds=60,
        stale_after_seconds=120,
    )
    assert updated["active"] and changes == []


@pytest.mark.parametrize("code", ["NITRITE", "NUTRIENTS"])
def test_window_risk_needs_coverage_and_identical_windows(code):
    value = definition(code)
    rows = []
    for offset, high in [(600, False), (300, True), (0, False)]:
        for metric in [41202, 41206]:
            reading_value = 1 if code == "NITRITE" else 6 if high else 3
            rows.append(reading(metric, reading_value, NOW - timedelta(seconds=offset)))
    assert evaluate(value, rows)["truth"] == "TRUE"
    assert evaluate(value, rows[-2:])["truth"] == "UNKNOWN"
    value["condition"]["conditions"][1]["window_seconds"] = 900
    with pytest.raises(ValueError, match="相同统计窗口"):
        engine.validate_definition(value)


class Tx:
    org = uuid4()

    def __init__(self):
        self.events, self.outbox = [], []

    def one(self, sql, params=()):
        return None

    def insert(self, table, row):
        assert table == "pond_alert_events"
        row = {**row, "evidence": row["evidence"].obj, "notification_generation": 1}
        self.events.append(row)
        return row

    def execute(self, sql, params):
        assert "pond_alert_outbox" in sql
        self.outbox.append(params[4].obj)


def test_worker_uses_existing_events_and_outbox_and_freezes_joint_targets(monkeypatch):
    value = definition("NUTRIENTS")
    # 只隔离当前鱼种读取，事件和outbox走真实实现。
    monkeypatch.setattr(worker, "_matched_sources", lambda *args: [])
    tx = Tx()
    result = evaluate(
        value,
        [
            reading(code, v, NOW - timedelta(seconds=t))
            for t, v in [(600, 3), (300, 6), (0, 3)]
            for code in [41202, 41206]
        ],
    )
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "合成基地", "name": "合成塘"},
        result,
        "OPEN",
        NOW,
        value,
        {"mode": "ALL_AUTHORIZED"},
    )
    assert len(tx.events) == len(tx.outbox) == 1
    event, notice = tx.events[0], tx.outbox[0]
    assert event["alert_type"] == "RULE" and event["source_type"] == "DEVICE"
    assert event["value"] is None and event["unit"] == ""
    assert event["metric_label"] == notice["type_label"] == "总氮/总磷相关风险"
    assert risk.event_assessment(event)["targets"] == ["总氮", "总磷"]
    frozen = deepcopy(risk.event_assessment(event))
    value["risk_basis"] = "后来修改"
    assert risk.event_assessment(event) == frozen


def test_incomplete_risk_draft_is_accepted_by_real_center_validator():
    class DraftTx:
        org = uuid4()

        def all(self, sql, params=()):
            return []

        def one(self, sql, params=()):
            return None

        def resource(self, kind, identity):
            assert str(identity) == UNIT
            return {"unit_type": "POND"}

    value = risk.templates()[0]["definition"]
    value["unit_ids"] = [UNIT]
    saved = center.draft(DraftTx(), value, uuid4())
    assert saved["risk_profile"] == "AMMONIA" and saved["risk_basis"] == ""


def test_recovery_needs_aligned_inputs_too():
    value = definition()
    delayed = reading(41201, 28, NOW - timedelta(seconds=90))
    result = evaluate(value, [reading(41202, 7), delayed])
    assert result["truth"] == "UNKNOWN"
    assert any("采样时间不匹配" in message for message in result["missing"])


def test_notification_describes_indirect_risk_without_false_missing_value():
    from huahai_iot_farm.alert_notifications import WechatAlertProvider, _template_value

    calls = []

    def transport(url, body):
        calls.append((url, body))
        return (
            {"access_token": "synthetic-token", "expires_in": 7200}
            if "stable_token" in url
            else {"errcode": 0}
        )

    adapter = WechatAlertProvider(
        appid="wx0000000000000000",
        app_secret="synthetic-secret",
        template_id="synthetic-template",
        transport=transport,
        field_map={"location": "thing1", "type_label": "thing2", "value": "thing3"},
    )
    sample = {
        "unit_id": UNIT,
        "organization_id": str(uuid4()),
        "test_only": False,
        "source_type": "DEVICE",
        "base_name": "合成基地",
        "pond_code": "1",
        "type_label": "氨氮相关风险",
        "value": None,
        "triggered_at": NOW.isoformat(),
        "evidence": {"risk_assessment": risk.assessment(definition())},
    }
    adapter.send(openid="synthetic-openid", event=sample)
    assert calls[-1][1]["data"]["thing3"]["value"] == "间接风险，查看原因"
    text = _template_value("type_label", "很长的合成风险标题" * 4 + "，触发条件已解除", sample)
    assert len(text) <= 20 and text.endswith("，触发条件已解除")
