# 预警重做 + 前端整体优化 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 4 个概念（塘提醒项 / 预警 / 接收人 / 处理记录）重做预警的数据、评价、通知与界面，并把后台与小程序全部页面迁移到“清透数据”设计底子上。

**Architecture:** 新表 + 新评价器 + 新通知分发，旧预警链路冻结只读；读数复用 `farm.overview_iot` / `farm.device_last_data`。前端自建令牌 + 基础组件 + 全局兜底样式，逐页迁移；两批上线。

**Tech Stack:** Python 3.12 FastAPI + psycopg3 + PostgreSQL 16（强制 RLS）；React 19 + Vite + 原生 CSS + vitest；微信原生小程序 + node:test。

**Spec:** `docs/plans/ALERT_AND_UI_REDESIGN_20261118.md`（每个任务都要先读对应章节）

## Global Constraints

- 新表全部 `ENABLE` + `FORCE ROW LEVEL SECURITY`，策略按 `organization_id = farm.company()`（沿用现有表的写法，见 `sql/baseline/next/003_farm_device_board.sql`），授予 `huahai_farm_runtime` 最小权限；每个迁移配 `sql/baseline/next/rollback/<同名>_down.sql`。
- 写接口：`client_command_id` 幂等（`tx.command(key, body, fn)`）+ `expected_version` 乐观锁，错误用 `fail(code, msg, status)`。
- 读接口权限：`iot.alerts.read` + `tx.resource("unit", unit_id)`；配置：`iot.alerts.configure`（公司负责人 `tx.is_company_permission_owner()` 放行）。
- 默认阈值（spec §5.2）：溶氧 41206 预警<4 严重<3 持续5分；水温 41201 预警<15或>32 严重<12或>34 持续15分；pH 41202 预警<6.5或>9.0 严重<6.0或>9.5 持续15分；氨氮 41207 预警>0.5 严重>1.0 持续30分；亚硝酸盐 41208 预警>0.2 严重>0.5 持续30分。
- 恢复判定：回到预警线内并持续 `max(2, sustain_minutes/2)` 分钟。
- 通知节奏：严重级无人认领每 30 分钟提醒一次最多 3 次；30 分钟无人认领通知公司负责人；短信同一预警同一人至多 1 条（升级除外），每公司每日 ≤ 200 条。
- 设备预警：只对“有已开启提醒项的塘”所在网关；无数据 ≥ 30 分钟开，预警级，不发短信。
- 可信读数：`quality == "GOOD"` 且 `collection_provenance.resolution_state == "RESOLVED"`；校准状态只做附注。
- 凭据只从私密文件读（0600、属主为进程用户）：`HUAI_FARM_ALERT_OA_FILE`、`HUAI_FARM_ALERT_SMS_FILE`；小程序订阅沿用 `HUAI_FARM_ALERT_SETTINGS_FILE` + `HUAI_FARM_WECHAT_LOGIN_FILE`。
- 前端不引入任何 UI 库；令牌（spec §6.2）：`--bg #F5F7F8 --surface #FFFFFF --line #E2E7EA --ink #0F1B23 --muted #5A6A75 --accent #0E8586 --accent-weak #EAF4F4 --crit #D3261C --warn #B86E00 --ok #13805B`；字号 12/13/14/16/20/28（大数字 40）；间距 4 8 12 16 20 24 32 40；圆角 6/10/14；断点 640/1100/1440；不加载外网字体。
- 代码注释与界面文案用中文，按用户能理解的说法写（“提醒”“处理”，不写“规则引擎”“outbox”）。
- 测试基线：后端 `scratchpad/ab-before.ids` 之外不得新增失败；小程序失败集合不得超出现有 73 个；前端 `npx tsc -b` + `npx vitest run` + `npx vite build` 全绿。

## Review Focus

