#!/usr/bin/env python3
"""本机模拟一台盒子：取相机清单，给每个视角生成一张测试照片，签名领单、传图、上报没拍到的。

照片只追加、删不掉，所以只许连本机的收图服务。用法：
  python scripts/camera_box_simulator.py --base-url http://127.0.0.1:8097 --node test-node-01 \
      --key-file <上传专用钥匙文件> --round-at 2026-12-11T09:00:00+08:00 \
      [--skip-camera 2 --reason TIMEOUT] [--offline-backlog 3] [--cut-first]

- 同一轮、同一视角每次生成的照片逐字节相同，重复运行不应多出照片。
- --offline-backlog N：从 --round-at 往前数共 N 轮（含它，按清单里的拍照钟点），从旧到新一次补传。
- 重试规则照计划文档约定 C。真盒子还要：没对上网络时间就不拍、不上报；抓图后先核对 JPEG 结尾，不完整当场重抓。
- --cut-first：第一张只传一半就断开并退出；去掉这个参数再跑一遍，就是断线后重新领单。
输出每张的结果，有照片被拒或没传成时退出码 1。不输出钥匙和通行证。
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from PIL import Image, ImageDraw

from huahai_iot_farm.camera_signing import sign

BEIJING = timezone(timedelta(hours=8))
BATCH = 20
CONTENT_RETRIES = 3  # 内容类错误同一张最多再传 3 次
BACKOFF = (1, 2, 4)  # 秒；真盒子要长得多，而且不放弃
RETRY_LATER = {0, 403, 408, 429}  # 另加所有 5xx
# 401 里这几种不是照片的问题：留着照片，换随机数、重新签名再来
RESIGN_LATER = {"BAD_SIGNATURE", "BAD_NONCE", "NONCE_REPLAYED"}
REASONS = ("UNREACHABLE", "AUTH_FAILED", "TIMEOUT", "CARD_FULL")
COLORS = {1: (46, 110, 64), 2: (58, 92, 130), 3: (128, 96, 48), 4: (92, 70, 120)}


class Refused(Exception):
    """服务器明确回绝，或连不上（状态 0）。"""

    def __init__(self, status: int, reason: str):
        super().__init__(f"{status} {reason}")
        self.status, self.reason = status, reason
        self.retry_later = status in RETRY_LATER or status >= 500 or reason in RESIGN_LATER


class Box:
    def __init__(self, base_url: str, node: str, key: bytes):
        url = urlsplit(base_url)
        if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost"} or not url.port:
            raise SystemExit("只能连本机，例如 http://127.0.0.1:8097")
        self.address, self.node, self.key = (url.hostname, url.port), node, key
        self.path = f"/api/iot/control/v1/devices/{node}"
        self.clock_offset_ms = 0

    def _send(self, method: str, path: str, body: bytes, headers: dict) -> bytes:
        connection = http.client.HTTPConnection(*self.address, timeout=60)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            status, answer, date = response.status, response.read(), response.headers.get("Date")
        except (OSError, http.client.HTTPException) as error:
            raise Refused(0, type(error).__name__) from None
        finally:
            connection.close()
        if status in (200, 204):
            return answer
        try:
            reason = json.loads(answer)["error"]["reason_code"]
        except (ValueError, KeyError, TypeError):
            reason = "UNKNOWN"
        if reason == "SIGNATURE_EXPIRED" and date:  # 按服务器时间对时
            self.clock_offset_ms = int((parsedate_to_datetime(date).timestamp() - time.time()) * 1000)
        raise Refused(status, reason)

    def _signed_once(self, method: str, name: str, body: bytes) -> dict:
        path = f"{self.path}/{name}"
        signed_at, nonce = int(time.time() * 1000) + self.clock_offset_ms, uuid4().hex
        return json.loads(self._send(method, path, body, {
            "Content-Type": "application/json",
            "X-HH-Signed-At": str(signed_at),
            "X-HH-Nonce": nonce,
            "X-HH-Signature": sign(self.key, method, path, self.node, signed_at, nonce, body),
        }))

    def signed(self, method: str, name: str, payload: dict | None = None) -> dict:
        """每次（含重试）都换随机数和签名时间；过期就对时再发，其余能再试的按退避再来。"""
        body = b"" if payload is None else json.dumps(payload).encode()
        waits, synced = list(BACKOFF), False
        while True:
            try:
                return self._signed_once(method, name, body)
            except Refused as error:
                if error.reason == "SIGNATURE_EXPIRED" and not synced:
                    synced = True
                    continue
                if not error.retry_later or not waits:
                    raise
                print(f"{name}：{error}，{waits[0]} 秒后再来")
                time.sleep(waits.pop(0))

    def claim(self, items: list[dict], failures: list[dict]) -> tuple[list[dict], int]:
        """领单。整批格式不合格就拆成单条；单条仍不合格的按被拒处理。"""
        try:
            answer = self.signed("POST", "camera-uploads", {"items": items, "failures": failures})
            return answer["items"], answer["failures_recorded"]
        except Refused as error:
            if error.reason != "VALIDATION_FAILED":
                raise
        if len(items) + len(failures) == 1:
            if failures:
                print(f"没拍到的上报不合格，丢弃：{failures[0]}")
            return [{"state": "REJECTED", "reason": "VALIDATION_FAILED"} for _ in items], 0
        singles = [self.claim([item], []) for item in items] + [self.claim([], [row]) for row in failures]
        return [result for results, _ in singles for result in results], sum(count for _, count in singles)

    def put(self, upload: dict, photo: bytes) -> None:
        self._send("PUT", f"{self.path}/camera-uploads/{upload['upload_id']}/content", photo,
                   {"Authorization": f"Bearer {upload['grant']}", "Content-Type": "image/jpeg"})

    def put_half(self, upload: dict, photo: bytes) -> None:
        connection = http.client.HTTPConnection(*self.address, timeout=60)
        connection.putrequest("PUT", f"{self.path}/camera-uploads/{upload['upload_id']}/content")
        for name, value in (("Authorization", f"Bearer {upload['grant']}"), ("Content-Type", "image/jpeg"),
                            ("Content-Length", str(len(photo)))):
            connection.putheader(name, value)
        connection.endheaders(photo[: len(photo) // 2])
        time.sleep(0.5)  # 让前一半先到
        connection.close()


def deliver(box: Box, photos: list[tuple[bytes, dict]], failures: list[dict], *, cut_first=False) -> Counter:
    """把照片和“没拍到”都报上去，返回各结果的张数。领一批传一批：通行证只有 10 分钟。"""
    total, waits = Counter(), list(BACKOFF)
    queue = [(content, item, 0) for content, item in photos]
    while queue or failures:
        batch, queue = queue[:BATCH], queue[BATCH:]
        results, recorded = box.claim([item for _, item, _ in batch], failures[:BATCH])
        total["没拍到已上报"] += recorded
        failures, unreachable = failures[BATCH:], False
        for (content, item, tries), result in zip(batch, results, strict=True):
            place = f"{item['captured_at']} {item['camera_no']}号相机" + (
                f" 预置位{item['preset']}" if item["preset"] else "")
            if result["state"] == "DONE":
                total["已有"] += 1
            elif result["state"] == "REJECTED":  # 再报也一样，不重试
                total["被拒"] += 1
                print(f"{place}：被拒 {result['reason']}，丢弃")
            elif cut_first:
                box.put_half(result, content)
                print(f"{place}：传到一半断开")
                total["断开"] += 1
                return total
            else:
                try:
                    box.put(result, content)
                    total["传成"] += 1
                except Refused as error:
                    if error.status in (413, 422):  # 内容不对
                        if tries >= CONTENT_RETRIES:
                            total["丢弃"] += 1
                            print(f"{place}：{error}，重试 {tries} 次仍不行，丢弃")
                            continue
                        tries += 1
                    elif error.retry_later:
                        unreachable = True
                    elif error.reason != "GRANT_INVALID":
                        raise
                    queue.append((content, item, tries))  # 通行证只能用一次，重传都要重新领单
        if unreachable:
            if not waits:
                total["留着下次"] += len(queue)
                return total
            time.sleep(waits.pop(0))
    return total


def make_photo(camera: int, preset: int | None, captured_at: datetime) -> bytes:
    """纯色加文字的小图（几 KB）；内容只由参数决定。"""
    image = Image.new("RGB", (960, 540), COLORS[camera])
    place = f"CAM {camera}" + (f"  PRESET {preset}" if preset else "")
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), place, fill="white", font_size=64)
    clock = captured_at.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    draw.text((40, 140), clock, fill="white", font_size=48)
    draw.text((40, 460), "SIMULATED", fill="white", font_size=36)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=70)
    return out.getvalue()


def rounds_back(round_at: datetime, minutes: list[int], count: int) -> list[datetime]:
    """round_at 和它之前按拍照时间的 count-1 轮，从旧到新。"""
    found, slot = [round_at], round_at
    while len(found) < count:
        slot -= timedelta(minutes=1)
        if slot.hour * 60 + slot.minute in minutes:
            found.append(slot)
    return found[::-1]


def main() -> int:
    parser = argparse.ArgumentParser(description="本机模拟盒子（只连本机收图服务）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8097")
    parser.add_argument("--node", required=True, help="iot.gateways.node_id")
    parser.add_argument("--key-file", type=Path, required=True, help="上传专用钥匙文件（<node>.key）")
    parser.add_argument("--round-at", type=datetime.fromisoformat, required=True, help="整分钟，带时区")
    parser.add_argument("--skip-camera", type=int, choices=range(1, 5), help="这台相机没拍到")
    parser.add_argument("--reason", choices=REASONS, default="TIMEOUT")
    parser.add_argument("--offline-backlog", type=int, default=1, metavar="N", help="连这一轮往前共补传几轮")
    parser.add_argument("--cut-first", action="store_true", help="第一张传到一半断开后退出")
    args = parser.parse_args()
    if args.round_at.tzinfo is None:
        parser.error("--round-at 要带时区，例如 +08:00")
    if args.offline_backlog < 1:
        parser.error("--offline-backlog 至少是 1")

    box = Box(args.base_url, args.node, bytes.fromhex(args.key_file.read_text().strip()))
    try:
        return run(box, args)
    except Refused as error:
        print(f"这次没做成，照片留在盒子里下次再来：{error}")
        return 1


def run(box: Box, args: argparse.Namespace) -> int:
    plan = box.signed("GET", "camera-plan")
    targets = [(camera["slot_no"], preset) for camera in plan["cameras"]
               for preset in (camera["presets"] if camera["kind"] == "PTZ" else [None])]
    print(f"清单：{len(plan['cameras'])} 台相机，{len(targets)} 个视角")

    photos, failures = [], []
    for round_at in rounds_back(args.round_at.astimezone(BEIJING), plan["schedule"]["capture_minutes"],
                                args.offline_backlog):
        if any(slot == args.skip_camera for slot, _ in targets):
            failures.append({"camera_no": args.skip_camera, "preset": None, "round_at": round_at.isoformat(),
                             "reason": args.reason})
        # 像真盒子一样一张接一张拍；跳过一台不影响其他张的拍摄时间
        for index, (slot, preset) in enumerate(targets):
            if slot == args.skip_camera:
                continue
            captured_at = round_at + timedelta(seconds=20 + 10 * index)
            content = make_photo(slot, preset, captured_at)
            photos.append((content, {
                "camera_no": slot, "preset": preset, "kind": "DAY_ROUND", "round_at": round_at.isoformat(),
                "captured_at": captured_at.isoformat(), "byte_size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }))

    total = deliver(box, photos, failures, cut_first=args.cut_first)
    print("结果：" + "，".join(f"{name} {count}" for name, count in total.items() if count))
    return 1 if any(total[name] for name in ("被拒", "丢弃", "断开", "留着下次")) else 0


if __name__ == "__main__":
    raise SystemExit(main())
