"""承保基地 AI 分析报告：把一份快照（数据约定 B）排成 A4 竖版 PDF。

只排版，不取数、不计算、不调用模型；快照里的数值已是显示用的字符串，原样写出。
保险公司版和公司版用同一份快照，只有“报送单位”和“报告编号”不同。
版式对照样稿 ⑨⑩⑪（设计稿 §6.3–§6.5）；地块部分对照样稿 ④⑤ 和 FIG4（二期 Task 10）；
氮磷钾化验值表和图 5 对照样稿 ⑤ 和 FIG5（土壤氮磷钾三期 Task 8）。
没有地块的报告（快照里没有 soil、units 里没有 FIELD）排出来与只有塘口时完全相同。
"""

from __future__ import annotations

import os
import re
import uuid
from collections import Counter
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    CondPageBreak,
    Image,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .ai_report_charts import completeness_chart, line_charts, nutrient_chart, weather_chart, wind_rose_chart
from .ai_report_llm import restore_names
from .ai_report_periods import TITLES, Period, period_label
from .ai_report_standards import (
    COLD_ALERT_STANDARDS,
    COLD_RULE_CROPS_ORDER,
    CROP_COLD_NAMES,
    DISCLAIMER,
    DO_FLOOR,
    DO_MOST,
    NOTES,
    SOIL_NOTES,
    STANDARDS,
)

TEMPLATE_VERSION = "ai-report-template-v5"
VARIANTS = ("INSURER", "COMPANY")
LOCAL = ZoneInfo("Asia/Shanghai")
FONT = "STSong-Light"
if FONT not in pdfmetrics.getRegisteredFontNames():
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))

MARGIN = 48
WIDTH = A4[0] - 2 * MARGIN
MAX_PHOTOS = 6
PHOTO_PIXELS = 600
NO_DATA = "无数据"
# 某一处一条可列的结论都没有时如实写一句（不用“AI”二字）
NO_SUMMARY = "本期无可列出的结论。"
NO_RISKS = "本期无可列出的风险提示。"
# 候选句本身出错（不是“一条都没有”）：如实说没生成，请读者看实测数据
UNAVAILABLE = "未能生成，请以各节实测数据为准。"
# 每条结论前的标记：模型挑的 / 程序列的（严重项必列、模型没开或失败时的兜底）
SOURCE_TAGS = {"AI": "AI 挑选", "SYSTEM": "系统生成"}
DISEASE_NOTE = "病害风险提示没有国家或行业标准的判定依据。"
# 天气预警不挂单元：第五节“位置”一格（与 ai_report_facts.WHOLE_BASE 一致）
WHOLE_BASE = "全基地"
NO_PLANTING = "本期无种植记录"
# 第七节标题里记录的叫法（有地块时）
RECORDS_TITLE_WITH_FIELDS = "农事记录"
# 第一页“灾害性天气 N 天”卡片的附注（用户 12-08 定，程序给出，不让模型写）：只在本期有基地天气预警时印
HAZARD_TILE_NOTE = (
    "注：灾害性天气天数按每日实测统计，天气预警按近 24 小时滚动雨量等实时窗口判断，两者口径不同。"
)
# 四期：口径说明里的两句按本报告实际内容改写（只有塘口、没有天气 / 土壤预警时与三期逐字相同）
DAY_NOTE_RECORDS = "和养殖记录按 0 点到 24 点"
ALERT_NOTE = "预警按养殖公司在平台设置的线触发，与上述标准线分开。"
POND_ALERT_NOTE = "塘口预警按养殖公司在平台设置的线触发，与上述标准线分开"
# 天气预警标题 → (灾害短名, 依据标准的键)；低温按到线的作物另取
WEATHER_ALERT_BASIS = {
    "暴雨预警": ("暴雨", "RAIN"),
    "大风预警": ("大风", "WIND"),
    "高温预警": ("高温", "HOT"),
}
COLD_ALERT_TYPE = "低温预警"
NO_SOIL_PROFILE = "未填土壤质地，只列实测值"
# 氮磷钾化验值表（三期）
NPK_CODES = ("N", "P", "K")
NPK_NONE = "还没有化验数据"
NPK_STALE = "（已超过一年）"
NPK_NO_DATE = "采样日期未填"
NPK_NO_INSTITUTION = "未填"
NPK_NOT_TESTED = "本次未化验"

# 颜色照样稿：墨色正文、灰色次要字、浅灰底的表头和数字卡片、蓝色 AI 标记
INK = colors.HexColor("#0F1B23")
MUTED = colors.HexColor("#5A6A75")
SUBTLE = colors.HexColor("#3C4A54")
RULE = colors.HexColor("#C9D1D6")
GRID = colors.HexColor("#E2E7EA")
PANEL = colors.HexColor("#F0F3F5")
AI_EDGE = colors.HexColor("#257de0")
AI_INK = colors.HexColor("#0f4a96")
AI_BG = colors.HexColor("#EEF5FE")
CHINESE_NUMBERS = "一二三四五六七八"


def _style(name, size, leading, color=INK, **extra):
    return ParagraphStyle(name, fontName=FONT, fontSize=size, leading=leading, textColor=color, **extra)


BODY = _style("body", 9.5, 15)
SMALL = _style("small", 8, 11.5, MUTED)
CELL = _style("cell", 8.5, 12)
HEAD_CELL = _style("head", 8.5, 12, SUBTLE)
TITLE = _style("title", 19, 26, spaceBefore=4, spaceAfter=6)
SECTION = _style("section", 12.5, 18, spaceBefore=10, spaceAfter=6)
SUBHEAD = _style("subhead", 9.5, 14, spaceBefore=2, spaceAfter=4)
CAPTION = _style("caption", 8.5, 12, MUTED, spaceBefore=2, spaceAfter=8)
TILE_NAME = _style("tile_name", 8.5, 11, MUTED)
TILE_VALUE = _style("tile_value", 15, 20)
TAG = _style("tag", 8, 10, AI_INK, alignment=1)
SYSTEM_TAG = _style("system_tag", 8, 10, SUBTLE, alignment=1)


# ---------- 文字小工具 ----------


def _clean(value) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value))


def _v(value, suffix: str = "") -> str:
    """快照里的一个值：null 写“无数据”，否则原样加单位。"""
    if value is None or value == "":
        return NO_DATA
    return _clean(value) + suffix


def _markup(text: str) -> str:
    # 内置中文字体缺少部分拉丁字形（如间隔号·），这些字符改用 Helvetica 显示，不改字符本身
    out = escape(_clean(text))
    out = re.sub(r"[ -ÿ]+", lambda m: '<font name="Helvetica">' + m.group() + "</font>", out)
    return out.replace("\n", "<br/>")