1. 探头读数时有时无（网关抖动）：同一指标不得反复开/关预警刷屏——恢复需持续达标，离线期间水质预警保持原状态。→ Task 3 `test_flapping_reading_does_not_reopen`。
2. 两个人几乎同时点“我来处理”：只能一人成功，另一人看到“已由某某处理”。→ Task 4 `test_concurrent_claim_one_wins`。
3. 某接收人三条通道都不可用：预警详情必须显示“没有可用通知方式”，不能静默。→ Task 5 `test_no_channel_is_visible`。
4. 用户把预警线改得比当前读数更宽：进行中的预警应在下一轮自动恢复而不是被关闭；删除该指标则关闭并留记录。→ Task 3 `test_threshold_change_reevaluates`。
5. 很长的塘名/基地名/指标名在 1366 宽和手机上：不撑破行、不重叠，悬停或点开能看全。→ Task 8 组件测试 `long text truncates with title` + Task 15 版面审计。

---

## 第一批：预警 + 设计底子 + 外壳 + 三个已上线系统

### Task 1: 新预警表与迁移（SQL 005）

**Files:**
- Create: `sql/baseline/next/005_farm_alerts_v2.sql`, `sql/baseline/next/rollback/005_farm_alerts_v2_down.sql`
- Test: `tests/farm/test_alerts_v2_schema_postgres.py`

**Interfaces:**
- Produces: 表 `farm.alert_defaults, alert_items, alert_recipients, alerts, alert_logs, alert_deliveries, alert_channel_bindings, alert_evaluation_state`（字段见 spec §5.1；`alerts` 另加 `notified_manager_at timestamptz`, `remind_count int default 0`, `last_remind_at timestamptz`, `note text`）；唯一约束：`alert_items(organization_id,unit_id,metric_code)`、进行中唯一 `alerts(organization_id,unit_id,metric_code) WHERE condition='ACTIVE' AND kind='WATER'`、`alerts(organization_id,gateway_id) WHERE condition='ACTIVE' AND kind='DEVICE'`、`alert_deliveries(alert_id,user_id,channel,purpose,seq)`；函数 `farm.alert_seed_defaults(org uuid)`（插入 5 条默认值，已有则跳过）。
- 迁移数据：为每个已有公司调用 `alert_seed_defaults`；把 `pond_alert_settings.base_rules` 中启用规则转为 `alert_items`（lower→warn_low，upper→warn_high，严重线取默认，sustain = ceil(sustain_seconds/60)）。

- [ ] Step 1: 写测试 `test_tables_force_rls`（8 张表 `relforcerowsecurity` 为 true）、`test_other_org_invisible`（运行账号切到 B 公司看不到 A 公司 items/alerts）、`test_one_active_water_alert_per_metric`（同塘同指标第二条 ACTIVE 插入报唯一冲突）、`test_legacy_rules_migrated`（构造一条 base_rules：41206 lower=5 → 生成 warn_low=5、crit_low=3、sustain=1）、`test_rollback_clean`（down 后 8 张表不存在、旧表行数不变）。
- [ ] Step 2: 跑 `scripts/dev/live_test_db.sh reset` 后执行测试，确认失败。
- [ ] Step 3: 写 005 与 down。
- [ ] Step 4: 测试通过；`git commit -m "feat(alerts): 新预警表、默认值与旧规则迁移"`。

### Task 2: 提醒设置（默认值 / 塘提醒项 / 接收人）

**Files:**
- Create: `src/huahai_iot_farm/alert_settings.py`; Modify: `src/huahai_iot_farm/models.py`, `src/huahai_iot_farm/api.py`
- Test: `tests/farm/test_alert_settings_postgres.py`

