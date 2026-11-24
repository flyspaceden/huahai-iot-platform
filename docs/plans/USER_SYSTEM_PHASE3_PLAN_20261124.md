# 用户系统简化 第三期：职责体系 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 7 个职责 + 13 类权限清单落地：职责默认权限入库、平台“职责设置”页（改默认，全平台生效）、公司超级管理员“个人调整”、职责自动推出电脑后台权限、所有在用成员都能用手机号登录电脑、7 个职责在后台和小程序可选。

**Architecture:** 一份“权限清单”常量（类别 → 项 → 层级 → 对应的农事码与后台码）三端共用；职责默认存 `farm.role_default_permissions`（按项存），个人调整仍存 `farm.member_permission_overrides`（按码存，由项展开）。农事侧用一个统一的 `effective_permissions` 取代现有 5 处各自计算；后台侧在 `iam.function_override` 入口为“关联了成员的影子账号”按职责 + 个人调整派生，`get_function_permissions` 同步返回，Python 与 SQL 两层一致。

**Tech Stack:** Python 3.11 / FastAPI / psycopg3 / PostgreSQL 16（FORCE RLS）；admin-web React 19 + Vite 7 + vitest；微信小程序（node --test）。

**Spec:** `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`（§5.3、§5.3.1、§5.4、§5.5、§6.2 后续、§6.4、§6.5、§7.3 职责设置 / 个人调整、§8 第三期、§11 第 13–18 条）。视觉参照：<https://claude.ai/artifact/PcjK3FwThY1aHURibMjoGf>（方向 A：Main / Matrix / Adjust 三页）。

## Global Constraints

- 只在本工作区与本机测试库（Docker 容器 `huahai-user-system-pg16`，端口 55811，DSN 在 `.local/farm-dev/`）开发验证；永不碰 55801；不部署。
- 新迁移 `sql/baseline/next/013_role_system.sql`（需要时 014…）+ `rollback/` 同名 down；只新增或放宽；SECURITY DEFINER 函数：`SET search_path TO 'pg_catalog'`、全限定名、`REVOKE ALL … FROM PUBLIC`、只授实际调用角色；不授 BYPASSRLS。
- 界面中文；用词按设计稿 §7.5；界面不出现“后台账号、最高负责人、IAM、编号、验证器”、权限码。
- 职责码：保留 `FARMER`（养殖员）、`MANAGER`（场长）、`COMPANY_ADMIN`（只用于公司超级管理员的成员关系，必须有有效任命）；新增 `TECHNICIAN`（技术员）、`WAREHOUSE`（仓管员）、`EQUIPMENT`（设备员）、`OBSERVER`（只看）。`PHOTO_MANAGER` 不再可选（数据改为 FARMER）。
- 现有人员不做权限保留迁移（设计稿 §11-17）。admin（平台超管）与旧后台账号行为不变。
- 审查与测试力度按仓库 `CLAUDE.md`：只测主流程和权限安全；审查 / 测试子代理用 Sonnet + high。
- 提交信息 `type(scope): 中文描述`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；改动文件不新增 ruff 报错；前端 `npm run typecheck` 通过。

## 权限清单（权威，Task 1 写成常量，三端共用）

层级：d=日常，a=进阶，o=运维。码：F=农事码，B=后台码。“看”的隐含规则见表后。

