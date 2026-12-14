"""农事进程的大模型用量计量装配：进程启动时 setup()，各 provider 构造时用 farm_transport()。

- 只在这里包一层：farm_transport() 永远包的是未包过的 pond_map_provider.bounded_https，
  provider 自己不再包，所以同一次请求只 authorize / 上报一次。
- 没设 HUAI_BILLING_URL 时 metered_transport 原样透传，等同不计量。
"""

from __future__ import annotations

import json

from huahai_billing import meter
from huahai_billing.client import Usage

from . import pond_map_provider
from .pond_map_stream import decode_bailian_sse


def setup() -> None:
    """按 HUAI_BILLING_* 配置计量；配置有误只记日志、按不计量处理，不影响进程启动。"""
    meter.configure_from_env()


def farm_usage(raw: bytes) -> Usage | None:
    """普通 JSON 回应按 OpenAI 兼容格式读；流式（百炼 SSE）先重组再读 usage。读不到返回 None。"""
    try:
        if raw.strip().startswith(b"{"):
            return meter.openai_usage(raw)
        usage = decode_bailian_sse(raw).get("usage")
        return meter.openai_usage(json.dumps({"usage": usage}).encode())
    except Exception:  # noqa: BLE001 - 用量读不出只少记 token，不影响业务
        return None


def farm_transport():
    """农事各 provider 的计量 transport：只包一层，底下是真实的 bounded_https。"""
    return meter.metered_transport(pond_map_provider.bounded_https, read_usage=farm_usage)