**Interfaces:**
- Consumes: Task 1 表。
- Produces（models）：`AlertLevels{warn_low,warn_high,crit_low,crit_high: ReferenceNumber|None}`、`AlertItemIn(AlertLevels){metric_code:int, enabled:bool, sustain_minutes:int 1..240}`、`AlertItemsSave(Command){expected_version:int, items:list[AlertItemIn] ≤12}`、`AlertDefaultsSave(Command){expected_version:int, items:list[AlertItemIn]}`、`AlertRecipientsSave(Command){expected_version:int, user_ids:list[UUID] ≤20}`。校验：预警线必须比严重线“宽”（warn_low > crit_low，warn_high < crit_high），至少一条线。
- Produces（service）：
  - `defaults(tx) -> {"version":int,"items":[...],"metric_options":[{code,name,unit}]}`；`save_defaults(tx, body)`
  - `unit_settings(tx, unit_id) -> {"unit_id","version","items":[{metric_code,name,unit,enabled,warn_low,warn_high,crit_low,crit_high,sustain_minutes,probe_state:"OK"|"UNBOUND"|"NO_DATA",last_value,last_observed_at}],"recipients":[{user_id,name,source:"RESPONSIBLE"|"MANUAL",channels:{miniapp_remaining:int,oa_bound:bool,sms:bool}}],"metric_options":[...]}`——无 items 时返回按默认值预填但 `enabled=false` 的 5 项。
  - `save_unit_items(tx, unit_id, body)`、`save_unit_recipients(tx, unit_id, body)`（只能选对该塘有权限的有效成员，否则 422 `RECIPIENT_NO_ACCESS`）。
  - `resolve_recipients(tx, unit_id) -> list[UUID]`：MANUAL ∪ 塘负责人（`member_responsibilities` ⨝ `company_memberships`）；为空时返回公司负责人（有 `iot.alerts.configure` 的 ACTIVE 成员，用 SECURITY DEFINER 函数 `farm.alert_company_managers()`，在 Task 1 迁移中一并创建）。
  - `overview(tx) -> {"units":[{unit_id,name,code,station_name,enabled_count,recipient_count,problems:[str]}]}`（提醒设置左侧列表）。
- 路由：`GET/PUT /alert-defaults`、`GET /alert-settings`、`GET/PUT /units/{unit_id}/alert-items`、`PUT /units/{unit_id}/alert-recipients`。

- [ ] Step 1: 测试 `test_prefilled_defaults_when_empty`（5 项、enabled=false、溶氧 warn_low="4"）、`test_save_items_version_conflict`（409 VERSION_CONFLICT）、`test_warn_must_be_wider_than_crit`（warn_low=3,crit_low=4 → 422）、`test_recipients_default_to_responsible`、`test_recipients_fallback_to_managers`、`test_recipient_without_access_rejected`、`test_probe_unbound_reported`（无 RESOLVED 读数 → probe_state="UNBOUND"）、`test_read_only_member_cannot_save`（403）。
- [ ] Step 2–4: 失败 → 实现 → 通过。
- [ ] Step 5: commit `feat(alerts): 提醒设置接口`。

### Task 3: 评价器

**Files:**
- Create: `src/huahai_iot_farm/alert_engine.py`
- Test: `tests/farm/test_alert_engine.py`（纯函数）、`tests/farm/test_alert_engine_postgres.py`

**Interfaces:**
- Consumes: Task 1 表，Task 2 `resolve_recipients` 不在此调用（通知计划在 Task 5）。
- Produces:
  - `level_of(item: dict, value: Decimal) -> "NORMAL"|"WARNING"|"CRITICAL"`，以及越限方向文本 `threshold_text(item, level, unit) -> str`（如“低于 3 mg/L”）。
  - `step(item: dict, state: dict|None, reading: dict|None, now: datetime) -> tuple[dict, list[tuple[str, str]]]`：纯状态机，动作 `("OPEN", level)`、`("ESCALATE","CRITICAL")`、`("RECOVER","")`、`("STALE","")`。规则：越限需持续 `sustain_minutes`（以 `observed_at` 计）；严重线越过时若已有 WARNING 预警则 ESCALATE（严重同样需持续 sustain）；回落不降级；恢复需持续 `max(2, sustain/2)` 分钟；不可信或无新读数不推进任何计时；读数缺失返回 STALE 附注，不关闭。
  - `evaluate(tx, *, now=None) -> {"units":int,"opened":int,"escalated":int,"recovered":int,"device_opened":int,"device_recovered":int}`：读开启的 items，按塘调用 `farm.overview_iot(unit_ids, '{}', codes)`，更新 `alert_evaluation_state`，写 `alerts` + `alert_logs`；items 被删/停用时对应 ACTIVE 预警 `condition='CLOSED', closed_reason='RULE_CHANGED'` 并写日志；设备预警：对上述塘的网关调 `farm.device_last_data`，≥30 分钟无数据开 `kind='DEVICE'`，有新数据则 RECOVER。
