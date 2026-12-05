"""假的模型子进程：按约定 C 说话，行为由第一个命令行参数控制（只给领任务进程的用例用）。

ok        每个请求都回 SUCCEEDED、82 分、TOP25、参照 153、raw_score 0.91
crash_on=N  第 N 个请求时直接退出（不回应）；其余同 ok
hang      读到请求后不回应
delay=S   每个请求先等 S 秒再回 ok
env       同 ok，hello 行里多带 env（子进程看到的环境变量名）
标准输入关闭时以 0 退出。
"""

import json
import os
import sys
import time


def _say(line):
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


def main(argv):
    mode = argv[0] if argv else "ok"
    crash_on = int(mode.split("=", 1)[1]) if mode.startswith("crash_on=") else None
    hello = {"ready": True, "model_version": "koi-rank-20261205", "supported": {"KOHAKU": [[8, 95]]}}
    if mode == "env":
        hello["env"] = sorted(os.environ)
    _say(hello)
    for count, raw in enumerate(sys.stdin, start=1):
        request = json.loads(raw)
        if crash_on == count:
            sys.exit(3)
        if mode == "hang":
            time.sleep(3600)
        if mode.startswith("delay="):
            time.sleep(float(mode.split("=", 1)[1]))
        _say(
            {
                "id": request["id"],
                "state": "SUCCEEDED",
                "score": 82,
                "band": "TOP25",
                "reference_count": 153,
                "raw_score": 0.91,
                "elapsed_ms": 5,
            }
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
