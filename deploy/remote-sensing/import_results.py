"""现有私网运维链路的固定遥感导入器；没有任意写路径或命令入口。"""

import fcntl
import json
import os
import sys
from pathlib import Path

PRIVATE = Path("/usr/local/lib/huahai-remote-sensing")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError("Remote import requires its fixed invocation")
    sys.path.insert(0, str(PRIVATE))
    from database_registry import registry

    from huahai_iot import remote_sensing_store as store

    os.umask(0o027)
    raw = sys.stdin.buffer.read(store.MAX_TRANSFER + 1)
    if len(raw) > store.MAX_TRANSFER:
        raise ValueError("Remote packet exceeds its bound")
    with open("/run/huahai-remote-sensing-import.lock", "a+") as lock:
        os.fchmod(lock.fileno(), 0o644)  # 空锁文件供API只读加共享锁，无结果或凭据内容。
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        packet = json.loads(raw)
        from huahai_iot.pond_catalog import scope_key

        requested_scopes = sorted({scope_key(e["data"]) for e in packet["datasets"]})
        receipt = store.install_packet(
            packet,
            seed_root=PRIVATE / "seeds",
            expected_targets=store.targets(registry(requested_scopes), PRIVATE / "seeds"),
        )
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