- 每条开启/升级/恢复只写 `alert_logs`，不直接发送（Task 5 读日志生成发送）。

- [ ] Step 1: 纯函数测试：`test_open_after_sustain`（溶氧 3.5 持续 4 分钟不开，5 分钟开 WARNING）、`test_escalate_in_place`、`test_no_downgrade_on_partial_recovery`（2.8→3.5 仍 CRITICAL）、`test_recover_needs_half_sustain`、`test_flapping_reading_does_not_reopen`（越限/正常每分钟交替 20 次只开 1 次、不恢复）、`test_untrusted_reading_ignored`（resolution_state=PENDING 不推进）、`test_stale_keeps_alert`。
- [ ] Step 2: Postgres 测试：`test_evaluate_opens_and_logs`、`test_threshold_change_reevaluates`（放宽阈值后下一轮 RECOVERED；删除指标后 CLOSED + RULE_CHANGED 日志）、`test_device_alert_one_per_gateway`（同网关 3 个指标只开 1 条 DEVICE）、`test_device_alert_only_for_enabled_ponds`、`test_production_record_does_not_close_alert`（写一条生产记录后预警仍 ACTIVE）。
- [ ] Step 3–4: 实现、通过。Step 5: commit `feat(alerts): 新评价器`。

### Task 4: 预警列表、详情、认领、处理

**Files:**
- Create: `src/huahai_iot_farm/alert_cases.py`; Modify: `models.py`, `api.py`
- Test: `tests/farm/test_alert_cases_postgres.py`

**Interfaces:**
- Produces（models）：`AlertClaim(Command){revision:int}`、`AlertHandle(Command){revision:int, measures:list[Literal["AERATOR_ON","WATER_CHANGE","STOP_FEED","REDUCE_FEED","MEDICATE","DEVICE_REPAIR","FALSE_ALARM","OTHER"]] 1..8, note:str≤500|None, photo_ids:list[UUID]≤6, create_work_order:bool=False}`、`AlertNote(Command){note:str 1..500}`。
- Produces（service）：
  - `list_alerts(tx, *, status:"active"|"handling"|"ended", unit_id=None, kind=None, limit=50, cursor=None) -> {"items":[AlertRow],"counts":{"active":int,"handling":int,"recovered_today":int},"next_cursor"}`；`AlertRow = {alert_id,unit_id,unit_name,unit_code,station_name,kind,metric_code,metric_name,unit,severity,condition,handling,display_state:"OPEN"|"CLAIMED"|"HANDLED"|"RECOVERED"|"AUTO_RECOVERED"|"CLOSED",last_value,peak_value,threshold_text,opened_at,recovered_at,duration_minutes,claimed_by_name,revision}`；active=ACTIVE∧handling=NONE，handling=ACTIVE∧handling≠NONE，ended=RECOVERED/CLOSED。排序：CRITICAL 优先，再 opened_at desc。
  - `alert_detail(tx, alert_id) -> AlertRow + {"logs":[{at,kind,actor_name,measures,note,photo_ids,payload}],"deliveries":[{user_name,channel,purpose,status,reason,at}],"no_channel_users":[name],"series":[{t,v}](近 2 小时，复用读数历史接口),"suggestion":str}`；`suggestion` 按指标固定文案（溶氧：开增氧机、暂停投喂，30 分钟后复看；其余见 spec §5.4 措施）。
  - `claim(tx, alert_id, body)`：`SELECT … FOR UPDATE`，handling 必须 NONE，否则 409 `ALREADY_CLAIMED`“已由{name}处理”；写 CLAIMED 日志。
  - `handle(tx, alert_id, body)`：未认领时自动认领给自己；写 HANDLED 日志；`create_work_order` 且 kind=DEVICE 时调用 `device_board.create_order` 等价内部函数（同事务）。
  - `add_note(tx, alert_id, body)`。
