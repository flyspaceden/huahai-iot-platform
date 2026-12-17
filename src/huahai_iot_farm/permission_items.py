"""权限清单（13 类）与 8 个职责的默认项：后台“职责设置”、公司“个人调整”、小程序三端共用。

每一项背后是一组农事码（小程序 / 农事接口）与后台码（电脑后台）。勾了“做”的项自动带上同组的“看”码
（隐含读码，不在清单里单独显示）；含需要另一人复核的后台码时连带 change_request:read。
数据库里 farm.permission_items 是本文件的镜像（迁移 013 写入，测试断言两边一致），
farm.role_default_items 存职责默认项（初值 = ROLE_DEFAULT_ITEMS，之后由平台“职责设置”修改）。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, NamedTuple

from .permissions import PERMISSION_CODES as FARM_CODES

Tier = Literal["d", "a", "o"]  # d=日常 a=进阶 o=运维


class Item(NamedTuple):
    key: str
    category: int
    category_name: str
    label: str
    tier: Tier
    farm_codes: tuple[str, ...]
    backend_codes: tuple[str, ...]


CATEGORIES: tuple[tuple[int, str, str], ...] = (
    (1, "查看", "eye"),
    (2, "日常养殖记录", "notebook"),
    (3, "生产决定", "fish"),
    (4, "记录管理", "check"),
    (5, "预警", "bell"),
    (6, "检测与报告", "report"),
    (7, "仓库饲料", "warehouse"),
    (8, "基地与塘", "pond"),
    (9, "养殖配置（全公司共用）", "settings"),
    (10, "设备", "device"),
    (11, "设备运维", "tool"),
    (12, "数据与大屏", "screen"),
    (13, "系统与建议", "shield"),
)
_NAMES = {cid: name for cid, name, _ in CATEGORIES}

# (key, 类别, 界面文字, 层级, 农事码, 后台码)
_ROWS: tuple[tuple[str, int, str, Tier, tuple[str, ...], tuple[str, ...]], ...] = (
    # 1 查看（所有职责都有）
    ("view_readings", 1, "看读数和曲线", "d", ("iot.telemetry.read",), ("telemetry:read", "metric:read")),
    (
        "view_alerts",
        1,
        "看预警",
        "d",
        (
            "iot.alerts.read",
            "iot.alert_rules.read",
            "iot.alert_simulations.read",
            "iot.alert_baselines.read",
            "iot.alert_imports.read",
            "iot.alert_points.read",
        ),
        (),
    ),
    ("view_screen", 1, "看大屏", "d", (), ("screen:read", "surface.screen.access")),
    ("view_records", 1, "看养殖记录", "d", ("production.read", "photos.read"), ("batch:read",)),
    ("view_reports", 1, "看报告和检测资料", "d", ("report_standards.read",), ("inspection:read",)),
    (
        "view_advice",
        1,
        "看建议、知识库和天气",
        "d",
        ("iot.advice.read", "iot.knowledge.read", "iot.weather.read"),
        ("advice:read",),
    ),
    # 看设备状态只看自己管的塘里的设备（按塘设备视图 = 能看这口塘的读数）；全公司设备清单（collection.read）
    # 只随类别 10 / 11 的“做”项作为隐含读码带上（设备员、公司超管）。
    (
        "view_devices",
        1,
        "看设备状态",
        "d",
        ("iot.telemetry.read",),
        ("gateway:read", "sensor:read", "station:read"),
    ),
    ("view_stock", 1, "看仓库库存", "d", ("inventory.read",), ()),
    # 2 日常养殖记录
    ("feed", 2, "喂料", "d", ("production.feed",), ()),
    ("mortality", 2, "记死鱼", "d", ("production.mortality",), ()),
    ("observation", 2, "记观察", "d", ("production.observation",), ()),
    ("photo_upload", 2, "拍照上传", "d", ("photos.submit",), ()),
    ("ai_counting", 2, "AI 点数", "d", ("counting.create", "counting.read"), ()),
    # 病虫害知识库 AI 拍照识别：发起识别（看自己发起的记录）
    ("kb_recognition", 2, "AI 识别病虫害", "d", ("kb_recognition.create",), ()),
    ("pdf_documents", 2, "整理 PDF 资料", "d", ("documents.create", "documents.read"), ()),
    # 锦鲤通道：手工水质读数（只在锦鲤公司可用；水产养殖公司勾了也用不上）
    ("koi_water", 2, "填手工水质（锦鲤）", "d", ("koi.water.submit",), ()),
    # 锦鲤通道第 2 步：鱼档案（建档、改资料、换池、改状态、参赛记录、拍照），只在锦鲤公司可用
    ("koi_fish", 2, "管理鱼档案（锦鲤）", "d", ("koi.fish.manage",), ()),
    # 3 生产决定
    ("stock", 3, "放苗（含期初建账）", "d", ("production.stock",), ()),
    ("supplement", 3, "补苗", "d", ("production.supplement",), ()),
    ("transfer_pond", 3, "转塘", "d", ("production.transfer",), ()),
    ("harvest", 3, "捕捞", "d", ("production.harvest",), ()),
    ("close_cycle", 3, "结束本轮", "d", ("production.close_cycle",), ()),
    # 4 记录管理
    ("daily_review", 4, "每日确认", "d", ("records.review",), ()),
    ("correct_record", 4, "更正记录", "d", ("records.correct",), ()),
    ("void_record", 4, "撤销记录", "d", ("records.void",), ()),
    ("correct_photo", 4, "更正照片归属", "d", ("photos.rearchive", "photos.correct"), ()),
    ("void_photo", 4, "撤销照片", "d", ("photos.void",), ()),
    # AI 拍照识别：判断识别结果对不对（看全公司的识别记录）
    ("kb_recognition_review", 4, "判断识别结果", "d", ("kb_recognition.review",), ()),
    # 5 预警
    ("handle_alert", 5, "处理预警（认领、处理、备注）", "d", ("iot.alerts.handle",), ()),
    ("alert_settings", 5, "改提醒设置", "d", ("iot.alerts.configure", "iot.alerts.species_configure"), ()),
    ("alert_rules", 5, "公司预警规则", "a", ("iot.alert_rules.edit", "iot.alert_rules.activate"), ()),
    (
        "alert_baselines",
        5,
        "塘口固定基线",
        "a",
        ("iot.alert_baselines.edit", "iot.alert_baselines.confirm", "iot.alert_imports.edit"),
        (),
    ),
    ("alert_points", 5, "测点水层与深度", "a", ("iot.alert_points.configure",), ()),
    ("alert_simulation", 5, "预警方案试算", "a", ("iot.alert_simulations.run",), ()),
    ("weather_settings", 5, "基地天气设置", "a", ("iot.weather.configure",), ()),
    ("species_standards", 5, "鱼种阶段标准", "a", ("iot.alerts.standard_configure",), ()),
    # 6 检测与报告
    ("lab_upload", 6, "上传检测资料", "d", ("lab.edit",), ()),
    ("report_generate", 6, "生成报告", "d", ("reports.generate",), ()),
    ("report_download", 6, "下载报告", "d", ("reports.download",), ()),
    ("report_standards", 6, "报告标准依据", "a", ("report_standards.configure",), ()),
    ("lab_recognition", 6, "配置图片识别", "a", ("lab.external_configure",), ()),
    ("inspection", 6, "检验（新建、完成）", "a", (), ("inspection:create", "inspection:finalize")),
    # 7 仓库饲料
    ("purchase", 7, "采购入库", "d", ("inventory.purchase",), ()),
    ("warehouse_transfer", 7, "调拨", "d", ("inventory.transfer",), ()),
    ("issue", 7, "领料", "d", ("inventory.issue",), ()),
    ("return_material", 7, "退料", "d", ("inventory.return",), ()),
    ("allocate_to_pond", 7, "分料到塘", "d", ("allocations.create",), ()),
    ("feed_reconcile", 7, "饲料核销", "d", ("inventory.reconcile",), ()),
    # 8 基地与塘
    ("pond_edit", 8, "建和改塘", "d", ("structure.unit.create", "structure.unit.update"), ()),
    ("group_edit", 8, "建和改管理组", "d", ("structure.group.create", "structure.group.update"), ()),
    ("pond_move_group", 8, "调整塘所属的组", "d", ("structure.unit.move_group",), ()),
    ("station_settings", 8, "基地设置", "d", ("structure.station.configure",), ("station:update",)),
    (
        "pond_maps",
        8,
        "上传和核对塘图",
        "d",
        ("pond_maps.upload", "pond_maps.analyze", "pond_maps.resolve"),
        (),
    ),
    ("pond_code_correct", 8, "更正塘号", "d", ("pond_maps.correct_code",), ()),
    ("pond_geometry", 8, "维护塘的地理范围", "a", ("structure.unit.geometry",), ()),
    ("point_binding", 8, "绑定测点", "a", ("structure.unit.point_binding",), ()),
    # 9 养殖配置（全公司共用：只有全公司范围的人勾了才生效）
    ("species", 9, "物种", "d", ("species.create", "species.update"), ()),
    ("templates", 9, "模板", "d", ("templates.create", "templates.publish"), ()),
    ("formulas", 9, "参考公式", "a", ("formulas.configure",), ()),
    ("overview_metrics", 9, "首页重点指标", "a", ("overview.configure",), ()),
    # 10 设备
    ("repair", 10, "报修", "d", ("repairs.report",), ()),
    ("add_box", 10, "加盒子", "d", (), ("gateway:create",)),
    ("add_probe", 10, "加探头与接入新传感器", "d", (), ("sensor:create", "sensor:update")),
    ("box_move", 10, "盒子换塘与处理报修单", "d", ("collection.deploy",), ()),
    ("probe_move", 10, "探头换盒", "d", ("collection.transfer",), ("sensor:move",)),
    ("probe_confirm", 10, "确认实物探头", "d", ("collection.register",), ()),
    (
        "device_correct",
        10,
        "更正或撤销设备登记",
        "d",
        ("collection.correct", "collection.void", "collection.review"),
        (),
    ),
    # 11 设备运维
    ("gateway_config", 11, "网关与采集配置", "o", (), ("gateway:update",)),
    ("gateway_activate", 11, "网关启用和撤销", "o", (), ("gateway:activate", "gateway:revoke")),
    ("gateway_credentials", 11, "轮换网关凭据", "o", (), ("gateway:credential:rotate",)),
    ("sensor_calibrate", 11, "传感器标定", "o", (), ("sensor:calibrate",)),
    (
        "control_relation",
        11,
        "暂停或重新确认控制关系",
        "a",
        ("collection.control_pause", "collection.control_reconfirm"),
        (),
    ),
    (
        "smart_feeding",
        11,
        "智能饲喂",
        "a",
        (),
        ("feeding:prepare", "feeding:review", "feeding:safety_lock", "feeding:safety_release"),
    ),
    # 12 数据与大屏
    ("telemetry_correct", 12, "遥测更正", "o", (), ("telemetry:correct",)),
    ("ingest_messages", 12, "查看接入消息与拒绝", "o", (), ("telemetry:read",)),
    ("screen_configure", 12, "大屏配置", "o", (), ("screen:configure",)),
    ("screen_publish", 12, "大屏发布", "o", (), ("screen:publish",)),
    ("screen_templates", 12, "大屏模板", "o", (), ("screen:template-manage",)),
    # 13 系统与建议
    ("system_health", 13, "系统健康", "o", (), ("system:read",)),
    ("security_events", 13, "系统安全事件", "o", (), ("alert:read", "alert:ack", "alert:dispose")),
    ("ai_advice", 13, "AI 建议", "o", (), ("advice:create", "advice:review")),
)

ITEMS: tuple[Item, ...] = tuple(
    Item(key, cat, _NAMES[cat], label, tier, farm, backend) for key, cat, label, tier, farm, backend in _ROWS
)
ITEM_KEYS = frozenset(item.key for item in ITEMS)
# 锦鲤专用项 / 码：水产养殖公司看到的清单、职责默认、个人调整、权限目录里一律不显示（界面与改动前一致）；
# 服务端有效权限里仍可能带这个码（锦鲤接口对非锦鲤公司另回 409 KOI_ONLY）。平台“职责设置”照常显示。
KOI_ONLY_ITEMS = frozenset({"koi_water", "koi_fish"})
KOI_ONLY_FARM_CODES = frozenset({"koi.water.submit", "koi.fish.manage"})
_BY_KEY = {item.key: item for item in ITEMS}

VIEW_ITEMS = frozenset(item.key for item in ITEMS if item.category == 1)


def _category(cid, tier=None):
    return {i.key for i in ITEMS if i.category == cid and (tier is None or i.tier == tier)}


ROLE_DEFAULT_ITEMS: dict[str, frozenset[str]] = {
    "COMPANY_ADMIN": ITEM_KEYS,
    "MANAGER": VIEW_ITEMS
    | _category(2)
    | _category(3)
    | _category(4)
    | _category(5, "d")
    | _category(6, "d")
    | _category(8, "d")
    | {"repair"},
    "TECHNICIAN": VIEW_ITEMS
    | {"mortality", "observation", "photo_upload", "koi_water", "koi_fish"}
    | {"kb_recognition", "kb_recognition_review"}
    | _category(5, "d")
    | _category(6, "d")
    | {"repair"},
    "FARMER": VIEW_ITEMS
    | {
        "feed",
        "mortality",
        "observation",
        "photo_upload",
        "handle_alert",
        "repair",
        "koi_water",
        "koi_fish",
        "kb_recognition",
    },
    "WAREHOUSE": VIEW_ITEMS | _category(7) | {"repair", "kb_recognition"},
    "EQUIPMENT": VIEW_ITEMS | _category(10) | {"kb_recognition"},
    "OBSERVER": VIEW_ITEMS,
    "SCREEN_VIEWER": {"view_screen"},
}
ROLE_DEFAULT_ITEMS = {role: frozenset(keys) for role, keys in ROLE_DEFAULT_ITEMS.items()}

# farm.role_definitions 的初值：(职责码, 名称, 现实里是谁, 主要用, 排序, 平台可改默认)
ROLE_DEFINITIONS: tuple[tuple[str, str, str, str, int, bool], ...] = (
    ("COMPANY_ADMIN", "公司超级管理员", "老板、总经理（可多位，至少一位）", "电脑 + 手机", 1, False),
    ("MANAGER", "场长", "基地负责人、生产主管", "电脑 + 手机", 2, True),
    ("TECHNICIAN", "技术员", "水质员、病害技术员", "手机为主", 3, True),
    ("FARMER", "养殖员", "塘头工、投喂工", "手机", 4, True),
    ("WAREHOUSE", "仓管员", "饲料和物资管理", "手机 + 电脑", 5, True),
    ("EQUIPMENT", "设备员", "电工、设备运维", "手机 + 电脑", 6, True),
    ("OBSERVER", "只看", "财务、来访领导、合作方", "大屏或手机", 7, True),
    ("SCREEN_VIEWER", "只看大屏", "只需要看大屏的人（值班室、来访领导）", "电脑大屏", 8, False),
)
ROLE_CODES = tuple(row[0] for row in ROLE_DEFINITIONS)

# 每个在用成员都有的基础码（不在清单里显示，按职责之外的固定规则带上）
BASE_FARM_CODES = frozenset(
    {
        "structure.station.read",
        "structure.group.read",
        "structure.unit.read",
        "species.read",
        "templates.read",
    }
)
BASE_BACKEND_CODES = frozenset({"surface.backend.access", "organization:read", "station:read"})

# 第 8 个职责“只看大屏”：后台只有大屏两码（没有进电脑后台和上面的基础后台码），个人调整不生效也不能写。
# 与 SQL 021 farm.role_allows_backend / iam.farm_member_permission 同口径。
SCREEN_VIEWER = "SCREEN_VIEWER"
SCREEN_BACKEND_CODES = frozenset({"screen:read", "surface.screen.access"})
# 只看大屏（含办公室大屏幕账号）在大屏上能看读数 / 趋势、预警、设备状态（用户决定 2026-11-24）：
# 只在大屏读取事务里（screen_surface，见 repository.Tx.permissions）加这几个读码，范围仍是自己的基地；
# 不进职责默认、不进小程序 bootstrap —— 否则小程序 / 农事接口也跟着放开（预警读权限还连带服务号绑定、
# 预警推送收件人这些写和通知）。collection.read 在大屏里只用于按塘列设备。
SCREEN_SURFACE_FARM_READS = frozenset({"iot.telemetry.read", "iot.alerts.read", "collection.read"})


def base_backend_codes(role: str) -> frozenset[str]:
    """这个职责的人都有的基础后台码；只看大屏没有。"""
    return frozenset() if role == SCREEN_VIEWER else BASE_BACKEND_CODES


def role_backend_codes(role: str, backend: frozenset[str]) -> frozenset[str]:
    """职责默认项展开的后台码 → 这个职责实际得到的后台码（只看大屏只留大屏两码）。"""
    if role == SCREEN_VIEWER:
        return backend & SCREEN_BACKEND_CODES
    return backend | BASE_BACKEND_CODES

# 隐含读码：同组的 .read / :read，另加几条跨组规则
_FARM_EXTRA_READS = {
    "allocations.create": ("inventory.read",),
    "pond_maps.upload": ("structure.station.read", "structure.unit.read"),
    "pond_maps.analyze": ("structure.station.read", "structure.unit.read"),
    "pond_maps.resolve": ("structure.station.read", "structure.unit.read"),
    "pond_maps.correct_code": ("structure.station.read", "structure.unit.read"),
}
BACKEND_READS = frozenset(
    {
        "gateway:read",
        "sensor:read",
        "screen:read",
        "inspection:read",
        "advice:read",
        "feeding:read",
        "alert:read",
        "telemetry:read",
        "station:read",
        "batch:read",
        "metric:read",
    }
)
# 需要另一人复核的后台码（与 huahai_iot_admin.function_permissions 的 maker_checker_required 一致，测试核对）
MAKER_CHECKER_BACKEND = frozenset(
    {
        "advice:review",
        "feeding:prepare",
        "feeding:review",
        "feeding:safety_release",
        "gateway:activate",
        "gateway:credential:rotate",
        "gateway:revoke",
        "inspection:finalize",
        "sensor:calibrate",
        "telemetry:correct",
    }
)
CHANGE_REQUEST_READ = "change_request:read"


def implied_farm_reads(code: str) -> tuple[str, ...]:
    group = code.rsplit(".", 1)[0]
    reads = [group + ".read"] if group + ".read" in FARM_CODES and group + ".read" != code else []
    return tuple(reads) + _FARM_EXTRA_READS.get(code, ())


# 加探头、换盒都要先读盒子现在的设置
_BACKEND_EXTRA_READS = {"sensor:create": ("gateway:read",), "sensor:move": ("gateway:read",)}


def implied_backend_reads(code: str) -> tuple[str, ...]:
    read = code.split(":", 1)[0] + ":read"
    reads = (read,) if read in BACKEND_READS and read != code else ()
    return reads + _BACKEND_EXTRA_READS.get(code, ()) + ((CHANGE_REQUEST_READ,) if code in MAKER_CHECKER_BACKEND else ())


def expand(items: Iterable[str]) -> tuple[frozenset[str], frozenset[str]]:
    """项 → (农事码 + 隐含读码, 后台码 + 隐含读码 + 复核需要的 change_request:read)。未知项报错。"""
    farm: set[str] = set()
    backend: set[str] = set()
    for key in items:
        item = _BY_KEY[key]
        for code in item.farm_codes:
            farm.add(code)
            farm.update(implied_farm_reads(code))
        for code in item.backend_codes:
            backend.add(code)
            backend.update(implied_backend_reads(code))
    return frozenset(farm), frozenset(backend)


def role_codes(role: str) -> tuple[frozenset[str], frozenset[str]]:
    """职责默认（初值）展开后的全部码，含所有成员都有的基础码；与 SQL farm.role_allows_* 同口径。"""
    farm, backend = expand(ROLE_DEFAULT_ITEMS[role])
    return farm | BASE_FARM_CODES, role_backend_codes(role, backend)


def items_for_codes(farm: set[str] | frozenset[str], backend: set[str] | frozenset[str]) -> set[str]:
    """反查：一项的全部码都在给定码里才算有这一项（个人调整显示用）。"""
    farm, backend = set(farm), set(backend)
    return {item.key for item in ITEMS if set(item.farm_codes) <= farm and set(item.backend_codes) <= backend}


# 个人调整可存的码：清单里各项的农事码 / 后台码及其隐含读码 / 复核读码
# （人员管理 members.*、公司名录 company.directory.*、停用读项、基础码之外的平台专属码都不在内）
ADJUSTABLE_FARM_CODES, ADJUSTABLE_BACKEND_CODES = expand(ITEM_KEYS)
