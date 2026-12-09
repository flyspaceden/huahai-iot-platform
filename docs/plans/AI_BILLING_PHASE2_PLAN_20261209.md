# AI 收费系统第二期（开通与额度）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让“开通”和“每周额度”真正起作用：平台核定面积、公司按塘和地块开通、每周额度与加量、优惠活动、没开通或额度用完时 AI 功能暂停或降级（由三档总开关控制，上线时是“只记账”）。

**Architecture:** 规则和账全部在 `billing` 区的 plpgsql 接口函数里（照第一期：`SECURITY DEFINER`、运行角色无表权限、令牌分记账 / 管理）；收费服务（8096）只做 HTTP 外壳；各后台进程通过计量包装拿到“拒绝”后走各自已有的降级；8081 在用户点按钮时预查，并给平台后台和公司页面提供路由；admin-web 加平台四栏和公司“AI 会员”页。小程序在另一个仓库，另有计划 `AI_BILLING_PHASE2_MINIAPP_PLAN_20261209.md`。

**Tech Stack:** Python 3.11 / FastAPI / psycopg 3 / PostgreSQL 16 plpgsql；React 19 + TypeScript + Vitest。**不新增任何依赖。**

**Spec:** `docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md`（下称“设计”）；页面样稿 `docs/plans/mockups/ai-billing-phase2-20261209.html`；总设计 `docs/plans/AI_BILLING_DESIGN_20261208.md`；第一期接口说明 `docs/plans/AI_BILLING_API_CONTRACT_20261208.md`。

## Global Constraints

- 第一期的约定全部保留：收费服务连不上、超时、出错一律当作放行；用量先留本地再补报；`authorize` / `usage` 只认记账令牌，管理函数只认管理令牌；操作人取登录用户，页面传来的名字不接受。
- 金额一律用**分**存整数（`*_fen bigint`）；点数用 `numeric`；1 点 = 1 分钱模型成本。
- 时间分界一律按 `Asia/Shanghai`；一周从周一 0 点到下周一 0 点。
- 涉及钱、权益、额度的写入在同一个数据库事务里，重复请求只生效一次。
- 页面上不出现 token、点数、“这次消耗多少”；公司侧只显示百分比和“周一 0 点重置”。
- 给页面的拒绝用 **HTTP 402**，原因码 `AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED`；**不用 403**。
- 总开关三档：`METER_ONLY`（上线默认）→ `OBSERVE` → `ENFORCE`。`METER_ONLY` 下对外行为必须和第一期完全一样。
- 仓库是公开的：提交里不能有密钥、令牌、真实服务器地址、真人姓名；示例文件只写占位符。
- 每个任务按 `docs/operations/release-tiers.md` 判 L0 / L1 / L2 并写进提交说明。`sql/`、`deploy/`、鉴权代码都是 L2：合并、执行迁移、改 nginx、部署前都要用户当次同意。本计划只到“本地做完、验证通过”为止。
- 不要过度测试：每个任务只写能证明主流程、钱和权限安全的少量用例；本地只跑本任务相关的测试文件。
- 提交信息用 `type(scope): 摘要`，末尾加 `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`。

## Review Focus

1. **一张订单生效两次**（平台连点“确认到账”、网络重试）→ 只生效一次，权益和收款各只有一份。Task 2 `test_confirm_is_idempotent`。
2. **同一次调用补报两遍**（本地留存重发）→ 额度只扣一次。Task 3 `test_usage_replay_charges_once`。
3. **周中有塘到期** → 当周基础额度不往下掉，百分比不跳变；公司一个有效权益都没有时不显示百分比。Task 3 `test_base_never_drops_within_week`。
4. **收费服务停掉时用户点拍照识别** → 预查放行，任务照常建。Task 7 `test_precheck_fails_open`。
5. **“被拒绝”被当成故障**（重试、换后备模型、记失败次数）→ 拍照识别任务以专门原因结束，不调后备模型。Task 6 `test_kb_denied_no_fallback`。

## 本期不做

微信支付、微信和短信提醒（第三期）；经营看板（第四期）；免费体验额度、重置券、优惠码、推荐返利（设计 8.7）；作物分类和面积单位收紧（设计已砍）；说明书识别进程接计量。

## 查实的现状（main 5a0584b）

- `billing.authorize` 固定回 `{"allowed":true,"mode":"METER_ONLY","reason":null}`，`ON CONFLICT DO NOTHING`；表上有 `authorizations_decision_check (decision = 'ALLOW')` 和 `authorizations_mode_check (mode = 'METER_ONLY')`（`sql/baseline/next/110_billing_core.sql:147-148`）。
- 错误用消息文本带码：`RAISE EXCEPTION 'HUAI_REASON:BILLING_…'`；`store.py` 的 `_REASONS` 只认 `UNAUTHORIZED` 401、`SCOPE_FORBIDDEN` 403、`REQUEST_INVALID` 422，其余一律 503。
- `billing._caller(p_token text, p_admin boolean)` 要求令牌种类和 `p_admin` 完全一致，没有“两种都行”的写法。
- `usage_records`、`model_prices`、`change_log` 有只追加触发器（不能 UPDATE / DELETE）。
- `metered_transport`（`src/huahai_billing/meter.py:234-254`）拿到 `prepared[1]`（Decision）后不看；`koi_score_worker.py:250` 丢弃 `call.begin()` 的返回值。
- 拍照识别和塘图识别：`on_attempt_started()`（任务标“已开始”）在调模型那一层之前执行（`kb_recognition_provider.py:315-331`）。
- 8081 的收费客户端是管理令牌那一个（`production.py:165`，`timeout=10.0`），经 `create_admin_app(..., billing_client=...)` 传入；`install_farm_routes(app, service=farm_service)` 在 `src/huahai_iot_admin/api.py:2258`。
- 公司侧路由：`run(request, org, callback, write=False, status=200, …)`，回调拿到 `Tx`；`fail(code, message, status)` 可以回任意状态码；`Tx.is_company_permission_owner()` 判最高权限（平台超管也返回 True）。
- 只限最高权限的权限码（`OWNER_ONLY`）不在 `permission_items.py` 的可分配清单里。
- 塘和地块都在 `farm.production_units`（`unit_type` ∈ POND / COOP / FIELD / OTHER，`area_value`、`area_unit`、`status`）；公司类型 `iot.organizations.business_type` ∈ AQUACULTURE / KOI。8081 这边直接读它的先例：`src/huahai_iot_admin/screen_ponds.py:108`。
- admin-web：`src/billing/BillingPage.tsx:9-10` 的 `TabKey` / `TABS`；`billing.api.ts` 的 `BillingTransport` 只有 `read` 和 `write(…,'PUT',…)`；`src/api/http.ts:70` 的中文报错放行名单里已有 `billing`。
- 迁移编号 110–112 已用，本期用 113–115。

## 共用约定

### A. 档位、原因码、状态

| 名称 | 取值 |
|---|---|
| 总开关 `mode` | `METER_ONLY` / `OBSERVE` / `ENFORCE` |
| 拒绝原因 `reason` | `NOT_ENTITLED`（从没开通过）/ `EXPIRED`（开通过，已到期）/ `QUOTA_EXHAUSTED` |
| 给页面的 402 原因码 | `AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED` |
| 公司会员状态 `status` | `NONE` / `TRIAL` / `GIFT` / `ACTIVE` / `EXPIRING` / `EXPIRED`（规则见 B） |
| 订单种类 `kind` | `OPEN` / `RENEW` / `ADD_OBJECT` / `ADDON` |
| 订单状态 | `PENDING` / `ACTIVE` / `CANCELLED` / `REFUNDED` / `PARTIALLY_REFUNDED` |
| 周期 `cycle` | `MONTH` / `YEAR` |
| 权益来源 `source` | `PAID` / `GIFT` / `TRIAL` |
| 优惠活动代码 | `FIRST_ORDER` / `ALL_OBJECTS` / `AREA_TIER` |
| 计费类别代码（种子） | `VEGETABLE`（1 亩）/ `ORCHARD`（5 亩）/ `FISH`（1 亩）/ `KOI`（100 平方米） |
| 面积单位 | `MU`（亩）/ `SQM`（平方米）/ `HA`（公顷）；类别的单元单位只有 `MU` / `SQM` |

新增的 SQL 错误码（`HUAI_REASON:` 后面的部分）和 HTTP 状态，`store.py` 的 `_REASONS` 要加上：`BILLING_NOT_FOUND` 404、`BILLING_CONFLICT` 409（版本不符、状态不允许、已有待确认订单）、`BILLING_NOT_VERIFIED` 409（所选对象没核定）。

### B. 算法（Task 1–3 的测试用这些数）