| 类别 | 项（界面文字） | 层级 | 码 |
|---|---|---|---|
| 1 查看 | 看读数和曲线 | d | F iot.telemetry.read；B telemetry:read, metric:read |
| | 看预警 | d | F iot.alerts.read + 各 iot.alert_*.read |
| | 看大屏 | d | B screen:read, surface.screen.access |
| | 看养殖记录 | d | F production.read, photos.read；B batch:read |
| | 看报告和检测资料 | d | F report_standards.read（reports.read / lab.read 仍按基地派生，不变）；B inspection:read |
| | 看建议、知识库和天气 | d | F iot.advice.read, iot.knowledge.read, iot.weather.read；B advice:read |
| | 看设备状态 | d | F collection.read；B gateway:read, sensor:read, station:read |
| | 看仓库库存 | d | F inventory.read |
| 2 日常养殖记录 | 喂料 | d | F production.feed |
| | 记死鱼 | d | F production.mortality |
| | 记观察 | d | F production.observation |
| | 拍照上传 | d | F photos.submit |
| | AI 点数 | d | F counting.create, counting.read |
| | 整理 PDF 资料 | d | F documents.create, documents.read |
| 3 生产决定 | 放苗（含期初建账） | d | F production.stock |
| | 补苗 | d | F production.supplement |
| | 转塘 | d | F production.transfer |
| | 捕捞 | d | F production.harvest |
| | 结束本轮 | d | F production.close_cycle |
| 4 记录管理 | 每日确认 | d | F records.review（不再要求“复核负责人”） |
| | 更正记录 | d | F records.correct |
| | 撤销记录 | d | F records.void |
| | 更正照片归属 | d | F photos.rearchive, photos.correct |
| | 撤销照片 | d | F photos.void |
| 5 预警 | 处理预警（认领、处理、备注） | d | F **新** iot.alerts.handle |
| | 改提醒设置 | d | F iot.alerts.configure, iot.alerts.species_configure |
| | 公司预警规则 | a | F iot.alert_rules.edit, iot.alert_rules.activate |
| | 塘口固定基线 | a | F iot.alert_baselines.edit, iot.alert_baselines.confirm, iot.alert_imports.edit |
| | 测点水层与深度 | a | F iot.alert_points.configure |
| | 预警方案试算 | a | F iot.alert_simulations.run |
| | 基地天气设置 | a | F iot.weather.configure |
| | 鱼种阶段标准 | a | F iot.alerts.standard_configure |
| 6 检测与报告 | 上传检测资料 | d | F lab.edit |
| | 生成报告 | d | F reports.generate |
| | 下载报告 | d | F reports.download |
| | 报告标准依据 | a | F report_standards.configure |
| | 配置图片识别 | a | F lab.external_configure |
| | 检验（新建、完成） | a | B inspection:create, inspection:finalize |
| 7 仓库饲料 | 采购入库 | d | F inventory.purchase |
| | 调拨 | d | F inventory.transfer |
| | 领料 | d | F inventory.issue |
| | 退料 | d | F inventory.return |
| | 分料到塘 | d | F allocations.create |
| | 饲料核销 | d | F **新** inventory.reconcile（若核销现由别的码把关，改为此码） |
| 8 基地与塘 | 建和改塘 | d | F structure.unit.create, structure.unit.update |
| | 建和改管理组 | d | F structure.group.create, structure.group.update |
| | 调整塘所属的组 | d | F structure.unit.move_group |
| | 基地设置 | d | F structure.station.configure；B station:update |
| | 上传和核对塘图 | d | F pond_maps.upload, pond_maps.analyze, pond_maps.resolve |
| | 更正塘号 | d | F pond_maps.correct_code |
| | 维护塘的地理范围 | a | F structure.unit.geometry |
| | 绑定测点 | a | F structure.unit.point_binding |
| 9 养殖配置（全公司共用） | 物种 | d | F species.create, species.update |
| | 模板 | d | F templates.create, templates.publish |
| | 参考公式 | a | F formulas.configure |
| | 首页重点指标 | a | F overview.configure |
| 10 设备 | 报修 | d | F **新** repairs.report |
| | 加盒子 | d | B gateway:create |
| | 加探头与接入新传感器 | d | B sensor:create, sensor:update |
| | 盒子换塘与处理报修单 | d | F collection.deploy |
| | 探头换盒 | d | F collection.transfer |
| | 确认实物探头 | d | F collection.register |
| | 更正或撤销设备登记 | d | F collection.correct, collection.void, collection.review |
| 11 设备运维 | 网关与采集配置（含 MQTT 接入、采集配置、采集程序升级） | o | B gateway:update |
| | 网关启用和撤销 | o | B gateway:activate, gateway:revoke |
| | 轮换网关凭据 | o | B gateway:credential:rotate |
| | 传感器标定 | o | B sensor:calibrate |
| | 暂停或重新确认控制关系 | a | F collection.control_pause, collection.control_reconfirm |
| | 智能饲喂 | a | B feeding:prepare, feeding:review, feeding:safety_lock, feeding:safety_release |
| 12 数据与大屏 | 遥测更正 | o | B telemetry:correct |
| | 查看接入消息与拒绝 | o | B telemetry:read（拒绝列表路由由 audit:read 改挂 telemetry:read） |
| | 大屏配置 | o | B screen:configure |
| | 大屏发布 | o | B screen:publish |
| | 大屏模板 | o | B screen:template-manage |
| 13 系统与建议 | 系统健康 | o | B system:read |
| | 系统安全事件 | o | B alert:read, alert:ack, alert:dispose |
| | AI 建议 | o | B advice:create, advice:review |

