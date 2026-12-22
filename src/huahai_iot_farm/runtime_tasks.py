"""显式单任务入口；检查和导入均不领取任务或调用外部服务。"""

from __future__ import annotations

import argparse
import logging
import math
import signal
import threading
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from . import (
    ai_report_worker,
    alert_cases,
    alert_delivery,
    alert_engine,
    alert_weather,
    camera_ai_worker,
    camera_routine,
    insurer_notify,
    kb_recognition_worker,
    koi_alerts,
    koi_fish_photos,
    koi_manual,
    koi_monthly_worker,
    koi_summary,
    lab_document_worker,
    pond_map_worker,
    quality_report_worker,
    task_scopes,
    weather_forecast,
)

TASKS = {
    "evaluate": "预警评估",
    "notifications": "预警通知",
    "weather": "天气刷新",
    "pond-map": "塘图识别",
    "quality-reports": "养殖质量与追溯报告",
    "lab-documents": "机构检测资料提取",
    "koi-routine": "锦鲤鱼池例行任务（开启默认预警、生成每日摘要、清除作废视频文件）",
    "kb-recognition": "病虫害拍照识别",
    "ai-reports": "AI 分析报告生成",
    "camera-routine": "果园摄像头例行任务（生成拍照轮次、每日存证摘要）",
    "camera-ai": "果园摄像头 AI 看照片",
}


def check_arguments(task, *, interval_seconds, actor_id=None, company_id=None, station_id=None,
                    all_companies=False):
    if task not in TASKS:
        raise ValueError("任务类型无效")
    if type(interval_seconds) is not int or interval_seconds < 1:
        raise ValueError("任务间隔必须明确填写为正整数秒")
    if task == "evaluate" and interval_seconds > 30:
        raise ValueError("预警评估间隔须为1至30秒")
    if all_companies:
        if task not in task_scopes.TASKS or any(
            value is not None for value in (actor_id, company_id, station_id)
        ):
            raise ValueError("自动公司轮转不接受公司、人员或基地覆盖参数")
        return
    if task in {"pond-map", "kb-recognition"}:
        if any(value is not None for value in (actor_id, company_id, station_id)):
            raise ValueError("塘图与病虫害识别任务按持久队列逐笔授权处理，不接受公司或人员过滤参数")
    elif actor_id is None or company_id is None:
        raise ValueError("该任务必须明确指定公司和具有相应权限的操作者")
    elif task != "weather" and station_id is not None:
        raise ValueError("只有天气任务接受基地参数")
    if task == "weather" and station_id is None:
        raise ValueError("天气刷新必须明确指定基地")


def check_task(service, task, **options):
    check_arguments(task, **options)
    if service is None:
        raise RuntimeError("农事运行服务未启用，任务未启动")
    # 新评价器直接用数据库读数函数，不依赖 iot_reader；
    # 通知通道全部未配置也能运行（只产生“未配置”的跳过记录）。
    if task == "notifications" and getattr(service, "alert_channels", None) is None:
        raise RuntimeError("预警通知通道未初始化，通知任务未启动")
    if task == "pond-map" and service.pond_map_provider is None:
        raise RuntimeError("塘图识别服务未配置，任务未启动")
    # kb-recognition 不在这里因未配置报错：识别开关关着时进程空转、不认领（见 kb_recognition_worker.run_once）
    # camera-ai 同理
    if task == "weather":
        provider = service.weather_provider
        if not getattr(provider, "configured", False) or not callable(
            getattr(provider, "get_forecast", None)
        ):
            raise RuntimeError("24小时天气预报服务未配置，天气任务未启动")