- **单元数** `billing._units(p_area numeric, p_area_unit text, p_size numeric, p_measure text) RETURNS integer`：换成类别单位后除以单元大小，`greatest(1, ceil(round(x, 6)))`。1 亩 = 2000/3 平方米，1 公顷 = 15 亩。例：`(5.2,'MU',1,'MU')=6`、`(150,'SQM',100,'SQM')=2`、`(3,'MU',5,'MU')=1`、`(0.1,'HA',1,'MU')=2`。
- **每单元每周额度默认值** = `monthly_price_fen × COST_CAP_RATIO × 12 ÷ 52`。例：1000 分、0.2 → 46.1538；49000 分 → 2261.5385。保存类别时请求里不带这一项就自动算。
- **到期日** `billing._end_date(p_from date, p_months integer, p_anchor integer) RETURNS date`：`p_from` 所在月加 `p_months` 个月，日取 `least(p_anchor, 当月最后一天)`；到期时刻 = `(到期日 + 1)::timestamp AT TIME ZONE 'Asia/Shanghai'`。新开时 `p_from` = 今天的北京日期、`p_anchor` = 今天是几号，并记在 `tenants.anchor_day`；续费时 `p_from` = 上一期的到期日。例：`('2026-12-08',1,8)='2027-01-08'`；`('2026-01-31',1,31)='2026-02-28'`；`('2026-02-28',1,31)='2026-03-31'`。赠送和试用按天：到期日 = 今天 + N 天。
- **原价** = Σ(单元数 × 类别月价) × 收费月数；`MONTH` 收 1 管 1，`YEAR` 收 `ANNUAL_PAID_MONTHS`（默认 10）管 12。例：16 单元 + 10 单元、1000 分：月付 26000 分，年付 260000 分。
- **加塘补差** = round(该对象 单元数 × 月价 × 当前这一期的收费月数 × 剩余天数 ÷ 这一期总天数)；剩余天数 = ceil((到期时刻 − 现在) ÷ 1 天)。例：年付、还剩 100 天、全期 365 天、10 单元 1000 分 → 27397 分。公司已有“还没开始的下一期”时，再加上该对象在下一期的整期原价。付费期已结束时不能建、不能确认（`BILLING_CONFLICT`）。
- **付费期从哪天起**：`RENEW` 接在 `tenants.paid_until` 后面（已过期则从确认那一刻）；`OPEN` 从确认那一刻，但如果所选对象此刻全部有有效权益（赠送或试用），从其中最早的到期时刻开始。
- **优惠**（只对 `OPEN` / `RENEW`）：`FIRST_ORDER` = 公司没有任何生效过的 `OPEN` / `RENEW` 订单，减 `原价 × (1 − 折扣)`；`ALL_OBJECTS` = 所选对象包含公司全部已核定对象，减 `原价 × (1 − 折扣)`；`AREA_TIER` = 总单元数 > 门槛，减 `原价 × (超出单元数 ÷ 总单元数) × (1 − 折扣)`。只取启用、在有效期内、减得最多的一个；四舍五入到分。应付 = 原价 − 优惠。
- **本周基础额度** = 此刻有效权益按对象去重（同一对象取 `单元数 × 每单元每周额度` 最大的一条）后加总；写进每周账时 `greatest(已有, 新算)`，一周之内只增不减。**本周总额度** = 基础 + 本周追加。**已用** = `used_points − reset_baseline`。**百分比** = 总额度 > 0 时 `least(100, floor(已用 × 100 ÷ 总额度))`；没有有效权益时为 `null`。
- **一次调用的点数** = `cost_yuan × 100 × 类别倍率 × 功能倍率`。类别倍率取调用带的对象在**调用发生时**有效权益上的倍率最大值；没带对象或对象都没有权益时取公司当时所有有效权益的最大值；公司当时没有任何有效权益 → 不扣。只有 `payer = 'TENANT'`、`outcome = 'SUCCEEDED'`、成本非空的才扣，算进调用发生时间所在的那一周。
- **公司会员状态**：此刻有 `PAID` 的有效权益 → `ACTIVE`（付费期 7 天内到期则 `EXPIRING`）；否则有 `TRIAL` 的 → `TRIAL`；有 `GIFT` 的 → `GIFT`；一个有效的都没有但以前有过 → `EXPIRED`；从没有过 → `NONE`。`expires_at`：有付费期时是 `tenants.paid_until`，只有赠送或试用时是这些权益里最早的到期时刻；`days_left` = ceil((expires_at − 现在) ÷ 1 天)。页面在 `days_left ≤ 7` 时一律显示“还有 N 天到期”（付费、赠送、试用都一样）。
- **改类别参数什么时候生效**：`admin_category_save` 的请求带 `apply_now`（默认 `false`）。`false` → 只影响之后新建的权益；`true` → 同时把这个类别此刻有效的权益上的 `weekly_points_per_unit` 和 `multiplier` 改成新值（月价不改，已经付过钱）。
- **加量包**：点数 = 本周基础额度 × 档位；价格 = round(Σ(有效权益的 单元数 × 月价，按对象去重) × 12 ÷ 52 × 档位 × 加价系数)。当周有效，订单最晚保留到当周周日 24 点。
- **第一次用完自动送**：记用量后如果已用 ≥ 总额度、`tenants.first_exhaust_bonus_at` 为空、开关开着 → 同一事务里追加 `基础额度 × 比例`（默认 0.5），写 `first_exhaust_bonus_at`，记一条活动名称为“第一次用完自动送”的赠送。

### C. 参数（`billing.settings`，种子值）

`ENFORCEMENT_MODE`=`"METER_ONLY"`、`COST_CAP_RATIO`=`0.2`、`ANNUAL_PAID_MONTHS`=`10`、`WARN_RATIO`=`0.8`、`ORDER_HOLD_DAYS`=`7`、`TRIAL`=`{"enabled":false,"days":30,"quota_ratio":1}`、`ADDON`=`{"tiers":[0.5,1],"markup":1.5}`、`FIRST_EXHAUST_BONUS`=`{"enabled":true,"ratio":0.5}`。

类别种子（总设计 8.1 的估算值，未定价，`METER_ONLY` 下不起作用）：`VEGETABLE` 600 分 ×1、`ORCHARD` 1500 分 ×1、`FISH` 1000 分 ×1、`KOI` 49000 分 ×10。三个优惠活动种子都 `enabled=false`，折扣 `0.9` / `0.95` / `0.8`（`AREA_TIER` 门槛 100）。

### D. 收费服务的新接口（8096）

所有新 SQL 接口函数都是 `billing.<名字>(p_token text, …) RETURNS jsonb`，系统代码取调用方登记的 `system_code`。

| HTTP | SQL 函数 | 令牌 | 请求 → 应答 |
|---|---|---|---|
| `POST /v1/authorize`（改） | `authorize(p_token, p_request)` | 记账 | 请求不变 → `{"allowed","mode","reason","denied_objects":[…]}`；`OBSERVE` 下 `allowed=true` 并多一项 `"would_deny":原因或null` |
| `POST /v1/check` | `check(p_token, p_request)` | 都行 | `{system,feature,tenant_id,object_ids}` → 同上，不写任何表 |
| `POST /v1/usage`（改） | `record_usage(p_token, p_request)` | 记账 | 请求、应答不变 |
| `GET /v1/tenants/{tenant_id}/quota` | `tenant_quota(p_token, p_tenant)` | 都行 | `{"mode","status","expires_at","days_left","percent","warn","resets_at","entitled_object_ids":[…],"bonus_notice":bool}` |
| `GET /v1/admin/settings` · `PUT /v1/admin/settings/{key}` | `admin_settings` · `admin_setting_save(p_token,p_key,p_request)` | 管理 | `{"value","reason","actor"}`；改 `ENFORCEMENT_MODE` 必须带 `reason` |
| `GET /v1/admin/categories` · `PUT …/{code}` | `admin_categories` · `admin_category_save(p_token,p_code,p_request)` | 管理 | `{name,unit_size,unit_measure,monthly_price_fen,multiplier,weekly_points_per_unit?,enabled,apply_now?,expected_version,actor}` |
| `GET /v1/admin/promotions` · `PUT …/{code}` | `admin_promotions` · `admin_promotion_save(p_token,p_code,p_request)` | 管理 | `{name,discount_ratio,threshold_units?,starts_at?,ends_at?,enabled,expected_version,actor}` |
| `GET /v1/admin/tenants/{t}/objects` · `PUT …/objects/{object_id}` | `admin_objects(p_token,p_tenant)` · `admin_object_save(p_token,p_tenant,p_object,p_request)` | 管理 | `{display_name,category_code,area_value,area_unit,retired?,reason,expected_version,actor}` → 对象（含 `units`、`version`、`verified_at`） |
| `POST /v1/admin/tenants/{t}/quote` | `admin_quote(p_token,p_tenant,p_request)` | 管理 | `{kind,cycle?,object_ids?,addon_ratio?}` → `{"list_fen","discount_fen","promotion":{code,name}或null,"payable_fen","covers_from","covers_until","items":[{object_id,display_name,category_code,area_value,area_unit,units,unit_price_fen,subtotal_fen}]}` |
| `POST /v1/admin/tenants/{t}/orders` | `admin_order_create(p_token,p_tenant,p_request)` | 管理 | 报价请求 + `{command_id,actor,actor_kind:"COMPANY"|"PLATFORM"}` → 订单 |
| `GET /v1/admin/orders?tenant_id&status` | `admin_orders(p_token,p_filter)` | 管理 | → `{"items":[订单]}` |
| `POST /v1/admin/orders/{id}/confirm` | `admin_order_confirm(p_token,p_order,p_request)` | 管理 | `{paid_fen?,reason?,actor}`；`paid_fen` 和应付不同时必须带 `reason` |
| `POST /v1/admin/orders/{id}/cancel` | `admin_order_cancel(p_token,p_order,p_request)` | 管理 | `{reason?,actor,actor_kind}` |
| `POST /v1/admin/orders/{id}/refund` | `admin_order_refund(p_token,p_order,p_request)` | 管理 | `{amount_fen,ends_at?,drop_object_ids?,reason,actor}` |
| `POST /v1/admin/grants` | `admin_grant(p_token,p_request)` | 管理 | `{scope:"TENANT"|"ALL_ACTIVE",tenant_id?,kind:"OBJECT_DAYS"|"WEEK_POINTS"|"WEEK_RATIO"|"EXTEND_DAYS"|"RESET",object_ids?,days?,points?,ratio?,campaign,reason,actor,command_id}` → `{"affected":n,"batch_id"}` |
| `GET /v1/admin/tenants` · `GET /v1/admin/tenants/{t}` | `admin_tenants(p_token)` · `admin_tenant(p_token,p_tenant)` | 管理 | 列表每行：`{tenant_id,status,expires_at,entitled_objects,verified_objects,percent,pending_orders:[订单],unverified_hint:false}`；单家多 `entitlements`、`orders`、`grants` |
| `GET /v1/admin/watchlist?days` | `admin_watchlist(p_token,p_filter)` | 管理 | `{"would_deny":[{tenant_id,feature_code,reason,count}],"projection":[{tenant_id,percent}]}` |

