"""保险公司查看授权：十类数据与四套权限包（设计稿 INSURER_ACCESS_DESIGN_20261128 §5、§6）。

- 十类的顺序即固定顺序；“基本档案”（PROFILE）必选。
- 权限包只是界面上的快捷方式，授权里存实际勾选的种类。
- “摄像头照片”（CAMERA，迁移 148）另收费：任何权限包（含“全部可看”）都不带；只对地块有意义。
"""

from __future__ import annotations

from typing import Any

CATEGORIES: tuple[dict[str, Any], ...] = (
    {"code": "PROFILE", "label": "基本档案", "required": True,
     "hint": "名称、编号、面积、位置和地理范围、养殖品种、所属基地和公司"},
    {"code": "READINGS", "label": "读数和曲线", "required": False,
     "hint": "探头当前读数、历史曲线（塘口水质、地块土壤）"},
    {"code": "DEVICES", "label": "设备状态", "required": False,
     "hint": "盒子和探头是否在线、最后上报时间；设备离线在这里看"},
    {"code": "ALERTS", "label": "预警", "required": False,
     "hint": "塘口水质预警、地块土壤预警和所在基地的天气预警（暴雨、大风、高温、低温）的内容、发生时间、"
             "当前是否已处理；并收到预警提醒。不含设备离线"},
    {"code": "AI", "label": "AI 分析和建议", "required": False,
     "hint": "AI 水质分析、增氧建议"},
    {"code": "RECORDS", "label": "养殖记录", "required": False,
     "hint": "塘口的放苗、补苗、投喂、死亡、转塘、捕捞、每日汇总；"
             "地块的种植记录（施肥、灌溉、打药、修剪、采收、巡园）"},
    {"code": "PHOTOS", "label": "现场照片", "required": False,
     "hint": "农事照片"},
    {"code": "CAMERA", "label": "摄像头照片", "required": False,
     "hint": "地块摄像头定时拍的照片；也可由这家保险公司的总开关统一开通"},
    {"code": "DOCUMENTS", "label": "报告和检测资料", "required": False,
     "hint": "养殖报告、机构检测报告、资质证照、AI 分析报告、地块的土壤化验值；有原件的可以打开"},
    {"code": "WEATHER", "label": "天气", "required": False,
     "hint": "塘或地块所在基地的天气和预报；基地有气象站时还有气象站实测"},
)

_ORDER: tuple[str, ...] = tuple(item["code"] for item in CATEGORIES)
CATEGORY_CODES: frozenset[str] = frozenset(_ORDER)

_BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]


def _ordered(codes) -> list[str]:
    wanted = set(codes)
    return [code for code in _ORDER if code in wanted]


PRESETS: tuple[dict[str, Any], ...] = (
    {"code": "BASIC", "label": "基础监测", "use": "只确认塘和地块在、数据正常",
     "categories": _ordered(_BASIC)},
    {"code": "UNDERWRITING", "label": "承保核验", "use": "保前验标：养了什么、养了多少",
     "categories": _ordered(_BASIC + ["RECORDS", "PHOTOS", "DOCUMENTS"])},
    {"code": "RISK", "label": "风险预警", "use": "保险期内盯风险",
     "categories": _ordered(_BASIC + ["ALERTS", "AI"])},
    {"code": "ALL", "label": "全部可看", "use": "查勘定损",
     "categories": [code for code in _ORDER if code != "CAMERA"]},
)


def normalize_categories(values) -> list[str]:
    """校验种类代码、补上必选的 PROFILE、去重并按固定顺序排列。

    不是列表、或含未知代码时抛 ValueError。"""
    if not isinstance(values, list):
        raise ValueError("categories must be a list")
    for value in values:
        if not isinstance(value, str) or value not in CATEGORY_CODES:
            raise ValueError("unknown category")
    return _ordered([*values, "PROFILE"])