def check_task_scope(service, task, *, actor_id, company_id, station_id=None, all_companies=False):
    if all_companies:
        task_scopes.check(service)
        return
    if task in {"pond-map", "kb-recognition"}:
        return

    def read(tx):
        if not tx.one("SELECT 1 FROM iot.organizations WHERE organization_id=%s AND status='ACTIVE'",
                      (tx.org,)):
            raise RuntimeError("任务所属公司不可用")
        if task == "evaluate":
            tx.require("iot.alerts.read")
            tx.require("iot.telemetry.read")
        elif task == "notifications":
            tx.require("iot.alerts.read")
        elif task == "weather":
            alert_weather.configuration_target(tx, station_id)
            if not alert_weather._source(tx, station_id):
                raise RuntimeError("基地天气来源未配置")
        elif task == "lab-documents":
            tx.require("lab.edit")
        elif task == "koi-routine":
            koi_manual.require_koi(tx)
            tx.require("iot.telemetry.read")
            tx.require("iot.alerts.configure")
        elif task == "camera-routine":
            if not tx.one("SELECT 1 FROM farm.cameras WHERE organization_id=%s AND status='ACTIVE' LIMIT 1",
                          (tx.org,)):
                raise RuntimeError("这家公司没有在用的相机")

    service.run({"user_id": actor_id, "_independent_runtime_task": True}, company_id, read)


def refresh_weather_once(service, actor, company_id, station_id, *, interval_seconds, now=None):
    """同一任务身份的时槽命令可重放，已经FETCHING的旧请求不会再次调用供应商。"""
    if type(interval_seconds) is not int or interval_seconds < 1:
        raise ValueError("任务间隔必须明确填写为正整数秒")
    at = now or datetime.now(UTC)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("天气刷新时间必须包含时区")
    slot = int(at.timestamp()) // interval_seconds

    def prepare(tx):
        alert_weather.configuration_target(tx, station_id)
        source = alert_weather._source(tx, station_id)
        version = source["version"] if source else 0
        if not version:
            raise RuntimeError("基地天气来源未配置，未调用天气服务")
        # shortcut: 时槽防重限定固定身份和间隔；跨身份调度须先增加全局租约。
        command = uuid5(
            NAMESPACE_URL,
            f"huahai:weather-refresh:{company_id}:{station_id}:{version}:{interval_seconds}:{slot}",
        )
        body = alert_weather.Refresh(
            client_command_id=command,
            expected_version=version,
            reason="定时刷新24小时天气预报",
        )
        return alert_weather.prepare_refresh(tx, station_id, body)

    prepared = service.run(actor, company_id, prepare)
    request_id = prepared["request"]["request_id"]
    claim = service.run(actor, company_id, lambda tx: alert_weather.claim_refresh(tx, request_id))
    if not claim["claimed"]:
        return {"request_id": request_id, "status": claim["status"], "replayed": True}
    try:
        value = weather_forecast.for_station(
            prepared["station"], service.weather_provider, prepared["proof"], horizon_hours=24
        )
    except Exception:
        value = {"state": "ERROR", "reason_code": "WEATHER_PROVIDER_ERROR", "items": []}
    result = service.run(
        actor, company_id, lambda tx: alert_weather.finish_refresh(tx, request_id, value)
    )
    return {**result, "replayed": False}


def _catalog_scope(service):
    from huahai_iot.metric_catalog import catalog_scope

    repository = getattr(service, "repository", None)
    return (catalog_scope(repository.runtime_metric_catalog())
            if getattr(repository, "metric_catalog_loader", None) else nullcontext())


def evaluate_once(service, actor, company_id, *, now=None, interval_seconds=None):
    """预警评价一轮：一个公司一个事务。

    隔离级别沿用 service.run 的 SERIALIZABLE，不单独降级。事务开始前独占本公司的预警排队锁
    （alert_cases.case_lock）：与认领/处理/备注、通知规划互斥，不再在事务内撞行锁变成 40001，
    也消除“评价器先锁报告再改预警、认领者先锁预警再等报告”的死锁窗口。仍可能的序列化冲突由
    repository.run 最多重试 3 次，仍冲突则抛 503，由外层任务循环记录并等待一个间隔后再来，不会空转。
    """
    with _catalog_scope(service), _alert_queue(service, company_id):
        return service.run(
            actor,
            company_id,
            lambda tx: alert_engine.evaluate(tx, now=now, interval_seconds=interval_seconds),
        )


def _alert_queue(service, company_id):
    connect_factory = getattr(getattr(service, "repository", None), "connect_factory", None)
    return alert_cases.case_lock(connect_factory, company_id, exclusive=True)


