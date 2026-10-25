"""显式独立本机 TDengine：真实写入、重放及塘级投影，不连接现场设备。"""

# ruff: noqa: F401,F811 -- 只在完整隔离检查后解析既有场景fixture。
import base64
import json
import os
import re
import stat
import subprocess
from dataclasses import replace
from pathlib import Path
from urllib import error, parse, request
from uuid import uuid4

import pytest
from psycopg.conninfo import conninfo_to_dict
from test_sensor_initialization_postgres import (
    PREFIX,
    admin_connection_file,
    command_headers,
    create_and_save,
    data,
    enqueue,
    guarded_connections,
    iam_client,
    isolated_scene,
    maps_scene,
    offered,
    restricted,
    setup_sensor_initial_scene,
)

from huahai_iot.database import RestResponse, TDengineWriteError, _timestamp_ms
from huahai_iot.mqtt_v2 import crc16
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, ChannelTDWriter, process_channel_once
from huahai_iot_admin import screen_ponds
from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.repository import FarmError

IMAGE_ID = "sha256:bc586207f2d20742a21198da05ecffe070dde98c2e784cb10b592fa9113fd089"
MANIFEST_KEYS = {
    "schema",
    "endpoint",
    "database",
    "username",
    "password_file",
    "container_id",
    "image_id",
    "container_labels",
    "postgres_database",
    "volume_names",
    "network_name",
}


def private_file(path, *, maximum=65536):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("隔离配置必须使用绝对路径")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("隔离配置必须是本人0600普通文件")
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("隔离配置过大")
    return raw


def validate_manifest(value):
    if not isinstance(value, dict) or set(value) != MANIFEST_KEYS:
        raise ValueError("隔离清单字段不完整")
    if value["schema"] != "HUAI_TD_ACCEPTANCE_V1" or value["username"] != "root":
        raise ValueError("隔离清单版本或身份不符")
    endpoint = parse.urlsplit(value["endpoint"])
    if (
        endpoint.scheme != "http"
        or endpoint.hostname != "127.0.0.1"
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.path
        or endpoint.query
        or endpoint.fragment
        or not endpoint.port
        or not 1024 <= endpoint.port <= 65535
    ):
        raise ValueError("只允许显式本机独立HTTP端口")
    match = re.fullmatch(r"channels_accept_([0-9a-f]{12})", value["database"])
    if not match or not re.fullmatch(
        r"huahai_farm_audit_pond_context_[0-9a-f]{10}", value["postgres_database"]
    ):
        raise ValueError("只允许本轮独立数据库")
    suffix = match.group(1)
    if value["container_labels"] != {
        "huahai.local.acceptance": "pond-tdengine",
        "huahai.local.run": suffix,
    }:
        raise ValueError("独立容器标签不符")
    if value["image_id"] != IMAGE_ID or not re.fullmatch(r"[0-9a-f]{64}", value["container_id"]):
        raise ValueError("隔离镜像或容器身份不符")
    volumes = value["volume_names"]
    if (
        not isinstance(volumes, list)
        or len(volumes) != 2
        or len(set(volumes)) != 2
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or suffix not in name
            for name in volumes
        )
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", value["network_name"])
        or suffix not in value["network_name"]
        or not Path(value["password_file"]).is_absolute()
    ):
        raise ValueError("独立卷或网络身份不符")
    return value


def docker_metadata(kind, identifier, fields):
    template = "{" + ",".join('"' + key + '":{{json ' + field + "}}" for key, field in fields.items()) + "}"
    result = subprocess.run(
        ["docker", "inspect", "--type", kind, "--format", template, identifier],
        capture_output=True,
        timeout=10,
        check=False,
    )
    if result.returncode:
        raise ValueError("无法核验独立容器元数据")
    return json.loads(result.stdout)