订单对象的字段：`{order_id,order_no,tenant_id,kind,cycle,status,list_fen,discount_fen,promotion_name,payable_fen,paid_fen,covers_from,covers_until,hold_until,addon_ratio,created_by_kind,created_at,confirmed_at,items:[…]}`。

### E. 8081 的新路由

平台管理员（前缀 `/api/iot/admin/v1`，都要平台超管；写入要 CSRF 和幂等头，照 `billing_admin.py` 现有两个 PUT）：`/billing/settings`、`/billing/settings/{key}`、`/billing/categories[/{code}]`、`/billing/promotions[/{code}]`、`/billing/tenants`、`/billing/tenants/{organization_id}`、`/billing/tenants/{organization_id}/objects[/{unit_id}]`、`/billing/tenants/{organization_id}/quote`、`/billing/tenants/{organization_id}/orders`、`/billing/orders`、`/billing/orders/{order_id}/confirm|cancel|refund`、`/billing/grants`、`/billing/watchlist`。

公司用户（前缀 `/api/iot/farm/v1/organizations/{organization_id}`）：

| 路由 | 谁 | 应答 `data` |
|---|---|---|
| `GET /ai-membership` | 公司成员 | `{status,expires_at,days_left,percent,warn,resets_at,bonus_notice,entitled_count,can_manage,pending_orders:[订单]}` |
| `GET /ai-membership/objects` | 最高权限 | `{"items":[{unit_id,name,unit_type,verified,category_code,category_name,area_value,area_unit,units,monthly_fen,entitled,entitled_until}]}` |
| `POST /ai-membership/quote` | 最高权限 | 同 D 的报价 |
| `GET /ai-membership/orders` · `POST /ai-membership/orders` · `POST /ai-membership/orders/{order_id}/cancel` | 最高权限 | 订单 |

### F. 照着做的先例

- 迁移和回退的写法、角色和授权、测试夹具：`sql/baseline/next/110_billing_core.sql`、`rollback/110_billing_core_down.sql`、`tests/billing/billing_pg.py`（`billing_db`、`apply`、`register`、`as_service`）、`tests/billing/test_billing_110_postgres.py`。
- 8081 平台路由：`src/huahai_iot_admin/billing_admin.py` 的 `forward()`、`require_platform`、`actor()`；测试 `tests/admin/test_billing_admin_api.py` 的 `FakeBilling`。
- 公司侧路由模块：`src/huahai_iot_farm/ai_report_company_api.py`；拍照识别 `kb_recognition_api.py` + `kb_recognition_service.py`。
- 网页：`admin-web/src/billing/`（`setBillingTransport`、演示数据、`billing.test.tsx` 的 `serve()`）；公司侧页面 `CompanySettingsPage.tsx`（怎么拿公司、怎么判最高权限）。
- 命令：`scripts/dev/live_test_db.sh up && uv run --frozen pytest <文件> -q`；`cd admin-web && npx tsc -b --pretty false && VITE_ADMIN_MODE=demo npx vitest run <文件>`。

## 任务总览与并行

| 任务 | 内容 | 依赖 | 分档 |
|---|---|---|---|
| 1 | 迁移 113：全部新表、参数、类别、优惠活动 | — | L2 |
| 2 | 迁移 114：面积核定、报价、订单、赠送、试用、公司总览 | 1 | L2 |
| 3 | 迁移 115：放行、预查、扣额度、额度查询、观察清单 | 2 | L2 |
| 4 | 收费服务 HTTP 层和 store | 3 | L2 |
| 5 | 客户端和计量包装认得“拒绝” | 3 | L1 |
| 6 | 后台进程 5 个调用点的降级 | 5 | L1 |
| 7 | 8081 用户点按钮时的预查（402） | 5 | L1 |
| 8 | 8081 平台管理路由 | 4 | L2 |
| 9 | 8081 公司侧“AI 会员”路由 | 4、7 | L2 |
| 10 | AI 分析报告的查看条件 | 7 | L2 |
| 11 | 网页：价格与参数、面积核定 | 8 | L1 |
| 12 | 网页：公司会员、观察清单 | 11 | L1 |
| 13 | 网页：公司侧“AI 会员”页 | 9 | L1 |
| 14 | 部署资产和文档 | 8、9 | L2 |
| 15 | 整链验证 | 全部 | — |

可并行（文件不重叠）：4 与 5；6 与 7 与 8；9 与 10 与 11；12 与 13 与 14。1→2→3 必须顺序做。

---

### Task 1: 迁移 113 —— 新表、参数、类别、优惠活动

**Files:**
- Create: `sql/baseline/next/113_billing_entitlement_tables.sql`、`sql/baseline/next/rollback/113_billing_entitlement_tables_down.sql`
- Test: `tests/billing/test_billing_113_postgres.py`

**Interfaces:**
- Consumes: 110 的 `billing._caller`、`_text` / `_int` / `_num`、`change_log`。
- Produces（后面的任务按这些名字用）：
  - 表 `billing.settings(setting_key, value jsonb, updated_by, updated_at)`、`categories(system_code, category_code, name, unit_size, unit_measure, monthly_price_fen, multiplier, weekly_points_per_unit, enabled, version, updated_by, updated_at)`、`promotions(system_code, promotion_code, name, discount_ratio, threshold_units, starts_at, ends_at, enabled, version, updated_by, updated_at)`、`objects(system_code, tenant_id, object_id, display_name, category_code, area_value, area_unit, units, status ∈ VERIFIED/RETIRED, version, verified_by, verified_at)`、`object_log`、`tenants(system_code, tenant_id, paid_from, paid_until, cycle, anchor_day, trial_used, first_exhaust_bonus_at)`、`entitlements(entitlement_id, system_code, tenant_id, object_id, starts_at, ends_at, source, order_id, grant_id, category_code, units, monthly_price_fen, weekly_points_per_unit, multiplier, revoked_at, created_at)`、`orders`、`order_items`、`payments`、`refunds`（字段见共用约定 D 的订单对象，另有 `command_id` 唯一、`created_by`、`confirmed_by`、`adjust_reason`、`addon_week`）、`grants(grant_id, batch_id, system_code, tenant_id, kind, campaign, reason, actor, payload jsonb, command_id, created_at)`、`week_ledger(system_code, tenant_id, week_start date, base_points, used_points, reset_baseline)`、`week_extras(extra_id, system_code, tenant_id, week_start, points, source ∈ ADDON/GIFT/FIRST_EXHAUST, order_id, grant_id, created_at)`。
  - `authorizations`：两条 CHECK 换成 `decision IN ('ALLOW','DENY')`、`mode IN ('METER_ONLY','OBSERVE','ENFORCE')`；加 `would_deny text`、`denied_objects text[]`。
  - `usage_records`：加 `category_code text`、`category_multiplier numeric(8,3)`、`points numeric(16,6)`、`charged boolean NOT NULL DEFAULT false`、`week_start date`。
  - `change_log.entity` 允许 `SETTING`、`CATEGORY`、`PROMOTION`、`OBJECT`。
  - 函数 `billing._caller_any(p_token text) RETURNS billing.callers`（令牌有效即可，不看种类）、`billing._units(...)`、`billing._setting(p_key text) RETURNS jsonb`、`billing.admin_settings`、`admin_setting_save`、`admin_categories`、`admin_category_save`、`admin_promotions`、`admin_promotion_save`。