- 路由：`GET /alerts`、`GET /alerts/{alert_id}`、`POST /alerts/{alert_id}/claim|handle|notes`。

- [ ] Step 1: 测试 `test_list_counts_and_order`、`test_claim_then_handle_states`、`test_concurrent_claim_one_wins`（两个连接并发 claim，一个 200 一个 409）、`test_handle_without_claim_autoclaims`、`test_device_handle_creates_work_order`、`test_no_access_unit_hidden`（无该塘权限 → 列表不含、详情 404）、`test_revision_conflict`。
- [ ] Step 2–4；Step 5: commit `feat(alerts): 预警列表、详情与处理`。

### Task 5: 通知计划与分发（三通道 + 测试提醒）

**Files:**
- Create: `src/huahai_iot_farm/alert_delivery.py`, `src/huahai_iot_farm/alert_channels.py`; Modify: `src/huahai_iot_admin/phone_runtime.py`（抽出 `AliyunSmsSender.send_template(*, phone, template_code, params:dict, idempotency_key)`，`send` 改为调用它，行为不变）, `api.py`, `service.py`
- Test: `tests/farm/test_alert_delivery_postgres.py`, `tests/farm/test_alert_channels.py`, `tests/admin/test_phone_runtime_template.py`

**Interfaces:**
- `alert_channels.py`：
  - `class ChannelUnavailable(Exception): reason:str`
  - `class MiniappChannel(provider, appid)`：`available(tx, user_id) -> (bool, reason)`（有 accept 且 available 的订阅授权）；`send(tx_reserve, user_id, message) -> receipt`（复用现有 `WechatAlertProvider.send` 与授权消耗/归还逻辑）；`remaining(tx, user_id) -> int`。
  - `class OfficialAccountChannel(appid, secret, template_id, field_map, miniprogram)`：`getStableAccessToken`；`available` = 有 `alert_channel_bindings(channel='WECHAT_OA')`。未配置时 `from_environment()` 返回 None。
  - `class SmsChannel(sender, template_code, daily_cap=200)`：`available` = 用户有已验证手机号且未超当日上限；参数 `{"pond":..., "metric":..., "value":...}`（模板变量名由配置 `param_map` 指定）。
  - `Message = {title, location, state_text, value_text, time_text, alert_id, test:bool}`
  - `build_channels(service) -> dict[str, Channel]`（未配置的通道不在字典中）。
- `alert_delivery.py`：
  - `plan(tx, *, now) -> int`：扫描未计划的 `alert_logs`（OPENED/ESCALATED/RECOVERED）及待提醒（CRITICAL、handling=NONE、距 last_remind ≥30 分、remind_count<3）与待升级管理者（CRITICAL、无人认领、opened ≥30 分、notified_manager_at 空），按 spec §5.5 表生成 `alert_deliveries(PENDING)`；每人每通道一行；通道不可用直接写 `SKIPPED + reason`。
  - `dispatch(service, actor, org, *, channels, now, limit=50) -> {"sent":int,"failed":int,"skipped":int}`：会话 advisory lock 逐条发送，可重试错误最多 3 次（间隔 60 秒），结果写回，并写 `NOTIFIED`/`NOTIFY_FAILED` 日志。
  - `send_test(tx_factory, user_id, channels) -> [{"channel","status","reason"}]`：给自己各通道发【测试】消息，不建预警。
  - `my_channels(tx, channels) -> {"miniapp":{"available":bool,"remaining":int},"oa":{"configured":bool,"bound":bool},"sms":{"configured":bool,"phone_verified":bool}}`。
- 路由：`POST /alert-test`、`GET /me/alert-channels`。
- `service.py`：`FarmService(..., alert_channels=None)`，本地测试模式注入假通道。

- [ ] Step 1: 测试 `test_open_critical_plans_three_channels`、`test_warning_no_sms`、`test_remind_every_30min_max_3`、`test_stop_reminding_after_claim`、`test_manager_escalation_after_30min`、`test_recover_notifies_claimant_only`、`test_no_channel_is_visible`（全部 SKIPPED → detail.no_channel_users 含该人）、`test_sms_daily_cap`、`test_retry_retryable_only`、`test_send_test_reports_each_channel`、`test_phone_runtime_send_unchanged`（`send` 生成的签名参数与改动前一致）。
- [ ] Step 2–4；Step 5: commit `feat(alerts): 通知计划与三通道分发`。