def local_docker_context():
    if any(
        os.environ.get(name)
        for name in (
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "DOCKER_TLS_VERIFY",
            "DOCKER_CERT_PATH",
        )
    ):
        raise ValueError("禁止Docker连接环境覆盖")
    current = (
        subprocess.run(
            ["docker", "context", "show"],
            capture_output=True,
            timeout=10,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    if not current or "\n" in current:
        raise ValueError("Docker上下文无效")
    result = subprocess.run(
        ["docker", "context", "inspect", current, "--format", "{{json .Endpoints.docker.Host}}"],
        capture_output=True,
        timeout=10,
        check=True,
    )
    endpoint = parse.urlsplit(json.loads(result.stdout))
    if (
        endpoint.scheme != "unix"
        or endpoint.netloc
        or not endpoint.path.startswith("/")
        or endpoint.query
        or endpoint.fragment
        or not stat.S_ISSOCK(Path(endpoint.path).stat().st_mode)
    ):
        raise ValueError("只允许本机Docker socket")


def validate_container(value):
    local_docker_context()
    labels = value["container_labels"]
    container = docker_metadata(
        "container",
        value["container_id"],
        {
            "id": ".Id",
            "image_id": ".Image",
            "running": ".State.Running",
            "labels": ".Config.Labels",
            "ports": ".NetworkSettings.Ports",
            "networks": ".NetworkSettings.Networks",
            "mounts": ".Mounts",
            "host_mounts": ".HostConfig.Mounts",
            "network_mode": ".HostConfig.NetworkMode",
        },
    )
    port = str(parse.urlsplit(value["endpoint"]).port)
    assert container["id"] == value["container_id"] and container["image_id"] == IMAGE_ID
    assert container["running"] is True and container["network_mode"] != "host"
    assert all(container["labels"].get(key) == item for key, item in labels.items())
    assert {key: item for key, item in container["ports"].items() if item} == {
        "6041/tcp": [{"HostIp": "127.0.0.1", "HostPort": port}],
    }
    assert set(container["networks"]) == {value["network_name"]}
    assert {
        (item["Name"], item["Destination"]) for item in container["mounts"] if item["Type"] == "volume"
    } == {
        (value["volume_names"][0], "/var/lib/taos"),
        (value["volume_names"][1], "/var/log/taos"),
    }
    binds = [item for item in container["mounts"] if item["Type"] == "bind"]
    assert len(container["mounts"]) == 3 and len(binds) == 1
    host_binds = [item for item in container["host_mounts"] if item["Type"] == "bind"]
    assert len(container["host_mounts"]) == 3 and len(host_binds) == 1
    # Docker Desktop仅允许这一个精确的本机路径翻译，不接受任意挂载前缀。
    assert binds[0]["Source"] in {value["password_file"], "/host_mnt" + value["password_file"]}
    assert host_binds[0]["Source"] == binds[0]["Source"]
    assert host_binds[0]["Target"] == "/run/secrets/tdengine_root_password"
    assert host_binds[0]["ReadOnly"] is True
    assert binds[0]["Destination"] == "/run/secrets/tdengine_root_password" and binds[0]["RW"] is False
    image = docker_metadata("image", IMAGE_ID, {"id": ".Id", "arch": ".Architecture", "os": ".Os"})
    assert image == {"id": IMAGE_ID, "arch": "arm64", "os": "linux"}
    network = docker_metadata(
        "network",
        value["network_name"],
        {
            "name": ".Name",
            "internal": ".Internal",
            "labels": ".Labels",
            "containers": ".Containers",
        },
    )
    # 本机Docker内部网络不发布host端口，改用独占bridge和仅回环端口。
    assert network["name"] == value["network_name"] and network["internal"] is False
    assert set(network["containers"]) == {value["container_id"]}
    assert all(network["labels"].get(key) == item for key, item in labels.items())
    for name in value["volume_names"]:
        volume = docker_metadata("volume", name, {"name": ".Name", "labels": ".Labels"})
        assert volume["name"] == name and all(
            volume["labels"].get(key) == item for key, item in labels.items()
        )


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise error.HTTPError(req.full_url, code, "禁止跳转", headers, fp)


class LocalTD:
    def __init__(self, value, password):
        self.database = value["database"]
        self.endpoint = value["endpoint"]
        self._password = password
        self.url = self.endpoint + "/rest/sql/" + self.database
        self.opener = request.build_opener(request.ProxyHandler({}), NoRedirect())

    def post(self, url, body, *, headers, auth, timeout):
        if url != self.url or not auth or auth[0] != "root":
            raise ValueError("SQL仅允许本轮独立库")
        headers = dict(headers)
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(auth).encode()).decode()
        req = request.Request(url, data=body, headers=headers, method="POST")
        try:
            with self.opener.open(req, timeout=timeout) as response:
                return RestResponse(int(response.status), response.read(4 * 1024 * 1024))
        except error.HTTPError as exc:
            return RestResponse(exc.code, exc.read(2048))
        except error.URLError as exc:
            raise TDengineWriteError("本机TDengine请求失败", retryable=True) from exc

    def writer(self, *, wrong_password=False):
        return ChannelTDWriter(
            self.endpoint,
            transport=self,
            database=self.database,
            auth=("root", "invalid-" + uuid4().hex if wrong_password else self._password),
        )

    def sql(self, statement):
        response = self.post(
            self.url,
            statement.encode(),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            auth=("root", self._password),
            timeout=10,
        )
        result = json.loads(response.body)
        assert response.status_code == 200 and result.get("code") == 0, "本机TDengine SQL未成功"
        return result

    def rows(self, gateway):
        assert re.fullmatch(r"[0-9a-f-]{36}", gateway)
        fields = (
            "storage_ts,observed_at_ms,`value`,message_id,node_id,metric_code,source_type,quality,"
            "config_epoch,config_revision,raw_frame_hex,unit,channel_id,binding_revision,station_id,"
            "gateway_id,asset_id,point_id"
        )
        result = self.sql(
            f"SELECT {fields} FROM telemetry_channels WHERE gateway_id='{gateway}' ORDER BY storage_ts"
        )
        names = [item[0] for item in result["column_meta"]]
        return [dict(zip(names, item, strict=True)) for item in result["data"]]


@pytest.fixture
def real_td(request):
    path = os.environ.get("HUAI_CHANNEL_TD_ACCEPTANCE_MANIFEST")
    if not path:
        pytest.skip("仅显式本轮独立PG与TDengine清单")
    value = validate_manifest(json.loads(private_file(path)))
    assert not os.environ.get("PGSERVICE") and os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    for name, role in [
        ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "postgres"),
        ("HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE", "huahai_farm_runtime"),
        ("HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE", "huahai_admin_login"),
    ]:
        info = conninfo_to_dict(private_file(os.environ[name]).decode().strip())
        assert info.get("dbname") == value["postgres_database"] and info.get("user") == role
        assert info.get("host") == "127.0.0.1" and info.get("port") == "55461"
        assert not info.get("service") and info.get("hostaddr") in {None, "127.0.0.1"}
    password = private_file(value["password_file"], maximum=256).decode().strip()
    assert 8 <= len(password) <= 256 and not any(char in password for char in "\r\n\x00")
    validate_container(value)
    td = LocalTD(value, password)
    assert td.sql("SELECT server_version() AS version")["data"] == [["3.4.1.6.community"]]
    assert td.sql("SELECT count(*) FROM telemetry_channels")["data"][0][0] >= 0
    return td


