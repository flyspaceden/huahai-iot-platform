"""AI 分析报告的认定线和依据标准（设计稿 §9.1 气象和作物低温、§9.2 土壤、§9.3 鱼塘水质）。

线和标准编号集中放在这里，标准换版时只改本文件，不改计算程序。
"""

from decimal import Decimal

# 报告用到的探头指标及其平台指标编号
METRICS = {
    "water_temp": 41201,
    "ph": 41202,
    "do": 41206,
    "air_temp": 41101,
    "humidity": 41102,
    "wind_speed": 41104,
    "wind_dir": 41115,
    "rain": 41117,
    # 地块土壤四项（探头换算的氮磷钾 41307–41309 不采集、不进报告）
    "soil_temp": 41301,
    "soil_humidity": 41302,
    "soil_ec": 41303,
    "soil_ph": 41304,
}

# 降水量等级（GB/T 28592-2012）：日雨量下限（mm，含）→ 等级名，从小到大
RAIN_GRADES = [
    (Decimal("0.1"), "小雨"),
    (Decimal("10.0"), "中雨"),
    (Decimal("25.0"), "大雨"),
    (Decimal("50.0"), "暴雨"),
    (Decimal("100.0"), "大暴雨"),
    (Decimal("250.0"), "特大暴雨"),
]

# 风力等级（GB/T 28591-2012）：级别 → 风速下限（m/s，含），只列 6 级及以上
WIND_GRADES = [
    (6, Decimal("10.8")),
    (7, Decimal("13.9")),
    (8, Decimal("17.2")),
    (9, Decimal("20.8")),
    (10, Decimal("24.5")),
    (11, Decimal("28.5")),
    (12, Decimal("32.7")),
]
# 12 级的上限是 36.9 m/s；达到 37.0 只写“12 级以上”，不再细分 13–17 级
WIND_ABOVE_TOP = Decimal("37.0")

# 高温日：日最高气温 ≥ 35 ℃（QX/T 595-2021）
HOT_DAY = Decimal("35")

# 溶解氧（GB 11607-89）：一天中 16 小时以上须大于 5 mg/L，任何时候不得低于 3 mg/L
DO_MOST = Decimal("5")
DO_FLOOR = Decimal("3")
DO_HOURS = 16

# 淡水 pH 范围（GB 11607-89）
PH_RANGE = (Decimal("6.5"), Decimal("8.5"))

# 作物低温（设计稿 §9.1）：报告只认作物编码，不认名字。
# 荔枝、龙眼：11 月至次年 3 月日最低气温 ≤ 5.0 ℃ 记“达到寒害临界温度”（不评轻中重，那要多年气候资料）。
# 作物编码 → (临界温度 ℃，标准编号，标准名称)
CROP_COLD = {
    "lychee": (Decimal("5.0"), "QX/T 258-2015", "荔枝寒害评估"),
    "longan": (Decimal("5.0"), "QX/T 168-2012", "龙眼寒害等级"),
}
CROP_COLD_MONTHS = (11, 12, 1, 2, 3)
# 内置作物的名字（farm.crops 的种子；内置作物不能改名），用于“达到荔枝寒害临界温度”这类固定写法
CROP_COLD_NAMES = {"lychee": "荔枝", "longan": "龙眼", "cherry_tomato": "圣女果"}
# 圣女果按 QX/T 88-2008 番茄一栏分三档霜冻：(下限（含），上限，档名)，下限 None 表示再低都算。
# 设计稿 §9.1“0.0–1.0 ℃ 轻霜冻；−1.5–0.0 ℃ 中霜冻；更低为重霜冻”，按裁定：每档含下限，第一档（轻霜冻）
# 上限 1.0 ℃ 也含，其余档上限不含——即 0.0 ≤ t ≤ 1.0 轻、−1.5 ≤ t < 0.0 中、t < −1.5 重、t > 1.0 不算。
# 标准里食用期的 −2.0 ℃ 线报告不用（不知道物候期）。
TOMATO_CROP = "cherry_tomato"
TOMATO_FROST = [
    (Decimal("0.0"), Decimal("1.0"), "轻霜冻"),
    (Decimal("-1.5"), Decimal("0.0"), "中霜冻"),
    (None, Decimal("-1.5"), "重霜冻"),
]
# 有低温判断的作物编码：报告的低温判断和后台作物管理页的“低温判断 有 / 无”共用这一份
COLD_RULE_CROPS = frozenset(CROP_COLD) | {TOMATO_CROP}
# 报告里列作物低温时的固定顺序
COLD_RULE_CROPS_ORDER = ("lychee", "longan", TOMATO_CROP)

# 干旱（GB/T 32136-2015）：土壤相对湿度 = 体积含水率 ÷ 田间持水量 × 100。
# 壤土各档的下限（%，含）从轻到重：≥60 不旱、[50,60) 轻旱、[40,50) 中旱、[30,40) 重旱、<30 特旱；
# 砂土各线减 5、黏土各线加 5。
DROUGHT_LOAM = [
    (Decimal("60"), "轻旱"),
    (Decimal("50"), "中旱"),
    (Decimal("40"), "重旱"),
    (Decimal("30"), "特旱"),
]
DROUGHT_SHIFT = {"SAND": Decimal("-5"), "LOAM": Decimal("0"), "CLAY": Decimal("5")}
DROUGHT_LEVELS = ["轻旱", "中旱", "重旱", "特旱"]
SOIL_TEXTURES = {"SAND": "砂土", "LOAM": "壤土", "CLAY": "黏土"}