隐含（不在清单显示，按规则自动带上）：任一“做”带上同组 `.read` / `:read`（production.*→production.read；inventory.* 与 allocations.create→inventory.read；structure.*.create/update/move_group/geometry/point_binding 与 pond_maps.*→对应 structure.*.read；species/templates 写→读；iot.alert_* 写→对应 read；collection.*→collection.read；gateway:*→gateway:read；sensor:*→sensor:read；screen:*→screen:read；inspection:*→inspection:read；advice:*→advice:read；feeding:*→feeding:read；alert:ack/dispose→alert:read）；有复核要求（maker-checker）的后台码连带 change_request:read；登录电脑的成员一律带 surface.backend.access、organization:read、station:read、structure.station/group/unit.read、species.read、templates.read。
不在清单、不可勾：members.*、company.directory.*（只跟职责走）；iam:*、organization:update、metric:change、audit:read/export、admin_job:*（平台专属——把 audit:* 与 admin_job:* 的 `platform_only` 改为 true，Python 目录与 `iam.function_permission_catalog` 同步）；photos.manage_unarchived（弃用，删出默认）；batch:update/cancel（不授）。

## 职责默认（权威，按项；“查看”8 项所有职责都有）

| 职责 | 默认的项（除“查看”8 项外） |
|---|---|
| 公司超级管理员 COMPANY_ADMIN | 全部项（只读，不可改） |
| 场长 MANAGER | 类别 2 全部、3 全部、4 全部、5 日常 2 项、6 日常 3 项、8 日常 6 项、10 报修 |
| 技术员 TECHNICIAN | 记死鱼、记观察、拍照上传、5 日常 2 项、6 日常 3 项、报修 |
| 养殖员 FARMER | 喂料、记死鱼、记观察、拍照上传、处理预警、报修 |
| 仓管员 WAREHOUSE | 类别 7 全部、报修 |
| 设备员 EQUIPMENT | 类别 10 全部 |
| 只看 OBSERVER | （无） |

规则：“管人”只跟职责走（公司超管全公司、场长本基地——第四期实现场长部分）；类别 9 与公司级配置（物种、模板、参考公式、首页重点指标、公司预警规则、鱼种阶段标准、公司级仓库）只有范围为全公司（`scope_mode='ALL_COMPANY'`）的人才生效，其他人勾了也只读。

## Review Focus

1. **改了职责默认，已有人员立刻生效、个人调整不丢**：平台把养殖员加上“补苗”→所有公司养殖员能补苗；之前单独收回“喂料”的人仍不能喂料。→ Task 2 / Task 4 用例。
2. **后台两层一致**：设备员在后台能加盒子（Python 放行且 SQL `authorize_request` 不拒）；只看不能；VIEWER 自带读权限被职责结果压住。→ Task 3 用例。
3. **普通成员第一次用手机号登录电脑**：不需要任何管理员操作就能进；停用后立刻进不了。→ Task 3 用例。
4. **公司超级管理员与平台不受影响**：超管仍全部功能、不能被个人调整；admin、旧后台账号的权限与改动前一致。→ Task 2/3 回归用例。
5. **非全公司范围的人改全公司配置**：只读，接口拒绝且提示原因。→ Task 2 用例。

---

### Task 1: 权限清单与职责表（迁移 013 + 共用常量）

