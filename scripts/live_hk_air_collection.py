"""Normal admin workflow for the field-verified HK air probe at address 04.

No hardware address writes, identity changes, quality upgrades or direct DB DML.
Default validates the candidate locally. Explicit actions retain source evidence,
publish an immutable model, and append two channels without changing old probes.
"""

import argparse
import contextlib
import hashlib
import json
import time
import urllib.error
from uuid import NAMESPACE_URL, uuid5

from huahai_iot_admin.sensor_catalog import (
    TemplateDraftInput,
    template_sha256,
    validate_draft_for_publish,
    validate_sample_frame,
)
from live_hk_gateway_step import Admin, GATEWAY

ORG = "00000000-0000-0000-0000-000000000001"
STATION = "8a8f96a4-ca51-409a-8ac2-418db39b3785"
POINT = "f53a4fe5-2b0d-47c9-b52f-09c98ea11b18"
DOCUMENT = "664af298-7f8e-44ea-abc1-22dac7b6ef8b"
TEMPLATE = "38a03894-5ca9-4221-82c1-09734b08c797"
PROBE = "41c0c65a-b924-4eaa-9993-d9f4c4afbbea"
RAW = "04030841d9e2b242702deeae0d"
SOURCE = "sensor-document:" + DOCUMENT
BLOCK = "air-th-float"
KEY = "hk-air-factory-f32-20261009-v1"


def identity(label):
    return str(uuid5(NAMESPACE_URL, "huahai:hk-air:" + GATEWAY + ":" + label))


def candidate():
    return {
        "template_id": TEMPLATE, "version": 1, "source_ref": SOURCE,
        "blocks": [{"block_id": BLOCK, "function": 3, "start": 2, "count": 4}],
        "outputs": [
            {"channel_key": key, "metric_code": metric, "unit": unit,
             "block_id": BLOCK, "register_offset": offset, "data_type": "f32",
             "byte_order": "ABCD", "scale": 1.0, "offset": 0.0,
             "reject_negative": reject}
            for key, metric, unit, offset, reject in (
                ("air_temperature", 41101, "℃", 0, False),
                ("relative_humidity", 41102, "%", 2, True),
            )
        ],
    }


def draft():
    review = (
        "依据厂家RS485版V1.0 PDF第8页（印刷页7），保持寄存器0002/0003为"
        "32位大端温度，0004/0005为32位大端相对湿度。FC03从2读4，"
        "f32/ABCD/倍率1/偏移0。温度允许负值；相对湿度拒绝负值。"
        "厂家%RH对应平台41102相对湿度单位%，数值不变。"
        "地址04及9600已读回；完整现场样例已校验并解码。"
        "不采用旧DOCX中的0100/0101，也不将特殊u16负温编码误当s16。"
        "发布仅确认读取协议，不代表标定、质量合格或控制资格。"
    )
    evidence = [
        {"evidence_id": identity("factory-pdf"), "kind": "PDF", "source_ref": SOURCE,
         "sha256": "71d941bbce8c452b9ec08e552cca9648c29058c1f1c359140503b1ec16efcf4f",
         "locator": "PDF第8页（印刷页7），保持寄存器功能定义表2.2",
         "excerpt": "0002H/0003H温度；0004H/0005H湿度；32位浮点数，大端模式。"},
        {"evidence_id": identity("field-f32"), "kind": "RAW_FRAME",
         "source_ref": "diagnostic-read:" + PROBE,
         "sha256": hashlib.sha256(RAW.encode()).hexdigest(),
         "locator": "永兴ED1-V2-0001，rs485-1，04，FC03/2/4，2026-10-10 09:44（北京时间）",
         "excerpt": RAW},
        {"evidence_id": identity("operator-review"), "kind": "MANUAL", "source_ref": SOURCE,
         "sha256": hashlib.sha256(review.encode()).hexdigest(),
         "locator": "用户授权后的原文、单位及现场报文核对记录", "excerpt": review},
    ]
    return TemplateDraftInput.model_validate({
        "organization_id": ORG, "template_id": TEMPLATE,
        "manufacturer": "汇控电子（东莞）", "model_name": "HK-SHT30空气温湿度（厂家浮点通道）",
        "source_ref": SOURCE, "description": "按这只实物与厂家通用手册核对；不代表未验证型号或现场标定。",
        "candidate": candidate(), "evidence": evidence, "unresolved_issues": [],
        "sample_frames": [{"sample_id": "field-f32-04", "block_id": BLOCK, "raw_hex": RAW,
                           "address": 4, "source_evidence_id": identity("field-f32")}],
    })