@pytest.fixture
def td_scene(real_td, request):
    guarded_connections()
    scene = setup_sensor_initial_scene(
        request.getfixturevalue("maps_scene"), admin_dsn=admin_connection_file()
    )
    with scene.s.owner() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM iot.channel_ingest WHERE state IN('QUEUED','RETRY','PROCESSING')"
            ).fetchone()[0]
            == 0
        )
    try:
        yield scene, real_td
    finally:
        scene.client.close()


def stored_row(scene, event):
    with scene.s.owner() as connection:
        row = connection.execute(
            "SELECT state,frozen,stream_key,storage_ts_ms,canonical_payload "
            "FROM iot.channel_ingest WHERE event_id=%s",
            (event,),
        ).fetchone()
    return dict(
        zip(("state", "frozen", "stream_key", "storage_ts_ms", "canonical_payload"), row, strict=True)
    )


def job(scene, task):
    return data(
        scene.client.get(PREFIX + f"/sensor-initializations/{task}", params={"unit_id": scene.ids["unit"]})
    )


def worker(scene):
    return ChannelMQTTStore(restricted(scene, "huahai_worker"), authorize_offer=lambda *_: False)


def retry_lease(scene, event, state):
    # 仅推进本次合成故障行的重试时钟；不改状态、STORED或完成证据。
    with scene.s.owner() as connection:
        assert connection.execute(
            "UPDATE iot.channel_ingest SET lease_until=clock_timestamp()-interval '1 second' "
            "WHERE event_id=%s AND gateway_id=%s AND state=%s RETURNING event_id",
            (event, scene.ids["gateway"], state),
        ).fetchone()


