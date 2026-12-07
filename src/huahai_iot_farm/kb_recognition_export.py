"""AI 拍照识别：训练数据导出（服务器命令，只由平台运维执行）。

python -m huahai_iot_farm.kb_recognition_export \
    --company <公司UUID> --since YYYY-MM-DD --until YYYY-MM-DD --out <目录>

只导出“已判过对错”的记录：原图 + labels.jsonl（一行一组照片）。按照片组（全部 sha256 排序后拼接）去重，
标签取组内最新的平台判断，没有平台判断才取最新的公司判断；AI 结果取被选中那条判断所属任务的结果。
输出不含任何人名、手机号、备注、user_id，也不含原图存储编号。"""

import argparse
import hashlib
import json
import logging
import os
import re
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import UUID

BEIJING = timezone(timedelta(hours=8))
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}
SHA256 = re.compile(r"^[0-9a-f]{64}$")
ORIGIN_RANK = {"PLATFORM": 1, "COMPANY": 0}
# 约定里正确答案只有这些键（name 是病害名，不是人名）
ANSWER_KEYS = ("type", "species_key", "entry_id", "name")
EARLIEST = datetime.min.replace(tzinfo=UTC)
log = logging.getLogger(__name__)


class ExportRefused(ValueError):
    """导出前的参数或输出目录检查不通过（信息可以直接给运维看，不含私密内容）。"""


def _when(value) -> datetime:
    if isinstance(value, datetime):
        return value
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return EARLIEST
    return moment if moment.tzinfo is not None else EARLIEST


def photo_group(images: list[dict]) -> str:
    return "".join(sorted(str(image["sha256"]) for image in images))


def _image_name(image: dict) -> str:
    return f"{image['sha256']}.{EXTENSIONS.get(image.get('content_type'), 'bin')}"


def _ai_result(result) -> dict:
    result = result if isinstance(result, dict) else {}
    candidates = result.get("candidates") if isinstance(result.get("candidates"), list) else []
    return {
        "outcome": result.get("outcome"),
        "candidates": [
            {"entry_id": item.get("entry_id"), "likelihood": item.get("likelihood")}
            for item in candidates if isinstance(item, dict)
        ],
    }


def _answer(answer):
    if not isinstance(answer, dict):
        return None
    return {key: answer[key] for key in ANSWER_KEYS if key in answer}


def pick_labels(rows: list[dict]) -> list[dict]:
    """按照片组去重并选标签；只用白名单字段组装输出，不带任何个人信息。"""
    best: dict[str, tuple] = {}
    for row in rows:
        images = sorted(row.get("images") or [], key=lambda image: image["position"])
        if not images:
            continue
        group = photo_group(images)
        for review in row.get("reviews") or []:
            origin = review.get("reviewer_origin")
            if origin not in ORIGIN_RANK:
                continue
            # 平台判断优先；同来源取最新
            rank = (ORIGIN_RANK[origin], _when(review.get("created_at")))
            if group not in best or rank > best[group][0]:
                best[group] = (rank, row, images, review)
    labels = []
    ordered = sorted(best.items(), key=lambda item: (_when(item[1][1].get("created_at")), item[0]))
    for group, (_, row, images, review) in ordered:
        labels.append({
            "photo_group": group,
            "images": [_image_name(image) for image in images],
            "species_key": row.get("species_key"),
            "image_kind": row.get("image_kind"),
            "ai_result": _ai_result(row.get("result")),
            "label": {
                "verdict": review.get("verdict"),
                "answer": _answer(review.get("answer")),
                "reviewer_origin": review.get("reviewer_origin"),
            },
            "model": row.get("model"),
            "knowledge_version": row.get("knowledge_version"),
            "created_at": row.get("created_at"),
        })
    return labels


def _window(since: date, until: date) -> tuple[datetime, datetime]:
    if since > until:
        raise ExportRefused("开始日期不能晚于结束日期")
    # 北京时间整日，until 含当天
    start = datetime.combine(since, time(), BEIJING)
    return start, datetime.combine(until + timedelta(days=1), time(), BEIJING)