**Files:**
- Create: `src/huahai_iot_farm/permission_items.py`（清单常量 + 展开函数）
- Create: `sql/baseline/next/013_role_system.sql`、`sql/baseline/next/rollback/013_role_system_down.sql`
- Modify: `src/huahai_iot_farm/permissions.py`（CATALOG 加 `iot.alerts.handle`、`repairs.report`、`inventory.reconcile`；`photos.manage_unarchived` 不进任何默认）、`src/huahai_iot_admin/function_permissions.py`（audit:*、admin_job:* 改 platform_only）
- Test: `tests/farm/test_permission_items.py`、`tests/farm/test_role_system_013_postgres.py`

**Interfaces（Produces）:**
- `permission_items.ITEMS: tuple[Item, ...]`，`Item = (key: str, category: int, category_name: str, label: str, tier: Literal['d','a','o'], farm_codes: tuple[str,...], backend_codes: tuple[str,...])`；`CATEGORIES: tuple[(id:int, name:str, icon_key:str), ...]`（13 个）。
- `permission_items.ROLE_DEFAULT_ITEMS: dict[str, frozenset[str]]`（7 个职责 → 项 key，按上表）。
- `permission_items.expand(items: Iterable[str]) -> tuple[frozenset[str], frozenset[str]]`：项 → (农事码含隐含读码, 后台码含隐含读码与 change_request:read)。
- `permission_items.items_for_codes(farm: set, backend: set) -> set[str]`：反查（个人调整显示用）。
- SQL：`farm.role_definitions(role_code text PK, name text, who text, device text, sort int, editable bool, version bigint)`；`farm.role_default_items(role_code, item_key, PRIMARY KEY(role_code,item_key))`；`farm.permission_items(item_key PK, category int, tier text, farm_codes text[], backend_codes text[])`（Python 常量的镜像，由迁移写入，供 SQL 用）；`farm.role_default_events`（只追加：role_code、added text[]、removed text[]、actor、at）。函数 `farm.role_allows_farm(role text, code text) RETURNS boolean`、`farm.role_allows_backend(role text, code text) RETURNS boolean`（含隐含读码）。
- 放宽 `farm.company_memberships_role_code_check` 为 7 码 + `PHOTO_MANAGER`（仅兼容旧行；数据改为 FARMER）；迁移把 PHOTO_MANAGER 行改为 FARMER、把“没有有效公司超管任命（iam 侧或微信侧）”的 COMPANY_ADMIN 行改为 MANAGER + ALL_COMPANY（按公司 `set_config` 或 definer 函数绕过 RLS 的写法，参照 011）。
- 系统任务账号：`farm.ensure_runtime_task_actor` 对新码补显式拒绝。

- [ ] **Step 1: 写失败用例**：`test_permission_items.py`——13 类、每类项数与上表一致；每个 farm/backend 码都存在于各自目录；`expand({'feed'})` 含 production.feed 与 production.read；`ROLE_DEFAULT_ITEMS['OBSERVER']` 恰为 8 个查看项；`ROLE_DEFAULT_ITEMS['FARMER']` 含 handle_alert、repair、不含 stock；`items_for_codes(expand(x)) ⊇ x`。`test_role_system_013_postgres.py`——迁移后 7 个 role_definitions；`farm.role_allows_farm('FARMER','iot.alerts.handle')` 为 true、`('OBSERVER','repairs.report')` 为 false；PHOTO_MANAGER 行变 FARMER；有任命的 COMPANY_ADMIN 行不变、无任命的变 MANAGER；回退 → 再执行成功。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现常量与迁移**（`farm.permission_items` 的数据由一段从 `permission_items.py` 生成的 INSERT 写入——生成一次、粘贴进迁移；加一个用例断言两边一致）。
- [ ] **Step 4: 运行通过**（迁移在 55811 执行、回退、再执行）。
- [ ] **Step 5: Commit** `feat(roles): 13 类权限清单与 7 个职责默认入库（迁移 013）`

### Task 2: 农事侧统一按职责算权限

