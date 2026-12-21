"""直接填写的土壤化验值并进取数：和化验单比采样日期、停用后退回、保险公司什么时候看得到、
报告按期末截止。
真实 HTTP + 本机专用测试库（已执行到 next/152）。公司大屏快照在
tests/admin/test_screen_fields_postgres.py。"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from field_scene import make_field, soil_probe
from insurer_scene import grant, ins, revoke, scene  # noqa: F401
from people_scene import PREFIX, data
from soil_lab_scene import R, deactivate, soil_lab
from test_ai_report_field_rows_postgres import _extract_as_task
from test_soil_entries_postgres import ago, body, change, url

EMPTY = {"available": False, "items": []}


def fill(ins, field, **values):  # noqa: F811
    return data(ins.farm.post(url(ins.org, field), json=body(**values)))


def nutrients(ins, field):  # noqa: F811
    return data(ins.farm.get(f"{PREFIX}/organizations/{ins.org}/units/{field}/soil-nutrients"))


def values(got):
    return [i["value_text"] for i in got["items"]]


def test_newest_sample_wins_and_lab_document_wins_the_same_day(ins):  # noqa: F811
    field = make_field(ins, name="示例地块1号")
    undated = soil_lab(ins, field, sample_date=None, results=[R("碱解氮", "50")])
    assert nutrients(ins, field)["document_id"] == undated.document_id
    # 没日期的化验单排在直接填的后面；超过一年照样标出来
    old = fill(ins, field, sampled_on=ago(400), n_value="1000", p_value=None)
    got = nutrients(ins, field)
    assert (got["sampled_on"], got["document_id"], got["asset_id"]) == (ago(400), None, None)
    assert got["stale"] is True
    assert values(got) == ["1000", None, None]
    lab = soil_lab(ins, field, sample_date=ago(10), results=[R("碱解氮", "85"), R("速效钾", "160")])
    assert nutrients(ins, field)["document_id"] == lab.document_id
    same_day = fill(ins, field, sampled_on=ago(10), n_value="70")
    from_lab = nutrients(ins, field)
    assert from_lab["document_id"] == lab.document_id  # 同一天化验单优先
    entry = fill(ins, field, sampled_on=ago(2), n_value="96", p_value="18.5", institution="示例检测中心")
    got = nutrients(ins, field)
    assert set(got) == set(from_lab)
    assert (got["sampled_on"], got["institution"], got["stale"]) == (ago(2), "示例检测中心", False)
    assert [(i["code"], i["name"], i["value_text"], i["grade"]) for i in got["items"]] == [
        ("N", "碱解氮", "96", 3), ("P", "有效磷", "18.5", 3), ("K", "速效钾", None, None)]  # 不拿更早的钾来补
    # 停用后退回上一份；化验单停用后退回同一天直接填的
    data(ins.farm.patch(url(ins.org, field, entry["entry_id"]), json=change(entry, status="INACTIVE")))
    assert nutrients(ins, field) == from_lab
    deactivate(ins, lab)
    assert values(nutrients(ins, field)) == ["70", "18.5", None]
    for item in (old, same_day):
        data(ins.farm.patch(url(ins.org, field, item["entry_id"]), json=change(item, status="INACTIVE")))
    assert nutrients(ins, field)["document_id"] == undated.document_id


def test_insurer_sees_values_only_with_the_category_and_a_live_grant(ins):  # noqa: F811
    field, other = make_field(ins, name="示例地块1号"), make_field(ins, name="示例地块2号")
    fill(ins, field, institution="示例检测中心")
    fill(ins, other)

    def read(unit):
        return ins.client.get(f"{PREFIX}/insurer/units/{unit}/soil-nutrients")

    grant(ins, [field], ["PROFILE", "READINGS"])
    assert read(field).status_code == 404  # 没开“报告和检测资料”
    documents = grant(ins, [field], ["PROFILE", "DOCUMENTS"])
    got = data(read(field))
    assert got == nutrients(ins, field)
    assert values(got) == ["96", "18.5", None] and got["asset_id"] is None
    # 只有结构 B 的键：没有填写人、修改记录
    assert set(got) == {"available", "sampled_on", "institution", "document_id", "asset_id", "stale", "basis",
                        "items"}
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/documents"))["lab_documents"] == []
    assert read(other).status_code == 404
    revoke(ins, documents)
    assert read(field).status_code == 404


def test_report_takes_the_latest_up_to_the_period_end(ins):  # noqa: F811
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start, end = today - timedelta(days=20), today - timedelta(days=1)
    field = make_field(ins, name="示例地块1号", crop="lychee")
    soil_probe(ins, field, {41302: "24.6"}, minutes_ago=36 * 60)
    soil_lab(ins, field, sample_date=ago(9), results=[R("碱解氮", "85")])
    fill(ins, field, sampled_on=ago(4))
    fill(ins, field, sampled_on=ago(0), n_value="140")  # 晚于期末：不取
    grant_id = grant(ins, [ins.station], ["PROFILE", "READINGS", "DOCUMENTS"], mode="STATIONS",
                     valid_from=start.isoformat(), insured=(start, start + timedelta(days=364)))
    got, _ = _extract_as_task(ins, start, end, grant_id)
    [soil] = [x for x in got["payload"]["soil"]["units"] if x.get("nutrients")]
    assert soil["nutrients"]["sampled_on"] == ago(4)
    assert [i["value"] for i in soil["nutrients"]["items"]] == ["96", "18.5", None]
