"""将冻结汇总渲染为报告；不查询事实、不判断合规、不调用模型。"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import CondPageBreak, LongTable, Paragraph, SimpleDocTemplate, TableStyle

from .quality_report_analysis import PRODUCTION_WEIGHT_FIELDS, TRANSFER_WEIGHT_FIELDS, production_weight_text

FONT = "STSong-Light"
GREEN = colors.HexColor("#173b33")
TEAL = colors.HexColor("#187b80")
LINE = colors.HexColor("#d1dfd8")
PAPER = colors.HexColor("#edf6f0")
INK = colors.HexColor("#23332f")
WIDTH = A4[0] - 88
OUTCOMES = {"PASS": "符合", "FAIL": "不符合", "INSUFFICIENT": "资料不足"}


def _alert_handling(item):
    """预警的处理措施与处理人（来自处理记录）；没有该字段的旧版本报告显示“未提供”。"""
    state = item.get("handling")
    if state is None:
        return "未提供"
    if state == "HANDLED":
        labels = item.get("measure_labels")
        if labels is None:  # 旧版本报告只有措施代码
            from .models import measure_labels

            labels = measure_labels(item.get("measures"))
        measures = "、".join(str(m) for m in labels) or "已处理"
        return measures + "\n" + (item.get("handled_by_name") or "")
    return "已认领，未记录措施" if state == "CLAIMED" else "未记录处理"


def _text(value):
    if value is None or isinstance(value, (dict, list, tuple, bool)) or value == "":
        return "未提供"
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))


def _time(value, zone):
    if not value:
        return "未知"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return "时间依据未确认"
        return parsed.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, KeyError):
        return "时间依据未确认"


def _paragraph_markup(value):
    # 内置中文字体缺少部分拉丁单位字形；仅改变字体，不转换任何单位或数值。
    text = escape(_text(value))
    text = re.sub(r"[\u00a0-\u00ff]+",
                  lambda match: '<font name="Helvetica">' + match.group() + '</font>', text)
    # Helvetica 无上标负号；用排版上标的减号保持倒数幂的含义，原资料不变。
    text = text.replace("⁻", '<super><font name="Helvetica">-</font></super>')
    return text.replace("\n", "<br/>")


def _comparison_value(item):
    def value(raw):
        return ("本版未记录" if raw is None else _text(raw)
                + (" " + _text(item["unit"]) if item.get("unit") else "（结果单位未记录）"))
    if item.get("value") is not None:
        return value(item["value"])
    if item.get("minimum") is not None or item.get("maximum") is not None:
        return "最低 " + value(item.get("minimum")) + "；最高 " + value(item.get("maximum"))
    return "本版未记录检测值"


def _comparison_bounds(item):
    sides = [("不低于 " + _text(item["lower"])) if item.get("lower") is not None else "",
             ("不高于 " + _text(item["upper"])) if item.get("upper") is not None else ""]
    parts = [side for side in sides if side]
    if not parts:
        return "本版未记录上下限"
    return "；".join(parts) + (" " + _text(item["standard_unit"])
                              if item.get("standard_unit") else "（条款单位未记录）")


def _period_time(value, zone):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return "时间依据未确认"
        return parsed.astimezone(ZoneInfo(zone)).isoformat(sep=" ")
    except (AttributeError, ValueError, TypeError, KeyError):
        return "时间依据未确认"


def _period_side(side, zone):
    if not isinstance(side, dict):
        return "无对应资料"
    counts = "有效 " + _text(side.get("valid_count")) + " / 全部 " + _text(side.get("sample_count"))
    counts += " / 排除 " + _text(side.get("excluded_count"))
    if side.get("valid_count") == 0:
        return counts + "\n无有效采样，未列数值统计"
    if side.get("statistic_kind") == "RAW_LAST_ONLY":
        return (counts + "\n末次原值：" + _text(side.get("last_value")) + "\n"
                + _period_time(side.get("last_at"), zone))
    return counts + "\n" + "\n".join(label + _text(side.get(key)) for key, label in [
        ("minimum", "最低："), ("maximum", "最高："), ("mean", "均值："), ("range", "振幅："),
    ])


def _period_difference(row):
    labels = {"MATCHED": "同来源及位置可对齐", "UNPAIRED": "来源未对齐", "NO_VALID_SAMPLES": "有效采样不足",
              "RAW_ONLY": "仅并列原值", "STATISTICS_UNKNOWN": "统计口径未明", "VALUES_UNKNOWN": "统计值未明"}
    lines = [labels.get(row.get("state"), "对齐状态未提供")]
    if row.get("state") == "MATCHED" and row.get("unit"):
        lines.extend(label + _text(row["differences"][key]) for key, label in [
            ("minimum", "最低差："), ("maximum", "最高差："), ("mean", "均值差："), ("range", "振幅差："),
        ] if (row.get("differences") or {}).get(key) is not None)
    lines.extend(_text(note.get("message")) for note in row.get("notes") or [])
    return "\n".join(lines)


def _period_quantity(value, unit):
    if value is None:
        return "未知"
    return _text(value) + (" " + _text(unit) if unit else "（数量单位未明）")


def _lab_result_label(item, documents):
    label = _text(item.get("name"))
    if not item.get("sample_id"):
        return label
    sample = next((row for row in documents if str(row.get("document_id")) == str(item.get("document_id"))
                   and row.get("document_version") == item.get("document_version")
                   and row.get("sample_id") == item["sample_id"]), None)
    return label + "\n样本：" + (_text(sample.get("sample_number")) if sample else "关联待核对")


def render_report(payload: dict, path: Path) -> None:
    """只写全新私有文件；失败清理本次半成品，绝不覆盖旧正式版。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("summary"), dict):
        raise ValueError("报告汇总资料未完整提供")
    if any(not isinstance(payload.get(key), str) or not payload[key].strip() for key in [
        "title", "report_id", "date_from", "date_to", "time_zone", "sources_sha256",
    ]) or type(payload.get("version")) is not int or payload["version"] < 1:
        raise ValueError("报告身份、范围或版本未完整提供")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", payload["sources_sha256"]):
        raise ValueError("报告源清单校验值不正确")
    if payload.get("status") != "FORMAL":
        raise ValueError("仅可渲染明确的正式报告版本")
    summary = payload["summary"]
    concise_layout = payload.get("template_version") in {
        "quality-report-template-v8", "quality-report-template-v10"
    }
    if any(key in source and type(source[key]) is not bool
           for source in [payload, summary] for key in ["test_only"]):
        raise ValueError("报告测试资料标记不正确")
    test_only = payload.get("test_only") is True or summary.get("test_only") is True
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(FONT))
    body = ParagraphStyle("报告正文", fontName=FONT, fontSize=10, leading=16,
                          textColor=INK, wordWrap="CJK", spaceAfter=5)
    small = ParagraphStyle("报告索引", parent=body, fontSize=8.5, leading=13)
    title = ParagraphStyle("报告名称", parent=body, fontSize=22, leading=30,
                           textColor=GREEN, spaceAfter=14)
    section = ParagraphStyle("报告分区", parent=body, fontSize=13, leading=20,
                             textColor=TEAL, spaceBefore=15, spaceAfter=8, keepWithNext=False)

    def p(value, style=body):
        return Paragraph(_paragraph_markup(value), style)

    def table(headers, rows, widths):
        data = [[p(cell, small) for cell in headers]]
        data.extend([[p(cell, small) for cell in row] for row in rows])
        result = LongTable(data, colWidths=widths, repeatRows=1, splitByRow=1,
                           splitInRow=1, hAlign="LEFT")
        style = TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PAPER),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, TEAL),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ])
        result.setStyle(style)
        for index, row in enumerate(rows, 1):
            if any(cell == "不符合" for cell in row):
                result.setStyle(TableStyle([("BACKGROUND", (0, index), (-1, index),
                                            colors.HexColor("#fae8e2"))]))
            elif any(cell == "资料不足" for cell in row):
                result.setStyle(TableStyle([("BACKGROUND", (0, index), (-1, index),
                                            colors.HexColor("#fff6e4"))]))
        if (len(story) >= 2 and isinstance(story[-2], CondPageBreak)
                and isinstance(story[-1], Paragraph) and story[-1].style is section):
            # 只为标题及表头、首条数据预留空间；长表仍可跨页，超长首行仍可拆分。
            first_rows = LongTable(data[:2], colWidths=widths)
            first_rows.setStyle(style)
            first_height = first_rows.wrap(WIDTH, A4[1])[1]
            heading_height = story[-1].wrap(WIDTH, A4[1])[1] + section.spaceBefore + section.spaceAfter
            frame_height = A4[1] - 53 - 43 - 12  # 与正文上下边距及 Frame 默认内边距一致。
            story[-2] = CondPageBreak(max(story[-2].height, min(
                frame_height, heading_height + first_height,
            )))
        return result

    def heading(text, minimum=76):
        story.extend([CondPageBreak(minimum), p(text, section)])

    from .quality_report_labels import count_label, production_action

    labels = summary.get("business_labels") or {}
    unit_word = labels.get("unit", "塘口")
    destination = "塘" if unit_word == "塘口" else unit_word
    scope = payload.get("scope") or {}
    monitoring = summary.get("monitoring") or {}
    production = summary.get("production") or {}
    lab = summary.get("lab") or {}
    photos = summary.get("photos") or {}
    alerts = summary.get("alerts") or {}
    narrative = payload.get("narrative") or {}
    evidence = payload.get("evidence") or []
    zone = payload["time_zone"]
    zone_name = {"Asia/Shanghai": "北京时间", "Asia/Hong_Kong": "香港时间",
                 "Asia/Taipei": "台北时间", "America/New_York": "纽约时间",
                 "America/Los_Angeles": "洛杉矶时间", "Europe/London": "伦敦时间",
                 "Australia/Sydney": "悉尼时间", "UTC": "协调世界时",
                 "Etc/UTC": "协调世界时"}.get(zone, "基地当地时间")
    story = []
    if test_only:
        story.append(p("合成测试资料", ParagraphStyle(
            "测试标记", parent=body, textColor=colors.HexColor("#8d5417"), fontSize=14,
            leading=22, backColor=colors.HexColor("#fff2d7"), borderPadding=8, spaceAfter=18)))
    story.append(p(payload["title"], title))
    story.append(p("系统正式版 / 第 " + str(payload["version"]) + " 版"))
    story.append(table(["公司 / 基地", unit_word + " / 批次", "报告区间"], [[
        _text(scope.get("organization_name")) + " / " + _text(scope.get("base_name")),
        "、".join(scope.get("unit_names") or []) or unit_word + "名称未提供",
        payload["date_from"] + " 至 " + payload["date_to"] + "\n" + zone_name,
    ]], [WIDTH * .34, WIDTH * .33, WIDTH * .33]))
    if scope.get("batch_code"):
        story.append(p("原批次：" + _text(scope["batch_code"])))
        batch_state = ("结束依据冲突" if scope.get("batch_lifecycle_issue_state") == "CLOSURE_CONFLICT"
                       else {"PLANNED": "尚未开始", "ACTIVE": "养殖中", "COMPLETED": "已结束",
                             "CANCELLED": "已作废"}.get(scope.get("batch_status"), "未提供"))
        story.append(p("本版批次状态：" + batch_state))
        if scope.get("period_correction_only") is True:
            story.append(p("仍在养殖，本版仅更正原统计范围，完整批次报告待再次结批。"))
    story.append(p("记录统计至：" + _time(payload.get("time_to"), zone) + " / " + zone_name))
    story.append(p("资料截止：" + _time(payload.get("data_cutoff_at"), zone)))
    story.append(table(["有效采样", "检测资料", "已记录预警", "区间照片"], [[
        _text(monitoring.get("valid_samples")), _text(lab.get("documents_count")),
        _text(alerts.get("count")), _text(photos.get("count")),
    ]], [WIDTH / 4] * 4))

    heading("主要发现")
    method_codes = {"COMPARISON_NOT_IMPLEMENTED", "MIXED_BATCH_NOT_APPORTIONED",
                    "SYNTHETIC_DATA", "WEATHER_OBSERVED_NOT_AGGREGATED"}
    issues = [item for item in summary.get("issues") or []
              if item.get("code") not in method_codes]
    if monitoring.get("valid_samples") == 0:
        subject = labels.get("monitoring_subject", "水质状况")
        story.append(p("本报告未汇集有效采样，暂不能判断" + subject
                       + ("状况" if subject == "水质" else "") + "。"))
    failed_samples = lab.get("failed_sample_results")
    if failed_samples is None:
        failed_samples = sum((item.get("sample_outcome") or item.get("outcome")) == "FAIL"
                             for item in lab.get("results") or [])
    if failed_samples:
        story.append(p("检测样本中有 " + str(failed_samples) + " 项不符合适用条款。"))
    story.append(p("不符项为 0 不代表" + labels.get("whole_unit", "全塘") + "或整批合格。", small))
    if issues:
        for item in issues:
            story.append(p(item.get("message")))
    else:
        story.append(p("本版本未列出资料问题。"))

    comparison = summary.get("comparison")
    if isinstance(comparison, dict) and comparison:
        heading("两期比较")
        story.append(p({"READY": "已有可对齐资料", "PARTIAL": "部分资料可对齐",
                        "INSUFFICIENT": "资料不足，未形成可证差值"}.get(
                            comparison.get("state"), "比较状态未提供")))
        windows = comparison.get("windows") or {}
        current_window, reference_window = windows.get("current") or {}, windows.get("reference") or {}
        story.append(table(["本期实际区间", "对照期实际区间"], [[
            _period_time(current_window.get("time_from"), current_window.get("time_zone")) + "\n至\n"
            + _period_time(current_window.get("time_to"), current_window.get("time_zone")),
            _period_time(reference_window.get("time_from"), reference_window.get("time_zone")) + "\n至\n"
            + _period_time(reference_window.get("time_to"), reference_window.get("time_zone")),
        ]], [WIDTH * .5, WIDTH * .5]))
        story.append(p("两期结束时刻均不含在统计区间内；共同资料截止："
                       + _period_time(comparison.get("data_cutoff_at"), current_window.get("time_zone")),
                       small))
        for key, label in [("water", "水质采样对比"), ("environment", "基地环境对比")]:
            heading(label)
            compared_rows = comparison.get(key) or []
            if not compared_rows:
                story.append(p("未提供可对照的采样资料。"))
            else:
                story.append(table(["指标 / 单位", "本期", "对照期", "差值（本期－对照期）"], [[
                    _text(row.get("label")) + "\n"
                    + (_text(row["unit"]) if row.get("unit") else "单位未记录"),
                    _period_side(row.get("current"), current_window.get("time_zone")),
                    _period_side(row.get("reference"), reference_window.get("time_zone")),
                    _period_difference(row),
                ] for row in compared_rows], [WIDTH * .2, WIDTH * .25, WIDTH * .25, WIDTH * .3]))
        heading("生产记录对比")
        compared_production = comparison.get("production") or []
        if compared_production:
            story.append(table(["已记项目", "本期", "对照期", "差值（本期－对照期）"], [[
                row.get("label"), _period_quantity(row.get("current"), row.get("current_unit")),
                _period_quantity(row.get("reference"), row.get("reference_unit")),
                (_period_quantity(row.get("difference"), row.get("unit"))
                 if row.get("state") == "RECORDED_ONLY" and row.get("unit") else "未计算")
                + ("" if concise_layout else "\n" + "\n".join(
                    _text(note.get("message")) for note in row.get("notes") or [])),
            ] for row in compared_production], [WIDTH * .25] * 4))
            if concise_layout:
                for note in dict.fromkeys(_text(note.get("message"))
                                          for row in compared_production for note in row.get("notes") or []):
                    story.append(p(note, small))
        else:
            story.append(p("未提供可对照的生产记录。"))
        heading("预警记录对比")
        compared_alerts = comparison.get("alerts") or {}
        a_alerts, b_alerts = compared_alerts.get("current") or {}, compared_alerts.get("reference") or {}
        story.append(table(["已记录预警", "本期", "对照期", "差值（本期－对照期）"], [[
            label, a_alerts.get(key), b_alerts.get(key),
            compared_alerts.get(delta) if delta else "未计算",
        ] for key, label, delta in [("involved", "区间涉及", "involved_difference"),
                                    ("newly_triggered", "区间新触发", "newly_triggered_difference"),
                                    ("continuing", "区间前已开始", None), ("forecast", "预报预警", None)]],
            [WIDTH * .28, WIDTH * .2, WIDTH * .2, WIDTH * .32]))
        story.append(p("两期共同涉及事件：" + _text(compared_alerts.get("shared_event_count")), small))
        for note in [*(compared_alerts.get("notes") or []), *(comparison.get("limitations") or [])]:
            story.append(p(note.get("message"), small))

    heading("程序分析")
    if production.get("statistics_scope") == "POND_CONTEXT_NOT_BATCH_ALLOCATION":
        story.append(p("以下为来源所经" + unit_word + "的共同养殖资料，未分摊到本批次。"))
    rows = [[count_label(label, labels) if key.endswith("_count") else label,
             ("未知" if key.endswith("_count")
                     and key.replace("_count", "_weight_kg") in production
                     and production.get(key) is None else _text(production.get(key)))] for key, label in [
        ("records", "已记生产作业（笔）"), ("feeding_kg", "已记投喂（公斤）"),
        ("stock_count", "已记" + labels.get("stock", "放养") + "数量"), ("mortality_count", "已记死亡数量"),
        ("harvest_count", labels.get("harvest", "捕捞") + "登记数量"), ("transfer_in_count", "已记转入数量"),
        ("transfer_out_count", "已记转出数量"),
    ]]
    rows.append([count_label("已记" + labels.get("supplement", "补苗") + "数量", labels),
                 _text(production.get("supplement_count"))
                 if "supplement_count" in production else "本版未统计"])
    rows.extend([["已记" + production_action(field, label, labels) + "重量（公斤）",
                  production_weight_text(production, field, missing)]
                 for field, missing, label in PRODUCTION_WEIGHT_FIELDS])
    for field, missing_field, direction in TRANSFER_WEIGHT_FIELDS:
        if field in production:
            weight = production[field]
            missing = production.get(missing_field, 0)
            value = "未记录" if weight is None else _text(weight)
            if missing:
                value += f"（{missing} 条未记录重量）"
            rows.append(["已记" + direction + "重量（公斤）", value])
    rows.extend([
        ["含估算记录（笔）", _text(production.get("estimated_records"))],
        ["尚未复核记录（笔）", _text(production.get("unreviewed_records"))],
    ])
    story.append(table(["生产与投入", "系统记录合计"], rows, [WIDTH * .55, WIDTH * .45]))
    inventory = summary.get("inventory")
    if inventory:
        story.append(CondPageBreak(120))
        story.append(p(inventory.get("basis")))
        story.append(table(["饲料去向", "公斤"], [
            [label, ("本报告未汇集" if key == "current_unused_kg" else "未知")
             if inventory.get(key) is None else inventory[key]] for key, label in [
            ("company_direct_issue_kg", "公司仓直接领到" + destination),
            ("base_direct_issue_kg", "基地仓直接领到" + destination),
            ("allocated_kg", "管理组分到" + destination), ("returned_kg", "退料"),
            ("current_unused_kg", "期末未用量"),
        ]], [WIDTH * .55, WIDTH * .45]))
    monitoring_prefix = labels["monitoring"] + " / " if labels and unit_word != "塘口" else ""
    story.append(p(monitoring_prefix + "采样总数：" + _text(monitoring.get("sample_count"))
                   + "；排除采样：" + _text(monitoring.get("excluded_samples"))))
    if monitoring.get("automatically_checked_samples"):
        story.append(p("其中自动检查通过的采样 " + str(monitoring["automatically_checked_samples"])
                       + " 条。此部分具有设备身份、报文和范围检查依据，未据此认定人工校准合格。"))
    channels = monitoring.get("channels") or []
    if not channels:
        story.append(p("本区间没有可确认归属的监测指标。"))
    for channel in channels:
        position = ("位置版本未确认" if channel.get("position_version") is None
                    else "位置第 " + str(channel["position_version"]) + " 版")
        heading(_text(channel.get("label")) + " / " + position)
        story.append(table(["单位", "有效样本", "已采样最低", "已采样最高", "样本均值"], [[
            channel.get("unit"), channel.get("valid_count"), channel.get("minimum"),
            channel.get("maximum"), channel.get("mean"),
        ]], [WIDTH * .15, WIDTH * .17, WIDTH * .23, WIDTH * .23, WIDTH * .22]))
        coverage = (str(channel["coverage_seconds"]) + " 秒"
                    if channel.get("coverage_state") == "KNOWN"
                    and channel.get("coverage_seconds") is not None else "未能确认")
        story.append(p("连续采样记录跨度：" + coverage + "；最长采样间隔："
                       + (str(channel["max_gap_seconds"]) + " 秒"
                          if channel.get("max_gap_seconds") is not None else "未能确认")))
        if channel.get("coverage_basis"):
            story.append(p(channel["coverage_basis"], small))
        daily = []
        for day in channel.get("daily") or []:
            daily.append([day.get("date"), day.get("sample_count"), day.get("minimum"),
                          day.get("maximum"), day.get("mean")])
            for period in day.get("periods") or []:
                daily.append([_text(day.get("date")) + " / " + _text(period.get("name")),
                              period.get("sample_count"), period.get("minimum"),
                              period.get("maximum"), period.get("mean")])
        if daily:
            story.append(table(["日期 / 时段", "采样数", "最低值", "最高值", "样本均值"],
                               daily, [WIDTH * .32, WIDTH * .15, WIDTH * .18,
                                       WIDTH * .18, WIDTH * .17]))
        story.append(p("测点：" + _text(channel.get("point_id")) + "；通道："
                       + _text(channel.get("channel_id")), small))

    heading("预警记录")
    alert_items = alerts.get("items") or []
    if alert_items:
        alert_rows = []
        for item in alert_items:
            duration = (str(item["duration_seconds"]) + " 秒"
                        if item.get("duration_state") == "RECORDED_INTERVAL"
                        and item.get("duration_seconds") is not None
                        else "尚无恢复记录" if item.get("duration_state") == "OPEN"
                        else "持续依据未确认")
            alert_rows.append([
                _text(item.get("base_name")) + " / " + _text(item.get("unit_name")),
                _text(item.get("title"))
                + ("\n" + str(item["threshold_text"]) if item.get("threshold_text") else "")
                + ("\n峰值 " + str(item["peak_value"]) + (item.get("metric_unit") or "")
                   if item.get("peak_value") is not None else ""),
                {"CRITICAL": "紧急", "WARNING": "预警"}.get(item.get("severity"), "等级未提供"),
                _time(item.get("triggered_at"), zone),
                _time(item["recovered_at"], zone) if item.get("recovered_at") else "未记录恢复",
                duration,
                _alert_handling(item),
            ])
        story.append(table(["基地 / " + unit_word, "预警", "等级", "触发", "恢复", "记录区间", "处理"],
                           alert_rows, [WIDTH * .15, WIDTH * .22, WIDTH * .07,
                                        WIDTH * .14, WIDTH * .14, WIDTH * .12, WIDTH * .16]))
        story.append(p("记录区间不代表实测连续超限时长。", small))
    else:
        story.append(p("本范围没有已记录的预警。" if alerts.get("count") == 0
                       else "本版本未提供预警条目。"))

    weather = summary.get("weather")
    if weather:
        heading("天气背景", minimum=170)
        story.append(p(weather.get("basis")))
        story.append(table(["已保存预报批数", "预报时点数", "预报最低气温", "预报最高气温"], [[
            weather.get("forecast_batches"), weather.get("forecast_points"),
            "未知" if weather.get("temperature_min_c") is None
            else str(weather["temperature_min_c"]) + " ℃",
            "未知" if weather.get("temperature_max_c") is None
            else str(weather["temperature_max_c"]) + " ℃",
        ]], [WIDTH / 4] * 4))
        if weather.get("state") == "NO_SAVED_FORECAST":
            story.append(p("没有已保存的历史预报。"))
        observed = weather.get("observed")
        if observed is None:
            story.append(p("本版未收录基地环境实测。" + ("气象站实测尚未合并到本报告。"
                           if weather.get("observed_state") == "NOT_AGGREGATED" else "")))
        else:
            heading("基地环境实测")
            story.append(p(observed.get("basis")))
            states = {"AVAILABLE": "有有效环境采样",
                      "NO_VALID_OBSERVATIONS": "没有有效环境采样",
                      "NO_PROVABLE_OBSERVATIONS": "没有可证明归属的环境采样",
                      "NO_CONFIGURED_SOURCE": "本版范围未配置环境来源"}
            for station in observed.get("stations") or []:
                heading(_text(station.get("station_name")))
                story.append(p(states.get(station.get("state"), "本版状态未提供")))
                story.append(table(["已记录环境采样", "有效环境采样", "排除采样"], [[
                    station.get("sample_count"), station.get("valid_samples"),
                    station.get("excluded_samples"),
                ]], [WIDTH / 3] * 3))
                story.append(p(station.get("source_coverage_note")))
                if station.get("source_coverage_state") == "PARTIAL":
                    story.append(p("部分期间没有来源配置。"))
                if station.get("daily_state") == "TIME_ZONE_UNKNOWN":
                    story.append(p("当地时区未知，本版未分日统计。"))
                for channel in station.get("channels") or []:
                    heading(channel.get("label"))
                    story.append(p(channel.get("statistic_note")))
                    story.append(p("来源版本：" + _text(channel.get("source_version")) +
                                   " / 设备配置版本：" + _text(channel.get("config_revision")), small))
                    unit = channel.get("unit")

                    def observed_value(value, unit=unit):
                        if value is None:
                            return "未知"
                        return str(value) + (" " + str(unit) if unit else "（单位未记录）")

                    sample = channel.get("statistic_kind") == "SAMPLE_VALUES"
                    headers = ["记录范围", "采样 / 有效 / 排除"]
                    if sample:
                        headers.extend(["最低值", "最高值", "样本均值", "样本极差"])
                    headers.append("末次有效值")
                    rows = []
                    periods = [("报告区间", channel)]
                    for day in channel.get("daily") or []:
                        periods.append((_text(day.get("date")), day))
                        periods.extend((str(day.get("date")) + " / " + str(hour.get("name")), hour)
                                       for hour in day.get("hours") or [])
                    for label, values in periods:
                        row = [label, " / ".join(_text(values.get(key)) for key in
                                                ("sample_count", "valid_count", "excluded_count"))]
                        if sample:
                            row.extend(observed_value(values.get(key))
                                       for key in ("minimum", "maximum", "mean", "range"))
                        row.append(observed_value(values.get("last_value")))
                        rows.append(row)
                    story.append(table(headers, rows, [WIDTH / len(headers)] * len(headers)))
                    at = channel.get("last_at")
                    local_zone = station.get("business_timezone")
                    last = _time(at, local_zone) if local_zone else (
                        str(at) + "（当地时区未知）" if at else "未知")
                    story.append(p("末次有效采样：" + last, small))
                    story.append(p("测点：" + _text(channel.get("point_id")) +
                                   " / 通道：" + _text(channel.get("channel_id")), small))
                    for reason, count in (channel.get("excluded_reasons") or {}).items():
                        story.append(p("排除采样：" + _text(reason) + "（" + _text(count) + " 条）", small))
        if weather.get("invalid_fields"):
            story.append(p("有 " + str(weather["invalid_fields"]) + " 项预报字段未能使用。"))
        for issue in weather.get("issues") or []:
            story.append(p(issue.get("message")))

    heading("综合解读")
    for item in narrative.get("items") or []:
        heading(item.get("title"))
        story.append(p(item.get("text")))
        if item.get("evidence_ids"):
            story.append(p("依据：" + "、".join(item["evidence_ids"]), small))
    if narrative.get("state") != "READY" or not narrative.get("items"):
        story.append(p(narrative.get("reason") or "本版本没有可引用的综合解读。"))

    narrative_facts = narrative.get("evidence") or []
    if narrative_facts and (not concise_layout or narrative.get("state") == "READY"):
        story.append(table(["综合解读汇总引用", "本版冻结值"], [[
            item.get("label"), _text(item.get("value"))
            + (" " + _text(item["unit"]) if item.get("unit") else ""),
        ] for item in narrative_facts], [WIDTH * .5, WIDTH * .5]))

    documents = lab.get("documents") or []
    if documents:
        heading("检测样本")
        for sample in documents:
            precision = sample.get("date_precision")
            sample_at = (sample.get("sample_date") if precision == "DATE_ONLY" else
                         _time(sample.get("sampled_at"), sample.get("sampling_timezone"))
                         if precision == "INSTANT" and sample.get("sampling_timezone") else
                         (_text(sample.get("sampled_at")) + " / 时区未确认")
                         if precision == "INSTANT" and sample.get("sampled_at") else "未知")
            story.append(table(["检测资料", "样本信息"], [
                ["报告名称 / 版本", _text(sample.get("title")) + " / 第 "
                 + _text(sample.get("document_version")) + " 版"],
                ["机构 / 报告编号", _text(sample.get("institution")) + " / "
                 + _text(sample.get("report_number"))],
                ["样品编号 / 基质", _text(sample.get("sample_number")) + " / "
                 + _text(sample.get("sample_matrix"))],
                ["检测" + labels.get("species", "鱼种"), sample.get("species_name")], ["采样时间", sample_at],
                ["样本范围", sample.get("scope_note")],
            ], [WIDTH * .3, WIDTH * .7]))

    heading("标准对照")
    comparisons = monitoring.get("standard_comparisons") or []
    if comparisons:
        story.append(table(["水体项目", "标准 / 条款", "已采样记录值", "条款界限", "结果与依据"], [[
            item.get("label"), _standard(item), _comparison_value(item), _comparison_bounds(item),
            OUTCOMES.get(item.get("outcome"), "资料不足") + "\n" + _text(item.get("reason")),
        ] for item in comparisons], [WIDTH * .16, WIDTH * .24, WIDTH * .2, WIDTH * .2, WIDTH * .2]))
    results = lab.get("results") or []
    if results:
        story.append(table(["检测项目", "机构原文", "登记单位", "样本对照", "依据 / 范围"], [[
            _lab_result_label(item, documents) if concise_layout else item.get("name"),
            _text(item.get("raw_result")), _text(item.get("unit")),
            OUTCOMES.get(item.get("sample_outcome") or item.get("outcome"), "资料不足"),
            _text(item.get("sample_reason") or item.get("reason"))
            + ("\n报告范围：" + OUTCOMES.get(item.get("outcome"), "资料不足")
               if item.get("subject_scope") == "POND_CONTEXT_SAMPLE" else "")
            + ("\n" + item["scope_note"] if item.get("scope_note") else ""),
        ] for item in results], [WIDTH * .16, WIDTH * .22, WIDTH * .14, WIDTH * .14, WIDTH * .34]))
        applicable = [[_lab_result_label(item, documents) if concise_layout else item.get("name"),
                       _standard(comparison), _comparison_value(comparison),
                       _comparison_bounds(comparison),
                       OUTCOMES.get(comparison.get("outcome"), "资料不足") + "\n"
                       + _text(comparison.get("reason"))]
                      for item in results for comparison in item.get("comparisons") or []]
        if applicable:
            source_incomplete = any(
                comparison.get("source_evidence_state") == "INCOMPLETE"
                for item in results for comparison in item.get("comparisons") or []
            )
            story.append(table(["检测项目", "录入的对照条款" if source_incomplete else "全部适用条款",
                                "记录值", "条款界限", "结果与依据"], applicable,
                               [WIDTH * .16, WIDTH * .24, WIDTH * .2, WIDTH * .2, WIDTH * .2]))
    if not comparisons and not results:
        story.append(p("本区间没有可进行标准对照的检测资料或已核条款。"))

    context = summary.get("context")
    if context:
        heading("阶段与基线资料", minimum=170)
        stages, baselines = context.get("stages") or {}, context.get("baselines") or {}
        story.append(p(stages.get("basis")))
        story.append(p(baselines.get("basis")))
        story.append(table(["阶段资料", "记录数", "基线资料", "版本数"], [
            ["阶段变化", stages.get("changes"), "引用版本", baselines.get("versions")],
            ["仅知日期", stages.get("date_only_changes"), "需要重新确认",
             baselines.get("reconfirm_required")],
            ["后补记录", stages.get("later_recorded_changes"), "依据未明", baselines.get("unknown")],
            ["标准未明确", stages.get("unknown_standard_changes"), "仅供参考",
             baselines.get("reference_only")],
        ], [WIDTH * .32, WIDTH * .18, WIDTH * .32, WIDTH * .18]))

    limitations = list(summary.get("limitations") or [])
    for item in summary.get("issues") or []:
        if (item.get("code") in method_codes
                and not any(other.get("code") == item.get("code") for other in limitations)):
            limitations.append(item)
    if limitations:
        heading("报告方法")
        for item in limitations:
            story.append(p(item.get("message")))

    heading("追溯依据")
    story.append(p("报告编号：" + payload["report_id"]))
    story.append(p("公司编号：" + _text(scope.get("organization_id")), small))
    story.append(p("日期时区：" + zone_name if concise_layout else "日期时区标识：" + zone, small))
    story.append(p("统计区间末界（原始值）：" + _text(payload.get("time_to")), small))
    trace_label = "所属塘编号：" if not labels else "所属" + unit_word + "编号："
    story.append(p(trace_label + ("、".join(scope.get("unit_ids") or []) or "未提供"), small))
    story.append(p("日期未知的关联照片：" + _text(photos.get("unknown_date_count"))
                   + " 张；未计入区间照片。"))
    attachments = {}
    for item in comparisons + [row for result in results for row in result.get("comparisons") or []]:
        if source := item.get("source_attachment"):
            key = (item["standard_id"], item["standard_version"], source["sha256"])
            attachments[key] = item.get("standard_number")
    for (_, version, sha256), standard_number in attachments.items():
        story.append(p(f"标准 {standard_number} / 第 {version} 版原件 SHA-256：{sha256}", small))
    source_index = [item for item in evidence if not concise_layout or item.get("kind") != "AGGREGATE"]
    if source_index:
        story.append(table(["资料索引", "来源编号 / 修订"], [[
            ("对比期 / " if concise_layout and str(item.get("id", "")).startswith("reference:") else "")
            + _text(item.get("label")), _text(item.get("source_id")) + "\n"
            + ("资料第 " + str(item["source_version"]) + " 版"
               if concise_layout and item.get("source_version") is not None else
               "修订：" + str(item["revision_id"]) if item.get("revision_id") else "修订未提供"),
        ] for item in source_index], [WIDTH * .48, WIDTH * .52]))
    heading("源清单校验值")
    story.append(p(payload["sources_sha256"], small))

    def page(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.line(44, A4[1] - 34, A4[0] - 44, A4[1] - 34)
        canvas.setFont(FONT, 9)
        canvas.setFillColor(GREEN)
        canvas.drawString(44, A4[1] - 25, "华海农业 / 养殖数据报告")
        if test_only:
            canvas.setFillColor(colors.HexColor("#8d5417"))
            canvas.drawRightString(A4[0] - 44, A4[1] - 25, "合成测试资料")
        canvas.setFillColor(INK)
        canvas.drawString(44, 25, "第 " + str(payload["version"]) + " 版")
        canvas.drawRightString(A4[0] - 44, 25, "第 " + str(doc.page) + " 页")
        canvas.restoreState()

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as target:
            doc = SimpleDocTemplate(target, pagesize=A4, leftMargin=44, rightMargin=44,
                                    topMargin=53, bottomMargin=43, pageCompression=1,
                                    invariant=1, title=_text(payload["title"]), author="华海农业")
            doc.build(story, onFirstPage=page, onLaterPages=page)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _standard(item):
    parts = [_text(item.get("standard_number"))]
    if item.get("standard_version") is not None:
        parts.append("第 " + str(item["standard_version"]) + " 版")
    if item.get("clause_page") is not None:
        label = "填报页码 " if item.get("source_evidence_state") == "INCOMPLETE" else "原文第 "
        parts.append(label + str(item["clause_page"]) + " 页")
    return " / ".join(parts)
