"""固定动作目录；设备归属登记独立授权，不授予任意采集配置或控制派发。"""

CATALOG = {
    "company.directory": ["read", "update"],
    "structure.station": ["read", "configure"],
    "structure.group": ["read", "create", "update"],
    "structure.unit": ["read", "create", "update", "move_group", "geometry", "point_binding"],
    "members": [
        "read",
        "join_review",
        "update",
        "scope_manage",
        "reviewer_manage",
        "permission_manage",
        "responsibility_manage",
    ],
    "overview": ["configure"],
    "species": ["read", "create", "update"],
    "templates": ["read", "create", "publish"],
    "formulas": ["configure"],
    "production": [
        "read",
        "stock",
        "supplement",
        "transfer",
        "harvest",
        "mortality",
        "feed",
        "close_cycle",
        "observation",
    ],
    "inventory": ["read", "purchase", "transfer", "issue", "return", "reconcile"],
    "allocations": ["create"],
    "records": ["correct", "void", "review"],
    "photos": ["read", "submit", "manage_unarchived", "rearchive", "correct", "void"],
    "iot.telemetry": ["read"],
    "iot.alerts": ["read", "handle", "configure", "standard_configure", "species_configure"],
    "iot.alert_rules": ["read", "edit", "activate"],
    "iot.alert_simulations": ["read", "run"],
    "iot.alert_baselines": ["read", "edit", "confirm"],
    "iot.alert_imports": ["read", "edit"],
    "iot.alert_points": ["read", "configure"],
    "iot.advice": ["read"],
    "iot.knowledge": ["read"],
    "iot.weather": ["read", "configure"],
    "documents": ["create", "read"],
    "counting": ["create", "read"],
    "reports": ["generate", "download"],
    "lab": ["edit", "external_configure"],
    "report_standards": ["read", "configure"],
    "pond_maps": ["upload", "analyze", "resolve", "correct_code"],
    "collection": [
        "read",
        "register",
        "deploy",
        "transfer",
        "correct",
        "void",
        "review",
        "control_pause",
        "control_reconfirm",
    ],
    "repairs": ["report"],
    # 锦鲤通道：手工水质（KH / GH / 余氯等试剂读数），只在锦鲤公司可用（业务里另查公司类型）
    "koi.water": ["submit"],
    # 锦鲤通道第 2 步：鱼档案（建档、改资料、换池、改状态、参赛记录、拍照共用一个码），只在锦鲤公司可用
    "koi.fish": ["manage"],
    # 病虫害知识库 AI 拍照识别：发起识别、判断识别结果（对 / 错）；读记录按两码任一，在业务事务内核验
    "kb_recognition": ["create", "review"],
}
LABELS = {
    "company.directory": "公开申请设置",
    "structure.station": "基地",
    "structure.group": "管理组",
    "structure.unit": "生产单元",
    "members": "成员权限",
    "overview": "首页重点指标",
    "species": "物种",
    "templates": "模板",
    "formulas": "参考公式",
    "production": "生产作业",
    "inventory": "仓库饲料",
    "allocations": "组到塘分料",
    "records": "记录修订与复核",
    "photos": "农事照片",
    "iot.telemetry": "物联网数据",
    "iot.alerts": "预警",
    "iot.alert_rules": "公司预警规则",
    "iot.alert_simulations": "预警方案试算",
    "iot.alert_baselines": "塘口固定基线",
    "iot.alert_imports": "预警资料",
    "iot.alert_points": "测点水层与深度",
    "iot.advice": "建议",
    "iot.knowledge": "知识",
    "iot.weather": "基地天气",
    "documents": "PDF整理",
    "counting": "AI点数",
    "reports": "养殖报告",
    "lab": "机构检测资料",
    "report_standards": "报告标准依据",
    "pond_maps": "塘图资料与识别",
    "collection": "设备换塘与探头换盒",
    "repairs": "设备报修",
    "koi.water": "锦鲤手工水质",
    "koi.fish": "锦鲤鱼档案",
    "kb_recognition": "AI识别病虫害",
}
ACTIONS = {
    "read": "查看",
    "generate": "生成报告",
    "download": "下载报告",
    "edit": "保存草稿",
    "external_configure": "配置图片识别",
    "activate": "规则生效及停用",
    "run": "执行隔离试算",
    "confirm": "人工确认固定基线",
    "create": "新建",
    "update": "修改",
    "move_group": "调整所属管理组",
    "configure": "配置",
    "geometry": "维护地理范围",
    "point_binding": "绑定测点",
    "join_review": "处理加入申请",
    "scope_manage": "分配资源范围",
    "reviewer_manage": "指定复核负责人",
    "permission_manage": "分配功能权限",
    "responsibility_manage": "分配负责单元",
    "publish": "发布版本",
    "stock": "放养",
    "supplement": "补苗",
    "transfer": "流转",
    "harvest": "捕捞出栏采收",
    "mortality": "死亡",
    "feed": "投喂",
    "close_cycle": "结束本轮",
    "observation": "观察",
    "purchase": "采购入库",
    "issue": "领料",
    "return": "退料",
    "correct": "更正",
    "void": "撤销",
    "review": "事后复核",
    "submit": "拍照上传",
    "manage_unarchived": "查看未归档照片",
    "rearchive": "更正归属",
    "upload": "上传图件",
    "analyze": "识别图件",
    "resolve": "核对识别结果",
    "correct_code": "更正已建塘号",
    "register": "确认实物探头",
    "deploy": "登记盒子换塘",
    "control_pause": "暂停原控制关系",
    "control_reconfirm": "重新确认控制关系",
    "standard_configure": "管理公司鱼种阶段标准",
    "species_configure": "管理塘内保护鱼种及阶段",
    "handle": "认领、处理与备注",
    "reconcile": "饲料核销",
    "report": "报修",
    "manage": "管理鱼档案",
}
PERMISSION_CATALOG = [
    {"code": group + "." + action, "group": group, "label": LABELS[group] + " · " + ACTIONS[action]}
    for group, actions in CATALOG.items()
    for action in actions
]
OWNER_ONLY = frozenset(
    {
        "members.permission_manage",
        "members.scope_manage",
        "members.reviewer_manage",
        "members.update",
        "members.join_review",
        "members.responsibility_manage",
        "company.directory.update",
    }
)
for item in PERMISSION_CATALOG:
    # 可单独授予 = 属于权限清单某一项（人员管理 members.* 与公司名录 company.directory.* 不在清单里）
    item["delegable"] = item["code"] not in OWNER_ONLY and not item["code"].startswith(
        ("members.", "company.directory.")
    )
    if item["code"] == "collection.transfer":
        item["label"] = LABELS["collection"] + " · 登记探头换盒"
    if item["code"] == "koi.water.submit":
        # “submit”在动作表里是“拍照上传”，这里单独起名
        item["label"] = LABELS["koi.water"] + " · 填手工水质"
    if item["code"] == "kb_recognition.review":
        # “review”在动作表里是“事后复核”，这里单独起名
        item["label"] = LABELS["kb_recognition"] + " · 判断识别结果"
    if item["code"] == "photos.manage_unarchived":
        item.update(deprecated=True, delegable=False, label="照片 · 历史未归档读项（已统一照片查看）")
