"""一台设备一个状态：盒子十种、探头三种，加盒子上的提示（不连数据库）。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import device_facts, device_state

NOW = datetime(2026, 12, 17, 4, 0, tzinfo=UTC)
PLACE = {"unit_id": "unit-1", "station_id": "station-1", "valid_from": NOW - timedelta(days=9)}
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


def session(phase="WAITING_DEVICE", *, step=None, mine=False, actor="装机员", left=HOUR):
    return device_facts.Session(uuid4(), phase, step or phase, mine, actor, NOW - HOUR, NOW + left, None)


def box(**changed):
    """一台装在塘里、一分钟前刚联系过、有探头、设置已确认的盒子。"""
    values = {
        "gateway_id": uuid4(), "name": "1号塘盒子", "version": 1, "serial_no": "SN",
        "auth_status": "ACTIVE",
        "source_type": None, "home_station_id": "station-1", "deployment": PLACE, "unit": None, "station": None,
        "retirement": None, "config": None, "config_revision": 1, "desired_revision": 1,
        "desired_created_at": NOW - HOUR, "reported_revision": 1, "reported_hash": None,
        "sync_status": "APPLIED",
        "last_observed_at": NOW - 8 * HOUR, "last_seen_at": None, "last_hello_at": NOW - MINUTE,
        "session": None, "ever_ready": True, "has_probe": True, "needs_review": False, "expected": None,
    }
    return device_facts.Box(**{**values, **changed})


def probe(age=MINUTE, *, name="溶氧探头", interval=30, enabled=True, channels=(True,), review=False,
          since=timedelta(days=9)):
    read = {"channel_id": "0", "metric_code": 41206, "unit": None, "value_text": "1", "quality": "GOOD",
            "source_type": "DEVICE"}
    return device_facts.Probe(
        device_id=uuid4(), asset_id="probe-1", name=name, gateway_id=uuid4(),
        installation={"valid_from": NOW - since}, deployment=None if review else PLACE, unit=None,
        needs_review=review, readings=[] if age is None else [{**read, "observed_at": NOW - age}],
        device={"interval_seconds": interval, "enabled": enabled,
                "channels": [{"channel_id": str(n), "enabled": on} for n, on in enumerate(channels)]},
    )


NEVER = {"last_observed_at": None, "last_hello_at": None}
BARE = {"has_probe": False, "last_observed_at": None}
NEW = {**BARE, "ever_ready": False}
OLD_SESSION = session("EXPIRED", left=-HOUR)


@pytest.mark.parametrize(
    ("facts", "probes", "state", "text"),
    [
        ({"deployment": None, "retirement": {"disposition": "SCRAPPED"}}, [], "SCRAPPED", None),
        ({**NEW, "session": session()}, [], "INSTALLING", "装机员正在装"),
        ({**NEW, "session": session("INSTALLING", mine=True)}, [], "INSTALLING", "上次做到“写入程序”"),
        # 到点了、后台还没收尾：按过期，不再说有人正在装
        ({**NEW, "session": session(left=-MINUTE)}, [], "INSTALLING", "上次做到“连上网络”"),
        ({"auth_status": "QUARANTINED"}, [probe()], "ACCESS_STOPPED", "平台停了这台盒子的接入，数据进不来"),
        ({"deployment": None}, [], "NOT_INSTALLED", None),
        ({"last_hello_at": NOW - 7 * HOUR}, [probe(8 * HOUR)], "OFFLINE", "7 小时没有联系，先看电源和网络"),
        (NEVER, [probe(None)], "OFFLINE", "从来没有联系过，先看电源和网络"),
        ({"last_hello_at": NOW - 3 * HOUR}, [probe(8 * HOUR)], "DELAYED",
         "3 小时没有联系"),
        # 凭据到期：不叫人去看电源；按塘成员拿不到到期时间，也不说是凭据
        ({"last_hello_at": NOW - 7 * HOUR, "credential_state": "EXPIRED", "credential_expires_at": NOW - 8 * HOUR},
         [probe(8 * HOUR)], "ACCESS_STOPPED", "接入凭据已到期，平台不收数据"),
        ({"last_hello_at": NOW - 7 * HOUR, "credential_state": "EXPIRED"}, [probe(8 * HOUR)], "ACCESS_STOPPED",
         "平台现在收不到这台盒子的数据"),
        # 平台撤销了接入：盒子再断电重启也连不回来，不说离线
        ({"last_hello_at": NOW - 7 * HOUR, "credential_state": "REVOKED"}, [probe(8 * HOUR)], "ACCESS_STOPPED",
         "平台停了这台盒子的接入，数据进不来"),
        # 没装完、从来没有凭据的照旧
        ({**NEW, "session": session(), "credential_state": "NONE"}, [], "INSTALLING", "装机员正在装"),
        ({"last_hello_at": NOW - 7 * HOUR, "credential_state": "NONE"}, [probe(8 * HOUR)], "OFFLINE",
         "7 小时没有联系，先看电源和网络"),
        ({"deployment": None, "credential_state": "REVOKED"}, [], "NOT_INSTALLED", None),
        # 装成过的盒子，后来又取消或过期一次：按联系时间说，不再是“安装中”
        ({**BARE, "session": OLD_SESSION}, [], "NO_PROBE", "盒子已上线，还没有探头"),
        ({**BARE, "session": session("CANCELLED"), "last_hello_at": NOW - 7 * HOUR}, [], "OFFLINE",
         "7 小时没有联系，先看电源和网络"),
        # 没装完就拆回：接入已经结束的算没装，还在进行的仍是安装中；装回塘里又变回安装中
        ({**NEW, "deployment": None, "session": OLD_SESSION}, [], "NOT_INSTALLED", None),
        ({**NEW, "deployment": None, "session": session()}, [], "INSTALLING", "装机员正在装"),
        ({**NEW, "session": OLD_SESSION}, [], "INSTALLING", None),
        (BARE, [], "NO_PROBE", "盒子已上线，还没有探头"),
        # 待核对的探头按塘成员拿不到，只有盒子上的标记
        ({"needs_review": True}, [], "NEEDS_REVIEW", "安装记录对不上"),
        # 盒子有联系、探头全没读数：不是离线
        ({}, [probe(None)], "PROBE_NO_DATA", "溶氧探头没有读数"),
        ({}, [probe(2 * HOUR), probe(None, name="土壤探头")], "PROBE_NO_DATA", "溶氧探头等 2 只没有读数"),
        ({}, [probe()], "NORMAL", None),
        # 正在出数，旧的过期会话不算“安装中”
        ({"last_observed_at": NOW, "session": OLD_SESSION}, [probe()], "NORMAL", None),
        # 30 分钟读一次的探头，80 分钟没读数还在门槛内
        ({}, [probe(80 * MINUTE, interval=1800)], "NORMAL", None),
        # 刚装上、还没到第一次读数：从装上那时算起，过了门槛才算没数据
        ({}, [probe(None, since=MINUTE)], "NORMAL", "溶氧探头还没有读数"),
        ({}, [probe(None, since=31 * MINUTE)], "PROBE_NO_DATA", "溶氧探头没有读数"),
        # 停用的探头不算没数据：探头级关了，或通道全关
        ({}, [probe(None, enabled=False), probe(None, channels=(False, False))], "NORMAL", None),
    ],
)
def test_box_state(facts, probes, state, text):
    found = device_state.box_state(box(**facts), probes, NOW)
    assert (found["state"], found["state_text"]) == (state, text)
    label, action = device_state.BOX_STATES[state]
    assert (found["state_label"], found["next_action"]) == (label, action)
    assert found["attention"] is (state not in {"SCRAPPED", "NOT_INSTALLED", "NORMAL"})
    assert found["next_device_id"] == (str(probes[0].device_id) if state == "PROBE_NO_DATA" else None)


@pytest.mark.parametrize(
    ("facts", "text"),
    [
        # 按东八区写日期
        ({"credential_state": "EXPIRING", "credential_expires_at": datetime(2026, 12, 31, 18, tzinfo=UTC)},
         "接入凭据 1 月 1 日到期"),
        ({"credential_state": "EXPIRING"}, None),  # 按塘成员没有到期时间
        ({"credential_state": "OK", "credential_expires_at": NOW + timedelta(days=300)}, None),
        ({"credential_state": "REVOKED", "auth_status": "REVOKED"}, None),
        # 拆回没装的，状态那句不说，在这里提醒；装着的由状态说
        ({"credential_state": "EXPIRED", "credential_expires_at": NOW - HOUR, "deployment": None},
         "接入凭据已到期，平台不收数据"),
        ({"credential_state": "EXPIRED", "credential_expires_at": NOW - HOUR}, None),
    ],
)
def test_credential_notice(facts, text):
    found = device_state.credential_notice(box(**facts), [probe()], NOW)
    assert (found and found["text"]) == text


@pytest.mark.parametrize(
    ("made", "state", "text", "attention"),
    [
        (probe(), "NORMAL", None, False),
        (probe(31 * MINUTE), "NO_DATA", "31 分钟没有读数", True),
        (probe(None, since=MINUTE), "NORMAL", "还没有读数", False),
        (probe(80 * MINUTE, interval=1800), "NORMAL", None, False),
        (probe(None, enabled=False), "DISABLED", None, False),
        (probe(review=True), "NORMAL", "安装记录对不上", True),
    ],
)
def test_probe_state(made, state, text, attention):
    found = device_state.probe_state(made, NOW)
    assert (found["state"], found["state_text"], found["attention"]) == (state, text, attention)


@pytest.mark.parametrize(
    ("facts", "made", "state", "label"),
    [
        ({"deployment": None}, probe(), "NOT_INSTALLED", "没装"),
        ({"deployment": None, "retirement": {"disposition": "SCRAPPED"}}, probe(), "SCRAPPED", "已报废"),
        ({"deployment": None}, probe(enabled=False), "DISABLED", "已停用"),
        ({"deployment": None}, probe(review=True), "NORMAL", "正常"),
        ({}, probe(), "NORMAL", "正常"),
    ],
)
def test_probe_follows_a_box_that_is_not_installed(facts, made, state, label):
    if "deployment" in facts:
        made = replace(made, deployment=None)
    found = device_state.probe_state(made, NOW, box(**facts))
    assert (found["state"], found["state_label"]) == (state, label)
    if not made.needs_review:
        assert (found["state_text"], found["next_action"], found["attention"]) == (None, None, False)


WAITING = {"desired_revision": 2, "sync_status": "WAITING_DEVICE", "desired_created_at": NOW - 11 * MINUTE}


@pytest.mark.parametrize(
    ("facts", "unsaved", "codes"),
    [
        ({}, False, []),
        (WAITING, False, ["SETTINGS_PENDING"]),
        ({**WAITING, "desired_created_at": NOW - 9 * MINUTE}, False, []),
        ({**WAITING, "sync_status": "FAILED"}, False, ["SETTINGS_REJECTED"]),
        ({}, True, ["SETTINGS_UNSAVED"]),
        # 离线时不提示，免得盖过真正要做的事
        ({**WAITING, "last_hello_at": NOW - 7 * HOUR}, True, []),
    ],
)
def test_settings_notices(facts, unsaved, codes):
    made = box(**facts)
    notices = device_state.notices(made, [probe()], NOW, unsaved=unsaved)
    assert [n["code"] for n in notices] == codes
    assert [n["action"] for n in notices] == [None if c == "SETTINGS_PENDING" else "RESEND" for c in codes]
    if codes:
        found = device_state.box_state(made, [probe()], NOW, shown_notices=notices)
        assert (found["state"], found["attention"]) == ("NORMAL", True)


def test_readings_hide_bad_values_and_mark_reference():
    made = probe(channels=(True, True, True, False))
    for channel, key in zip(made.device["channels"], ("do", "temp", "n", "p"), strict=True):
        channel["channel_key"] = key
    codes = {"do": 41206, "temp": 41201, "n": 41307, "p": 41308}
    made.device["template"] = {"outputs": [
        {"channel_key": key, "metric_code": code, "unit": "u"} for key, code in codes.items()]}
    made.readings = [
        {"channel_id": str(n), "metric_code": code, "unit": "u", "value_text": value, "quality": quality,
         "source_type": "DEVICE", "observed_at": NOW}
        for n, (code, value, quality) in enumerate(
            [(41206, "5.2", "GOOD"), (41201, "99", "BAD"), (41307, "0", "GOOD"), (41308, "3", "GOOD")])
    ]
    shown = device_state.probe_readings(made)
    assert [(r["value"], r["reference"]) for r in shown] == [(5.2, False), (None, False), (None, True)]
    assert shown[2]["label"] == "氮（参考值）" and shown[1]["observed_at"] == NOW