**Files:**
- Create: `src/huahai_iot_farm/effective_permissions.py`
- Modify: `src/huahai_iot_farm/repository.py`（~391-443 权限计算）、`member_access.py:24`、`member_directory.py:37`、`alert_settings.py:216`、`member_preview.py`、`member_configuration.py`、`models.py`（职责 Literal 加 4 码；`PermissionGrant` 允许后台码；overrides 上限放宽到 ≥300）、预警认领/处理/备注路由（改要求 `iot.alerts.handle`）、报修路由（改要求 `repairs.report`）、饲料核销路由（`inventory.reconcile`）、每日确认（`pond_board.py:393-400` 与 `repository.py:151-153` 去掉复核负责人前提）、`member_lifecycle.py:118/133`（停用时不再把职责重置为 FARMER/SCOPED）、`farm.collection_pending_readings_page` 与 `farm.alert_company_managers`（改用 `farm.role_allows_farm`；写进 013 或 014）
- Test: `tests/farm/test_effective_permissions.py`、扩展相关 postgres 用例

**Interfaces:**
- Consumes: Task 1 `permission_items`、`farm.role_default_items`。
- Produces: `effective_farm_permissions(role_code: str, overrides: dict[str,bool], *, is_owner: bool, all_company: bool, role_items: frozenset[str]) -> frozenset[str]`——owner → 全部农事码；否则 `expand(role_items)` 的农事码 + 允许的 overrides − 收回的 overrides；`all_company` 为假时去掉“全公司共用配置”的写码（species.create/update、templates.create/publish、formulas.configure、overview.configure、iot.alert_rules.edit/activate、iot.alerts.standard_configure、公司级仓库写——公司级仓库按“仓库不属于任何基地”判定，在仓库写路由里检查）。`repository` 按事务从 `farm.role_default_items` 读 `role_items`（缓存到事务）。

- [ ] **Step 1: 失败用例**（只测主流程）：养殖员默认能喂料、能处理预警、不能放苗；只看不能报修、能看 8 项；场长 SCOPED 改物种 → 403 并提示“需要全公司范围”；平台在 `farm.role_default_items` 给养殖员加补苗 → 同事务新请求能补苗；个人收回喂料的养殖员仍不能喂料；有 records.review 的场长不需要复核负责人即可每日确认；停用再恢复，职责不变。
- [ ] **Step 2: 运行确认失败**。 **Step 3: 实现**（5 处统一调用 `effective_farm_permissions`）。 **Step 4: 通过 + `tests/farm` 子集无新增失败**。
- [ ] **Step 5: Commit** `feat(roles): 农事权限统一按职责默认 + 个人调整计算`

### Task 3: 后台权限按职责派生 + 所有成员可登录电脑

**Files:**
- Create: `sql/baseline/next/014_role_backend.sql` + rollback
- Modify: `src/huahai_iot_admin/function_permissions.py`（`_project` 用 `get_function_permissions` 返回的派生 grants）、`src/huahai_iot_admin/phone_iam.py` / `phone_api.py` / `company_opening.py`（登录时为在用成员按需建影子账号）、`api.py` 密码登录（手机号登录名对任何有影子账号的成员可用）
- Test: `tests/admin/test_role_backend_postgres.py`

**Interfaces:**
- SQL `iam.farm_member_permission(target uuid, org uuid, code text) RETURNS boolean`：target 是关联了某个 `farm.business_users` 且在 org 有 ACTIVE、非超管成员关系的影子账号 → 按职责默认项 + 该成员 overrides 展开的后台码返回 true/false（目录内每个非平台专属码都返回明确值）；否则 NULL。接入 `iam.function_override`（NULL 时走原逻辑）与 `admin_rpc.get_function_permissions`（返回派生 grants）。
- `admin_rpc.ensure_member_shadow_account(p_phone text, p_phone_hash text, p_password_hash text) RETURNS uuid`：手机号对应的人在任一公司有 ACTIVE 成员关系且还没有影子账号 → 建（同 011 provision 的建账部分，VIEWER，`sms_<hash>`），并为每个 ACTIVE 成员公司写 `iam.user_organization_scopes`；已有 → 补齐 organization scopes、停用公司的 scope 置 valid_until。由短信登录 / 密码登录在找不到 `phone_identities` 时调用。成员停用时（`farm.reset_linked_member_access` 路径）结束该公司 scope。
- `admin_rpc.calibration_actor_is_current` 改为经 `iam.function_action_eligible`；§6.4 剩余“必须已绑验证器”的 SQL 检查（`farm.ensure_current_admin_actor`、`farm.add_current_company_admin_member`、`farm.pond_map_iam_context`、`iam.admin_can_self_approve`、phase5 metric 两个函数）接到 `iam.mfa_required()`（只包用户级条件，同 010 写法）。
- 拒绝列表路由（`permission_routes.py:104-105`）改挂 `telemetry:read`。

