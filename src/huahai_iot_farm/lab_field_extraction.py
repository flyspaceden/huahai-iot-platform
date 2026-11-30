"""从已验原文证据提取可核对候选；不识别图像、不猜样本归属或检测结论。"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from datetime import date, datetime

from .lab_document_evidence import EXTRACTOR_VERSION, MAX_TABLE_CELLS, _rect
from .lab_models import MAX_RESULTS, MAX_SAMPLES, EvidenceLocator, ExtractionMatch
from .quality_report_models import LabResult, LabSample

VISUAL_PENDING_ISSUE = "这份文件含扫描页或图片，系统只能读出可复制的文字和表格，请对照原件核对、补填"
# 旧文案：库里已存的识别结果可能仍带这句，过滤“过时提示”时两句都要认。
LEGACY_VISUAL_PENDING_ISSUE = "部分图像内容尚未识别；仅提取可核对的文字层和表格，不代表全文完整"
NO_LOCAL_FIELDS_ISSUE = "未能从可核对文字中提取样本字段或明确结果表，保留原件待核对"

_KEYS = {
    "检测机构": "institution",
    "检验机构": "institution",
    "机构名称": "institution",
    "报告编号": "report_number",
    "样品编号": "sample_number",
    "样本编号": "sample_number",
    "样品基质": "sample_matrix",
    "样本基质": "sample_matrix",
    "样品类型": "sample_matrix",
    "鱼种": "species_name",
    "品种": "species_name",
    "采样日期": "sampling",
    "采样时间": "sampling",
    "报告日期": "report_date",
    "采样地点": "sampling_location",
}
_COLUMNS = {
    "样品编号": "sample_number",
    "样本编号": "sample_number",
    "检测项目": "name",
    "检验项目": "name",
    "项目": "name",
    "检测结果": "result",
    "检验结果": "result",
    "实测结果": "result",
    "结果": "result",
    "单位": "unit",
    "结果单位": "unit",
    "检测方法": "method",
    "检验方法": "method",
    "方法": "method",
    "LOD": "lod",
    "检出限": "lod",
    "检测限": "lod",
    "检出限(LOD)": "lod",
    "LOQ": "loq",
    "定量限": "loq",
    "定量限(LOQ)": "loq",
    "化学形态": "analyte_form",
}
_NUMBER = r"-?(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?"
_LABEL = "|".join(map(re.escape, sorted(_KEYS, key=len, reverse=True)))
_KV = re.compile(r"^\s*(" + _LABEL + r")\s*[:：]\s*(.*?)\s*$")
_DATE = re.compile(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?(.*)$")
_ZONED_CLOCK = re.compile(r"T?[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})")
_WALL_CLOCK = re.compile(
    r"(?:T|(?P<period>上午|下午|中午|凌晨|晚上|早上)\s*)?"
    r"(?P<hour>[0-9]{1,2}):(?P<minute>[0-9]{2})(?::(?P<second>[0-9]{2})(?:\.[0-9]{1,6})?)?"
    r"(?:\s*(?P<zone>北京时间|未注明时区|未提供时区|时区未明|时区未知))?"
)


def _fail():
    raise ValueError("检测原文证据格式或范围不完整，不能提取字段")


def _pages(evidence):
    if not isinstance(evidence, dict) or evidence.get("extractor_version") != EXTRACTOR_VERSION:
        _fail()
    pages, source = evidence.get("pages"), evidence.get("source")
    if (
        not isinstance(source, dict)
        or not isinstance(source.get("sha256"), str)
        or not re.fullmatch(r"[a-f0-9]{64}", source["sha256"])
        or type(source.get("byte_size")) is not int
        or not 0 < source["byte_size"] <= 20_000_000
        or source.get("content_type") not in {"application/pdf", "image/png", "image/jpeg"}
        or not isinstance(pages, list)
        or not 1 <= len(pages) <= 50
        or type(evidence.get("page_count")) is not int
        or evidence["page_count"] != len(pages)
        or evidence.get("state") not in {"READY", "VISUAL_REQUIRED"}
    ):
        _fail()
    cells = characters = 0
    for number, page in enumerate(pages, 1):
        if (
            not isinstance(page, dict)
            or type(page.get("page_no")) is not int
            or page["page_no"] != number
            or page.get("kind") not in {"PDF_PAGE", "IMAGE"}
            or _rect(page.get("page_bbox")) is None
            or not isinstance(page.get("text"), str)
            or "\x00" in page["text"]
            or not isinstance(page.get("tables"), list)
            or type(page.get("needs_visual_extraction")) is not bool
        ):
            _fail()
        expected_kind = "PDF_PAGE" if source["content_type"] == "application/pdf" else "IMAGE"
        if page["kind"] != expected_kind or (
            expected_kind == "IMAGE" and (len(pages) != 1 or page["text"] or page["tables"])
        ):
            _fail()
        characters += len(page["text"])
        for table in page["tables"]:
            if not isinstance(table, dict) or not isinstance(table.get("rows"), list):
                _fail()
            for row in table["rows"]:
                if not isinstance(row, list):
                    _fail()
                cells += len(row)
                if cells > MAX_TABLE_CELLS:
                    _fail()
                for cell in row:
                    if (
                        not isinstance(cell, dict)
                        or cell.get("text") is not None
                        and (not isinstance(cell["text"], str) or "\x00" in cell["text"])
                    ):
                        _fail()
                    if cell.get("bbox") is not None and _rect(cell["bbox"], page["page_bbox"]) is None:
                        _fail()
                    characters += len(cell.get("text") or "")
        if characters > 2_000_000:
            _fail()
    if any(page["needs_visual_extraction"] for page in pages) != (evidence["state"] == "VISUAL_REQUIRED"):
        _fail()
    return pages


def _reference(page, quote, basis, bbox=None):
    return EvidenceLocator(page_no=page["page_no"], quote=quote, basis=basis, bbox=bbox).model_dump(
        mode="json"
    )


def _header(value):
    return re.sub(r"\s+", "", value or "").replace("（", "(").replace("）", ")").upper()


def _sample_number(value):
    value = value.strip()
    return value if value and len(value) <= 200 and not re.search(r"[,，、;；\s:：]", value) else None


def _sample_value(key, raw, issue):
    field = _KEYS[key]
    value = raw.strip()
    if not value:
        return None
    if field == "sample_number" and _sample_number(value) is None:
        issue("样品编号原文含多个值或归属不明确，未自动作为单一样本")
        return None
    if field not in {"sampling", "report_date"}:
        try:
            checked = LabSample.model_validate({field: value}).model_dump(mode="json")
            return "sample." + field, checked[field]
        except ValueError:
            issue("部分样本字段原文过长或格式不明，未自动填写")
            return None
    matched = _DATE.fullmatch(value)
    if not matched:
        issue("日期原文缺少可靠年月日，未自动填写")
        return None
    try:
        day = date(*map(int, matched.groups()[:3])).isoformat()
        tail = matched[4].strip()
        if field == "sampling" and tail:
            if _ZONED_CLOCK.fullmatch(tail):
                at = datetime.fromisoformat(day + "T" + tail.removeprefix("T").replace("Z", "+00:00"))
                return "sample.sampled_at", LabSample(sampled_at=at).model_dump(mode="json")["sampled_at"]
            # 只有正面识别的单个钟点能降为日期；未知尾部可能是多日范围，不能取首日。
            clock = _WALL_CLOCK.fullmatch(tail)
            if (
                clock is None
                or int(clock["hour"]) > (12 if clock["period"] else 23)
                or int(clock["minute"]) > 59
                or int(clock["second"] or 0) > 59
            ):
                issue("日期范围或时刻原文无法证明唯一一天，未自动采用首日；完整原文保留待核对")
                return None
            issue(
                "采样原文为单一钟点，仅保留日期，不推算准确时刻"
                if clock["zone"] == "北京时间"
                else "采样原文含时间但时区未明，仅保留原文日期，不补午夜或准确时刻"
            )
        elif tail:
            issue("报告日期格式不明，未自动填写")
            return None
        return "sample.sample_date" if field == "sampling" else "sample.report_date", day
    except (ValueError, OverflowError):
        issue("日期或时间原文无效，未自动填写")
        return None


def _result(raw):
    value = (raw or "").strip()
    if value.upper() in {"ND", "N.D.", "未检出", "不检出"}:
        return "NOT_DETECTED", None
    if not value or value in {"/", "—", "-"}:
        return "MISSING", None
    matched = re.fullmatch(r"(<=|>=|<|>|≤|≥)?\s*(" + _NUMBER + r")", value)
    if matched:
        return {None: "VALUE", "<": "LT", "<=": "LE", "≤": "LE", ">": "GT", ">=": "GE", "≥": "GE"}[
            matched[1]
        ], matched[2]
    return "UNREADABLE", None


def extract_fields(evidence):
    """只返回待核对字段及原IR定位；任何候选都不包含塘/批次或合格判断。"""
    pages = _pages(evidence)
    candidates, issues, seen_numbers = {}, [], set()

    def issue(message):
        if message not in issues and len(issues) < 64:
            issues.append(message)

    def candidate(page, key):
        identity = (page["page_no"], key)
        if identity not in candidates:
            if len(candidates) >= MAX_SAMPLES:
                raise ValueError("检测样本候选超过允许范围，未截断输出")
            stamp = evidence["source"]["sha256"] + ":" + str(page["page_no"]) + ":" + key
            candidates[identity] = {
                "candidate_id": "sample:" + hashlib.sha256(stamp.encode()).hexdigest()[:40],
                "fields": {},
                "evidence": {},
                "_blocked": set(),
            }
        return candidates[identity]

    def put(target, path, value, refs):
        if path in target["_blocked"]:
            return
        if path in target["fields"] and target["fields"][path] != value:
            target["fields"].pop(path)
            target["evidence"].pop(path)
            target["_blocked"].add(path)
            issue("同一候选的样本字段原文互相矛盾，未自动选择其中一值")
            return
        target["fields"][path] = value
        current = target["evidence"].setdefault(path, [])
        current.extend(ref for ref in refs if ref not in current)

    total_results = 0
    for page in pages:
        if page["needs_visual_extraction"]:
            issue(VISUAL_PENDING_ISSUE)
        if page["kind"] != "PDF_PAGE":
            continue
        tokens, tables, numbers = [], [], set()
        for line in page["text"].splitlines():
            matched = _KV.fullmatch(line)
            if matched and len(line) <= 5000:
                tokens.append((matched[1], matched[2], _reference(page, line, "PDF_TEXT_LAYER")))
        for table_index, table in enumerate(page["tables"]):
            for row in table["rows"]:
                if len(row) == 2:
                    key = (row[0].get("text") or "").strip().rstrip(":：")
                    raw = row[1].get("text") or ""
                    if key in _KEYS and raw and len(raw) <= 5000:
                        tokens.append((key, raw, _reference(page, raw, "PDF_CELL", row[1].get("bbox"))))
            for index, row in enumerate(table["rows"]):
                columns = {}
                ambiguous = False
                for column, cell in enumerate(row):
                    mapped = _COLUMNS.get(_header(cell.get("text")))
                    if mapped:
                        ambiguous |= mapped in columns
                        columns[mapped] = column
                if {"name", "result"} <= columns.keys():
                    if ambiguous:
                        issue("表格有重复或含混的结果表头，未自动采用")
                    else:
                        tables.append((table_index, table["rows"][index + 1 :], columns, row))
                    break
            else:
                if any(
                    "限值" in (cell.get("text") or "") or _header(cell.get("text")) in _COLUMNS
                    for row in table["rows"]
                    for cell in row
                ):
                    issue("部分表格没有明确的检测项目和结果列，未把限值或其他列当作结果")
        for key, raw, _ in tokens:
            if _KEYS[key] == "sample_number" and (number := _sample_number(raw)):
                numbers.add(number)
        for _, rows, columns, _ in tables:
            if "sample_number" in columns:
                for row in rows:
                    if len(row) > columns["sample_number"]:
                        value = _sample_number(row[columns["sample_number"]].get("text") or "")
                        if value:
                            numbers.add(value)
        single = next(iter(numbers)) if len(numbers) == 1 else None
        for number in numbers:
            if number in seen_numbers:
                issue("同编号的跨页候选分别保留，尚未按页序自动合并")
            seen_numbers.add(number)
        for key, raw, ref in tokens:
            result = _sample_value(key, raw, issue)
            if result:
                path, value = result
                owner = value if path == "sample.sample_number" else single
                target = candidate(page, "number:" + owner if owner else "unassigned:metadata")
                put(target, path, value, [ref])
                if not owner:
                    issue("部分样本字段没有唯一明确的样品编号，保留为未归属候选")
        for table_index, rows, columns, header in tables:
            for row_index, row in enumerate(rows):
                if len(row) != len(header):
                    issue("部分表格行列数不一致，未自动提取该行")
                    continue
                raw = {key: row[index].get("text") or "" for key, index in columns.items()}
                name = raw["name"].strip()
                if not name:
                    continue
                own = _sample_number(raw.get("sample_number", "")) if "sample_number" in columns else single
                if raw.get("sample_number", "").strip() and own is None:
                    issue("部分样品编号含多个值或过长，相关结果逐行保留待核对")
                target = candidate(page, "number:" + own if own else f"unassigned:{table_index}:{row_index}")
                refs = [
                    _reference(page, cell["text"], "PDF_CELL", cell.get("bbox"))
                    for index in columns.values()
                    for cell in (header[index], row[index])
                    if cell.get("text") and len(cell["text"]) <= 5000
                ]
                qualifier, value = _result(raw["result"])
                values = {
                    "name": name,
                    "raw_result": raw["result"],
                    "qualifier": qualifier,
                    "value": value,
                    "page": page["page_no"],
                    **{key: raw.get(key, "").strip() or None for key in ("unit", "method", "analyte_form")},
                }
                for limit in ("lod", "loq"):
                    text = raw.get(limit, "").strip()
                    values[limit] = text if re.fullmatch(_NUMBER, text) and not text.startswith("-") else None
                    if text and values[limit] is None:
                        issue("检出限或定量限不明确，保留原文依据且未填数值")
                try:
                    result = LabResult.model_validate(values).model_dump(mode="json")
                except ValueError:
                    issue("部分检测结果格式或长度超出允许范围，未自动填写该行")
                    continue
                total_results += 1
                if total_results > MAX_RESULTS:
                    raise ValueError("检测结果超过允许数量，未截断输出")
                if own:
                    number_ref = (
                        _reference(
                            page, raw["sample_number"], "PDF_CELL", row[columns["sample_number"]].get("bbox")
                        )
                        if "sample_number" in columns
                        else None
                    )
                    if number_ref:
                        put(target, "sample.sample_number", own, [number_ref])
                else:
                    issue("部分检测结果没有明确样品编号，逐行保留未归属候选，未自动混入其他样本")
                existing = target["fields"].setdefault("results", [])
                if any(item["name"] == name for item in existing):
                    issue("同一候选存在重复检测项目，已分别保留原行，未去重或选择其中一项")
                existing.append(result)
                current = target["evidence"].setdefault("results", [])
                current.extend(ref for ref in refs if ref not in current)
                if qualifier == "UNREADABLE":
                    issue("部分结果只能保留原文，未推断数值或合格结论")
    output = []
    for target in candidates.values():
        fields = target["fields"]
        if fields.get("sample.sampled_at") and fields.get("sample.sample_date"):
            for path in ("sample.sampled_at", "sample.sample_date"):
                fields.pop(path)
                target["evidence"].pop(path)
            issue("同一候选存在不同日期精度的采样原文，未自动选择")
        if fields:
            ExtractionMatch(
                sample_id="00000000-0000-0000-0000-000000000000", fields=fields, evidence=target["evidence"]
            )
            output.append({key: deepcopy(target[key]) for key in ("candidate_id", "fields", "evidence")})
    if not output:
        issue(NO_LOCAL_FIELDS_ISSUE)
    return {"candidates": output, "issues": issues}