def _p(text, style=BODY) -> Paragraph:
    return Paragraph(_markup(text), style)


def _md(day) -> str:
    """2026-11-23 → 11-23；null 写“无数据”，解析不了原样返回。"""
    if day is None or day == "":
        return NO_DATA
    try:
        return date.fromisoformat(str(day)).strftime("%m-%d")
    except ValueError:
        return _clean(day)


def _cn_day(day: date) -> str:
    return f"{day.month} 月 {day.day} 日"


# ---------- 版块小工具 ----------


def _table(header: list[str], rows: list[list], widths: list[float]) -> Table:
    data = [[_p(h, HEAD_CELL) for h in header]]
    data += [[c if isinstance(c, Paragraph) else _p(c, CELL) for c in row] for row in rows]
    table = Table(data, colWidths=[WIDTH * w for w in widths], repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), PANEL),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, GRID),
                ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return table


def _tiles(items: list[tuple[str, str, str]], columns: int) -> Table:
    """数字卡片：(名称, 数值和单位, 附注)。"""
    cells = [
        [_p(name, TILE_NAME), _p(value, TILE_VALUE), _p(sub, SMALL)]
        if sub
        else [_p(name, TILE_NAME), _p(value, TILE_VALUE)]
        for name, value, sub in items
    ]
    while len(cells) % columns:
        cells.append("")
    rows = [cells[i : i + columns] for i in range(0, len(cells), columns)]
    gap = 6
    table = Table(rows, colWidths=[WIDTH / columns] * columns, hAlign="LEFT")
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            if cell != "":
                style += [
                    ("BACKGROUND", (c, r), (c, r), PANEL),
                    ("BOX", (c, r), (c, r), gap / 2, colors.white),
                ]
    table.setStyle(TableStyle(style))
    return table


