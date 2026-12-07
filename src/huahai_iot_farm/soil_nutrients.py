"""土壤氮磷钾化验值：从检测结果里认出碱解氮、有效磷、速效钾，核对单位，按全国第二次土壤普查养分分级。

只用标准库，不碰数据库。认不出名字、单位不是 mg/kg、不是确定数值的结果一律不算。
"""

import re
from decimal import Decimal, InvalidOperation

CODES = ("N", "P", "K")
ELEMENTS = {"N": "氮", "P": "磷", "K": "钾"}
# 别名按顺序匹配：同一份样本里同一项出现多次时，取排在前面的别名
ALIASES = {
    "N": ("碱解氮", "水解性氮", "速效氮"),
    "P": ("有效磷", "速效磷"),
    "K": ("速效钾",),
}
# 分级界线（mg/kg）：大于第一个数为一级；其后依次“不小于”即为二至五级；都不满足为六级
BOUNDS = {"N": (150, 120, 90, 60, 30), "P": (40, 20, 10, 5, 3), "K": (200, 150, 100, 50, 30)}
GRADE_LABELS = {1: "一级丰富", 2: "二级较丰富", 3: "三级中等", 4: "四级偏低", 5: "五级缺乏", 6: "六级极缺"}
BASIS = "全国第二次土壤普查养分分级"
UNIT = "mg/kg"

_UNITS = frozenset({"mg/kg", "mg·kg-1", "mg·kg⁻¹", "mgkg-1", "毫克/千克", "毫克每千克"})
_SPACE = re.compile(r"\s+")
# 末尾的一对括号（全角半角都算）及其中内容
_TAIL_BRACKET = re.compile(r"[（(]([^（）()]*)[）)]$")
# 括号里写了氧化物（换算成 P2O5、K2O 的数）的不认，和分级表对不上
_OXIDE = ("P2O5", "K2O")
_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
# 数值上限（mg/kg）：超过的视为无效，防止极大指数进入格式化
_MAX_VALUE = Decimal(10**6)
# 数值下限：非零值的数量级不小于 1e-6
_MIN_EXPONENT = -6
_ALIAS_CODE = {alias: code for code in CODES for alias in ALIASES[code]}


def _clean_name(name) -> str | None:
    """整理检测项目名：去掉所有空白和末尾一对括号；括号里写了氧化物的返回 None。"""
    if not isinstance(name, str):
        return None
    text = _SPACE.sub("", name)
    match = _TAIL_BRACKET.search(text)
    if match:
        # 下标数字（P₂O₅、K₂O）先转成普通数字，再按氧化物写法判断
        inside = match.group(1).translate(_SUBSCRIPTS).upper()
        if any(oxide in inside for oxide in _OXIDE):
            return None
        text = text[: match.start()]
    return text


def nutrient_code(name: str) -> str | None:
    """检测项目名 → N/P/K；认不出返回 None。"""
    text = _clean_name(name)
    return _ALIAS_CODE.get(text) if text is not None else None


# 地块的土壤化验正式保存时必须有日期：报告按采样日期取数，没有日期的化验单进不了报告
FIELD_SAMPLE_DATE_MESSAGE = "地块的土壤化验要填采样日期或报告日期"
_SAMPLE_DATE_KEYS = ("sample_date", "sampled_at", "report_date")


def requires_field_sample_date(unit_type, sample, results) -> bool:
    """地块样本里有认得出的氮磷钾项目、却没有采样日期、采样时刻和报告日期中的任何一个时返回 True。

    unit_type 必须由调用方从数据库读出，不能用前端传来的值；sample、results 为 JSON 形式的字典和列表。
    """
    if unit_type != "FIELD":
        return False
    if any((sample or {}).get(key) for key in _SAMPLE_DATE_KEYS):
        return False
    return any(isinstance(row, dict) and nutrient_code(row.get("name")) for row in results or ())


def unit_ok(unit: str | None) -> bool:
    """单位是否为 mg/kg（几种常见写法都认）。"""
    if not isinstance(unit, str):
        return False
    return _SPACE.sub("", unit).lower() in _UNITS


def grade(code: str, value: Decimal) -> int:
    """按分级界线给出 1~6 级；落在界线上的值归到较高的一级。"""
    top, *rest = BOUNDS[code]
    if value > top:
        return 1
    for level, bound in enumerate(rest, start=2):
        if value >= bound:
            return level
    return 6


_SHORT = {level: label[2:] for level, label in GRADE_LABELS.items()}


def grade_short(grade: int) -> str:
    """分级的简称：去掉“一级”等前缀，如 2 → “较丰富”。"""
    return _SHORT[grade]


def range_text(code: str, grade: int) -> str:
    """这一级的数值范围（mg/kg，按 BOUNDS）：一级“高于 150 为丰富”，二到五级“120–150 为较丰富”，
    六级“低于 30 为极缺”；磷、钾各用自己的界线。"""
    bounds, short = BOUNDS[code], _SHORT[grade]
    if grade == 1:
        return f"高于 {bounds[0]} 为{short}"
    if grade == 6:
        return f"低于 {bounds[-1]} 为{short}"
    return f"{bounds[grade - 1]}–{bounds[grade - 2]} 为{short}"


def hint(code: str, grade: int | None) -> str:
    """方向性提示，不写施肥用量。"""
    element = ELEMENTS[code]
    if grade is None:
        return "这次化验没有这一项"
    if grade <= 2:
        return f"{element}含量充足"
    if grade == 3:
        return f"{element}含量中等"
    return f"{element}偏低，建议补充{element}肥，具体用量请农技人员确定"


def _value(raw) -> Decimal | None:
    """把结果值转成非负的有限小数；转不了返回 None。"""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value < 0 or value > _MAX_VALUE:
        return None
    # 极小指数（如 1e-1000000）格式化后是上百万位的字符串；mg/kg 的值不会小于 1e-6，按无效处理
    if value != 0 and value.adjusted() < _MIN_EXPONENT:
        return None
    return value


def pick(results: list[dict]) -> dict[str, dict]:
    """从一份样本的检测结果里挑出认得的氮磷钾：{"N": {"name", "value"}, …}，只含认出的项。"""
    found: dict[str, tuple[int, dict]] = {}
    for result in results or ():
        if not isinstance(result, dict) or result.get("qualifier") != "VALUE":
            continue
        alias = _clean_name(result.get("name"))
        code = _ALIAS_CODE.get(alias) if alias is not None else None
        if code is None or not unit_ok(result.get("unit")):
            continue
        value = _value(result.get("value"))
        if value is None:
            continue
        rank = ALIASES[code].index(alias)
        # 同一项有多个结果时取别名排在前面的；同一别名保留先出现的
        if code not in found or rank < found[code][0]:
            found[code] = (rank, {"name": alias, "value": value})
    return {code: found[code][1] for code in CODES if code in found}


def _value_text(value: Decimal) -> str:
    """化验单上的十进制写法，去掉多余的尾零。"""
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "") else text


def items(picked: dict) -> list[dict]:
    """固定三项、顺序氮磷钾；没化验的项数值和级别为空。"""
    out = []
    for code in CODES:
        entry = picked.get(code)
        level = grade(code, entry["value"]) if entry else None
        out.append({
            "code": code,
            "element": ELEMENTS[code],
            "name": entry["name"] if entry else ALIASES[code][0],
            "value_text": _value_text(entry["value"]) if entry else None,
            "unit": UNIT,
            "grade": level,
            "grade_label": GRADE_LABELS[level] if level else None,
            "hint": hint(code, level),
        })
    return out
