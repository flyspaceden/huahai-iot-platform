"""认证上下文与受保护业务服务；后台与农户端使用同一实现。"""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from . import formulas, production, warehouse
from . import models as m
from .ai_gate import AiGate
from .local_fixture import LOCAL_PROFILES
from .repository import fail


def _lab_settings_bridge(tail):
    if len(tail) <= 1:
        return False
    parts = tail[1].split("/")
    if parts == ["lab-external-settings"]:
        return True
    if len(parts) != 3 or parts[:2] != ["lab-external-settings", "receipts"]:
        return False
    try:
        return str(UUID(parts[2])) == parts[2].lower()
    except ValueError:
        return False


class FarmService:
    def __init__(
        self,
        repository,
        *,
        private_storage_root,
        local_test_mode=False,
        local_profiles=None,
        iam_authenticator=None,
        iot_reader=None,
        wechat_code_exchange=None,
        counting_provider=None,
        weather_provider=None,
        weather_coordinate_proof=None,
        pond_map_provider=None,
        collection_configuration_factory=None,
        alert_notification_provider=None,
        load_alert_provider_from_environment=True,
        admin_session_cookie_names=None,
        quality_report_provider=None,
        lab_document_provider=None,
        koi_summary_provider=None,
        ai_report_provider=None,
        lab_dispatch_authority=False,
        lab_dispatch_receipts=False,
        lab_dispatch_status=None,
        phone_binding=None,
        alert_channels=None,
        load_alert_channels_from_environment=True,
        oa_binding=None,
        alert_cursor_key=None,
        kb_recognition_settings=None,
        kb_recognition_provider=None,
        camera_storage_root: Path | None = None,
        camera_ai_provider=None,
    ):
        self.repository = repository
        self.private_storage_root = Path(private_storage_root).resolve()
        self.private_storage_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        metadata = self.private_storage_root.stat()
        # 已受保护的原件可只读挂载给资料任务；不重复修改文件系统权限。
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            self.private_storage_root.chmod(0o700)
        # 摄像头照片目录由收图服务写，这里只读；没配时看照片回 503
        self.camera_storage_root = camera_storage_root
        self.local_test_mode = local_test_mode
        self.local_profiles = local_profiles or LOCAL_PROFILES
        self.iam_authenticator = iam_authenticator
        self.admin_session_cookie_names = frozenset(
            admin_session_cookie_names
            if admin_session_cookie_names is not None
            else ("__Host-huai_admin_session", "huahai_admin_session", "admin_session")
        )
        self.iot_reader = iot_reader
        self.wechat_code_exchange = wechat_code_exchange
        self.counting_provider = counting_provider
        self.weather_provider = weather_provider
        self.weather_coordinate_proof = weather_coordinate_proof
        self.pond_map_provider = pond_map_provider
        self.collection_configuration_factory = collection_configuration_factory
        self.quality_report_provider = quality_report_provider
        self.lab_document_provider = lab_document_provider
        # 锦鲤每日摘要的模型客户端（只在 koi-routine 任务里装配；没有时出规则文字）
        self.koi_summary_provider = koi_summary_provider
        # AI 拍照识别：配置为 None 即开关没开（接口 503，记录仍可看）；provider 只在识别后台进程里装配
        self.kb_recognition_settings = kb_recognition_settings
        self.kb_recognition_provider = kb_recognition_provider
        # 果园摄像头 AI 看照片的模型客户端（只在 camera-ai 任务里装配；None 即开关没开，任务空转）
        self.camera_ai_provider = camera_ai_provider
        # AI 会员预查：默认不接收费服务（放行）；后台装配时换成带客户端的 AiGate
        self.ai_gate = AiGate(None)
        # AI 分析报告的模型客户端（只在 ai-reports 任务里装配；没有时 AI 小结记“未开启”）
        self.ai_report_provider = ai_report_provider
        self.lab_dispatch_authority = lab_dispatch_authority
        self.lab_dispatch_receipts = lab_dispatch_receipts
        self.lab_dispatch_status = lab_dispatch_status
        if alert_notification_provider is None and load_alert_provider_from_environment:
            from .alert_notifications import build_from_environment

            alert_notification_provider = build_from_environment()
        self.alert_notification_provider = alert_notification_provider
        if phone_binding is None:
            from . import phone_binding as pb

            # 本机演练不发真实短信；正式环境复用后台已开通的短信配置。
            phone_binding = pb.PhoneBinding(pb.LocalTestSender(), b"local-test-only-" * 4) if local_test_mode else pb.from_environment()
        self.phone_binding = phone_binding
        if alert_channels is None:
            from . import alert_channels as channels

            # 本机演练用假通道（不连外网）；正式环境只启用已配置的通道。
            # 服务号/短信读自己的私密文件（HUAI_FARM_ALERT_OA_FILE / _SMS_FILE），
            # 不受 load_alert_provider_from_environment 影响（生产工厂把它设为 False：小程序已另建）。
            alert_channels = (
                channels.local_test_channels()
                if local_test_mode
                else channels.build_channels(self, environment=load_alert_channels_from_environment)
            )
        self.alert_channels = alert_channels
        if oa_binding is None:
            from .oa_binding import OaBinding

            # 服务号绑定默认关闭：WECHAT_OA_ENABLED + WECHAT_OA_APP_ID/SECRET 齐了才开；本机演练不读环境。
            oa_binding = OaBinding.disabled() if local_test_mode else OaBinding.from_environment()
        # 只认一个服务号：与预警发送用的服务号 AppID 不一致时绑定按未开通处理
        delivery = (alert_channels or {}).get("WECHAT_OA") if isinstance(alert_channels, dict) else None
        self.oa_binding = oa_binding.reconcile(getattr(delivery, "appid", None))
        # 预警列表游标的签名密钥（生产由 runtime 从已配置的密钥派生）；没给时用本进程随机密钥（测试 / 本机）
        self.alert_cursor_key = alert_cursor_key

    def context(self, request, organization_id=None, write=False):
        auth = request.headers.get("authorization", "")
        has_cookie = any(request.cookies.get(name) for name in self.admin_session_cookie_names)
        if auth:
            if has_cookie:
                fail("AUTH_REQUIRED", "不可混用后台与农户身份", 401)
            if not auth.startswith("Bearer "):
                fail("AUTH_REQUIRED", "认证格式不正确", 401)
            actor = self.repository.authenticate(auth[7:])
            actor["iam_stations"] = None
        elif self.iam_authenticator:
            # 仅服务端明确上下文；私有下载路径的公司来自已验证签名声明。
            request.state.farm_organization_id = str(organization_id) if organization_id else None
            principal = self.iam_authenticator(request, write)
            if not principal:
                fail("AUTH_REQUIRED", "请重新登录", 401)
            orgs = principal.get("organization_ids")
            if organization_id and orgs is not None and str(organization_id) not in orgs:
                fail("SCOPE_FORBIDDEN", "不在后台公司授权范围", 403)
            linked = self.repository.linked_actor(principal["admin_user_id"])
            if not linked and principal.get("insurer_display") is True:
                # 保险公司的大屏幕账号：没有业务人员，也绝不给它建（不调 ensure_admin_actor）。
                # 只认身份级的 /insurer/… 请求；保险身份和能看的塘由库按 farm.admin_id 认（077 farm.insurer_display_view）。
                if organization_id or not request.url.path.startswith("/api/iot/farm/v1/insurer/"):
                    fail("INSURER_SCREEN_ONLY", "这个账号只能查看保险公司授权的养殖数据", 403)
                return {
                    "platform_super_admin": False,
                    "trusted_company_permission_owner": False,
                    "platform_permission_admin": False,
                    "owner_permission_admin": False,
                    "iam_organizations": None,
                    "user_id": None,
                    "organization_id": None,
                    "scope_kind": "IDENTITY",
                    "iam_stations": None,
                    "admin_user_id": principal["admin_user_id"],
                    "admin_session_id": principal.get("admin_session_id"),
                    "insurer_display": True,
                    "insurer_display_name": principal.get("insurer_display_name"),
                }
            if not linked:
                if request.url.path.endswith("/members/configuration-preview"):
                    fail("IDENTITY_CONTEXT_REQUIRED", "请先进入公司初始化业务身份，再预览成员配置", 409)
                linked = self.repository.ensure_admin_actor(principal["admin_user_id"], organization_id)
            tail = request.url.path.split("/organizations/", 1)[-1].split("/", 1)
            permission_admin_path = (
                len(tail) > 1
                and tail[1].split("/")[0]
                in {
                    "members",
                    "permissions",
                    "permission-resources",
                    "reviewers",
                    "join-requests",
                    "directory-settings",
                    "bootstrap",
                }
            ) or _lab_settings_bridge(tail) or request.url.path.endswith(
                "/auth/company-context"
            )
            trusted_platform = principal.get("platform_super_admin") is True
            actor = {
                "platform_super_admin": trusted_platform,
                "trusted_company_permission_owner": bool(
                    organization_id and principal.get("company_permission_owner") is True
                ),
                "platform_permission_admin": trusted_platform and permission_admin_path,
                "owner_permission_admin": permission_admin_path,
                "iam_organizations": orgs,
                "user_id": linked["user_id"],
                "organization_id": organization_id,
                "scope_kind": "COMPANY" if organization_id else "IDENTITY",
                "iam_stations": principal.get("station_ids"),
                "admin_user_id": principal["admin_user_id"],
                "admin_session_id": principal.get("admin_session_id"),
            }
        else:
            fail("AUTH_REQUIRED", "请先登录", 401)
        if organization_id and (
            actor["scope_kind"] != "COMPANY" or str(actor["organization_id"]) != str(organization_id)
        ):
            fail("SCOPE_FORBIDDEN", "URL公司与当前公司上下文不一致", 403)
        if organization_id:
            from .permissions import route_permission

            permission = route_permission(request.url.path, request.method)

            def authorize(tx):
                tx.membership()
                if permission:
                    tx.require(permission)
                return True

            self.run(actor, organization_id, authorize)
            if write:
                actor["_member_write"] = True
        return actor

    def run(self, actor, org, operation, insurer_view=None, read_only=False):
        requested = operation

        def operation(tx):
            tx.lab_dispatch_authority = bool(
                self.lab_dispatch_authority and not actor.get("_independent_runtime_task")
            )
            tx.lab_dispatch_receipts = self.lab_dispatch_receipts
            tx.lab_dispatch_status = self.lab_dispatch_status
            tx.member_admin_session_id = actor.get("admin_session_id")
            if org and actor.get("_member_write"):
                tx.one(
                    "SELECT 1 FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s FOR SHARE",
                    (org, tx.actor),
                )
                tx.membership()
            return requested(tx)

        if actor.get("_independent_runtime_task") is True:
            original = operation

            def operation(tx):
                user = tx.one(
                    "SELECT status,linked_admin_user_id FROM farm.business_users WHERE user_id=%s",
                    (tx.actor,),
                )
                if not user or user["status"] != "ACTIVE" or user["linked_admin_user_id"] is not None:
                    fail(
                        "SCOPE_FORBIDDEN", "定时任务需有效的独立业务身份，不可脱离后台认证使用关联账号", 403,
                    )
                tx.membership()
                return original(tx)

        return self.repository.run(
            actor["user_id"],
            org,
            operation,
            iam_stations=actor.get("iam_stations"),
            platform_permission_admin=actor.get("platform_permission_admin", False),
            platform_super_admin=actor.get("platform_super_admin", False),
            trusted_company_permission_owner=actor.get("trusted_company_permission_owner", False),
            owner_permission_admin=actor.get("owner_permission_admin", False),
            admin_id=actor.get("admin_user_id"),
            **({"screen_account": True} if actor.get("screen_account") else {}),
            **({"screen_surface": True} if actor.get("screen_surface") else {}),
            # 保险查看替身（insurer_access.view）：有值才传，测试里很多假仓库的 run 签名很窄
            **({"insurer_view": insurer_view} if insurer_view is not None else {}),
            # 只读事务（保险身份查找等）：同上，有值才传
            **({"read_only": True} if read_only else {}),
        )

    def local_session(self, request, profile):
        if not self.local_test_mode or request.client.host not in {
            "127.0.0.1",
            "::1",
            "localhost",
            "testclient",
        }:
            fail("AUTH_REQUIRED", "本地测试登录未启用", 401)
        if profile not in self.local_profiles:
            fail("VALIDATION_FAILED", "未知测试身份", 422)
        return self.repository.session(self.local_profiles[profile])

    def bootstrap(self, tx):
        from .permissions import PERMISSION_CATALOG

        member = tx.membership()
        permissions = tx.permissions()
        from .quality_reports import has_base_read
        from .quality_reports import permissions as quality_permissions
        if has_base_read(tx):
            permissions = permissions | {"reports.read", "lab.read"}
        # 首次放养要选物种：只有放养权、没有物种查看权的成员也给物种目录（只读名单），
        # 否则后台“首次放养”没有可选物种（写入路径本身不要求 species.read）。补苗的物种取自原批次，不需要。
        directory_permissions = set(permissions)
        if "production.stock" in permissions:
            directory_permissions.add("species.read")
        directories = {
            kind: self.catalog(tx, kind)
            if {
                "stations": "structure.station.read",
                "groups": "structure.group.read",
                "units": "structure.unit.read",
                "species": "species.read",
                "warehouses": "inventory.read",
                "feed_products": "inventory.read",
                "feed_lots": "inventory.read",
            }[kind]
            in directory_permissions
            else []
            for kind in [
                "stations",
                "groups",
                "units",
                "species",
                "warehouses",
                "feed_products",
                "feed_lots",
            ]
        }
        visible_stations = {row["station_id"] for key in ["stations", "units"] for row in directories[key]}
        organization = tx.one(
            "SELECT organization_id,name,business_type FROM iot.organizations WHERE organization_id=%s",
            (tx.org,),
        )
        from .permission_items import KOI_ONLY_FARM_CODES

        catalog = PERMISSION_CATALOG
        if organization["business_type"] != "KOI":
            # 非锦鲤公司：目录里不列锦鲤专用码（成员权限已在 member_permissions 里按公司类型去掉）
            catalog = [p for p in PERMISSION_CATALOG if p["code"] not in KOI_ONLY_FARM_CODES]
        return {
            "organization": organization,
            "member": {
                "user_id": tx.actor,
                "role_code": member["role_code"],
                "scope_mode": member["scope_mode"],
                "is_reviewer": member["is_reviewer"],
                "is_company_permission_owner": tx.is_company_permission_owner(),
                "permissions": sorted(permissions),
            },
            **directories,
            "templates": self.catalog(tx, "templates") if "templates.read" in permissions else [],
            "permission_catalog": catalog,
            "quality_report_permissions": quality_permissions(tx),
            "capabilities": {
                "iot_read": self.iot_reader is not None,
                "photo_upload": True,
                "counting": self.counting_provider is not None,
                "document_jobs": True,
                "pond_maps": True,
                "collection": True,
            },
            "business_timezones": {
                str(r["station_id"]): r["business_timezone"]
                for r in tx.all(
                    """SELECT station_id,business_timezone FROM farm.site_settings WHERE organization_id=%s AND
station_id=ANY(%s::uuid[])""",
                    (tx.org, list(visible_stations)),
                )
            },
        }

    def catalog(self, tx, kind, paginated=False):
        tables = {
            "stations": ("iot.stations", "station"),
            "groups": ("farm.management_groups", "group"),
            "units": ("farm.production_units", "unit"),
            "warehouses": ("farm.warehouses", "warehouse"),
            "species": ("farm.species", None),
            "feed_products": ("farm.feed_products", None),
            "feed_lots": ("farm.feed_lots", None),
            "templates": ("farm.form_templates", None),
        }
        table, scope_kind = tables[kind]
        clause, params = tx.scope_sql(scope_kind, "r") if scope_kind else ("TRUE", [])
        nullable = kind in {"species", "templates"}
        query = (
            f"SELECT r.* FROM {table} r WHERE (r.organization_id=%s"
            + (" OR r.organization_id IS NULL" if nullable else "")
            + f") AND ({clause}) ORDER BY 1"
        )
        if paginated:
            if kind == "templates":
                return tx.page(query, [tx.org, *params], id_key="template_id")
            rows = tx.page(query, [tx.org, *params])
            if kind == "units":
                from .unit_profiles import with_code_aliases

                return with_code_aliases(tx, rows)
            return rows
        rows = tx.all(query + " LIMIT 10001", [tx.org, *params])
        if len(rows) > 10000:
            fail("DIRECTORY_TOO_LARGE", "授权目录超过快照上限，请使用分页目录缩小范围", 422)
        return rows

    @staticmethod
    def _group_values(tx, station_id, name, code=None):
        """新组的写入内容；手工建组和自动建的“默认分组”共用。"""
        return {
            "organization_id": tx.org,
            "station_id": station_id,
            "name": name,
            "code": code,
            "created_by": tx.actor,
        }

    def _group_for_new_unit(self, tx, station_id):
        """没选组时定这口塘（地块）归哪个组。
        两人同时建也只生成一个“默认分组”：靠 repository.run 的 SERIALIZABLE 事务和冲突重试保证。
        按基地加锁只是让后来的人先等着，减少重试。"""
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('farm-default-group:'||%s,0))", (str(station_id),)
        )
        rows = tx.all(
            "SELECT group_id FROM farm.management_groups WHERE organization_id=%s AND station_id=%s "
            "AND status='ACTIVE' LIMIT 2",
            (tx.org, station_id),
        )
        if len(rows) > 1:
            fail("GROUP_REQUIRED", "这个基地有几个分组，请选一个", 422)
        group = rows[0] if rows else tx.insert(
            "management_groups", self._group_values(tx, station_id, "默认分组")
        )
        return group["group_id"]

    def create_catalog(self, tx, kind, body):
        if kind == "units":
            from .pond_map_service import write_member

            write_member(tx)
        tx.require(
            {
                "groups": "structure.group.create",
                "units": "structure.unit.create",
                "warehouses": "inventory.purchase",
                "species": "species.create",
                "feed_products": "inventory.purchase",
                "feed_lots": "inventory.purchase",
                "templates": "templates.create",
            }[kind]
        )
        values = body.model_dump(exclude={"client_command_id"})
        values["organization_id"] = tx.org
        if kind == "groups":
            tx.resource("station", body.station_id)
            values = self._group_values(tx, body.station_id, body.name, body.code)
        elif kind == "units":
            for field in ("crop_code", "soil_texture", "field_capacity_pct"):
                values.pop(field)  # 存在地块档案里，不是单元的列
            if body.group_id:
                # 只管一个组或一口塘的人看不到基地，这里只按组核对
                group = tx.resource("group", body.group_id)
                if body.station_id and group["station_id"] != body.station_id:
                    fail("VALIDATION_FAILED", "分组不属于这个基地", 422)
                values["station_id"] = group["station_id"]
            else:
                tx.resource("station", body.station_id)
            values["created_by"] = tx.actor
        elif kind == "warehouses" and body.station_id:
            tx.resource("station", body.station_id)
        elif kind == "warehouses":
            from .effective_permissions import require_company_wide

            require_company_wide(tx)  # 公司级仓库（不属于任何基地）只能由全公司范围的人建
        elif kind == "feed_lots":
            if not tx.one(
                "SELECT 1 FROM farm.feed_products WHERE organization_id=%s AND product_id=%s",
                (tx.org, body.product_id),
            ):
                fail()
        elif kind == "templates" and body.species_id:
            if not tx.one(
                """SELECT 1 FROM farm.species WHERE species_id=%s AND (organization_id=%s OR organization_id IS
 NULL)""",
                (body.species_id, tx.org),
            ):
                fail()
        table = {
            "groups": "management_groups",
            "units": "production_units",
            "warehouses": "warehouses",
            "species": "species",
            "feed_products": "feed_products",
            "feed_lots": "feed_lots",
            "templates": "form_templates",
        }[kind]

        def apply():
            if kind == "units" and body.unit_type == "POND" and body.code is not None:
                from .pond_map_service import recognition_code

                values["code"] = recognition_code(body.code)
                if not values["code"]:
                    fail("VALIDATION_FAILED", "请填写有效塘号，#仅表示号", 422)
            if kind != "units":
                return tx.insert(table, values)
            if not body.group_id:
                values["group_id"] = self._group_for_new_unit(tx, body.station_id)
            unit = tx.insert(table, values)
            if body.crop_code is None:
                return unit
            from .field_profiles import apply_profile

            profile = apply_profile(
                tx,
                unit["unit_id"],
                expected_version=0,
                crop_code=body.crop_code,
                soil_texture=body.soil_texture,
                field_capacity_pct=body.field_capacity_pct,
            )
            return {**unit, "field_profile": profile}

        return tx.command(f"create:{kind}", body, apply)

    def workspace(self, tx, unit_id):
        unit = tx.resource("unit", unit_id)
        cycles = tx.all(
            "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s ORDER BY opened_at DESC",
            (tx.org, unit_id),
        )
        current = next((c for c in cycles if c["state"] == "OPEN"), None)
        cycle = current or (cycles[0] if cycles else None)
        batches = (
            tx.all(
                """SELECT DISTINCT p.*,b.batch_code,b.species,b.status,ARRAY(SELECT DISTINCT ll.basis FROM
farm.cycle_batch_links ll WHERE ll.cycle_id=l.cycle_id AND ll.batch_id=l.batch_id AND
ll.valid_until IS NULL) AS context_bases FROM farm.cycle_batch_links l
            JOIN farm.batch_profiles p USING(batch_id) JOIN iot.production_batches b
USING(batch_id)
            JOIN farm.record_revisions r ON r.revision_id=l.introduced_by_revision_id
            JOIN farm.business_records x ON x.current_revision_id=r.revision_id
            WHERE l.organization_id=%s AND l.cycle_id=%s AND l.valid_until IS NULL AND
r.operation<>'VOID' """,
                (tx.org, cycle["cycle_id"]),
            )
            if cycle
            else []
        )
        return {
            "unit": unit,
            "cycles": cycles,
            "current_cycle": current,
            "source_batches": batches,
            **(
                formulas.load_sources(tx, cycle["cycle_id"], unit["station_id"], datetime.now(UTC))
                if cycle
                else {"source_intakes": [], "source_context": {"state": "EMPTY"}}
            ),
            "quantity": {
                **(tx.balance(cycle["cycle_id"]) if cycle else {"count": None, "weight_kg": None}),
                "source_precision": "UNIT_CYCLE_ONLY",
            },
            "daily_totals": self.daily(tx, unit_id),
            "discrepancies": tx.all(
                """SELECT * FROM farm.record_discrepancies WHERE organization_id=%s AND status='OPEN' AND
(resource_id=%s OR resource_id=ANY(%s::uuid[]))""",
                (tx.org, unit_id, [c["cycle_id"] for c in cycles]),
            ),
            "iot": {"state": "AVAILABLE" if self.iot_reader else "UNAVAILABLE"},
        }

    def daily(self, tx, unit_id):
        tx.resource("unit", unit_id)
        return tx.all(
            """SELECT r.business_date,e.event_type,l.direction,count(DISTINCT r.revision_id) AS
event_count,
            CASE WHEN count(l.count_value)=count(*) THEN sum(l.count_value) END AS count,
            CASE WHEN count(l.weight_kg)=count(*) THEN sum(l.weight_kg) END AS weight_kg,
            sum(l.count_value) AS known_count,sum(l.weight_kg) AS known_weight_kg,
            count(l.count_value)=count(*) AS count_is_complete,
            count(l.weight_kg)=count(*) AS weight_is_complete,
            CASE WHEN e.event_type='FEED' THEN (SELECT sum(u.quantity_kg) FROM
(SELECT revision_id,quantity_kg FROM farm.material_uses
 UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) u JOIN farm.record_revisions ur USING(revision_id)
             JOIN farm.business_records ub ON ub.current_revision_id=ur.revision_id
             JOIN farm.production_events ue ON ue.revision_id=ur.revision_id
             JOIN farm.unit_cycles uc ON uc.cycle_id=ue.primary_cycle_id
             WHERE uc.unit_id=%s AND ur.business_date=r.business_date AND
ur.operation<>'VOID') END AS feed_kg
            FROM farm.production_record_locations l
            JOIN farm.production_events e ON e.revision_id=l.revision_id JOIN
farm.record_revisions r ON r.revision_id=e.revision_id
            JOIN farm.business_records b ON b.current_revision_id=r.revision_id
            WHERE l.organization_id=%s AND l.unit_id=%s AND r.operation<>'VOID'
            GROUP BY r.business_date,e.event_type,l.direction ORDER BY r.business_date
DESC,e.event_type""",
            (unit_id, tx.org, unit_id),
        )

    def record_detail(self, tx, record_id, revision_id=None):
        historical = revision_id is not None
        if historical:
            record, revision = tx.record_revision(record_id, revision_id)
        else:
            record = tx.record(record_id)
            revision = tx.one(
                "SELECT * FROM farm.record_revisions WHERE revision_id=%s", (record["current_revision_id"],)
            )
        author = tx.one(
            "SELECT display_name FROM farm.business_users WHERE user_id=%s", (record["original_author_id"],)
        )
        submitter = tx.one(
            "SELECT display_name FROM farm.business_users WHERE user_id=%s", (revision["submitted_by"],)
        )
        record["original_author_name"] = author["display_name"] if author else None
        revision["submitted_by_name"] = submitter["display_name"] if submitter else None
        reviews = tx.all(
            """SELECT * FROM farm.record_reviews WHERE organization_id=%s AND revision_id=%s ORDER BY
reviewed_at DESC""",
            (tx.org, revision["revision_id"]),
        )
        # 别人的记录：在自己范围内有更正 / 撤销权限即可（不再要求指定复核负责人）
        from .permissions import business_permission

        permissions = tx.permissions()
        can_write_kind = business_permission(record["record_kind"]) in permissions
        allowed = [
            action
            for action in ["CORRECT", "VOID"]
            if can_write_kind
            and record["operation"] != "VOID"
            and "records." + action.lower() in permissions
        ]
        if (
            revision["review_requirement"] == "REQUIRED"
            and can_write_kind
            and "records.review" in permissions
        ):
            allowed.append("REVIEW")
        if record["record_kind"] in {"SPECIES_ALERT_STANDARDS", "POND_SPECIES_ALERTS", "COMPANY_ALERT_RULE", "ALERT_BASELINE", "ALERT_WEATHER_SOURCE"}:
            allowed = [action for action in allowed if action == "REVIEW"]
        detail = {
            "record": record,
            "current_revision": revision,
            "revision": revision["revision_no"] if historical else record["current_version"],
            "review_status": reviews[0]["decision"]
            if reviews
            else "PENDING"
            if revision["review_requirement"] == "REQUIRED"
            else revision["review_requirement"],
            "reviews": reviews,
            "allowed_actions": [] if historical else allowed,
            "production_lines": tx.all(
                """SELECT l.*,u.name AS unit_name,g.name AS frozen_group_name FROM farm.production_record_locations l
                LEFT JOIN farm.production_units u ON u.unit_id=l.unit_id AND u.organization_id=l.organization_id
                LEFT JOIN farm.management_groups g ON g.group_id=l.frozen_group_id AND g.organization_id=l.organization_id
                WHERE l.revision_id=%s""", (revision["revision_id"],)
            ),
            "inventory_lines": tx.all(
                """SELECT l.*,g.name AS frozen_group_name FROM farm.inventory_line_versions l
                LEFT JOIN farm.management_groups g ON g.group_id=l.frozen_group_id AND g.organization_id=l.organization_id
                WHERE l.revision_id=%s""", (revision["revision_id"],)
            ),
            "discrepancies": tx.all(
                "SELECT * FROM farm.record_discrepancies WHERE organization_id=%s AND record_id=%s"
                + (" AND revision_id=%s" if historical else ""),
                (tx.org, record_id, revision["revision_id"]) if historical else (tx.org, record_id),
            ),
            "media": tx.all(
                "SELECT asset_id,purpose,position FROM farm.record_media_links WHERE revision_id=%s",
                (revision["revision_id"],),
            ),
        }
        detail.update(formulas.read_snapshot(tx, revision["revision_id"]))
        if historical:
            detail["is_historical"] = True
        detail["payload"] = self.original_payload(
            tx, {**record, "current_revision_id": revision["revision_id"]}
        ) if revision["operation"] != "VOID" else None
        if record["record_kind"] == "ALLOCATION":
            allocation = tx.one(
                """SELECT a.*,u.name AS unit_name,u.station_id,g.name AS from_group_name,
                l.lot_number,p.name AS feed_name,p.brand
                FROM farm.material_allocations a
                JOIN farm.production_units u ON u.unit_id=a.to_unit_id AND u.organization_id=a.organization_id
                JOIN farm.management_groups g ON g.group_id=a.from_group_id
                  AND g.organization_id=a.organization_id
                JOIN farm.feed_lots l ON l.lot_id=a.lot_id AND l.organization_id=a.organization_id
                JOIN farm.feed_products p ON p.product_id=l.product_id AND p.organization_id=l.organization_id
                WHERE a.organization_id=%s AND a.revision_id=%s""",
                (tx.org, revision["revision_id"]),
            )
            if allocation:
                detail["allocation"] = {
                    **{
                        key: allocation[key]
                        for key in [
                            "allocation_id", "revision_id", "source_issue_line_id", "source_binding_revision_id",
                            "from_group_id", "from_group_name", "unit_name", "station_id", "lot_id",
                            "lot_number", "feed_name", "brand",
                        ]
                    },
                    "unit_id": allocation["to_unit_id"],
                    "quantity_kg": str(allocation["quantity_kg"]),
                    "note": allocation.get("note"),
                }
        return detail

    def original_payload(self, tx, record):
        rid = record["current_revision_id"]
        event = tx.one("SELECT * FROM farm.production_events WHERE revision_id=%s", (rid,))
        revision = tx.one("SELECT * FROM farm.record_revisions WHERE revision_id=%s", (rid,))
        base = {
            "client_command_id": str(uuid4()),
            "record_id": record["record_id"],
            "occurred_at": revision["occurred_at"],
        }
        if event:
            lines = tx.all(
                "SELECT * FROM farm.production_record_locations WHERE revision_id=%s ORDER BY direction,line_id",
                (rid,),
            )
            result = {
                **base,
                "event_type": event["event_type"],
                "cycle_id": event["primary_cycle_id"],
                **({"unit_id": event["observation_unit_id"]} if event.get("observation_unit_id") else {}),
                "note": event["note"],
                "extra_values": event["extra_values"],
            }
            reference = formulas.read_snapshot(tx, rid)
            result["calculation_corrections"] = [
                {
                    "field_key": row["field_key"],
                    "intake_id": None
                    if row.get("source")
                    and str(row["source"].get("source_record_id")) == str(record["record_id"])
                    else row.get("intake_id"),
                    "corrected_value": row["corrected_value"],
                    "reason": row["correction_reason"],
                }
                for row in reference["calculation_snapshots"]
                if row.get("corrected_value") is not None
            ]
            if event.get("template_id"):
                result["template_ref"] = {
                    "template_id": event["template_id"],
                    "version": event["template_version"],
                }
            result["alert_standard_id"] = event.get("alert_standard_id")
            if event["event_type"] == "TRANSFER":

                def shape(line):
                    return {
                        "cycle_id": line["cycle_id"],
                        "count": str(line["count_value"]) if line["count_value"] is not None else None,
                        "weight_kg": str(line["weight_kg"]) if line["weight_kg"] is not None else None,
                        "measurement_basis": line["measurement_basis"],
                    }

                result["source"] = shape(next(line for line in lines if line["direction"] == "OUT"))
                result["destinations"] = [shape(line) for line in lines if line["direction"] == "IN"]
            elif lines:
                result.update(
                    count=str(lines[0]["count_value"]) if lines[0]["count_value"] is not None else None,
                    weight_kg=str(lines[0]["weight_kg"]) if lines[0]["weight_kg"] is not None else None,
                    measurement_basis=lines[0]["measurement_basis"],
                )
            if event["event_type"] in {"STOCK", "SUPPLEMENT"}:
                intake = tx.one(
                    "SELECT * FROM farm.batch_intakes WHERE source_line_id=ANY(%s::uuid[])",
                    ([line["line_id"] for line in lines],),
                )
                if intake:
                    result.update(
                        batch_id=intake["batch_id"],
                        species_id=intake["species_id"],
                        supplier_name=intake["supplier_name"],
                        source_reference=intake["source_reference"],
                    )
            if event["event_type"] == "FEED":
                result["feeds"] = [
                    {
                        key: u[key]
                        for key in [
                            "issue_line_id",
                            "source_binding_revision_id",
                            "allocation_id",
                            "allocation_revision_id",
                            "lot_id",
                            "quantity_kg",
                        ]
                    }
                    for u in tx.all(
                        "SELECT * FROM farm.material_uses WHERE revision_id=%s ORDER BY use_line_no", (rid,)
                    )
                ]
                for feed in result["feeds"]:
                    feed["quantity_kg"] = str(feed["quantity_kg"])
                items = tx.all("SELECT * FROM farm.feed_record_lines WHERE revision_id=%s ORDER BY line_no", (rid,))
                if items:
                    result["feed_items"] = [
                        {"product_id": i["product_id"], "feed_name": i["feed_name"], "quantity_kg": str(i["quantity_kg"])}
                        for i in items
                    ]
            # 更正时原样带回期初/规格，避免更正把它们丢掉。
            if event.get("opening_balance"):
                result["opening_balance"] = True
            if event.get("fish_per_jin") is not None:
                result["fish_per_jin"] = str(event["fish_per_jin"])
            result["attachments"] = [
                a["asset_id"]
                for a in tx.all("SELECT asset_id FROM farm.record_media_links WHERE revision_id=%s", (rid,))
            ]
            return result
        doc = tx.one("SELECT * FROM farm.inventory_documents WHERE revision_id=%s", (rid,))
        if doc:
            lines = []
            for row in tx.all(
                "SELECT * FROM farm.inventory_line_versions WHERE revision_id=%s ORDER BY line_id", (rid,)
            ):
                line = {k: v for k, v in row.items() if k in m.InventoryLine.model_fields}
                line["quantity_kg"] = str(line["quantity_kg"])
                lines.append(line)
            return {**base, "document_type": doc["document_type"], "note": doc["note"], "lines": lines}
        if record["record_kind"] == "ALLOCATION":
            row = tx.one(
                "SELECT * FROM farm.material_allocations WHERE organization_id=%s AND revision_id=%s",
                (tx.org, rid),
            )
            if row:
                return {
                    "client_command_id": base["client_command_id"],
                    "occurred_at": base["occurred_at"],
                    "note": row.get("note"),
                    "issue_line_id": row["source_issue_line_id"],
                    "source_binding_revision_id": row["source_binding_revision_id"],
                    "allocations": [{"unit_id": row["to_unit_id"], "quantity_kg": str(row["quantity_kg"])}],
                }
        return None

    def correction(self, tx, record_id, body: m.Correction):
        def apply():
            # 饲料核销走“饲料核销”权限（仓管员），只补来源不改内容；其他更正照旧要“更正记录”。
            reconcile = production.is_feed_reconcile(tx, record_id, body)
            tx.require("inventory.reconcile" if reconcile else "records.correct")
            old = tx.record(record_id, True, False if reconcile else "correct")
            if old["record_kind"] in {"SPECIES_ALERT_STANDARDS", "POND_SPECIES_ALERTS", "COMPANY_ALERT_RULE", "ALERT_BASELINE", "ALERT_WEATHER_SOURCE"}:
                fail("VALIDATION_FAILED", "请在鱼种标准或塘内保护设置页更正，原版本会保留", 422)
            if old["current_version"] != body.expected_version:
                fail("VERSION_CONFLICT", "记录已有新版本", 409)
            if old["operation"] == "VOID":
                fail("VERSION_CONFLICT", "已撤销记录不可直接覆盖", 409)
            if body.mode == "ATTACHMENTS_ONLY":
                return production.append_attachments(tx, old, body.append_asset_ids, body.reason)
            if body.production and not body.inventory and not body.allocation:
                return production.post(tx, body.production, old=old, reason=body.reason, reconcile=reconcile)
            if body.inventory and not body.production and not body.allocation:
                return warehouse.post(tx, body.inventory, old=old, reason=body.reason)
            if body.allocation and not body.production and not body.inventory:
                return warehouse.allocate(tx, body.allocation, old=old, reason=body.reason)
            fail("VALIDATION_FAILED", "必须提供一种完整新业务内容", 422)

        return tx.command(f"correct:{record_id}", body, apply)

    def void(self, tx, record_id, body: m.Void):
        def apply():
            old = tx.record(record_id, True, "void")
            if old["record_kind"] in {"SPECIES_ALERT_STANDARDS", "POND_SPECIES_ALERTS", "COMPANY_ALERT_RULE", "ALERT_BASELINE", "ALERT_WEATHER_SOURCE"}:
                fail("VALIDATION_FAILED", "请在鱼种设置页停用保护项或更正标准，不永久删除配置历史", 422)
            tx.require("photos.void" if old["record_kind"] == "PHOTO" else "records.void")
            if old["current_version"] != body.expected_version or old["operation"] == "VOID":
                fail("VERSION_CONFLICT", "记录版本已变化", 409)
            if old["record_kind"] in {"STOCK", "TRANSFER"}:
                tx.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-production:{tx.org}",),
                )
            production.reverse(tx, old, old["occurred_at"])
            _, revision = tx.new_revision(
                old["record_kind"],
                old["occurred_at"],
                body.model_dump(mode="json"),
                record_id=record_id,
                old=old,
                operation="VOID",
                reason=body.reason,
            )
            production.apply_reversals(tx, revision)
            warehouse.reverse(tx, old, revision)
            warehouse.balance_checks(tx, revision)
            if old["record_kind"] == "PHOTO":
                from .media import void_photo

                void_photo(tx, old, revision)
            response = tx.finish(record_id, revision)
            production.void_initial_stock(tx, old, revision)
            lifecycle_cycles = set()
            if old["record_kind"] == "TRANSFER":
                from . import cycle_lifecycle

                lifecycle_cycles = cycle_lifecycle.reconcile_removed_opening_cycles(tx, record_id, revision)
            issue_lines = (
                {
                    r["line_id"]
                    for r in tx.all(
                        "SELECT line_id FROM farm.inventory_line_keys WHERE record_id=%s", (record_id,)
                    )
                }
                if old["record_kind"] == "ISSUE"
                else set()
            )
            if old["record_kind"] == "ALLOCATION":
                issue_lines.update(
                    r["source_issue_line_id"]
                    for r in tx.all(
                        "SELECT source_issue_line_id FROM farm.material_allocations WHERE allocation_id=%s",
                        (record_id,),
                    )
                )
            for issue_line_id in issue_lines:
                warehouse.destination_checks(tx, revision, issue_line_id)
            for row in tx.all(
                "SELECT DISTINCT cycle_id FROM farm.production_event_lines WHERE revision_id=%s",
                (old["current_revision_id"],),
            ):
                balance = tx.balance(row["cycle_id"])
                for value in (balance["count"], balance["weight_kg"]):
                    if value is not None and value < 0:
                        tx.discrepancy(
                            revision, "CYCLE", row["cycle_id"], "REVERSED_SOURCE_BALANCE_NEGATIVE", 0, value
                        )
            batch_ids = {
                r["batch_id"]
                for r in tx.all(
                    """SELECT DISTINCT l.batch_id FROM farm.cycle_batch_links l JOIN farm.production_event_lines p
USING(cycle_id) WHERE p.revision_id=%s""",
                    (old["current_revision_id"],),
                )
            }
            if old["record_kind"] in {"STOCK", "SUPPLEMENT", "TRANSFER"}:
                production.rebuild_lineage(tx, revision)
            if old["record_kind"] in {"STOCK", "SUPPLEMENT", "TRANSFER", "CLOSE_CYCLE"}:
                from . import species_alerts

                species_alerts.sync_after_production(tx, revision)
            if old["record_kind"] in {"CLOSE_CYCLE", "STOCK", "SUPPLEMENT", "TRANSFER"}:
                production.recompute(tx, revision, batch_ids, "CLOSE_BASIS_REVOKED")
            affected_cycles = lifecycle_cycles | {
                row["cycle_id"] for row in tx.all(
                    "SELECT DISTINCT cycle_id FROM farm.production_event_lines WHERE revision_id=%s",
                    (old["current_revision_id"],),
                )
            }
            dates_changed = production.reconcile_cycle_dates(tx, revision, affected_cycles)
            if dates_changed or old["record_kind"] in {"CLOSE_CYCLE", "STOCK", "SUPPLEMENT", "TRANSFER"}:
                from .media import retry_auto_archive

                retry_auto_archive(tx, affected_cycles if old["record_kind"] == "TRANSFER" else ())
            if old["record_kind"] == "TRANSFER":
                cycle_lifecycle.flush(tx, revision)
            response["discrepancies"] = tx.all(
                "SELECT * FROM farm.record_discrepancies WHERE revision_id=%s", (revision["revision_id"],)
            )
            return response

        return tx.command(f"void:{record_id}", body, apply)

    def review(self, tx, record_id, body):
        def apply():
            tx.require("records.review")
            record = tx.record(record_id, True)
            from .permissions import business_permission

            tx.require(business_permission(record["record_kind"]))
            if record["current_version"] != body.revision:
                fail("VERSION_CONFLICT", "复核版本已不是当前版本", 409)
            review = tx.insert(
                "record_reviews",
                {
                    "organization_id": tx.org,
                    "revision_id": record["current_revision_id"],
                    "reviewer_id": tx.actor,
                    "decision": body.decision,
                    "note": body.note,
                },
            )
            return {
                "record_id": record_id,
                "revision": body.revision,
                "review_status": body.decision,
                "review_id": review["review_id"],
            }

        return tx.command(f"review:{record_id}", body, apply)