def _ai_block(items: list, units: list) -> Table:
    """小结或风险提示的几条，每条前面一个标记：“AI 挑选”或“系统生成”。"""
    rows = [
        [_p(SOURCE_TAGS[source], TAG if source == "AI" else SYSTEM_TAG), _p(restore_names(text, units))]
        for text, source in items
    ]
    table = Table(rows, colWidths=[46, WIDTH - 46], hAlign="LEFT")
    style = [
        ("BOX", (0, 0), (-1, -1), 0.6, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]
    for r, (_text, source) in enumerate(items):
        if source == "AI":
            style += [("BACKGROUND", (0, r), (0, r), AI_BG), ("BOX", (0, r), (0, r), 0.6, AI_EDGE)]
        else:
            style += [("BACKGROUND", (0, r), (0, r), PANEL), ("BOX", (0, r), (0, r), 0.6, RULE)]
    table.setStyle(TableStyle(style))
    return table


def _ai_unavailable(ai) -> bool:
    """结论没能生成：新快照带 conclusions_error；旧快照 FAILED 且两处都空也按没生成说。"""
    if not isinstance(ai, dict):
        return False
    if ai.get("conclusions_error") is True:
        return True
    return ai.get("state") == "FAILED" and not ai.get("summary") and not ai.get("risks")


def _ai_texts(ai, name: str) -> list[tuple[str, str]]:
    """[(文字, 来源)]；来源按每条的 source 字段，没有该字段的旧快照：READY 算 AI 挑选，其余算系统生成。"""
    if not isinstance(ai, dict):
        return []
    default = "AI" if ai.get("state") == "READY" else "SYSTEM"
    out = []
    for item in ai.get(name) or []:
        text = item.get("text") if isinstance(item, dict) else None
        if isinstance(text, str) and text.strip():
            source = item.get("source", default)
            out.append((text, source if source in SOURCE_TAGS else "SYSTEM"))
    return out


class _Story:
    """按顺序收集版块；节和图都按实际出现的顺序编号（没开的节不留空号，免得看出少了哪一节）。"""

    def __init__(self):
        self.flow: list = []
        self.figure = 0
        self.sections = 0
        # 第六节风险提示实际排到第几节；第八节说明 AI 内容时引用
        self.risk_section: int | None = None

    def add(self, *items):
        self.flow.extend(items)

    def section(self, title: str, part: str | None = None) -> int:
        """part 为“甲”“乙”时排成“四（甲）、……”“四（乙）、……”：乙不另占节号。"""
        if part != "乙":
            self.sections += 1
        self.flow.append(CondPageBreak(110))
        mark = f"（{part}）" if part else ""
        self.flow.append(_p(f"{CHINESE_NUMBERS[self.sections - 1]}{mark}、{title}", SECTION))
        return self.sections

    def figure_of(self, drawings: list, caption: str):
        self.figure += 1
        label = _p(f"图 {self.figure}　{caption}", CAPTION)
        # 每张小图和图题不拆开；多张小图时图题跟在最后一张下面
        for d in drawings[:-1]:
            self.flow.append(KeepTogether([d, Spacer(1, 4)]))
        self.flow.append(KeepTogether([drawings[-1], label]))


# ---------- 颜色：同一口塘在整份报告里颜色不变 ----------


def _slots(units: list[dict]) -> dict[str, int]:
    return {str(u.get("name")): i % 4 for i, u in enumerate(units)}


def _groups(series: list[tuple[str, list]], slots: dict[str, int]) -> list[list[tuple[str, list]]]:
    """把各条线分到若干张小图：每张最多 4 条、同一张里色位不重复。"""
    groups: list[list[tuple[str, list]]] = []
    for item in series:
        slot = slots[item[0]]
        for group in groups:
            if len(group) < 4 and slot not in {slots[n] for n, _ in group}:
                group.append(item)
                break
        else:
            groups.append([item])
    return groups


def _line_figure(story: _Story, title, unit, days, series, slots, refs, caption, metric, bands=None):
    # 同一指标拆成几张小图时，用全部塘口的数值定纵轴，各小图刻度一致便于对比
    pooled = [v for _, values in series for v in values]
    drawings = []
    for group in _groups(series, slots):
        extra = {"bands": bands} if bands else {}
        drawings += line_charts(
            title, unit, days, group, refs=refs, color_index=slots, y_values=pooled, metric=metric, **extra
        )
    if drawings:
        story.figure_of(drawings, caption)


# ---------- 照片 ----------


def _photo_bytes(root: Path | None, asset_id) -> BytesIO | None:
    """读成图片并缩到宽 600 像素以内；读不了（含编号不是文件编号）返回 None。"""
    if root is None:
        return None
    try:
        from PIL import Image as PILImage
        from PIL import ImageOps

        text = str(asset_id)
        if str(uuid.UUID(text)) != text.lower():  # 只认文件编号，防止拼出别的路径
            return None
        with PILImage.open(Path(root) / text) as img:
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGB")
            if img.width > PHOTO_PIXELS:
                img = img.resize((PHOTO_PIXELS, max(1, round(img.height * PHOTO_PIXELS / img.width))))
            out = BytesIO()
            img.save(out, "JPEG", quality=85)
    except Exception:
        return None
    out.seek(0)
    return out


def _photo_cell(data: BytesIO, caption: str, width: float) -> list:
    from PIL import Image as PILImage

    with PILImage.open(data) as img:
        w, h = img.size
    data.seek(0)
    scale = min(width / w, 118 / h)
    return [Image(data, width=w * scale, height=h * scale), _p(caption, SMALL)]


# ---------- 八节 ----------


def _overview(story: _Story, payload: dict, units: list):
    story.section("本期概况")
    period = payload.get("period") or {}
    if period.get("data_from"):
        story.add(
            _p("本期数据自 " + _cn_day(date.fromisoformat(period["data_from"])) + " 起。", SMALL),
            Spacer(1, 4),
        )
    species = Counter(_clean(u.get("species")) for u in units if u.get("species"))
    sub = "　".join(f"{k} {n}" for k, n in species.items())
    fields = sum(1 for u in units if _is_field(u))
    if not fields:
        tiles = [("承保塘口", f"{len(units)} 口", sub)]
    elif fields == len(units):
        tiles = [("承保地块", f"{fields} 块", sub)]
    else:
        tiles = [("承保塘口和地块", f"{len(units) - fields} 口 / {fields} 块", sub)]
    if "completeness" in payload:
        overall = (payload["completeness"] or {}).get("overall")
        tiles.append(("数据完整率", _v(overall, "%"), "设备自动上报"))
    if "alerts" in payload:
        alerts = payload["alerts"]
        if isinstance(alerts, dict):
            tiles.append(
                ("预警", _v(alerts.get("total"), " 次"), "已处理 " + _v(alerts.get("handled"), " 次"))
            )
        else:
            tiles.append(("预警", NO_DATA, ""))
    if "weather" in payload:
        weather = payload["weather"]
        if isinstance(weather, dict):
            hazards = weather.get("hazards") or []
            labels = Counter(h.get("label") for h in hazards if h.get("label"))
            tiles.append(
                (
                    "灾害性天气",
                    f"{len({h.get('day') for h in hazards})} 天",
                    "　".join(f"{k} {n}" for k, n in labels.items()) or "无",
                )
            )
        else:
            tiles.append(("灾害性天气", NO_DATA, "本期无气象站数据"))
    if "weather" in payload and _has_weather_alert(payload):
        story.add(_tiles(tiles, 4), _p(HAZARD_TILE_NOTE, SMALL), Spacer(1, 8))
    else:
        story.add(_tiles(tiles, 4), Spacer(1, 8))
    summary = _ai_texts(payload.get("ai"), "summary")
    if summary:
        story.add(_ai_block(summary, units))
    else:
        story.add(_p("本期结论" + UNAVAILABLE if _ai_unavailable(payload.get("ai")) else NO_SUMMARY))


def _has_weather_alert(payload: dict) -> bool:
    """快照第五节里有没有基地天气预警（挂“全基地”、标题是暴雨 / 大风 / 高温 / 低温预警）。"""
    alerts = payload.get("alerts")
    items = alerts.get("items") if isinstance(alerts, dict) else None
    return any(
        isinstance(a, dict)
        and a.get("unit") == WHOLE_BASE
        and (a.get("type") in WEATHER_ALERT_BASIS or a.get("type") == COLD_ALERT_TYPE)
        for a in items or []
    )


def _is_field(unit) -> bool:
    return isinstance(unit, dict) and unit.get("type") == "FIELD"


def _who(units: list, station: bool) -> str:
    """图 1 图题的主语：各塘口 / 各地块 / 各塘口、各地块，有气象站一行时加“和气象站”。"""
    fields = any(_is_field(u) for u in units)
    ponds = any(not _is_field(u) for u in units) or not fields
    parts = (["各塘口"] if ponds else []) + (["各地块"] if fields else [])
    if station:
        return "、".join(parts) + "和气象站"
    return "和".join(parts)


def _unit_list(story: _Story, payload: dict, units: list):
    fields = any(_is_field(u) for u in units)
    ponds = any(not _is_field(u) for u in units)
    if fields:
        story.section("承保塘口和地块一览" if ponds else "承保地块一览")
    else:
        story.section("承保塘口一览")
    has_rate, has_alerts = "completeness" in payload, "alerts" in payload
    if fields:
        header = ["塘口或地块" if ponds else "地块", "品种或作物" if ponds else "作物", "面积", "监测设备"]
    else:
        header = ["塘口", "品种", "面积", "监测设备"]
    widths = [0.14, 0.12, 0.12, 0.34]
    if has_rate:
        header.append("数据完整率")
        widths.append(0.14)
    if has_alerts:
        header.append("本期预警")
        widths.append(0.14)
    scale = 1 / sum(widths)
    rows = []
    for u in units:
        row = [_v(u.get("name")), _v(u.get("species")), _v(u.get("area")), _v(u.get("devices"))]
        if has_rate:
            row.append(_v(u.get("completeness"), "%"))
        if has_alerts:
            row.append(_v(u.get("alerts"), " 次"))
        rows.append(row)
    story.add(_table(header, rows, [w * scale for w in widths]), Spacer(1, 8))
    completeness = payload.get("completeness")
    rows = list(completeness.get("rows") or []) if isinstance(completeness, dict) else []
    has_weather = "weather" in payload
    if not has_weather:
        # 没开天气时不出现气象站这一行
        rows = [r for r in rows if not (isinstance(r, dict) and r.get("key") == "weather")]
    if rows:
        # 基地没有气象站时没有气象站这一行，图题也不提气象站
        station_row = any(isinstance(r, dict) and r.get("key") == "weather" for r in rows)
        who = _who(units, station_row)
        story.figure_of(
            [completeness_chart(list(completeness.get("days") or []), rows)],
            who + "每日数据完整率。深蓝为完整，浅蓝为略有缺失，橙色为缺失较多，空白为当天没有数据。",
        )


def _weather(story: _Story, weather):
    story.section("本期气象（基地气象站实测）")
    if not isinstance(weather, dict):
        story.add(_p("本期无气象站数据"))
        return

    def peak(key, unit):
        info = weather.get(key) or {}
        day = info.get("day")
        return _v(info.get("value"), " " + unit), (_md(day) if day else "")

    tmax, tmax_day = peak("tmax_period", "℃")
    tmin, tmin_day = peak("tmin_period", "℃")
    wind, wind_day = peak("wind_max_period", "m/s")
    story.add(
        _tiles(
            [
                ("最高气温", tmax, tmax_day),
                ("最低气温", tmin, tmin_day),
                ("平均气温", _v(weather.get("temp_mean"), " ℃"), ""),
                ("平均湿度", _v(weather.get("humidity_mean"), "%"), ""),
                ("总雨量", _v(weather.get("rain_total"), " mm"), ""),
                ("降雨天数", _v(weather.get("rain_days"), " 天"), ""),
                ("瞬时最大风速", wind, wind_day),
            ],
            4,
        ),
        Spacer(1, 4),
    )
    notes = ["按 " + _v(weather.get("valid_days"), " 天") + "有效数据统计。"]
    unassigned = weather.get("rain_unassigned")
    if unassigned not in (None, "0", "0.0"):
        notes.append(f"另有 {_clean(unassigned)} mm 雨量因数据中断无法归到具体日子，只计入总雨量。")
    story.add(_p("".join(notes), SMALL), Spacer(1, 6))
    hazards = weather.get("hazards") or []
    if hazards:
        rows = [
            [_md(h.get("day")), _v(h.get("label")), _v(h.get("text")) + "\n" + _v(h.get("standard"))]
            for h in hazards
        ]
        story.add(_table(["日期", "天气", "实测和依据"], rows, [0.16, 0.16, 0.68]), Spacer(1, 8))
    else:
        story.add(_p("本期没有达到灾害性天气标准的日子。"), Spacer(1, 6))
    rose = weather.get("wind_rose") or []
    if any(v is not None for v in rose):
        story.figure_of([wind_rose_chart(rose)], "本期风向频率（16 方位）。")
    if weather.get("days"):
        story.figure_of(
            [weather_chart(weather)],
            "本期逐日气象：(a) 气温的日最低–最高范围和日平均；(b) 日雨量，虚线为大雨下限；"
            "(c) 日瞬时最大风速，虚线为 6 级风下限。气象按 20 时分日，没有数据的日子留空。",
        )


def _below3(do: dict) -> str:
    minutes = do.get("below3_minutes")
    if minutes is None:
        return NO_DATA
    days = "、".join(_md(d) for d in do.get("below3_days") or [])
    if int(minutes) == 0:
        # 有低于 3 的读数但算不出时长（单条读数、前后断数）：照样写出日期，与 AI 句子对得上
        return days + " 有低于 3 的读数，时长未计" if days else "无"
    hours, rest = divmod(int(minutes), 60)
    span = (f"{hours} 小时 " if hours else "") + f"{rest} 分"
    return (days + " " if days else "") + "共 " + span


def _water(story: _Story, water, units: list, slots: dict[str, int], part: str | None = None):
    story.section("水质监测", part)
    if not isinstance(water, dict):
        story.add(_p(NO_DATA))
        return
    names = {u.get("key"): _clean(u.get("name")) for u in units}
    rows = []
    for item in water.get("units") or []:
        do, temp, ph = item.get("do") or {}, item.get("temp") or {}, item.get("ph") or {}
        ok = (
            f"{do['days_ok']} / {do['days_judged']} 天"
            if do.get("days_ok") is not None and do.get("days_judged") is not None
            else NO_DATA
        )
        ph_text = (
            f"{_clean(ph['min'])}–{_clean(ph['max'])}"
            if ph.get("min") is not None and ph.get("max") is not None
            else NO_DATA
        )
        if ph.get("days_out"):
            ph_text += f"\n超出范围 {ph['days_out']} 天"
        rows.append(
            [
                names.get(item.get("key"), _v(item.get("key"))),
                _v(item.get("valid_days"), " 天"),
                (
                    f"{_clean(do['mean'])} / {_clean(do['min'])}"
                    if do.get("mean") is not None and do.get("min") is not None
                    else NO_DATA
                ),
                ok,
                _below3(do),
                (
                    f"{_clean(temp['min'])}–{_clean(temp['max'])}"
                    if temp.get("min") is not None and temp.get("max") is not None
                    else NO_DATA
                ),
                ph_text,
            ]
        )
    if rows:
        story.add(
            _table(
                [
                    "塘口",
                    "有效天数",
                    "溶解氧 mg/L\n平均 / 最低",
                    "大于 5 mg/L\n满 16 小时的天数",
                    "低于 3 mg/L\n的时长",
                    "水温 ℃\n范围",
                    "pH 范围",
                ],
                rows,
                [0.12, 0.1, 0.15, 0.16, 0.19, 0.13, 0.15],
            ),
            Spacer(1, 4),
        )
    else:
        story.add(_p(NO_DATA))
    story.add(
        _p(
            "对照 GB 11607-89《渔业水质标准》：溶解氧连续 24 小时中 16 小时以上必须大于 5 mg/L，"
            "其余任何时候不得低于 3 mg/L；淡水 pH 6.5–8.5。",
            SMALL,
        ),
        Spacer(1, 8),
    )
    days = list(water.get("days") or [])
    if not days:
        return
    order = [u.get("key") for u in units]
    for name, metric, title, unit, refs, caption in (
        (
            "do_daily_min",
            "do",
            "溶解氧逐日最低值",
            "mg/L",
            [(str(DO_MOST), "5 mg/L"), (str(DO_FLOOR), "3 mg/L")],
            "各塘溶解氧逐日最低值。两条虚线是 GB 11607-89 的 5 mg/L 和 3 mg/L；没有数据的日子曲线断开。",
        ),
        (
            "temp_daily_mean",
            "water_temp",
            "水温逐日平均",
            "℃",
            [],
            "各塘水温逐日平均；没有数据的日子曲线断开。",
        ),
    ):
        data = water.get(name) or {}
        series = [(names[k], list(data.get(k) or [None] * len(days))) for k in order if k in data]
        if series:
            _line_figure(story, title, unit, days, series, slots, refs, caption, metric)


def _opened(payload: dict, category: str) -> bool:
    """授权是否开了这一类（没有 categories 的旧快照按都开了算）。"""
    categories = payload.get("categories")
    return not isinstance(categories, list) or category in categories


def _soil_cell(item, unit: str = "") -> str:
    """平均值一行、范围一行；没有数据写“无数据”。"""
    if not isinstance(item, dict) or item.get("mean") is None:
        return NO_DATA
    text = _clean(item["mean"]) + unit
    if item.get("min") is not None and item.get("max") is not None:
        text += f"\n{_clean(item['min'])}–{_clean(item['max'])}"
    return text


def _drought_cell(item: dict) -> str:
    drought = item.get("drought")
    if not isinstance(drought, dict):
        humidity = item.get("humidity")
        return NO_SOIL_PROFILE if isinstance(humidity, dict) and humidity.get("mean") is not None else NO_DATA
    counts = drought.get("days") or {}
    lines = [f"{_clean(k)} {_clean(v)} 天" for k, v in counts.items() if v]
    head = "\n".join(lines) if lines else "无干旱日"
    basis = "、".join(
        _clean(x)
        for x in (
            drought.get("texture"),
            f"持水量 {drought['capacity']}%" if drought.get("capacity") else None,
        )
        if x
    )
    return head + (f"\n（{basis}）" if basis else "")


def _soil(
    story: _Story,
    soil,
    units: list,
    slots: dict[str, int],
    part: str | None = None,
    *,
    readings: bool = True,
    documents: bool = True,
):
    """土壤监测（地块）。开了读数时出四项均值和范围、pH 档位、干旱天数（参照）
    和土壤湿度逐日平均图（降雨日灰底）；开了“报告和检测资料”时出氮磷钾化验值表和分级图。"""
    story.section("土壤监测", part)
    if not isinstance(soil, dict):
        story.add(_p(NO_DATA))
        return
    names = {u.get("key"): _clean(u.get("name")) for u in units}
    if readings:
        _soil_probes(story, soil, names)
    chart_rows = _nutrients(story, soil, units) if documents else []
    days = list(soil.get("days") or [])
    data = (soil.get("humidity_daily_mean") or {}) if readings else {}
    order = [u.get("key") for u in units if _is_field(u)]
    series = [(names[k], list(data.get(k) or [None] * len(days))) for k in order if k in data and k in names]
    if days and series:
        bands = soil.get("rain_days")
        bands = [bool(b) for b in bands] if isinstance(bands, list) and any(bands) else None
        caption = (
            "各地块土壤湿度逐日平均，线尾写地块名；"
            + ("灰底为降雨日；" if bands else "")
            + "没有数据的日子曲线断开。"
        )
        _line_figure(story, "土壤湿度逐日平均", "%", days, series, slots, [], caption, "soil_humidity", bands)
    # 图 5：至少一个地块有化验值才出
    if any(row[code] is not None for row in chart_rows for code in NPK_CODES):
        story.figure_of(
            [nutrient_chart(chart_rows)],
            "各地块碱解氮、有效磷、速效钾化验值在六级分级中的位置，点旁写地块名和数值；"
            "超出色带右端的画在右端；没有化验值的地块不画点。",
        )


def _soil_probes(story: _Story, soil: dict, names: dict):
    """土壤探头四项、pH 档位、干旱天数表和干旱 / pH 的参照说明。"""
    rows = []
    for item in soil.get("units") or []:
        if not isinstance(item, dict):
            continue
        ph = item.get("ph")
        ph_text = _soil_cell(ph)
        if isinstance(ph, dict) and ph.get("band"):
            ph_text += "\n" + _clean(ph["band"])
        rows.append(
            [
                names.get(item.get("key"), _v(item.get("key"))),
                _v(item.get("valid_days"), " 天"),
                _soil_cell(item.get("temp")),
                _soil_cell(item.get("humidity")),
                _soil_cell(item.get("ec")),
                ph_text,
                _drought_cell(item),
            ]
        )
    if rows:
        story.add(
            _table(
                [
                    "地块",
                    "有效天数",
                    "土壤温度 ℃\n平均 / 范围",
                    "土壤含水率 %\n平均 / 范围",
                    "电导率 mS/cm\n平均 / 范围",
                    "pH\n平均 / 范围 / 档位",
                    "干旱天数\n（参照）",
                ],
                rows,
                [0.13, 0.1, 0.14, 0.14, 0.15, 0.16, 0.18],
            ),
            Spacer(1, 4),
        )
    else:
        story.add(_p(NO_DATA))
    drought_code, drought_name = STANDARDS["DROUGHT"]
    ph_code, _ph_name = STANDARDS["SOIL_PH"]
    story.add(
        _p(
            f"干旱参照 {drought_code}《{drought_name}》：土壤相对湿度（体积含水率 ÷ 田间持水量）"
            "壤土 50%–60% 轻旱、40%–50% 中旱、30%–40% 重旱、低于 30% 特旱，砂土各线低 5、黏土各线高 5，"
            f"按每天的平均湿度判。pH 档位按整期平均值参照 {ph_code} 附录 D，仅作参考。"
            "土壤湿度为体积含水率；电导率、土壤温度只列实测值。",
            SMALL,
        ),
        Spacer(1, 8),
    )


def _nutrient_cell(item) -> str:
    if not isinstance(item, dict) or item.get("value") is None:
        return NPK_NOT_TESTED
    text = _clean(item["value"])
    return text + ("\n" + _clean(item["grade_label"]) if item.get("grade_label") else "")


def _nutrients(story: _Story, soil: dict, units: list) -> list[dict]:
    """氮磷钾化验值表（开了“报告和检测资料”才有）：每个地块一行，没有化验的写“还没有化验数据”。
    返回图 5 用的行。"""
    items = [u for u in soil.get("units") or [] if isinstance(u, dict) and "nutrients" in u]
    if not items:
        return []
    by_key = {u.get("key"): u for u in units}
    rows, spans, chart_rows = [], [], []
    for item in items:
        unit = by_key.get(item.get("key")) or {}
        name = _clean(unit.get("name")) if unit.get("name") is not None else _v(item.get("key"))
        crop = _v(unit.get("species"))
        found = item.get("nutrients")
        values = {}
        if isinstance(found, dict):
            values = {i.get("code"): i for i in found.get("items") or [] if isinstance(i, dict)}
            day = found.get("sampled_on")
            day_text = _clean(day) if day else NPK_NO_DATE
            if found.get("stale"):
                day_text += "\n" + NPK_STALE
            rows.append(
                [
                    name,
                    crop,
                    day_text,
                    _clean(found.get("institution") or NPK_NO_INSTITUTION),
                    *(_nutrient_cell(values.get(code)) for code in NPK_CODES),
                ]
            )
        else:
            spans.append(len(rows) + 1)
            rows.append([name, crop, NPK_NONE, "", "", "", ""])
        label = " ".join(x for x in (_clean(unit.get("alias") or ""), name) if x)
        shown = {code: (values.get(code) or {}).get("value") for code in NPK_CODES}
        chart_rows.append(
            {"label": label, "name": name, **{c: None if v is None else _clean(v) for c, v in shown.items()}}
        )
    table = _table(
        [
            "地块",
            "作物",
            "采样日期",
            "检测机构",
            "碱解氮 mg/kg\n数值 / 分级",
            "有效磷 mg/kg\n数值 / 分级",
            "速效钾 mg/kg\n数值 / 分级",
        ],
        rows,
        [0.13, 0.09, 0.16, 0.16, 0.15, 0.15, 0.16],
    )
    table.setStyle(TableStyle([("SPAN", (2, r), (-1, r)) for r in spans]))
    # 小标题、表和分级依据排在一起，不拆页
    basis = _p(f"分级依据：{STANDARDS['NPK'][1]}。", SMALL)
    story.add(KeepTogether([_p("氮磷钾化验值", SUBHEAD), table, Spacer(1, 4), basis]), Spacer(1, 8))
    return chart_rows


def _alerts(story: _Story, alerts, units: list):
    if not isinstance(alerts, dict):
        story.section("预警与处置记录")
        story.add(_p(NO_DATA))
        return
    story.section(f"预警与处置记录（共 {_v(alerts.get('total'))} 次，已处理 {_v(alerts.get('handled'))} 次）")
    items = alerts.get("items") or []
    if not items:
        story.add(_p("本期没有预警。"))
        return
    # 基地有地块、或有天气预警（写“全基地”）时这一列叫“位置”；只有塘口时与三期相同叫“塘口”
    place = any(_is_field(u) for u in units) or any(
        isinstance(a, dict) and a.get("unit") == WHOLE_BASE for a in items
    )
    rows = [
        [
            _v(a.get("opened_at")),
            _v(a.get("unit")),
            _v(a.get("text")),
            _v(a.get("severity")),
            _clean(a["handled_at"]) if a.get("handled_at") else "未处理",
            "、".join(_clean(m) for m in a.get("measures") or [])
            or ("未记录" if a.get("handled_at") else "—"),
        ]
        for a in items
    ]
    story.add(
        _table(
            ["发生时间", "位置" if place else "塘口", "内容", "级别", "处理时间", "采取的措施"],
            rows,
            [0.17, 0.11, 0.22, 0.08, 0.17, 0.25],
        )
    )


def _risks(story: _Story, payload: dict, units: list):
    story.risk_section = story.section("灾害和病害风险提示")
    review = [_clean(r) for r in payload.get("review") or []]
    story.add(_p("本期实测回顾　" + ("；".join(review) if review else "无") + "。"), Spacer(1, 6))
    risks = _ai_texts(payload.get("ai"), "risks")
    if risks:
        story.add(_ai_block(risks, units), Spacer(1, 6))
    else:
        empty = "本期风险提示" + UNAVAILABLE if _ai_unavailable(payload.get("ai")) else NO_RISKS
        story.add(_p(empty), Spacer(1, 6))
    story.add(_p(DISCLAIMER + DISEASE_NOTE, SMALL))


def _record_label(payload: dict, units: list) -> str | None:
    """第七节里记录的叫法：只有塘口“养殖记录”、只有地块“种植记录”、都有“养殖和种植记录”。"""
    planting = "planting" in payload
    # 有塘口（或旧快照没有地块信息）时才有养殖记录
    breeding = "records" in payload and (any(not _is_field(u) for u in units) or not planting)
    if breeding and planting:
        return "养殖和种植记录"
    if breeding:
        return "养殖记录"
    return "种植记录" if planting else None


def _photos_records(story: _Story, payload: dict, units: list, photo_root):
    has_photos = "photos" in payload
    label = _record_label(payload, units)
    has_records = label in ("养殖记录", "养殖和种植记录")
    # 用户 12-08 定：有地块（有种植记录）时标题统一叫“农事记录”；只有塘口时仍是“养殖记录”，逐字不变
    title_label = RECORDS_TITLE_WITH_FIELDS if label and label != "养殖记录" else label
    title = (f"现场照片与{title_label}" if has_photos and title_label
             else ("现场照片" if has_photos else title_label))
    story.section(title)
    if has_photos:
        photos = payload["photos"] or []
        cells, lines, width = [], [], (WIDTH - 12) / 3
        for photo in photos:
            caption = " ".join(_clean(x) for x in (photo.get("taken_at"), photo.get("unit")) if x)
            if len(cells) >= MAX_PHOTOS:
                break  # 放满 6 张后其余的只计数
            data = _photo_bytes(photo_root, photo.get("asset_id"))
            if data is not None:
                cells.append(_photo_cell(data, caption, width - 8))
            elif len(lines) < MAX_PHOTOS:
                lines.append(caption + "：照片无法读取")
        if cells:
            while len(cells) % 3:
                cells.append("")
            grid = Table(
                [cells[i : i + 3] for i in range(0, len(cells), 3)], colWidths=[width + 4] * 3, hAlign="LEFT"
            )
            grid.setStyle(
                TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)])
            )
            story.add(grid)
        for line in lines:
            story.add(_p(line, SMALL))
        if not photos:
            story.add(_p("本期没有现场照片。"))
        extra = len(photos) - len([c for c in cells if c != ""]) - len(lines)
        if extra > 0:
            story.add(_p(f"另有 {extra} 张照片未放入报告。", SMALL))
        story.add(Spacer(1, 8))
    if has_records:
        _breeding(story, payload["records"], units)
    if "planting" in payload:
        _planting(story, payload["planting"], units)


