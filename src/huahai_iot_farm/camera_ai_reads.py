"""摄像头照片的 AI 结论、整季变化、存证核对：只读。

AI 数据只给电脑后台：“只看大屏”的人看照片时没有结论，整季变化回 403；存证是全公司的，只给公司负责人。
大屏和保险公司走 camera_reads，那里没有 AI 数据。接口不返回模型原话、参数和成本。"""

import hashlib
import logging
import os
import stat
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from . import camera_section
from . import pond_map_service as maps
from .camera_ai_prompt import LEVEL_ORDER, PHENOLOGY_ORDER
from .repository import fail

log = logging.getLogger(__name__)
# 后台任务只看平台 7 天内收到的照片（farm.runtime_task_scopes 同一口径）：过了就不会再做
KEEP_TRYING = timedelta(days=7)
CURRENT_DAYS = 7


def can_see(tx) -> bool:
    return tx.membership()["role_code"] not in ("SCREEN_VIEWER", "INSURER_VIEWER")


def _state(passes: list[dict], fresh: bool) -> dict:
    """passes：这张照片已有的记录，按第几步排。"""
    first = passes[0] if passes else None
    second = passes[1] if len(passes) > 1 else None
    done = next((p for p in (second, first) if p and p["status"] == "SUCCEEDED"), None)
    review = None
    if first and first["next_step"] and not second:
        review = "WAITING" if fresh else "MISSED"
    reason = None
    if done:
        state = "DONE"
    elif first is None:
        state = "WAITING" if fresh else "NOT_RUN"
    elif first["status"] == "NOT_RUN":
        state, reason = "NOT_RUN", first["error_code"]
    else:
        state = "WAITING" if review == "WAITING" else "FAILED"
    keys = ("role", "status", "error_code", "model", "created_at", "result")
    return {
        "state": state,
        "reason": reason,
        "final": done["role"] if done else None,
        "review": review,
        "passes": [{key: p[key] for key in keys} for p in passes],
    }


def photo_ai(tx, photo_ids: list[UUID], *, now: datetime) -> dict[str, dict | None]:
    """每张照片的 AI 结论，一次查完。不在 AI 轮次里的、当前账号不能看结论的，值是 None。
    照片能不能看由调用方先判断。"""
    found: dict[str, dict | None] = {str(photo_id): None for photo_id in photo_ids}
    if not found or not can_see(tx):
        return found
    rows = tx.all(
        """SELECT p.photo_id,p.received_at,j.pass_no,j.role,j.status,j.error_code,j.next_step,j.model,
            j.created_at,j.result
        FROM farm.camera_photos p
        JOIN farm.camera_rounds r
            ON r.organization_id=p.organization_id AND r.round_id=p.round_id AND r.ai_round
        LEFT JOIN farm.camera_ai_judgments j ON j.organization_id=p.organization_id AND j.photo_id=p.photo_id
        WHERE p.organization_id=%s AND p.photo_id=ANY(%s::uuid[]) AND p.kind='DAY_ROUND'
        ORDER BY p.photo_id,j.pass_no""",
        (tx.org, list(found)),
    )
    passes: dict[str, list[dict]] = {}
    received = {}
    for row in rows:
        key = str(row["photo_id"])
        received[key] = row["received_at"]
        passes.setdefault(key, [])
        if row["pass_no"]:
            passes[key].append(row)
    for key, done in passes.items():
        found[key] = _state(done, now - received[key] < KEEP_TRYING)
    return found


def tally(values: list[str | None], order: tuple[str, ...]) -> dict | None:
    """说得最多的那个；并列时都给，按 order 排。total 连看不出的也算；没有一个说得出来就是 None。"""
    votes = Counter(value for value in values if value in order)
    if not votes:
        return None
    count = max(votes.values())
    top = [value for value in order if votes[value] == count]
    return {"values": top, "count": count, "total": len(values)}


