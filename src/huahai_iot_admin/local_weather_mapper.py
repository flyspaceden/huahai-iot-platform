"""Evidence-bounded weather register tables; never a manufacturer driver.

Only documented FC03/04 reads are candidates. PLC aliases establish zero-base
addressing, formulas establish scaling, and encoding must be explicit. Module
variants remain unresolved; calibration/write tables are not interpreted.
"""

import re
from dataclasses import dataclass

from huahai_iot.sensor_configuration import Template


def _norm(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _address(value):
    token = _norm(value)
    if re.fullmatch(r"0x[0-9a-f]{1,4}", token):
        return int(token[2:], 16)
    if re.fullmatch(r"[0-9a-f]{1,4}h", token):
        return int(token[:-1], 16)
    if re.fullmatch(r"[0-9]{1,5}", token):
        return int(token, 10)
    return None


@dataclass(frozen=True)
class Row:
    page: int
    address: int
    function: int
    name: str
    description: str
    source: str


def _read_rows(pages):
    rows, issues = [], []
    previous = None
    for page in pages:
        for table in page.get("tables", [])[:64]:
            if not table or not isinstance(table[0], (tuple, list)):
                continue
            header = [_norm(cell) for cell in table[0]]
            address = next(
                (
                    i
                    for i, cell in enumerate(header)
                    if cell in ("寄存器地址", "寄存器地址（零基）", "寄存器地址(零基)", "零基地址")
                ),
                None,
            )
            name = next(
                (i for i, cell in enumerate(header) if cell in ("内容", "寄存器名称", "监测指标")), None
            )
            function = next((i for i, cell in enumerate(header) if cell in ("支持功能码", "功能码")), None)
            plc = next((i for i, cell in enumerate(header) if cell in ("plc或组态地址", "plc地址")), None)
            description = next((i for i, cell in enumerate(header) if cell in ("定义说明", "说明")), None)
            if address is not None and name is not None and function is not None and description is not None:
                schema = (address, name, function, plc, description, "零基" in header[address])
                data = table[1:129]
                previous = (page["number"], schema)
            elif previous and page["number"] == previous[0] + 1 and _address(table[0][0]) is not None:
                schema, data = previous[1], table[:129]
            else:
                continue
            address, name, function, plc, description, explicit_zero = schema
            for cells in data:
                if not isinstance(cells, (tuple, list)) or max(address, name, function, description) >= len(
                    cells
                ):
                    continue
                functions = re.findall(r"(?:0x)?0?([34])(?=$|[/、,，])", _norm(cells[function]))
                if not functions or not re.fullmatch(
                    r"(?:0x)?0?[34](?:[/、,，](?:0x)?0?[34])*", _norm(cells[function])
                ):
                    continue
                wire_address = _address(cells[address])
                if wire_address is None or not 0 <= wire_address <= 65535:
                    continue
                if plc is not None:
                    alias = _address(cells[plc]) if plc < len(cells) else None
                    if alias != wire_address + 40001 and alias != wire_address + 30001:
                        issues.append(
                            f"来源位置 {page['number']} 的寄存器 {wire_address} "
                            "与 PLC 地址不一致，未自动采用。"
                        )
                        continue
                elif not explicit_zero:
                    issues.append(
                        f"来源位置 {page['number']} 的寄存器 {wire_address} 未确定零基，未自动采用。"
                    )
                    continue
                rows.append(
                    Row(
                        page["number"],
                        wire_address,
                        3 if "3" in functions else 4,
                        str(cells[name] or "").strip(),
                        str(cells[description] or "").strip(),
                        " | ".join(str(cell or "").strip() for cell in cells)[:512],
                    )
                )
    return rows, list(dict.fromkeys(issues))[:16]


def _scale(description):
    text = _norm(description)
    match = re.search(r"(?:实际值的|扩大)(100|10|十|百)倍", text)
    if match:
        return 0.01 if match[1] in ("100", "百") else 0.1
    return 1.0 if "实际值" in text or "实时值" in text else None


def map_weather_template(parsed, *, template_id, source_ref):
    pages = parsed.get("pages", [])[:64]
    text = "\n".join(str(page.get("text", ""))[:32000] for page in pages)
    compact = _norm(text)
    empty = {"candidate": None, "issues": [], "policy_notes": []}
    if not re.search(r"modbus", compact) or not any(word in compact for word in ("气象", "风速", "风向")):
        return empty
    rows, issues = _read_rows(pages)
    if not rows:
        return {**empty, "issues": issues}
    # Different editions may use floats or a different byte order. Do not
    # apply integer/high-byte-first assumptions based on the manufacturer name.
    if not re.search(r"16\s*(?:bits?|位).{0,30}高字节在前", text, re.I):
        return {**empty, "issues": issues + ["气象寄存器未确认16位高字节在前，未自动套用整数规则。"]}
    selected, fields, seen = [], [], {}
    notes = ["实物选配、9600/8N1和实际地址必须现场核对；手册默认地址/速率不会写入探头。"]
    low_words = {_norm(row.name): row for row in rows}
    for row in rows:
        identity = (row.function, row.address)
        if identity in seen:
            if row != seen[identity]:
                return {**empty, "issues": ["气象寄存器存在重复或冲突定义，必须人工核对。"]}
            continue
        seen[identity] = row
        label, description = _norm(row.name), _norm(row.description)
        code, unit, data_type, width = None, "", "u16", 1
        scale = _scale(row.description)
        if "风速" in label:
            code, unit = 41104, "m/s"
        elif label == "风力" or "风力等级" in label:
            code, unit = 41116, "级"
        elif "风向" in label:
            if "0-7" in label or "0~7" in label or "0～7" in label:
                notes.append("0-7方位寄存器不是角度；优先使用手册单独列出的0-360°风向，不重复生成指标。")
                continue
            if "360" not in label + description or not any(s in label + description for s in ("°", "度")):
                issues.append(f"来源位置 {row.page} 的风向未确认度制，未纳入候选。")
                continue
            code, unit = 41115, "°"
        elif label in ("湿度", "湿度值", "相对湿度", "空气湿度"):
            code, unit = 41102, "%"
        elif label in ("温度", "温度值", "空气温度"):
            if not re.search(r"温度.{0,60}(?:补码|有符号|int16)", compact):
                issues.append(f"来源位置 {row.page} 的温度负值编码未确认，未自动套用。")
                continue
            code, unit, data_type = 41101, "℃", "s16"
        elif "噪声" in label:
            code, unit = 41118, "dB"
            if "db" not in compact:
                issues.append(f"来源位置 {row.page} 的噪声单位未确认，未纳入候选。")
                continue
        elif "pm" in label and "co2" in label:
            code = 0
            issues.append(
                f"来源位置 {row.page} 寄存器 {row.address} 为 {row.name} 选配二选一；"
                "请按实物选指标和单位，或移除未安装项，不自动假定PM或CO₂。"
            )
        elif "pm2.5" in label or "pm10" in label:
            code, unit = (41111 if "pm2.5" in label else 41112), "μg/m³"
            if not re.search(r"[μµu]g[/／]m[³3]", compact):
                issues.append(f"来源位置 {row.page} 的PM单位未确认，未纳入候选。")
                continue
        elif "大气压" in label or label in ("气压", "压力值"):
            code, unit = 41103, "hPa"
            if "kpa" in label + description:
                scale = None if scale is None else scale * 10
            elif "hpa" not in label + description:
                issues.append(f"来源位置 {row.page} 的气压单位未确认，不能自动换算为hPa。")
                continue
        elif "lux" in label or "光照" in label:
            if "低16位" in label:
                continue
            if "高16位" in label:
                low = next(
                    (
                        value
                        for key, value in low_words.items()
                        if "低16位" in key
                        and value.function == row.function
                        and value.address == row.address + 1
                    ),
                    None,
                )
                if low is None:
                    issues.append(f"来源位置 {row.page} 的光照高低字不完整，未自动拼接。")
                    continue
                code, unit, data_type, width = 41105, "lux", "u32", 2
            elif "百lux" in label:
                if any("高16位" in key for key in low_words):
                    notes.append("百lux是光照的替代表示；已采用高低16位lux，不重复发布同一读数。")
                    continue
                code, unit = 41105, "lux"
                scale = None if scale is None else scale * 100
            else:
                continue
        elif "雨量" in label:
            code, unit = 41117, "mm"
            if "mm" not in label + description:
                issues.append(f"来源位置 {row.page} 的雨量单位未确认，未纳入候选。")
                continue
            notes.append("雨量统计/清零周期待厂家和现场确认，不推断成小时雨量或降雨速率。")
        elif "罗盘" in label or "指南针" in label:
            code, unit = 41119, "°"
        elif "太阳总辐射" in label:
            code, unit = 41120, "W/m²"
            if not re.search(r"w[/／]m[²2]", compact):
                issues.append(f"来源位置 {row.page} 的辐射单位未确认；太阳总辐射不是PAR。")
                continue
        if code is None:
            continue
        if scale is None:
            issues.append(f"来源位置 {row.page} 的 {row.name} 倍率不明确，未纳入候选。")
            continue
        selected.append((row, code, unit, data_type, width, float(scale)))
        fields.append(
            {
                "label": "气象读取候选",
                "value": f"寄存器{row.address} → {code or '选配待确认'}，{data_type}，倍率{scale:g} {unit}",
                "page": row.page,
                "source": row.source,
            }
        )
    if not selected:
        return {**empty, "issues": list(dict.fromkeys(issues))[:31]}
    # Bounded contiguous documented spans give one read per polling cycle,
    # including unselected but explicitly documented intermediate registers.
    # No writable/calibration register is allowed to bridge a span.
    blocks, outputs = [], []
    for function in (3, 4):
        addresses = sorted({row.address for row in rows if row.function == function})
        for address in addresses:
            if (
                not blocks
                or blocks[-1]["function"] != function
                or address != blocks[-1]["start"] + blocks[-1]["count"]
                or blocks[-1]["count"] >= 16
            ):
                blocks.append(
                    {
                        "block_id": f"read-{len(blocks) + 1}",
                        "function": function,
                        "start": address,
                        "count": 1,
                    }
                )
            else:
                blocks[-1]["count"] += 1
    used_blocks = set()
    for row, code, unit, data_type, width, scale in selected:
        block = next(
            (
                b
                for b in blocks
                if b["function"] == row.function
                and b["start"] <= row.address
                and row.address + width <= b["start"] + b["count"]
            ),
            None,
        )
        if block is None:
            issues.append(f"来源位置 {row.page} 的多字数值跨越读取块边界，未采用。")
            continue
        used_blocks.add(block["block_id"])
        outputs.append(
            {
                "channel_key": f"weather_{code or 'variant'}_{row.function}_{row.address}",
                "metric_code": code,
                "unit": unit,
                "block_id": block["block_id"],
                "register_offset": row.address - block["start"],
                "data_type": data_type,
                "byte_order": "AB" if width == 1 else "ABCD",
                "scale": scale,
                "offset": 0.0,
                "reject_negative": False,
            }
        )
    candidate = {
        "template_id": template_id,
        "version": 1,
        "source_ref": source_ref,
        "blocks": [b for b in blocks if b["block_id"] in used_blocks],
        "outputs": outputs,
    }
    known = [o for o in outputs if o["metric_code"]]
    try:
        Template.model_validate({**candidate, "outputs": known})
    except ValueError:
        return {**empty, "issues": issues + ["气象候选未通过有界模板校验，请人工核对。"]}
    candidate["review_fields"] = fields[:32]
    return {
        "candidate": candidate,
        "issues": list(dict.fromkeys(issues))[:31],
        "policy_notes": list(dict.fromkeys(notes))
        + [
            "本地候选须人工审核、现场只读试采；不会自动发布或改变质量/控制资格。",
            "厂家若要求200ms以上询问间隔，应优先一次连续读取；拆块须再次核对时序。",
        ],
    }
