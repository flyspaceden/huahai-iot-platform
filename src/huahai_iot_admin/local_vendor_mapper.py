"""Conservative Modbus candidates from common, incomplete manufacturer tables.

This is deliberately a review aid, not an instruction interpreter.  Only an
explicit read-only register table and a documented FC03 read are considered.
Unclear medium, signedness or scaling leaves a visible issue and cannot pass
the publication gate without an operator edit and a real response sample.
"""

import re

from huahai_iot.sensor_configuration import Template


def _norm(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _register(value):
    token = _norm(value)
    match = re.fullmatch(r"(?:0x([0-9a-f]{1,4})|([0-9a-f]{1,4})h)", token)
    return int(match.group(1) or match.group(2), 16) if match else None


def _read_tables(parsed):
    previous = None
    previous_page = None
    for page in parsed.get("pages", [])[:64]:
        for table in page.get("tables", [])[:64]:
            if not table or not isinstance(table[0], (tuple, list)):
                continue
            header = [_norm(cell) for cell in table[0]]
            if "功能码" in header or not any("寄存器" in cell for cell in header):
                # A PDF may split one table at the page break without repeating
                # its header.  Reuse the prior schema only on the next page,
                # when the first cell is still an explicit hex register.
                if (
                    not previous
                    or page["number"] != previous_page + 1
                    or previous[0] >= len(table[0])
                    or _register(table[0][previous[0]]) is None
                ):
                    continue
                address, name, access, description = previous
                data_rows = table[:65]
            else:
                address = next(
                    (i for i, cell in enumerate(header) if cell in ("寄存器编号", "寄存器地址")), None
                )
                name = next((i for i, cell in enumerate(header) if cell in ("寄存器名称", "内容")), None)
                access = next((i for i, cell in enumerate(header) if cell in ("属性", "操作")), None)
                description = next((i for i, cell in enumerate(header) if cell == "定义说明"), None)
                if address is None or name is None or access is None:
                    continue
                previous, previous_page = (address, name, access, description), page["number"]
                data_rows = table[1:65]
            for row in data_rows:
                if not isinstance(row, (tuple, list)) or max(address, name, access) >= len(row):
                    continue
                register = _register(row[address])
                label, mode = str(row[name] or "").strip(), _norm(row[access])
                if register is None or not label or mode != "只读":
                    continue
                explanation = (
                    str(row[description] or "") if description is not None and description < len(row) else ""
                )
                yield {"page": page["number"], "address": register, "name": label, "description": explanation}


def _example_ec(parsed, text):
    compact = _norm(text)
    if not all(token in compact for token in ("ec值", "有符号整型", "us/cm")) and not all(
        token in compact for token in ("ec值", "有符号整型", "μs/cm")
    ):
        return None
    for page in parsed.get("pages", [])[:64]:
        for line in str(page.get("text", "")).splitlines():
            if "发送命令" not in line and "发送：" not in line:
                continue
            match = re.search(
                r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{16}|[0-9A-Fa-f]{2}(?:\s+[0-9A-Fa-f]{2}){7})(?![0-9A-Fa-f])",
                line,
            )
            if not match:
                continue
            raw = bytes.fromhex(match.group(1))
            if 1 <= raw[0] <= 247 and raw[1] == 3 and raw[2:6] == b"\x00\x00\x00\x01":
                return {
                    "page": page["number"],
                    "address": 0,
                    "name": "EC值",
                    "description": "原文读取1个寄存器；有符号整型，示例单位 μS/cm；CRC仍须单独校验",
                }
    return None


def _field(row, value):
    source = f"{row['name']} | 0x{row['address']:04X} | {row['description']}"
    return {"label": "读取规则候选", "value": value, "page": row["page"], "source": source[:512]}


def _bounded_issues(issues):
    unique = list(dict.fromkeys(issues))
    return unique[:31] + (["还有未列出的寄存器需核对完整原文。"] if len(unique) > 31 else [])


