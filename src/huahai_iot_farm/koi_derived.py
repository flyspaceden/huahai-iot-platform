"""锦鲤通道算出来的指标（纯函数）：非离子氨、日波动。"""

from __future__ import annotations


def unionized_ammonia(tan_mg_l: float, ph: float, temp_c: float) -> float:
    """由氨氮、pH、水温算非离子氨（有毒的 NH3 部分），公式 Emerson 1975。"""
    pka = 0.09018 + 2729.92 / (temp_c + 273.15)
    return tan_mg_l / (10 ** (pka - ph) + 1)


def swing(values: list[float]) -> float | None:
    """当天最高减最低；少于 2 个点无法算波动，返回 None。"""
    if len(values) < 2:
        return None
    return max(values) - min(values)