def _breeding(story: _Story, records, units: list):
    if not isinstance(records, dict):
        story.add(_p("养殖记录：" + NO_DATA))
        return
    names = {u.get("key"): _clean(u.get("name")) for u in units}
    rows = [
        [
            names.get(r.get("key"), _v(r.get("key"))),
            _v(r.get("feed_kg"), " kg"),
            _v(r.get("feed_days"), " 天"),
            _v(r.get("dead_count"), " 尾"),
            _v(r.get("events")),
        ]
        for r in records.get("units") or []
    ]
    if rows:
        story.add(
            _table(
                ["塘口", "投喂量", "投喂天数", "死亡", "放苗、转塘、捕捞"],
                rows,
                [0.16, 0.17, 0.15, 0.15, 0.37],
            )
        )
    else:
        story.add(_p("养殖记录：" + NO_DATA))


def _planting(story: _Story, planting, units: list):
    """种植记录小表（四期）：各类次数一句，明细按时间新的在前，地块写名称（与其他各节一致）。"""
    story.add(Spacer(1, 6))
    if not isinstance(planting, dict):
        story.add(_p("种植记录：" + NO_DATA))
        return
    items = [i for i in planting.get("items") or [] if isinstance(i, dict)]
    counts = planting.get("counts") if isinstance(planting.get("counts"), dict) else {}
    shown = [f"{_clean(k)} {_clean(v)} 次" for k, v in counts.items() if type(v) is int and v > 0]
    if not items and not shown:
        story.add(_p("种植记录：" + NO_PLANTING + "。"))
        return
    story.add(_p("种植记录　" + ("、".join(shown) if shown else NO_DATA) + "。"))
    names = {u.get("key"): _clean(u.get("name")) for u in units if isinstance(u, dict)}
    rows = [
        [
            _md(i.get("day")),
            names.get(i.get("unit"), _v(i.get("unit"))),
            _v(i.get("type")),
            _clean(i["material"]) if i.get("material") else "—",
            _clean(i["note"]) if i.get("note") else "—",
        ]
        for i in items
    ]
    if rows:
        story.add(
            Spacer(1, 4),
            _table(["日期", "地块", "类型", "用了什么、用量", "说明"], rows, [0.12, 0.16, 0.1, 0.22, 0.4]),
        )
    omitted = planting.get("omitted")
    if type(omitted) is int and omitted > 0:
        story.add(_p(f"另有 {omitted} 条较早的种植记录未列出。", SMALL))