### Task 6: 接入运行任务、改读旧数据的地方、停用旧写接口

**Files:**
- Modify: `src/huahai_iot_farm/runtime_tasks.py`（`evaluate` → `alert_engine.evaluate`；`notifications` → `alert_delivery.plan` + `dispatch`；通道全未配置也能运行，只产生 SKIPPED）、`src/huahai_iot_farm/overview.py`（`_current_alerts` 读 `alerts`）、`src/huahai_iot_admin/screen_ponds.py`（列表/详情/严重预警读 `alerts`）、`src/huahai_iot_farm/quality_report_facts.py`（报告依据改为期间预警清单）、`src/huahai_iot_farm/api.py`（旧预警写接口返回 410 `UPGRADE_REQUIRED`“预警已升级，请更新小程序”，旧读接口返回空 + `upgrade_required:true`）
- Create: `deploy/nginx/farm-alerts-v2-routes.conf`（两层白名单用的新路由行，格式同 `scratchpad/new-routes.conf`）
- Test: 对应现有测试文件内新增用例 + `tests/farm/test_runtime_tasks_alerts_v2.py`

- [ ] Step 1: 测试 `test_runtime_evaluate_uses_v2`、`test_notifications_run_without_channels`、`test_overview_reads_v2`、`test_screen_alert_list_reads_v2`、`test_quality_report_lists_period_alerts`、`test_legacy_write_returns_410`。
- [ ] Step 2–4；跑后端全量并与 `ab-before.ids` 比对无新增失败。Step 5: commit `feat(alerts): 运行任务与读取方切换到新预警`。

### Task 7: 后台设计底子

**Files:**
- Create: `admin-web/src/design/tokens.css`, `base.css`, `components.css`, `index.ts`, `Button.tsx`, `Field.tsx`（TextField/NumberField/Select/Textarea/Switch/Checkbox/FormRow）, `Table.tsx`, `Pill.tsx`, `Card.tsx`（Card/KPI）, `PageHeader.tsx`, `Toolbar.tsx`, `Tabs.tsx`（Tabs/Segmented）, `Drawer.tsx`, `Dialog.tsx`, `EmptyState.tsx`（含 Loading/Error 三态）, `Toast.tsx`, `Truncate.tsx`
- Modify: `admin-web/src/main.tsx`（引入 tokens → 现有样式 → base.css 顺序）
- Test: `admin-web/src/design/design.test.tsx`
- Create: `scripts/dev/layout_audit.js`（在浏览器里执行：返回 `{overflowing:[{selector,text}], clippedNoTitle:[...], overlaps:[...], pageScrollX:bool}`）

**Interfaces:**
- `Button({variant:'primary'|'secondary'|'text'|'danger', size:'sm'|'md', loading?, icon?, ...button props})`
- `Table<T>({columns:{key,title,width?,minWidth?,align?:'left'|'right',render?,truncate?:boolean}[], rows:T[], rowKey, state?:'loading'|'error'|'empty'|'ready', onRowClick?, emptyText?})`：外层 `overflow-x:auto` 容器、`th` sticky、`truncate` 列用 `Truncate`。
- `Truncate({text, lines?:1|2})`：省略 + `title` 全文。
- `Pill({tone:'crit'|'warn'|'ok'|'info'|'neutral', children})`
- `PageHeader({title, description?, actions?})`、`Toolbar({children})`（自动换行）、`KPI({label,value,tone?})`
- `base.css` 作用域：`:where(.admin-app) button, input, select, textarea, table…`，**不作用于** `.screen-root`（大屏）。

- [ ] Step 1: 测试 `long text truncates with title`、`table wraps in scroll container`、`button loading disables`、`table shows empty/error states`、`segmented marks active`。
- [ ] Step 2–4；`npx tsc -b && npx vitest run && npx vite build` 全绿。Step 5: commit `feat(admin-web): 清透数据设计底子`。

