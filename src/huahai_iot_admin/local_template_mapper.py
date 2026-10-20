"""Deterministic mapping of explicit protocol tables; never guess defaults.

Only rows declaring zero-based addresses, function, encoding, byte order,
scale and metric unit qualify. Ordinary vendor prose stays in source evidence
and can take the reviewed model/manual route. No instructions are executed.
"""

import json
import re
from pathlib import Path

from huahai_iot.metrics import iter_metrics
from huahai_iot.sensor_configuration import Template

_HEADERS = {
    "name": {"指标", "指标名称", "监测指标", "metric", "metricname"},
    "address": {"寄存器地址（零基）", "寄存器地址(零基)", "零基地址", "address(0-based)", "address0"},
    "function": {"功能码", "function", "functioncode"},
    "type": {"数据类型", "数值类型", "datatype"},
    "order": {"字节序", "字节顺序", "byteorder"},
    "scale": {"倍率", "比例系数", "scale"},
    "offset": {"偏移量", "offset"},
    "unit": {"单位", "unit"},
}
_TYPES = {
    "u16": "u16",
    "uint16": "u16",
    "16位无符号整数": "u16",
    "s16": "s16",
    "int16": "s16",
    "16位有符号整数": "s16",
    "u32": "u32",
    "uint32": "u32",
    "32位无符号整数": "u32",
    "s32": "s32",
    "int32": "s32",
    "32位有符号整数": "s32",
    "f32": "f32",
    "float32": "f32",
    "32位浮点数": "f32",
}


def _norm(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()


def map_local_template(parsed, *, template_id, source_ref, document_sha256=None):
    # 仅匹配已逐页核对的原件；修订版和同系列其他型号仍走原有人工核对流程。
    if document_sha256:
        presets = json.loads((Path(__file__).parent / "data/water_sensor_templates.json").read_text())
        for preset in presets:
            if preset["manual_sha256"] == document_sha256:
                candidate = {**preset["template"], "template_id": template_id, "source_ref": source_ref}
                Template.model_validate(candidate)
                candidate["review_fields"] = [
                    {
                        "label": "说明书核对模板",
                        "value": preset["model_name"],
                        "page": preset["page"],
                        "source": "仅为候选；需核对实物型号、量程、单位与现场有效报文。",
                    }
                ]
                return {
                    "candidate": candidate,
                    "issues": preset["issues"],
                    "policy_notes": ["地址和波特率必须核对实物；不自动改址、发布、下发或提升标定状态。"],
                }
    metrics = {_norm(metric.name): metric for metric in iter_metrics() if metric.is_numeric}
    blocks, outputs, issues = [], [], []
    seen = set()
    for page in parsed.get("pages", [])[:64]:
        for table in page.get("tables", [])[:64]:
            if not table:
                continue
            columns = {}
            for index, heading in enumerate(table[0]):
                for key, aliases in _HEADERS.items():
                    if _norm(heading) in aliases:
                        if key in columns:
                            columns[key] = -1
                        else:
                            columns[key] = index
            if (
                not {"name", "address", "function", "type", "order", "scale", "offset", "unit"}
                <= columns.keys()
            ):
                if (
                    any(re.search(r"寄存器|地址|register|address", _norm(cell)) for cell in table[0])
                    and len(issues) < 16
                ):
                    issues.append(
                        f"来源位置 {page['number']} 存在缺少明确列定义的寄存器表，"
                        "未自动映射，请对照原文补齐。"
                    )
                continue
            for row_number, row in enumerate(table[1:][:65], 2):
                if not any(str(cell or "").strip() for cell in row):
                    continue
                try:
                    if -1 in columns.values() or len(outputs) >= 32:
                        raise ValueError("ambiguous or over limit")
                    cells = {key: str(row[index] or "").strip() for key, index in columns.items()}
                    metric = metrics[_norm(cells["name"])]
                    address_text = cells["address"]
                    if not re.fullmatch(r"(?:0[xX][0-9a-fA-F]{1,4}|[0-9]{1,5})", address_text):
                        raise ValueError("address")
                    address = int(address_text, 16 if address_text.lower().startswith("0x") else 10)
                    if not re.fullmatch(r"0?[34]", cells["function"]):
                        raise ValueError("read function")
                    function = int(cells["function"])
                    data_type = _TYPES[_norm(cells["type"])]
                    order = cells["order"].upper()
                    unit = {"°C": "℃", "uS/cm": "μS/cm"}.get(cells["unit"], cells["unit"])
                    if unit != metric.unit:
                        raise ValueError("unit")
                    for field in ("scale", "offset"):
                        if not re.fullmatch(
                            r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,2})?", cells[field]
                        ):
                            raise ValueError("number")
                    identity = (function, address, metric.code)
                    if identity in seen:
                        raise ValueError("duplicate")
                    block_id = f"read-{len(blocks) + 1}"
                    block = {
                        "block_id": block_id,
                        "function": function,
                        "start": address,
                        "count": 1 if data_type.endswith("16") else 2,
                    }
                    output = {
                        "channel_key": f"metric_{metric.code}_{function}_{address}",
                        "metric_code": metric.code,
                        "unit": unit,
                        "block_id": block_id,
                        "register_offset": 0,
                        "data_type": data_type,
                        "byte_order": order,
                        "scale": float(cells["scale"]),
                        "offset": float(cells["offset"]),
                        "reject_negative": False,
                    }
                    Template.model_validate(
                        {
                            "template_id": template_id,
                            "version": 1,
                            "source_ref": source_ref,
                            "blocks": [block],
                            "outputs": [output],
                        }
                    )
                    seen.add(identity)
                    blocks.append(block)
                    outputs.append(output)
                except (ValueError, KeyError, IndexError, TypeError):
                    if len(issues) < 16:
                        issues.append(
                            f"来源位置 {page['number']} 表格第 {row_number} 行无法确定完整规则，"
                            "请核对字段、单位、重复地址或数量限制。"
                        )
    candidate = None
    if outputs:
        candidate = Template.model_validate(
            {
                "template_id": template_id,
                "version": 1,
                "source_ref": source_ref,
                "blocks": blocks,
                "outputs": outputs,
            }
        ).model_dump(mode="json")
    if candidate is None:
        from .local_vendor_mapper import map_vendor_template
        from .local_water_register_mapper import map_water_register_template
        from .local_weather_mapper import map_weather_template

        weather = map_weather_template(parsed, template_id=template_id, source_ref=source_ref)
        if weather["candidate"] is not None:
            return weather
        issues.extend(weather["issues"])
        water = map_water_register_template(parsed, template_id=template_id, source_ref=source_ref)
        if water["candidate"] is not None:
            return water
        issues.extend(water["issues"])
        vendor = map_vendor_template(parsed, template_id=template_id, source_ref=source_ref)
        if vendor["candidate"] is not None:
            return vendor
        issues.extend(vendor["issues"])
    return {
        "candidate": candidate,
        "issues": issues,
        "policy_notes": ["负值过滤默认关闭，这是平台策略而非说明书识别结果；请在采集规则中确认是否拒绝负值。"]
        if candidate
        else [],
    }
