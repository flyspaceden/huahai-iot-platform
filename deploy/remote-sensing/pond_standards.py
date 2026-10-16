"""固定root后台入口，不与耗时的卫星栅格任务互相阻塞。"""

import os
import sys


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError("Standard check requires its fixed invocation")
    sys.path.insert(0, "/usr/local/lib/huahai-remote-sensing")
    from database_registry import evaluate_standards

    evaluate_standards()
    print("POND_STANDARD_CHECK_COMPLETED", flush=True)


if __name__ == "__main__":
    main()