def assert_td_matches(td_row, pg_row):
    frozen = pg_row["frozen"]
    assert _timestamp_ms(td_row["storage_ts"], "storage_ts") == pg_row["storage_ts_ms"]
    for name in (
        "observed_at_ms",
        "value",
        "message_id",
        "node_id",
        "metric_code",
        "source_type",
        "quality",
        "config_epoch",
        "config_revision",
        "raw_frame_hex",
        "unit",
        "channel_id",
        "binding_revision",
        "station_id",
        "gateway_id",
        "asset_id",
        "point_id",
    ):
        assert td_row[name] == frozen[name], name
    assert frozen["source_type"] == "TEST_GENERATOR" and frozen["quality"] == "SUSPECT"
    assert frozen["calibration_state"] == "UNVERIFIED" and frozen["control_eligible"] is False
    assert frozen["collection_provenance"]["basis"] == "REGISTERED_PLAN"
    assert frozen["collection_provenance"]["control_eligible"] is False


def test_real_td_failure_keeps_retry_and_initial_configuration_editable(td_scene):
    scene, td = td_scene
    task, _, _, _ = create_and_save(scene)
    dispatch, target, ack = offered(scene)
    assert dispatch.record_ack(ack).advanced
    event = enqueue(scene, dispatch, target)
    with pytest.raises(TDengineWriteError):
        process_channel_once(worker(scene), td.writer(wrong_password=True))
    assert stored_row(scene, event)["state"] == "RETRY"
    assert td.rows(scene.ids["gateway"]) == []
    assert job(scene, task)["can_edit"] is True and job(scene, task)["phase"] == "CONFIGURED"
    retry_lease(scene, event, "RETRY")
    assert process_channel_once(worker(scene), td.writer())
    assert_td_matches(td.rows(scene.ids["gateway"])[0], stored_row(scene, event))
    assert job(scene, task)["phase"] == "COMPLETE" and job(scene, task)["can_edit"] is False


def test_real_td_write_before_pg_completion_replays_without_duplicate_or_early_complete(td_scene):
    scene, td = td_scene
    task, _, _, _ = create_and_save(scene)
    dispatch, target, ack = offered(scene)
    assert dispatch.record_ack(ack).advanced
    event = enqueue(scene, dispatch, target)
    store = worker(scene)

    class CompletionFailure:
        claim = store.claim

        def complete(self, claimed, *, stored):
            assert stored is True and claimed["event_id"] == event
            raise RuntimeError("本地合成PG完成前中断")

    with pytest.raises(RuntimeError, match="本地合成PG完成前中断"):
        process_channel_once(CompletionFailure(), td.writer())
    pending = stored_row(scene, event)
    assert pending["state"] == "PROCESSING" and len(td.rows(scene.ids["gateway"])) == 1
    assert_td_matches(td.rows(scene.ids["gateway"])[0], pending)
    assert job(scene, task)["can_edit"] is True and job(scene, task)["acceptance"]["valid_sample"] is False
    retry_lease(scene, event, "PROCESSING")
    assert process_channel_once(store, td.writer())
    completed = stored_row(scene, event)
    assert completed["state"] == "STORED" and completed["storage_ts_ms"] == pending["storage_ts_ms"]
    assert len(td.rows(scene.ids["gateway"])) == 1
    assert job(scene, task)["phase"] == "COMPLETE" and job(scene, task)["can_edit"] is False


