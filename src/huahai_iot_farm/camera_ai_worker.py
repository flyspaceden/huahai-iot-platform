"""果园摄像头 AI 看照片：后台任务 camera-ai 的一轮（由 runtime_tasks 按公司轮转调用）。

每张照片最多两步：第 1 步便宜模型初筛，第 2 步好模型复核或抽查。同一张照片同一步最多调一次模型：
真要发请求之前先占位并提交（farm.camera_ai_claims），没占上就不发；占了位却一直没有结论的（进程被杀、
写库失败），10 分钟后记“中断”，不重调。模型答完却写不进库时隔几秒重试，还不行就停掉这一轮，
不接着花下一张的钱。结论只追加，写进去就改不了。
模型连续失败时越隔越久才试一次，每次换一张还没看过的照片。
日志只写编号和错误码，不写照片内容、模型原话、密钥、公司名。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import stat
import time
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from huahai_billing import meter
from huahai_billing.meter import BillingDenied, billing_call

from . import camera_ai_prompt as prompts
from . import kb_recognition_knowledge as kb
from .ai_denial import denial_code
from .camera_ai_provider import PARAMS, CameraAiError, cost_yuan
from .camera_section import photo_path
from .kb_recognition_provider import Usage, downscale
from .kb_recognition_worker import _usage
from .repository import FarmError

log = logging.getLogger(__name__)

FEATURE = "ORCHARD_CAMERA"
MAX_CALLS = 20
MAX_SECONDS = 300
# 一家公司一天（北京时间）最多调这么多次，防盒子出错反复传照片时一直花钱。
# 正常一台盒子 5 个视角、每天 2 轮，最多 20 次；到了上限剩下的照片第二天再看
MAX_DAILY_CALLS = 300
RETRY_MINUTES = 10
MAX_RETRY_MINUTES = 240
MAX_IMAGE_BYTES = 20_000_000
# 花过钱的结论写不进库时隔几秒再写；加起来远小于 10 分钟，不会和“中断”撞上
SAVE_WAITS = (2, 5, 10, 20)
_clock = time.monotonic
_sleep = time.sleep
# 库里存不进的字符：空字符和半个代理对（Python 字符串里剩下的代理码都是不成对的）
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")

INTERRUPTED = """
SELECT c.photo_id,c.pass_no,j1.next_step FROM farm.camera_ai_claims c
LEFT JOIN farm.camera_ai_judgments j1 ON j1.photo_id=c.photo_id AND j1.pass_no=1
WHERE c.organization_id=%s AND c.claimed_at<clock_timestamp()-interval '10 minutes'
  AND NOT EXISTS(SELECT 1 FROM farm.camera_ai_judgments j WHERE j.photo_id=c.photo_id AND j.pass_no=c.pass_no)
"""

# 模型最后一次答话之后的失败；“中断”说不准是不是模型的事，不算
FAILURES = """
SELECT count(*) AS failures,
  floor(extract(epoch FROM clock_timestamp()-max(created_at)))::bigint AS seconds_since
FROM farm.camera_ai_judgments
WHERE organization_id=%(org)s AND status='FAILED' AND error_code<>'CAMERA_AI_INTERRUPTED'
  AND created_at>coalesce((SELECT max(created_at) FROM farm.camera_ai_judgments
    WHERE organization_id=%(org)s AND status IN('SUCCEEDED','INVALID_RESULT')),'-infinity')
"""

CALLED_TODAY = """
SELECT count(*) AS calls FROM farm.camera_ai_claims WHERE organization_id=%s
  AND claimed_at>=date_trunc('day',clock_timestamp() AT TIME ZONE 'Asia/Shanghai')
    AT TIME ZONE 'Asia/Shanghai'
"""

# 平台 7 天内收到、还没做第 1 步或在等第 2 步的照片；已经占了位的（别的进程正在看）不拿
WAITING = """
SELECT p.photo_id,p.unit_id,p.asset_id,p.sha256,v.purpose,j1.next_step,f.crop_code,k.name AS crop_name,
  extract(month FROM p.captured_at AT TIME ZONE 'Asia/Shanghai')::int AS month