### Task 8: 小程序设计底子

**Files:**
- Modify: `miniprogram/app.wxss`（令牌变量 + 通用类 `.btn .btn-primary .btn-ghost .card .cell .cell-label .cell-value .pill-crit/warn/ok .kpi .empty .bottom-bar .num`）
- Create: `miniprogram/components/hh-empty/`, `hh-pill/`, `hh-sparkline/`（canvas 2d 画线，props: `points:number[]`, `threshold?:number`）
- Test: `tests/design-components.test.cjs`

- [ ] Step 1: 测试 `sparkline scales points into box`、`pill maps tone to class`。Step 2–4。Step 5: commit `feat(miniapp): 清透数据设计底子`。

### Task 9: 后台预警页面

**Files:**
- Create: `admin-web/src/alerts/api.ts`, `AlertList.tsx`, `AlertDrawer.tsx`, `AlertSettings.tsx`, `AlertDefaultsDialog.tsx`, `alerts.css`, `alerts.test.tsx`
- Modify: `AdminSidebar.tsx`（新增一级“预警”：`alerts` 预警列表、`alert-settings` 提醒设置；红点 = active 计数；“安全告警”改名“系统安全事件”）、`App.tsx`（lazy 路由）、`pondBoard/PondCards.tsx`（卡片预警红点）、`pondBoard/PondDetailDrawer.tsx`（新增“提醒”页签：内嵌该塘 AlertSettings 单塘模式）

**Interfaces:**
- Consumes: Task 2/4/5 路由与返回结构；Task 7 组件。
- 列表与抽屉布局按参考稿方向 B（spec §5.8 / §6.1）；处理表单：措施多选 + 备注 + 照片 + 设备类“同时生成报修工单”（默认勾选）；“发送测试提醒”展示每通道结果。

- [ ] Step 1: 测试 `renders counts and critical first`、`claim conflict shows who`、`handle form requires a measure`、`settings warn must be wider`、`test send shows per-channel result`、`sidebar shows alerts badge`。Step 2–4。Step 5: commit `feat(admin-web): 预警列表与提醒设置`。

### Task 10: 小程序预警页面与授权攒次数

**Files:**
- Create: `miniprogram/pages/alerts/index.*`（列表：进行中 + 历史分段）、`pages/alerts/detail/index.*`、`pages/alerts/pond/index.*`（本塘提醒）、`services/alerts.js`
- Modify: `services/alert-center.js`（`collectGrant()`：在按钮 tap 中调用 `wx.requestSubscribeMessage`，静默失败不打断主操作）、`pages/ponds/index.js`（记录喂料/死鱼/拍照按钮 tap 时 `collectGrant()`）、`pages/home/index.*`（预警入口与红点）、`pages/user/index.*`（“还能收 N 条提醒”）、`app.json`（加 3 页，删除 spec §5.8 列出的 16 个旧预警页与 `platform/alerts` 分包页）
- Delete: 上述旧页面目录
- Test: `tests/alerts-pages.test.cjs`

- [ ] Step 1: 测试 `list splits active and history`、`claim then handle posts measures`、`collectGrant never blocks primary action`（requestSubscribeMessage 失败时主操作仍执行）、`pond settings saves items with version`、`app.json has no retired pages`。Step 2–4；小程序全量测试失败集合 ⊆ 现有 73。Step 5: commit `feat(miniapp): 预警三页与提醒次数`。

### Task 11: 外壳与三个已上线系统迁移；下线旧页面

**Files:**
- Modify: `AdminSidebar.tsx/.css`、登录页（`LoginPage` 相关文件）、页面框架、`pondBoard/*`、`deviceBoard/*`、`peopleBoard/*`、`App.tsx`（移除路由：batches、feeding、aquaculture、aquacultureReal；`FarmWorkspace` 中预警/规则库/品种与阶段/基线/测点与水层/气象/资料导入/试算子页）
- Delete: 只被上述下线入口引用的组件文件（逐个 `grep` 确认无其他引用后删除）
- Test: 现有 pondBoard/deviceBoard/peopleBoard 测试保持通过；新增 `App.retired.test.tsx`（下线页面不在导航、直接访问回到运营总览）

