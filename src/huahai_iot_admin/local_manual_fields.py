"""Conservative local facts for human review, never executable configuration.

Source strings are data. No interpretation of document instructions, network,
hardware access, or implicit defaults. Unknown mappings remain unresolved.
"""

import json
import re

from .sensor_catalog import modbus_crc16

_REGISTER_HEADER = re.compile(r"寄存器|register|地址", re.I)
_HEX_FRAME = re.compile(
    r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[ \t]+){7,}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])"
    r"|(?<![0-9A-Fa-f])[0-9A-Fa-f]{16}(?:[0-9A-Fa-f]{2}){0,119}(?![0-9A-Fa-f])"
)
_SERIAL = re.compile(r"波特率|baud|数据位|停止位|校验位|8N1", re.I)
_PROTOCOL = re.compile(r"RS\s*[-－]?\s*485|MODBUS", re.I)


def extract_local_fields(parsed):
    fields, issues, seen = [], [], set()
    truncated = False
    budget = 24000

    def issue(message):
        if message not in issues and len(issues) < 16:
            issues.append(message)

    def add(label, value, page, source):
        nonlocal budget, truncated
        value, source = str(value).strip(), str(source).strip()
        if not value:
            return
        identity = (label, value, page)
        if identity in seen:
            return
        seen.add(identity)
        if len(value) > 512 or len(source) > 512:
            truncated = True
        field = {"label": label[:128], "value": value[:512], "page": page, "source": source[:512]}
        cost = len(json.dumps(field, ensure_ascii=False).encode("utf-8")) + 2
        if len(fields) >= 64 or cost > budget:
            truncated = True
            return
        fields.append(field)
        budget -= cost

    for page in parsed.get("pages", [])[:64]:
        number = page.get("number")
        if type(number) is not int or number < 1:
            continue
        text = str(page.get("text", ""))[:32000]
        for line in text.splitlines():
            line = line.strip()
            if _SERIAL.search(line):
                add("通信参数（原文）", line, number, line)
            elif _PROTOCOL.search(line):
                add("通信协议（原文）", line, number, line)
            # Only validate standard complete read requests/responses. Vendor
            # reset/calibration/write examples are deliberately not interpreted.
            for match in _HEX_FRAME.finditer(line):
                if " " not in match.group() and "\t" not in match.group() and not re.search(
                    r"发送|回复|响应|返回|读取|命令|报文|示例", line
                ):
                    continue
                raw = bytes.fromhex(match.group())
                request = len(raw) == 8 and raw[1] in (3, 4) and 1 <= int.from_bytes(raw[4:6], "big") <= 125
                response = (
                    len(raw) >= 7
                    and raw[1] in (3, 4)
                    and raw[2] > 0
                    and raw[2] % 2 == 0
                    and len(raw) == raw[2] + 5
                )
                if not (request or response) or not 1 <= raw[0] <= 247:
                    continue
                expected = modbus_crc16(raw[:-2])
                add("读取报文样例（原文）", raw.hex(" ").upper(), number, line)
                if raw[-2:] != expected:
                    issue(
                        f"来源位置 {number} 的读取样例校验码不一致：原文 {raw[-2:].hex(' ').upper()}，"
                        f"计算结果 {expected.hex(' ').upper()}；仅供核对，未发送设备。"
                    )
        for table in page.get("tables", [])[:64]:
            if not isinstance(table, (list, tuple)) or not table:
                continue
            # Header must be explicit; retain whole row rather than guessing
            # merged column positions, signedness, scale or metric identity.
            header_index = next(
                (
                    i
                    for i, row in enumerate(table[:3])
                    if isinstance(row, (list, tuple))
                    and _REGISTER_HEADER.search(" | ".join(str(c or "") for c in row))
                ),
                None,
            )
            if header_index is None:
                continue
            header = " | ".join(str(c or "") for c in table[header_index])
            for row in table[header_index + 1 :][:128]:
                if not isinstance(row, (list, tuple)):
                    continue
                value = " | ".join(str(c or "").strip() for c in row)
                if not re.search(r"\d", value):
                    continue
                add("寄存器表记录（原文）", value, number, header + "\n" + value)
    if fields:
        issue(
            "已整理原文信息；尚未自动确定完整采集规则，请核对寄存器基址、数据类型、字节序、倍率和指标单位。"
        )
    if truncated:
        issue("整理信息达到容量限制，仅展示部分内容，请查看完整原文。")
    return {"review_fields": fields, "issues": issues}
