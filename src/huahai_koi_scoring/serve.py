"""模型子进程：标准输入每行一个评分请求，标准输出每行一个回应（JSON），日志只写标准错误。

用法：python -m huahai_koi_scoring.serve --model-dir DIR
启动成功先写一行 {"ready": true, "model_version", "supported"}；
启动失败写 {"ready": false, "error"} 后以 2 退出。
单个请求里的任何异常都回 FAILED SCORER_ERROR，不退出；标准输入关闭时以 0 退出。
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
from pathlib import Path


def _load_scorer(model_dir: Path):
    from .model import Scorer

    return Scorer(model_dir)


def _write(stdout, obj: dict) -> None:
    stdout.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")
    stdout.flush()


def _parse(line: str) -> tuple[object, dict | None]:
    """返回（id，请求）；请求不合规时请求为 None（id 能取到就带回）。"""
    try:
        req = json.loads(line)
    except (ValueError, RecursionError):  # 不是 JSON / 嵌套过深
        return None, None
    if not isinstance(req, dict):
        return None, None
    rid = req.get("id")
    if not isinstance(rid, str):
        return None, None
    path, variety, length = req.get("path"), req.get("variety"), req.get("length_cm")
    if (not isinstance(path, str) or not isinstance(variety, str)
            or isinstance(length, bool) or not isinstance(length, int | float)):
        return rid, None
    try:
        finite = math.isfinite(length)
    except OverflowError:  # 超大整数字面量
        finite = False
    return (rid, req) if finite else (rid, None)



def main(argv=None, scorer_factory=None, stdin=None, stdout=None) -> int:
    ap = argparse.ArgumentParser(prog="huahai_koi_scoring.serve")
    ap.add_argument("--model-dir", required=True)
    args = ap.parse_args(argv)
    real_stdout = None
    if stdin is None:
        # 坏的 UTF-8 字节替换成 U+FFFD，变成一条不合规请求，不让迭代器抛错
        stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    if stdout is None:
        # 协议只走真正的标准输出：先复制一份 fd 1 专给协议用，再把 fd 1 指到标准错误——
        # 其他库误打的 print、原生库直接写 fd 1 的内容都进标准错误，不会混进协议
        real_stdout = sys.stdout
        real_stdout.flush()
        stdout = os.fdopen(os.dup(1), "w", encoding="utf-8")
        os.dup2(2, 1)
        sys.stdout = sys.stderr
    factory = scorer_factory or _load_scorer
    try:
        return _run(args, factory, stdin, stdout)
    finally:
        if real_stdout is not None:
            stdout.flush()
            os.dup2(stdout.fileno(), 1)  # 还原 fd 1
            stdout.close()
            sys.stdout = real_stdout


def _run(args, factory, stdin, stdout) -> int:
    try:
        scorer = factory(Path(args.model_dir))
        ready = {"ready": True, "model_version": scorer.model_version, "supported": scorer.supported()}
    except Exception as exc:  # noqa: BLE001 - 启动失败一律报码退出
        code = str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else "LOAD_FAILED"
        print(f"koi-scoring: 启动失败 {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        _write(stdout, {"ready": False, "error": code})
        return 2
    _write(stdout, ready)

    for line in stdin:
        if not line.strip():
            continue
        started = time.monotonic()
        rid = None
        failed = {"state": "FAILED", "failure_code": "SCORER_ERROR"}
        try:  # 解析和打分都包在里面：任何异常都只让这一张失败（先解析出的 id 照样带回）
            rid, req = _parse(line)
            if req is None:
                print("koi-scoring: 请求行不合规", file=sys.stderr, flush=True)
                result = failed
            else:
                result = scorer.score_file(Path(req["path"]), req["variety"], float(req["length_cm"]))
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响后面的请求
            print(f"koi-scoring: 请求 {rid} 出错 {type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            result = failed
        out = {"id": rid, **result, "elapsed_ms": int((time.monotonic() - started) * 1000)}
        try:
            _write(stdout, out)
        except ValueError:  # 结果里混进 NaN/inf
            _write(stdout, {"id": rid, "state": "FAILED", "failure_code": "SCORER_ERROR",
                            "elapsed_ms": out["elapsed_ms"]})
    return 0


if __name__ == "__main__":
    sys.exit(main())
