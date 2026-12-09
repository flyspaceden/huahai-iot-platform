"""锦鲤品相评分领任务进程：拉起模型子进程，跨公司领取排队的评分任务，写回结果并定时报到。

只有一个评分进程。它以系统任务身份（不带公司上下文）调用迁移 048 的
farm.koi_score_claim / farm.koi_score_finish / farm.koi_score_beat；
照片原图按 private_storage_root / asset_id 交给模型子进程（约定 C：标准输入输出逐行 JSON）。
子进程被杀或卡死时这一张记失败（SCORER_ERROR / TIMEOUT），下一张前自动重新拉起。
子进程用评分环境自己的 Python，按包目录绝对路径加载 huahai_koi_scoring，不用 PYTHONPATH
（否则平台环境里的第三方包会盖住评分环境里锁定的版本）。
默认只检查；显式 --execute 才拉起子进程、领取任务。日志不写照片路径以外的业务内容，不写异常原文。
每评一张按 KOI_SCORING 计量一次（次数 + 秒数；迁移 112 起领取结果带鱼当前所在的池）；
收费客户端由 build_farm_service 按 HUAI_BILLING_* 配置，没配置就不计量，计量故障不影响评分。"""

import contextlib
import json
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

from huahai_billing.client import Usage
from huahai_billing.meter import billing_call

from .ai_denial import denial_code

PACKAGE = Path(__file__).resolve().parents[1] / "huahai_koi_scoring"  # 与 huahai_iot_farm 同级
BOOTSTRAP = (
    "import importlib.util as u, sys\n"
    f"s = u.spec_from_file_location('huahai_koi_scoring', {str(PACKAGE / '__init__.py')!r}, "
    f"submodule_search_locations=[{str(PACKAGE)!r}])\n"
    "m = u.module_from_spec(s); sys.modules[s.name] = m; s.loader.exec_module(m)\n"
    "from huahai_koi_scoring.serve import main; sys.exit(main(sys.argv[1:]))\n"
)
BEAT_SECONDS = 30  # 报到间隔；评分服务 120 秒内有报到才算可用（评一张图期间也照常报到）
WAIT_SLICE_SECONDS = 5  # 等子进程回应时每次最多等这么久，中间回调 on_wait（用于报到）
ERROR_WAIT_SECONDS = 30  # 一轮出错（如子进程起不来、库连不上）后等这么久再试
# 子进程只拿这几项环境变量（加 LC_*）：不带连接串 / 口令文件路径，也不带 PYTHONPATH
CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "TZ", "TMPDIR")
CHILD_ENV_FIXED = {"OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
log = logging.getLogger(__name__)


def child_env(environ=None) -> dict:
    """模型子进程的环境变量：白名单 + 固定的几项。"""
    environ = os.environ if environ is None else environ
    kept = {k: v for k, v in environ.items() if k in CHILD_ENV_KEYS or k.startswith("LC_")}
    return {**kept, **CHILD_ENV_FIXED}


def _failed(code: str) -> dict:
    return {"state": "FAILED", "failure_code": code}


class ScorerProcess:
    """模型子进程。读标准输出用单独线程加队列，保证启动和单张评分的超时都能生效。"""

    def __init__(self, command: list[str], *, start_timeout: float = 180, request_timeout: float = 300):
        self.command = list(command)
        self.start_timeout = start_timeout
        self.request_timeout = request_timeout
        self.process = None
        self.hello = None
        self._lines = None
        self._reader = None

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self) -> dict:
        """拉起子进程并读 hello 行；ready 不为真、超时或子进程退出都抛 RuntimeError（子进程已杀掉）。"""
        self._kill()
        env = child_env()
        # 新会话：终端里的 Ctrl-C 只让领任务进程收尾，不直接打断正在评分的子进程
        self.process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
            start_new_session=True,
        )
        self._lines = queue.Queue()
        self._reader = threading.Thread(
            target=self._read, args=(self.process.stdout, self._lines), name="koi-scorer-stdout", daemon=True
        )
        self._reader.start()
        hello = self._next(time.monotonic() + self.start_timeout)
        if not isinstance(hello, dict) or hello.get("ready") is not True or not hello.get("model_version"):
            self._kill()
            raise RuntimeError("评分子进程未就绪")
        self.hello = hello
        return hello

    def ensure_started(self) -> dict:
        return self.hello if self.alive() and self.hello else self.start()

    def score(self, job: dict, *, on_wait=None) -> dict:
        """评一张。超时或子进程退出 / 说错话时杀掉子进程，这一张记失败；下一张前自动重新拉起。

        on_wait：等回应期间每过一小段（≤ WAIT_SLICE_SECONDS）在本线程回调一次，供调用方报到。"""
        if not self.alive():
            try:
                self.start()
            except Exception:
                return _failed("SCORER_ERROR")
        try:
            self.process.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            self._kill()
            return _failed("SCORER_ERROR")
        deadline = time.monotonic() + self.request_timeout
        while True:
            reply = self._next(min(deadline, time.monotonic() + WAIT_SLICE_SECONDS))
            if reply != "TIMEOUT" or time.monotonic() >= deadline:
                break
            if on_wait is not None:
                on_wait()
        if reply == "TIMEOUT":
            self._kill()
            return _failed("TIMEOUT")
        if not isinstance(reply, dict) or reply.get("id") != job["id"] or not reply.get("state"):
            self._kill()  # 退出、非 JSON 或答非所问：之后的行都对不上了，重新拉起
            return _failed("SCORER_ERROR")
        return {key: value for key, value in reply.items() if key != "id"}

    def close(self) -> None:
        """关标准输入让子进程正常退出；5 秒内没退就杀掉。"""
        process = self.process
        if process is None:
            return
        with contextlib.suppress(OSError, ValueError):
            process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
        self._kill()

    @staticmethod
    def _read(stream, lines):
        try:
            for line in stream:
                lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)  # 标准输出结束：子进程已退出或被杀

    def _next(self, deadline: float):
        """下一行协议（解析好的 JSON）；超时返回 "TIMEOUT"；子进程退出或非 JSON 返回 None。"""
        try:
            line = self._lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            return "TIMEOUT"
        if line is None:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return None

    def _kill(self) -> None:
        process, self.process, self.hello = self.process, None, None
        if process is None:
            return
        if process.poll() is None:
            process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
        if self._reader is not None:
            self._reader.join(timeout=5)
            self._reader = None