def notify_once(service, actor, company_id, *, now=None):
    """通知一轮：先规划（写发送行，通道未配置记 SKIPPED），再分发到期的发送行。"""
    at = now or datetime.now(UTC)
    channels = service.alert_channels
    # 规划会改预警的通知计时列：与认领/处理排队，见 evaluate_once
    with _alert_queue(service, company_id):
        planned = service.run(
            actor, company_id, lambda tx: alert_delivery.plan(tx, now=at, channels=channels)
        )
    sent = alert_delivery.dispatch(service, actor, company_id, channels=channels, now=at)
    # 保险接收人（平台级发送记录，同一任务身份、公司级事务）
    try:
        insurer = insurer_notify.dispatch(service, actor, company_id, channels)
    except Exception as error:
        # 保险部分出错不影响养殖公司这一轮（已各自提交），下一轮再来
        logging.getLogger(__name__).warning(
            "insurer alert dispatch failed for company %s (%s)", company_id, type(error).__name__
        )
        insurer = 0
    return {"planned": planned, **sent, "processed": bool(planned or sum(sent.values()) or insurer)}


KOI_SUMMARY_BATCHES = 20


AI_SCHEDULE_SECONDS = 600
_ai_schedule_clock = None  # 测试可替换成返回带时区时间的函数
_ai_schedule_last: dict[str, datetime] = {}
_ai_schedule_lock = threading.Lock()


def _ai_schedule_due(company_id, at):
    """同一进程里每家公司排期节流：距上次满 10 分钟，或北京时间换了钟点，才再排；启动后第一轮立即排。"""
    key = str(company_id)
    local = at.astimezone(ai_report_worker.LOCAL)
    hour = local.replace(minute=0, second=0, microsecond=0)
    with _ai_schedule_lock:
        last = _ai_schedule_last.get(key)
        if last is not None and (local - last).total_seconds() < AI_SCHEDULE_SECONDS and (
            hour == last.replace(minute=0, second=0, microsecond=0)
        ):
            return False
        _ai_schedule_last[key] = local
        return True


def ai_reports_once(service, actor_id, company_id, *, now=None):
    """AI 分析报告一轮：先把到期的各期排进队列（节流），再领一条任务做完（各步各自事务）。

    排期出错只记日志，不影响领任务。"""
    at = now or (_ai_schedule_clock or (lambda: datetime.now(ai_report_worker.LOCAL)))()
    scheduled = 0
    if _ai_schedule_due(company_id, at):
        try:
            scheduled = ai_report_worker.schedule(service, actor_id, company_id, now=at)
        except Exception as error:
            logging.getLogger(__name__).warning(
                "AI 分析报告排期失败，本轮照常领任务：公司 %s（%s）",
                company_id, ai_report_worker.reason_code(error) or type(error).__name__,
            )
    processed = ai_report_worker.run_once(service, actor_id, company_id)
    return {"scheduled": scheduled, "processed": processed}


def koi_routine_once(service, actor, company_id, *, now=None):
    """锦鲤鱼池例行一轮：先开启新接探头的默认预警，再补当天的每日摘要，再清作废视频的文件，
    最后出上个月的月度报告（到点才出，每月一次）；各步各自事务。

    摘要的模型客户端由 runtime 装配（三个开关都开才有），没有时出规则文字。
    清视频文件失败只记日志，不影响预警和摘要（下一轮再清）；月度报告出错同样只记日志，不影响前三步的结果。"""
    at = now or datetime.now(UTC)
    with _catalog_scope(service):
        seeded = service.run(actor, company_id, koi_alerts.seed_unit_items)
        provider = getattr(service, "koi_summary_provider", None)
        summaries, attempted = 0, set()
        # 摘要分批：每批一个事务、最多 3 口塘（模型在事务内调用），本轮最多 KOI_SUMMARY_BATCHES 批；
        # 处理过（含数据不足跳过）的塘本轮不再选，下一轮再试
        for _ in range(KOI_SUMMARY_BATCHES):
            handled = []

            def batch(tx, handled=handled):
                handled.clear()  # 串行化冲突重试时从头记
                return koi_summary.run_once(tx, provider, at, exclude=frozenset(attempted), handled=handled)

            summaries += service.run(actor, company_id, batch)
            if not handled:
                break
            attempted.update(handled)
        purged = _purge_koi_videos(service, actor, company_id, at)
        monthly = _koi_monthly_report(service, actor, company_id, at)
    return {"seeded": seeded, "summaries": summaries, "purged": purged, "monthly": monthly}