- [ ] Step 1: 写下线测试。Step 2: 页面改用 Task 7 组件，删除页面私有字号/断点/颜色。Step 3: `layout_audit.js` 在 1280/1366/1440/1920/390 五个宽度对本地 `pond-local.html`、`device-local.html` 及外壳跑一遍，结果 0。Step 4: 全绿。Step 5: commit `refactor(admin-web): 外壳与三系统迁移到设计底子，下线旧页面`。

**第一批发布**（Task 16 执行）。

## 第二批：其余全部页面

### Task 12: 后台其余页面迁移（分 5 组可并行，互不改同一文件）

每组：页面改用 Task 7 组件，删除私有字号/断点/颜色，长文本按 spec §6.3；`layout_audit.js` 五宽度为 0；现有测试保持通过；每组单独 commit `refactor(admin-web): <组名>迁移`。
- 12a 运营总览 + 组织与权限（公司管理、人员高级设置、后台登录账号）
- 12b 基地、新增网关接入、设备技术设置 6 页（网关、MQTT 接入、传感器、传感器采集配置、接入新传感器、采集程序升级）
- 12c 更多农事功能剩余子页（`FarmWorkspace` 内全部保留页签）
- 12d 生产质量（检测档案、待审批）、AI 与控制（建议审核）、数据治理 4 页
- 12e 系统 4 页（系统安全事件、系统健康、备份恢复与外部对接、系统审计）+ 大屏亮/暗两套令牌（`screen-*.css` / `platform-command.css` / `command-viewport.css`，1920 与 3840 宽审计为 0）

### Task 13: 小程序其余页面迁移（分 3 组）

- 13a 工作台、我的塘、照片、我的、登录、绑定手机、喂料、同步
- 13b 公司 / 管理 / 租户相关页（company/*, admin/*）
- 13c 报告、塘图、塘登记、设备、知识、PDF 合并、历史、批次、编辑、AI 点位
每组：改用 app.wxss 通用类，开发者工具编译通过，测试失败集合 ⊆ 现有 73；commit。

### Task 14: 文档与状态同步

- Modify: `docs/plans/REDESIGN_STATUS_20261118.md`（更正“未部署”，追加本计划进度）、`README`/运维文档中预警配置文件说明（`HUAI_FARM_ALERT_OA_FILE`、`HUAI_FARM_ALERT_SMS_FILE` 字段与示例占位）。commit `docs: 预警与界面改造状态`。

### Task 15: 全量验证与独立审查

- [ ] 后端全量 pytest 与 `ab-before.ids` 比对；前端 `tsc -b`/vitest/build；小程序测试。
- [ ] `layout_audit.js` 对全部后台页面五宽度汇总报告为 0。
- [ ] 独立只读审查 agent（Explore）按 spec 与本计划审查全部改动，修复 High/Critical。

### Task 16: 发布与实测（每批各一次）

- [ ] 按 `docs/DEPLOYMENT.md` 10.4 的顺序执行（2026-11-19 最终审查后更正）：生产备份；停旧 evaluate、等旧 outbox 发完再停旧 notifications；副本试跑后执行 `005`；新 release（API + worker 同目录）；`huahai-iot-admin`、`huahai-farm-evaluate`、`huahai-farm-notifications`、`huahai-farm-quality-reports`（含全部 `@` 实例）加 drop-in 指向新 release；两层 nginx 白名单加 `deploy/nginx/farm-alerts-v2-routes.conf`；前端增量上传 + 切 index.html；小程序上传开发版（版本 `0.4.0-rc.<日期>`）。
- [ ] 回退演练命令写入部署记录（`.local/field-deploy-20261107/阿里云部署.md`）。
- [ ] 浏览器实测：用户登录后逐个点击预警列表、提醒设置、塘总览、设备中心、人员及第二批全部页面的按钮；测试数据用测试塘，结束后清理。
