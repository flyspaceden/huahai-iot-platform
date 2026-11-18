"""氮磷间接风险方案：复用组合规则，不生成浓度或现场安全结论。"""

from copy import deepcopy

PROFILES = {
    "AMMONIA": {
        "title": "氨氮相关风险",
        "targets": ["氨氮"],
        "summary": "pH与水温共同达到配置条件，提示氨毒性增强条件；未测总氨氮，不能确定实际氨毒性。",
        "recommendation": "同步复测总氨氮、pH与水温，并记录采样时间。",
        "signals": [(41202, "LATEST", "GTE"), (41201, "LATEST", "GTE")],
    },
    "NITRITE": {
        "title": "亚硝酸盐积累风险",
        "targets": ["亚硝酸盐"],
        "summary": "窗口内持续低氧并伴随低pH，提示硝化环境可能受扰；不能确认亚硝酸盐已升高。",
        "recommendation": "检查增氧与探头状态，同步复测亚硝酸盐和总氨氮。",
        "signals": [(41206, "MAX", "LTE"), (41202, "MAX", "LTE")],
    },
    "NUTRIENTS": {
        "title": "总氮/总磷相关风险",
        "targets": ["总氮", "总磷"],
        "summary": (
            "pH与溶氧在同一窗口内均出现较大波动，提示可能的生物活动变化；"
            "不能区分氮、磷或排除增氧、换水等原因。"
        ),
        "recommendation": "核对增氧、换水和投喂记录，同步检测总氮、总磷；必要时检查藻类。",
        "signals": [(41202, "RANGE", "GTE"), (41206, "RANGE", "GTE")],
    },
}
LIMITATION = "间接风险推断，不代表浓度、超标概率或检测合格；未触发也不证明安全。"


def profile(value):
    if not isinstance(value, str) or value not in PROFILES:
        raise ValueError("氮磷风险方案不受支持")
    return PROFILES[value]


def templates():
    """不预填现场阈值、持续时长或塘口，不自动启用。"""
    return [
        {
            "code": code,
            "title": item["title"],
            "summary": item["summary"],
            "limitation": LIMITATION,
            "definition": {
                "title": item["title"],
                "risk_profile": code,
                "risk_basis": "",
                "severity": "WARNING",
                "unit_ids": [],
                "condition": {
                    "op": "all",
                    "conditions": [
                        {
                            "op": "compare",
                            "source": "WATER",
                            "metric_code": metric,
                            "statistic": statistic,
                            "comparison": comparison,
                            "value": "",
                        }
                        for metric, statistic, comparison in item["signals"]
                    ],
                },
            },
        }
        for code, item in PROFILES.items()
    ]


def validate(definition):
    """限定已解释的机制，避免改成EC/TDS重复信号或单条件也成立。"""
    item = profile(definition["risk_profile"])
    if definition["severity"] != "WARNING":
        raise ValueError("间接氮磷风险只支持预警等级，不能作为紧急超标结论")
    basis = definition.get("risk_basis")
    if not isinstance(basis, str) or not basis.strip() or len(basis) > 2000:
        raise ValueError("请填写本塘阈值及持续时间的适用依据")
    if definition["sustain_seconds"] <= 0 or definition["recovery_seconds"] <= 0:
        raise ValueError("氮磷风险须明确非零持续和恢复时间")
    condition = definition["condition"]
    children = condition.get("conditions", [])
    actual = [(r.get("metric_code"), r.get("statistic"), r.get("comparison")) for r in children]
    if (
        condition["op"] != "all"
        or actual != item["signals"]
        or any(r.get("op") != "compare" or r.get("source") != "WATER" for r in children)
    ):
        raise ValueError("风险方案须保留原有水质指标、统计方式及全部满足关系")
    from .rule_engine import number

    for leaf in children:
        upper = {41202: 14, 41201: 80}.get(leaf["metric_code"])
        value = number(leaf["value"])
        if value <= 0 or upper is not None and value > upper:
            raise ValueError("风险条件阈值须为指标有效范围内的正数")
    if item["signals"][0][1] != "LATEST":
        windows = {r["window_seconds"] for r in children}
        if len(windows) != 1:
            raise ValueError("同一风险的水质条件须使用相同统计窗口")


def assessment(definition):
    code = definition.get("risk_profile")
    if not code:
        return None
    item = profile(code)
    return {
        "profile": code,
        "method_version": 1,
        "nature": "INDIRECT_RISK",
        **{key: deepcopy(item[key]) for key in ("title", "targets", "summary", "recommendation")},
        "limitation": LIMITATION,
        "basis": definition.get("risk_basis", ""),
    }


def event_assessment(event):
    value = (event.get("evidence") or {}).get("risk_assessment")
    return value if isinstance(value, dict) and value.get("nature") == "INDIRECT_RISK" else None


def complete_result(definition, result):
    """间接风险不能用另一条件不成立掩盖缺测，并据此关闭旧事件。"""
    if not definition.get("risk_profile"):
        return result
    result["risk_assessment"] = assessment(definition)
    if result.get("truth") == "FALSE":
        from .rule_engine import instant

        try:
            times = [instant(child.get("clock_at")) for child in result.get("children", [])]
            aligned = (
                len(times) == 2
                and (max(times) - min(times)).total_seconds() <= definition["condition"]["alignment_seconds"]
            )
        except (ValueError, TypeError):
            aligned = False
        if not aligned:
            result.setdefault("missing", []).append("风险解除依据的采样时间不匹配")
    if result.get("missing") or any(child.get("truth") == "UNKNOWN" for child in result.get("children", [])):
        result.update(
            truth="UNKNOWN",
            observed_at=None,
            clock_at=None,
            clock_valid_until=None,
            clock_certificates=[],
            supporting_paths=[],
            supporting_input_indices=[],
        )
        result.setdefault("missing", []).append("氮磷风险依据不完整，不能确认触发条件已解除")
    return result


def event_label(event, fallback):
    value = event_assessment(event)
    return value["title"] if value else fallback
