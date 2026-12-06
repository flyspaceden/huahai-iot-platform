"""承保基地 AI 分析报告用的五张矢量图。

只用 ``reportlab.graphics.shapes`` 手画（不用 ``reportlab.graphics.charts``），
这样缺数据处断线、标准虚线、线尾标注都能精确控制。入参的数值都是快照里的字符串，
``None`` 表示没有数据。画法对照样稿 FIG1（完整率）、FIG2（风玫瑰）、FIG3（气象三联）、
FIG6/FIG7（塘口折线）、FIG4（地块土壤湿度，降雨日灰底）、FIG5（氮磷钾化验值的分级位置）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

from reportlab.graphics.shapes import Circle, Drawing, Line, Polygon, PolyLine, Rect, String, Wedge
from reportlab.lib.colors import HexColor, white
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont

from .soil_nutrients import BOUNDS, CODES, grade

WIDTH = 480
FONT = "STSong-Light"
SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]

if FONT not in pdfmetrics.getRegisteredFontNames():
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))

# 文字一律墨色 / 次要灰，不用线的颜色；网格浅灰、坐标轴稍深的灰
INK = HexColor("#0F1B23")
MUTED = HexColor("#5A6A75")
GRID = HexColor("#E2E7EA")
AXIS = HexColor("#A9B4BB")
BLUE = HexColor(SERIES_COLORS[0])
BAND = HexColor("#cce3fd")
# 降雨日的浅灰底（样稿 FIG4）
RAIN_SHADE = HexColor("#F0F3F5")
# 完整率三档：≥99 深蓝、95–99 浅蓝、<95 橙
LEVEL_HIGH = HexColor("#0f4c97")
LEVEL_MID = HexColor("#8ab9f1")
LEVEL_LOW = HexColor("#f47230")
# 标准线数值；Task 4 的 ai_report_standards 合入后改为引用 RAIN_GRADES / WIND_GRADES
RAIN_HEAVY = 25.0
WIND_LEVEL6 = 10.8

TITLE_SIZE = 9.5
TEXT_SIZE = 8
MAX_LINES = 4
DASH = [3, 2]


# ---------- 小工具 ----------


def _num(value) -> float | None:
    """快照里的数值字符串转浮点；没有或不是数时返回 None。"""
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _width(text: str, size: float = TEXT_SIZE) -> float:
    return pdfmetrics.stringWidth(text, FONT, size)


def _fit(text: str, room: float, size: float = TEXT_SIZE) -> str:
    """文字超过 room 宽度时截断并加省略号，保证不出界。"""
    if _width(text, size) <= room:
        return text
    while text and _width(text + "…", size) > room:
        text = text[:-1]
    return text + "…"


def _text(
    d: Drawing, x: float, y: float, text: str, *, size: float = TEXT_SIZE, color=INK, anchor: str = "start"
):
    # STSong-Light 没有半角间隔号 U+00B7（会显示成方框），换成字体里有的 U+30FB
    text = text.replace("\u00b7", "\u30fb")
    d.add(String(x, y, text, fontName=FONT, fontSize=size, fillColor=color, textAnchor=anchor))


def _note(d: Drawing, x: float, y: float, text: str, *, lo: float = 0, hi: float = WIDTH):
    """标注文字：右边放不下就改成左对齐到点的左侧，避免出界。"""
    if x + _width(text) <= hi:
        _text(d, x, y, text)
    else:
        _text(d, max(x - 12, lo + _width(text)), y, text, anchor="end")


# 各指标纵轴的最小跨度和下限：(最小跨度, 下限)。数据很平时以数据为中心撑开到最小跨度，
# 免得 0.2 ℃ 的起伏占满整个高度、看着像骤降；不会为负的指标不撑到 0 以下
MIN_SPANS = {
    "water_temp": (2.0, None),
    "do": (2.0, 0.0),
    "ph": (1.0, 0.0),
    "air_temp": (5.0, None),
    "soil_humidity": (10.0, 0.0),
}


def _ticks(
    lo: float | None, hi: float | None, count: int = 4, *, min_span: float = 0.0, floor: float | None = None
) -> list[float]:
    """纵轴刻度：步长取 1 / 2 / 2.5 / 5 × 10ⁿ，刻度范围覆盖 [lo, hi]。

    min_span：跨度不足时以数据中点为中心撑开；floor：撑开后不低于这个值（不足的部分移到上边）。
    """
    if lo is None or hi is None:
        lo, hi = 0.0, 1.0
    if hi - lo < min_span:
        mid = (lo + hi) / 2
        lo, hi = mid - min_span / 2, mid + min_span / 2
        if floor is not None and lo < floor:
            lo, hi = floor, hi + (floor - lo)
    if hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    raw = (hi - lo) / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw - 1e-12)
    start = math.floor(lo / step + 1e-9) * step
    end = math.ceil(hi / step - 1e-9) * step
    return [start + i * step for i in range(round((end - start) / step) + 1)]


def _fmt(value: float) -> str:
    return format(round(value, 6), "g")


def _short(day: str) -> str:
    """“2026-11-17” → “11-17”。"""
    return day[5:] if len(day) >= 10 else day


def _tick_indexes(n: int, most: int) -> list[int]:
    """横轴最多 most 个日期标签，首尾都尽量标出。"""
    if n <= 0:
        return []
    if n <= most:
        return list(range(n))
    step = math.ceil((n - 1) / (most - 1))
    out = list(range(0, n, step))
    if out[-1] != n - 1:
        if n - 1 - out[-1] < step / 2:
            out[-1] = n - 1
        else:
            out.append(n - 1)
    return out


def _day_xs(n: int, x0: float, x1: float) -> list[float]:
    """每天占一格，点画在格子中央。"""
    cell = (x1 - x0) / max(n, 1)
    return [x0 + (i + 0.5) * cell for i in range(n)]


def _y_axis(d: Drawing, x0: float, x1: float, bottom: float, top: float, ticks: list[float]):
    """画横向网格和左侧刻度数字，返回数值→纵坐标的换算函数。"""
    lo, hi = ticks[0], ticks[-1]

    def to_y(v: float) -> float:
        return bottom + (v - lo) / (hi - lo) * (top - bottom)

    for i, t in enumerate(ticks):
        y = to_y(t)
        d.add(Line(x0, y, x1, y, strokeColor=AXIS if i == 0 else GRID, strokeWidth=0.6))
        _text(d, x0 - 4, y - 2.8, _fmt(t), color=MUTED, anchor="end")
    return to_y


def _x_axis(d: Drawing, days: Sequence[str], xs: list[float], y: float, most: int = 8):
    for i in _tick_indexes(len(days), most):
        d.add(Line(xs[i], y, xs[i], y - 3, strokeColor=AXIS, strokeWidth=0.6))
        _text(d, xs[i], y - 12, _short(days[i]), color=MUTED, anchor="middle")


def _ref_line(d: Drawing, x0: float, x1: float, y: float, label: str, top: float, *, left: bool = False):
    """标准虚线 + 说明文字（靠近顶边时写在线下方）。

    默认写在右端；``left=True`` 时写在绘图区内左端，避开右侧线尾标注。
    """
    d.add(Line(x0, y, x1, y, strokeColor=MUTED, strokeWidth=0.6, strokeDashArray=DASH))
    ty = y + 3 if y + 12 <= top else y - 9
    if left:
        _text(d, x0 + 3, ty, _fit(label, x1 - x0), color=MUTED)
    else:
        _text(d, x1, ty, _fit(label, x1 - x0), color=MUTED, anchor="end")


def _no_data(d: Drawing, x0: float, x1: float, bottom: float, top: float):
    """整块绘图区没有任何数据时，在中央写“无数据”，不留空白。"""
    _text(d, (x0 + x1) / 2, (bottom + top) / 2 - 3, "无数据", color=MUTED, anchor="middle")


def _segments(xs: list[float], values: list[float | None], to_y) -> list[list[tuple[float, float]]]:
    """按 None 切段：缺数据处断开，绝不跨过空档连线。"""
    runs: list[list[tuple[float, float]]] = []
    run: list[tuple[float, float]] = []
    for x, v in zip(xs, values, strict=False):  # 数值比日期短时多出的日期当缺数据
        if v is None:
            if run:
                runs.append(run)
            run = []
        else:
            run.append((x, to_y(v)))
    if run:
        runs.append(run)
    return runs


def _draw_line(d: Drawing, xs, values, to_y, color, width: float = 1.5):
    for run in _segments(xs, values, to_y):
        if len(run) == 1:
            # 前后都缺的孤立一天画成小圆点
            d.add(Circle(run[0][0], run[0][1], 1.8, fillColor=color, strokeColor=None))
        else:
            d.add(
                PolyLine(
                    [c for p in run for c in p],
                    strokeColor=color,
                    strokeWidth=width,
                    strokeLineJoin=1,
                    strokeLineCap=1,
                )
            )


def _period_point(days: Sequence[str], info) -> tuple[int, str] | None:
    """快照里的 {value, day} 定位到第几天。"""
    if not isinstance(info, dict) or info.get("value") is None or info.get("day") not in days:
        return None
    return list(days).index(info["day"]), str(info["value"])


# ---------- 图 1：数据完整率日历 ----------


def _level(v: float) -> HexColor:
    if v >= 99:
        return LEVEL_HIGH
    if v >= 95:
        return LEVEL_MID
    return LEVEL_LOW


def completeness_chart(days: list[str], rows: list[dict]) -> Drawing:
    """每行一个塘口 / 气象站，每格一天；None 的格子留白，右侧写整期完整率。"""
    n = len(days)
    row_h, row_gap, head, foot = 12, 3, 14, 20
    labels = [str(r.get("label") or "") for r in rows]
    label_room = min(max((_width(s) for s in labels), default=30) + 8, 110)
    right_room = 36
    x0, x1 = label_room, WIDTH - right_room - 4
    height = head + len(rows) * (row_h + row_gap) + foot
    d = Drawing(WIDTH, height)
    cell = (x1 - x0) / max(n, 1)
    gap = 1 if cell >= 3 else 0
    xs = _day_xs(n, x0, x1)
    for i in _tick_indexes(n, 8):
        _text(d, xs[i], height - 9, _short(days[i]), color=MUTED, anchor="middle")
    for r, (row, label) in enumerate(zip(rows, labels, strict=True)):
        y = height - head - (r + 1) * (row_h + row_gap) + row_gap
        _text(d, 0, y + 3, _fit(label, label_room - 6))
        daily = list(row.get("daily") or [])
        for i in range(n):
            v = _num(daily[i]) if i < len(daily) else None
            if v is None:
                continue
            d.add(
                Rect(
                    x0 + i * cell,
                    y,
                    max(cell - gap, 0.3),
                    row_h,
                    rx=1.5 if cell >= 6 else 0,
                    ry=1.5 if cell >= 6 else 0,
                    fillColor=_level(v),
                    strokeColor=None,
                )
            )
        overall = row.get("overall")
        _text(d, WIDTH, y + 3, f"{overall}%" if overall is not None else "无数据", anchor="end")
    # 图例
    x = x0
    legend = ((LEVEL_HIGH, "当日完整率 99% 以上"), (LEVEL_MID, "95%–99%"), (LEVEL_LOW, "低于 95%"))
    for color, label in legend:
        d.add(Rect(x, 4, 8, 8, rx=1.5, ry=1.5, fillColor=color, strokeColor=None))
        _text(d, x + 11, 5, label, color=MUTED)
        x += 11 + _width(label) + 14
    _text(d, WIDTH, 5, "右侧为整期完整率", color=MUTED, anchor="end")
    return d


# ---------- 图 2：风向频率玫瑰 ----------

_COMPASS = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]


def wind_rose_chart(rose: list[str]) -> Drawing:
    """16 个方位从正北起顺时针，扇形半径按该方位出现频率。"""
    height, radius = 200, 72
    d = Drawing(WIDTH, height)
    cx, cy = WIDTH / 2, height / 2
    freqs = [(_num(v) or 0.0) for v in (rose or [])]
    top = max(freqs, default=0.0)
    rings = _ticks(0, top * 100 if top > 0 else 10, 4)
    full = rings[-1] / 100
    for t in rings[1:]:
        d.add(Circle(cx, cy, radius * t / rings[-1], fillColor=None, strokeColor=GRID, strokeWidth=0.6))
    for k in range(8):
        a = math.radians(90 - k * 45)
        ex, ey = cx + radius * math.cos(a), cy + radius * math.sin(a)
        d.add(Line(cx, cy, ex, ey, strokeColor=GRID, strokeWidth=0.6))
    step = 360 / max(len(freqs), 1)
    for i, f in enumerate(freqs):
        if f <= 0:
            continue
        mid = 90 - i * step  # 罗盘方位角 → 数学角（逆时针、从正东起）
        d.add(
            Wedge(
                cx,
                cy,
                radius * min(f / full, 1),
                mid - step / 2,
                mid + step / 2,
                fillColor=BLUE,
                strokeColor=white,
                strokeWidth=0.5,
            )
        )
    # 圈的百分数写在西南与南之间（247.5°），避开扇形最密的北半边和八个方位字
    for t in rings[2::2] or rings[1:]:
        r = radius * t / rings[-1]
        a = math.radians(90 - 247.5)
        _text(d, cx + r * math.cos(a) - 2, cy + r * math.sin(a) - 8, f"{_fmt(t)}%", color=MUTED, anchor="end")
    for k, name in enumerate(_COMPASS):
        a = math.radians(90 - k * 45)
        tx, ty = cx + (radius + 12) * math.cos(a), cy + (radius + 12) * math.sin(a) - 3
        _text(d, tx, ty, name, anchor="middle")
    if not freqs or top <= 0:
        _text(d, cx, 4, "本期没有可用的风向数据", color=MUTED, anchor="middle")
    return d


# ---------- 图 3：气象三联（气温 / 雨量 / 最大风速，各用自己的纵轴） ----------


def weather_chart(weather: dict) -> Drawing:
    days = list(weather.get("days") or [])
    n = len(days)
    height = 330
    x0, x1 = 30, WIDTH - 8
    d = Drawing(WIDTH, height)
    xs = _day_xs(n, x0, x1)
    cell = (x1 - x0) / max(n, 1)

    def series(key: str) -> list[float | None]:
        raw = list(weather.get(key) or [])
        return [_num(raw[i]) if i < len(raw) else None for i in range(n)]

    # (a) 气温：最低–最高带 + 日平均线
    tmax, tmin, tmean = series("tmax"), series("tmin"), series("tmean")
    pool = [v for v in tmax + tmin + tmean if v is not None]
    top_a, bottom_a = height - 22, height - 112
    _text(d, x0, height - 12, "(a) 气温　℃", size=TITLE_SIZE)
    span, floor = MIN_SPANS["air_temp"]
    to_y = _y_axis(
        d,
        x0,
        x1,
        bottom_a,
        top_a,
        _ticks(min(pool, default=None), max(pool, default=None), min_span=span, floor=floor),
    )
    run: list[int] = []
    for i in range(n + 1):
        if i < n and tmax[i] is not None and tmin[i] is not None:
            run.append(i)
            continue
        if len(run) == 1:
            j = run[0]
            d.add(Line(xs[j], to_y(tmin[j]), xs[j], to_y(tmax[j]), strokeColor=BAND, strokeWidth=3))
        elif run:
            pts = [(xs[j], to_y(tmax[j])) for j in run] + [(xs[j], to_y(tmin[j])) for j in reversed(run)]
            d.add(Polygon([c for p in pts for c in p], fillColor=BAND, strokeColor=None))
        run = []
    _draw_line(d, xs, tmean, to_y, BLUE)
    if not pool:
        _no_data(d, x0, x1, bottom_a, top_a)
    for key, word, dy in (("tmax_period", "最高", 4), ("tmin_period", "最低", -10)):
        hit = _period_point(days, weather.get(key))
        v = _num(hit[1]) if hit else None
        if v is not None and pool:
            x, y = xs[hit[0]], to_y(v)
            d.add(Circle(x, y, 2, fillColor=INK, strokeColor=None))
            _note(d, x + 4, y + dy, f"{word} {hit[1]}")
    lx = x1 - 118
    d.add(Rect(lx, height - 13, 10, 7, fillColor=BAND, strokeColor=None))
    _text(d, lx + 13, height - 12, "最低–最高", color=MUTED)
    d.add(Line(lx + 62, height - 9.5, lx + 74, height - 9.5, strokeColor=BLUE, strokeWidth=1.5))
    _text(d, lx + 77, height - 12, "日平均", color=MUTED)

    # (b) 日雨量：柱状；数据不完整的天画空心柱
    rain = list(weather.get("rain") or [])
    mm: list[float | None] = []
    partial: list[bool] = []
    for i in range(n):
        item = rain[i] if i < len(rain) else None
        mm.append(_num(item.get("mm")) if isinstance(item, dict) else None)
        partial.append(bool(item.get("incomplete")) if isinstance(item, dict) else False)
    top_b, bottom_b = height - 140, height - 210
    _text(d, x0, height - 130, "(b) 日雨量　mm", size=TITLE_SIZE)
    rain_top = max([v for v in mm if v is not None] + [RAIN_HEAVY])
    to_y = _y_axis(d, x0, x1, bottom_b, top_b, _ticks(0, rain_top))
    _ref_line(d, x0, x1, to_y(RAIN_HEAVY), f"大雨下限 {_fmt(RAIN_HEAVY)}", top_b)
    bar = max(min(cell * 0.6, 8), 0.6)
    for i, v in enumerate(mm):
        if v is None or v <= 0:
            continue
        h = to_y(v) - bottom_b
        if partial[i]:
            d.add(Rect(xs[i] - bar / 2, bottom_b, bar, h, fillColor=white, strokeColor=BLUE, strokeWidth=0.8))
        else:
            d.add(Rect(xs[i] - bar / 2, bottom_b, bar, h, fillColor=BLUE, strokeColor=None))
    if all(v is None for v in mm):
        _no_data(d, x0, x1, bottom_b, top_b)
    wet = [(v, i) for i, v in enumerate(mm) if v is not None and v > 0]
    if wet:
        v, i = max(wet)
        _note(d, xs[i] + bar / 2 + 3, to_y(v) - 6, f"{_fmt(v)}（{_short(days[i])}）")
    if any(p and v is not None for p, v in zip(partial, mm, strict=True)):
        lx = x1 - _width("当日数据不完整") - 14
        d.add(Rect(lx, height - 131, 8, 8, fillColor=white, strokeColor=BLUE, strokeWidth=0.8))
        _text(d, lx + 12, height - 130, "当日数据不完整", color=MUTED)

    # (c) 日最大风速：折线 + 6 级风下限
    wind = series("wind_max")
    top_c, bottom_c = height - 238, height - 308
    _text(d, x0, height - 228, "(c) 日最大风速　m/s", size=TITLE_SIZE)
    wind_top = max([v for v in wind if v is not None] + [WIND_LEVEL6])
    to_y = _y_axis(d, x0, x1, bottom_c, top_c, _ticks(0, wind_top))
    _ref_line(d, x0, x1, to_y(WIND_LEVEL6), f"6 级风下限 {_fmt(WIND_LEVEL6)}", top_c)
    _draw_line(d, xs, wind, to_y, BLUE)
    if all(v is None for v in wind):
        _no_data(d, x0, x1, bottom_c, top_c)
    hit = _period_point(days, weather.get("wind_max_period"))
    v = _num(hit[1]) if hit else None
    if v is not None:
        x, y = xs[hit[0]], to_y(v)
        d.add(Circle(x, y, 2.5, fillColor=BLUE, strokeColor=white, strokeWidth=1))
        _note(d, x + 5, y + 4, f"{hit[1]}（{_short(days[hit[0]])}）")
    _x_axis(d, days, xs, bottom_c)
    return d


# ---------- 图 4/5：塘口折线（溶解氧日最低、水温日平均等） ----------


def line_charts(
    title: str,
    unit: str,
    days: list[str],
    series: list[tuple[str, list[str | None]]],
    refs: list[tuple[str, str]] = (),
    color_index: dict[str, int] | None = None,
    *,
    y_values: Sequence[str | None] | None = None,
    metric: str | None = None,
    bands: Sequence[bool] | None = None,
) -> list[Drawing]:
    """一张最多 4 条线，超过的另起一张；所有分图共用同一纵轴范围便于对比。

    ``refs`` 每项是 ``(数值, 说明文字)``，画成虚线；数值解析不了直接报错（防止顺序写反时标准线悄悄消失）。
    ``color_index`` 让同一口塘在所有图里颜色不变；同一张图里两条线落到同一个色位时报错，
    由调用方保证同图内色位互不相同。
    ``y_values`` 给出时，纵轴范围按这些数值（再加标准线）计算，供调用方把同一指标拆成几次调用时
    各张小图仍共用同一纵轴；不给时按本次的各条线计算。
    ``metric`` 是 MIN_SPANS 的键，给了就按该指标的最小跨度和下限定纵轴。
    ``bands[i]`` 为真的那一天画浅灰底（地块土壤湿度图的降雨日）；不给就不画。
    """
    values = [[_num(v) for v in vals] for _, vals in series]
    ref_values = []
    for v, label in refs:
        if _num(v) is None:
            raise ValueError(f"标准线数值无法解析：{v!r}（refs 每项应为 (数值, 说明文字)）")
        ref_values.append((_num(v), str(label)))
    if y_values is not None:
        base = [v for v in (_num(x) for x in y_values) if v is not None]
    else:
        base = [v for vs in values for v in vs if v is not None]
    pool = base + [v for v, _ in ref_values if v is not None]
    span, floor = MIN_SPANS[metric] if metric else (0.0, None)
    ticks = _ticks(min(pool, default=None), max(pool, default=None), min_span=span, floor=floor)
    out = []
    for start in range(0, max(len(series), 1), MAX_LINES):
        chunk = []
        for pos, k in enumerate(range(start, min(start + MAX_LINES, len(series)))):
            name, raw = series[k]
            slot = (color_index[name] if color_index and name in color_index else pos) % len(SERIES_COLORS)
            if slot in [c[4] for c in chunk]:
                raise ValueError(f"同一张图里颜色重复：{name} 与另一条线都是第 {slot} 号色")
            chunk.append((str(name), raw, values[k], HexColor(SERIES_COLORS[slot]), slot))
        out.append(_line_chart(title, unit, days, chunk, ref_values, ticks, bands))
    return out


def _shade(
    d: Drawing, days: Sequence[str], bands: Sequence[bool], x0: float, x1: float, bottom: float, top: float
):
    """连续的降雨日并成一块浅灰底，底部写“MM-DD 至 MM-DD 降雨”（放不下就只画灰底，图注里有说明）。"""
    n = len(days)
    cell = (x1 - x0) / max(n, 1)
    i = 0
    while i < n:
        if not (i < len(bands) and bands[i]):
            i += 1
            continue
        j = i
        while j + 1 < n and j + 1 < len(bands) and bands[j + 1]:
            j += 1
        left, width = x0 + i * cell, (j - i + 1) * cell
        d.add(Rect(left, bottom, width, top - bottom, fillColor=RAIN_SHADE, strokeColor=None))
        label = (_short(days[i]) + (f" 至 {_short(days[j])}" if j > i else "")) + " 降雨"
        if _width(label) + 4 <= width:
            _text(d, left + width / 2, bottom + 4, label, color=MUTED, anchor="middle")
        i = j + 1


def _line_chart(title, unit, days, chunk, refs, ticks, bands=None) -> Drawing:
    height = 180
    x0, x1 = 30, WIDTH - 82
    top, bottom = height - 24, 22
    d = Drawing(WIDTH, height)
    if bands:
        _shade(d, days, bands, x0, x1, bottom, top)
    heading = f"{title}　{unit}" if unit else title
    _text(d, x0, height - 12, heading, size=TITLE_SIZE)
    # 标题右侧的图例（墨色文字 + 色线），放不下就省略，线尾仍有名字
    lx = x0 + _width(heading, TITLE_SIZE) + 14
    for name, _, _, color, _ in chunk:
        need = 15 + _width(name) + 10
        if lx + need > WIDTH:
            break
        d.add(Line(lx, height - 9, lx + 12, height - 9, strokeColor=color, strokeWidth=1.5))
        _text(d, lx + 15, height - 12, name)
        lx += need
    to_y = _y_axis(d, x0, x1, bottom, top, ticks)
    for value, label in refs:
        _ref_line(d, x0, x1, to_y(value), label, top, left=True)
    xs = _day_xs(len(days), x0, x1)
    ends = []
    for name, raw, vals, color, _ in chunk:
        _draw_line(d, xs, vals, to_y, color)
        last = next((i for i in range(min(len(vals), len(xs)) - 1, -1, -1) if vals[i] is not None), None)
        if last is not None:
            ends.append([to_y(vals[last]), to_y(vals[last]), f"{name} {raw[last]}"])
        else:
            # 整期没数据的塘口：右侧写“名字 无数据”，排在最下面、不画引线
            ends.append([bottom, None, f"{name} 无数据"])
    if all(e[1] is None for e in ends):
        _no_data(d, x0, x1, bottom, top)
    # 线尾标注：按高度排开，至少相隔 10，不出绘图区
    ends.sort(key=lambda e: -e[0])
    for k, e in enumerate(ends):
        e[0] = min(e[0], top) if k == 0 else min(e[0], ends[k - 1][0] - 10)
    for k in range(len(ends) - 1, -1, -1):
        floor = bottom if k == len(ends) - 1 else ends[k + 1][0] + 10
        ends[k][0] = max(ends[k][0], floor)
    # 引线只画在右侧空白里、用浅灰：从绘图区右边界起，绝不在数据区里补线
    # （塘口提前停报时，最后一个点之后的空档保持空白）
    for ly, py, label in ends:
        if py is not None:
            d.add(Line(x1 + 1, py, x1 + 6, ly, strokeColor=AXIS, strokeWidth=0.6))
        _text(d, x1 + 9, ly - 3, _fit(label, WIDTH - x1 - 9))
    _x_axis(d, days, xs, bottom)
    return d


# ---------- 图 5：氮磷钾化验值在六级分级里的位置 ----------

# 六段从浅到深同一色相（蓝）：左起六级极缺 → 一级丰富
NPK_SHADES = [HexColor(c) for c in ("#EDF4FD", "#D2E4FB", "#AFCEF6", "#82B2EE", "#5592E2", "#2F6FC4")]
NPK_LEGEND = ("极缺", "缺乏", "偏低", "中等", "较丰富", "丰富")
NPK_TITLES = {"N": "碱解氮", "P": "有效磷", "K": "速效钾"}
# 点的半径 3.5 + 段间 1 的空隙：点心离段边至少这么远，整个点落在本段色带里
_NPK_DOT_ROOM = 4.5


def _npk_edges(code: str) -> list[float]:
    """色带七个端点（mg/kg）：0、各级分界值从小到大，最右一段与前一段同宽。"""
    inner = sorted(float(b) for b in BOUNDS[code])
    return [0.0, *inner, inner[-1] + (inner[-1] - inner[-2])]


def _npk_x(code: str, raw, value: float, edges: list[float], x0: float, seg: float) -> float:
    """数值在色带上的横坐标：每段等宽，段按 grade() 给的级别取（界线上的值归较高一级，如 N 150 属二级），
    段内按数值线性；点（半径 3.5）整个落在这一段里，超出右端的画在右端。"""
    try:
        level = grade(code, Decimal(str(raw).strip()))  # 和表格同一个级别（按快照里的十进制写法）
    except (InvalidOperation, ValueError):
        level = grade(code, Decimal(repr(value)))
    k = 6 - level
    low, high = edges[k], edges[k + 1]
    frac = (value - low) / (high - low)
    margin = min(_NPK_DOT_ROOM / seg, 0.5)
    return x0 + seg * (k + min(max(frac, margin), 1 - margin))


def nutrient_chart(rows: list[dict]) -> Drawing:
    """氮、磷、钾各一条横向六级色带，每行一个地块；有化验值的画点，点旁写“地块名 数值”。

    rows：[{"label": "地块A 荔枝一区", "name": "荔枝一区", "N": "85" | None, "P": …, "K": …}]。
    数值照快照写法原样印；点旁写 name（地块真名）。
    超出色带右端的画在右端。没有化验值的地块那一行只留名字，不画点。文字一律墨色 / 次要灰。
    """
    labels = [str(r.get("label") or "") for r in rows]
    row_h, head, ticks, foot = 20, 16, 12, 18
    label_room = min(max((_width(s) for s in labels), default=30) + 8, 96)
    gap = 12
    panel = (WIDTH - label_room - gap * 2) / 3
    seg = panel / 6
    band_h = len(rows) * row_h
    height = head + band_h + ticks + foot
    top = height - head
    bottom = top - band_h
    d = Drawing(WIDTH, height)
    for r, label in enumerate(labels):
        y = top - (r + 0.5) * row_h
        _text(d, 0, y - 3, _fit(label, label_room - 6))
    for p, code in enumerate(CODES):
        x0 = label_room + p * (panel + gap)
        edges = _npk_edges(code)
        _text(d, x0, height - 10, f"{NPK_TITLES[code]}　mg/kg", size=TITLE_SIZE)
        for k, shade in enumerate(NPK_SHADES):
            d.add(Rect(x0 + k * seg, bottom, seg - 1, band_h, fillColor=shade, strokeColor=None))
            if k:
                _text(d, x0 + k * seg - 0.5, bottom - 9, _fmt(edges[k]), size=7, color=MUTED, anchor="middle")
        for r, (row, label) in enumerate(zip(rows, labels, strict=True)):
            value = _num(row.get(code))
            if value is None or value < 0:
                continue
            y = top - (r + 0.5) * row_h
            x = _npk_x(code, row.get(code), value, edges, x0, seg)
            d.add(Line(x0, y, x, y, strokeColor=white, strokeWidth=1))
            d.add(Circle(x, y, 3.5, fillColor=INK, strokeColor=white, strokeWidth=1.5))
            # 点旁写地块真名（与表格一致）；旧调用没给 name 时退回整行标签
            name = str(row.get("name") or label)
            text = f"{name} {row.get(code)}".strip()
            right, room = x0 + panel, _width(text, 7.5)
            # 点旁的字放在白底小签上，深色色段上也看得清；右边放不下就放到点的左侧
            start = x + 6 if x + 6 + room <= right else x - 6 - room
            d.add(Rect(start - 1.5, y - 5, room + 3, 10, rx=1.5, ry=1.5, fillColor=white, strokeColor=None))
            _text(d, start, y - 2.6, text, size=7.5)
    # 图例
    x = label_room
    for shade, name in zip(NPK_SHADES, NPK_LEGEND, strict=True):
        d.add(Rect(x, 3, 8, 8, fillColor=shade, strokeColor=AXIS, strokeWidth=0.3))
        _text(d, x + 11, 4, name, color=MUTED)
        x += 11 + _width(name) + 12
    _text(d, WIDTH, 4, "横轴刻度为各级分界值", color=MUTED, anchor="end")
    return d