- [ ] **Step 1: 失败用例**（真库，主流程）：设备员成员短信登录电脑（无需管理员操作）→ 能 `POST` 加盒子（Python + SQL 两层放行）；只看成员登录 → 加盒子 403；把设备员个人收回“加盒子” → 403；成员停用 → 再请求 401/403；admin 与公司超级管理员权限与改动前一致（各抽 3 个接口比对）。
- [ ] **Step 2–4**：失败 → 实现 → 通过；`tests/admin` 无新增失败；迁移来回可执行。
- [ ] **Step 5: Commit** `feat(roles): 电脑后台权限按职责派生，所有在用成员可用手机号登录`

### Task 4: 职责设置与个人调整接口

**Files:**
- Create: `src/huahai_iot_admin/role_settings.py`（平台）、`src/huahai_iot_farm/member_adjustments.py`（公司）
- Modify: SQL（014 或 015：`admin_rpc.update_role_defaults(p_role text, p_items text[], p_expected_version bigint, p_command_id uuid) RETURNS jsonb`，只平台超管，写 `farm.role_default_items` 与事件、版本 +1，返回影响范围）、路由登记与 nginx 示例
- Test: `tests/admin/test_role_settings_api.py`、`tests/farm/test_member_adjustments_postgres.py`

**Interfaces（Produces，供 Task 5/6）:**
- `GET /api/iot/admin/v1/permission-items` → `{data:{categories:[{id,name,icon}], items:[{key,category,label,tier}]}}`（任何登录者可读）。
- `GET /api/iot/admin/v1/role-definitions` → `{data:{items:[{role_code,name,who,device,editable,version,item_keys:[…],people_count,company_count}]}}`。
- `PUT /api/iot/admin/v1/role-definitions/{role_code}` body `{item_keys:[…], expected_version}`（Idempotency-Key）→ `{data:{version, added:[…], removed:[…], people_count, company_count}}`；`COMPANY_ADMIN` → 409 `ROLE_NOT_EDITABLE`；版本冲突 409。只平台超管。另加 `POST …/role-definitions/{role_code}/preview` 返回同样的影响结果不写入。
- `GET /api/iot/farm/v1/organizations/{org}/members/{membership_id}/adjustments` → `{data:{role_code, items:[{key, on, by_role, adjusted}], version}}`；`PUT` 同路径 body `{adjust:{item_key: true|false}, expected_version}`（只公司超管或进入公司的平台超管；目标是公司超管 → 409；写入时把项展开成 overrides，对应码的 overrides 覆盖整体替换）。

- [ ] **Step 1: 失败用例**：非平台改职责默认 → 403；改养殖员默认（加补苗）→ 返回 added=[补苗] 与人数；版本旧 → 409；同一 Idempotency-Key 重放不重复写；个人调整：场长调用 → 403（第四期前只超管）；给养殖员多给“捕捞”→ adjustments 显示 adjusted=true 且农事侧能捕捞；收回后恢复按职责 → overrides 清空。
- [ ] **Step 2–4**。 **Step 5: Commit** `feat(roles): 职责设置与个人调整接口`

### Task 5: 管理后台——职责设置页、7 职责选择、个人调整

**Files:**
- Create: `admin-web/src/roles/RoleSettingsPage.tsx`（按职责看 + 按类别看两种看法，切换）、`admin-web/src/roles/RolePicker.tsx`（卡片式单选 + 能做 / 不能做两行）、`admin-web/src/roles/PermissionAdjustDrawer.tsx`、`admin-web/src/roles/roles.api.ts`、`admin-web/src/roles/roles.css`
- Modify: `admin-web/src/peopleBoard/PeopleWorkspace.tsx` 与 `api.ts`（7 职责、改职责和通过申请用 RolePicker、人员资料里“个人调整”入口——只公司超管 / 平台可见）、`AdminSidebar.tsx` / `App.tsx`（“职责设置”只平台可见；“人员高级设置”“后台登录账号”移到“系统 → 旧版账号管理”且只平台可见）、`JoinApprovalEditor.tsx`、`CompanyMemberDirectory.tsx`、`FarmWorkspace.tsx:868` 的职责选项
- Test: `admin-web/src/roles/*.test.tsx`

