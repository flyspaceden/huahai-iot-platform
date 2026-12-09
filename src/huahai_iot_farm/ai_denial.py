"""后台进程里 AI 功能被收费服务拒绝时用的原因码（和页面 402 的原因码同一套）。"""

from __future__ import annotations

_CODES = {
    "NOT_ENTITLED": "AI_NOT_ENTITLED",
    "EXPIRED": "AI_EXPIRED",
    "QUOTA_EXHAUSTED": "AI_QUOTA_EXHAUSTED",
}


def denial_code(reason: str | None) -> str:
    """收费服务的拒绝原因 → 原因码；空的或不认识的一律按“没开通”。"""
    return _CODES.get(reason or "", "AI_NOT_ENTITLED")