**改动**
- 照 110 的头注释、`BEGIN; SET LOCAL lock_timeout…; COMMIT;`、末尾“所有表和函数归 `huahai_owner`、`REVOKE ALL FROM PUBLIC`、只把接口函数 `GRANT EXECUTE` 给 `huahai_billing_service`”的循环。前置检查：`to_regclass('billing.usage_records')` 不存在就 `RAISE … ERRCODE '55000'`。可重复执行。
- 种子按共用约定 C。`admin_category_save`、`admin_promotion_save` 用 `expected_version` 做乐观锁，不符 → `BILLING_CONFLICT`；每次保存写 `change_log`。
- `admin_setting_save`：键不在种子清单里 → `BILLING_REQUEST_INVALID`；`ENFORCEMENT_MODE` 只收三个值且必须带 `reason`。
- 回退：收费区里已有订单、权益、赠送任一行时拒绝执行（照 110 回退的数据保护）；否则删新表、新函数、新列，把两条 CHECK 恢复成 110 的写法（表里已有 `DENY` 行时拒绝）。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_113_postgres.py`：
  - `test_units_examples`：共用约定 B 的四个例子。
  - `test_seed_and_runtime_role`：三档开关种子为 `METER_ONLY`；4 个类别、3 个优惠活动；`as_service` 后直接 `SELECT billing.settings` 被拒，`admin_settings` 用管理令牌能读、用记账令牌报 `BILLING_SCOPE_FORBIDDEN`。
  - `test_category_save_computes_weekly_points_and_versions`：存 `FISH` 月价 1000 不带每周额度 → 46.1538（四位小数比较）；用旧版本号再存 → `BILLING_CONFLICT`。
  - `test_mode_change_requires_reason`。
  - `test_authorizations_accept_deny`：直接插一行 `decision='DENY', mode='ENFORCE'` 成功。
  - `test_rollback_restores_110`：回退后 `authorizations_decision_check` 的定义回到 `decision = 'ALLOW'`，新表不存在；重跑 113 成功。
- [ ] **Step 2: 跑测试确认失败** — `scripts/dev/live_test_db.sh up && uv run --frozen pytest tests/billing/test_billing_113_postgres.py -q`
- [ ] **Step 3: 写迁移和回退脚本**
- [ ] **Step 4: 跑测试确认通过**，再跑 `uv run --frozen pytest tests/billing/test_billing_110_postgres.py -q` 确认第一期没坏。
- [ ] **Step 5: Commit** — `feat(billing): 113 开通与额度的表、参数、类别、优惠活动`

### Task 2: 迁移 114 —— 面积核定、报价、订单、赠送、试用

**Files:**
- Create: `sql/baseline/next/114_billing_membership.sql`、`sql/baseline/next/rollback/114_billing_membership_down.sql`
- Test: `tests/billing/test_billing_114_postgres.py`

**Interfaces:**
- Consumes: Task 1 的全部表和 `_units`、`_setting`。
- Produces: `billing._end_date(...)`、`billing._week_start(p_at timestamptz) RETURNS date`、`billing._active_entitlements(p_system text, p_tenant text, p_at timestamptz)`（返回按对象去重后的有效权益行）、`billing._base_points(p_system, p_tenant, p_at) RETURNS numeric`、`billing._ledger(p_system, p_tenant, p_week date) RETURNS billing.week_ledger`（没有就建，并把 `base_points` 抬到 `greatest`）、以及共用约定 D 里的 `admin_objects`、`admin_object_save`、`admin_quote`、`admin_order_create`、`admin_orders`、`admin_order_confirm`、`admin_order_cancel`、`admin_order_refund`、`admin_grant`、`admin_tenants`、`admin_tenant`。

**改动**
- `admin_object_save`：算 `units`；写 `object_log`；`retired=true` 把状态改成 `RETIRED`（已有权益不动）。类别没启用 → `BILLING_REQUEST_INVALID`。试用：`TRIAL.enabled` 且 `tenants.trial_used` 为假时，第一次有对象核定通过就给这家公司此刻所有已核定对象建 `TRIAL` 权益（`weekly_points_per_unit × quota_ratio` 记在权益上），并置 `trial_used`；试用期内再核定通过的对象补一条到同一天结束的试用权益。
- `admin_quote` / `admin_order_create`：按共用约定 B。所选对象必须都是 `VERIFIED`，否则 `BILLING_NOT_VERIFIED`。同一家公司已有 `PENDING` 的 `OPEN` / `RENEW` / `ADD_OBJECT` 订单时再建这三种 → `BILLING_CONFLICT`（`ADDON` 不受限）。`command_id` 重复时返回原订单。`hold_until` = 现在 + `ORDER_HOLD_DAYS` 天；`ADDON` 取当周周日 24 点和它的较小者。
- 过期自动取消不用定时任务：`admin_orders`、`admin_tenants`、`admin_tenant`、`admin_quote`、`admin_order_create`、`admin_order_confirm` 开头先把这家公司（或全部）`hold_until < now()` 的 `PENDING` 订单改成 `CANCELLED`。
- `admin_order_confirm`：`SELECT … FOR UPDATE` 锁订单；已 `ACTIVE` → 原样返回；`CANCELLED` → `BILLING_CONFLICT`。一个事务里：改状态、写 `payments`、按订单明细写 `PAID` 权益（快照类别、单元数、单价、每周额度、倍率）、更新 `tenants`；`ADD_OBJECT` 的权益到 `tenants.paid_until` 结束；`ADDON` 写 `week_extras`。锁顺序固定为 订单 → `tenants` → `week_ledger`。
- `admin_order_refund`：写 `refunds`（累计不超过实收）；只调整这张订单产生的权益（`ends_at` 提前，或撤销 `drop_object_ids`）；状态改 `REFUNDED` 或 `PARTIALLY_REFUNDED`。
- `admin_grant`：`OBJECT_DAYS`（给指定已核定对象建 `GIFT` 权益，N 天）、`WEEK_POINTS` / `WEEK_RATIO`（写 `week_extras`，来源 `GIFT`）、`EXTEND_DAYS`（所有有效权益 `ends_at` 加 N 天，`tenants.paid_until` 同步）、`RESET`（`reset_baseline = used_points`）。`scope='ALL_ACTIVE'` 对所有此刻有有效权益的公司各做一遍，各记一条 `grants`，共用 `batch_id`。`campaign`、`reason` 必填；`command_id` 重复时不重做。
- `admin_tenants` 的 `percent` 用共用约定 B；`entitled_objects` 是此刻有有效权益的对象数。
- 回退：删本迁移的函数；不删表（表属 113）。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_114_postgres.py`（每个用例自己核定对象、建订单）：
  - `test_end_date_examples`：共用约定 B 的三个例子。
  - `test_quote_month_and_year`：16 + 10 单元 `FISH` → 26000 / 260000。
  - `test_unverified_object_cannot_be_ordered` → `BILLING_NOT_VERIFIED`。
  - `test_confirm_is_idempotent`：确认两次 → `payments` 1 行、每个对象 1 条 `PAID` 权益。
  - `test_renew_chains_and_keeps_anchor`：1 月 31 日开通月付 → 2 月 28 日 24 点；续一个月 → 3 月 31 日 24 点（用 `SET LOCAL` 不方便改时钟时，直接改 `tenants` / 权益的时间来造场景）。
  - `test_add_object_prorata`：造“全期 365 天、还剩 100 天”的年付 → 27397；付费期已结束时建加塘订单 → `BILLING_CONFLICT`。
  - `test_best_single_promotion`：同时启用 `FIRST_ORDER` 0.9 和 `ALL_OBJECTS` 0.95，首单且全选 → 只减 10%，`promotion.code='FIRST_ORDER'`；第二张订单不再有首单优惠。
  - `test_open_during_gift_starts_after_gift`：对象先有赠送到某天 → `OPEN` 的 `covers_from` 等于赠送到期时刻。
  - `test_batch_reset_and_extend`：两家有权益、一家没有 → `affected=2`，各一条 `grants`、同一个 `batch_id`。
  - `test_trial_starts_on_first_verification`：打开试用、`quota_ratio` 0.5 → 权益来源 `TRIAL`、额度减半；第二次核定不再开新试用。
  - `test_category_apply_now_updates_active_entitlements`：改 `FISH` 的每周额度并带 `apply_now=true` → 已有的有效权益跟着变；不带 → 不变。
  - `test_pending_order_expires_lazily`：把 `hold_until` 改到过去，读订单列表 → `CANCELLED`。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 写迁移和回退脚本**
- [ ] **Step 4: 跑测试确认通过**（113、110 的测试一并跑）
- [ ] **Step 5: Commit** — `feat(billing): 114 面积核定、订单、赠送与试用`

### Task 3: 迁移 115 —— 放行、预查、扣额度、额度查询

**Files:**
- Create: `sql/baseline/next/115_billing_enforcement.sql`、`sql/baseline/next/rollback/115_billing_enforcement_down.sql`
- Test: `tests/billing/test_billing_115_postgres.py`

**Interfaces:**
- Consumes: Task 2 的 `_active_entitlements`、`_base_points`、`_ledger`、`_week_start`。
- Produces: `billing._decide(p_system text, p_feature text, p_tenant text, p_objects text[], p_at timestamptz, OUT reason text, OUT denied_objects text[])`（只算不写）；替换后的 `billing.authorize`、`billing.record_usage`；新的 `billing.check`、`billing.tenant_quota`、`billing.admin_watchlist`。