def _koi_monthly_report(service, actor, company_id, at):
    try:
        return koi_monthly_worker.run_once(service, actor, company_id, now=at)
    except Exception as error:  # run_once 本身不抛；这里兜底，保证前三步的结果照常返回
        logging.getLogger(__name__).error(
            "锦鲤月度报告这一轮出错，下一轮再试：公司 %s（%s）", company_id, type(error).__name__)
        return "failed"


def _purge_koi_videos(service, actor, company_id, at):
    root = getattr(service, "private_storage_root", None)
    if root is None:
        return 0
    try:
        return service.run(actor, company_id, lambda tx: koi_fish_photos.purge_video_files(
            tx, storage_root=root, now=at))
    except Exception:
        logging.getLogger(__name__).error(
            "锦鲤视频文件清理失败，下一轮重试：公司 %s", company_id, exc_info=True)
        return 0


def incomplete(result):
    return (
        result.get("status") in {"PENDING", "FETCHING", "FAILED", "STALE"}
        or result.get("state") in {"NOT_CONFIGURED", "PREFLIGHT_WAIT"}
        or bool(result.get("company_rules", {}).get("deferred_rules"))
        or bool(result.get("failed") or result.get("failed_units") or result.get("pending")
                or result.get("has_more"))
    )


def beat_interval(interval_seconds, pass_seconds):
    """评价器心跳记录的“实际间隔”：--all-companies 下同一公司两次评价相隔一整遍公司 + 配置间隔。

    还没走完第一遍时用配置间隔；上限 3600（心跳表 CHECK）。
    """
    if pass_seconds is None:
        return interval_seconds
    return max(interval_seconds, min(3600, interval_seconds + math.ceil(max(0.0, pass_seconds))))


def run_once(service, task, *, interval_seconds, actor_id=None, company_id=None, station_id=None, now=None,
             all_companies=False, beat_interval_seconds=None):
    check_task(
        service, task, interval_seconds=interval_seconds,
        actor_id=actor_id, company_id=company_id, station_id=station_id, all_companies=all_companies,
    )
    if all_companies:
        return task_scopes.run_once(service, task, lambda actor, company, station: run_once(
            service, task, interval_seconds=interval_seconds, actor_id=actor,
            company_id=company, station_id=station, now=now,
        ))
    if task == "pond-map":
        return {"processed": pond_map_worker.run_once(service)}
    if task == "kb-recognition":
        return {"processed": kb_recognition_worker.run_once(service)}
    if task == "quality-reports":
        return quality_report_worker.run_once(service, actor_id, company_id)
    if task == "lab-documents":
        return lab_document_worker.run_once(service, actor_id, company_id)
    if task == "ai-reports":
        return ai_reports_once(service, actor_id, company_id, now=now)
    actor = {"user_id": actor_id, "_independent_runtime_task": True}
    if task == "evaluate":
        return evaluate_once(
            service, actor, company_id, now=now, interval_seconds=beat_interval_seconds or interval_seconds
        )
    if task == "notifications":
        return notify_once(service, actor, company_id, now=now)
    if task == "koi-routine":
        return koi_routine_once(service, actor, company_id, now=now)
    if task in {"camera-routine", "camera-ai"}:
        result = (camera_routine.camera_routine_once(service, actor, company_id, now=now)
                  if task == "camera-routine"
                  else camera_ai_worker.camera_ai_once(service, actor, company_id))
        # 补上公司轮转认的失败标记，有没做成的时这一轮不会报成“已结束”
        return {**result, "status": "FAILED"} if result.get("state") == "failed" else result
    return refresh_weather_once(
        service, actor, company_id, station_id, interval_seconds=interval_seconds, now=now
    )


