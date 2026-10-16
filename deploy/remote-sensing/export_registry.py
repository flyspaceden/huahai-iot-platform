"""固定私网读取入口：仅导出已登记的监测范围。"""

import fcntl
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

UTC = timezone.utc  # noqa: UP017 -- 固定root入口使用系统Python 3.10。

PRIVATE = Path("/usr/local/lib/huahai-remote-sensing")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError("Registry export requires its fixed invocation")
    sys.path.insert(0, str(PRIVATE))
    from database_registry import registry

    from huahai_iot import remote_sensing_store as store

    with open("/run/huahai-remote-sensing-import.lock", "a+") as lock:
        os.fchmod(lock.fileno(), 0o644)
        fcntl.flock(lock, fcntl.LOCK_SH)
        state = store.load_state()
        targets = store.targets(registry(), PRIVATE / "seeds")
        now = datetime.now(UTC)
        due = []
        for region, target in targets.items():
            row = (state or {}).get("regions", {}).get(region)
            if row and row.get("config_revision") == target.get("config_revision"):
                at = store.timestamp(row["next_check_at"])
                if at <= now:
                    due.append((at, region))
            else:
                due.append((now, region))
        selected = [region for _, region in sorted(due)[:1]]
        scopes = [
            region + (f"-r{targets[region]['config_revision']}" if targets[region].get("job_id") else "")
            for region in selected
        ]
        value = registry(scopes)
        value["ready_regions"] = [r for r in selected if r in store.targets(value, PRIVATE / "seeds")]
        store.targets(value, PRIVATE / "seeds")
        catalogs = {
            store.dataset_region(v["dataset_id"]): {"dataset_id": v["dataset_id"], "ponds": v["ponds"]}
            for v in (
                store.load_dataset(state["regions"][r]["dataset_id"], seed_root=PRIVATE / "seeds")
                for r in selected
                if state and state["regions"].get(r, {}).get("dataset_id")
            )
            if v.get("pond_catalog_version")
        }
        packet = {"registry": value, "state": state, "pond_catalogs": catalogs}
        raw = store.json_bytes(packet)
        if len(raw) > store.MAX_TRANSFER or any(
            len(store.json_bytes(v)) > store.MAX_JSON for v in packet.values() if v is not None
        ):
            raise ValueError("Remote synchronization exceeds its bound")
        print(raw.decode(), flush=True)


if __name__ == "__main__":
    main()