**改动**
- `_decide`（设计 6.1）：功能 `payer='PLATFORM'` → 放行；带对象 → 每个对象都要有有效权益，否则原因取 `EXPIRED`（该对象有过权益）或 `NOT_ENTITLED`，`denied_objects` 列出没过的；没带对象 → 公司有任一有效权益；再比 已用 < 总额度，否则 `QUOTA_EXHAUSTED`。`tenant_id` 为空的调用一律放行。
- `authorize`：`METER_ONLY` → 和第一期逐字相同的应答加 `"denied_objects":[]`，不调 `_decide`。`OBSERVE` → 放行，`would_deny` 记 `_decide` 的原因。`ENFORCE` → 按 `_decide`。写入改成 `ON CONFLICT … DO UPDATE SET decision, mode, reason, would_deny, denied_objects`（同一个调用编号重试时重新判断）。
- `check`：`_caller_any`；同样的判断，不写表；`METER_ONLY` 和 `OBSERVE` 都回 `allowed=true`。
- `record_usage`：在原有逻辑之后按共用约定 B 算点数、写 `category_code` / `category_multiplier` / `points` / `charged` / `week_start`，`charged` 时给 `_ledger` 加 `used_points`（`FOR UPDATE` 锁那一行），再做“第一次用完自动送”。因为 `usage_records` 只追加，这些列必须在 `INSERT` 时一次写好；`ON CONFLICT DO NOTHING` 没插入时不扣。三档都扣（没有权益的公司自然不扣）。
- `tenant_quota`：`_caller_any`；字段见共用约定 D；`warn` = 百分比 ≥ `WARN_RATIO × 100`；`resets_at` = 下周一 0 点；`bonus_notice` = `first_exhaust_bonus_at` 落在本周。只读，不建每周账。
- `admin_watchlist`：`would_deny` 取最近 N 天 `authorizations.would_deny IS NOT NULL` 的分组计数；`projection` 给没有有效权益的公司算“上周扣不到的点数会占多少”：上周该公司 `payer='TENANT'`、成功、有成本的调用 `Σ(cost_yuan × 100 × 功能倍率 × 类别倍率)` ÷ Σ(该公司已核定对象的 `单元数 × 类别每周额度`)，类别倍率取该公司已核定对象类别的最大值。
- 回退：把 `authorize`、`record_usage` 恢复成 110 的原文；删其余新函数。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_115_postgres.py`：
  - `test_meter_only_matches_phase1`：没有任何权益的公司 → `allowed=true, mode='METER_ONLY', reason=null`。
  - `test_observe_records_would_deny`：`OBSERVE` 下没开通的对象 → 放行，行上 `would_deny='NOT_ENTITLED'`。
  - `test_enforce_denies_unentitled_and_lists_objects`：两个对象一个开通 → `allowed=false, reason='NOT_ENTITLED', denied_objects=[没开通的那个]`；权益过期后 → `EXPIRED`；`payer='PLATFORM'` 的功能照常放行。
  - `test_objectless_call_needs_any_entitlement`。
  - `test_usage_replay_charges_once`：同一个调用编号报两遍 → `used_points` 只加一次。
  - `test_points_use_highest_multiplier`：`FISH`（×1）和 `KOI`（×10）都开通，调用不带对象、成本 0.01 元 → 10 点。
  - `test_quota_exhausted_then_reset_then_addon`：把额度用满 → `QUOTA_EXHAUSTED`；`RESET` 后放行；再用满、确认一张 `ADDON` 订单后放行。
  - `test_base_never_drops_within_week`：两个对象开通并用掉一半，周中撤销其中一个 → `tenant_quota.percent` 不变；公司权益全部到期 → `percent` 为 `null`、`status='EXPIRED'`。
  - `test_first_exhaust_bonus_once`：第一次用满后自动多出 50%、`bonus_notice=true`、紧接着的 `authorize` 放行；再次用满被拒，没有第二次赠送。
  - `test_late_usage_goes_to_its_own_week`：`occurred_at` 在上周 → 记到上周的账。
  - `test_retry_recomputes_decision`：被拒后开通，同一个调用编号再 `authorize` → 放行，行被更新。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 写迁移和回退脚本**
- [ ] **Step 4: 跑测试确认通过** — `uv run --frozen pytest tests/billing -q`（第一期的 store、端到端测试也要过）
- [ ] **Step 5: Commit** — `feat(billing): 115 放行规则、每周额度与观察清单`

### Task 4: 收费服务 HTTP 层

**Files:**
- Modify: `src/huahai_billing/app.py`、`src/huahai_billing/store.py`
- Test: `tests/billing/test_billing_app.py`、`tests/billing/test_billing_store_postgres.py`

**Interfaces:**
- Consumes: Task 1–3 的 SQL 函数。
- Produces: 共用约定 D 的全部 HTTP 路由；`PostgresBillingStore` 每个 SQL 函数一个同名方法（`check`、`tenant_quota`、`settings`、`setting_save`、`categories`、`category_save`、`promotions`、`promotion_save`、`objects`、`object_save`、`quote`、`order_create`、`orders`、`order_confirm`、`order_cancel`、`order_refund`、`grant`、`tenants`、`tenant`、`watchlist`）。

**改动**
- 请求体照现有 `_Body`（`extra="forbid", strict=True`）；金额字段是整数；路径参数的格式限制照现有 `model_code` 的写法（`tenant_id`、`object_id` 用 `^[A-Za-z0-9_-]{1,64}$`，订单号用 UUID）。
- `store._REASONS` 加 `NOT_FOUND` 404、`CONFLICT` 409、`NOT_VERIFIED` 409；`_CONTRACT` 加上新接口函数的签名（启动自检）。
- 鉴权不变：中间件只验令牌格式，种类由 SQL 判断。

- [ ] **Step 1: 写失败测试**：`test_billing_app.py` 用假 store 验 `POST /v1/check`、`GET /v1/tenants/{id}/quota`、`POST /v1/admin/orders/{id}/confirm` 的转发和 409 映射；`test_billing_store_postgres.py` 加一条真库用例：管理令牌核定对象 → 建单 → 确认 → 记账令牌 `tenant_quota` 得到 `status='ACTIVE'`；记账令牌调 `order_confirm` → 403。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/billing/test_billing_app.py tests/billing/test_billing_store_postgres.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: Commit** — `feat(billing): 收费服务开放开通与额度接口`

### Task 5: 客户端和计量包装认得“拒绝”

**Files:**
- Modify: `src/huahai_billing/client.py`、`src/huahai_billing/meter.py`
- Test: `tests/billing/test_billing_client.py`、`tests/billing/test_billing_meter.py`、`tests/billing_fakes.py`

**Interfaces:**
- Produces:
  - `Decision(allowed: bool, mode: str, reason: str | None, reachable: bool, denied_objects: tuple[str, ...] = ())`。
  - `BillingClient.check(*, feature: str, tenant_id: str | None, object_ids: Sequence[str], timeout: float | None = None) -> Decision`（永不抛错；连不上、非 200、形状不对都回“放行、`reachable=False`”）。
  - `BillingClient.quota(tenant_id: str, *, timeout: float | None = None) -> dict | None`（拿不到回 `None`）。
  - `class BillingDenied(Exception)`，属性 `reason: str`、`denied_objects: tuple[str, ...]`（定义在 `meter.py`）。
  - `meter.check(feature: str, *, tenant_id: str | None, object_ids: Sequence[str] = ()) -> Decision`（没配置客户端时回 `_UNMETERED`）。
  - `metered_transport`：`prepared[1].allowed` 为假时**不调模型**，抛 `BillingDenied`，不报用量。`Call.begin(model)` 的返回值不变，调用方自己看。
  - `tests/billing_fakes.py` 的 `Recorder` 加 `deny: str | None = None`（设了就让 `authorize` / `check` 回拒绝）。

**改动**
- `authorize` 的应答校验放宽：允许多出 `denied_objects`（字符串列表）和 `would_deny`；缺 `denied_objects` 时当空。
- `check` 用自己的超时（默认沿用客户端的；8081 传 1.5 秒），失败计入熔断的规则和 `authorize` 一样。

- [ ] **Step 1: 写失败测试**：客户端——服务回 `{"allowed":false,"mode":"ENFORCE","reason":"QUOTA_EXHAUSTED","denied_objects":[]}` → `Decision.allowed is False`；服务不可达 → `check` 回放行且 `reachable is False`。计量包装——`Recorder(deny="NOT_ENTITLED")` 时 `metered_transport` 抛 `BillingDenied`、底层 transport 调用次数为 0、`reports` 为空；不设 `deny` 时行为和现在一样。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/billing/test_billing_client.py tests/billing/test_billing_meter.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: Commit** — `feat(billing): 客户端和计量包装处理拒绝`

### Task 6: 后台进程调用点的降级

**Files:**
- Modify: `src/huahai_iot_farm/koi_summary.py`、`quality_report_llm.py`（或 `quality_report_worker.py`）、`lab_dispatch_sender.py`、`kb_recognition_worker.py`、`koi_score_worker.py`
- Test: 各模块现有测试文件里各加 1 条（`tests/farm/` 下对应的 `test_koi_summary*`、`test_quality_report*`、`test_lab_dispatch*`、`test_kb_recognition*worker*`、`test_koi_score*worker*`）

**Interfaces:**
- Consumes: Task 5 的 `BillingDenied`、`meter.check`、`Recorder(deny=…)`。

**改动**（设计 6.4 的表；每处只改“被拒绝”这一条路，别的失败处理不动）
- 锦鲤每日摘要：`BillingDenied` → 和现有失败一样用规则文字，不记为模型故障。
- 质量报告 AI 解读：`BillingDenied` → 报告照常出，解读状态记为新的原因 `AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED`（沿用现有 `_failure(...)` 的结构，状态用 `REJECTED`），页面据此显示提示。
- 检测报告识别：`BillingDenied` → 只做本地文字提取（现有降级），`call.reject()`。
- 拍照识别：在把任务标“已开始”**之前**调 `meter.check("KB_RECOGNITION", tenant_id=…, object_ids=…)`；被拒就把任务按“没有开始”结束，原因码同上，不调后备模型。调模型时万一又被拒（`BillingDenied`）也走同一条结束路径。
- 锦鲤评分：`call.begin(model_version)` 的返回值 `allowed` 为假 → 不评分，`_failed` 用原因码同上，不算 `SCORER_ERROR`。
- 平台承担的三个功能（给保险公司的报告、塘图、说明书）不改。

- [ ] **Step 1: 写失败测试**：每个模块 1 条“被拒绝时走降级”的用例；拍照识别那条是 `test_kb_denied_no_fallback`：任务以 `AI_NOT_ENTITLED` 结束、模型传输层调用 0 次、没有后备模型的调用。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/farm/<上述文件> -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: Commit** — `feat(farm): AI 功能被拒绝时按各自方式降级`

### Task 7: 8081 用户点按钮时的预查

**Files:**
- Create: `src/huahai_iot_farm/ai_gate.py`
- Modify: `src/huahai_iot_farm/service.py`（`FarmService` 加属性 `ai_gate`）、`src/huahai_iot_admin/api.py`（建 `farm_service` 处把 `billing_client` 交给它）、`src/huahai_iot_farm/kb_recognition_service.py`（`create_job`、`retry_job`）、`src/huahai_iot_farm/koi_scores.py`（`request`）
- Test: `tests/farm/test_ai_gate.py`

**Interfaces:**
- Consumes: Task 5 的 `BillingClient.check` / `quota`。
- Produces:
  ```python
  class AiGate:
      def __init__(self, client: "BillingClient | None") -> None: ...
      def require(self, feature: str, tenant_id: str, object_ids: Sequence[str] = ()) -> None: ...
      def quota(self, tenant_id: str) -> dict | None: ...
      def admin(self, method: str, path: str, *, query=None, body=None) -> dict: ...
  ```
  `require` 被拒时 `raise FarmError(code, message, 402)`：`NOT_ENTITLED` → `AI_NOT_ENTITLED`“这口塘还没开通 AI 会员”（没带对象时“公司还没开通 AI 会员”；对象是地块时“这个地块还没开通 AI 会员”）；`EXPIRED` → `AI_EXPIRED`“AI 会员已到期”；`QUOTA_EXHAUSTED` → `AI_QUOTA_EXHAUSTED`“本周 AI 额度已用完，周一 0 点重置”。客户端为 `None`、服务不可达 → 什么都不做（放行）。`admin` 在客户端为 `None` 时 `raise FarmError("BILLING_UNAVAILABLE", "收费服务暂时不可用", 503)`，`BillingError` 409 / 404 / 422 原样带出原因码和状态，其余 503。

**改动**
- `create_job` / `retry_job`：校验通过、写库之前调 `service.ai_gate.require("KB_RECOGNITION", str(tx.org), [str(body.unit_id)] if body.unit_id else [])`。
- `koi_scores.request`：`require("KOI_SCORING", str(tx.org), [str(fish["unit_id"])] if fish["unit_id"] else [])`。
- `check` 用 1.5 秒超时。

- [ ] **Step 1: 写失败测试** `tests/farm/test_ai_gate.py`：假客户端回拒绝 → `FarmError.status == 402`、`code == "AI_QUOTA_EXHAUSTED"`；`test_precheck_fails_open`：客户端为 `None`、以及 `check` 回 `reachable=False` → 不抛；`create_job` 在被拒时没有写任何任务行（用现有拍照识别测试的夹具，1 条）。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/farm/test_ai_gate.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**，并跑拍照识别、锦鲤评分各自现有的接口测试文件
- [ ] **Step 5: Commit** — `feat(farm): 提交拍照识别和评分前先查 AI 会员`

### Task 8: 8081 平台管理路由

**Files:**
- Modify: `src/huahai_iot_admin/billing_admin.py`
- Create: `src/huahai_iot_admin/billing_units.py`
- Test: `tests/admin/test_billing_admin_api.py`

**Interfaces:**
- Consumes: Task 4 的 HTTP 接口（经 `BillingClient.admin`）。
- Produces: 共用约定 E 的平台路由；`billing_units.list_company_units(connection_factory, organization_id) -> list[dict]`（`unit_id, name, unit_type, area_value, area_unit, status, business_type`），`install_billing_routes(..., list_company_units=None)` 多收这一个依赖。

**改动**
- 每条路由照现有写法：`require_platform(request, principal, "billing.xxx")`；写入用 `write_dependency` + `idempotency_key(request)`，把幂等键当 `command_id`、`actor(principal)` 当 `actor`（`actor_kind="PLATFORM"`）一起转给收费服务；`record_event` 记审计。
- `forward()` 的错误映射加：`BillingError` 404 → `(404,"BILLING_NOT_FOUND","没有找到")`；409 → `(409, 原因码, 中文说明)`。
- `GET /billing/tenants/{organization_id}/objects`：用 `list_company_units` 读这家公司的全部单元（读法照 `screen_ponds.py:108`，要在这家公司的行级安全上下文里读），和收费服务的 `admin_objects` 按编号拼起来；每行带 `suggested_category`（KOI 公司的 POND → `KOI`，其他公司的 POND → `FISH`，其余为空）。`PUT …/objects/{unit_id}` 先确认这个单元属于这家公司，再把农事库里的名字作为 `display_name` 交给收费服务。
- `GET /billing/tenants`：收费服务的列表 + 用现有的公司名来源补名字；补一栏 `unverified_count`（这家公司 `ACTIVE` 的 POND / FIELD 单元里还没核定的个数）。
- `POST /billing/tenants/{organization_id}/orders` 支持 `confirm=true`（平台代办：建单后立刻确认）。

- [ ] **Step 1: 写失败测试**（`FakeBilling` 记调用）：公司管理员调 `PUT /billing/settings/ENFORCEMENT_MODE` → 403；平台超管调 → 转发的 `body["actor"]` 是登录用户、不是页面传的；`POST /billing/orders/{id}/confirm` 缺幂等头 → 428；收费服务回 409 → 页面得到 409 和原因码；`PUT …/objects/{unit_id}` 用别家公司的单元 → 404。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/admin/test_billing_admin_api.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: Commit** — `feat(admin): 平台后台的 AI 会员管理接口`

### Task 9: 8081 公司侧“AI 会员”路由

**Files:**
- Create: `src/huahai_iot_farm/ai_membership_api.py`
- Modify: `src/huahai_iot_farm/api.py`（注册）、`src/huahai_iot_farm/permissions.py`（`route_permission` 认得 `ai-membership`，返回 `None`）
- Test: `tests/farm/test_ai_membership_api.py`

**Interfaces:**
- Consumes: Task 7 的 `AiGate.quota` / `admin`；`Tx.is_company_permission_owner()`。
- Produces: `install_ai_membership(router, run, service)` 和共用约定 E 的公司路由。

**改动**
- `GET /ai-membership`：任何公司成员；`can_manage = tx.is_company_permission_owner()`；数据来自 `ai_gate.quota`（拿不到时回 `status=None` 加 `unavailable=true`，页面显示“暂时看不到”，不报错）；`can_manage` 为真时再带 `pending_orders`。**不返回点数。**
- 其余五条先判 `tx.is_company_permission_owner()`，否则 `fail("SCOPE_FORBIDDEN", "只有公司最高权限可以办理 AI 会员", 403)`。
- `GET /ai-membership/objects`：读这家公司 `ACTIVE` 的 POND / FIELD 单元（在 `Tx` 里读，天然只有本公司），拼上收费服务的核定结果和权益；没核定的 `verified=false`、不带价格。
- `POST /ai-membership/orders`：`actor = tx.actor["user_id"]`、`actor_kind="COMPANY"`，`command_id` 取请求体里的 `client_command_id`；`object_ids` 必须都是本公司的单元，否则 404。
- `POST …/orders/{order_id}/cancel`：先确认订单属于本公司且是 `PENDING`。
- 不加新的权限码：设计第 12 节要的“只给最高权限”直接用最高权限判断实现，见“计划中的取舍”。

- [ ] **Step 1: 写失败测试**（假 `ai_gate`）：普通成员 `GET /ai-membership` → 200、`can_manage=false`、没有 `pending_orders`、应答里没有任何 `points` 字样；普通成员 `POST /ai-membership/orders` → 403；最高权限提交 → 转给收费服务的 `actor_kind="COMPANY"`、`tenant_id` 是路径里的公司；带别家公司的单元 → 404。
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/farm/test_ai_membership_api.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: Commit** — `feat(farm): 公司侧 AI 会员接口`

### Task 10: AI 分析报告的查看条件

**Files:**
- Modify: `src/huahai_iot_farm/ai_report_company_api.py`
- Test: `tests/farm/test_ai_report_company_api*.py`（现有文件加 2 条）

**Interfaces:**
- Consumes: Task 7 的 `AiGate.quota`（`entitled_object_ids`）；现有 `farm.company_ai_reports()`、`farm.company_ai_report_asset_station(uuid)`。

**改动**（设计第 10 节）
- 手动开关开着：和现在完全一样。
- 手动开关关着：向 `ai_gate.quota` 要已开通对象；拿不到（收费服务不可达）按“开着”处理；拿到了就只放行“涉及的塘和地块里至少有一个已开通”的报告，列表的 `enabled` 在至少有一份可见时为真。下载走的 `authorize_asset` 用同一个判断。
- 报告涉及哪些塘和地块，用现有报告数据里已有的范围字段判断；如果现有 SQL 函数在开关关着时不返回任何条目，就在 Python 里改用一条只读查询取“本公司的报告及其范围”，**不改 096 的 SQL 函数**（那样要动迁移，另议）。实现前先读 `096_ai_report_access.sql:220-320` 确认。
- 给保险公司的那份不动。

- [ ] **Step 1: 写失败测试**：开关关、公司有一个已开通的塘且报告涉及它 → 能看到；开关关、没有已开通对象 → 看不到（和现在一样）。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**（该文件现有用例全过）
- [ ] **Step 5: Commit** — `feat(farm): 有开通的塘或地块即可查看公司版 AI 分析报告`

### Task 11: 网页 —— 价格与参数、面积核定

**Files:**
- Create: `admin-web/src/billing/membership.api.ts`、`admin-web/src/billing/ParamsTab.tsx`、`admin-web/src/billing/ObjectsTab.tsx`、`admin-web/src/billing/membership.test.tsx`
- Modify: `admin-web/src/billing/BillingPage.tsx`（`TabKey`、`TABS`、渲染分支）、`admin-web/src/billing/billing.api.ts`（`BillingTransport.write` 的方法放宽为 `'PUT' | 'POST'`，演示数据加新路径）、`admin-web/src/billing/billing.css`

**Interfaces:**
- Consumes: 共用约定 E 的平台路由。
- Produces（Task 12 接着用）：`membership.api.ts` 里的类型 `Mode`、`Category`、`Promotion`、`BillingObject`、`Order`、`TenantRow`，函数 `fetchSettings()`、`saveSetting(key, value, reason?)`、`fetchCategories()`、`saveCategory(code, payload)`、`fetchPromotions()`、`savePromotion(code, payload)`、`fetchObjects(orgId)`、`saveObject(orgId, unitId, payload)`、`fetchWatchlist(days)`，以及 `fenText(fen: number): string`（分 → “1,234.50 元”）。

**改动**（样稿“平台后台”视图的“价格与参数”“面积核定”两栏）
- `TABS` 变成：用量与成本、模型成本、功能、价格与参数、面积核定、公司会员、观察清单（后两栏 Task 12 填内容，本任务先放“稍后”占位以免两任务同改一处）。
- 价格与参数：总开关三档（换档弹窗必须填原因；换到“真拦截”时弹窗里先列出 `fetchWatchlist(7)` 的“过去 7 天会被拦的公司和次数”，确认后才发请求）；计费类别表（改价弹窗，每周额度留空则自动算；改了每周额度或倍率时要选“只对新购和续费生效”还是“立即对所有会员生效”，对应 `apply_now`）；参数卡片；优惠活动表；“第一次用完自动送”。金额输入用元，提交时换成分。
- 面积核定：选公司 → 表格每行一个塘或地块：名称、类型、公司自报、建议、类别下拉、核定面积、单位、单元数、状态；保存要填原因。
- 只用 `design/` 里的组件和 `tokens.css` 的变量，类名用 `billing-` 前缀。

- [ ] **Step 1: 写失败测试** `membership.test.tsx`（照 `billing.test.tsx` 的 `serve()`）：改类别月价 12.5 元 → `write` 收到 `monthly_price_fen: 1250`；换档不填原因 → 不发请求；核定页保存 → `PUT /billing/tenants/{org}/objects/{unit}` 带类别、面积、单位、原因；收费服务回 409 → 页面显示“内容已被别人改过，请刷新”。
- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/billing/membership.test.tsx`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试和类型检查** — `npx tsc -b --pretty false && VITE_ADMIN_MODE=demo npx vitest run src/billing`
- [ ] **Step 5: Commit** — `feat(admin-web): AI 会员的价格参数和面积核定`