@contextmanager
def _stop_signals(stop_event=None):
    stopping = stop_event if stop_event is not None else threading.Event()
    handlers = {}
    try:
        if stop_event is None:
            for sig in (signal.SIGTERM, signal.SIGINT):
                handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda *_: stopping.set())
        yield stopping
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def run_forever(service, task, *, interval_seconds, stop_event=None, **options):
    check_task(service, task, interval_seconds=interval_seconds, **options)
    with _stop_signals(stop_event) as stopping:
        if options.get("all_companies"):
            loop = {"pass_seconds": None}  # 最近一整遍公司范围的用时（评价器心跳用）

            def finished_pass(seconds):
                loop["pass_seconds"] = seconds

            def operation(actor, company, station):
                return run_once(service, task, interval_seconds=interval_seconds,
                                actor_id=actor, company_id=company, station_id=station,
                                beat_interval_seconds=beat_interval(interval_seconds, loop["pass_seconds"]))
            task_scopes.run_forever(service, task, operation,
                                    interval_seconds=interval_seconds, stopping=stopping,
                                    on_pass=finished_pass)
            return
        while not stopping.is_set():
            result = {}
            try:
                result = run_once(service, task, interval_seconds=interval_seconds, **options)
                if incomplete(result):
                    logging.getLogger(__name__).warning("%s任务本轮未完成，请核对持久状态", TASKS[task])
                else:
                    logging.getLogger(__name__).info("%s任务本轮已结束，请以持久记录核对结果", TASKS[task])
            except Exception:
                logging.getLogger(__name__).error("%s任务失败，请核对配置、权限和持久状态", TASKS[task])
            stopping.wait(0 if result.get("has_more") or result.get("processed") else interval_seconds)


def main(argv=None, *, service_factory=None):
    parser = argparse.ArgumentParser(description="农事单任务进程；默认只检查，显式执行才处理任务")
    parser.add_argument("--task", choices=TASKS, required=True)
    parser.add_argument("--company-id", type=UUID)
    parser.add_argument("--actor-id", type=UUID, help="固定任务身份；同基地天气副本必须复用同一身份")
    parser.add_argument("--station-id", type=UUID, help="天气任务明确绑定的基地，不扫描其他基地")
    parser.add_argument("--all-companies", action="store_true", help="按受保护范围自动轮转所有有效公司")
    parser.add_argument(
        "--interval-seconds", type=int, required=True,
        help="间隔秒数；同基地天气副本须相同，变更前先停止旧调度",
    )
    parser.add_argument(
        "--execute", action="store_true", help="执行所选任务，通知和塘图可调用已配置的外部服务"
    )
    parser.add_argument("--once", action="store_true", help="只执行一轮，未完成的持久任务留待后续核对")
    args = parser.parse_args(argv)
    options = {
        "actor_id": args.actor_id, "company_id": args.company_id, "station_id": args.station_id,
        "interval_seconds": args.interval_seconds,
        "all_companies": args.all_companies,
    }
    try:
        check_arguments(args.task, **options)
        if args.once and not args.execute:
            raise ValueError("单次处理须同时明确允许执行任务")
        if service_factory is None:
            from .runtime import build_farm_service

            service_factory = lambda: build_farm_service(task=args.task)  # noqa: E731
        service = service_factory()
        check_task(service, args.task, **options)
        check_task_scope(service, args.task, actor_id=args.actor_id, company_id=args.company_id,
                         station_id=args.station_id, all_companies=args.all_companies)
        if not args.execute:
            print("运行参数、依赖与任务权限检查通过；没有领取任务、发出通知或调用外部服务")
        elif args.once:
            with _stop_signals() as stopping:
                if stopping.is_set():
                    return 0
                result = run_once(service, args.task, **options)
            if incomplete(result):
                print("任务本轮未完成；请核对原持久状态，没有自动重发未决请求")
                return 1
            print("任务一轮已结束；结果以持久记录为准，不代表现场或收件验收")
        else:
            run_forever(service, args.task, **options)
    except Exception:
        print("任务未启动或本轮失败；请核对运行配置、权限及持久状态，未输出私密错误内容")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