def _billing_outcome(result) -> str:
    """评分结果 → 计量结果：子进程超时（不知道评没评完）算 UNKNOWN，其余失败算 FAILED。"""
    state = result.get("state") if isinstance(result, dict) else None
    if state in ("SUCCEEDED", "REJECTED"):
        return state
    if state == "FAILED" and result.get("failure_code") == "TIMEOUT":
        return "UNKNOWN"
    return "FAILED"


def _billing_seconds(result) -> float | None:
    """子进程报的耗时（毫秒）换成秒；没有、不是数或为负 / 非有限值就为空。"""
    elapsed = result.get("elapsed_ms") if isinstance(result, dict) else None
    if isinstance(elapsed, int | float) and not isinstance(elapsed, bool) and 0 <= elapsed < float("inf"):
        return elapsed / 1000
    return None


def _call(service, sql: str, params: tuple):
    return service.repository.run(None, None, lambda tx: tx.one(sql, params)["value"])


def run_once(service, scorer: ScorerProcess, state: dict, stopping=None) -> bool:
    """报到（距上次 ≥30 秒）→ 领一个任务（进程启动后第一次领取 p_fresh=true）→ 打分 → 写结果。

    stopping 已置位（含重新拉起子进程期间收到停止信号）时不再领取，返回 False。
    处理了任务返回 True。"""
    hello = scorer.ensure_started()  # 起不来就在领任务之前抛出，不白白占用任务

    def beat():
        now = time.monotonic()
        if now - state.get("beat_at", float("-inf")) >= BEAT_SECONDS:
            _call(
                service,
                "SELECT farm.koi_score_beat(%s,%s) AS value",
                (hello["model_version"], Jsonb(hello.get("supported") or {})),
            )
            state["beat_at"] = now

    def beat_while_scoring():
        try:
            beat()
        except Exception as error:  # 报到失败不打断手上这张；下一小段再试
            log.warning("评分进行中报到失败（%s）", type(error).__name__)

    beat()
    if stopping is not None and stopping.is_set():
        return False  # 要停了：不再领新任务
    fresh = not state.get("claimed")
    job = _call(service, "SELECT farm.koi_score_claim(%s,%s) AS value", (hello["model_version"], fresh))
    state["claimed"] = True
    if job is None:
        return False
    path = service.private_storage_root / str(UUID(str(job["asset_id"])))
    request = {
        "id": str(job["score_id"]),
        "path": str(path),
        "variety": job["variety"],
        "length_cm": float(job["length_cm"]),
    }
    # 用量计量（112 起领取结果带出鱼当前所在的池）；计量自身的故障由 huahai_billing 吞掉，不影响评分与结果
    # 取不到的键一律按空处理：计量参数不全不能让这张图评不了
    tenant_id, unit_id = job.get("organization_id"), job.get("unit_id")
    with billing_call(
        "KOI_SCORING",
        tenant_id=str(tenant_id) if tenant_id else None,
        source_id=str(job["score_id"]),
        object_ids=[str(unit_id)] if unit_id else [],
    ) as call:
        decision = call.begin(hello["model_version"])
        if not decision.allowed:
            # 会员没开通 / 到期 / 额度用完：不评分，原因码写进结果，不算评分器故障；这一笔报 REJECTED 不收钱
            result = _failed(denial_code(decision.reason))
            log.info("评分任务 %s 未评分：%s", job["score_id"], result["failure_code"])
            call.finish("REJECTED", Usage())
        else:
            try:
                result = scorer.score(request, on_wait=beat_while_scoring)
            except Exception as error:
                log.error("评分任务 %s 子进程异常（%s），记为失败", job["score_id"], type(error).__name__)
                result = _failed("SCORER_ERROR")
            call.finish(_billing_outcome(result), Usage(calls=1, seconds=_billing_seconds(result)))
    written = _call(
        service,
        "SELECT farm.koi_score_finish(%s,%s,%s) AS value",
        (str(job["score_id"]), str(job["lease_token"]), Jsonb(result)),
    )
    if written:
        log.info("评分任务 %s 已处理：%s", job["score_id"], result.get("state"))
    else:
        log.warning("评分任务 %s 租约已变化，结果未写入", job["score_id"])
    return True