### Task 12: 网页 —— 公司会员、观察清单

**Files:**
- Create: `admin-web/src/billing/TenantsTab.tsx`、`admin-web/src/billing/WatchTab.tsx`
- Modify: `admin-web/src/billing/membership.api.ts`、`admin-web/src/billing/BillingPage.tsx`（把两个占位换成真内容）、`admin-web/src/billing/membership.test.tsx`

**Interfaces:**
- Consumes: Task 11 的类型和 `fenText`；共用约定 E 的平台路由。
- Produces: `fetchTenants()`、`fetchTenant(orgId)`、`quote(orgId, payload)`、`createOrder(orgId, payload)`、`confirmOrder(id, payload)`、`cancelOrder(id, payload)`、`refundOrder(id, payload)`、`grant(payload)`。

**改动**（样稿“公司会员”“观察清单”两栏）
- 公司会员：顶部提示条（几张待确认、几家 7 天内到期、几家有未核定对象）；公司表（状态、到期、已开通 / 已核定、本周百分比、待办）；“确认到账”弹窗（默认实收 = 应付，改了必须填原因）；详情抽屉里：代办开通（选对象 + 月付 / 年付 → 报价 → 建单并确认）、赠送（对象若干天 / 本周额度）、重置、记退款；“对所有会员公司”的三个批量按钮（确认前显示影响几家）。赠送和批量都要填活动名称和原因。
- 观察清单：`would_deny` 表和“如果全部开通，上周会用掉百分之几”表。
- 公司名用页面已有的 `companyNames`。