def test_real_td_equal_observation_times_preserve_sources_and_authorized_pond_projection(td_scene):
    scene, td = td_scene
    task, _, _, saved = create_and_save(scene)
    first_dispatch, first_target, first_ack = offered(scene)
    assert first_target.revision == 1 and first_dispatch.record_ack(first_ack).advanced
    pending = job(scene, task)
    assert pending["phase"] == "CONFIGURED" and pending["can_edit"] is True
    assert pending["acceptance"]["accepted_ack"] is True and pending["acceptance"]["valid_sample"] is False
    creation = {
        "unit_id": scene.ids["unit"],
        "gateway_id": scene.ids["gateway"],
        "point_id": scene.ids["point"],
        "name": "同刻独立第二探头",
        "template_id": scene.template.template_id,
        "template_version": 1,
    }
    second = data(
        scene.client.post(
            PREFIX + "/sensor-initializations",
            json=creation,
            headers=command_headers(scene, PREFIX + "/sensor-initializations", creation, "td-second-create"),
        ),
        201,
    )
    second_task = second["initialization_id"]
    settings = {
        "unit_id": scene.ids["unit"],
        "expected_task_version": 1,
        "expected_revision": 1,
        "bus_id": "rs485-1",
        "modbus_address": 2,
        "interval_seconds": 30,
        "enabled_channel_keys": ["oxygen"],
    }
    route = PREFIX + f"/sensor-initializations/{second_task}/save"
    data(
        scene.client.post(
            route, json=settings, headers=command_headers(scene, route, settings, "td-second-save")
        )
    )
    dispatch, target, ack = offered(scene)
    assert target.revision == 2 and ack.control_epoch == first_ack.control_epoch == 1
    assert ack.nonce == first_ack.nonce and ack.boot_id == first_ack.boot_id
    assert ack.offer_seq > first_ack.offer_seq
    ack = replace(ack, ack_seq=first_ack.ack_seq + 1)
    assert dispatch.record_ack(ack).advanced
    first = enqueue(scene, dispatch, target, asset_id=saved["job"]["asset_id"])
    raw = json.loads(stored_row(scene, first)["canonical_payload"])
    device = next(
        item for item in json.loads(target.payload)["devices"] if item["asset_id"] == second["asset_id"]
    )
    channel = device["channels"][0]
    raw["message_id"] = uuid4().hex
    raw["payload"].update(
        channel_id=channel["channel_id"], binding_revision=channel["binding_revision"], value=6.0
    )
    frame = bytes([device["modbus_address"], 3, 2, 0, 60])
    raw["payload"]["raw_frame_hex"] = (frame + crc16(frame)).hex()
    ingress = ChannelMQTTStore(restricted(scene, "huahai_mqtt"), authorize_offer=dispatch.authorize_offer)
    receipt = ingress.accept_raw(f"huahai/v1/devices/{target.node}/telemetry", json.dumps(raw).encode())
    second_event = receipt["trace_id"]
    assert receipt["status"] == "QUEUED"
    assert process_channel_once(worker(scene), td.writer()) and process_channel_once(
        worker(scene), td.writer()
    )
    td_rows = td.rows(scene.ids["gateway"])
    assert len(td_rows) == 2 and {item["value"] for item in td_rows} == {5.0, 6.0}
    assert len({item["observed_at_ms"] for item in td_rows}) == 1
    assert len({item["channel_id"] for item in td_rows}) == len({item["asset_id"] for item in td_rows}) == 2
    by_message = {item["message_id"]: item for item in td_rows}
    for event in (first, second_event):
        pg_row = stored_row(scene, event)
        assert pg_row["state"] == "STORED"
        assert_td_matches(by_message[pg_row["frozen"]["message_id"]], pg_row)
    assert job(scene, task)["phase"] == job(scene, second_task)["phase"] == "COMPLETE"
    duplicate = ingress.accept_raw(f"huahai/v1/devices/{target.node}/telemetry", json.dumps(raw).encode())
    assert duplicate["status"] == "STORED" and duplicate["trace_id"] == second_event
    assert (
        process_channel_once(worker(scene), td.writer()) is False and len(td.rows(scene.ids["gateway"])) == 2
    )

    s = scene.s
    s.service.iot_reader = FarmIotReader(s.runtime)
    snapshot = data(s.admin.get(s.base + "/units/" + scene.ids["unit"] + "/iot/snapshot"))
    assert (
        snapshot["storage_source"] == "CHANNEL_DURABLE_PROJECTION" and snapshot["tdengine_queried"] is False
    )
    assert snapshot["unit_id"] == scene.ids["unit"] and snapshot["station_id"] == scene.ids["base"]
    assert {item["channel_id"] for item in snapshot["items"]} == {item["channel_id"] for item in td_rows}
    actor = {"user_id": s.ids["user"], "organization_id": s.ids["org"]}
    screen_rows = s.service.run(
        actor, s.ids["org"], lambda tx: screen_ponds._telemetry(tx, tx.resource("unit", scene.ids["unit"]))
    )
    assert {item["unit_id"] for item in screen_rows} == {scene.ids["unit"]}
    for items in (snapshot["items"], screen_rows):
        assert len(items) == 2
        for item in items:
            original = item["original"]
            td_row = next(row for row in td_rows if row["channel_id"] == item["channel_id"])
            assert float(original["value_text"]) == td_row["value"]
            assert original["source_type"] == "TEST_GENERATOR" and original["quality"] == "SUSPECT"
            assert original["calibration_state"] == "UNVERIFIED" and original["control_eligible"] is False
            assert item["station_id"] == scene.ids["base"]
    denied = scene.client.get(
        PREFIX + "/telemetry/latest", params={"station_id": scene.ids["base"], "unit_id": scene.ids["unit"]}
    )
    assert denied.status_code == 403
    assert s.peer.get(s.base + "/units/" + scene.ids["unit"] + "/iot/snapshot").status_code == 404
    assert data(s.admin.get(s.base + "/units/" + s.ids["ub"] + "/iot/snapshot"))["items"] == []
    assert (
        s.admin.get(
            s.base.replace(s.ids["org"], str(uuid4())) + "/units/" + scene.ids["unit"] + "/iot/snapshot"
        ).status_code
        == 403
    )
    # 仅本轮新账号增加读取动作；保留此前403反例，不变更原角色或其他人的权限。
    with s.owner() as connection:
        before = connection.execute(
            "SELECT grants FROM iam.function_permission_sets WHERE user_id=%s AND organization_id=%s",
            (scene.ids["actor"], scene.ids["org"]),
        ).fetchone()[0]
        after = connection.execute(
            "UPDATE iam.function_permission_sets SET grants=(SELECT jsonb_agg(CASE WHEN "
            "g->>'permission_code'='telemetry:read' THEN jsonb_set(g,'{allowed}','true') ELSE g END) "
            "FROM jsonb_array_elements(grants) g),version=version+1,updated_at=clock_timestamp() "
            "WHERE user_id=%s AND organization_id=%s RETURNING grants",
            (scene.ids["actor"], scene.ids["org"]),
        ).fetchone()[0]
    assert [item for item in before if item["permission_code"] != "telemetry:read"] == [
        item for item in after if item["permission_code"] != "telemetry:read"
    ]
    assert next(item["allowed"] for item in before if item["permission_code"] == "telemetry:read") is False
    assert next(item["allowed"] for item in after if item["permission_code"] == "telemetry:read") is True
    data(
        scene.client.post(
            PREFIX + "/auth/login",
            json={"login_name": scene.ids["login"], "password": scene.password},
            headers={"Origin": scene.origin},
        )
    )
    pc_rows = data(
        scene.client.get(
            PREFIX + "/telemetry/latest",
            params={"station_id": scene.ids["base"], "unit_id": scene.ids["unit"]},
        )
    )
    assert len(pc_rows) == 2
    for item in pc_rows:
        td_row = next(row for row in td_rows if row["channel_id"] == item["channel_id"])
        assert float(item["original"]["value_text"]) == td_row["value"]
        assert _timestamp_ms(item["observed_at"], "observed_at") == td_row["observed_at_ms"]
        for field in (
            "gateway_id",
            "station_id",
            "asset_id",
            "point_id",
            "metric_code",
            "unit",
            "binding_revision",
            "config_revision",
        ):
            assert item[field] == td_row[field], field
        assert item["unit_id"] == scene.ids["unit"]
        assert item["sensor_id"] is None
        assert item["original"]["source_type"] == "TEST_GENERATOR"
        assert item["original"]["quality"] == "SUSPECT"
        assert item["original"]["calibration_state"] == "UNVERIFIED"
        assert item["original"]["control_eligible"] is False and item["tdengine_queried"] is False
    with s.owner() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.sensor_installation_periods WHERE gateway_id=%s",
                (scene.ids["gateway"],),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.gateway_deployment_periods WHERE gateway_id=%s",
                (scene.ids["gateway"],),
            ).fetchone()[0]
            == 0
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com:6041",
        "http://127.0.0.1:6041/other",
        "http://root:secret@127.0.0.1:6041",
        "http://127.0.0.1:6041?sql=x",
    ],
)
def test_acceptance_guard_rejects_nonlocal_or_ambiguous_endpoint(endpoint):
    with pytest.raises(ValueError, match="本机独立HTTP端口"):
        validate_manifest(
            {key: endpoint if key == "endpoint" else "" for key in MANIFEST_KEYS}
            | {"schema": "HUAI_TD_ACCEPTANCE_V1", "username": "root"}
        )


def test_acceptance_private_files_reject_symlink_and_open_permissions(tmp_path):
    path = tmp_path / "private.json"
    path.write_text("{}")
    path.chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        private_file(path)
    path.chmod(0o600)
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(OSError):
        private_file(link)
    assert private_file(path) == b"{}"


def test_acceptance_docker_context_rejects_remote_environment_before_cli(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.com:2376")
    with pytest.raises(ValueError, match="连接环境覆盖"):
        local_docker_context()