def _prepare_out(out_dir: Path) -> None:
    if out_dir.exists():
        if not out_dir.is_dir() or any(out_dir.iterdir()):
            raise ExportRefused("输出目录已存在且不是空目录")
    else:
        out_dir.mkdir(mode=0o700, parents=True)
    out_dir.chmod(0o700)


def _write_private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def _verified_bytes(root: Path, images: list[dict]) -> dict[str, bytes] | None:
    """读出这组全部原图并核 sha256；任何一张缺失、类型不认、内容不符都返回 None（整组跳过）。"""
    files = {}
    for image in images:
        sha = str(image.get("sha256") or "")
        if not SHA256.fullmatch(sha) or image.get("content_type") not in EXTENSIONS:
            return None
        try:
            raw = (root / str(UUID(str(image["asset_id"])))).read_bytes()
        except (OSError, ValueError, KeyError):
            return None
        if hashlib.sha256(raw).hexdigest() != sha:
            return None
        files[_image_name(image)] = raw
    return files


def export(service, company_id: UUID, since: date, until: date, out_dir: Path) -> int:
    """导出某公司北京时间 [since, until] 的已判断记录，返回导出的组数。"""
    start, end = _window(since, until)
    out_dir = Path(out_dir)
    _prepare_out(out_dir)
    rows = service.repository.run(
        None,
        None,
        lambda tx: tx.one(
            "SELECT farm.kb_recognition_export_rows(%s,%s,%s) AS rows", (str(company_id), start, end)
        )["rows"],
        read_only=True,
    ) or []
    # 原图存储编号只在这里用于复制，不进入 labels.jsonl
    sources = {}
    for row in rows:
        for image in row.get("images") or []:
            sources.setdefault(photo_group(row["images"]), {})[image["sha256"]] = image
    images_dir = out_dir / "images"
    images_dir.mkdir(mode=0o700)
    root = Path(service.private_storage_root)
    lines, skipped = [], 0
    for label in pick_labels(rows):
        group_images = list(sources[label["photo_group"]].values())
        files = _verified_bytes(root, group_images)
        if files is None:
            skipped += 1
            continue
        for name, raw in files.items():
            target = images_dir / name
            if not target.exists():  # 同一张照片可能属于多个照片组，只写一次
                _write_private(target, raw)
        lines.append(json.dumps(label, ensure_ascii=False, default=str))
    _write_private(out_dir / "labels.jsonl", "".join(line + "\n" for line in lines).encode("utf-8"))
    if skipped:
        log.warning("有 %d 组照片原图缺失或校验不符，已跳过", skipped)
    return len(lines)


def _parser():
    parser = argparse.ArgumentParser(description="导出 AI 拍照识别训练数据（原图 + labels.jsonl）")
    parser.add_argument("--company", type=UUID, required=True)
    parser.add_argument("--since", type=date.fromisoformat, required=True)
    parser.add_argument("--until", type=date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, required=True)
    return parser


def main(argv=None, *, service_factory=None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) and error.code else 2
    try:
        if service_factory is None:
            from .runtime import build_farm_service

            service_factory = build_farm_service
        # 借用 evaluate 任务的“不装任何外呼”配置（同 market_export）：导出只读库和私有目录，
        # 不需要识别单价、不读模型密钥，按运行手册只带 farm-common.env 即可启动
        service = service_factory(load_alert_provider_from_environment=False, task="evaluate")
        if service is None:
            print("农事未启用（HUAI_FARM_ENABLED 不是 true），导出未启动")
            return 1
        count = export(service, args.company, args.since, args.until, args.out)
    except ExportRefused as error:
        print(f"导出未执行：{error}")
        return 1
    except Exception:
        print("导出失败；请核对运行配置、数据库身份与输出目录，未输出私密错误内容")
        return 1
    print(f"导出完成：{count} 组")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    raise SystemExit(main())