- [ ] **Step 1: 写失败测试**：确认到账改了金额不填原因 → 不发请求；填了 → `POST /billing/orders/{id}/confirm` 带 `paid_fen`、`reason`；批量重置 → `POST /billing/grants` 带 `scope:"ALL_ACTIVE", kind:"RESET"` 和活动名称；列表里没有任何“点”字样的列。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试和类型检查**
- [ ] **Step 5: Commit** — `feat(admin-web): 公司会员管理和观察清单`

### Task 13: 网页 —— 公司侧“AI 会员”页

**Files:**
- Create: `admin-web/src/aiMembership/AiMembershipPage.tsx`、`aiMembership.api.ts`、`aiMembership.css`、`aiMembership.test.tsx`
- Modify: `admin-web/src/shell/AdminSidebar.tsx`（`AdminPage` 加 `'ai-membership'`、放进公司用的那组、加入 `farmSidePages`）、`admin-web/src/App.tsx`（`routeCode`、`pageCode`、两处渲染、几处页面清单）、`AdminSidebar.test.tsx`（入口清单的断言）

**Interfaces:**
- Consumes: 共用约定 E 的公司路由；`useFarmCompany()`、`client.organizationPath(id, path)`、`submit(client, path, body)`。

**改动**（样稿“小程序（公司）”视图的内容，电脑版排版）
- 总览：状态、到期日、百分比条和“周一 0 点重置”、80% 起提示“即将用完”、`bonus_notice` 时显示“已免费为你加量一次”；`days_left ≤ 7` 时显示“还有 N 天到期”。
- `can_manage` 为真才显示：开通 / 续费 / 加塘（勾选塘和地块，没核定的置灰显示“待平台核定”→ 报价含原价、优惠名称、应付 → 月付 / 年付 → 提交）、加量（两档）、我的申请（可撤回）。提交后显示“已提交，平台确认到账后生效”。
- 普通成员只看到总览和一句“开通、续费、加量由公司管理员办理”。
- 侧栏文字“AI 会员”；平台管理员不显示这一项（他们用平台那一页）。
- 网页里显示养殖质量报告“AI 解读”状态的地方（实施时用 `AI 解读` 搜出来）：解读原因是 `AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED` 时显示对应的一句话，不显示“AI 解读失败”。

- [ ] **Step 1: 写失败测试**：`can_manage=false` → 没有任何办理按钮；勾两个对象点报价 → 请求带这两个编号，页面显示应付金额；`percent=null` → 不显示百分比条；提交成功后列表出现“待确认到账”。
- [ ] **Step 2: 跑测试确认失败** — `VITE_ADMIN_MODE=demo npx vitest run src/aiMembership src/shell/AdminSidebar.test.tsx`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试、类型检查、`npm run build`**
- [ ] **Step 5: Commit** — `feat(admin-web): 公司侧 AI 会员页`

### Task 14: 部署资产和文档

**Files:**
- Modify: `deploy/nginx-admin-route-map.conf.example`、`deploy/farm/nginx-farm-route-map.conf.example`、`docs/DEPLOYMENT.md`（新增一章，接在第 20 章后）、`docs/plans/AI_BILLING_API_CONTRACT_20261208.md`（“第二期会变的地方”改成已实现的说明）、`docs/operations/release-tiers.md`（如有路径清单需要补）
- Test: `tests/billing/test_billing_deploy_assets.py`（加 1 条：两份路由样例里都有本期新增的路由）

**改动**
- 管理路由样例加共用约定 E 的平台路由（每条一行，照现有 `"~^GET:/api/iot/admin/v1/billing/models$" 1;` 的格式，UUID 段用现有的正则）；农事路由样例第一张表加 6 条公司路由。
- 部署章节：前提（第一期已上线）；备份；迁移顺序 113 → 114 → 115 和各自的核对语句；发布后端和网页；两层 nginx 各加哪些行；核对（`METER_ONLY` 下一次真实调用的应答和以前一样、平台页四栏能打开、公司页显示“未开通”）；回退顺序 115 → 114 → 113 和各自拒绝执行的条件；上线后的三步（填参数并核定 → 换“观察”→ 换“真拦截”），每换一档都要用户同意。不写任何真实地址和口令。
- 接口说明：补 `check`、`quota`、三档、原因码、`BillingDenied` 的处理要求，供以后别的系统接入。