# 土壤酸碱度（HJ 964-2018 附录 D，资料性附录）：(上限（不含），档名)，从酸到碱；最后一档上限 None
SOIL_PH_BANDS = [
    (Decimal("4.5"), "中度及以上酸化"),
    (Decimal("5.5"), "轻度酸化"),
    (Decimal("8.5"), "无酸化或碱化"),
    (Decimal("9.0"), "轻度碱化"),
    (None, "中度及以上碱化"),
]
SOIL_PH_OK = "无酸化或碱化"

# 地块土壤预警的国家标准默认线（四期“数据约定 C1”；评价器和设置页共用，报告的干旱 / 酸碱度分档仍用上面两组）。
# 用户 2026-12-07 定：取较重一档——中旱及以上才报（中旱为“预警”、重旱为“严重”），
# pH 低于 4.5（中度及以上酸化）或高于 9.0（中度及以上碱化）才报，只有“预警”。
SOIL_ALERT_PH = (Decimal("4.5"), Decimal("9.0"))
# 壤土的干旱线（土壤相对湿度 %）：(中旱上沿 → 预警线, 重旱上沿 → 严重线)，按 DROUGHT_SHIFT 随质地加减
SOIL_ALERT_DROUGHT = (50, 40)
# 默认线要持续越线这么多分钟才报（沿用塘口“持续若干分钟”的判断）
SOIL_ALERT_SUSTAIN_MINUTES = 60

# 基地天气预警的线（四期“数据约定 C2”；评价器 weather_alert_rules 用，能复用上面的常量就直接引用）。
# 用户 2026-12-07 定：暴雨看近 24 小时雨量 ≥ 50 mm，大风按 8 级（瞬时风速 ≥ 17.2 m/s），高温 ≥ 35 ℃，
# 低温按作物定线。
# 严重档（建造者代定）：≥ 100 mm（大暴雨）、≥ 24.5 m/s（10 级）、圣女果低于 0.0 ℃（中霜冻）；高温没有严重档。
_RAIN_LOWER = dict((name, lower) for lower, name in RAIN_GRADES)
RAIN_ALERT = (_RAIN_LOWER["暴雨"], _RAIN_LOWER["大暴雨"])  # (50.0, 100.0) mm，GB/T 28592-2012
WIND_ALERT_LEVELS = (8, 10)
# (17.2, 24.5) m/s，GB/T 28591-2012
WIND_ALERT = tuple(dict(WIND_GRADES)[level] for level in WIND_ALERT_LEVELS)
HEAT_ALERT = HOT_DAY  # 35 ℃，QX/T 595-2021
COLD_ALERT_MONTHS = CROP_COLD_MONTHS  # 荔枝、龙眼只在北京时间 11 月到次年 3 月判断
# 荔枝、龙眼的低温线（≤ 5.0 ℃）与各自的标准编号
COLD_ALERT_LINES = {crop: line for crop, (line, _code, _name) in CROP_COLD.items()}
# 圣女果（QX/T 88-2008 番茄）：(≤ 1.0 ℃ 轻霜冻 → 预警线, 低于 0.0 ℃ 中霜冻 → 严重线)，全年判断
TOMATO_ALERT = (TOMATO_FROST[0][1], TOMATO_FROST[0][0])
COLD_ALERT_STANDARDS = {
    **{crop: code for crop, (_line, code, _name) in CROP_COLD.items()},
    TOMATO_CROP: "QX/T 88-2008",
}

# 依据标准：键 → (标准编号, 标准名称)
STANDARDS = {
    "RAIN": ("GB/T 28592-2012", "降水量等级"),
    "WIND": ("GB/T 28591-2012", "风力等级"),
    "HOT": ("QX/T 595-2021", "气候指数 高温"),
    "WATER": ("GB 11607-89", "渔业水质标准"),
    "DAY": ("GB/T 35221-2017", "地面气象观测规范 总则"),
    "RAIN_QC": ("QX/T 118-2020", "气象观测资料质量控制 地面"),
    "TOMATO_FROST": ("QX/T 88-2008", "作物霜冻害等级"),
    "DROUGHT": ("GB/T 32136-2015", "农业干旱等级"),
    "SOIL_PH": ("HJ 964-2018", "环境影响评价技术导则 土壤环境"),
    # 氮磷钾分级不是标准文件：没有编号，报告上只写这个名称（不写成“国家标准”）
    "NPK": ("", "全国第二次土壤普查养分分级"),
}

# 报告第八节“口径说明”的固定句子
NOTES: list[str] = [
    "气象的“一天”按国家标准从前一日 20 时算到当日 20 时；水质、预警和养殖记录按 0 点到 24 点。",
    "日雨量由探头的累计读数逐次相减得到；读数变小按计数器清零处理，清零前最后一小段雨量可能没有计入。",
    "雨量探头的分辨力约 0.3 mm，达不到气象自动站 0.1 mm 的指标。",
    "风速为探头瞬时值，标准指 10米高度的平均风速，故写“参照”。",
    "预警按养殖公司在平台设置的线触发，与上述标准线分开。",
    "干旱按地块的田间持水量折算土壤相对湿度后参照国家标准判定；没有填土壤质地和田间持水量的地块只列实测值。",
    "土壤酸碱度的分档参照环评导则，仅作参考，不作“超标”结论。",
]
# 只在有地块时才出现的两句（没有地块的报告不印，保持塘口报告原样）
SOIL_NOTES = frozenset(NOTES[-2:])

# 报告固定免责声明
DISCLAIMER = "AI 分析仅作辅助参考；实测数据和化验单原件是依据。"