FROM farm.camera_photos p
JOIN farm.camera_rounds r ON r.organization_id=p.organization_id AND r.round_id=p.round_id AND r.ai_round
JOIN farm.camera_views v ON v.view_id=p.view_id
LEFT JOIN farm.camera_ai_judgments j1 ON j1.photo_id=p.photo_id AND j1.pass_no=1
LEFT JOIN farm.field_profiles f ON f.organization_id=p.organization_id AND f.unit_id=p.unit_id
LEFT JOIN farm.crops k ON k.crop_code=f.crop_code
WHERE p.organization_id=%s AND p.kind='DAY_ROUND' AND p.received_at>=clock_timestamp()-interval '7 days'
  AND (j1.photo_id IS NULL OR j1.next_step IS NOT NULL)
  AND NOT EXISTS(SELECT 1 FROM farm.camera_ai_judgments j2 WHERE j2.photo_id=p.photo_id AND j2.pass_no=2)
  AND NOT EXISTS(SELECT 1 FROM farm.camera_ai_claims c WHERE c.photo_id=p.photo_id
    AND c.pass_no=CASE WHEN j1.photo_id IS NULL THEN 1 ELSE 2 END)
ORDER BY p.captured_at DESC,p.photo_id DESC
"""


class _Stop(Exception):
    """照片目录、密钥、知识库读不到，或模型调用出错：停掉这一轮。只带错误码。"""


class _Lost(Exception):
    """这一步已经被别的进程占了，或占位没提交成功：跳过这张。"""


class _PhotoInvalid(Exception):
    """照片文件不在、和登记的指纹对不上，或打不开。"""


def _code(error) -> str:
    return getattr(error, "code", None) or type(error).__name__


def _next_step(photo_id, status, result=None):
    if status != "SUCCEEDED" or prompts.needs_review(result):
        return "REVIEW"
    return "SPOT" if prompts.spot_check(photo_id) else None


def _read_image(root, photo) -> bytes:
    path = photo_path(root, photo["asset_id"])  # 目录不可用时抛 CAMERA_STORAGE_UNAVAILABLE，停掉这一轮
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise _PhotoInvalid from None
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_IMAGE_BYTES:
        raise _PhotoInvalid
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != photo["sha256"]:
        raise _PhotoInvalid
    try:
        return downscale(content)
    except (MemoryError, ImportError):
        raise  # 是本机的问题，不是照片坏：记下就再也不看了，不能怪到照片头上
    except Exception:
        raise _PhotoInvalid from None


class _Round:
    """一家公司的一轮。"""

    def __init__(self, service, actor, company_id):
        self.service, self.actor, self.org = service, actor, company_id
        self.provider = service.camera_ai_provider
        self.calls = self.judged = 0
        self.failed = False

    def run(self, operation):
        return self.service.run(self.actor, self.org, operation)

    def result(self, state=None):
        state = state or ("failed" if self.failed else None)
        return {"calls": self.calls, "judged": self.judged, **({"state": state} if state else {})}

    # ── 写库 ──────────────────────────────────────────────────────────────────

    def claim(self, photo_id, pass_no):
        def insert(tx):
            # 别的进程可能刚写了“未分析”，那种行没有占位
            if tx.one("SELECT 1 FROM farm.camera_ai_judgments WHERE photo_id=%s AND pass_no=%s",
                      (photo_id, pass_no)):
                raise _Lost
            tx.execute("INSERT INTO farm.camera_ai_claims(photo_id,pass_no,organization_id) VALUES(%s,%s,%s)",
                       (photo_id, pass_no, tx.org))

        try:
            self.run(insert)
        except FarmError as error:
            # 唯一冲突、反复的序列化冲突、提交时断线，都当没占上
            if error.code in {"VERSION_CONFLICT", "RETRYABLE_UNAVAILABLE"}:
                raise _Lost from None
            raise

    def judge(self, photo_id, pass_no, role, status, *, claimed=True, retry_id=None, **values):
        row = {"judgment_id": retry_id or uuid4(), "organization_id": self.org, "photo_id": photo_id,
               "pass_no": pass_no, "role": role, "status": status, **values}
        columns, marks = ",".join(row), ",".join(["%s"] * len(row))

        def insert(tx):
            # 自己没占位时，别的进程占着就让它写，免得它花钱得来的结论写不进去
            if not claimed and tx.one("SELECT 1 FROM farm.camera_ai_claims WHERE photo_id=%s AND pass_no=%s",
                                      (photo_id, pass_no)):
                raise _Lost
            # 重试时：上一次其实已经写进去了，只是断线没收到回话
            if retry_id and tx.one("SELECT 1 FROM farm.camera_ai_judgments WHERE judgment_id=%s",
                                   (retry_id,)):
                return
            # 列名只来自本文件的固定写法
            tx.execute(f"INSERT INTO farm.camera_ai_judgments({columns}) VALUES({marks})", list(row.values()))

        try:
            self.run(insert)
        except FarmError as error:
            if error.code == "VERSION_CONFLICT":  # 这一步已经有结论了
                raise _Lost from None
            raise
        self.judged += 1

    def save_paid(self, photo_id, pass_no, *args, **values):
        """写花过钱的结论：断线、数据库忙就隔几秒再写；写不成就停掉这一轮。"""
        judgment_id = uuid4()
        for wait in (*SAVE_WAITS, None):
            try:
                return self.judge(photo_id, pass_no, *args, retry_id=judgment_id, **values)
            except _Lost:
                log.error("摄像头照片 %s 第 %s 步已有别的结论，这次花过钱的没写进去", photo_id, pass_no)
                raise _Stop("CAMERA_AI_ALREADY_JUDGED") from None
            except Exception as error:
                if wait is None or _code(error) != "RETRYABLE_UNAVAILABLE":
                    log.error("摄像头照片 %s 第 %s 步花过钱的结论没写进去（%s）",
                              photo_id, pass_no, _code(error))
                    raise _Stop(_code(error)) from None
            _sleep(wait)

    def close_interrupted(self):
        for row in self.run(lambda tx: tx.all(INTERRUPTED, (tx.org,))):
            first = row["pass_no"] == 1
            try:
                self.judge(row["photo_id"], row["pass_no"], "SCREEN" if first else row["next_step"], "FAILED",
                           error_code="CAMERA_AI_INTERRUPTED", next_step="REVIEW" if first else None)
            except _Lost:
                continue
            log.warning("摄像头照片 %s 第 %s 步中断，不再重调", row["photo_id"], row["pass_no"])

    # ── 一张照片的一步 ──────────────────────────────────────────────────────────

    def look(self, photo, snapshots):
        """做这张照片该做的那一步。返回（模型答话了没有，第 1 步之后要做的下一步）。"""
        photo_id, step = photo["photo_id"], photo["next_step"]
        pass_no, role = (2, step) if step else (1, "SCREEN")
        claimed = False

        def not_run(code):
            self.judge(photo_id, pass_no, role, "NOT_RUN", claimed=claimed, error_code=code)
            return False, None

        snap = snapshots.get(photo["crop_code"])
        if snap is None:
            return not_run("CAMERA_AI_CROP_UNSUPPORTED" if photo["crop_code"] else "CAMERA_AI_CROP_MISSING")
        try:
            image = _read_image(self.service.camera_storage_root, photo)
        except _PhotoInvalid:
            log.error("摄像头照片 %s 的文件不在、对不上或打不开（CAMERA_AI_PHOTO_INVALID）", photo_id)
            return not_run("CAMERA_AI_PHOTO_INVALID")

        tenant, objects = str(self.org), [str(photo["unit_id"])]
        decision = meter.check(FEATURE, tenant_id=tenant, object_ids=objects)
        if not decision.allowed:
            return not_run("CAMERA_" + denial_code(decision.reason))

        settings = self.provider.settings
        model = settings.review_model if step else settings.screen_model
        asked = {"model": model, "prompt_version": prompts.PROMPT_VERSION, "knowledge_version": snap.version,
                 "params": Jsonb(PARAMS)}
        prompt = prompts.build_prompt(snap, crop_name=photo["crop_name"], purpose=photo["purpose"],
                                      month=photo["month"])

        def started():
            nonlocal claimed
            self.claim(photo_id, pass_no)
            claimed = True

        def after(status, result=None):
            return _next_step(photo_id, status, result) if pass_no == 1 else None

        def used(usage):
            counts = _usage(usage)  # 库里存不下的数当没有，成本也不照它算
            return {**counts, "cost_yuan": cost_yuan(settings.prices[model], Usage(**counts))}

        try:
            # 写结论也放在计费范围里：没写进库就等于没给用户，按“没采用”报
            with billing_call(FEATURE, tenant_id=tenant, source_id=str(photo_id), attempt=pass_no,
                              object_ids=objects) as call:
                reply = self.provider.look(model=model, prompt=prompt, image=image,
                                           on_attempt_started=started)
                self.calls += 1
                status, result = "SUCCEEDED", None
                try:
                    result = prompts.validate(reply.content, snap)
                except kb.InvalidResult:
                    call.reject()
                    status = "INVALID_RESULT"
                step_after = after(status, result)
                self.save_paid(
                    photo_id, pass_no, role, status, **asked, **used(reply.usage),
                    error_code=None if result else "CAMERA_AI_RESULT_INVALID", next_step=step_after,
                    model_reported=reply.model, result=Jsonb(result) if result else None,
                    raw_text=_UNSTORABLE.sub("\ufffd", reply.content)[: prompts.MAX_RAW],
                )
        except BillingDenied as denied:
            # 先问时放行、真要发时才被拒：请求没发出，但通常已经占了位
            return not_run("CAMERA_" + denial_code(denied.reason))
        except CameraAiError as error:
            if error.attempt_started:
                self.calls += 1
                # 写不成时已记日志；反正这一轮要停，日志里留模型的错误码
                with contextlib.suppress(_Stop):
                    self.save_paid(photo_id, pass_no, role, "FAILED", **asked, **used(error.usage),
                                   error_code=error.code, next_step=after("FAILED"))
            raise _Stop(error.code) from None
        return True, step_after

    # ── 一轮 ──────────────────────────────────────────────────────────────────

    def work(self):
        deadline = _clock() + MAX_SECONDS
        self.close_interrupted()
        streak = self.run(lambda tx: tx.one(FAILURES, {"org": tx.org}))
        failing = streak["failures"] > 0
        if failing:
            wait = min(RETRY_MINUTES * 2 ** min(streak["failures"] - 1, 10), MAX_RETRY_MINUTES)
            if streak["seconds_since"] < wait * 60:
                return self.result("waiting")
        photos = self.run(lambda tx: tx.all(WAITING, (tx.org,)))
        if not photos:
            return self.result()
        left = MAX_DAILY_CALLS - self.run(lambda tx: tx.one(CALLED_TODAY, (tx.org,)))["calls"]
        if left <= 0:
            return self.result("daily_limit")
        # 目录和知识库先查一遍再开始：不能等模型花了钱才发现存不了
        photo_path(self.service.camera_storage_root, photos[0]["asset_id"])
        kb.drug_terms()
        snapshots = {crop: kb.snapshot(crop) for crop in {p["crop_code"] for p in photos} & prompts.CROPS}

        second = [p for p in photos if p["next_step"]]
        first = [p for p in photos if not p["next_step"]]
        while (first or second) and self.calls < min(MAX_CALLS, left) and _clock() < deadline:
            # 平时先做完等第 2 步的；正在连续失败时拿没初筛的去试，免得一张照片两次机会都用在故障里
            queue = (first or second) if failing else (second or first)
            photo = queue.pop(0)
            try:
                answered, step = self.look(photo, snapshots)
            except _Lost:
                log.info("摄像头照片 %s 没占上，跳过", photo["photo_id"])
                continue
            except (_Stop, kb.KnowledgeUnavailable):
                raise
            except Exception as error:
                if _code(error) == "CAMERA_STORAGE_UNAVAILABLE":
                    raise
                self.failed = True
                log.error("摄像头照片 %s 这一步出错，先看下一张（%s）", photo["photo_id"], _code(error))
                continue
            if answered:
                failing = False
            if step:
                second.insert(0, {**photo, "next_step": step})
        # 只在调满的这一轮记：后面每分钟一轮，都记会刷到零点
        if self.calls >= left:
            log.error("AI 看照片今天已调满 %s 次，剩下的明天再看：公司 %s", MAX_DAILY_CALLS, self.org)
        return self.result()


def camera_ai_once(service, actor: dict, company_id: UUID) -> dict:
    """一家公司一轮，从不抛异常。返回 {"calls": 模型调用次数, "judged": 写入行数}，
    另有 state：disabled（开关没开）、waiting（连续失败，还没到再试的时间）、
    daily_limit（今天调满了）、failed（这一轮有没做成的）。"""
    if service.camera_ai_provider is None:
        return {"calls": 0, "judged": 0, "state": "disabled"}
    this = _Round(service, actor, company_id)
    try:
        return this.work()
    except Exception as error:
        code = str(error) if isinstance(error, _Stop) else _code(error)
        log.error("AI 看照片这一轮停了，下一轮再试：公司 %s（%s）", company_id, code)
        return this.result("failed")