- [ ] **Step 1: 写失败测试**
- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen pytest tests/billing/test_billing_deploy_assets.py -q`
- [ ] **Step 3: 改样例和文档**
- [ ] **Step 4: 跑测试确认通过**；按 `docs/operations/deploy-history.md` 文末的脱敏自查对新写的章节跑一遍
- [ ] **Step 5: Commit** — `docs(billing): 第二期部署步骤、路由样例和接口说明`

### Task 15: 整链验证

**Files:**
- Modify: `tests/billing/test_billing_end_to_end_postgres.py`（加 1 条）、本计划文末“验证记录”

- [ ] **Step 1: 端到端用例** `test_phase2_enforce_end_to_end`（真库、真收费服务进程、真客户端、假模型）：`METER_ONLY` 下调用成功 → 换 `ENFORCE` → 没开通的对象经 `metered_transport` 抛 `BillingDenied`、假模型没被调用 → 核定、建单、确认 → 同一操作成功，`tenant_quota.percent` 大于 0 → 停掉收费服务进程 → `check` 和调用都放行，用量进本地留存 → 重启后 `flush`，额度只扣一次。
- [ ] **Step 2: 全量回归** — `uv run --frozen pytest tests/billing -q`、`uv run --frozen pytest tests --ignore=tests/farm -q -p no:cacheprovider`、`uv run --frozen pytest tests/farm -q`、`cd admin-web && npm run typecheck && npm test && npm run build`、`uv run --frozen ruff check src tests`。和 main 上已知的失败对比，只报新增的。
- [ ] **Step 3: 本机手点**（本地库 + 本地 8081 + 网页开发服务）：平台页核定两口塘 → 公司页提交年付申请 → 平台确认到账 → 公司页显示已开通和百分比 → 换“真拦截”后，未开通的塘提交拍照识别得到 402 和中文提示。截图或记录结果。
- [ ] **Step 4: 把结果写进“验证记录”并提交** — `docs(billing): 第二期验证记录`

---

## 计划中的取舍

1. **没有新增权限码。** 设计第 12 节写的是新增一个只给最高权限的权限“管理 AI 会员”。现有代码里只限最高权限的权限码本来就不进可分配清单，效果和直接判断“是不是公司最高权限”一样，所以 Task 9 直接判断，省掉一个农事库迁移和运行账号的禁用清单改动。以后要把办理权下放给别人，再加权限码。
2. **过期申请不用定时任务取消**，在读和写订单的时候顺手取消（设计第 15 节留给实现者）。
3. **面积阶梯的折扣**在一张订单有多种类别时，按“超出的单元数占总单元数的比例”摊到原价上（设计没写混合类别怎么算）。
4. **百分比向下取整**，只有真的用完才显示 100%。
5. **三档下都扣额度**（设计写的是从“观察”档起）：没有权益的公司本来就不扣，有权益的公司在“只记账”档也能看到真实百分比，实现更简单。
6. **AI 分析报告的查看条件**（Task 10）不改现有 SQL 函数；如果读代码后发现必须改，停下来报告。
7. **类别和优惠活动的种子值**是总设计里的估算值，上线后由平台在后台改；`METER_ONLY` 下不起作用。

## 需要用户裁定 / 同意

- 合并到 main、执行迁移 113–115、改两层 nginx、部署、换档（观察、真拦截）——每一步当次同意。
- 设计第 14 节的待定项（价格、取整方式、试用、优惠折扣、页面名称、联系方式）都是后台参数或文案，不挡开工；页面名称暂用“AI 会员”，联系方式暂写“请联系平台”。

## 验证记录

### Task 15（2026-12-09，分支 `claude/billing-phase2`，基线 818bb4a，被验证的提交 9f0ba26 + 本任务）

**测试库**：全部在本机 Docker 里跑，没碰任何服务器。共用库 t12 没动：从它 `pg_dumpall` 复制出三个一次性容器——分支用一个、基线用一个、
走查用一个，用完都删了；跑分支时临时把本工作区 `.local/farm-dev` 的 DSN 指到副本，跑完改回。基线 818bb4a 在临时 `git worktree` 里跑。

**Step 1**：`tests/billing/test_billing_end_to_end_postgres.py` 新增 `test_phase2_enforce_end_to_end`，通过。这个用例要换总开关，还会留下订单和权益，
所以不碰共用测试库，在同一个本地实例里临时建一个空库（只装 110、113–115），用完连库删掉。（第一版直接提交进共用库，同库再跑时
113/114/115 里 4 个按全表计数的用例会失败，所以改成这样。）经过的步骤：只记账档下没开通的塘照常调用 → 换真拦截后经
`metered_transport` 抛 `BillingDenied(NOT_ENTITLED, [该塘])`，假模型调用次数不变，`check` 也回 `allowed=false` → 核定两口塘，只给一口
建年付单并确认 → 同一调用编号重来放行，`tenant_quota` 是 `ENFORCE / ACTIVE`、`entitled_object_ids` 只有这一口、`percent > 0`，库里已用点数
等于这次的成本 × 100；没买的那口仍被拒 → 停掉收费服务：`check` 回 `allowed=true, reachable=false`，调用照常完成，用量进本地留存（1 个文件）
→ 在同一端口重启、断路期拨过去后 `flush()` 补报 1 笔，已用点数只加一次；把同一份留存放回去再 `flush()`，服务端认出是同一调用，点数不变。
`pytest tests/billing -q` 在同一个库上连跑两遍都是 112 passed。

**Step 2**（Python 失败集合与基线逐条比对；Python 两条全量命令都加了 `--continue-on-collection-errors`，否则第一个收集错误就中止，
基线一样）：

| 命令 | 分支 | 基线 818bb4a | 结论 |
|---|---|---|---|
| `pytest tests/billing -q` | 112 passed | — | 通过 |
| `pytest tests --ignore=tests/farm -q -p no:cacheprovider` | 3606 passed / 17 failed / 9 收集错误 | 3552 passed / 17 failed / 9 收集错误 | 失败集合完全相同，没有新增（9 个收集错误是缺 numpy 和 `scripts` 模块的环境问题；17 条含 known_failures.txt 里的、`test_farm_deployment_assets.py` 的 2 条、`test_deploy_assets.py`） |
| `pytest tests/farm -q` | 4375 passed / 109 failed / 82 errors | 4350 passed / 104 failed / 82 errors | 基线有的失败分支都有；多出的 5 条都是本期新增的用例，见下 |
| `admin-web: npm run typecheck` | 0 错误 | 0 错误 | 通过 |
| `admin-web: npm test` | 2944 passed / 8 failed | 2923 passed / 11 failed | 分支的 8 条（`CommandScreen.aeration` 3 条、`ScreenDisabledEntries` 5 条）基线都有；两个文件单独跑时分支、基线都是同样 5 条失败，aeration 那 3 条只在整套高负载时超时 |
| `admin-web: npm run build:api` | 通过 | — | `npm run build` 本身要求先设 `VITE_ADMIN_MODE`（`validate-mode.mjs`），所以按 CI 用 `build:api` |
| `ruff check src tests` | 全库 2623 条（历史遗留） | — | 只看本期改动的 45 个 Python 文件：分支 176 条、基线同文件 175 条，新增 1 条：`tests/billing/test_billing_deploy_assets.py:54` E501（Task 14 引入，行长 112） |

`tests/farm` 多出的 5 条：`test_ai_report_096_postgres.py::test_116_picked_any_matches_096_picked_when_switch_on`、
`test_ai_report_company_postgres.py` 的两条 switch_off 用例（`farm.company_ai_reports_for_units` 不存在：t12 副本没执行 116）、
`test_kb_recognition_worker_postgres.py` 的 `test_kb_denied_no_fallback` / `test_kb_denied_during_call_does_not_fall_back`
（`farm.kb_recognition_claim` 不存在：整套跑时前面的用例改过库，同文件基线就有 16 条同样原因的失败）。在一个干净副本上补执行 116 后，
这三个文件单独跑 **42 passed**，所以都是测试库环境问题，不是代码问题。简报里提到的 `test_koi_summary.py` 两条，这次分支和基线整套跑都通过了。
`test_effective_permissions.py` 的 9 条端口断言、`test_farm_deployment_assets.py` 2 条：基线同样失败。

**Step 3 本机走查**（只用本机地址；没有起完整的 8081 + 登录，原因：公司侧“AI 会员”页和拍照识别在演示模式下不可用（页面写着“请使用在线管理模式”），
而在线模式要本地后台账号、会话和农事库登录，不在合理范围内。所以分两半做，两半都不是“在线模式下同一个浏览器里点完全程”）：

1. **公司侧 + 402：真接口，没有浏览器。** 真农事接口（`create_farm_app`，TestClient 走真实 HTTP，运行账号连本地副本库）+ 本机端口上的真收费服务
   （临时库）+ 8081 同款的管理令牌客户端 `AiGate`。一家新公司，两个基地各两口塘，用公司最高权限账号操作：
   公司页初始 `NONE`、无百分比 → 平台核定东平 1 号塘（1 亩，1 单元）、2 号塘（2 亩，2 单元），公司页对象列表里这两口是“已核定”
   → 公司报价年付：原价 30000 分（3 单元 × 1000 分 × 10 个月）、无优惠 → 公司提交申请，`PENDING`、`created_by_kind=COMPANY` → 平台确认到账
   （连点两次）→ `ACTIVE`、实收 30000 分、管到一年后 → 公司页 `ACTIVE`、还剩 366 天、百分比 0%、已开通 2 → 换真拦截：
   在未开通的西平 1 号塘提交拍照识别，回 **402 `AI_NOT_ENTITLED`“这口塘还没开通 AI 会员”**；在已开通的东平 1 号塘提交，201 `QUEUED`
   → 停掉收费服务：未开通的塘提交也是 201（故障即放行），公司页 `unavailable=true`。百分比大于 0 的显示由 Step 1 覆盖。
2. **平台侧页面：演示数据，用浏览器点。** `VITE_ADMIN_MODE=api VITE_FARM_LOCAL_TEST=true` 起开发服务，打开本机样张
   `access-local.html?mock=1&view=billing`（平台“AI 用量与成本”页，用内存演示数据）：面积核定选“示例锦鲤公司”，3 号池填 120 平方米 → 弹窗显示
   “养锦鲤 · 120 平方米 · 2 个单元”，必须填原因，保存后变“已核定”；公司会员页“确认到账”DEMO000001（年付、2 个对象、14700 元，实收默认等于应付），
   提示“已确认到账，实收 14,700.00 元”，待确认的申请消失；价格与参数页总开关从“只记账”换“真拦截”，弹窗列出过去 7 天会被拦的公司和次数并要求填原因，
   确认后显示“现在是‘真拦截’”。演示数据的小问题（只影响演示）：确认到账和核定以后，公司会员列表里的状态和“已开通 / 已核定”数没有跟着变（还是“未开通 0 / 0”）。

**需要裁定 / 注意**：
- Task 14 引入了 1 条 ruff E501（`tests/billing/test_billing_deploy_assets.py:54`），本任务没改别人的文件。
- 共用测试库 t12 没有执行 116；需要 116 的用例在 t12 上会失败，要先在测试库补执行 116 或者重建库。