def map_vendor_template(parsed, *, template_id, source_ref):
    pages = parsed.get("pages", [])[:64]
    text = "\n".join(str(page.get("text", ""))[:32000] for page in pages)
    compact = _norm(text)
    if not re.search(r"modbus|rs[-－]?485", text, re.I):
        return {"candidate": None, "issues": [], "policy_notes": []}
    # Never derive a configuration from an address-change or calibration table.
    rows = list(_read_tables(parsed))[:64]
    if not rows:
        ec = _example_ec(parsed, text)
        if ec:
            candidate = {
                "template_id": template_id,
                "version": 1,
                "source_ref": source_ref,
                "blocks": [{"block_id": "read-1", "function": 3, "start": 0, "count": 1}],
                "outputs": [
                    {
                        "channel_key": "ec_medium_to_confirm",
                        "metric_code": 0,
                        "unit": "",
                        "block_id": "read-1",
                        "register_offset": 0,
                        "data_type": "s16",
                        "byte_order": "AB",
                        "scale": 1.0,
                        "offset": 0.0,
                        "reject_negative": False,
                    }
                ],
                "review_fields": [_field(ec, "0x0000 → EC，有符号16位，原始单位 μS/cm；平台指标/介质待选")],
            }
            return {
                "candidate": candidate,
                "issues": [
                    "EC说明书同时提到溶液和种植介质，必须选择水体或土壤指标；"
                    "若选土壤电导率，需将 μS/cm 换算为 mS/cm（倍率0.001）。",
                    "厂家读取示例的CRC必须核对，发布前以盒子现场只读回复为准。",
                ],
                "policy_notes": [],
            }
    if not rows:
        return {"candidate": None, "issues": [], "policy_notes": []}
    if not re.search(r"(?:功能码.{0,40}0?3\b|(?:01|0x01)\s+(?:03|0x03)\s+(?:00|0x00))", text, re.I | re.S):
        return {"candidate": None, "issues": ["寄存器表存在，但未确定功能码03读取证据。"], "policy_notes": []}
    soil = "土壤" in compact or "soil" in compact
    water = not soil and any(word in compact for word in ("污水处理", "水质", "水体"))
    issues = []
    outputs = []
    fields = []
    used = set()
    for row in rows:
        if len(outputs) >= 32:
            issues.append("可安全预填的读取通道达到32项上限；其余寄存器请分批人工核对。")
            break
        display_name = " ".join(row["name"].split())
        label, description, address = _norm(row["name"]), _norm(row["description"]), row["address"]
        if address in used:
            issues.append(f"来源位置 {row['page']} 的 0x{address:04X} 有重复只读定义，未自动套用。")
            continue
        # These metric names are intentionally narrow.  N/P/K temporary or
        # reference registers are not promoted to real measurements.
        metric = None
        if label in ("含水率", "土壤湿度") and soil:
            metric = (41302, "%VWC", "u16")
        elif label in ("温度", "温度值", "水温", "土壤温度"):
            metric = (41301, "℃", "s16") if soil else (41201, "℃", "u16") if water else None
        elif label in ("电导率", "ec", "ec值"):
            metric = (41303, "mS/cm", "u16") if soil else (41204, "μS/cm", "s16") if water else None
        elif label in ("ph", "ph值", "酸碱度"):
            metric = (41304, "—", "u16") if soil else (41202, "—", "u16") if water else None
        if metric is None:
            if label in ("温度", "温度值", "水温", "电导率", "ec", "ec值", "ph", "ph值"):
                issues.append(
                    f"来源位置 {row['page']} 的 {display_name} 未确定使用介质/平台指标，请人工选择。"
                )
            else:
                issues.append(f"来源位置 {row['page']} 的 {display_name} 未纳入候选，请确认是否需要该指标。")
            continue
        code, unit, data_type = metric
        if code == 41301 and "补码" not in compact:
            issues.append(f"来源位置 {row['page']} 的土壤温度未确认负温度编码，请核对有符号类型。")
        scale = 1.0
        tenfold_in_row = "扩大10倍" in description or "扩大十倍" in description
        ph_formula = code in (41202, 41304) and re.search(r"ph计算.{0,90}/10(?:\.0)?", compact)
        temperature_formula = code in (41201, 41301) and re.search(
            r"温度计算.{0,100}/10(?:\.0)?", compact
        )
        if tenfold_in_row or ph_formula or temperature_formula:
            scale = 0.1
        elif code in (41202, 41304, 41201, 41301, 41302):
            issues.append(f"来源位置 {row['page']} 的 {row['name']} 倍率未确定，请人工核对。")
        if code == 41303:
            if "μs/cm" in compact or "us/cm" in compact:
                scale = 0.001  # Source μS/cm, platform mS/cm.
            else:
                issues.append(f"来源位置 {row['page']} 的电导率单位未确定，不能自动换算为 mS/cm。")
                continue
        used.add(address)
        outputs.append((address, code, unit, data_type, scale))
        fields.append(_field(row, f"0x{address:04X} → {code}，{data_type}，倍率 {scale:g} {unit}"))
    if not outputs:
        return {"candidate": None, "issues": _bounded_issues(issues), "policy_notes": []}
    outputs.sort()
    blocks = []
    mapped = []
    for address, code, unit, data_type, scale in outputs:
        if not blocks or address != blocks[-1]["start"] + blocks[-1]["count"]:
            blocks.append(
                {"block_id": f"read-{len(blocks) + 1}", "function": 3, "start": address, "count": 1}
            )
        else:
            blocks[-1]["count"] += 1
        block = blocks[-1]
        mapped.append(
            {
                "channel_key": f"metric_{code}_3_{address}",
                "metric_code": code,
                "unit": unit,
                "block_id": block["block_id"],
                "register_offset": address - block["start"],
                "data_type": data_type,
                "byte_order": "AB",
                "scale": scale,
                "offset": 0.0,
                "reject_negative": False,
            }
        )
    candidate = {
        "template_id": template_id,
        "version": 1,
        "source_ref": source_ref,
        "blocks": blocks,
        "outputs": mapped,
    }
    try:
        Template.model_validate(candidate)
    except ValueError:
        return {
            "candidate": None,
            "issues": ["提取到读取行但未通过平台模板校验；请人工核对。"],
            "policy_notes": [],
        }
    # The editable draft JSON is capped at 32 KiB.  Full page excerpts are
    # retained separately as evidence, so only a bounded locator sample goes
    # into the convenience fields shown beside the form.
    candidate["review_fields"] = fields[:16]
    return {
        "candidate": candidate,
        "issues": _bounded_issues(issues),
        "policy_notes": ["本地候选尚未验证实测帧；负值过滤默认关闭，发布前必须核对原文和现场试读。"],
    }