**界面要求**：按视觉稿方向 A 实现（浅色、点阵底、类别卡片 + 进度环、分段切换日常 / 进阶 / 运维、开关、多给 / 收回高亮、底部改动摘要与影响范围、保存前预览），只用 `src/design` 令牌与组件（需要的环、分段、开关若设计底子没有，在 `src/design` 新增并复用）。公司超级管理员一栏只读。

- [ ] **Step 1: 失败用例**（主流程）：职责设置页按职责看——切到养殖员、打开“补苗”、底部出现“养殖员将增加：补苗 · 影响 N 家公司 M 人”、保存调 PUT 带 expected_version 与 Idempotency-Key；按类别看——点矩阵格子同样进入改动摘要；非平台账号菜单里没有“职责设置”；人员页改职责弹出 7 张卡片；个人调整抽屉开关 → 摘要“将多给 1 项：捕捞” → 保存调 PUT。
- [ ] **Step 2–4**：失败 → 实现 → 通过；`npm run typecheck`；`npm test` 无新增失败；版面审计 1280/1440/390 三宽度 0 项问题（新增“职责设置 / 个人调整”状态）。
- [ ] **Step 5: Commit** `feat(admin-web): 职责设置页、7 个职责选择与个人调整`

### Task 6: 小程序——7 个职责

**Files:**（仓库 `huahai-iot-miniapp`，worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-user-system-20261123`，分支 `claude/mini-user-system-p1`）
- Modify: `miniprogram/pages/company/people/index.js` / `.wxml`（职责从 `GET /api/iot/admin/v1/role-definitions` 或农事等价接口读取，7 个）、`miniprogram/platform/people/index.js`、`miniprogram/platform/person/index.js` / `.wxml`（收起按码三选一编辑器，改为提示“个人调整请在电脑后台办理”）、`miniprogram/platform/shared.js:5`
- Test: 对应 `.cjs` 页面用例

- [ ] **Step 1: 失败用例**：人员页职责选择出现 7 个、选“设备员”提交 role_code=EQUIPMENT；平台人员页不再显示按码编辑器。
- [ ] **Step 2–4**。 **Step 5: Commit**（小程序仓库）`feat(miniapp): 7 个职责`

### Task 7: 本机验收与文档

- [ ] 在 55811 重置库（`HUAI_TEST_PG_NAME=huahai-user-system-pg16 HUAI_TEST_PG_PORT=55811 scripts/dev/live_test_db.sh reset`），本地起后端与 admin-web，按设计稿 §8 第三期验收走主流程：§5.3 每个职责抽 2 项“能做 / 不能做”在后台与小程序接口各测一次；平台改默认后所有公司立即生效且个人调整保留；普通成员手机号登录电脑。截图存 `.local/user-system-p3/`。
- [ ] 写 `docs/plans/USER_SYSTEM_PHASE3_ACCEPTANCE_20261124.md`；`docs/DEPLOYMENT.md` 新增 §10.8（013 → 014 → 代码，回退反向；上线前只读检查：除 admin 外的人员名单——按设计稿 §11-17 删除前须用户确认）；设计稿状态行更新。
- [ ] Commit `docs(user-system): 第三期本地验收与部署步骤`

## 自查

- 设计稿第三期范围：7 职责与默认入库（T1）、职责设置页（T4/T5）、个人调整新界面（T4/T5）、职责推出后台权限（T3）、其余验证器检查（T3）、旧职责迁移（T1）、所有成员电脑登录（T3）、小程序 7 职责（T6）。§11-16 的六条细则分别落在 T1（合并项、报修码、查看 8 项）、T2（养殖员处理预警、每日确认去复核人）。
- 不在本期：场长管本基地的人、添加人员、申请选基地（第四期）；扫码（第二期）；登录记录、旧页面下线（第五期）。
