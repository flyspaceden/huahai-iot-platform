"""Reviewable water measurements from explicit hex-register tables.

Only documented read functions and integer encodings are interpreted. A range
dependent multiplier stays zero (invalid for publication) until human selection.
No filename, manufacturer, reset, compensation or calibration command is a rule.
"""

import re


def _compact(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def _rows(parsed):
    for page in parsed.get("pages", [])[:64]:
        for table in page.get("tables", [])[:64]:
            if not table:
                continue
            header = [_compact(cell) for cell in table[0]]
            if not {"寄存器地址", "支持功能码", "说明"} <= set(header):
                continue
            columns = {name: header.index(name) for name in header}
            if len(columns) != len(header):
                continue
            for row in table[1:65]:
                if len(row) != len(header):
                    continue
                address = _compact(row[columns["寄存器地址"]])
                match = re.fullmatch(r"(?:0x([0-9a-f]{1,4})|([0-9a-f]{1,4})h)", address)
                functions = _compact(row[columns["支持功能码"]]).split("/")
                if not match or not all(re.fullmatch(r"0x(?:03|04|06|10)", f) for f in functions):
                    continue
                yield {
                    "page": page["number"],
                    "address": int(match.group(1) or match.group(2), 16),
                    "functions": {int(f, 16) for f in functions},
                    "description": _compact(row[columns["说明"]]),
                    "type": _compact(row[columns["数据类型"]]) if "数据类型" in columns else "",
                }


def _divisors(description):
    return re.findall(r"实际值(?:的|扩大)(\d{1,5})倍", description)


def _range_options(row, text, unit):
    description = row["description"]
    maxima = sorted(
        {int(n) for n in re.findall(r"0[~～\-](\d{1,5})(?:\.0+)?" + re.escape(unit.lower()), text)}
    )
    explicit = {}
    # Conditions live in the measurement row, never a neighbouring offset row.
    for match in re.finditer(r"量程(\d{1,5})(?:与(\d{1,5}))?的设备为实际值的(\d{1,5})倍", description):
        for maximum in match.group(1, 2):
            if maximum is not None:
                explicit.setdefault(int(maximum), set()).add(int(match.group(3)))
    for match in re.finditer(
        r"(?<!\d)(\d{1,5})" + re.escape(unit.lower()) + r"量程为实际值扩大(\d{1,5})倍", description
    ):
        explicit.setdefault(int(match.group(1)), set()).add(int(match.group(2)))
    if any(len(values) != 1 for values in explicit.values()):
        return []
    divisors = _divisors(description)
    # A leading unconditional multiplier may supply the other listed ranges.
    prefix = re.split(r"量程\d+|\d+" + re.escape(unit.lower()) + r"量程", description, maxsplit=1)[0]
    default = _divisors(prefix)
    options = []
    for maximum in maxima:
        factors = explicit.get(maximum) or ({int(default[0])} if len(default) == 1 else set())
        if len(factors) != 1:
            return []
        divisor = next(iter(factors))
        if divisor not in (10, 100) or maximum * divisor > 65535:
            return []
        options.append({"value": str(maximum), "label": f"0–{maximum} {unit}", "scale": 1 / divisor})
    if len(options) < 2 or not divisors:
        return []
    return options


def map_water_register_template(parsed, *, template_id, source_ref):
    pages = parsed.get("pages", [])[:64]
    text = _compact("\n".join(str(page.get("text", ""))[:32000] for page in pages))
    empty = {"candidate": None, "issues": [], "policy_notes": []}
    if "modbus" not in text or "高字节在前" not in text or "低字节在前" in text:
        return empty
    rows = list(_rows(parsed))
    selected, issues, seen = [], [], set()
    for row in rows:
        description = row["description"]
        if row["functions"] - {3, 4} or not row["functions"] & {3, 4}:
            continue
        if any(word in description for word in ("补偿", "偏移", "偏差", "校准", "标定", "地址", "波特率")):
            continue
        if description.startswith("氨氮浓度值") and "mg/l" in text:
            metric, name, unit, encoding = 41207, "氨氮", "mg/L", "u16"
        elif description.startswith("浊度值") and "ntu" in description:
            metric, name, unit, encoding = 41203, "浊度", "NTU", "u16"
        elif description.startswith("温度（"):
            metric, name, unit, encoding = 41201, "水温", "℃", "s16"
        else:
            continue
        declared = row["type"] + description
        expected = "16位无符号整数" if encoding == "u16" else "16位有符号整数"
        opposite = "16位有符号整数" if encoding == "u16" else "16位无符号整数"
        if expected not in declared or opposite in declared:
            issues.append(f"来源位置 {row['page']} 的{name}整数类型不明确，请核对原文。")
            continue
        if row["address"] in seen:
            return {**empty, "issues": ["测量寄存器存在重复或冲突定义，未自动生成规则。"]}
        seen.add(row["address"])
        options = _range_options(row, text, unit) if "量程" in description else []
        factors = _divisors(description)
        scale = (
            1 / int(factors[0])
            if "量程" not in description and len(factors) == 1 and int(factors[0]) in (10, 100)
            else 0.0
        )
        if scale == 0 and not options:
            issues.append(f"来源位置 {row['page']} 的{name}量程或倍率未确定，请对照原文补齐。")
        selected.append((row, metric, name, unit, encoding, scale, options))
    if not any(item[1] in (41203, 41207) for item in selected):
        return empty
    if len(selected) > 16:
        return {**empty, "issues": ["水质测量定义超过自动整理上限，请分开核对。"]}
    selected.sort(key=lambda item: item[0]["address"])
    shared = {3, 4}.intersection(*(item[0]["functions"] for item in selected))
    if not shared:
        return {**empty, "issues": ["测量寄存器没有共同的只读功能码，请分别核对。"]}
    function = min(shared)
    readable = {row["address"] for row in rows if function in row["functions"]}
    blocks, outputs, fields, ranges = [], [], [], []
    for row, metric, name, unit, encoding, scale, options in selected:
        address = row["address"]
        if (
            not blocks
            or address - blocks[-1]["start"] >= 16
            or not all(value in readable for value in range(blocks[-1]["start"], address + 1))
        ):
            blocks.append(
                {"block_id": f"read-{len(blocks) + 1}", "function": function, "start": address, "count": 1}
            )
        block = blocks[-1]
        block["count"] = address - block["start"] + 1
        key = f"water_{metric}_{function}_{address}"
        outputs.append(
            {
                "channel_key": key,
                "metric_code": metric,
                "unit": unit,
                "block_id": block["block_id"],
                "register_offset": address - block["start"],
                "data_type": encoding,
                "byte_order": "AB",
                "scale": scale,
                "offset": 0.0,
                "reject_negative": False,
            }
        )
        fields.append(
            {
                "label": "水质读取规则候选",
                "value": f"{name}：0x{address:04X}，{encoding}，"
                + ("实物量程待选择" if scale == 0 else f"倍率 {scale:g} {unit}"),
                "page": row["page"],
                "source": row["description"][:512],
            }
        )
        if options:
            issue = f"{name}实物量程待确认；请选择铭牌或厂家确认的量程，不能按说明书示例猜测。"
            issues.append(issue)
            ranges.append(
                {
                    "channel_key": key,
                    "label": f"{name}实物量程",
                    "issue": issue,
                    "page": row["page"],
                    "options": options,
                }
            )
    candidate = {
        "template_id": template_id,
        "version": 1,
        "source_ref": source_ref,
        "blocks": blocks,
        "outputs": outputs,
        "review_fields": fields,
    }
    if ranges:
        candidate["range_options"] = ranges
    return {
        "candidate": candidate,
        "issues": issues,
        "policy_notes": ["只生成03/04读取候选；补偿设定值不作为实测指标，不执行改址、调零或标定。"],
    }