_WEATHER_WORDS = ("气象", "雨量", "风速")


def _notes_for(payload: dict) -> list[str]:
    """口径说明：没开天气时去掉只讲气象的句子；第一句只留水质那半句；没有地块（soil）时不印土壤的两句。"""
    probes = "soil" in payload and _opened(payload, "READINGS")
    notes = [n for n in NOTES if probes or n not in SOIL_NOTES]
    if "weather" not in payload:
        out = []
        for note in notes:
            if "；" in note and any(w in note for w in _WEATHER_WORDS):
                note = note.split("；")[-1]
            if not any(w in note for w in _WEATHER_WORDS):
                out.append(note)
        notes = out
    if "alerts" not in payload:
        notes = [n for n in notes if not n.startswith("预警")]
    else:
        alert_note = _alert_note(payload)
        notes = [alert_note if n == ALERT_NOTE else n for n in notes]
    label = _record_label(payload, [u for u in payload.get("units") or [] if isinstance(u, dict)])
    if label and label != "养殖记录":
        joined = "、养殖和种植记录" if label == "养殖和种植记录" else "和种植记录"
        notes = [n.replace(DAY_NOTE_RECORDS, joined + "按 0 点到 24 点") for n in notes]
    return notes


def _alert_note(payload: dict) -> str:
    """口径说明里讲预警线的那句：按本报告第五节实际出现的种类拼（塘口、地块土壤、基地天气），
    依据的标准号取 STANDARDS。没有土壤和天气预警时与三期原文逐字相同。"""
    alerts = payload.get("alerts")
    raw = alerts.get("items") if isinstance(alerts, dict) else None
    items = [a for a in raw or [] if isinstance(a, dict)]
    types = {a.get("type") for a in items}
    weather = [a for a in items if a.get("type") in WEATHER_ALERT_BASIS or a.get("type") == COLD_ALERT_TYPE]
    if "土壤预警" not in types and not weather:
        return ALERT_NOTE
    parts = []
    # 三期及以前的条目没有 type：不是“全基地”的就是塘口预警
    if "水质预警" in types or any(a.get("type") is None and a.get("unit") != WHOLE_BASE for a in items):
        parts.append(POND_ALERT_NOTE)
    if "土壤预警" in types:
        parts.append(
            f"地块土壤预警默认参照 {STANDARDS['DROUGHT'][0]}（干旱）和 "
            f"{STANDARDS['SOIL_PH'][0]}（酸碱度）的线触发，"
            "地块自设了线的以自设线为准"
        )
    if weather:
        basis = []
        for title, (name, key) in WEATHER_ALERT_BASIS.items():
            if title in types:
                basis.append(f"{STANDARDS[key][0]}（{name}）")
        if COLD_ALERT_TYPE in types:
            # 低温按到线的作物取标准；说明里认不出作物时列出全部作物低温标准
            texts = "".join(str(a.get("text") or "") for a in weather if a.get("type") == COLD_ALERT_TYPE)
            crops = [c for c in COLD_RULE_CROPS_ORDER if CROP_COLD_NAMES[c] in texts]
            crops = crops or list(COLD_RULE_CROPS_ORDER)
            codes = "、".join(dict.fromkeys(COLD_ALERT_STANDARDS[c] for c in crops))
            basis.append(f"{codes}（低温）")
        parts.append("基地天气预警参照 " + "、".join(basis) + "的线触发")
    return "；".join(parts) + "。"


