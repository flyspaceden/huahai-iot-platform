"""地块底座第 2 期 Task 10：地块的真实土壤读数能经报告取数链路读出来——生产进程的任务身份
（task_scopes.execute）下入队、领取，再跑 ai_report_worker._extract（内部经 farm.ai_report_context /
farm.ai_report_channel_rows）；快照的 soil 块有这块地的土壤湿度和温度，探头换算的氮（41307）不进报告。

前提：本机专用测试库，已执行 097、098、099。造数照 test_insurer_field_postgres：合成土壤盒子 + 测点显式绑定
到地块 + 直接写 iot.channel_ingest（field_scene.soil_probe），读数落在已结束的一期（到北京时间昨天）里。
名称都是随机假值。"""

from datetime import datetime, timedelta

from field_scene import make_field, soil_probe
from insurer_scene import grant, ins, platform, scene  # noqa: F401
from soil_lab_scene import R, soil_lab

from huahai_iot_farm import ai_report_worker, quality_reports, soil_nutrient_reads, task_scopes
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


def _extract_as_task(ins, start, end, grant_id, extra=None):  # noqa: F811
    """生产进程的任务身份下入队、领取、取数；extra(tx) 给了就在同一个任务身份的只读事务里再跑一次。"""
    with platform() as c:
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
        got = ai_report_worker._extract(service, actor, company, job, lambda: None)
        return got, (task(extra, read_only=True) if extra else None)

    return task_scopes.execute(service, {"organization_id": ins.org, "station_id": None}, operation)


def test_lab_values_and_undated_count_under_the_report_task_identity(ins):  # noqa: F811
    """三期 Task 8：报告的任务身份看得到地块的化验单——latest 取到期末以前最近一份有日期的；
    undated_count 只数没填日期、认得出氮磷钾的那份（有日期的、认不出的都不算）。"""
    today = datetime.now(LOCAL).date()
    start, end = today - timedelta(days=20), today - timedelta(days=1)
    field = make_field(ins, crop="lychee")
    soil_probe(ins, field, {41302: "24.6"}, minutes_ago=36 * 60)
    dated = soil_lab(ins, field, sample_date=(end - timedelta(days=3)).isoformat(),
                     results=[R("碱解氮", "85"), R("有效磷", "22.5")])
    soil_lab(ins, field, sample_date=None, results=[R("速效钾", "120")])  # 没填日期：只计份数
    soil_lab(ins, field, sample_date=None, results=[R("有机质", "20", "g/kg")])  # 认不出氮磷钾：不算
    soil_lab(ins, field, sample_date=today.isoformat(), results=[R("碱解氮", "140")])  # 晚于期末：不取
    grant_id = grant(ins, [ins.station], ["PROFILE", "READINGS", "DOCUMENTS"], mode="STATIONS",
                     valid_from=start.isoformat(), insured=(start, start + timedelta(days=364)))

    def direct(tx):
        vis = quality_reports.lab_visibility_sql(tx, "d")
        latest = soil_nutrient_reads.latest(tx, field, visibility=vis, as_of=end, today=end)
        return latest, soil_nutrient_reads.undated_count(tx, [field], visibility=vis)

    got, (latest, undated) = _extract_as_task(ins, start, end, grant_id, direct)
    assert latest["available"] and latest["document_id"] == dated.document_id
    assert latest["sampled_on"] == (end - timedelta(days=3)).isoformat() and undated == 1
    facts = got["payload"]
    [unit] = [u for u in facts["units"] if u["type"] == "FIELD"]
    [soil] = [x for x in facts["soil"]["units"] if x["key"] == unit["key"]]
    assert soil["nutrients"]["sampled_on"] == latest["sampled_on"]
    assert [(i["code"], i["value"], i["grade"]) for i in soil["nutrients"]["items"]] == [
        ("N", "85", 4), ("P", "22.5", 2), ("K", None, None)]
    assert facts["soil"]["undated_lab_count"] == 1


def test_camera_category_stays_out_of_the_snapshot(ins):  # noqa: F811
    """授权勾了摄像头照片（CAMERA，148）：报告快照的种类不记 CAMERA（报告里没有摄像头那一节）；
    之后取消这一勾，保险公司照样看得到这份报告（096 要求快照种类是授权种类的子集）。"""
    from test_insurer_ai_reports_postgres import _list, regrant, seed_ready_report

    today = datetime.now(LOCAL).date()
    start, end = today - timedelta(days=20), today - timedelta(days=1)
    field = make_field(ins, crop="lychee")
    soil_probe(ins, field, {41302: "24.6"}, minutes_ago=36 * 60)
    grant_id = grant(ins, [field], ["PROFILE", "READINGS", "DOCUMENTS", "CAMERA"],
                     valid_from=start.isoformat(), insured=(start, start + timedelta(days=364)))
    got, _ = _extract_as_task(ins, start, end, grant_id)
    categories = got["payload"]["categories"]
    assert "CAMERA" not in categories and "READINGS" in categories, categories
    # 第 1 个月已由上面的入队占用，快照放进季度报告
    report = seed_ready_report(ins, grant_id, units=[field], pdf=b"%PDF-1.4 demo", kind="QUARTER",
                               categories=categories)
    regrant(ins, grant_id, [field], ["PROFILE", "READINGS", "DOCUMENTS"])  # 取消摄像头照片
    assert [r["report_id"] for g in _list(ins.client)["items"] for r in g["QUARTER"]] == [report]
