"""AI 分析报告 PDF：两个版本只差报送单位和编号、没开的节整节不出现、文件安全写入。"""

import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pdfplumber
import pytest

from huahai_iot_farm import ai_report_pdf
from huahai_iot_farm.ai_report_pdf import render

AT = datetime(2026, 12, 17, 6, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
FIXTURE = Path(__file__).parent / "fixtures" / "ai_report_payload.json"


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def ponds_only(payload):
    """去掉夹具里的两个地块（二期加的），得到一期那样只有塘口的快照。"""
    for key in ("soil", "planting"):
        payload.pop(key, None)
    fields = {u["key"] for u in payload["units"] if u.get("type") == "FIELD"}
    payload["units"] = [u for u in payload["units"] if u["key"] not in fields]
    rows = payload["completeness"]["rows"]
    payload["completeness"]["rows"] = [r for r in rows if r["key"] not in fields]
    return payload


def text_of(path):
    with pdfplumber.open(str(path)) as pdf:
        return "".join(page.extract_text() or "" for page in pdf.pages)


def test_insurer_and_company_versions_differ_only_in_party_and_number(tmp_path, payload):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    common = dict(version=1, generated_at=AT, regenerated=False, photo_root=None)
    render(payload, a, variant="INSURER", party="示例保险公司", report_no="AIR-M01-20261117-3FA9C1", **common)
    render(payload, b, variant="COMPANY", party="示例养殖公司", report_no="AIC-M01-20261117-77B2D0", **common)
    ta, tb = text_of(a), text_of(b)
    assert "示例保险公司" in ta and "示例保险公司" not in tb and "AIR-" not in tb
    assert ta.replace("示例保险公司", "X").replace("AIR-M01-20261117-3FA9C1", "N") == tb.replace(
        "示例养殖公司", "X"
    ).replace("AIC-M01-20261117-77B2D0", "N")
    assert "AI 分析仅作辅助参考；实测数据和化验单原件是依据。" in ta
    # AI 文字里的代称换回塘名，样稿标记不出现
    assert "2 号塘溶解氧有 1 天出现低于 3 mg/L 的读数（11-24），最低 2.6 mg/L" in ta and "塘口B" not in ta
    assert "格式样稿" not in ta and "第 1 页 / 共" in ta
    assert oct(a.stat().st_mode & 0o777) == "0o600"


def test_closed_sections_vanish_and_missing_data_is_said(tmp_path, payload):
    ponds_only(payload)
    for key in ("alerts", "records", "photos"):
        payload.pop(key)
    payload["weather"] = None
    payload["water"] = None
    payload["ai"] = {"state": "OFF", "summary": [], "risks": []}
    out = tmp_path / "c.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=2,
        generated_at=AT,
        regenerated=True,
        photo_root=None,
    )
    t = text_of(out)
    assert "预警与处置记录" not in t and "现场照片" not in t and "本期预警" not in t
    assert "本期无气象站数据" in t and "本期无可列出的结论。" in t
    assert "本期无可列出的风险提示。" in t and "AI 挑选" not in t and "系统生成" not in t
    assert "四、水质监测" in t and "无数据" in t
    assert "第 2 版，12 月 17 日重新生成" in t
    assert "无权限" not in t


