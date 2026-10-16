"""离线坐标转换，匹配时使用；永不改写照片或边界的原始坐标。"""

import math

# 与 admin-web/src/stationLocation.ts 相同的 MIT coordtransform 算法。
# 许可证：本包 coordtransform-LICENSE.txt。
# 对跨坐标系匹配额外保留两米余量，避免把近边界的转换近似当作精确位置。
CONVERSION_UNCERTAINTY_M = 2.0


def wgs_to_gcj(point):
    longitude, latitude = point
    if not (73.66 < longitude < 135.05 and 3.86 < latitude < 53.55):
        return longitude, latitude
    x, y = longitude - 105, latitude - 35
    pi = math.pi
    d_lat = -100 + 2 * x + 3 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    d_lon = 300 + x + 2 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    common = (20 * math.sin(6 * x * pi) + 20 * math.sin(2 * x * pi)) * 2 / 3
    d_lat += (
        common
        + (20 * math.sin(y * pi) + 40 * math.sin(y / 3 * pi)) * 2 / 3
        + (160 * math.sin(y / 12 * pi) + 320 * math.sin(y * pi / 30)) * 2 / 3
    )
    d_lon += (
        common
        + (20 * math.sin(x * pi) + 40 * math.sin(x / 3 * pi)) * 2 / 3
        + (150 * math.sin(x / 12 * pi) + 300 * math.sin(x / 30 * pi)) * 2 / 3
    )
    rad = latitude / 180 * pi
    magic = 1 - 0.006693421622965943 * math.sin(rad) ** 2
    a = 6378245
    return (
        longitude + d_lon * 180 / (a / math.sqrt(magic) * math.cos(rad) * pi),
        latitude + d_lat * 180 / (a * (1 - 0.006693421622965943) / (magic * math.sqrt(magic)) * pi),
    )


def gcj_to_wgs(point):
    value = point
    for _ in range(3):
        converted = wgs_to_gcj(value)
        value = value[0] + point[0] - converted[0], value[1] + point[1] - converted[1]
    return value


def convert_point(point, source, target):
    if source == target:
        return point, 0.0
    if source == "WGS84" and target == "GCJ02":
        return wgs_to_gcj(point), CONVERSION_UNCERTAINTY_M
    if source == "GCJ02" and target == "WGS84":
        return gcj_to_wgs(point), CONVERSION_UNCERTAINTY_M
    raise ValueError("不支持的坐标系")
