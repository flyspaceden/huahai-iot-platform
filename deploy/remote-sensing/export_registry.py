"""固定私网读取入口：仅导出已登记的监测范围。"""

import json
import os
import sys
from pathlib import Path

PRIVATE = Path("/usr/local/lib/huahai-remote-sensing")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError("Registry export requires its fixed invocation")
    sys.path.insert(0, str(PRIVATE))
    from database_registry import registry

    from huahai_iot import remote_sensing_store as store

    value = registry()
    store.targets(value, PRIVATE / "seeds")
    print(
        json.dumps({"registry": value, "state": store.load_state()}, ensure_ascii=False, allow_nan=False),
        flush=True,
    )


if __name__ == "__main__":
    main()