PERMISSION_CODES = {p["code"] for p in PERMISSION_CATALOG}
FARMER_BASE = {
    code
    for code in PERMISSION_CODES
    if code.startswith(
        (
            "production.",
            "inventory.",
            "allocations.",
            "records.",
            "photos.",
            "iot.",
            "documents.",
            "counting.",
        )
    )
}
NEW_REPORT_PERMISSIONS = {
    p for p in PERMISSION_CODES if p.startswith(("reports.", "lab.", "report_standards."))
}
DERIVED_REPORT_PERMISSIONS = {"reports.read", "lab.read"}
NEW_ALERT_PERMISSIONS = {p for p in PERMISSION_CODES if p.startswith(("iot.alert_rules.", "iot.alert_simulations.", "iot.alert_baselines.", "iot.alert_imports.", "iot.alert_points."))} | {"iot.weather.configure"}
FARMER_BASE.difference_update(NEW_ALERT_PERMISSIONS)
FARMER_BASE.discard("photos.manage_unarchived")
FARMER_BASE.discard("iot.alerts.configure")
FARMER_BASE.difference_update({"iot.alerts.standard_configure", "iot.alerts.species_configure"})
FARMER_BASE |= {
    "structure.station.read",
    "structure.group.read",
    "structure.unit.read",
    "species.read",
    "templates.read",
}