def test_file_is_exclusive_and_removed_on_error(tmp_path, payload, monkeypatch):
    out = tmp_path / "d.pdf"
    out.write_bytes(b"old")
    args = dict(
        variant="COMPANY",
        party="示例养殖公司",
        report_no="AIC-M01-20261117-77B2D0",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    with pytest.raises(FileExistsError):
        render(payload, out, **args)
    assert out.read_bytes() == b"old"  # 已有文件不被覆盖也不被删

    def boom(*_args, **_kwargs):
        raise RuntimeError("排版失败")

    monkeypatch.setattr(ai_report_pdf.SimpleDocTemplate, "build", boom)
    half = tmp_path / "e.pdf"
    with pytest.raises(RuntimeError):
        render(payload, half, **args)
    assert not half.exists()


def test_withheld_sections_leave_no_numbering_gap_or_weather_traces(tmp_path, payload):
    ponds_only(payload)
    payload.pop("alerts")
    payload.pop("weather")
    # 天气不开放时 AI 一节也按去掉天气后的数据重新挑（严重天气句不再出现）
    from huahai_iot_farm.ai_report_llm import without_model

    payload["ai"] = without_model({key: value for key, value in payload.items() if key != "ai"}, "OFF")
    payload["missing"] = ["2 号塘 11-25 完整率低于 95%"]
    payload["review"] = ["溶解氧低于 3 mg/L 1 天（2 号塘，11-24）"]
    payload["standards"] = [{"code": "GB 11607-89", "name": "渔业水质标准", "use": "溶解氧、pH"}]
    payload["photos"] = [
        {"asset_id": "bad", "taken_at": f"2026-12-0{i} 08:00", "unit": "1 号塘"} for i in range(1, 10)
    ]
    out = tmp_path / "f.pdf"
    render(
        payload,
        out,
        variant="COMPANY",
        party="示例养殖公司",
        report_no="AIC-M01-20261117-77B2D0",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out)
    # 节号连续：一 概况、二 一览、三 水质、四 风险、五 照片记录、六 数据说明
    assert "三、水质监测" in t and "四、灾害和病害风险提示" in t and "六、数据说明" in t and "七、" not in t
    assert "第一节小结和第四节风险提示" in t
    # 没开天气：完整率图没有气象站一行，口径说明也不讲气象
    assert "气象站" not in t and "20 时" not in t and "风速" not in t
    assert "0.3 mm" not in t and "平均气温" not in t
    # 读不了的照片最多列 6 行，其余并成一句
    assert t.count("照片无法读取") == 6 and "另有 3 张照片未放入报告" in t


def test_weather_mean_temperature_tile_and_rain_gauge_resolution_note(tmp_path, payload):
    out = tmp_path / "w.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out).replace("\n", "")
    # 第三节气象卡片：期内平均气温
    assert "平均气温" in t and "18.9 ℃" in t
    # 数据说明：设计稿 §7.4 的两条局限都写进口径说明
    assert "清零前最后一小段雨量可能没有计入" in t
    assert "雨量探头的分辨力约 0.3 mm，达不到气象自动站 0.1 mm 的指标。" in t


def test_base_without_weather_station(tmp_path, payload):
    ponds_only(payload)
    payload["weather"] = None
    payload["completeness"]["rows"] = [r for r in payload["completeness"]["rows"] if r["key"] != "weather"]
    payload["missing"] = ["本基地无气象站"]
    out = tmp_path / "n.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out).replace("\n", "")
    assert "本期无气象站数据" in t and "本基地无气象站" in t
    assert "各塘口每日数据完整率" in t and "各塘口和气象站" not in t
    assert "气象站自动上报" not in t


def render_to(tmp_path, payload, name="p.pdf"):
    out = tmp_path / name
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    return out


def test_selected_conclusions_render_with_pond_names(tmp_path, payload):
    """严重项（系统生成）排最前，模型挑的（AI 挑选）跟在后面；印程序原句，代称换回塘名。"""
    from huahai_iot_farm.ai_report_llm import interpret

    class Fake:
        def _chat(self, prompt, body):
            return {
                "summary": ["alerts", "do_below_std:u2", "do_lowest"],
                "risks": ["ph_out_risk:u4", "do_below_std_risk:u2", "编造的句子"],
            }, {}

    payload["ai"] = interpret({key: value for key, value in payload.items() if key != "ai"}, Fake())
    assert payload["ai"]["state"] == "READY"
    assert [i["source"] for i in payload["ai"]["risks"]] == ["SYSTEM", "SYSTEM", "SYSTEM", "AI"]
    flat = "".join(text_of(render_to(tmp_path, payload)).split())
    order = [
        "2号塘溶解氧有1天出现低于3mg/L的读数（11-24），最低2.6mg/L，累计2小时10分，",
        "本期日雨量为大雨的有1天（11-23，31.8mm），按29天有效数据，依据GB/T28592-2012。",
        "本期预警6次，都已处理。",
        "2号塘本期有溶解氧低于3mg/L的时段，可能出现缺氧，需核查增氧设备运行情况。",
        "5号塘pH有超出6.5–8.5的日子，需核查该塘水体pH变化情况。",
    ]
    at = [flat.index(text) for text in order]
    assert at == sorted(at)
    # 2 号塘严重句模型也挑了，只印一次
    assert flat.count("2号塘溶解氧有1天出现低于3mg/L的读数") == 1
    assert "编造" not in flat and "塘口B" not in flat
    # 标签按每条的 source 字段印
    assert flat.count("系统生成") == 6 and flat.count("AI挑选") == 2
    assert "结论由系统按实测数据写出，AI负责挑选和排序。" in flat


def test_switch_off_prints_system_conclusions_with_tags(tmp_path, payload):
    """开关关着：按优先级列系统生成的结论，不出现“AI 挑选”。"""
    from huahai_iot_farm.ai_report_llm import without_model

    payload["ai"] = without_model({key: value for key, value in payload.items() if key != "ai"}, "OFF")
    assert payload["ai"]["state"] == "OFF" and payload["ai"]["summary"]
    flat = "".join(text_of(render_to(tmp_path, payload)).split())
    assert "本期未经AI挑选" in flat and "本期未生成AI解读" not in flat
    assert "AI挑选" not in flat.replace("本期未经AI挑选", "") and "系统生成" in flat
    assert "AI分析仅作辅助参考；实测数据和化验单原件是依据。" in flat


def test_old_snapshot_without_source_is_tagged_by_state(tmp_path, payload):
    """旧快照条目没有 source：READY 视作 AI 挑选，其余视作系统生成。"""
    for item in payload["ai"]["summary"] + payload["ai"]["risks"]:
        item.pop("source", None)
    flat = "".join(text_of(render_to(tmp_path, payload, "r.pdf")).split())
    assert "AI挑选" in flat and "系统生成" not in flat
    payload["ai"]["state"] = "FAILED"
    flat = "".join(text_of(render_to(tmp_path, payload, "f.pdf")).split())
    assert "AI挑选" not in flat.replace("本期未经AI挑选", "") and "系统生成" in flat


def test_severe_items_past_the_cap_all_render(tmp_path, payload):
    """严重项超过 4 条照样全部印出，排版不出错。"""
    texts = [f"严重测试句第{n}条，内容较长用于检查换行和分页是否正常，" * 3 for n in range(1, 8)]
    items = [{"text": t, "evidence_ids": [], "source": "SYSTEM", "severe": True} for t in texts]
    payload["ai"] = {**payload["ai"], "summary": items, "risks": items}
    flat = "".join(text_of(render_to(tmp_path, payload)).split())
    for text in texts:
        assert flat.count(text) == 2
    assert flat.count("系统生成") == 14


def test_below3_cell_shows_days_even_without_duration(tmp_path, payload):
    """低于 3 的读数算不出时长（单条读数、前后断数）时，表格照样写出日期，与 AI 句子对得上。"""
    from huahai_iot_farm.ai_report_pdf import _below3

    assert _below3({"below3_minutes": 0, "below3_days": ["2026-12-16"]}) == "12-16 有低于 3 的读数，时长未计"
    assert _below3({"below3_minutes": 0, "below3_days": []}) == "无"
    assert _below3({"below3_minutes": 130, "below3_days": ["2026-11-24"]}) == "11-24 共 2 小时 10 分"
    assert _below3({"below3_minutes": None}) == "无数据"
    payload["water"]["units"][0]["do"].update(min="3.0", below3_minutes=0, below3_days=["2026-12-16"])
    out = tmp_path / "b.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    lines = text_of(out).splitlines()
    # 窄列里会折行：日期在上一行，“的读数，时长未计”在下一行
    at = lines.index("的读数，时长未计")
    assert lines[at - 2] == "12-16 有低于 3" and lines[at - 1].startswith("1 号塘 30 天 6.8 / 3.0")


def test_conclusion_error_says_not_generated_in_sections_one_six_and_eight(tmp_path, payload):
    """候选句出错：第一节、风险提示一节、第八节都说“未能生成”，风险提示不叫“结论”。"""
    from huahai_iot_farm.ai_report_llm import unavailable

    payload["ai"] = unavailable()
    flat = "".join(text_of(render_to(tmp_path, payload)).split())
    assert "本期结论未能生成，请以各节实测数据为准。" in flat
    assert "本期风险提示未能生成，请以各节实测数据为准。" in flat
    assert "第一节小结和第六节风险提示本期未能生成，请以各节实测数据为准。" in flat
    assert "无可列出" not in flat and "系统生成" not in flat


def test_no_candidates_keeps_nothing_to_list_wording(tmp_path, payload):
    """一条候选都没有（不是出错）：保留“本期无可列出的……”，不说“未能生成”。"""
    payload["ai"] = {"state": "REJECTED", "summary": [], "risks": []}
    flat = "".join(text_of(render_to(tmp_path, payload)).split())
    assert "本期无可列出的结论。" in flat and "本期无可列出的风险提示。" in flat
    assert "第一节小结和第六节风险提示本期都无可列出的内容。" in flat
    assert "未能生成" not in flat


def render_text(tmp_path, payload):
    path = render_to(tmp_path, payload, f"t{len(list(tmp_path.iterdir()))}.pdf")
    return text_of(path).replace("\n", "")


def test_pdf_has_soil_section_and_pond_only_report_is_unchanged(tmp_path, payload):
    text = render_text(tmp_path, payload)
    assert "承保塘口和地块一览" in text and "土壤监测" in text and "地块预警尚未开通" not in text
    for key in ("soil", "planting"):
        payload.pop(key)
    payload["units"] = [u for u in payload["units"] if u["type"] == "POND"]
    text = render_text(tmp_path, payload)
    assert "土壤监测" not in text and "承保塘口一览" in text
    # 只有塘口：第五节表头、第七节标题与三期相同
    flat = "".join(text.split())
    assert "发生时间塘口内容" in flat and "现场照片与养殖记录" in flat and "种植记录" not in flat


def test_pdf_shows_values_basis_and_never_says_national_standard(tmp_path, payload):
    text = render_text(tmp_path, payload)
    assert "氮磷钾化验值" in text and "四级偏低" in text and "还没有化验数据" in text
    assert "全国第二次土壤普查养分分级" in text
    assert "国家标准全国第二次" not in text and "kg/亩" not in text
    # 图号按出现顺序：夹具有塘口，这张排在土壤湿度图后面
    assert "《全国第二次" not in text and re.search(r"图 7\W各地块碱解氮", text)
    assert "未填采样日期" not in text
    # 已超过一年、没填采样日期的份数（数据说明）；所有地块都没有化验值时不出这张图
    payload["soil"]["units"][0]["nutrients"]["stale"] = True
    payload["soil"]["undated_lab_count"] = 2
    text = render_text(tmp_path, payload)
    assert "（已超过一年）" in text and "有 2 份化验单未填采样日期，未列入本期" in text
    payload["soil"]["units"][0]["nutrients"] = None
    text = render_text(tmp_path, payload)
    assert "还没有化验数据" in text and "化验值在六级分级中的位置" not in text


def test_soil_probe_table_needs_readings_and_lab_table_needs_documents(tmp_path, payload):
    """土壤探头表、湿度图和两句土壤口径只在开了读数时出；氮磷钾表和图只在开了“报告和检测资料”时出。"""
    payload["categories"] = [c for c in payload["categories"] if c != "READINGS"]
    for key in ("water", "completeness"):
        payload.pop(key)
    for item in payload["soil"]["units"]:
        for key in ("valid_days", "temp", "humidity", "ec", "ph", "drought"):
            item[key] = None
    payload["soil"].update(humidity_daily_mean={}, rain_days=None, undated_lab_count=1)
    text = render_text(tmp_path, payload)
    assert "氮磷钾化验值" in text and "四级偏低" in text and "有 1 份化验单未填采样日期，未列入本期" in text
    assert "土壤含水率" not in text and "干旱参照" not in text and "土壤湿度逐日平均" not in text
    # 数据来源不写土壤探头（一览表“设备”一列照常列出），也不印两句土壤探头口径
    assert "数据来源 气象站自动上报的合格读数" in text and "田间持水量折算" not in text
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["categories"] = [c for c in payload["categories"] if c != "DOCUMENTS"]
    text = render_text(tmp_path, payload)
    assert "土壤含水率" in text and "氮磷钾化验值" not in text and "化验值在六级分级中的位置" not in text


def test_pdf_v5_has_planting_table_and_no_field_note(tmp_path, payload):
    """四期：第五节有地块土壤预警和“全基地”的天气预警；第七节加种植记录小表，地块写名称。"""
    assert ai_report_pdf.TEMPLATE_VERSION == "ai-report-template-v5"
    payload["alerts"]["items"] += [
        {"opened_at": "2026-12-01 10:00", "unit": "荔枝一区", "key": "f1", "type": "土壤预警",
         "text": "土壤湿度偏低 14.2 %VWC", "severity": "预警", "handled_at": "2026-12-01 11:00",
         "measures": ["灌溉"]},
        {"opened_at": "2026-12-02 03:00", "unit": "全基地", "key": None, "type": "暴雨预警",
         "text": "暴雨：近 24 小时雨量 ≥ 50 mm", "severity": "预警", "handled_at": None, "measures": []},
    ]
    payload["units"][4]["alerts"] = 1
    text = "".join(render_text(tmp_path, payload).split())
    assert "种植记录" in text and "地块预警尚未开通" not in text and "未开通" not in text
    # 用户 12-08 定：有地块时第七节标题叫“现场照片与农事记录”
    assert "现场照片与农事记录" in text and "现场照片与养殖和种植记录" not in text
    assert "发生时间位置内容" in text
    # 内容一格会折行，逐段核对
    assert "全基地" in text and "暴雨：近24小时雨量≥" in text
    assert "土壤湿度偏低14.2" in text
    assert "施肥1次、灌溉2次" in text and "水质、预警、养殖和种植记录按0点到24点" in text
    assert "12-03荔枝一区施肥复合肥25公斤树盘环施" in text and "11-28圣女果二区灌溉" in text
    assert "塘口预警按养殖公司在平台设置的线触发，与上述标准线分开；地块土壤预警默认参照" in text
    # 本期没有种植记录
    payload["planting"] = {"counts": {}, "items": [], "omitted": 0}
    assert "本期无种植记录" in render_text(tmp_path, payload)
    # 只有地块、没有塘口：不印养殖记录表，标题只写种植记录
    payload["units"] = [u for u in payload["units"] if u["type"] == "FIELD"]
    payload["records"] = None
    text = "".join(render_text(tmp_path, payload).split())
    assert "现场照片与农事记录" in text and "现场照片与种植记录" not in text
    assert "养殖记录" not in text and "水质、预警和种植记录按" in text


def _item(unit, kind, text, key=None):
    return {"opened_at": "2026-12-01 10:00", "unit": unit, "key": key, "type": kind, "text": text,
            "severity": "预警", "handled_at": None, "measures": []}


POND_ALERT = _item("1 号塘", "水质预警", "溶解氧偏低 3.8 mg/L", "u1")
SOIL_ALERT = _item("荔枝一区", "土壤预警", "土壤湿度偏低 14.2 %VWC", "f1")
RAIN_ALERT = _item("全基地", "暴雨预警", "暴雨：近 24 小时雨量 ≥ 50 mm")
COLD_ALERT = _item("全基地", "低温预警", "低温：气温 ≤ 5.0 ℃，达到荔枝、龙眼寒害临界温度")


def test_alert_note_lists_only_the_kinds_in_this_report():
    """口径说明里讲预警线的那句按第五节实际出现的种类拼，标准号取 STANDARDS；只有塘口时与三期原文相同。"""
    from huahai_iot_farm.ai_report_pdf import _alert_note

    def note(*items):
        return _alert_note({"alerts": {"total": len(items), "handled": 0, "items": list(items)}})

    assert note(POND_ALERT) == "预警按养殖公司在平台设置的线触发，与上述标准线分开。"
    assert note() == "预警按养殖公司在平台设置的线触发，与上述标准线分开。"
    assert note(POND_ALERT, RAIN_ALERT) == (
        "塘口预警按养殖公司在平台设置的线触发，与上述标准线分开；"
        "基地天气预警参照 GB/T 28592-2012（暴雨）的线触发。")
    assert note(SOIL_ALERT) == (
        "地块土壤预警默认参照 GB/T 32136-2015（干旱）和 HJ 964-2018（酸碱度）的线触发，"
        "地块自设了线的以自设线为准。")
    assert note(POND_ALERT, SOIL_ALERT, RAIN_ALERT, COLD_ALERT) == (
        "塘口预警按养殖公司在平台设置的线触发，与上述标准线分开；"
        "地块土壤预警默认参照 GB/T 32136-2015（干旱）和 HJ 964-2018（酸碱度）的线触发，"
        "地块自设了线的以自设线为准；"
        "基地天气预警参照 GB/T 28592-2012（暴雨）、QX/T 258-2015、QX/T 168-2012（低温）的线触发。")


def test_hazard_tile_note_only_when_weather_alerts(tmp_path, payload):
    """用户 12-08 定：本期有基地天气预警时，第一页“灾害性天气 N 天”卡片下印一句口径说明（程序给出）；
    没有天气预警时卡片原样，不印这句。"""
    note = "".join(ai_report_pdf.HAZARD_TILE_NOTE.split())
    assert note == (
        "注：灾害性天气天数按每日实测统计，天气预警按近24小时滚动雨量等实时窗口判断，两者口径不同。"
    )
    plain = "".join(render_text(tmp_path, json.loads(json.dumps(payload))).split())
    assert "灾害性天气" in plain and note not in plain
    # 只有土壤预警（不是天气预警）：不印
    soil = json.loads(json.dumps(payload))
    soil["alerts"]["items"].append(SOIL_ALERT)
    assert note not in "".join(render_text(tmp_path, soil).split())
    # 有暴雨预警：印在第一页
    payload["alerts"]["items"].append(RAIN_ALERT)
    path = render_to(tmp_path, payload, "rain.pdf")
    with pdfplumber.open(str(path)) as pdf:
        first = "".join((pdf.pages[0].extract_text() or "").split())
    assert note in first
    # 没开天气（没有卡片）：不印
    payload.pop("weather")
    assert note not in "".join(render_text(tmp_path, payload).split())