def _notes(story: _Story, payload: dict, generated: str):
    story.section("数据说明")
    sources = []
    ponds = [u for u in payload.get("units") or [] if not _is_field(u)]
    if ("completeness" in payload and (ponds or "soil" not in payload)) or "water" in payload:
        sources.append("水质探头")
    if "soil" in payload and _opened(payload, "READINGS"):
        sources.append("土壤探头")
    if isinstance(payload.get("weather"), dict):  # 有气象站数据才列为来源
        sources.append("气象站")
    label = _record_label(payload, payload.get("units") or [])
    platform = [
        n for k, n in (("alerts", "预警"), ("records", label), ("photos", "照片")) if k in payload and n
    ]
    source_text = "、".join(sources) + "自动上报的合格读数" if sources else "平台档案"
    if platform:
        source_text += "；" + "、".join(platform) + "来自平台记录"
    soil_units = (payload.get("soil") or {}).get("units") if isinstance(payload.get("soil"), dict) else None
    if _opened(payload, "DOCUMENTS") and any(
        isinstance(u, dict) and isinstance(u.get("nutrients"), dict) for u in soil_units or []
    ):
        source_text += "；氮磷钾化验值来自平台登记的化验结果"
    source_text += "。报告内容由系统按本期数据快照自动生成，未经人工修改。"
    standards = [
        f"{_clean(s.get('code'))}《{_clean(s.get('name'))}》"
        + (f"（{_clean(s['use'])}）" if s.get("use") else "")
        if s.get("code")
        else _clean(s["name"])  # 没有编号的（氮磷钾分级）只写名称，不加书名号和用途
        for s in payload.get("standards") or []
        if isinstance(s, dict) and (s.get("code") or s.get("name"))
    ]
    missing = [_clean(m) for m in payload.get("missing") or []]
    soil = payload.get("soil") if isinstance(payload.get("soil"), dict) else {}
    undated = soil.get("undated_lab_count")
    if type(undated) is int and undated > 0 and _opened(payload, "DOCUMENTS"):
        missing.append(f"有 {undated} 份化验单未填采样日期，未列入本期")
    ai = payload.get("ai") if isinstance(payload.get("ai"), dict) else {}
    where = "第一节小结" + (
        f"和第{CHINESE_NUMBERS[story.risk_section - 1]}节风险提示" if story.risk_section else ""
    )
    listed = _ai_texts(ai, "summary") + _ai_texts(ai, "risks")
    if any(source == "AI" for _text, source in listed):
        ai_text = where + "的结论由系统按实测数据写出，AI 负责挑选和排序。"
    elif listed:
        ai_text = where + "的结论由系统按实测数据写出，本期未经 AI 挑选。"
    elif _ai_unavailable(ai):
        ai_text = where + "本期" + UNAVAILABLE
    else:
        ai_text = where + ("本期都无可列出的内容。" if story.risk_section else "：" + NO_SUMMARY)
    rows = [
        ["数据来源", source_text],
        ["依据的标准", "；".join(standards) + "。" if standards else "无"],
        ["口径说明", "".join(_notes_for(payload))],
        ["缺数据情况", "；".join(missing) + "。" if missing else "无"],
        ["AI 内容", ai_text + DISCLAIMER],
        ["生成方式", generated],
    ]
    table = Table(
        [[_p(k, HEAD_CELL), _p(v, CELL)] for k, v in rows],
        colWidths=[WIDTH * 0.16, WIDTH * 0.84],
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, GRID),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.add(table)


