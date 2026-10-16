#!/usr/bin/python3.11
"""仅由systemd的root收尾步骤调用；不解析栅格，不接收命令或路径参数。"""

import json
import os
import stat
import subprocess
import sys

sys.path.insert(0, "/opt/huahai-remote-sensing/src")
from huahai_iot import remote_sensing_store as store


def main():
    if os.geteuid() != 0 or sys.argv[1:] not in ([], ["--sync"]):
        raise ValueError("Remote publisher requires its fixed service invocation")
    if sys.argv[1:] == ["--sync"]:
        command = "sudo -n /usr/bin/python3 -I -S /usr/local/libexec/huahai-remote-sensing-export.py"
        result = subprocess.run(
            ["ssh", "-F", "/etc/huahai-ops-ssh/ssh_config", "huahai-iot-ops", command],
            capture_output=True,
            timeout=45,
            check=True,
        )
        if len(result.stdout) > store.MAX_TRANSFER:
            raise ValueError("Monitoring synchronization exceeds its bound")
        value = json.loads(result.stdout)
        if not isinstance(value, dict) or set(value) != {"registry", "state", "pond_catalogs"}:
            raise ValueError("Invalid monitoring synchronization")
        store.targets(value["registry"])
        state = value["state"]
        if state is not None:
            store.validate_state(state)
        store.atomic_json(store.LIVE_ROOT / "registry.json", value["registry"])
        if not isinstance(value["pond_catalogs"], dict):
            raise ValueError("Invalid previous pond catalogues")
        store.atomic_json(store.LIVE_ROOT / "pond-catalogs.json", value["pond_catalogs"])
        # 私网已提交但ACK丢失时，从权威端恢复时钟，避免重复排队遗漏已有结果。
        current = store.LIVE_ROOT / "current.json"
        store.load_state()
        if state is None:
            current.unlink(missing_ok=True)
            store.sync_directory(store.LIVE_ROOT)
        else:
            store.atomic_json(current, state)
        print(
            json.dumps({"status": "REGISTRY_SYNCED", "bases": len(value["registry"]["stations"])}),
            flush=True,
        )
        return
    pending = store.LIVE_ROOT / "work/pending.json"
    descriptor = os.open(pending, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > store.MAX_TRANSFER:
            raise ValueError("Invalid pending remote packet")
        raw = stream.read(store.MAX_TRANSFER + 1)
    if len(raw) > store.MAX_TRANSFER:
        raise ValueError("Remote packet exceeds its bound")
    packet = json.loads(raw)
    if packet == {"status": "NOT_DUE"}:
        print(json.dumps(packet), flush=True)
        return
    store.validate_state(packet["state"])
    command = "sudo -n /usr/bin/python3 -I -S /usr/local/libexec/huahai-remote-sensing-import.py"
    result = subprocess.run(
        ["ssh", "-F", "/etc/huahai-ops-ssh/ssh_config", "huahai-iot-ops", command],
        input=raw,
        capture_output=True,
        timeout=100,
        check=True,
    )
    receipt = json.loads(result.stdout)
    if receipt != {"status": "PUBLISHED", "state_sha256": store.digest(store.json_bytes(packet["state"]))}:
        raise ValueError("Remote publication receipt differs")
    # 远端确认后才推进本机五天时钟，断网或拒收时下次自动重试。
    store.atomic_json(store.LIVE_ROOT / "current.json", packet["state"])
    print(json.dumps(receipt), flush=True)
    if any(row["status"] == "FAILED" for row in packet["state"]["regions"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
