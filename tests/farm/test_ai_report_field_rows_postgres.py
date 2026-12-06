"""地块底座第 2 期 Task 10：地块的真实土壤读数能经报告取数链路读出来——生产进程的任务身份
（task_scopes.execute）下入队、领取，再跑 ai_report_worker._extract（内部经 farm.ai_report_context /
farm.ai_report_channel_rows）；快照的 soil 块有这块地的土壤湿度和温度，探头换算的氮（41307）不进报告。

前提：本机专用测试库，已执行 081、082、083。造数照 test_insurer_field_postgres：合成土壤盒子 + 测点显式绑定
到地块 + 直接写 iot.channel_ingest（field_scene.soil_probe），读数落在已结束的一期（到北京时间昨天）里。
名称都是随机假值。"""

from datetime import datetime, timedelta

from field_scene import make_field, soil_probe
from insurer_scene import grant, ins, platform, scene  # noqa: F401

from huahai_iot_farm import ai_report_worker, task_scopes
from huahai_iot_farm.ai_report_periods import LOCAL


def test_field_soil_readings_come_back_through_report_extraction(ins):  # noqa: F811
    today = datetime.now(LOCAL).date()  # 按北京时间：本机时区可能不同
    start, end = today - timedelta(days=20), today - timedelta(days=1)
    field = make_field(ins, crop="lychee")
    # 36 小时前：晚于测点绑定（2 天前），早于北京时间今天 0 点
    soil_probe(ins, field, {41302: "24.6", 41301: "21.3", 41307: "88"}, minutes_ago=36 * 60)
    grant_id = grant(ins, [ins.station], ["PROFILE", "READINGS", "DOCUMENTS"], mode="STATIONS",
                     valid_from=start.isoformat(), insured=(start, start + timedelta(days=364)))
    with platform() as c:  # 任务身份只认开通了养殖功能的公司（同 test_ai_report_end_to_end_postgres）
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp()) ON CONFLICT DO NOTHING",
            (ins.station, ins.org),
        )
    service = ins.app.state.farm_service

    def operation(actor, company, _station):
        def task(callback, **options):
            return ai_report_worker._run(service, actor, company, callback, **options)

        enqueue = "SELECT farm.ai_report_enqueue(%s,%s,'MONTH',1,%s,%s) AS value"
        assert task(lambda tx: tx.one(enqueue, (grant_id, ins.station, start, end))["value"]) is not None
        job = task(lambda tx: tx.one("SELECT farm.ai_report_claim() AS value")["value"])
        assert job is not None
        return ai_report_worker._extract(service, actor, company, job, lambda: None)

    got = task_scopes.execute(service, {"organization_id": ins.org, "station_id": None}, operation)
    facts = got["payload"]
    assert facts is not None, "整期没有合格读数"
    [unit] = [u for u in facts["units"] if u["type"] == "FIELD"]
    [soil] = [x for x in facts["soil"]["units"] if x["key"] == unit["key"]]
    assert soil["humidity"]["mean"] == "24.6" and soil["temp"]["mean"] == "21.3", soil
    assert soil["ec"] is None and soil["ph"] is None
    assert "88" not in str(soil)  # 41307（氮）不进报告