def baseline(role):
    """旧四职责口径（第三期前）。运行时权限已改由 effective_permissions 按职责默认 + 个人调整计算，
    这里只保留给本地演练夹具（local_fixture 把演练账号补成旧口径的个人调整）与旧用例对照。"""
    if role == "PERMISSION_OWNER":
        return {"members.join_review", "company.directory.read", "company.directory.update"}
    if role == "COMPANY_ADMIN":
        # 新增预警配置不从旧角色通配继承；真实最高负责人由Tx.permissions明确授予。
        return set(PERMISSION_CODES) - NEW_ALERT_PERMISSIONS - NEW_REPORT_PERMISSIONS - {
            "iot.alerts.configure", "iot.alerts.standard_configure", "iot.alerts.species_configure"
        }
    if role == "MANAGER":
        # 新的设备移动能力由公司逐项分配，不从既有农事管理角色推定。
        return {
            p
            for p in PERMISSION_CODES
            if not p.startswith(("members.", "company.directory.", "collection."))
            and p not in NEW_ALERT_PERMISSIONS | NEW_REPORT_PERMISSIONS
            and p not in {
                "iot.alerts.configure", "iot.alerts.standard_configure", "iot.alerts.species_configure"
            }
        }
    if role == "PHOTO_MANAGER":
        return FARMER_BASE | {"photos.manage_unarchived"}
    return set(FARMER_BASE)


def business_permission(kind):
    if kind == "ALERT_WEATHER_SOURCE":
        return "iot.weather.configure"
    if kind == "COMPANY_ALERT_RULE":
        return "iot.alert_rules.edit"
    if kind == "ALERT_BASELINE":
        return "iot.alert_baselines.edit"
    if kind == "SPECIES_ALERT_STANDARDS":
        return "iot.alerts.standard_configure"
    if kind == "POND_SPECIES_ALERTS":
        return "iot.alerts.species_configure"
    if kind in {
        "STOCK",
        "SUPPLEMENT",
        "TRANSFER",
        "HARVEST",
        "MORTALITY",
        "FEED",
        "CLOSE_CYCLE",
        "OBSERVATION",
    }:
        return "production." + kind.lower()
    if kind in {"PURCHASE", "ISSUE", "RETURN", "WAREHOUSE_TRANSFER"}:
        return "inventory." + ("transfer" if kind == "WAREHOUSE_TRANSFER" else kind.lower())
    if kind == "ALLOCATION":
        return "allocations.create"
    return "photos.submit"


