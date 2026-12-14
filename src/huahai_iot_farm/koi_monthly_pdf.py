"""锦鲤月度养殖报告：把一份月度快照（计划约定 B）排成 A4 竖版 PDF。

只排版，不取数、不计算、不调用模型；快照里的数值是数字，这里才转成文字。
章节顺序照设计稿 docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md 第 7 节；
没内容的章节保留标题并写“本月没有记录”（不写 0）。
保险报告的排版模块只导入、不改动。
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.platypus import (
    CondPageBreak,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .ai_report_charts import line_charts
from .ai_report_pdf import (
    FONT,
    INK,
    MARGIN,
    MUTED,
    PANEL,
    WIDTH,
    _canvas_with_total,
    _p,
    _Story,
    _style,
    _table,
    _tiles,
)
from .koi_disease_risk import NOTE as RISK_NOTE
from .koi_fish import SEXES, STATUS_LABELS
from .koi_indicators import INDICATORS
from .koi_monthly_water import places
from .koi_scores import BAND_LABEL

TEMPLATE_VERSION = "koi-monthly-template-v1"
TITLE = "锦鲤月度养殖报告"
LOCAL = ZoneInfo("Asia/Shanghai")
NO_RECORD = "本月没有记录"
NO_DATA = "无数据"
NO_PROBE = "无探头"
UNRATED = "不评级"
DASH = "—"
RULE = HexColor("#C9D1D6")
MINUS = "\u2212"
# 小标题和表放在一起：表不超过这么多行时整块不拆页；更长的表只保证小标题下面至少排得下表头和几行
LONG_TABLE_ROWS = 20
HEAD_ROOM = 120
SCORE_HEAD_ROOM = 250

LEVELS = (("GREAT", "优秀"), ("OK", "正常"), ("WARN", "注意"), ("DANGER", "危险"))
LEVEL_LABELS = dict(LEVELS)
SOURCE_LABELS = {"PROBE": "探头", "MANUAL": "手工"}
SEVERITY_LABELS = {"WARNING": "预警", "CRITICAL": "严重"}
KIND_LABELS = {
    "CREATED": "新建档",
    "SOLD": "卖出",
    "CULLED": "淘汰",
    "DEAD": "死亡",
    "RESTORED": "改回在养",
    "DELETED": "删档",
}
SEX_LABELS = dict(SEXES)
BAND_ORDER = ("TOP10", "TOP25", "TOP50", "REST")
# 每日曲线只画探头指标里“核心指标”组的（水温、溶解氧、pH、氨氮、亚硝酸盐）
CURVE_GROUP = "core"
# ai_report_charts 的纵轴最小跨度表用的键与锦鲤指标键不全相同
CHART_METRIC = {"temp": "water_temp", "do": "do", "ph": "ph"}

SECTION_TITLES = ("本月概况", "水质", "预警和病害风险", "鱼群变化", "生长", "品相", "照片和参赛", "数据说明")

SUBHEAD = _style("koi_subhead", 10, 15, INK, spaceBefore=6, spaceAfter=4)
NOTE = _style("koi_note", 8.5, 12.5, MUTED, spaceBefore=3, spaceAfter=6)
LINE = _style("koi_line", 9.5, 15, INK, leftIndent=10, bulletIndent=0)
BIG = _style("koi_big", 11, 18, INK, spaceBefore=2, spaceAfter=6)
APPENDIX_TITLE = _style("koi_appendix", 12.5, 18, INK, spaceBefore=4, spaceAfter=6)
APPENDIX_CELL = _style("koi_appendix_cell", 7.5, 10.5, INK)
APPENDIX_HEAD = _style("koi_appendix_head", 7.5, 10.5, MUTED)
TITLE_STYLE = _style("koi_title", 19, 26, INK, spaceBefore=4, spaceAfter=4)
META = _style("koi_meta", 9, 14, MUTED)


# ---------- 数字和文字 ----------


def _n(value, places: int = 2) -> str:
    """数值转文字：没有写“无数据”；最多保留 places 位小数、去掉末尾的 0。"""
    if value is None:
        return NO_DATA
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    text = f"{float(value):.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _len(value) -> str:
    """体长保留 1 位小数。"""
    return NO_DATA if value is None else f"{float(value):.1f}"


def _len_signed(value) -> str:
    """体长变化：固定 1 位小数，长了带“+”（如 +1.0），缩了带“-”，0 写 0.0。"""
    if value is None:
        return NO_DATA
    text = f"{float(value):.1f}"
    if text == "-0.0":
        text = "0.0"
    return "+" + text if text != "0.0" and not text.startswith("-") else text


def _signed(value, places: int = 2) -> str:
    if value is None:
        return NO_DATA
    text = _n(value, places)
    return "+" + text if float(value) > 0 else text


def _t(value) -> str:
    return DASH if value is None or value == "" else str(value)


def _month_label(month: str) -> str:
    year, mon = month.split("-")
    return f"{int(year)} 年 {int(mon)} 月"


def _month_span(month: str) -> tuple[date, date]:
    year, mon = (int(x) for x in month.split("-"))
    start = date(year, mon, 1)
    end = date(year + (mon == 12), mon % 12 + 1, 1)
    return start, end


def _effective(item: dict) -> str:
    """实际日期：补录的在后面加“（补录）”；没有业务日期的写“—”。"""
    text = _t(item.get("effective_on"))
    return text + "（补录）" if item.get("backfilled") else text


def _section(story: _Story, index: int):
    number = story.section(SECTION_TITLES[index])
    assert number == index + 1, "章节编号错位"


def _titled(story: _Story, title: str, *body):
    """小标题连同下面的表（或“本月没有记录”）一起排，小标题不会单独留在页底。"""
    head = _p(title, SUBHEAD)
    rows = sum(len(b._cellvalues) - 1 for b in body if isinstance(b, Table))
    if rows > LONG_TABLE_ROWS:
        # 长表整块不拆会留大片空白：只要求页底剩余空间够放小标题、表头和几行，不够就换页
        story.add(CondPageBreak(HEAD_ROOM), head, *body)
    else:
        story.add(KeepTogether([head, *body]))


def _rows_or_none(story: _Story, title: str, header, rows, widths):
    _titled(story, title, _table(header, rows, widths) if rows else _p(NO_RECORD, NOTE))


# ---------- 一、本月概况 ----------


def _overview(story: _Story, overview: dict):
    _section(story, 0)
    completeness = overview["completeness"]
    tiles = [
        ("鱼池数", _n(overview["ponds"]) + " 口", ""),
        ("在养鱼数", _n(overview["keeping"]) + " 条", "月底状态为在养"),
        ("本月新建档", _n(overview["created"]) + " 条", ""),
        ("本月卖出", _n(overview["sold"]) + " 条", ""),
        ("本月淘汰", _n(overview["culled"]) + " 条", ""),
        ("本月死亡", _n(overview["dead"]) + " 条", ""),
        ("本月预警", _n(overview["alerts"]) + " 次", ""),
        (
            "水质数据完整度",
            NO_PROBE if completeness is None else f"{round(float(completeness) * 100)}%",
            "有读数天数 ÷ 当月天数",
        ),
    ]
    story.add(_tiles(tiles, 4), Spacer(1, 6))
    lines = [str(x) for x in overview.get("lines") or []]
    if not lines:
        story.add(_p(NO_RECORD, NOTE))
    for line in lines:
        story.add(_p("· " + line, LINE))


# ---------- 二、水质 ----------


def _band_cells(item: dict) -> list[str]:
    """四档天数；本月没有数据的写“无数据”（不写 0 0 0 0），不评级的写“不评级”。四档合并成一格时只填第一格。"""
    if not item.get("data_days"):
        return [NO_DATA, "", "", ""]
    band_days = item.get("band_days")
    if band_days is None:
        return [UNRATED, "", "", ""]
    return [_n(band_days.get(code)) for code, _ in LEVELS]


def _indicator_name(item: dict) -> str:
    unit = item.get("unit") or ""
    return f"{item['name']}（{unit}）" if unit else str(item["name"])


def _refs(key: str) -> list[tuple[str, str]]:
    """曲线上的适宜范围：取指标目录“优秀”档的上下界。"""
    indicator = INDICATORS.get(key)
    if indicator is None or not indicator.bands:
        return []
    level, low, high = indicator.bands[0]
    if level != "GREAT":
        return []
    unit = indicator.unit
    out = []
    if low is not None:
        out.append((_n(low), f"适宜下限 {_n(low)}{unit}"))
    if high is not None and high != low:
        out.append((_n(high), f"适宜上限 {_n(high)}{unit}"))
    return out


def _readings_of(item: dict) -> list:
    """一项指标本月的手工读数：手工指标在 readings，探头指标附带的在 manual_readings。"""
    readings = item.get("readings") if item.get("source") == "MANUAL" else item.get("manual_readings")
    return [r for r in readings or [] if isinstance(r, dict)]


def _indicators(pond: dict) -> list[dict]:
    return [i for i in pond.get("indicators") or [] if isinstance(i, dict)]


def _has_water_record(pond: dict) -> bool:
    """这口池本月有没有任何水质记录（探头有数据的天，或至少一条手工读数）。"""
    return any(i.get("data_days") or _readings_of(i) for i in _indicators(pond))


def _pond_title(pond: dict) -> str:
    """池名 + 本月数据天数：有探头的写探头有数据的天数；只有手工读数的写手工测过的天数。"""
    data_days = pond.get("data_days")
    if data_days is not None:
        return f"{pond['name']}（本月有水质数据 {_n(data_days)} 天）"
    manual_days = {r.get("date") for i in _indicators(pond) for r in _readings_of(i) if r.get("date")}
    if manual_days:
        return f"{pond['name']}（本月有手工读数 {len(manual_days)} 天）"
    return str(pond["name"])


def _pond_water(story: _Story, pond: dict, days: list[str]):
    title = _pond_title(pond)
    indicators = _indicators(pond)
    if not indicators:
        _titled(story, title, _p(NO_RECORD, NOTE))
        return
    header = ["指标", "来源", "月平均", "最低", "最高", "有数据天数"] + [label for _, label in LEVELS]
    widths = [0.17, 0.08, 0.10, 0.09, 0.09, 0.11, 0.09, 0.09, 0.09, 0.09]
    rows = []
    merged_rows = []  # 四档合并成一格的行（无数据、不评级）
    for item in indicators:
        digits = places(item.get("key"))
        if not item.get("data_days") or item.get("band_days") is None:
            merged_rows.append(len(rows) + 1)
        rows.append(
            [
                _indicator_name(item),
                SOURCE_LABELS.get(item.get("source"), _t(item.get("source"))),
                _n(item.get("mean"), digits),
                _n(item.get("min"), digits),
                _n(item.get("max"), digits),
                _n(item.get("data_days")),
            ]
            + _band_cells(item)
        )
    table = _table(header, rows, widths)
    if merged_rows:
        table.setStyle(TableStyle([("SPAN", (6, r), (9, r)) for r in merged_rows]))
    _titled(
        story,
        title,
        table,
        _p(
            "优秀 / 正常 / 注意 / 危险四列是按日平均值判档的天数；"
            "“无数据”是本月没有读数，“不评级”的指标只给数值。",
            NOTE,
        ),
    )

    for item in indicators:
        if item.get("source") != "PROBE":
            continue
        indicator = INDICATORS.get(item.get("key"))
        if indicator is None or indicator.group != CURVE_GROUP:
            continue
        daily = list(item.get("daily") or [])
        if not any(v is not None for v in daily):
            continue
        values = [None if v is None else _n(v, places(item["key"])) for v in daily]
        drawings = line_charts(
            f"{pond['name']} {item['name']}",
            item.get("unit") or "",
            days,
            [(str(pond["name"]), values)],
            refs=_refs(item["key"]),
            metric=CHART_METRIC.get(item["key"]),
        )
        story.figure_of(drawings, f"{pond['name']} {item['name']}每日平均（虚线为适宜范围）")

    manual = []
    for item in indicators:
        for reading in _readings_of(item):
            manual.append(
                [
                    _t(reading.get("date")),
                    _indicator_name(item),
                    _n(reading.get("value"), places(item.get("key"))),
                    LEVEL_LABELS.get(reading.get("level"), UNRATED),
                ]
            )
    manual.sort(key=lambda r: r[0])
    _rows_or_none(
        story, f"{pond['name']} 手工读数", ["日期", "指标", "数值", "档位"], manual, [0.22, 0.34, 0.22, 0.22]
    )


def _water(story: _Story, ponds: list, days: list[str]):
    _section(story, 1)
    ponds = [p for p in ponds if isinstance(p, dict)]
    if not ponds:
        story.add(_p(NO_RECORD, NOTE))
    # 本月一点水质记录都没有的池不逐个排空表，合成一句放在最后（概况里的鱼池数照样算它们）
    quiet = [p for p in ponds if not _has_water_record(p)]
    for pond in ponds:
        if _has_water_record(pond):
            _pond_water(story, pond, days)
    if quiet:
        story.add(_p("以下鱼池本月没有水质记录：" + "、".join(str(p["name"]) for p in quiet), SUBHEAD))


# ---------- 三、预警和病害风险 ----------


def _alerts_risks(story: _Story, alerts: dict, risks: list):
    _section(story, 2)
    rows = []
    for row in alerts.get("rows") or []:
        worst = row.get("worst") or {}
        rows.append(
            [
                _t(row.get("pond")),
                _t(row.get("metric")),
                _n(row.get("count")),
                _t(worst.get("at")),
                SEVERITY_LABELS.get(worst.get("level"), _t(worst.get("level"))),
                # 快照里已按指标取舍（氨氮、亚硝酸盐 3 位，其余 2 位），这里最多显示 3 位、去尾零
                _n(worst.get("value"), 3),
            ]
        )
    _rows_or_none(
        story,
        f"预警（本月共 {_n(alerts['total'])} 次）",
        ["池", "指标", "次数", "最严重一次的时间", "级别", "读数"],
        rows,
        [0.17, 0.17, 0.10, 0.26, 0.12, 0.18],
    )
    rows = [[_t(r.get("pond")), _t(r.get("name")), _n(r.get("days"))] for r in risks or []]
    body = _table(["池", "名称", "出现天数"], rows, [0.30, 0.45, 0.25]) if rows else _p(NO_RECORD, NOTE)
    # 小标题、表和下面的口径说明不拆到两页
    _titled(story, "病害风险", body, _p(RISK_NOTE, NOTE))


# ---------- 四、鱼群变化 ----------


def _stock(story: _Story, stock: dict):
    _section(story, 3)
    formula = (
        f"月初在养 {_n(stock['opening'])} + 新建档 {_n(stock['created'])} − 卖出 {_n(stock['sold'])}"
        f" − 淘汰 {_n(stock['culled'])} − 死亡 {_n(stock['dead'])} + 改回在养 {_n(stock['restored'])}"
        f" − 删档 {_n(stock['deleted'])} = 月底在养 {_n(stock['closing'])}"
    )
    # 内置中文字体没有减号 U+2212（显示成方框），减号单独用 Symbol 字体画，字符本身不变
    story.add(Paragraph(escape(formula).replace(MINUS, f'<font name="Symbol">{MINUS}</font>'), BIG))
    rows = [
        [
            KIND_LABELS.get(c.get("kind"), _t(c.get("kind"))),
            _t(c.get("code")),
            _t(c.get("variety")),
            _t(c.get("pond")),
            _t(c.get("recorded_on")),
            _effective(c),
        ]
        for c in stock.get("changes") or []
    ]
    _rows_or_none(
        story,
        "变动明细",
        ["类型", "编号", "品种", "池", "录入日期", "实际日期"],
        rows,
        [0.12, 0.13, 0.13, 0.14, 0.18, 0.30],
    )
    rows = [
        [
            _t(m.get("code")),
            _t(m.get("variety")),
            _t(m.get("from")),
            _t(m.get("to")),
            _t(m.get("recorded_on")),
            _effective(m),
        ]
        for m in stock.get("moves") or []
    ]
    _rows_or_none(
        story,
        "换池",
        ["编号", "品种", "从", "到", "录入日期", "实际日期"],
        rows,
        [0.13, 0.13, 0.14, 0.14, 0.18, 0.28],
    )
    story.add(
        _p("按录入日期算月份；实际日期不在本月的标“（补录）”。新建档、删档、改回在养没有实际日期。", NOTE)
    )


# ---------- 五、生长 ----------


def _fish_rows(items: list, fmt) -> list[list[str]]:
    return [
        [
            _t(f.get("code")),
            _t(f.get("variety")),
            _t(f.get("pond")),
            fmt(f.get("before")),
            fmt(f.get("after")),
            _len_signed(f.get("delta")) if fmt is _len else _signed(f.get("delta")),
        ]
        for f in items or []
    ]


def _growth(story: _Story, growth: dict):
    _section(story, 4)
    line = f"本月 {_n(growth['comparable'])} 条鱼有可比体长"
    if growth.get("mean") is not None:
        line += f"，平均长了 {_len(growth['mean'])} 厘米"
    story.add(_p(line + "。", BIG))
    rows = [
        [_t(v.get("variety")), _n(v.get("count")), _len_signed(v.get("mean"))]
        for v in growth.get("by_variety") or []
    ]
    _rows_or_none(story, "按品种", ["品种", "可比条数", "平均增长（厘米）"], rows, [0.40, 0.25, 0.35])
    header = ["编号", "品种", "池", "月初以前体长（厘米）", "本月体长（厘米）", "增长（厘米）"]
    widths = [0.13, 0.13, 0.16, 0.22, 0.20, 0.16]
    _rows_or_none(story, "长得最快", header, _fish_rows(growth.get("fastest"), _len), widths)
    _rows_or_none(story, "长得最慢", header, _fish_rows(growth.get("slowest"), _len), widths)


# ---------- 六、品相 ----------


def _band_text(code) -> str:
    label = BAND_LABEL.get(code)
    return f"评分档：{label} 档" if label else DASH


def _scores(story: _Story, scores: dict):
    # 章节标题、一句话和评分档表（小标题 + 4 行）大约要 250 点：页底不够就整节换页，免得标题孤零零留在页底
    story.add(CondPageBreak(SCORE_HEAD_ROOM))
    _section(story, 5)
    story.add(_p(f"本月 {_n(scores['scored'])} 条鱼有照片评分。", BIG))
    bands = scores.get("bands") or {}
    rows = []
    if scores["scored"]:
        rows = [[_band_text(code), _n(bands.get(code, 0)) + " 条"] for code in BAND_ORDER]
    _rows_or_none(story, "各评分档条数", ["评分档", "条数"], rows, [0.6, 0.4])
    header = ["编号", "品种", "池", "月初以前评分", "本月评分", "变化"]
    widths = [0.14, 0.14, 0.18, 0.20, 0.18, 0.16]
    _rows_or_none(story, "进步最多", header, _fish_rows(scores.get("improved"), _n), widths)
    _rows_or_none(story, "退步最多", header, _fish_rows(scores.get("declined"), _n), widths)


# ---------- 七、照片和参赛 ----------


def _media(story: _Story, media: dict):
    _section(story, 6)
    story.add(
        _tiles(
            [
                ("本月拍照", _n(media["photos"]) + " 张", ""),
                ("拍过照的鱼", _n(media["fish_with_photos"]) + " 条", ""),
                ("本月视频", _n(media["videos"]) + " 段", ""),
            ],
            3,
        ),
        Spacer(1, 4),
    )
    rows = [
        [
            _t(s.get("code")),
            _t(s.get("show_name")),
            _t(s.get("show_year")),
            _t(s.get("class_name")),
            _t(s.get("placing")),
        ]
        for s in media.get("shows") or []
    ]
    _rows_or_none(
        story,
        "本月登记的参赛记录",
        ["编号", "赛事", "年份", "组别", "名次"],
        rows,
        [0.14, 0.34, 0.12, 0.20, 0.20],
    )


# ---------- 八、数据说明 ----------


def _notes(story: _Story, payload: dict):
    _section(story, 7)
    start, end = _month_span(payload["month"])
    notes = [
        f"时间一律按北京时间；本报告统计 {start.year} 年 {start.month} 月 1 日 0 点至 "
        f"{end.year} 年 {end.month} 月 1 日 0 点。",
        "数据来源：水质来自探头和手工测试，鱼的信息来自鱼档案，品相来自照片评分。",
        f"优秀 / 正常 / 注意 / 危险四档按日平均值判定，划分标准出自锦鲤指标目录，"
        f"指标分档标准版本 {payload['ranges_version']}。",
        "已作废的记录不计入；报告出完后再补录或更正的数据不会改动本报告。",
        "鱼的进出、换池按“记上的日期”算月份，补录的标出实际日期；“新建档”不等于鱼实际进场日期；参赛按登记日期算本月。",
        "评分档是评分模型按参照鱼划的分数线，不是本公司内部排名。",
        "非离子氨、水温日变化、pH 日波动本期不列入月报。",
        "水质曲线取当前在用的那一路探头。",
        "病害风险：" + RISK_NOTE,
    ]
    for note in notes:
        story.add(_p("· " + note, LINE))


# ---------- 附表 ----------


def _appendix(story: _Story, appendix: list):
    story.add(PageBreak(), _p("附表　全部鱼明细", APPENDIX_TITLE))
    story.add(
        _p(
            "月底仍在册（含本月卖出、淘汰、死亡的）的每条鱼，按池、再按编号排列；体长和本月增长单位为厘米。",
            NOTE,
        )
    )
    if not appendix:
        story.add(_p(NO_RECORD, NOTE))
        return
    header = [
        "编号",
        "品种",
        "性别",
        "出生年",
        "池",
        "状态",
        "体长",
        "本月增长",
        "评分",
        "评分档",
        "本月照片",
    ]
    widths = [0.09, 0.10, 0.07, 0.08, 0.11, 0.09, 0.10, 0.09, 0.07, 0.10, 0.10]
    data = [[_p(h, APPENDIX_HEAD) for h in header]]
    for f in appendix:
        cells = [
            _t(f.get("code")),
            _t(f.get("variety")),
            SEX_LABELS.get(f.get("sex"), DASH),
            _t(f.get("birth_year")),
            _t(f.get("pond")),
            STATUS_LABELS.get(f.get("status"), _t(f.get("status"))),
            _len(f.get("length")) if f.get("length") is not None else DASH,
            _len_signed(f.get("growth")) if f.get("growth") is not None else DASH,
            _n(f.get("score")) if f.get("score") is not None else DASH,
            BAND_LABEL.get(f.get("band"), DASH),
            _n(f.get("photos")) if f.get("photos") is not None else DASH,
        ]
        data.append([_p(c, APPENDIX_CELL) for c in cells])
    table = Table(data, colWidths=[WIDTH * w for w in widths], repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), PANEL),
                ("LINEBELOW", (0, 0), (-1, -1), 0.4, PANEL),
                ("BOX", (0, 0), (-1, -1), 0.6, MUTED),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.add(table)
    story.add(_p("评分档是评分模型按参照鱼划的分数线（如“前 25%”），不是本公司内部排名。", NOTE))


# ---------- 入口 ----------


def render(payload: dict, path: Path, *, company_name: str, generated_at: datetime) -> None:
    """排成 PDF 写到 path（新建、0600）；出错时删掉半成品。"""
    month = payload["month"]
    month_label = _month_label(month)
    days = list(payload["days"])
    stamp = generated_at.astimezone(LOCAL).strftime("%Y-%m-%d %H:%M")
    company = str(company_name)

    story = _Story()
    story.add(_p(TITLE, TITLE_STYLE))
    story.add(_p(f"{company}　{month_label}　生成时间 {stamp}（系统自动生成）", META), Spacer(1, 6))
    _overview(story, payload["overview"])
    _water(story, payload["ponds"], days)
    _alerts_risks(story, payload["alerts"], payload["risks"])
    _stock(story, payload["stock"])
    _growth(story, payload["growth"])
    _scores(story, payload["scores"])
    _media(story, payload["media"])
    _notes(story, payload)
    _appendix(story, payload["appendix"])

    running = f"{company}　{TITLE}　{month_label}"

    def decorate(c, total):
        c.saveState()
        top = A4[1] - 30
        c.setFont(FONT, 9)
        c.setFillColor(MUTED)
        c.drawString(MARGIN, top, running)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.8)
        c.line(MARGIN, top - 7, A4[0] - MARGIN, top - 7)
        c.line(MARGIN, 34, A4[0] - MARGIN, 34)
        c.drawRightString(A4[0] - MARGIN, 22, f"生成时间 {stamp}　第 {c.getPageNumber()} 页 / 共 {total} 页")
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
                title=f"{TITLE} {month_label}",
                author=company,
                creator=TEMPLATE_VERSION,
            )
            doc.build(story.flow, canvasmaker=_canvas_with_total(decorate))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
