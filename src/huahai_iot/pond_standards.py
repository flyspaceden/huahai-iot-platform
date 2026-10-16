"""GB11607瞬时限值参考与遥感变化提示；不输出完整国标符合性。"""

import math
from datetime import datetime, timezone

from huahai_iot.remote_sensing_store import timestamp

UTC = timezone.utc  # noqa: UP017 -- 固定root入口使用系统Python 3.10。

SOURCE = "https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/199003/t19900301_66502.shtml"
STANDARD = "GB 11607-1989"


def evaluate_reading(row, water_type, now):
    code = row.get("metric_code")
    common = {
        "metric_code": code,
        "channel_id": row.get("channel_id"),
        "point_name": row.get("point_name"),
        "observed_at": row.get("observed_at"),
        "value": row.get("value")
        if type(row.get("value")) in (int, float) and math.isfinite(row["value"])
        else None,
        "unit": row.get("unit"),
        "standard": STANDARD,
        "source_url": SOURCE,
        "status": "INSUFFICIENT",
    }
    if code not in (41202, 41206):
        return common | {"message": "该实测项尚无已核对、可自动比较的适用条款。"}
    value = row.get("value")
    try:
        age = (now - timestamp(row["observed_at"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        age = -1
    if (
        row.get("source_type") != "DEVICE"
        or row.get("quality") != "GOOD"
        or row.get("calibration_state") != "VERIFIED"
        or row.get("invalidated")
        or type(value) not in (int, float)
        or not math.isfinite(value)
        or not 0 <= age <= 300
    ):
        return common | {"message": "测量质量、标定或时效未通过；暂不参与国标限值判定。"}
    if code == 41202:
        if not 0 <= value <= 14:
            return common | {"message": "pH读数超出物理范围，先核验测量。"}
        if row.get("unit") not in {"—", "1", "pH"}:
            return common | {"message": "pH计量单位待核验。"}
        if water_type != "FRESH":
            return common | {"message": "咸淡水或类型待确认，不自动套用淡水pH限值。"}
        warning = value < 6.5 or value > 8.5
        return common | {
            "status": "WARNING" if warning else "NO_INSTANT_LIMIT_WARNING",
            "clause": "表1项目4：淡水pH 6.5～8.5",
            "message": "实测pH超出淡水条款范围，请及时复测。"
            if warning
            else "本次pH未触及所选淡水限值，不代表全部国标符合。",
        }
    if row.get("unit") != "mg/L":
        return common | {"message": "溶解氧须为mg/L；不将饱和度百分数直接比较。"}
    if not 0 <= value <= 40:
        return common | {"message": "溶解氧读数超出可用测量范围，先核验测量。"}
    return common | {
        "status": "WARNING" if value < 3 else "ATTENTION" if value <= 5 else "NO_INSTANT_LIMIT_WARNING",
        "clause": "表1项目5：其余任何时候不得低于3 mg/L；24小时中16小时以上须大于5 mg/L",
        "message": "实测溶解氧低于通用瞬时下限3 mg/L，请及时复测并处置。"
        if value < 3
        else "溶解氧不高于5 mg/L，请关注；需完整24小时观测核对时段条件。"
        if value <= 5
        else "本次读数未触及通用瞬时下限；尚未判定24小时条款及特殊鱼类条件。",
    }


def remote_changes(samples):
    if len(samples) < 2:
        return ["历史有效观测尚不足两期，暂不判断变化风险。"]
    current, previous = samples[:2]
    if timestamp(current["observed_at"]) <= timestamp(previous["observed_at"]):
        return ["同景影像重算不代表新一期观测，暂不判断变化风险。"]
    if any(p["status"] != "WATER_OBSERVED" for p in (current, previous)):
        return ["本期或上期未有效观测，建议复核影像和现场，暂不比较水质变化。"]
    notes = []
    for key, name in (("chlorophyll", "叶绿素相关指数"), ("turbidity", "红光反射率")):
        a, b = current["water_quality"][key], previous["water_quality"][key]
        if a["status"] == b["status"] == "ESTIMATED" and a["value"] > b["value"]:
            notes.append(name + "较上期升高，提示疑似变化，建议实测复核；不是国标超标结论。")
    if current["water_area_m2"] < previous["water_area_m2"]:
        notes.append("可见水面较上期减少，建议核验水位、遮挡和边界；不直接判定晒塘。")
    return notes or ["暂无满足可比条件的升高提示；不代表水质达标或没有风险。"]


PROOF_KEYS = (
    "station_id",
    "gateway_id",
    "node_id",
    "channel_id",
    "asset_id",
    "point_id",
    "metric_code",
    "unit",
    "config_revision",
    "binding_revision",
)


def checked_reading(raw, expected, water_type, now):
    """冻结原值必须与当前已应用绑定逐项一致；展示层补全值不能作测量证据。"""
    raw = raw or {}
    row = {key: raw.get(key) for key in (*PROOF_KEYS, "value", "quality", "calibration_state", "source_type")}
    row["point_name"] = expected.get("point_name")
    try:
        row["observed_at"] = datetime.fromtimestamp(raw["observed_at_ms"] / 1000, UTC).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        row["observed_at"] = None
    proof = all(raw.get(k) is not None and raw[k] == expected.get(k) for k in PROOF_KEYS)
    row["invalidated"] = not proof or raw.get("invalidated") is True
    result = evaluate_reading(row, water_type, now)
    result["channel_id"] = expected["channel_id"]
    result["metric_code"] = expected["metric_code"]
    if not proof:
        result["message"] = "原始测量身份、单位或当前绑定不匹配，暂不参与国标限值判定。"
    result["evidence"] = {
        "event_id": raw.get("event_id"),
        "observed_at_ms": raw.get("observed_at_ms"),
        "original": {
            k: raw.get(k) for k in (*PROOF_KEYS, "value", "quality", "calibration_state", "source_type")
        },
        "expected": expected,
    }
    return result