def route_permission(path, method):
    tail = path.split("/organizations/", 1)[-1].split("/", 1)
    if len(tail) < 2:
        return None
    p = tail[1].split("/")
    resource = p[0]
    write = method not in {"GET", "HEAD"}
    from .alert_retired import is_retired

    if is_retired(method, "/" + tail[1]):
        # 已停用的旧预警接口：登录的公司成员都应看到“请更新小程序”，不因缺旧权限变成 403。
        return None
    if resource in {"kb-recognition", "kb-recognition-jobs"}:
        # AI 拍照识别：发起要 kb_recognition.create，判对错要 kb_recognition.review，
        # 读记录两码任一即可、平台超管另判，都在业务事务内核验
        return None
    if resource == "koi":
        if len(p) > 1 and (p[1] in {"fish", "fish-options"} or p[1].startswith("fish-")):
            # 鱼档案：看按“看记录”（photos.read）；写（管理鱼档案）在业务事务内先查公司类型（非锦鲤 409）再查权限
            return None if write else "photos.read"
        if len(p) > 1 and p[1] == "monthly-reports" and not write:
            # 锦鲤月度养殖报告：谁能看只由 koi_monthly_api.can_view 在业务事务内判（没权限一律 404），
            # 这里不预检“看读数”，免得没权限的人拿到 403、或有权看报告的人被读数权挡住
            return None
        if len(p) > 1 and p[1] == "disease-knowledge" and not write:
            # 锦鲤病害知识库：与 /knowledge 同为“看知识库”
            return "iot.knowledge.read"
        # 锦鲤公司级接口：读按“看读数”；作废手工读数要“录入人本人或能改提醒设置”，在业务事务内核验。
        return None if write else "iot.telemetry.read"
    if resource == "species-alert-standards":
        # 目录还供仅有放养/补苗权的成员选阶段，事务内按动作单独校验。
        return None
    if resource == "collection":
        if not write:
            # 动作准备页单独核对该动作及源/目标范围，不要求同时拥有历史读取权。
            return None if p[1:] == ["options"] else "collection.read"
        action = {
            "registrations": "register",
            "deployment-moves": "deploy",
            # 盒子拆回 / 报废：与换塘同一权限（2026-11-24 用户确认）
            "detachments": "deploy",
            "scraps": "deploy",
            "transfers": "transfer",
            # 取下探头、换盒一步做完：同“探头换盒”
            "removals": "transfer",
            "relocations": "transfer",
            # 换过、取下探头以后把设置发到盒子：同“探头换盒”
            "configuration-syncs": "transfer",
            # 改联网方式、再试一次：同“装盒子”，“加盒子”权限在 network_settings._authorize 里另查
            "network-settings": "deploy",
            "retries": "deploy",
            "corrections": "correct",
            "voids": "void",
            "reviews": "review",
            "control-pauses": "control_pause",
            "control-reconfirmations": "control_reconfirm",
        }.get(p[-1])
        return "collection." + action if action else "collection.read"
    if resource == "pond-maps":
        if not write:
            return None
        return "pond_maps.analyze" if p[-1] == "analysis-jobs" else "pond_maps.upload"
    if resource == "pond-map-items":
        # Body-dependent decisions independently require resolve or correct_code
        # inside the same write transaction.
        return None
    if resource == "pond-map-jobs":
        return None
    if resource == "bootstrap" or resource == "sync":
        return None
    if resource == "permission-resources":
        return "members.scope_manage"
    if resource == "responsibility-resources":
        return "members.responsibility_manage"
    if resource == "overview-settings":
        return "overview.configure" if write else None
    if resource in {"alert-overview", "alert-rules", "alert-baselines", "alert-simulations", "weather-source-options", "alert-point-options"}:
        # 各域动作独立，在业务事务内重验，不能由旧read路由放大。
        return None
    if resource == "alert-center":
        return "iot.alerts.read"
    if resource == "alerts":
        # 列表/详情要能看预警；认领/处理/备注要“处理预警”。塘范围在事务内核验。
        if write and p[-1] in {"claim", "handle", "notes"}:
            return "iot.alerts.handle"
        return "iot.alerts.read"
    if resource == "alert-test" or p[:2] == ["me", "alert-channels"]:
        # 测试提醒只发给自己、我的通知通道（含服务号绑定/解绑）只看自己：都需要能看预警。
        return "iot.alerts.read"
    if resource == "permissions":
        return "members.permission_manage"
    if resource == "directory-settings":
        return "company.directory." + ("update" if write else "read")
    if resource == "join-requests":
        return "members.join_review"
    if resource == "reviewers":
        return "members.reviewer_manage"
    if resource == "members":
        if len(p) == 2 and p[1] == "configuration-preview":
            return "members.permission_manage"
        if len(p) > 2 and p[2] == "responsibilities":
            return "members.responsibility_manage"
        if len(p) > 2 and p[2] in {"permissions", "adjustments"}:
            return "members.permission_manage"
        if len(p) > 2 and p[2] == "scopes":
            return "members.scope_manage"
        return "members." + ("update" if write else "read")
    if resource == "bases":
        # 基地列表和详情（只读）：看基地或看塘任一即可、保险查看一律 404，都在 bases._member 里判
        return None
    if resource == "device-board":
        # 设备清单、盒子页（只读）：全公司设备或看塘任一即可、看不到的和保险查看一律 404，都在 device_facts.load 里判
        return None
    if resource == "device-replacements":
        # 换一台新盒子：探头换盒、装盒子、加盒子三样都要，在 device_replacements._authorize 里判
        return None
    if resource == "stations":
        if p[-1] == "weather-sources":
            return None
        if len(p) > 2 and p[-2:] == ["weather-forecast", "refresh"] and write:
            return None
        if p[-1] in {"weather", "weather-forecast", "weather-observed"}:
            return "iot.weather.read"
        if p[-1] == "settings" and write:
            return "structure.station.configure"
        return "iot.alerts.read" if p[-1] in {"alerts", "water-monitor"} else "structure.station.read"
    if resource in {"groups", "units"}:
        kind = "group" if resource == "groups" else "unit"
        if resource == "units" and len(p) > 2:
            suffix = "/".join(p[2:])
            if p[2] == "alert-points":
                return None
            if p[2] == "koi":
                # 锦鲤鱼池接口：只读按“看读数”；写（填手工水质）在业务事务内先查公司类型（非锦鲤 409）再查权限——
                # 非锦鲤公司成员的有效权限里没有锦鲤专用码，在这里预检会先回 403
                return None if write else "iot.telemetry.read"
            if suffix == "soil-nutrients":
                # 地块土壤化验（只读）：lab.read 是派生共享阅读码，不在有效权限集合里，
                # 由 soil_nutrient_reads.read 在业务事务内用 quality_reports.require_any 判
                return None
            if p[2] == "soil-nutrient-entries":
                # 直接填写的土壤化验值：读同上，在业务事务内判；填、改要“上传检测资料”，
                # 地块的管理范围在 soil_nutrient_entries 里再核
                return "lab.edit" if write else None
            if suffix == "water-analysis":
                # AI 水质分析（只读）：按“看读数”，塘可见性在业务事务内由 tx.resource 再核
                return None if write else "iot.telemetry.read"
            if suffix == "species-stage-changes":
                return "iot.alerts.species_configure" if write else None
            if suffix in {"species-alerts", "species-alerts/history"}:
                return None
            if suffix in {"alert-rules", "alert-plan", "alert-items", "alert-recipients"}:
                # 独立动作/最高负责人以及塘范围在写事务内重新核验。
                return None
            if p[2] == "planting-records":
                # 地块种植记录（四期 Task 5）：记、作废要“记观察”，看要“看生产记录”；
                # 作废限本人或公司管理员、地块可见性都在业务事务内（planting_records）再核
                return "production.observation" if write else "production.read"
            if suffix in {"cameras", "camera-views", "sample-trees", "camera-ptz"} and write:
                # 果园摄像头登记（相机、视角、样本树）和调球机：新增也按“修改单元”，不是“新建单元”
                return "structure.unit.update"
            if suffix == "group-moves":
                return "structure.unit.move_group" if write else "structure.unit.read"
            if suffix in {"workspace", "cycles", "daily-totals", "source-intakes"}:
                return "production.read"
            if suffix in {"geometry", "geometry-versions"}:
                return "structure.unit.geometry" if write else "structure.unit.read"
            if suffix == "point-bindings":
                return "structure.unit.point_binding" if write else "structure.unit.read"
            if suffix.startswith("iot/"):
                return "iot.telemetry.read"
            if suffix in {"alerts", "advice"}:
                return "iot." + suffix + ".read"
            if suffix == "water-monitor":
                return "iot.alerts.read"
        return f"structure.{kind}." + ("create" if method == "POST" else "update" if write else "read")
    if resource == "crops":
        # 地块作物下拉（全平台共用清单，只读）
        return "structure.unit.read"
    if resource == "species":
        return "species." + ("create" if method == "POST" else "update" if write else "read")
    if resource == "templates":
        if p[-1] == "calculate":
            return "templates.read"
        return "templates." + ("publish" if len(p) > 2 and write else "create" if write else "read")
    if resource == "discrepancies":
        return None
    if resource == "production" and p[1:] in [["feed-sources"], ["feed-unit-options"]]:
        return "production.feed"
    if resource == "production" and p[1:] in [["supplement-options"], ["supplement-unit-options"]]:
        return "production.supplement"
    if resource in {"batches", "production"}:
        return "production.read" if not write else None
    if resource == "review-queue":
        return "records.review"
    if resource == "records":
        if write and p[-1] == "corrections":
            # 更正要“更正记录”，饲料核销要“饲料核销”：按请求内容在业务事务内核验（service.correction）。
            return None
        return (
            "records." + ("correct" if p[-1] == "corrections" else "void" if p[-1] == "voids" else "review")
            if write
            else None
        )
    if resource == "inventory" and p[1:] == ["operation-options"]:
        # Query中的具体动作在同一业务事务内独立核验。
        return None
    if resource in {
        "warehouses",
        "feed-products",
        "feed-lots",
        "inventory",
        "material-issues",
        "material-destination-summary",
    }:
        return "inventory.read" if not write else None
    if resource == "material-allocations":
        return "allocations.create" if write else "inventory.read"
    if resource in {"photo-assignment-options", "photo-assignment-units"}:
        return "photos.rearchive"
    if resource == "photos":
        return "photos." + (
            "submit"
            if len(p) == 1 and write
            else "correct"
            if p[-1] == "corrections"
            else "void"
            if p[-1] == "voids"
            else "read"
        )
    if resource == "media":
        return None
    if resource == "ai-reports":
        # 承保基地 AI 分析报告（公司版）：要“看报告”。reports.read 是按基地派生的共享阅读码，
        # 不在有效权限集合里（tx.require 会把非负责人全挡掉），所以这里不预检，
        # 由 ai_report_company_api 在业务事务内用 quality_reports.require_any 判
        return None
    if resource == "ai-membership":
        # 公司侧 AI 会员：概况任何成员可看，办理只限公司最高权限，
        # 都由 ai_membership_api 在业务事务内用 is_company_permission_owner 判，不另加权限码
        return None
    if resource in {"document-jobs", "counting-jobs"}:
        return (
            ("documents" if resource == "document-jobs" else "counting")
            + "."
            + ("create" if write else "read")
        )
    if resource == "knowledge":
        return "iot.knowledge.read"
    if resource == "weather":
        return "iot.weather.read"
    return None