# ---------- 抬头、页眉页脚 ----------


def _canvas_with_total(draw):
    """先排完全部页，再统一画页眉页脚，才能写“共 M 页”。"""

    class _Canvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_pages = []

        def showPage(self):
            self._saved_pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved_pages)
            for state in self._saved_pages:
                self.__dict__.update(state)
                draw(self, total)
                super().showPage()
            super().save()

    return _Canvas


def render(
    payload: dict,
    path: Path,
    *,
    variant: str,
    party: str,
    report_no: str,
    version: int,
    generated_at: datetime,
    regenerated: bool,
    photo_root: Path | None,
) -> None:
    """排成 PDF 写到 path（新建、0600）；出错时删掉半成品。"""
    if variant not in VARIANTS:
        raise ValueError(f"未知的报告版本：{variant!r}")
    kind = payload["kind"]
    title = TITLES[kind]
    span = payload["period"]
    period = Period(
        kind, int(payload["index"]), date.fromisoformat(span["start"]), date.fromisoformat(span["end"])
    )
    units = [u for u in payload.get("units") or [] if isinstance(u, dict)]
    slots = _slots(units)
    local = generated_at.astimezone(LOCAL)
    stamp = local.strftime("%Y-%m-%d %H:%M")
    again = f"第 {version} 版，{_cn_day(local.date())}重新生成" if regenerated else ""
    generated_line = stamp + "（系统自动生成" + ("；" + again if again else "") + "）"
    generated_note = f"系统自动生成，{stamp}；" + (again if again else f"第 {version} 版") + "。"

    story = _Story()
    story.add(_p(title, TITLE))
    info = Table(
        [
            [_p(k, SMALL), _p(v)]
            for k, v in (
                ("报告期", period_label(period)),
                ("报送单位", party),
                ("养殖基地", _v(payload.get("station_name"))),
                ("生成时间", generated_line),
            )
        ],
        colWidths=[60, WIDTH - 60],
        hAlign="LEFT",
    )
    info.setStyle(
        TableStyle(
            [
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("LINEBELOW", (0, -1), (-1, -1), 0.8, RULE),
            ]
        )
    )
    story.add(info, Spacer(1, 6))

    _overview(story, payload, units)
    _unit_list(story, payload, units)
    if "weather" in payload:
        _weather(story, payload["weather"])
    both = "water" in payload and "soil" in payload
    if "water" in payload:
        _water(story, payload["water"], units, slots, "甲" if both else None)
    if "soil" in payload:
        _soil(
            story,
            payload["soil"],
            units,
            slots,
            "乙" if both else None,
            readings=_opened(payload, "READINGS"),
            documents=_opened(payload, "DOCUMENTS"),
        )
    if "alerts" in payload:
        _alerts(story, payload["alerts"], units)
    if "weather" in payload or "water" in payload or "soil" in payload:
        _risks(story, payload, units)
    if "photos" in payload or "records" in payload or "planting" in payload:
        _photos_records(story, payload, units, photo_root)
    _notes(story, payload, generated_note)

    running = f"{title}　{span['start']} 至 {span['end']}"

    def decorate(c, total):
        c.saveState()
        top = A4[1] - 30
        c.setFont(FONT, 9)
        if c.getPageNumber() == 1:
            c.setFillColor(INK)
            c.drawString(MARGIN, top, "华海AI农业")
            c.setFillColor(MUTED)
            c.drawRightString(A4[0] - MARGIN, top, "报告编号：" + _clean(report_no))
        else:
            c.setFillColor(MUTED)
            c.drawString(MARGIN, top, running)
            c.drawRightString(A4[0] - MARGIN, top, _clean(party))
        c.setStrokeColor(RULE)
        c.setLineWidth(0.6)
        c.line(MARGIN, top - 7, A4[0] - MARGIN, top - 7)
        c.line(MARGIN, 34, A4[0] - MARGIN, 34)
        c.setFillColor(MUTED)
        c.drawRightString(A4[0] - MARGIN, 22, f"第 {c.getPageNumber()} 页 / 共 {total} 页")
        c.restoreState()

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as target:
            doc = SimpleDocTemplate(
                target,
                pagesize=A4,
                leftMargin=MARGIN,
                rightMargin=MARGIN,
                topMargin=52,
                bottomMargin=46,
                pageCompression=1,
                invariant=1,
                title=title,
                author="华海AI农业",
                creator=TEMPLATE_VERSION,
            )
            doc.build(story.flow, canvasmaker=_canvas_with_total(decorate))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