def season(tx, unit_id: UUID, *, days: int, now: datetime) -> dict:
    """一块地最近 days 天（含今天）的物候、花量、挂果。"""
    camera_section._field(tx, unit_id)
    if not can_see(tx):
        fail("SCOPE_FORBIDDEN", "当前账号不能查看 AI 分析", 403)
    today = now.astimezone(camera_section.BEIJING).date()
    start = today - timedelta(days=days - 1)
    rows = tx.all(
        """SELECT d.day,d.purpose,d.sample_tree_id,d.photo_id,d.phenology,d.flower,d.fruit,t.code,t.name
        FROM farm.orchard_phenology_days d
        LEFT JOIN farm.sample_trees t
            ON t.organization_id=d.organization_id AND t.tree_id=d.sample_tree_id
        WHERE d.organization_id=%s AND d.unit_id=%s AND d.day BETWEEN %s AND %s
        ORDER BY d.day,t.code,d.sample_tree_id""",
        (tx.org, unit_id, start, today),
    )
    by_day: dict[date, dict[str, list[dict]]] = {}
    trees: dict[str, dict] = {}
    for row in rows:
        by_day.setdefault(row["day"], {}).setdefault(row["purpose"], []).append(row)
        if row["purpose"] == "TREE":
            tree = trees.setdefault(str(row["sample_tree_id"]), {
                "tree_id": row["sample_tree_id"], "code": row["code"], "name": row["name"], "days": []})
            keys = ("day", "phenology", "flower", "fruit", "photo_id")
            tree["days"].append({key: row[key] for key in keys})
    field = []
    for day, kinds in by_day.items():
        # 特写比全景看得准：当天有特写就只用特写
        basis = "TREE" if "TREE" in kinds else "PANORAMA"
        seen = kinds[basis]
        field.append({
            "day": day,
            "basis": basis,
            "phenology": tally([row["phenology"] for row in seen], PHENOLOGY_ORDER),
            "flower": tally([row["flower"] for row in seen], LEVEL_ORDER),
            "fruit": tally([row["fruit"] for row in seen], LEVEL_ORDER),
        })
    recent = field and field[-1]["day"] > today - timedelta(days=CURRENT_DAYS)
    return {
        "from": start,
        "to": today,
        "current": field[-1] if recent else None,
        "field": field,
        "trees": sorted(trees.values(), key=lambda tree: tree["code"] or ""),
    }


def _owner_only(tx):
    maps.member(tx)
    if not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", "只有公司负责人可以查看存证", 403)


def evidence_days(tx, *, before: date | None, limit: int) -> dict:
    """每日摘要，新的在前；before 原样传回上一页的 next_before。"""
    _owner_only(tx)
    rows = tx.all(
        """SELECT day,photo_count,judgment_count,digest,sealed_at FROM farm.camera_evidence_days
        WHERE organization_id=%s AND (%s::date IS NULL OR day<%s::date) ORDER BY day DESC LIMIT %s""",
        (tx.org, before, before, limit + 1),
    )
    items = rows[:limit]
    return {"items": items, "next_before": items[-1]["day"] if len(rows) > limit else None}


def _same_file(path: Path, sha256: str) -> bool:
    """文件还在、内容没变。分块读，不把整张图放进内存。
    读不动（没权限、磁盘出错）说明不了照片有没有被换，抛 OSError。"""
    try:
        # 不跟链接；NONBLOCK：万一被换成管道也不会卡住
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError:
        if path.is_symlink():
            return False
        raise
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return False
    with os.fdopen(descriptor, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == sha256


def evidence_check(tx, day: date) -> dict:
    """重算这天到最新一天的摘要，并列出这天收到的原图。对不上记错误日志，不推送消息。
    照片文件由 evidence_files 在事务结束后核对，免得读文件时一直占着数据库连接。"""
    _owner_only(tx)
    found = tx.one("SELECT farm.camera_evidence_check(%s) AS value", (day,))["value"]
    # 先记摘要的结果：照片目录不可用时后面会回 503，不能把这条丢了
    if found["state"] in ("CHANGED", "CHAIN_BROKEN"):
        log.error("摄像头存证对不上：公司 %s，%s，%s，从 %s 起", tx.org, day, found["state"],
                  found["broken_day"] or day)
    photos = tx.all(
        """SELECT photo_id,asset_id,sha256 FROM farm.camera_photos WHERE organization_id=%s
        AND received_at>=%s::date::timestamp AT TIME ZONE 'Asia/Shanghai'
        AND received_at<(%s::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai' ORDER BY photo_id""",
        (tx.org, day, day),
    )
    return {"found": found, "photos": photos}


def evidence_files(checked: dict, *, organization_id: UUID, day: date, root: Path | None) -> dict:
    """把这天的每张原图重算一遍指纹，合成接口要的返回。对不上记错误日志。"""
    bad = []
    for photo in checked["photos"]:
        path = camera_section.photo_path(root, photo["asset_id"])
        try:
            same = _same_file(path, photo["sha256"])
        except OSError as exc:
            log.error("摄像头存证核对时照片读不出来：照片 %s，%s", photo["photo_id"], type(exc).__name__)
            fail("CAMERA_STORAGE_UNAVAILABLE", "摄像头照片暂时无法读取，请联系管理员", 503)
        if not same:
            bad.append(str(photo["photo_id"]))
    # 最后再核对一次目录：核对到一半目录没了，剩下的不能算成“不见了”；这天没有照片时也靠它
    camera_section.photo_path(root, organization_id)
    if bad:
        log.error("摄像头存证的照片文件被换过或不见了：公司 %s，%s，%s 张，前几张 %s",
                  organization_id, day, len(bad), "、".join(bad[:10]))
    return checked["found"] | {"bad_files": len(bad)}
