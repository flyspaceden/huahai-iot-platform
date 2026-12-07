"""第 4 期 Task 11：地块土壤预警、基地天气预警走真实路径各一次（终验补证）。

Task 3、4 的评价器用例用 Feed 替换读数函数、并以公司负责人身份跑评价；这里两处都换成线上的真实做法：
- 地块盒子走后台正式的设备部署登记（collection_service.deploy 把盒子部署到地块、register 登记探头，
  照 test_collection_postgres.collection_scene），读数照现有用例直接写 iot.channel_ingest，
  评价器用真实读数函数（farm.overview_iot，不替换），
  证明 source_type='DEVICE'、collection_provenance=RESOLVED 这条路能出土壤预警。
  盒子本身用现有采集夹具的合法激活（activate_synthetic_gateway）代替“设备到现场连上平台”，本机没有真盒子；
- 评价用后台评价进程的任务账号（farm.runtime_task_scopes('evaluate') 选公司 → farm.ensure_runtime_task_actor
  → runtime_tasks.evaluate_once），证明任务账号能调到 farm.station_weather_rows、开出基地天气预警。
前提：本机专用测试库（已执行到 next/101）。公司名、人名、手机号都是每次随机的假值。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from field_scene import SOIL_UNITS, make_field
from insurer_scene import ins, platform  # noqa: F401
from people_scene import RUNTIME_DSN, owner, scene  # noqa: F401
from test_koi_fast_series_045_postgres import gateway, store
from weather_scene import weather_metrics, weather_rows, weather_station  # noqa: F401

from huahai_iot_farm import collection_models as cm
from huahai_iot_farm import collection_repository as crepo
from huahai_iot_farm import collection_service as collection
from huahai_iot_farm import runtime_tasks, task_scopes
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.service import FarmService

# 61 分钟里每 20 分钟左右一条（与 test_soil_alerts_postgres.SPAN 相同：国标 pH 线持续 60 分钟才开）
SPAN = [140, 120, 100, 79]


@pytest.fixture
def service(tmp_path):
    def runtime():
        connection = psycopg.connect(RUNTIME_DSN.read_text().strip())
        assert connection.info.user == "huahai_farm_runtime"
        return connection

    return FarmService(
        PostgresFarmRepository(runtime),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
    )


def farm_enabled(ins):
    """线上公司开通农事时就有 site_settings.farm_enabled_at；任务范围只挑开通过的公司，场景里补上。"""
    with owner() as c:
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp()) "
            "ON CONFLICT (station_id) DO UPDATE SET farm_enabled_at=clock_timestamp()",
            (ins.station, ins.org),
        )


def evaluate_as_task(service, org, at):
    """后台评价进程的做法：先确认这家公司在 evaluate 的任务范围里，再用任务账号跑一轮。"""
    picked, cursor = set(), None
    while True:
        rows = task_scopes.page(service, "evaluate", cursor)
        picked |= {str(r["organization_id"]) for r in rows}
        if len(rows) < task_scopes.PAGE_SIZE:
            break
        last = rows[-1]
        cursor = (last["organization_id"], last["station_id"])
    assert org in picked, "evaluate 任务范围没有选到这家公司"
    return task_scopes.execute(
        service,
        {"organization_id": org, "station_id": None},
        lambda actor, company, _station: runtime_tasks.evaluate_once(
            service, {"user_id": actor, "_independent_runtime_task": True}, company, now=at
        ),
    )


def soil_box(ins, field):
    """一个带土壤 pH 一路的盒子，走正式的设备部署登记：部署到这块地 + 登记探头（公司负责人操作）。
    返回 (gateway_id, 配置)。"""
    now = datetime.now(UTC).replace(microsecond=0)
    with platform() as c:
        gw, configs = gateway(
            c,
            None,
            ins.station,
            ins.admin,
            "fa" + uuid4().hex[:6],
            "do-" + uuid4().hex[:6],
            [(1, str(uuid4()), now - timedelta(days=3))],
            extra=[("ph-" + uuid4().hex[:6], "ph", 41304, SOIL_UNITS[41304])],
        )
    config = configs[1]["config"]
    user, org = UUID(ins.s.ids.people["超管"]), UUID(ins.org)

    def run(callback):
        return ins.repository().run(user, org, callback)

    def command(model, **values):
        expected = run(lambda tx: crepo.expected(tx, {("GATEWAY", gw)}))
        return model(client_command_id=uuid4(), reason="本机联调", expected=expected, **values)

    when = now - timedelta(days=2)
    moved = run(
        lambda tx: collection.deploy(
            tx, gw, command(cm.DeploymentMove, target_unit_id=field, occurred_at=when)
        )
    )
    assert moved["control"][gw]["confirmation_snapshot"]["unit_id"] == field
    run(
        lambda tx: collection.register(
            tx,
            command(
                cm.SensorRegistration,
                gateway_id=gw,
                config_revision=1,
                technical_asset_id=config["devices"][0]["asset_id"],
                occurred_at=when,
                name="地块土壤探头",
            ),
        )
    )
    return gw, config


def test_formally_deployed_field_box_real_readings_open_soil_alert(ins, service):
    farm_enabled(ins)
    field = make_field(ins, crop="longan")
    gw, config = soil_box(ins, field)
    base = datetime.now(UTC).replace(second=0, microsecond=0)
    for minutes_ago in SPAN:
        at = base - timedelta(minutes=minutes_ago)
        with platform() as c:
            store(c, gw, ins.station, config, 1, at, "4.4", channel=1, metric_name="土壤pH")
        evaluate_as_task(service, ins.org, at + timedelta(seconds=10))
    with owner() as c:
        [alert] = c.execute(
            "SELECT * FROM farm.alerts WHERE organization_id=%s AND unit_id=%s AND condition='ACTIVE'",
            (ins.org, field),
        ).fetchall()
    assert (alert["kind"], alert["metric_code"], str(alert["gateway_id"])) == ("WATER", 41304, gw)
    assert alert["threshold_text"] == "低于 4.5（中度及以上酸化，参照 HJ 964-2018）"


def test_task_account_evaluates_base_weather(ins, service, weather_metrics):
    farm_enabled(ins)
    make_field(ins, crop="agarwood")
    weather_station(ins)
    weather_rows(ins, 41117, [(600, "0.0"), (300, "30.0"), (60, "52.0")])
    at = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=5)
    counts = evaluate_as_task(service, ins.org, at)
    assert counts["weather_opened"] == 1
    with owner() as c:
        [alert] = c.execute(
            "SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='WEATHER' AND condition='ACTIVE'",
            (ins.org,),
        ).fetchall()
    assert alert["hazard"] == "RAIN" and alert["unit_id"] is None and str(alert["station_id"]) == ins.station