def main():
    p = argparse.ArgumentParser()
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--publish", action="store_true")
    actions.add_argument("--configure", action="store_true")
    actions.add_argument("--inspect", action="store_true")
    args = p.parse_args()
    d = draft()
    t = validate_draft_for_publish(d)
    print("LOCAL_VALIDATED", template_sha256(t), validate_sample_frame(t, d.sample_frames[0]), flush=True)
    if not (args.publish or args.configure or args.inspect):
        return
    api = Admin()
    try:
        api.login()
        a = api.call(f"/gateways/{GATEWAY}/application-state")
        assert a["active_version"] == a["desired_version"] == "1.1.1" and a["status"] == "HEALTHY"
        c = api.call(f"/gateways/{GATEWAY}/configuration")
        if args.inspect:
            print("CONFIG", {k: c.get(k) for k in ("desired_revision", "reported_revision", "sync_status")})
            rows = api.call(f"/gateways/{GATEWAY}/channel-telemetry?limit=200")
            print("AIR_LATEST", json.dumps([x for x in rows if x.get("channel_id") in
                  (identity("air_temperature"), identity("relative_humidity"))], ensure_ascii=False))
            return
        catalog = api.call("/sensor-model-templates?organization_id=" + ORG)
        published = next((x for x in catalog["published"] if x["template"]["template_id"] == TEMPLATE), None)
        if args.publish:
            proof = api.call(f"/gateways/{GATEWAY}/diagnostic-reads/{PROBE}")
            assert proof["status"] == "OK" and proof["raw_frame_hex"] == RAW
            assert (proof["address"], proof["function"], proof["start"], proof["count"]) == (4, 3, 2, 4)
            preview = api.call(f"/gateways/{GATEWAY}/diagnostic-reads/{PROBE}/preview",
                               {"block_id": BLOCK, "candidate": candidate()})
            print("SERVER_FIELD_PREVIEW", preview["values"], flush=True)
            if not published:
                created = api.call("/sensor-model-templates/drafts", d.model_dump(mode="json"), key=KEY + "-draft")
                print("DRAFT_SAVED", {k: created.get(k) for k in ("draft_id", "revision", "status")}, flush=True)
                result = api.call(f"/sensor-model-templates/drafts/{created['draft_id']}/publish",
                                  {"expected_revision": created["revision"], "confirmed": True}, key=KEY + "-publish")
                print("MODEL_PUBLISHED", json.dumps(result, ensure_ascii=False), flush=True)
            else:
                assert published["template"] == candidate()
                print("MODEL_ALREADY_PUBLISHED", TEMPLATE, flush=True)
            return
        assert published and published["template"] == candidate()
        assert c["desired_revision"] == c["reported_revision"] == 8 and c["sync_status"] == "APPLIED"
        current = json.loads(c["payload"])
        assert len(current["devices"]) == 4 and {x["modbus_address"] for x in current["devices"]} == {1, 2, 3, 5}
        points = api.call("/measurement-points?station_id=" + STATION)
        assert any(x["point_id"] == POINT and x["name"] == "永兴1号鱼塘东侧" for x in points)
        device = {"asset_id": identity("asset"), "point_id": POINT, "bus_id": "rs485-1",
                  "modbus_address": 4, "interval_seconds": 30, "enabled": True,
                  "template": published["template"], "channels": [
                      {"channel_id": identity(x["channel_key"]), "channel_key": x["channel_key"],
                       "binding_revision": 1, "enabled": True} for x in published["template"]["outputs"]]}
        target = {"node_id": current["node_id"], "buses": current["buses"],
                  "devices": [*current["devices"], device]}
        body = {"desired": target, "expected_revision": 8}
        preview = api.call(f"/gateways/{GATEWAY}/configuration/preview", body)
        # Preview lists physical asset IDs, not output channel IDs. Verify both
        # the one-asset diff and exact preservation of every existing device.
        assert not preview["removed"] and not preview["changed"]
        assert preview["added"] == [device["asset_id"]]
        old_by_id = {x["asset_id"]: x for x in current["devices"]}
        preview_by_id = {x["asset_id"]: x for x in preview["configuration"]["devices"]}
        assert all(preview_by_id[k] == v for k, v in old_by_id.items())
        assert len(preview_by_id[device["asset_id"]]["channels"]) == 2
        print("CONFIG_PREVIEW", {k: preview.get(k) for k in ("added", "changed", "removed", "payload_size", "revision")}, flush=True)
        saved = api.call(f"/gateways/{GATEWAY}/configuration", body, key=KEY + "-config8")
        print("CONFIG_SAVED", json.dumps(saved, ensure_ascii=False), flush=True)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            c = api.call(f"/gateways/{GATEWAY}/configuration")
            if c["desired_revision"] == c["reported_revision"] == 9 and c["sync_status"] == "APPLIED":
                print("DEVICE_CONFIG_APPLIED", 9, flush=True)
                break
            time.sleep(5)
    except urllib.error.HTTPError as e:
        try:
            print("HTTP_ERROR", e.code, json.loads(e.read()).get("error", {}).get("reason_code"), flush=True)
        except Exception:
            print("HTTP_ERROR", e.code, flush=True)
        raise SystemExit(1) from None
    finally:
        with contextlib.suppress(Exception):
            api.close()


if __name__ == "__main__":
    main()