def run_forever(service, scorer: ScorerProcess, *, poll_seconds: float, stopping) -> None:
    """常驻：有任务连着做，空闲时等 poll_seconds；收到停止信号把手上的任务做完再退出。"""
    state: dict = {}
    while not stopping.is_set():
        try:
            processed = run_once(service, scorer, state, stopping)
        except Exception as error:  # 不写异常原文（可能带连接串或路径以外的内容），等一会儿再试
            log.error("评分进程本轮失败（%s），稍后再试", type(error).__name__)
            stopping.wait(ERROR_WAIT_SECONDS)
            continue
        if not processed:
            stopping.wait(poll_seconds)


def _parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m huahai_iot_farm.koi_score_worker",
        description="锦鲤品相评分领任务进程；默认只检查，显式 --execute 才拉起模型子进程并领取任务",
    )
    parser.add_argument("--scorer-python", type=Path, required=True, help="评分环境的 Python 可执行文件")
    parser.add_argument("--model-dir", type=Path, required=True, help="模型目录（含 manifest.json）")
    parser.add_argument("--poll-seconds", type=float, default=2, help="空闲时的等待秒数，0.5–60")
    parser.add_argument("--execute", action="store_true", help="拉起模型子进程并领取任务")
    parser.add_argument("--once", action="store_true", help="只领取并处理一个任务")
    return parser


def scorer_command(scorer_python: Path, model_dir: Path) -> list[str]:
    return [str(scorer_python), "-c", BOOTSTRAP, "--model-dir", str(model_dir)]


def _local_problem(args) -> str | None:
    if not 0.5 <= args.poll_seconds <= 60:
        return "空闲等待须在 0.5–60 秒之间"
    if not (args.scorer_python.is_file() and os.access(args.scorer_python, os.X_OK)):
        return "评分环境的 Python 不存在或不可执行"
    try:
        (args.model_dir / "manifest.json").read_bytes()
    except OSError:
        return "模型目录里的 manifest.json 不存在或不可读"
    if not (PACKAGE / "serve.py").is_file():
        return "评分程序包不完整（缺 serve.py）"
    return None


def main(argv=None, *, service_factory=None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) and error.code else 2
    problem = _local_problem(args)
    if problem:
        print(problem)
        return 2
    scorer = None
    try:
        if service_factory is None:
            from .runtime import build_farm_service

            service_factory = build_farm_service
        # 借用 evaluate 任务的“不装任何外呼”配置；不改 runtime.py 的任务名单
        service = service_factory(load_alert_provider_from_environment=False, task="evaluate")
        if service is None:
            print("农事未启用（HUAI_FARM_ENABLED 不是 true），评分进程未启动")
            return 1
        from . import task_scopes

        task_scopes.check(service)
        if not args.execute:
            print("运行参数、模型目录与数据库任务身份检查通过；没有拉起评分子进程，也没有领取任务")
            return 0
        scorer = ScorerProcess(scorer_command(args.scorer_python, args.model_dir))
        if args.once:
            processed = run_once(service, scorer, {})
            print("已处理一个评分任务" if processed else "没有排队的评分任务")
            return 0
        from .runtime_tasks import _stop_signals

        with _stop_signals() as stopping:
            run_forever(service, scorer, poll_seconds=args.poll_seconds, stopping=stopping)
    except Exception:
        print("评分进程未启动或本轮失败；请核对运行配置与权限，未输出私密错误内容")
        return 1
    finally:
        if scorer is not None:
            scorer.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
