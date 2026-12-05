"""参照百分位：在同品种、体长相近的参赛鱼里，这条鱼的模型分高于多少比例。只用标准库。"""

from __future__ import annotations

from .varieties import MODEL_VARIETY

# 能评分的体长范围（整数厘米），supported() 在这个范围内找参照够数的区间
SIZE_MIN_CM, SIZE_MAX_CM = 1, 150


def band(score: int) -> str:
    if score >= 90:
        return "TOP10"
    if score >= 75:
        return "TOP25"
    if score >= 50:
        return "TOP50"
    return "REST"


class Reference:
    """data 是 reference.json 的内容：

    {model_version, min_count, window_cm, varieties: {品种名: [[size_bu, z], ...]}}
    """

    def __init__(self, data: dict):
        self.model_version = data["model_version"]
        self.min_count = int(data["min_count"])
        self.window_cm = float(data["window_cm"])
        self._pools = {name: [(float(size), float(z)) for size, z in rows]
                       for name, rows in data["varieties"].items()}

    def _near(self, code: str, length_cm: float) -> list[float] | None:
        pool = self._pools.get(MODEL_VARIETY.get(code, ""))
        if pool is None:
            return None
        near = [z for size, z in pool if abs(size - length_cm) <= self.window_cm]
        return near if len(near) >= self.min_count else None

    def rank(self, code: str, length_cm: float, z: float) -> tuple[int, str, int] | None:
        """返回（分数，档位，参照条数）；品种不支持或参照不足返回 None。

        分数 = 参照里严格小于 z 的比例 ×100 向下取整，封顶 99。
        """
        near = self._near(code, length_cm)
        if near is None:
            return None
        lower = sum(1 for ref_z in near if ref_z < z)
        score = min(99, 100 * lower // len(near))
        return score, band(score), len(near)

    def supported(self) -> dict[str, list[list[int]]]:
        """每个平台品种码上参照够数的连续体长区间（闭区间，整数厘米）；一个区间都没有的品种不列出。"""
        result: dict[str, list[list[int]]] = {}
        for code in MODEL_VARIETY:
            ranges: list[list[int]] = []
            for size in range(SIZE_MIN_CM, SIZE_MAX_CM + 1):
                if self._near(code, size) is None:
                    continue
                if ranges and ranges[-1][1] == size - 1:
                    ranges[-1][1] = size
                else:
                    ranges.append([size, size])
            if ranges:
                result[code] = ranges
        return result
