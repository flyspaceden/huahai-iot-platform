# AI 收费系统第一期（计量）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建一个独立的收费服务（只听本机、带接口），让 8 个模型调用点每次调用都记下“哪家公司、哪口塘、哪个功能、哪个模型、用了多少、成本多少”；本期只记账、全部放行，平台后台多一个“AI 用量与成本”页。

**Architecture:** 新代码包 `src/huahai_billing/`（服务端 + 客户端 + 计量包装），新数据库区 `billing`（表归 `huahai_owner`，服务角色只能执行指定函数），新进程 `huahai-billing`（FastAPI，127.0.0.1:8096）。调用点不各写各的：统一把“发请求给百炼”的那个 transport 包一层，业务身份由各调用点用一个 `with billing_call(...)` 交代。平台后台页面的请求照旧进 8081，由 8081 验登录和平台管理员身份后转问收费服务。

**Tech Stack:** Python 3.11、FastAPI 0.141、psycopg 3.3（每次请求新连接，不用连接池）、标准库 `urllib`（客户端）、PostgreSQL 16（plpgsql，SECURITY DEFINER）、React 19 + TypeScript + Vitest（admin-web）。**不新增任何依赖。**

**Spec:** `docs/plans/AI_BILLING_DESIGN_20261208.md`（第 6.3、6.4、6.5“扣点口径”、6.14、7、9 节是本期依据）。

## Global Constraints

- 工作目录 `huahai-iot-platform-llm-billing-20261208`，分支 `claude/llm-billing`。并行任务各开自己的 worktree 和子分支，禁止 `git stash`。
- 本期整体是 **L2**（动了 `sql/`、`deploy/`、`scripts/release/`、权限路由）。合并 main、执行迁移、改 nginx、上线，每一步都要用户当次同意。子代理不得执行这些动作，也不得连生产。
- 仓库是公开的：提交里不得出现任何密钥、令牌、口令、真实 IP、真人姓名。示例文件只写路径和占位。
- 不新增依赖；不改 `pyproject.toml` 的依赖段、`uv.lock`、任何锁文件。
- **收费服务出任何故障都不能影响原功能**：连不上、超时、返回错误、配置缺失，模型调用照常进行。计量代码里的异常一律吞掉并打日志，不向业务代码抛。
- 没配置 `HUAI_BILLING_URL` 的进程完全不计量（等同本期之前的行为），现有测试不受影响。
- 迁移编号 110、111、112。动手前先核对是否被占：`git fetch origin && git ls-tree --name-only origin/main sql/baseline/next/ | tail -5`；被占就三个一起顺延，并改本文件里的编号。
- 迁移写法照 `sql/baseline/next/101_planting_records.sql`：文件头说明、`BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'; … COMMIT;`、可重复执行、带 `rollback/NNN_*_down.sql`。迁移不创建可登录账号。
- 需要数据库的测试：先 `scripts/dev/live_test_db.sh up`；测试自己执行本期迁移（库已起好时新迁移不会自动应用）。**合并前必须真跑过，不能拿 skip 顶替。**
- 测试力度：只测主流程、权限和本文件“Review Focus”列的场景，不堆边角用例。
- 金额：数据库里用 `numeric`，单位元，成本保留 6 位小数；接口里金额以字符串传。单价单位是“元 / 百万 token”。
- 提交信息 `type(scope): 中文描述`，末尾带 `Co-Authored-By` 行。每个任务一个提交。
- 命令：后端 `uv run --frozen pytest <文件> -q`；前端 `cd admin-web && npx tsc -b --pretty false && VITE_ADMIN_MODE=demo npx vitest run <文件>`。

## Review Focus

1. **收费服务挂了或卡住时发起模型调用** → 模型调用照常完成；用量落到本地留存目录；服务恢复后补报且只算一次。测试在 Task 3（`test_report_spools_when_down_and_flush_replays_once`）和 Task 4（`test_metered_transport_never_blocks_model_call`）。
2. **同一笔用量报两次**（第一次其实成功了但回应丢了，之后又补报）→ 只记一行，第二次返回 `recorded=false` 和同样的成本。测试在 Task 1（`test_record_usage_is_idempotent`）。
3. **没登记成本的模型、没登记的功能** → 照样记一行，成本为空，不报错；后台“未登记”列表里看得到。测试在 Task 1（`test_unpriced_model_and_unknown_feature_are_recorded_with_null_cost`）。
4. **改价之后** → 旧用量保持旧单价和旧成本，新用量用新价；输入 token 正好等于分档上限时落在该档内。测试在 Task 1（`test_price_change_keeps_history_and_tier_boundary`）。
5. **模型回了但结果没被采用**（识别结果不合格、摘要文字被拒、报告解读被拒）→ 记为 `REJECTED`，成本照记；和“成功”分开统计。测试在 Task 4（`test_scope_reject_and_exception_after_response_report_rejected`）和 Task 5 各调用点。

---

## 本期不做

- 任何拦截、额度、会员、价格、面积核定、支付、看板（第二至四期）。`authorize` 本期永远放行。
- 查额度接口 `GET /v1/tenants/{公司}/quota`（第二期和额度一起做）。
- 点数。本期只记成本；倍率字段先存在功能表里，不参与计算。
- 检测报告识别带上塘编号（要改 `farm.lab_dispatch_pending()`，线上出口进程跑的还是 11-07 的旧代码，本期不碰它的数据库契约）。本期只记公司。
- 去掉拍照识别原有的 `farm.model_usage_records` 和环境变量里的单价。两份并存，钱的事以收费服务为准。
- 收费服务里存公司名、塘名。本期只存编号，页面上的公司名由后台网页用它已有的公司列表换出来。

## 查实的现状（代码 @6eac214，线上 2026-12-08 只读查看）

- 7 处大模型调用最终都走 `transport(endpoint, token, body, timeout)`，默认实现是 `huahai_iot_farm.pond_map_provider.bounded_https`（经受控代理；**明文 http 会被它拒绝**，所以收费客户端必须自己建不带代理的 opener）。说明书识别用的是另一份 `huahai_iot.vision_provider.bounded_https`。锦鲤评分是子进程，不走 HTTP。
- 5 个农事 provider 都在 `huahai_iot_farm/runtime.py` 的 `provider_options()` 里装配，构造时都接受 `transport=`。
- 流式调用（拍照识别、塘图）返回的字节不是普通 JSON，要用 `huahai_iot_farm.pond_map_stream.decode_bailian_sse(raw)` 解出带 `usage` 的字典。
- 用量现状：拍照识别完整（`farm.model_usage_records`）；AI 报告只有 token 总数；质量报告拿到又丢；锦鲤摘要、塘图、说明书、检测报告都没解析。
- `farm.koi_score_claim` 不返回鱼所在的池；`farm.koi_fish.unit_id` 是鱼当前的池。
- 农事各进程 `User=huahai-iot-admin`、`ProtectSystem=strict`，可写目录只有 `StateDirectory=huahai-iot-admin`（`/var/lib/huahai-iot-admin`）；锦鲤评分单元和说明书识别单元没有可写目录。所有单元都能连 127.0.0.1。
- 农事任务用线程池（2 个线程）按公司并发，计量代码必须线程安全。
- 后台接口的路由必须和 `deploy/nginx-admin-route-map.conf.example` 逐行一致（`tests/admin/test_phase6_deploy_assets.py:134`），所以收费路由要无条件注册；新路由段还要登记到 `src/huahai_iot_admin/permission_routes.py:27`。
- 发布不打包安装，线上靠 `PYTHONPATH=<release>/src`；新包放进 `src/` 即可。
- 线上：2 核，负载长期 2.2；拍照识别至今 12 次、全部 `qwen3.8-flash`，线上现用单价是输入 0.8、输出 2.7（元 / 百万 token）；AI 报告 0 份；检测报告识别 0 次模型调用（没有公司开启外发）；锦鲤评分 2 次，每次约 12 秒。
- 已占端口：5432、6030、6041、8080、8081、8082、8094、8883、10010、10011、18080、18081。本期用 **8096**。

## 共用约定

### A. 一次调用的唯一编号

`(system, feature, source_id, attempt, seq)`。`system` 本期恒为 `IOT`。`seq` 是同一个 `billing_call` 里第几次发请求，从 1 起。

| 功能代码 | 名称 | 谁出钱 | source_id | attempt | 涉及的塘 |
|---|---|---|---|---|---|
| `KB_RECOGNITION` | 知识库拍照 AI 识别 | TENANT | `job_id` | 任务的 `attempt_no`（1 或 2） | 任务的 `unit_id`，可空 |
| `QUALITY_REPORT_AI` | 养殖质量报告 AI 解读 | TENANT | `job_id` | 任务的 `attempts` | 快照里的 `scope.unit_ids` |
| `KOI_DAILY_SUMMARY` | 锦鲤每日摘要 | TENANT | `<unit_id>:<日期>:<12 位随机十六进制>` | 1 | 该池 |
| `LAB_DOCUMENT` | 检测报告识别 | TENANT | 出口的 `attempt_id` | 1 | 本期不带 |
| `KOI_SCORING` | 锦鲤品相评分 | TENANT | `score_id` | 1 | 鱼当前的池，可空 |
| `AI_REPORT_INSURER` | AI 分析报告（承保基地） | PLATFORM | `job_id` | 任务的 `attempts` | 报告涉及的全部单元 |
| `POND_MAP` | 塘口地图识别 | PLATFORM | `job_id` | 任务的 `attempts` | 无 |
| `SENSOR_DOCUMENT` | 传感器说明书识别 | PLATFORM | `job_id` | 任务的 `attempts` | 无 |

锦鲤摘要没有任务编号，而且在可重跑的事务里调用，同一池同一天可能真的调多次，每次都是真花钱，所以用随机尾巴让每次调用各算一笔。

### B. 结果四种

| outcome | 意思 | 谁决定 |
|---|---|---|
| `SUCCEEDED` | 模型回了，结果被采用 | `billing_call` 正常结束且没调 `reject()` |
| `REJECTED` | 模型回了，结果没被采用 | 调了 `call.reject()`，或拿到回应后 `with` 块里抛了异常 |
| `FAILED` | 确定没成（鉴权失败、被限流） | transport 抛的异常带 `code` 且以 `_AUTH_FAILED` / `_RATE_LIMITED` 结尾 |
| `UNKNOWN` | 不知道成没成（超时、断线） | transport 抛的其他异常 |

进程在调用途中被杀：只留下 `authorize` 那一行、没有用量行，后台按“未回报”单列。

### C. 收费服务接口（只听 127.0.0.1:8096，`Authorization: Bearer <令牌>`）

```
POST /v1/authorize
  请求 {"system","feature","source_id","attempt","seq","tenant_id"|null,"object_ids":[...],"model"}
  回应 {"allowed":true,"mode":"METER_ONLY","reason":null}

POST /v1/usage
  请求 上面全部字段 + {"outcome","input_tokens"|null,"image_tokens"|null,"output_tokens"|null,
                      "calls"|null,"images"|null,"seconds"|null,"occurred_at"|null}
  回应 {"recorded":true|false,"cost_yuan":"0.001234"|null,"priced":true|false}

GET  /v1/admin/models            → {"items":[模型…],"unregistered":[{"model_code","calls","last_seen"}]}
PUT  /v1/admin/models/{model_code}        请求 {"provider","meter_kind","display_name","tiers"?,"unit_price"?,"actor"}
GET  /v1/admin/features          → {"items":[功能…],"unregistered":[{"system","feature_code","calls","last_seen"}]}
PUT  /v1/admin/features/{system}/{feature_code}   请求 {"name","payer","multiplier","actor"}
GET  /v1/admin/usage/summary?from=YYYY-MM-DD&to=YYYY-MM-DD[&tenant_id&feature&model]
                                 → {"rows":[…],"unreported":[…],"truncated":false}
GET  /v1/admin/usage/records?from&to[&tenant_id&feature&model&limit&before]
                                 → {"items":[…],"next_before":"…"|null}
GET  /v1/health                  → {"ok":true}   （不要令牌，不碰数据库）
```

- 模型项：`{"model_code","provider","meter_kind","display_name","price":{"price_id","effective_from","tiers":[{"up_to_input_tokens":32000|null,"input":"0.8","output":"2.7"}],"unit_price":"0.05"|null}|null}`。
- `meter_kind`：`TOKEN`（用 `tiers`）、`CALL` / `IMAGE` / `SECOND`（用 `unit_price`，元每次 / 每张 / 每秒）。`PUT` 不带 `tiers` 和 `unit_price` 时不动价格；带了就新增一条从现在起生效的价格，旧价格不改。
- summary 的行固定按“北京时间的日 × 公司 × 功能 × 模型 × 结果 × 谁出钱”汇总：`{"day","tenant_id","feature_code","model_code","outcome","payer","calls","input_tokens","image_tokens","output_tokens","seconds","cost_yuan","unpriced_calls"}`，最多 5000 行，超了 `truncated=true`。`unreported` 是 15 分钟前已放行却没有用量的调用：`{"day","tenant_id","feature_code","model_code","calls"}`。日期范围最多 92 天。
- records 每页最多 200 条，按时间倒序，`before` 是上一页最后一条的 `created_at`。
- 错误：401 `BILLING_UNAUTHORIZED`（令牌不认识或已停用）；403 `BILLING_SCOPE_FORBIDDEN`（记账令牌调管理接口，或请求里的 `system` 和令牌登记的不一致）；422 `BILLING_REQUEST_INVALID`；503 `BILLING_UNAVAILABLE`（数据库不可用等，不透出内部信息）。错误体 `{"error":{"code":"…"}}`。
- 字段限制：`feature`、`system` 匹配 `^[A-Z][A-Z0-9_]{1,39}$`；`model`、`source_id` 匹配 `^[A-Za-z0-9_.:-]{1,128}$`；`tenant_id` 和 `object_ids` 的每项匹配 `^[A-Za-z0-9_-]{1,64}$`，`object_ids` 最多 200 个；`attempt`、`seq` 是 1–999 的整数；token 数、次数、张数是 0–10^10 的整数或空；`seconds` 是 0–86400 的数或空。

### D. 环境变量

| 进程 | 变量 | 说明 |
|---|---|---|
| 收费服务 | `HUAI_BILLING_POSTGRES_DSN_FILE`、`HUAI_BILLING_POSTGRES_PASSWORD_FILE` | 受保护文件；DSN 里的 `user` 必须是 `huahai_billing_login`，不许带口令 |
| 农事各进程、说明书识别、检测报告出口 | `HUAI_BILLING_URL` | 必须形如 `http://127.0.0.1:<端口>`；不设就不计量 |
| 同上 | `HUAI_BILLING_TOKEN_FILE` | 受保护文件，内容是 32–256 个不含空白的字符 |
| 同上 | `HUAI_BILLING_SPOOL_DIR` | 可选；本地留存目录，必须是绝对路径且进程可写 |
| 8081 | `HUAI_ADMIN_BILLING_URL`、`HUAI_ADMIN_BILLING_TOKEN_FILE` | 要么都设要么都不设；不设时收费页面的接口返回 503 |

### E. 仓库先例（照着做）

- 只听本机的小服务和它的客户端：`src/huahai_iot_admin/tdengine_read_proxy.py`，测试 `tests/admin/test_tdengine_read_proxy.py`。
- 受保护文件的检查项：`src/huahai_iot_farm/runtime.py:152` 的 `protected_file`。
- 平台管理员专用后台接口：`src/huahai_iot_admin/crop_admin.py` + `tests/admin/test_crop_admin_api.py`。
- 平台专用页面：`admin-web/src/crops/`，以及 `crops` 在 `AdminSidebar.tsx`、`companyContext.ts`、`App.tsx`、`access-local.tsx`、`api/http.ts`、`AdminSidebar.test.tsx` 里出现的每一处。
- 需要数据库的 SQL 测试：`tests/farm/test_planting_101_postgres.py`（每个用例一个事务、最后回滚）和 `tests/farm/test_kb_recognition_092_postgres.py:36-46`（证明迁移可重跑）。
- 新进程的部署章节：`docs/DEPLOYMENT.md` 第 17 章（锦鲤品相评分）。

## 任务总览与并行

| 任务 | 内容 | 依赖 | 可并行 |
|---|---|---|---|
| 1 | 迁移 110：`billing` 区、表、函数、初始数据 | — | 和 3 同时 |
| 2 | 收费服务进程（FastAPI） | 1 的函数签名（本文件已给） | 和 4、8 同时 |
| 3 | 客户端 `huahai_billing.client`（含本地留存） | — | 和 1 同时 |
| 4 | 计量包装 `huahai_billing.meter` | 3 | 和 2、8 同时 |
| 5 | 农事 5 个调用点接入（拍照识别、AI 报告、质量报告、锦鲤摘要、塘图） | 4 | 和 6、7、9 同时 |
| 6 | 检测报告出口、说明书识别接入 | 4 | 和 5、7、9 同时 |
| 7 | 迁移 112 + 锦鲤评分接入 | 4 | 和 5、6、9 同时 |
| 8 | 迁移 111：导入拍照识别历史 | 1 | 和 2、4 同时 |
| 9 | 8081 转发接口、权限登记、nginx 路由表 | 3 | 和 5、6、7 同时 |
| 10 | 后台网页“AI 用量与成本”页 | 9 的接口（本文件已给） | 和 9 同时 |
| 11 | 部署样例、发布脚本登记、部署文档、接口说明文档 | 2 | 和 5–10 同时 |
| 12 | 本地整条链路验证 + 最终审查 | 全部 | — |

文件归属（避免冲突）：`src/huahai_iot_farm/runtime.py` 只由任务 5 改；`src/huahai_iot_farm/lab_dispatch_sender.py`、`src/huahai_iot_admin/sensor_document*.py` 只由任务 6 改；`src/huahai_iot_farm/koi_score_worker.py` 只由任务 7 改；`src/huahai_iot_admin/api.py`、`production.py`、`permission_routes.py`、`deploy/nginx-admin-route-map.conf.example` 只由任务 9 改；`admin-web/` 只由任务 10 改；`deploy/`（除 nginx 路由表）、`scripts/`、`docs/DEPLOYMENT.md` 只由任务 11 改。

---

### Task 1: 迁移 110 —— billing 区、表、函数、初始数据

**Files:**
- Create: `sql/baseline/next/110_billing_core.sql`
- Create: `sql/baseline/next/rollback/110_billing_core_down.sql`
- Test: `tests/billing/billing_pg.py`（共用夹具）、`tests/billing/test_billing_110_postgres.py`
- 注意：`tests/` 下各目录都没有 `__init__.py`，测试之间按文件名直接导入（先例 `tests/farm/test_planting_101_postgres.py:9`），所以**本期新建的测试文件名在整个仓库里必须唯一**，一律带 `billing` 字样。

**Interfaces:**
- Produces（任务 2、8 依赖）：
  - 角色 `huahai_billing_service`（`NOLOGIN NOINHERIT NOBYPASSRLS`），对 `billing` 区只有 `USAGE` 和下列函数的 `EXECUTE`，没有任何表权限。
  - 函数（全部 `SECURITY DEFINER`、`SET search_path TO 'pg_catalog','pg_temp'`、属主 `huahai_owner`、`REVOKE ALL FROM PUBLIC`；第一个参数是令牌的 sha256 十六进制，函数内部据此认调用方）：
    - `billing.authorize(p_token text, p_request jsonb) RETURNS jsonb`
    - `billing.record_usage(p_token text, p_request jsonb) RETURNS jsonb`
    - `billing.admin_models(p_token text) RETURNS jsonb`
    - `billing.admin_model_save(p_token text, p_model_code text, p_request jsonb) RETURNS jsonb`
    - `billing.admin_features(p_token text) RETURNS jsonb`
    - `billing.admin_feature_save(p_token text, p_system text, p_feature text, p_request jsonb) RETURNS jsonb`
    - `billing.admin_usage_summary(p_token text, p_filter jsonb) RETURNS jsonb`
    - `billing.admin_usage_records(p_token text, p_filter jsonb) RETURNS jsonb`
    - `billing.register_caller(p_caller text, p_system text, p_scope text, p_token_sha256 text) RETURNS void`（不授权给任何角色，只有属主能调；已存在同名调用方时更新令牌并重新启用）
  - 返回值的形状就是“共用约定 C”里各接口的回应体。出错一律 `RAISE EXCEPTION 'HUAI_REASON:<码>'`，码取 `BILLING_UNAUTHORIZED`、`BILLING_SCOPE_FORBIDDEN`、`BILLING_REQUEST_INVALID`。
  - `tests/billing/billing_pg.py`：`OWNER_DSN_FILE`、`apply(connection, relative_sql_path)`（去掉文件里的 `BEGIN;` / `COMMIT;` 后执行）、`billing_db()` 夹具（没有 DSN 就 skip；断言库名 `huahai_farm_local_20261015`、主机 `127.0.0.1`；在事务里应用 110，产出连接，结束时回滚）、`register(connection, caller, scope) -> str`（登记调用方并返回令牌 sha256）、`as_service(connection)`（`SET LOCAL ROLE huahai_billing_service`）。

**表（列是必须有的；约束按“共用约定 C”的字段限制写 CHECK）**

| 表 | 列 |
|---|---|
| `billing.callers` | `caller_code` 主键、`system_code`、`scope`（`METER` / `ADMIN`）、`token_sha256` 唯一、`enabled` 默认 true、`created_at` |
| `billing.models` | `model_code` 主键、`provider`、`meter_kind`（`TOKEN` / `CALL` / `IMAGE` / `SECOND`）、`display_name`、`created_at`、`updated_at` |
| `billing.model_prices`（只追加） | `price_id` uuid 主键、`model_code` 外键、`effective_from`、`tiers` jsonb 可空、`unit_price` numeric 可空、`created_by`、`created_at`；`tiers` 和 `unit_price` 恰好一个非空 |
| `billing.features` | 主键 `(system_code, feature_code)`、`name`、`payer`（`TENANT` / `PLATFORM`）、`multiplier` numeric(8,3) 默认 1 且大于 0、`updated_by`、`updated_at` |
| `billing.change_log`（只追加） | `change_id` uuid 主键、`entity`（`MODEL` / `FEATURE`）、`entity_key`、`before` jsonb、`after` jsonb、`actor`、`created_at` |
| `billing.authorizations` | 主键 `(system_code, feature_code, source_id, attempt_no, seq)`、`tenant_id` 可空、`object_ids` text[]、`model_code`、`decision`（本期恒 `ALLOW`）、`mode`（本期恒 `METER_ONLY`）、`reason` 可空、`caller_code`、`created_at` |
| `billing.usage_records`（只追加） | `usage_id` uuid 主键、同上五列并 `UNIQUE`、`tenant_id`、`object_ids`、`model_code`、`outcome`、`input_tokens`、`image_tokens`、`output_tokens`、`calls`、`images`、`seconds` numeric(12,3)、`payer` 可空、`feature_multiplier` 可空、`price_id` 可空、`input_price`、`output_price`、`unit_price`、`cost_yuan` numeric(14,6) 可空、`occurred_at`、`caller_code`、`imported` 默认 false、`created_at` |

- 表都归 `huahai_owner`，`REVOKE ALL … FROM PUBLIC`，不开行级安全（这是平台级数据，服务角色本来就没有表权限）。
- **不引用 `farm` / `iot` 的任何对象**。只追加表的防改触发器在 `billing` 里自己建一个 `billing.reject_history_mutation()`，写法照 `sql/postgresql/farm/007_history_guards.sql:2-3`。
- 索引：`usage_records (occurred_at)`、`usage_records (tenant_id, occurred_at)`、`authorizations (created_at)`。

**行为**

- 每个函数第一步：按 `p_token` 找 `enabled` 的调用方，找不到 → `BILLING_UNAUTHORIZED`。`admin_*` 要求 `scope='ADMIN'`，否则 `BILLING_SCOPE_FORBIDDEN`。`authorize` / `record_usage` 两种 scope 都行，但请求里的 `system` 必须等于调用方登记的 `system_code`，否则 `BILLING_SCOPE_FORBIDDEN`。
- `authorize`：校验字段；插入 `authorizations`，主键冲突时什么都不做；返回 `{"allowed":true,"mode":"METER_ONLY","reason":null}`。
- `record_usage`：校验字段；`occurred_at` 为空或晚于现在则取现在；算成本；插入，唯一键冲突时不插；返回 `recorded`（这次是否新插入）、`cost_yuan`（已存在时返回已存那一行的）、`priced`。
- 算成本：取该模型 `effective_from <= occurred_at` 的最新一条价格。没有模型或没有价格 → 成本和各单价列都为空。
  - `TOKEN`：`tiers` 是按 `up_to_input_tokens` 升序的数组，最后一档为 `null`；选第一个 `up_to_input_tokens >= input_tokens` 或为 `null` 的档；`input_tokens` 为空时按 0 选档。`cost = round((coalesce(input_tokens,0) × input + coalesce(output_tokens,0) × output) / 1000000, 6)`。输入和输出 token 都为空时成本为空。
  - `CALL` / `IMAGE` / `SECOND`：`cost = round(unit_price × calls | images | seconds, 6)`，对应的量为空时成本为空。
- 记用量时把功能表当时的 `payer`、`multiplier` 抄进这一行；功能没登记则两列为空。
- `admin_model_save`：`tiers` 的结构不对（不是升序、最后一档不是 `null`、价格不在 0–100000）→ `BILLING_REQUEST_INVALID`；模型不存在则新建；带了价格就追加一条 `effective_from = 现在` 的价格；写一条 `change_log`。`admin_feature_save` 同理。
- `admin_models` / `admin_features` 的 `unregistered`：用量里出现过、但登记表里没有（模型还包括“登记了但没有任何价格”）的代码，带次数和最近一次时间。

**初始数据（幂等，`ON CONFLICT DO NOTHING`）**

- 功能：`system_code='IOT'`，“共用约定 A”表里的 8 行，倍率都是 1。
- 模型：`qwen3.8-flash`（provider `bailian`，`TOKEN`，一档价格输入 0.8、输出 2.7，`created_by='migration-110'`，`effective_from='2026-01-01+08'`）。`qwen3-vl-plus`、`qwen4-35b-a3b`、`qwen4-max`、`qwen3.8-max-0902` 只登记模型、**不给价格**（官方单价没核实，由平台管理员在页面上填）。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_110_postgres.py`，每个用例用 `billing_db` 夹具、`as_service` 身份调用函数：

```python
def call(c, fn, *args):
    marks = ",".join(["%s"] * len(args))
    return c.execute(f"SELECT billing.{fn}({marks}) AS value", args).fetchone()[0]

BASE = {"system": "IOT", "feature": "KB_RECOGNITION", "source_id": "job-1", "attempt": 1, "seq": 1,
        "tenant_id": "org-1", "object_ids": ["unit-1"], "model": "qwen3.8-flash"}

def test_authorize_always_allows_and_is_repeatable(billing_db):
    token = register(billing_db, "t-meter", "METER"); as_service(billing_db)
    for _ in range(2):
        assert call(billing_db, "authorize", token, Jsonb(BASE)) == {
            "allowed": True, "mode": "METER_ONLY", "reason": None}

def test_record_usage_is_idempotent(billing_db):
    token = register(billing_db, "t-meter", "METER"); as_service(billing_db)
    body = {**BASE, "outcome": "SUCCEEDED", "input_tokens": 1000000, "output_tokens": 1000000}
    assert call(billing_db, "record_usage", token, Jsonb(body)) == {
        "recorded": True, "cost_yuan": "3.500000", "priced": True}
    assert call(billing_db, "record_usage", token, Jsonb({**body, "output_tokens": 5})) == {
        "recorded": False, "cost_yuan": "3.500000", "priced": True}
```

  再写这几个用例（断言写在名字后面）：
  - `test_unpriced_model_and_unknown_feature_are_recorded_with_null_cost`：模型 `never-priced-model`、功能 `NEW_THING` → `{"recorded": True, "cost_yuan": None, "priced": False}`；`admin_models` 的 `unregistered` 含 `never-priced-model`，`admin_features` 的 `unregistered` 含 `NEW_THING`。
  - `test_price_change_keeps_history_and_tier_boundary`：用管理令牌 `admin_model_save` 新登记 `tier-test-model`（`TOKEN`）并设两档 `[{"up_to_input_tokens":32000,"input":"2","output":"8"},{"up_to_input_tokens":null,"input":"4","output":"16"}]`；`input_tokens=32000,output_tokens=0` → 成本 `0.064000`；`input_tokens=32001` → `0.128004`；再改成单档 `10/10` 后，第一笔用量的 `input_price` 仍是 2，新用量按 10 算。
  - `test_non_token_models`：登记 `koi-rank-test`（`SECOND`，`unit_price` `0.0005`），`seconds=12` → `0.006000`；`seconds` 为空 → 成本空。
  - `test_caller_rules`：不认识的令牌 → 报错含 `BILLING_UNAUTHORIZED`；`METER` 令牌调 `admin_models` → `BILLING_SCOPE_FORBIDDEN`；请求 `system='OTHER'` → `BILLING_SCOPE_FORBIDDEN`；`register_caller` 用服务身份调 → 权限错误；服务身份直接 `SELECT * FROM billing.usage_records` → 权限错误。
  - `test_invalid_requests_are_rejected`：`input_tokens=-1`、`source_id` 含空格、`object_ids` 201 个、`outcome='OK'` → 各自报错含 `BILLING_REQUEST_INVALID`；`tenant_id=None` 且 `object_ids=[]` → 正常记录。
  - `test_summary_groups_by_beijing_day_and_lists_unreported`：两笔 `occurred_at` 分别为 `2026-12-07T15:59:00Z`、`2026-12-07T16:01:00Z` 的用量落在 `2026-12-07` 和 `2026-12-08` 两行；一条 20 分钟前的 `authorizations`（直接以属主身份插入、不记用量）出现在 `unreported`，刚放行的不出现。
  - `test_history_tables_are_append_only`：属主身份 `UPDATE billing.usage_records …` 和 `DELETE FROM billing.model_prices …` 都报错。
  - `test_migration_reruns_and_down_refuses_with_data`：同一事务里再执行一次 110 不报错；有用量时执行 `110_billing_core_down.sql` 抛 `psycopg.Error`；另开一个事务，先 `TRUNCATE billing.usage_records, billing.authorizations`（别的测试可能往测试库里真的提交过数据；`TRUNCATE` 不触发行级防改触发器，事务最后回滚），再执行回退 → `to_regnamespace('billing')` 为空。
  - 这些用例里凡是依赖价格的，除 `qwen3.8-flash` 的初始价格外都用本用例自己登记的模型代码。本地手点验证时不要改 `qwen3.8-flash` 的价格（改了就 `scripts/dev/live_test_db.sh reset`）。

- [ ] **Step 2: 跑测试确认失败**

Run: `scripts/dev/live_test_db.sh up && uv run --frozen pytest tests/billing/test_billing_110_postgres.py -q`
Expected: 全部失败（`billing` 区不存在）。

- [ ] **Step 3: 写 `110_billing_core.sql` 和回退脚本**

回退脚本照 `rollback/101_planting_records_down.sql`：先检查执行角色是超级用户或能绕过行级安全；`billing.usage_records` 或 `billing.authorizations` 有行就拒绝；`DROP SCHEMA IF EXISTS billing CASCADE`；`huahai_billing_service` 没有成员时 `DROP ROLE IF EXISTS`。建角色的写法照 `sql/postgresql/farm/116_lab_dispatch_authorizations.sql:3-12`（已存在则检查它不可登录、无特权）。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run --frozen pytest tests/billing/test_billing_110_postgres.py -q`
Expected: 全部通过，0 skip。

- [ ] **Step 5: Commit**

```bash
git add sql/baseline/next/110_billing_core.sql sql/baseline/next/rollback/110_billing_core_down.sql tests/billing
git commit -m "feat(billing): 110 收费服务数据库区、记账函数与初始登记"
```

---

### Task 2: 收费服务进程

**Files:**
- Create: `src/huahai_billing/__init__.py`、`src/huahai_billing/files.py`、`src/huahai_billing/store.py`、`src/huahai_billing/app.py`
- Test: `tests/billing/test_billing_files.py`、`tests/billing/test_billing_app.py`、`tests/billing/test_billing_store_postgres.py`

**Interfaces:**
- Consumes: Task 1 的函数。
- Produces:
  - `files.read_protected(path: str, *, maximum_bytes: int = 4096) -> bytes`：要求绝对路径、普通文件且不是符号链接、属主是当前进程用户、组和其他人没有任何权限、非空且不超过上限；不满足抛 `ValueError`（消息里不带路径内容）。
  - `files.read_token(path: str) -> str`：`read_protected` 后去掉首尾空白；必须是 32–256 个不含空白的字符。
  - `store.StoreError(status: int, code: str)`（和客户端的 `BillingError` 是两个类，别混用）。
  - `store.PostgresBillingStore(connect_factory)`，方法 `authorize(token_sha256, request) -> dict`、`record_usage(...)`、`models(token_sha256)`、`model_save(token_sha256, model_code, request)`、`features(...)`、`feature_save(token_sha256, system, feature, request)`、`usage_summary(token_sha256, filter)`、`usage_records(token_sha256, filter)`、`check_contract() -> None`。每次调用新开连接、`READ COMMITTED`、成功后提交。数据库报错里含 `HUAI_REASON:BILLING_UNAUTHORIZED` → `StoreError(401, …)`；`…SCOPE_FORBIDDEN` → 403；`…REQUEST_INVALID` → 422；其余任何异常 → `StoreError(503, "BILLING_UNAVAILABLE")`。
  - `app.create_billing_app(*, store=None) -> FastAPI`：`store` 为空时从环境变量建 `PostgresBillingStore` 并调 `check_contract()`（函数缺失或没有执行权限就抛 `RuntimeError("BILLING_CONTRACT_REQUIRED")`，进程起不来）。关闭 `docs_url` / `redoc_url` / `openapi_url`。

**要点**
- 路由就是“共用约定 C”的 9 个。处理函数用普通 `def`（不是 `async`）。
- 令牌：取 `Authorization` 头，必须是 `Bearer <32–256 个非空白字符>`，否则直接 401、不查库；通过后算 sha256 十六进制传给 store。
- 请求体用 pydantic 模型做一遍形状检查（字段名、类型、`extra="forbid"`），细的范围由数据库函数把关。查询参数：`from`、`to` 必须是日期且 `to >= from`、跨度不超过 92 天；`limit` 1–200，默认 50。
- 日志：不打印令牌、请求体；启动命令带 `--no-access-log`。
- 连接：`psycopg.connect(dsn, password=…, autocommit=False, connect_timeout=3)`；每个语句前 `SET LOCAL statement_timeout='5s'`。

- [ ] **Step 1: 写失败测试**

`tests/billing/test_billing_app.py`（假 store，不连库；写法照 `tests/admin/test_tdengine_read_proxy.py`）：

```python
TOKEN = "t" * 40

class FakeStore:
    def __init__(self): self.calls = []
    def authorize(self, sha, request):
        self.calls.append(("authorize", sha, request))
        return {"allowed": True, "mode": "METER_ONLY", "reason": None}
    def record_usage(self, sha, request):
        raise StoreError(422, "BILLING_REQUEST_INVALID")
    def models(self, sha): raise RuntimeError("boom: secret dsn")

def client(store): return TestClient(create_billing_app(store=store))

def test_authorize_passes_token_hash_and_body():
    store = FakeStore()
    body = {"system": "IOT", "feature": "KB_RECOGNITION", "source_id": "j1", "attempt": 1, "seq": 1,
            "tenant_id": None, "object_ids": [], "model": "qwen3.8-flash"}
    r = client(store).post("/v1/authorize", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.json()["allowed"] is True
    assert store.calls == [("authorize", hashlib.sha256(TOKEN.encode()).hexdigest(), body)]

def test_missing_or_malformed_token_is_401_without_touching_store():
    store = FakeStore()
    for headers in ({}, {"Authorization": "Bearer short"}, {"Authorization": f"Basic {TOKEN}"}):
        r = client(store).post("/v1/authorize", json={}, headers=headers)
        assert r.status_code == 401 and r.json() == {"error": {"code": "BILLING_UNAUTHORIZED"}}
    assert store.calls == []

def test_store_errors_map_to_status_and_hide_internals():
    c, h = client(FakeStore()), {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/v1/usage", json={**VALID_USAGE}, headers=h).status_code == 422
    r = c.get("/v1/admin/models", headers=h)
    assert r.status_code == 503 and r.json() == {"error": {"code": "BILLING_UNAVAILABLE"}}
    assert "secret" not in r.text
```

  另加：`test_unknown_field_is_422`（请求体多一个字段）；`test_usage_summary_rejects_range_over_92_days`；`test_health_needs_no_token`。

`tests/billing/test_billing_files.py`：权限 0644 的文件、符号链接、相对路径、空文件各抛 `ValueError`；0600 且属主为自己的文件读得到；`read_token` 对含空格或少于 32 字符的内容抛 `ValueError`。

`tests/billing/test_billing_store_postgres.py`（这里要的是真的提交进测试库的数据：模块级夹具用自动提交连接应用 110、登记一个 `METER` 和一个 `ADMIN` 调用方；用量表只追加、不清理，所以每个用例的 `source_id` 带随机后缀）：`test_real_roundtrip`——`PostgresBillingStore` 以 `SET ROLE huahai_billing_service` 的连接工厂 `authorize` → `record_usage` → `usage_summary` 能查到这一笔；`test_unknown_token_is_401`；`test_check_contract_passes`。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/billing/test_billing_app.py tests/billing/test_billing_files.py tests/billing/test_billing_store_postgres.py -q`
Expected: 失败（模块不存在）。

- [ ] **Step 3: 实现四个文件**

- [ ] **Step 4: 跑测试确认通过；再手动起一次**

Run: `uv run --frozen pytest tests/billing -q`
Expected: 全部通过。

Run: `uv run --frozen uvicorn huahai_billing.app:create_billing_app --factory --host 127.0.0.1 --port 8096 --no-access-log`（环境变量指向本地测试库的 DSN 文件）然后 `curl -s 127.0.0.1:8096/v1/health`
Expected: `{"ok":true}`

- [ ] **Step 5: Commit**

```bash
git add src/huahai_billing tests/billing
git commit -m "feat(billing): 收费服务进程与接口"
```

---

### Task 3: 客户端（含本地留存）

**Files:**
- Create: `src/huahai_billing/client.py`
- Test: `tests/billing/test_billing_client.py`

**Interfaces:**
- Consumes: `huahai_billing.files.read_token`（Task 2 的；若并行开发，本任务先自己建 `files.py` 里这一个函数，合并时以 Task 2 的为准）。
- Produces（任务 4、9 依赖）：

```python
@dataclass(frozen=True)
class CallKey:
    system: str; feature: str; source_id: str; attempt: int = 1; seq: int = 1

@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None; image_tokens: int | None = None; output_tokens: int | None = None
    calls: int | None = None; images: int | None = None; seconds: float | None = None

@dataclass(frozen=True)
class Decision:
    allowed: bool; mode: str; reason: str | None; reachable: bool

class BillingError(Exception):          # 只有 admin() 会抛
    def __init__(self, status: int, code: str): ...

class BillingClient:
    def __init__(self, *, base_url: str, token: str, spool_dir: Path | None = None,
                 timeout: float = 1.5, opener=None, clock=time.monotonic): ...
    def authorize(self, key: CallKey, *, tenant_id: str | None, object_ids: Sequence[str], model: str) -> Decision
    def report(self, key: CallKey, *, tenant_id: str | None, object_ids: Sequence[str], model: str,
               outcome: str, usage: Usage, occurred_at: datetime | None = None) -> bool
    def flush(self, limit: int = 20) -> int
    def admin(self, method: str, path: str, *, query: Mapping[str, str] | None = None,
              body: Mapping[str, object] | None = None) -> dict

def client_from_env(environ: Mapping[str, str] | None = None, *, prefix: str = "HUAI_BILLING") -> BillingClient | None
```

**行为（都是决定，不要改）**
- HTTP 用 `urllib.request.build_opener(ProxyHandler({}), 不跟随重定向的处理器)`，照 `tdengine_read_proxy.py:144-159`。回应最多读 1 MiB。
- `authorize`：**永不抛异常**。连不上、超时、非 200、回应不是预期形状 → 返回 `Decision(True, "UNREACHABLE", None, False)`。
- `report`：**永不抛异常**。发送成功（200）返回 True。发送失败 → 写入留存目录并返回 False；没配留存目录 → 打一条 `ERROR` 日志（内容是这笔用量的 JSON，不含令牌）并返回 False。`occurred_at` 为空时取调用这一刻的 UTC 时间，写进请求（补报时时间不变）。
- 熔断：任一次连接失败或超时后的 30 秒内，`authorize` 直接返回放行、`report` 直接落留存，不再碰网络。
- 留存：目录不存在就建（0700）。每笔一个文件 `<sha256("system|feature|source_id|attempt|seq")>.json`，先写同目录的 `.tmp` 再 `os.replace`。目录里已有 10000 个文件时不再写，改打 `ERROR` 日志。
- `flush`：按修改时间从旧到新最多取 `limit` 个；每个先 `os.replace` 成 `<名>.sending`（抢不到就跳过，别的线程或进程在发）；200 → 删除；422 → 移到 `rejected/` 子目录并打日志（内容有问题，重发也没用）；其他失败 → 改回原名并停止本轮。启动时把遗留超过 5 分钟的 `.sending` 改回原名。
- 自动补报：`authorize` 或 `report` 发送成功后，如果距上次 `flush` 已过 30 秒，就调一次 `flush()`。用锁保证同一进程同一时刻只有一个 `flush`。
- `admin`：非 2xx 抛 `BillingError(status, code)`（code 取回应体的 `error.code`，取不到用 `BILLING_UNAVAILABLE`）；连不上抛 `BillingError(503, "BILLING_UNAVAILABLE")`。`admin` 不走熔断。
- `client_from_env`：`{prefix}_URL` 没设 → 返回 `None`。设了但不匹配 `^http://127\.0\.0\.1:\d{2,5}$`、令牌文件读不了、留存目录不是绝对路径 → 抛 `ValueError`。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_client.py`（用假 opener，写法照 `tests/admin/test_tdengine_read_proxy.py` 里替换 `_opener` 的做法；`tmp_path` 当留存目录）：

```python
KEY = CallKey("IOT", "KB_RECOGNITION", "job-1", 1, 1)

def test_authorize_fails_open_when_unreachable(tmp_path):
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down())
    assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m") == Decision(True, "UNREACHABLE", None, False)

def test_report_spools_when_down_and_flush_replays_once(tmp_path):
    opener = Switchable(up=False)
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=FakeClock())
    assert c.report(KEY, tenant_id="o1", object_ids=["u1"], model="m",
                    outcome="SUCCEEDED", usage=Usage(input_tokens=10, output_tokens=2)) is False
    assert len(list(tmp_path.glob("*.json"))) == 1
    opener.up = True; c._clock.advance(31)
    assert c.flush() == 1 and c.flush() == 0
    assert list(tmp_path.glob("*.json")) == []
    sent = opener.bodies("/v1/usage")
    assert len(sent) == 1 and sent[0]["input_tokens"] == 10 and sent[0]["occurred_at"]
```

  另加：
  - `test_circuit_breaker_skips_network_for_30_seconds`：一次失败后 29 秒内再调 `authorize`，假 opener 的调用次数不增加；31 秒后恢复尝试。
  - `test_flush_moves_422_to_rejected_and_stops_on_other_failure`。
  - `test_no_spool_dir_logs_and_returns_false`（`caplog` 里有这笔用量的 `source_id`，没有令牌）。
  - `test_two_threads_spooling_and_flushing_send_each_record_once`：两个线程各 `report` 50 笔（服务不通），再同时 `flush(100)`，假服务端收到恰好 100 个不同的 `source_id`。
  - `test_authorization_header_and_no_proxy`：请求头是 `Bearer <令牌>`；设了环境变量 `HTTP_PROXY` 也不走代理。
  - `test_admin_raises_billing_error_with_code`。
  - `test_client_from_env`：没设 URL → `None`；URL 是 `http://10.0.0.1:8096` → `ValueError`。

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/billing/test_billing_client.py -q`，Expected: 失败（模块不存在）。
- [ ] **Step 3: 实现 `client.py`**
- [ ] **Step 4: 跑测试确认通过** — 同上命令，Expected: 全部通过。
- [ ] **Step 5: Commit**

```bash
git add src/huahai_billing/client.py tests/billing/test_billing_client.py
git commit -m "feat(billing): 接入用客户端（连不上放行、用量本地留存后补报）"
```

---

### Task 4: 计量包装

**Files:**
- Create: `src/huahai_billing/meter.py`
- Test: `tests/billing_fakes.py`（放在 `tests/` 根下，农事和后台的测试也要导入它）、`tests/billing/test_billing_meter.py`

**Interfaces:**
- Consumes: Task 3 的 `BillingClient`、`CallKey`、`Usage`、`Decision`。
- Produces（任务 5、6、7 依赖）：

```python
def configure(client: BillingClient | None, *, system: str = "IOT") -> None    # 进程级，启动时调一次
def configure_from_env(environ: Mapping[str, str] | None = None) -> bool       # 配置有误只打 ERROR 日志并按“未配置”处理；返回是否启用

class Call:
    def reject(self) -> None                                    # 结果没被采用
    def begin(self, model: str) -> Decision                     # 给不走 HTTP 的模型用（锦鲤评分）
    def finish(self, outcome: str, usage: Usage) -> None

@contextmanager
def billing_call(feature: str, *, tenant_id: str | None, source_id: str, attempt: int = 1,
                 object_ids: Sequence[str] = ()) -> Iterator[Call]

def metered_transport(transport, *, read_usage: Callable[[bytes], Usage | None] = openai_usage)
    # 返回同签名的函数：(endpoint, token, body, timeout, **kwargs) -> bytes
def openai_usage(raw: bytes) -> Usage | None
    # 读 JSON 顶层 usage 的 prompt_tokens / completion_tokens / prompt_tokens_details.image_tokens；不是合法非负整数的当空
```

**行为**
- 当前调用的身份放在 `contextvars.ContextVar` 里，`billing_call` 进入时设置、退出时还原。
- `metered_transport` 包出来的函数每次被调用时：
  1. 没有 `configure` 过客户端 → 直接调原 transport。
  2. 当前没有 `billing_call` → 直接调原 transport，并打一条 `WARNING`（“模型调用没有计量身份”，每个进程只打一次）。
  3. 否则：`seq` 加一；从 `body` 的 JSON 里读 `model`（读不到用 `"unknown"`）；`client.authorize(...)`；调原 transport。
     - 原 transport 抛异常 → 立即 `client.report(outcome=FAILED 或 UNKNOWN，按“共用约定 B”判定)`，然后**原样再抛**。
     - 返回了字节 → 用 `read_usage` 取用量，把（key、模型、用量、时间）记在当前 `billing_call` 上，等退出时再报。
- `billing_call` 退出时，对每一笔“已拿到回应、还没报”的调用报一次：调过 `reject()` 或 `with` 块是带着异常退出的 → `REJECTED`；否则 `SUCCEEDED`。
- `Call.begin` / `finish`：`begin` 做 `authorize` 并记下 key 和模型；`finish` 立即 `report`；没 `begin` 就 `finish`、或重复 `finish`，什么都不做。`begin` 之后一直没 `finish` 就退出 `with` → 报 `UNKNOWN`、用量为空。
- **计量代码自身的任何异常都吞掉并打日志**，绝不影响原 transport 的返回值和异常。`billing_call` 不吞业务异常。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_meter.py`。先建 `tests/billing_fakes.py`：`Recorder`（`authorize` 把 `(key, tenant_id, list(object_ids), model)` 追加到 `.authorized` 并返回放行；`report` 把 `(key, outcome, usage)` 追加到 `.reports`，完整参数另存 `.report_calls`）和 `Exploding`（两个方法都抛 `RuntimeError`）。每个用例结束 `configure(None)`：

```python
def reply(prompt=100, completion=20, image=None):
    usage = {"prompt_tokens": prompt, "completion_tokens": completion}
    if image is not None: usage["prompt_tokens_details"] = {"image_tokens": image}
    return json.dumps({"choices": [], "usage": usage}).encode()

BODY = json.dumps({"model": "qwen3.8-flash"}).encode()

def test_success_reports_once_at_scope_exit():
    rec = Recorder(); configure(rec)
    send = metered_transport(lambda *a, **k: reply(image=30))
    with billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1", attempt=2, object_ids=["u1"]):
        assert send("https://x", "tok", BODY, 60.0) == reply(image=30)
        assert rec.reports == []                       # 退出前不报
    assert rec.authorized == [(CallKey("IOT", "KB_RECOGNITION", "j1", 2, 1), "o1", ["u1"], "qwen3.8-flash")]
    assert rec.reports == [(CallKey("IOT", "KB_RECOGNITION", "j1", 2, 1), "SUCCEEDED",
                            Usage(input_tokens=100, image_tokens=30, output_tokens=20))]

def test_scope_reject_and_exception_after_response_report_rejected():
    rec = Recorder(); configure(rec); send = metered_transport(lambda *a, **k: reply())
    with billing_call("KOI_DAILY_SUMMARY", tenant_id="o1", source_id="s1") as call:
        send("https://x", "tok", BODY, 20.0); call.reject()
    with pytest.raises(ValueError):
        with billing_call("POND_MAP", tenant_id="o1", source_id="s2"):
            send("https://x", "tok", BODY, 20.0); raise ValueError("bad result")
    assert [r[1] for r in rec.reports] == ["REJECTED", "REJECTED"]

def test_metered_transport_never_blocks_model_call():
    configure(Exploding())                              # authorize / report 都抛异常
    send = metered_transport(lambda *a, **k: reply())
    with billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1"):
        assert send("https://x", "tok", BODY, 60.0) == reply()
```

  另加：
  - `test_transport_error_classification`：原 transport 抛带 `code="POND_MAP_PROVIDER_AUTH_FAILED"` 的异常 → 报 `FAILED` 且异常原样抛出；抛 `TimeoutError` → `UNKNOWN`。
  - `test_two_calls_in_one_scope_get_seq_1_and_2`。
  - `test_unscoped_or_unconfigured_passes_through`：没 `configure` 时不调客户端；`configure` 了但不在 `billing_call` 里也不调客户端。
  - `test_kwargs_pass_through`：`send(..., response_sink=obj)` 原 transport 收到同一个 `response_sink`。
  - `test_begin_finish_for_non_http_model`：`begin("koi-rank-1")` 后 `finish("SUCCEEDED", Usage(calls=1, seconds=12.0))` 报一笔；只 `begin` 不 `finish` 退出 → 报 `UNKNOWN`。
  - `test_scopes_are_isolated_between_threads`：两个线程各开一个 `billing_call` 各发一次，报出来的 `source_id` 各归各的。
  - `test_openai_usage_tolerates_garbage`：不是 JSON、`usage` 缺失、token 是负数或字符串 → 返回 `None` 或对应字段为空，不抛。

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/billing/test_billing_meter.py -q`
- [ ] **Step 3: 实现 `meter.py`**
- [ ] **Step 4: 跑测试确认通过** — 同上命令，Expected: 全部通过。
- [ ] **Step 5: Commit**

```bash
git add src/huahai_billing/meter.py tests/billing_fakes.py tests/billing/test_billing_meter.py
git commit -m "feat(billing): 模型调用计量包装（身份上下文 + transport 包装）"
```

---

### Task 5: 农事 5 个调用点接入

**Files:**
- Create: `src/huahai_iot_farm/billing_meter.py`
- Modify: `src/huahai_iot_farm/runtime.py`（`provider_options` 约 78–139 行、`build_farm_service` 186 行起）
- Modify: `src/huahai_iot_farm/kb_recognition_worker.py:204-222`
- Modify: `src/huahai_iot_farm/ai_report_worker.py:187-215`（`_interpret`）及它在 `run_once` 里的调用处
- Modify: `src/huahai_iot_farm/quality_report_worker.py:565`
- Modify: `src/huahai_iot_farm/koi_summary.py:362-373`（`_write`）及 430 行的调用处
- Modify: `src/huahai_iot_farm/pond_map_worker.py:217-250`
- Modify: `deploy/farm/farm-common.env.example`
- Test: `tests/farm/test_farm_billing_meter.py`，并在下列现有测试文件里各加用例：`tests/farm/test_kb_recognition_worker_postgres.py`、`tests/farm/test_ai_report_worker.py`、`tests/farm/test_quality_report_worker.py`、`tests/farm/test_koi_summary.py`、`tests/farm/test_pond_map_worker.py`

**Interfaces:**
- Consumes: Task 4 的 `configure_from_env`、`billing_call`、`metered_transport`、`openai_usage`。
- Produces:
  - `huahai_iot_farm.billing_meter.setup() -> None`：调 `huahai_billing.meter.configure_from_env()`。
  - `huahai_iot_farm.billing_meter.farm_usage(raw: bytes) -> Usage | None`：`raw` 去空白后以 `{` 开头就用 `openai_usage`；否则用 `pond_map_stream.decode_bailian_sse(raw)` 解出字典再取 `usage`；任何异常返回 `None`。
  - `huahai_iot_farm.billing_meter.farm_transport()`：返回 `metered_transport(pond_map_provider.bounded_https, read_usage=farm_usage)`。Task 6 的检测报告出口也用它。

**改动**
1. `runtime.build_farm_service` 开头调 `billing_meter.setup()`。
2. `runtime.provider_options` 里 5 处构造都显式传 `transport=farm_transport()`：`build_pond_map_provider_from_env(transport=…)`、`KbRecognitionProvider(kb_settings, transport=…)`、质量报告的 `build_from_environment(transport=…)`、`ai_report_llm.build_from_environment(transport=…)`、`build_koi_summary(transport=…)`。
3. 各调用点套上 `billing_call`（功能代码、source_id、attempt、塘，按“共用约定 A”）：

| 调用点 | `with` 包住的范围 | 什么时候 `call.reject()` |
|---|---|---|
| 拍照识别 `kb_recognition_worker.run_once` | 从 `provider.recognize(...)` 到 `_rpc(... "SUCCEEDED" ...)`（含中间的校验分支） | `kb.InvalidResult` 分支里（它不抛异常而是 `return True`，所以要显式调） |
| AI 报告 `ai_report_worker._interpret` | 第 212 行那一次 `ai_report_llm.interpret(facts, provider)` | 返回的 `state` 不是 `READY` |
| 质量报告 `quality_report_worker._interpret` | 第 565 行那一次 `llm.interpret(clean, provider)` | 返回的 `state` 不是 `READY` |
| 锦鲤摘要 `koi_summary._write` | `provider.summarize(facts)` 加上后面的 `validate_text` 判断；`with` 要放在现有 `try` 的**里面**，这样 `summarize` 拿到回应后才抛的异常会先穿出 `with`（记为 `REJECTED`）再被原来的 `except` 接住 | `validate_text` 没通过 |
| 塘图 `pond_map_worker.run_once` | 从 `provider.extract(...)` 到结果写回成功 | 不用显式调（不合格的分支都是抛异常） |

   - AI 报告：`_interpret` 增加一个参数 `unit_ids: list[str]`，由 `run_once` 从 `context["units"]` 取每项的 `unit_id` 传入。前面 202 行那次“没有候选句”的 `interpret` 不发请求，不用包。
   - 锦鲤摘要：`_write` 增加参数 `unit_id`、`day`，430 行调用处传入；`tenant_id=str(tx.org)`；source_id 的随机尾巴用 `uuid.uuid4().hex[:12]`。
   - 所有 `tenant_id`、`source_id`、塘编号都转成 `str`。
4. `deploy/farm/farm-common.env.example` 末尾加三行（值是示例路径和地址，注释说明“不设 `HUAI_BILLING_URL` 就不计量”）：`HUAI_BILLING_URL=http://127.0.0.1:8096`、`HUAI_BILLING_TOKEN_FILE=/etc/huahai-iot-admin/billing-meter.token`、`HUAI_BILLING_SPOOL_DIR=/var/lib/huahai-iot-admin/billing-spool`。加完跑 `tests/admin/test_farm_deployment_assets.py`，它对 env 样例有固定检查，按它的规则调整写法。

- [ ] **Step 1: 写失败测试**

`tests/farm/test_farm_billing_meter.py`：

```python
def test_farm_usage_reads_plain_json_and_stream_envelope():
    plain = json.dumps({"usage": {"prompt_tokens": 7, "completion_tokens": 3}}).encode()
    assert farm_usage(plain) == Usage(input_tokens=7, output_tokens=3)
    assert farm_usage(SSE_SAMPLE) == Usage(input_tokens=1748, image_tokens=696, output_tokens=97)
    assert farm_usage(b"garbage") is None
```

  `SSE_SAMPLE` 从 `tests/farm/test_kb_recognition_provider.py::test_usage_parsed_from_stream_envelope` 用的样本里取（或照它的写法造一份，数值改成上面三个）。

  每个调用点在它现有的测试文件里加一个用例，套路相同：`huahai_billing.meter.configure(Recorder())`（`from billing_fakes import Recorder`，Task 4 建的；并行开发时本任务先照 Task 4 的描述建同名文件，合并时以 Task 4 的为准），provider 用 `farm_transport()` 的替身——即 `metered_transport(假 transport, read_usage=farm_usage)`，跑一次该 worker 的现有成功路径，断言：
  - `test_kb_success_is_metered`：一笔 `authorize` + 一笔 `SUCCEEDED`，key 是 `("IOT","KB_RECOGNITION",<job_id>,1,1)`，`tenant_id` 是任务的公司，`object_ids` 是任务的塘。
  - `test_kb_invalid_result_is_metered_as_rejected`：模型回了但 `kb.validate` 不过 → `REJECTED`。
  - `test_ai_report_metered_with_unit_ids`：`AI_REPORT_INSURER`，`object_ids` 等于 context 里全部 `unit_id`。
  - `test_quality_report_metered`：`QUALITY_REPORT_AI`，`object_ids` 等于 `scope.unit_ids`；模型正文不合格 → `REJECTED`。
  - `test_koi_summary_metered_and_rejected_text`：`KOI_DAILY_SUMMARY`，source_id 以 `<unit_id>:<日期>:` 开头；文字被拒 → `REJECTED`；同一池跑两次得到两个不同的 source_id。
  - `test_pond_map_metered`：`POND_MAP`，`object_ids == []`。
  - 现有 provider 测试都是直接注入假 `transport`，不经过 `farm_transport()`，应当不受影响——跑一遍确认。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_farm_billing_meter.py tests/farm/test_kb_recognition_worker_postgres.py tests/farm/test_ai_report_worker.py tests/farm/test_quality_report_worker.py tests/farm/test_koi_summary.py tests/farm/test_pond_map_worker.py -q`
Expected: 新用例失败，旧用例通过。

- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**

Run: 同上，再加 `tests/farm/test_kb_recognition_provider.py tests/farm/test_kb_recognition_runtime.py tests/farm/test_quality_report_llm.py tests/farm/test_ai_report_llm.py tests/farm/test_pond_map_provider.py tests/admin/test_farm_deployment_assets.py`
Expected: 全部通过。

- [ ] **Step 5: Commit**

```bash
git add src/huahai_iot_farm deploy/farm/farm-common.env.example tests/farm
git commit -m "feat(farm): 拍照识别、AI 报告、质量报告、锦鲤摘要、塘图识别接入用量计量"
```

---

### Task 6: 检测报告出口、说明书识别接入

**Files:**
- Modify: `src/huahai_iot_farm/lab_dispatch_sender.py`（`_dispatch` 88–95 行、`main` 169 行起和 234–238 行的循环）
- Modify: `src/huahai_iot_admin/sensor_documents.py`（`_run_batch` 992–996 行、`_run_claimed` 1130–1134 行）
- Modify: `src/huahai_iot_admin/sensor_document_worker.py`（`main` 503 行起）
- Modify: `deploy/farm/farm-lab-dispatch.env.example`、`deploy/sensor-config/document-worker.env.example`
- Test: `tests/farm/test_lab_dispatch_sender.py`、`tests/admin/test_sensor_document_worker.py` 各加用例

**Interfaces:**
- Consumes: Task 4 的 `billing_call`、`metered_transport`、`configure_from_env`；Task 5 的 `huahai_iot_farm.billing_meter.farm_transport`、`setup`（若并行开发，本任务所需的这两个函数签名以 Task 5 的 Interfaces 为准，合并时用 Task 5 的实现）。

**改动**
1. 检测报告出口：
   - `main()` 启动时调 `billing_meter.setup()`；循环里 `run_once(connect, source_socket=…, publisher_uid=…, transport=farm_transport())`。
   - `_dispatch` 里拿到 `attempt` 之后，把 `provider.extract(prepared, ready=ready)` 那个内层 `try/except` 整个放进 `with billing_call("LAB_DOCUMENT", tenant_id=str(grant["organization_id"]), source_id=str(attempt)) as call:`；`except` 分支里如果 `wire` 非空（模型回了但不可用）调 `call.reject()`。
   - 注意这里持有公司级的数据库锁；客户端 1.5 秒超时加熔断已经保证不会长时间卡住，不用另加处理。
2. 说明书识别：
   - `main()` 启动时调 `huahai_billing.meter.configure_from_env()`；当 `HUAI_SENSOR_VISION_API` 是 `bailian` 或 `responses` 时，给 `build_document_worker` 传 `transport=metered_transport(huahai_iot.vision_provider.bounded_https)`；其他情况保持传 `None`。
   - `_run_claimed` 和 `_run_batch` 里，把 `self.provider.extract(...)` / `extract_batch(...)` 到“草稿建好”这一段放进 `with billing_call("SENSOR_DOCUMENT", tenant_id=str(job.organization_id), source_id=str(job.job_id), attempt=job.attempts):`。能本地解析的文档不会调 transport，自然就不产生记录。
3. 两个 env 样例各加“共用约定 D”的三个变量。出口的令牌和留存目录用它自己的路径（`/etc/huahai-lab-egress/billing-meter.token`、`/var/lib/huahai-lab-egress/billing-spool`）；说明书识别用 `/etc/huahai-sensor-config/billing-meter.token`、`/var/lib/huahai-document-worker/billing-spool`。

- [ ] **Step 1: 写失败测试**
  - `tests/farm/test_lab_dispatch_sender.py::test_dispatch_is_metered`：`configure(Recorder())`，`run_once(..., transport=metered_transport(假 transport, read_usage=farm_usage))` 走现有成功路径 → 一笔 `("IOT","LAB_DOCUMENT",<attempt_id>,1,1)` 的 `SUCCEEDED`，`tenant_id` 是该公司。
  - `…::test_unusable_response_is_metered_as_rejected`：模型回了但 `extract` 抛异常 → `REJECTED`；没有回应 → `UNKNOWN`。
  - `tests/admin/test_sensor_document_worker.py::test_extraction_is_metered`：`SENSOR_DOCUMENT`，source_id 是 `job_id`，attempt 是 `job.attempts`。
  - `…::test_local_only_document_is_not_metered`：能本地解析的文档 → 客户端没有任何调用。
- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/farm/test_lab_dispatch_sender.py tests/admin/test_sensor_document_worker.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — 同上命令，再加 `tests/test_bailian_vision_provider.py tests/farm/test_lab_document_provider.py`，Expected: 全部通过。
- [ ] **Step 5: Commit**

```bash
git add src/huahai_iot_farm/lab_dispatch_sender.py src/huahai_iot_admin/sensor_documents.py src/huahai_iot_admin/sensor_document_worker.py deploy/farm/farm-lab-dispatch.env.example deploy/sensor-config/document-worker.env.example tests
git commit -m "feat(billing): 检测报告出口与说明书识别接入用量计量"
```

---

### Task 7: 迁移 112 + 锦鲤评分接入

**Files:**
- Create: `sql/baseline/next/112_koi_score_claim_unit.sql`、`sql/baseline/next/rollback/112_koi_score_claim_unit_down.sql`
- Modify: `src/huahai_iot_farm/koi_score_worker.py:204-227`（`run_once`）、`main`（282 行起）
- Modify: `deploy/farm/huahai-farm-koi-scoring.service.example`
- Test: `tests/farm/test_koi_score_112_postgres.py`、`tests/farm/test_koi_score_worker.py` 加用例

**Interfaces:**
- Consumes: Task 4 的 `billing_call`、`Usage`；Task 5 的 `billing_meter.setup`（评分进程通过 `build_farm_service` 启动，Task 5 已在里面调了 `setup()`；并行开发时本任务不用自己调）。
- Produces: `farm.koi_score_claim(text, boolean)` 的返回值多两个键：`fish_id`、`unit_id`（鱼当前所在的池，`farm.koi_fish.unit_id`，可空）。

**改动**
1. 迁移 112：`CREATE OR REPLACE FUNCTION farm.koi_score_claim`，函数体照抄 `048_koi_photo_scores.sql` 里的现版本，只在末尾多查一次 `SELECT f.unit_id FROM farm.koi_fish f WHERE f.organization_id = picked.organization_id AND f.fish_id = picked.fish_id`，并在返回的对象里加 `'fish_id', picked.fish_id, 'unit_id', <查到的值>`。授权、属主不变。前置检查：048 没执行就拒绝。回退脚本把函数恢复成 048 的原文。
2. `run_once`：把 `scorer.score(...)` 那个 `try/except` 放进

```python
with billing_call("KOI_SCORING", tenant_id=str(job["organization_id"]), source_id=str(job["score_id"]),
                  object_ids=[str(job["unit_id"])] if job.get("unit_id") else []) as call:
    call.begin(hello["model_version"])
    …原来的 try/except，得到 result…
    call.finish(outcome, Usage(calls=1, seconds=seconds))
```

   - `seconds`：`result["elapsed_ms"] / 1000`，没有这个键或不是数就为空。
   - `outcome`：`result["state"]` 为 `SUCCEEDED` → `SUCCEEDED`；`REJECTED` → `REJECTED`；`FAILED` 且 `failure_code == "TIMEOUT"` → `UNKNOWN`；其他 `FAILED` → `FAILED`。
3. 单元样例：加 `StateDirectory=huahai-iot-admin`、`StateDirectoryMode=0700`（和其他农事单元一致），并把原来那句“本进程不写任何文件”的注释改成“只写用量留存目录”。跑 `tests/admin/test_farm_deployment_assets.py` 确认没有固定检查被打破。

- [ ] **Step 1: 写失败测试**
  - `tests/farm/test_koi_score_112_postgres.py`（写法照 `tests/farm/test_koi_scores_postgres.py`）：`test_claim_returns_fish_and_current_unit`——建一条鱼、一张照片、一条排队的评分，领任务，返回里的 `unit_id` 等于鱼的池；把鱼换池后再建一条评分，返回新池。`test_112_reruns_and_down_restores`——112 执行两遍不报错；执行回退后返回值里没有 `unit_id` 键。
  - `tests/farm/test_koi_score_worker.py::test_score_is_metered`：假 service 的 claim 返回带 `unit_id`，假评分脚本返回 `SUCCEEDED` 和 `elapsed_ms=12000` → `Recorder` 收到一笔 `("IOT","KOI_SCORING",<score_id>,1,1)`、`SUCCEEDED`、`Usage(calls=1, seconds=12.0)`、模型是 hello 里的版本。`test_scorer_timeout_is_metered_unknown`。
- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/farm/test_koi_score_112_postgres.py tests/farm/test_koi_score_worker.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — 同上命令，再加 `tests/farm/test_koi_score_worker_postgres.py tests/farm/test_koi_scores_postgres.py tests/admin/test_farm_deployment_assets.py`，Expected: 全部通过。
- [ ] **Step 5: Commit**

```bash
git add sql/baseline/next/112_koi_score_claim_unit.sql sql/baseline/next/rollback/112_koi_score_claim_unit_down.sql src/huahai_iot_farm/koi_score_worker.py deploy/farm/huahai-farm-koi-scoring.service.example tests/farm
git commit -m "feat(koi): 112 评分任务带出鱼所在的池，评分接入用量计量"
```

---

### Task 8: 迁移 111 —— 导入拍照识别历史

**Files:**
- Create: `sql/baseline/next/111_billing_import_kb_history.sql`、`sql/baseline/next/rollback/111_billing_import_kb_history_down.sql`
- Test: `tests/billing/test_billing_111_postgres.py`

**Interfaces:**
- Consumes: Task 1 的 `billing.usage_records`；`farm.model_usage_records`、`farm.kb_recognition_jobs`（090）。

**改动**
- 这是唯一一处跨区读取，只在迁移里、由属主执行一次（上线切换时可以再执行一次补齐中间新增的）。文件头写明这一点。前置检查：090 和 110 都已执行。
- `INSERT INTO billing.usage_records (…) SELECT … FROM farm.model_usage_records r LEFT JOIN farm.kb_recognition_jobs j ON j.job_id = r.source_id … ON CONFLICT (system_code, feature_code, source_id, attempt_no, seq) DO NOTHING`，只取 `feature_code = 'KB_RECOGNITION'`。
- 列对应：`system_code='IOT'`、`feature_code`、`source_id = r.source_id::text`、`attempt_no`、`seq=1`、`tenant_id = r.organization_id::text`、`object_ids = 任务的 unit_id 非空时取它一个，否则空数组`、`model_code = r.model`、`outcome` 原样（原表没有 `REJECTED`，不做推断）、三个 token 列、`input_price` / `output_price` / `cost_yuan` 原样、`price_id = NULL`、`payer` 和 `feature_multiplier` 取功能表当前值、`occurred_at = r.created_at`、`caller_code='migration-111'`、`imported=true`。
- 先核对 `farm.model_usage_records.source_id` 的类型（090 第 115–134 行）再写连接条件。
- 回退脚本：什么都不删（用量只追加），只打一条 `RAISE NOTICE` 说明“导入的行保留，标记为 imported”。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_111_postgres.py`：在一个事务里应用 110；用 `tests/farm/people_scene.py` 或 `test_kb_recognition_092_postgres.py` 的造数办法造 2 个任务、3 行 `model_usage_records`（一行带塘、一行不带、一行 `UNKNOWN` 且成本为 0）；执行 111 → `billing.usage_records` 多 3 行，`imported=true`，成本和单价与原表逐行相等，带塘的那行 `object_ids` 是一个元素；再执行一次 111 → 行数不变；先经 `billing.record_usage` 记过同一个 `(job_id, attempt_no)` 的，111 不覆盖它。
- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/billing/test_billing_111_postgres.py -q`
- [ ] **Step 3: 写迁移和回退脚本**
- [ ] **Step 4: 跑测试确认通过** — 同上命令。
- [ ] **Step 5: Commit**

```bash
git add sql/baseline/next/111_billing_import_kb_history.sql sql/baseline/next/rollback/111_billing_import_kb_history_down.sql tests/billing/test_billing_111_postgres.py
git commit -m "feat(billing): 111 导入拍照识别历史用量"
```

---

### Task 9: 8081 转发接口、权限登记、nginx 路由表

**Files:**
- Create: `src/huahai_iot_admin/billing_admin.py`
- Modify: `src/huahai_iot_admin/api.py`（`create_admin_app` 签名 347–358 行加参数 `billing_client: Any = None`；2190 行 `install_crop_routes` 之后装路由）
- Modify: `src/huahai_iot_admin/production.py`（读环境变量建客户端，传给 `create_admin_app`）
- Modify: `src/huahai_iot_admin/permission_routes.py:27`（集合里加 `"billing"`）
- Modify: `deploy/nginx-admin-route-map.conf.example`
- Modify: `tests/admin/test_production_farm_startup.py:450-453`、`tests/admin/test_screen_production_startup.py:35`（清环境变量的列表里加两个新变量）
- Test: `tests/admin/test_billing_admin_api.py`

**Interfaces:**
- Consumes: Task 3 的 `BillingClient.admin`、`BillingError`、`client_from_env`。
- Produces（Task 10 依赖），前缀 `/api/iot/admin/v1`，回应都用现有的 `success(request, 数据)` 外壳，数据就是收费服务对应接口的回应体：
  - `GET /billing/models`
  - `PUT /billing/models/{model_code}`　请求 `{"provider","meter_kind","display_name","tiers"?,"unit_price"?}`
  - `GET /billing/features`
  - `PUT /billing/features/{feature_code}`　请求 `{"name","payer","multiplier"}`（`system` 固定 `IOT`）
  - `GET /billing/usage/summary?from&to[&tenant_id&feature&model]`
  - `GET /billing/usage/records?from&to[&tenant_id&feature&model&limit&before]`

**改动**
- `install_billing_routes(app, *, billing_client, clock, authenticated_dependency, write_dependency, success, api_error, record_event)`，写法照 `crop_admin.install_crop_routes`：用 `insurer_admin.platform_write_helpers` 得到 `require_platform`、`command_value`；每个接口先 `require_platform(request, principal, "billing.<动作>")`；两个 `PUT` 用 `write_dependency`（要 `Idempotency-Key`）。
- 路由**无条件注册**。`billing_client` 为空 → 503 `BILLING_UNAVAILABLE`，消息“收费服务未配置”。`BillingError`：422 → 422 `BILLING_REQUEST_INVALID`（“填写的内容不符合要求”）；其余 → 503 `BILLING_UNAVAILABLE`（“收费服务暂时不可用，请稍后再试”）。
- 两个 `PUT` 转发时在请求体里加 `"actor": <当前后台用户的编号>`，成功后 `record_event` 记一条审计（照 `crop_admin` 的写法）。
- 路径参数 `model_code`、`feature_code` 用 `Path(pattern=…)` 按“共用约定 C”的字段限制约束。查询参数只放行上面列出的名字。
- `production.py`：`HUAI_ADMIN_BILLING_URL` 和 `HUAI_ADMIN_BILLING_TOKEN_FILE` 一个设一个没设 → `RuntimeError("admin billing URL and token file must be configured together")`；都设了 → `client_from_env(prefix="HUAI_ADMIN_BILLING")`。**不做就绪检查**：收费服务没起来，8081 照样能起。
- nginx 路由表加 6 行，紧跟 `crops` 那几行后面：

```
    "~^GET:/api/iot/admin/v1/billing/models$" 1;
    "~^PUT:/api/iot/admin/v1/billing/models/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/billing/features$" 1;
    "~^PUT:/api/iot/admin/v1/billing/features/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/billing/usage/summary$" 1;
    "~^GET:/api/iot/admin/v1/billing/usage/records$" 1;
```

- [ ] **Step 1: 写失败测试** `tests/admin/test_billing_admin_api.py`（登录三种账号的套路照 `tests/admin/test_platform_settings_api.py`；`create_admin_app(repository=…, settings=…, billing_client=FakeBilling())`，`FakeBilling.admin(method, path, *, query=None, body=None)` 记录调用并返回固定字典）：
  - `test_platform_admin_reads_models`：200，回应数据等于假客户端返回的；假客户端收到 `("GET", "/v1/admin/models")`。
  - `test_company_and_viewer_are_forbidden`：公司账号、只读账号访问 6 个接口都是 403 `ROLE_FORBIDDEN`，假客户端没被调用。
  - `test_model_save_forwards_actor_and_requires_idempotency_key`：不带 `Idempotency-Key` → 428；带了 → 假客户端收到 `("PUT", "/v1/admin/models/qwen4-max")`，`body["actor"]` 是平台管理员的用户编号，`body["tiers"]` 原样。
  - `test_feature_save_uses_iot_system`：转发路径是 `/v1/admin/features/IOT/KB_RECOGNITION`。
  - `test_usage_summary_forwards_only_known_query`：`?from=2026-12-01&to=2026-12-08&feature=KB_RECOGNITION&evil=1` → 422；不带 `evil` → 假客户端收到的 `query` 恰好是那三个。
  - `test_unconfigured_returns_503`：`billing_client=None` → 503 `BILLING_UNAVAILABLE`。
  - `test_billing_error_mapping`：假客户端抛 `BillingError(422, …)` → 422；抛 `BillingError(503, …)` → 503。
  - `test_route_permission_requires_backend_access`：照 `test_platform_settings_api.py:197-199`，路径换成 `/api/iot/admin/v1/billing/models`。
- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/admin/test_billing_admin_api.py -q`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过**

Run: `uv run --frozen pytest tests/admin/test_billing_admin_api.py tests/admin/test_phase6_deploy_assets.py tests/admin/test_production_farm_startup.py tests/admin/test_screen_production_startup.py tests/admin/test_platform_settings_api.py -q`
Expected: 全部通过（其中 `test_nginx_route_map_exactly_matches_current_admin_openapi` 证明路由表和代码一致）。

- [ ] **Step 5: Commit**

```bash
git add src/huahai_iot_admin deploy/nginx-admin-route-map.conf.example tests/admin
git commit -m "feat(admin): 平台后台的 AI 用量与模型成本接口（转发收费服务）"
```

---

### Task 10: 后台网页“AI 用量与成本”页

**Files:**
- Create: `admin-web/src/billing/BillingPage.tsx`、`UsageTab.tsx`、`ModelsTab.tsx`、`FeaturesTab.tsx`、`billing.api.ts`、`billing.css`、`billing.test.tsx`
- Modify: `crops` 页面登记过的每一处，新增页面代码 `'billing'`、侧栏文字“AI 用量与成本”：`admin-web/src/AdminSidebar.tsx`（8、29–30、56、62 行附近）、`src/companyContext.ts:86`、`src/App.tsx`（62–64、92–94、115、438、530–535、598、638、641、658 行附近）、`src/access-local.tsx`（22、44–45 行附近）、`src/api/http.ts:70`（让收费接口的中文错误消息能显示，照 `crops` 在那条正则里的写法）、`src/AdminSidebar.test.tsx`（30、203–215 行附近写死的条目）

**Interfaces:**
- Consumes: Task 9 的 6 个接口。
- Produces: `billing.api.ts` 导出 `setBillingTransport({read, write})`（测试注入用，写法照 `crops/crops.api.ts`），以及 `fetchModels()`、`saveModel(code, payload)`、`fetchFeatures()`、`saveFeature(code, payload)`、`fetchUsageSummary(filter)`、`fetchUsageRecords(filter)`；demo 模式下返回内置的几行样例数据。

**页面（只有平台管理员能看到）**

```
AI 用量与成本                                      [用量与成本] [模型成本] [功能]

用量与成本
  日期 [2026-12-01] 至 [2026-12-08]   公司 [全部 ▾]   功能 [全部 ▾]   模型 [全部 ▾]   [导出]
  ┌ 合计成本 ¥0.02 ┐ ┌ 调用 12 次 ┐ ┌ 未成功的成本 ¥0.00 ┐ ┌ 平台承担 ¥0.00 ┐
  ⚠ 有 3 次调用的模型没有登记成本，没算进合计 → 去“模型成本”
  ⚠ 有 1 次调用已放行但没有回报用量
  汇总方式 (公司) (功能) (模型) (日期)
  公司        调用次数   成功   未成功   输入 token   输出 token   成本（元）
  某某水产       12       12      0       20,974        1,161       0.0199
  [查看明细]  → 最近的调用逐条列出：时间、公司、功能、模型、结果、token、成本、涉及几口塘

模型成本
  模型            服务商    计量方式   现行单价                         [改]
  qwen3.8-flash   bailian   按 token   输入 0.8 / 输出 2.7（元/百万）
  qwen4-max       bailian   按 token   ⚠ 未登记成本
  出现过但没登记的模型：koi-rank-20261205（2 次，最近 12-07） [登记]

功能
  功能                    谁出钱     倍率   [改]
  知识库拍照 AI 识别      公司额度    1
  AI 分析报告（承保基地） 平台承担    1
```

**要点**
- 一个侧栏入口，页内三个标签。公共组件用 `src/design` 里的 `PageHeader`、`Tabs`、`Table`、`KPI`、`Dialog`、`TextField`、`Button`、`Pill`、`EmptyState`、`Loading`、`ErrorState`、`Toast`；样式写在 `billing.css`，用 `design/tokens.css` 的变量。
- 默认日期范围是最近 7 天。公司下拉和表里的公司名：用 `App.tsx` 已经加载的公司列表（作为属性传给 `BillingPage`）把 `tenant_id` 换成名称；换不出来的显示编号；`tenant_id` 为空显示“平台”。
- 汇总在前端做：接口返回的是最细的行，页面按所选“汇总方式”把行加起来。成本是字符串，相加时先乘 1,000,000 取整再加，避免小数误差；显示保留 4 位小数。
- “成功”只算 `SUCCEEDED`；“未成功的成本”是 `REJECTED` / `FAILED` / `UNKNOWN` 的成本之和；“平台承担”是 `payer='PLATFORM'` 的成本之和。
- 结果的中文：`SUCCEEDED` 成功、`REJECTED` 结果未采用、`FAILED` 失败、`UNKNOWN` 结果不明。`payer`：`TENANT` 公司额度、`PLATFORM` 平台承担、空 “未登记”。
- 导出：把当前汇总表导出成 CSV（带 BOM，Excel 能直接打开），文件名 `ai-usage-<起>-<止>.csv`。
- 改模型价格的对话框：计量方式选“按 token”时填一档或多档（每档：输入 token 上限、输入价、输出价；最后一档上限留空表示“以上”）；选按次 / 按张 / 按秒时填一个单价。保存用 `adminApi.mutate(..., 'PUT', payload, { idempotencyKey })`。保存成功后提示“新单价从现在起生效，之前的用量不变”。
- `truncated` 为真时提示“数据太多，请缩小日期范围”。接口 503 时显示 `ErrorState`，文字用接口给的消息。

- [ ] **Step 1: 写失败测试** `admin-web/src/billing/billing.test.tsx`（`setBillingTransport({read: vi.fn(), write: vi.fn()})`，写法照 `crops/crops.test.tsx`）：
  - `renders usage grouped by company with totals`：给 3 行汇总（同一公司两行成本 `"0.010000"`、`"0.009916"`，另一行 `payer: "PLATFORM"` 成本 `"0.500000"`），页面显示该公司一行 `0.0199`、合计成本 `¥0.5199`、平台承担 `¥0.5000`。
  - `switching group mode regroups rows`：点“功能”后行变成按功能名称。
  - `shows unpriced and unreported warnings`：有 `unpriced_calls: 3` 的行和一条 `unreported` 时两条提示都出现。
  - `saving a model price sends tiers and shows the effective-from notice`：在“模型成本”里给 `qwen4-max` 填一档 `2 / 8` 保存 → `write` 被调用，路径 `/billing/models/qwen4-max`，方法 `PUT`，`payload.tiers` 为 `[{up_to_input_tokens: null, input: "2", output: "8"}]`。
  - `lists unregistered models with a register action`。
  - `export builds a csv with header and one line per row`：点导出，断言生成的文本第一行是表头、行数等于表格行数（把生成 CSV 的部分做成纯函数 `usageCsv(rows): string` 直接测）。
  - 侧栏测试 `AdminSidebar.test.tsx`：平台管理员看得到“AI 用量与成本”，公司账号看不到。
- [ ] **Step 2: 跑测试确认失败** — Run: `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/billing/billing.test.tsx src/AdminSidebar.test.tsx`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑检查确认通过**

Run: `cd admin-web && npx tsc -b --pretty false && VITE_ADMIN_MODE=demo npx vitest run src/billing/billing.test.tsx src/AdminSidebar.test.tsx && npm run build:api`
Expected: 类型检查无错误，测试通过，构建成功。

再用 demo 模式起本地页面，以平台管理员身份打开 `?workspace=billing`，三个标签都点一遍，截图留在验证记录里。

- [ ] **Step 5: Commit**

```bash
git add admin-web/src
git commit -m "feat(admin-web): 平台后台“AI 用量与成本”页"
```

---

### Task 11: 部署样例、发布脚本登记、文档

**Files:**
- Create: `deploy/billing/huahai-billing.service.example`、`deploy/billing/billing.env.example`
- Modify: `scripts/provision_sensor_database_login.py:22-27`（`IDENTITIES` 加 `"billing": ("huahai_billing_login", "huahai_billing_service")`）
- Modify: `scripts/release/deploy.py:98-104`（`OPTIONAL_UNITS` 末尾加 `"huahai-billing"`，`OPTIONAL_UNIT_CODE` 加 `"huahai-billing": "src/huahai_billing/app.py"`）、`scripts/release/test_deploy.py:74,78-79`
- Modify: `docs/DEPLOYMENT.md`（新增第 20 章；原写第 19 章，合并 main 后因锦鲤月报占用第 19 章顺延）
- Create: `docs/plans/AI_BILLING_API_CONTRACT_20261208.md`
- Test: `tests/billing/test_billing_deploy_assets.py`

**要点**
- 单元：`User=huahai-billing`、`Group=huahai-billing`；`EnvironmentFile=/etc/huahai-billing/billing.env`；`ExecStart=/opt/huahai-iot-platform/.venv/bin/uvicorn huahai_billing.app:create_billing_app --factory --host 127.0.0.1 --port 8096 --no-access-log --workers 1`；加固项照 `deploy/farm/huahai-farm-kb-recognition.service.example` 全套（不要 `StateDirectory` / `LogsDirectory`，这个进程不写文件）；另加 `MemoryMax=256M`、`CPUQuota=50%`、`Nice=5`；`[Unit]` 里 `After=network-online.target docker.service`。
- env 样例只有两行路径：`HUAI_BILLING_POSTGRES_DSN_FILE=/etc/huahai-billing/postgres.dsn`、`HUAI_BILLING_POSTGRES_PASSWORD_FILE=/etc/huahai-billing/postgres.password`。
- `docs/DEPLOYMENT.md` 第 20 章“AI 用量计量（收费系统第一期）”，小节照第 17 章排：
  1. 东西和位置一览表；执行顺序。
  2. 前提与确认点：L2，逐步要用户同意；主机负载已满，上线后看 `systemctl status huahai-billing` 的内存和 CPU。
  3. 备份。
  4. 迁移：110 → 112 → 111（111 在切换完成后再执行一次，补齐中间新增的拍照识别记录），命令模板照第 17.3 节。
  5. 建数据库登录账号：`scripts/provision_sensor_database_login.py --service billing …`，先不加 `--apply` 看一遍；口令文件 `/etc/huahai-billing/postgres.password`（0600，属主 `huahai-billing`）。
  6. 建系统用户 `huahai-billing`、目录 `/etc/huahai-billing`（0700）。
  7. 生成调用方令牌并登记：每个调用方 `openssl rand -hex 32` 写成 0600 的文件，`sha256sum` 取哈希（注意去掉换行后再算），以属主身份执行 `SELECT billing.register_caller('<名>','IOT','<METER|ADMIN>','<哈希>')`。本期登记三个：`iot-farm`（`METER`，文件 `/etc/huahai-iot-admin/billing-meter.token`）、`iot-admin-api`（`ADMIN`，`/etc/huahai-iot-admin/billing-admin.token`）、`iot-document-worker`（`METER`，`/etc/huahai-sensor-config/billing-meter.token`，属主是说明书识别进程的用户）。写明“令牌和哈希都不要贴进聊天、工单、提交”。
  8. 装单元、建第一份 drop-in、启动、核对 `curl -s 127.0.0.1:8096/v1/health`。
  9. 给调用方加环境变量并逐个重启：农事的 `farm-common.env`（一处管所有农事进程）、8081 的 `/etc/huahai-iot-admin/admin.env`（仓库里没有它的样例，两个变量 `HUAI_ADMIN_BILLING_URL`、`HUAI_ADMIN_BILLING_TOKEN_FILE` 在这一节写明）、说明书识别的 env；锦鲤评分单元和说明书识别单元各加可写的留存目录（`StateDirectory`）。**检测报告出口本期不动**（线上跑的是旧代码、没有真实调用）。
  10. 发布平台代码和网页（`scripts/release/deploy.py`）。
  11. nginx 两层各加 6 条路由（第 15.2 节的做法），各自 `nginx -t` 后重载；不登录直接访问 `/api/iot/admin/v1/billing/models` 应返回 401 或 403，返回 404 说明漏了一层。
  12. 核对：在小程序做一次拍照识别 → 平台后台“AI 用量与成本”页出现这一笔，成本和 `farm.model_usage_records` 里的一致；停掉 `huahai-billing` 再做一次识别 → 识别照常成功、留存目录里多一个文件；启动后一分钟内文件消失、页面上出现这一笔。
  13. 回退：把各进程的 `HUAI_BILLING_URL` 注释掉并重启（立即回到不计量）；停 `huahai-billing`；代码用发布脚本回滚；数据库对象可以留着不动（需要删时按 112、111、110 的回退脚本，110 在有用量时会拒绝）。
  14. 以后新增模型或换模型：到“模型成本”页登记单价；锦鲤评分换模型版本后要给新版本登记单价。
- `AI_BILLING_API_CONTRACT_20261208.md`：给以后要接入的系统看的说明，内容是“共用约定 A–D”加一段“怎么接入”（拿令牌 → 用 `huahai_billing.client` 或直接发 HTTP → 调用前 `authorize`、调用后 `usage` → 连不上时放行并留存补报），再加一段“第二期会变的地方”（`authorize` 可能返回 `allowed=false` 和原因 `NOT_ENTITLED` / `EXPIRED` / `QUOTA_EXHAUSTED`，调用方要有被拒时的表现）。

- [ ] **Step 1: 写失败测试** `tests/billing/test_billing_deploy_assets.py`：
  - `test_unit_binds_loopback_and_is_hardened`：单元样例含 `--host 127.0.0.1 --port 8096`、`User=huahai-billing`、`NoNewPrivileges=true`、`ProtectSystem=strict`、`MemoryMax=256M`，不含 `0.0.0.0`。
  - `test_env_examples_hold_only_paths`：`deploy/billing/billing.env.example` 每个非注释行的值都以 `/` 开头。
  - `test_billing_identity_is_provisionable`：`IDENTITIES["billing"] == ("huahai_billing_login", "huahai_billing_service")`。
  - 改 `scripts/release/test_deploy.py` 里写死的元组，加上 `"huahai-billing"`。
- [ ] **Step 2: 跑测试确认失败** — Run: `uv run --frozen pytest tests/billing/test_billing_deploy_assets.py -q && python3 -m unittest discover -s scripts/release -p 'test_*.py'`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — 同上命令，再加 `uv run --frozen pytest tests/admin/test_farm_deployment_assets.py tests/admin/test_phase6_deploy_assets.py -q`。再照 `docs/operations/deploy-history.md:186-195` 的脱敏自查命令对本期改动跑一遍，确认没有真实 IP、口令、令牌、姓名。
- [ ] **Step 5: Commit**

```bash
git add deploy/billing scripts docs/DEPLOYMENT.md docs/plans/AI_BILLING_API_CONTRACT_20261208.md tests/billing/test_billing_deploy_assets.py
git commit -m "docs(billing): 部署样例、发布登记、部署章节与接入说明"
```

---

### Task 12: 本地整条链路验证 + 最终审查

**Files:**
- Create: `tests/billing/test_billing_end_to_end_postgres.py`
- Modify: 本文件末尾“验证记录”

- [ ] **Step 1: 写整条链路的测试**（真库 + 真服务进程 + 真客户端 + 假百炼）：
  - 模块级夹具：自动提交连接应用 110；登记一个 `METER`、一个 `ADMIN` 调用方（令牌写到 `tmp_path` 下 0600 的文件）；用 `uvicorn.Server` 在后台线程把 `create_billing_app(store=PostgresBillingStore(以 SET ROLE huahai_billing_service 连接的工厂))` 起在 `127.0.0.1` 的一个空闲端口上。
  - `test_metered_call_lands_in_admin_summary`：`configure(BillingClient(…))`；`send = metered_transport(假 transport 返回带 usage 的 JSON)`；在 `billing_call("KB_RECOGNITION", tenant_id=…, source_id=<唯一>)` 里发一次；随后用管理令牌 `client.admin("GET", "/v1/admin/usage/summary", query={今天})` 能找到这一行，成本等于按 0.8 / 2.7 算出来的值。
  - `test_outage_then_recovery`：把客户端指向一个没人监听的端口发一次（落留存）；再把同一个留存目录交给指向真服务的客户端 `flush()` → 汇总里出现这一笔且只有一笔；再 `flush()` 返回 0。
- [ ] **Step 2: 跑全部相关测试**

Run:
```bash
scripts/dev/live_test_db.sh reset
uv run --frozen pytest tests/billing -q
uv run --frozen pytest tests --ignore=tests/farm -q -p no:cacheprovider
uv run --frozen pytest tests/farm -q
python3 -m unittest discover -s scripts/release -p 'test_*.py'
cd admin-web && npx tsc -b --pretty false && VITE_ADMIN_MODE=demo npx vitest run && npm run build:api
```
Expected: 全部通过；`tests/billing` 里 0 个 skip。与本期无关的已知失败只允许是 `scripts/ci/known_failures.txt` 里列的。

- [ ] **Step 3: 本地手点一遍**：起测试库、收费服务、8081（本地配置指向本地收费服务）、后台网页；以平台管理员登录，打开“AI 用量与成本”，给一个没价格的模型登记价格，确认 Step 1 造的用量看得到；用公司账号登录确认看不到这个入口，直接请求接口返回 403。
- [ ] **Step 4: 把命令、结果、截图位置填进“验证记录”，提交**

```bash
git add tests/billing/test_billing_end_to_end_postgres.py docs/plans/AI_BILLING_PHASE1_PLAN_20261208.md
git commit -m "test(billing): 第一期整条链路验证"
```

- [ ] **Step 5: 最终整体审查**（对整个分支相对 `origin/main` 的改动）：重点看“Review Focus”五条、计量代码有没有任何一处可能把异常抛给业务代码、有没有秘密或真实地址进了仓库、迁移是否可重跑且回退可用、nginx 路由表和代码是否一致。审查提出的问题改完后，向用户汇报，等用户同意再合并。

---

## 计划中的取舍

1. **调用方身份用“令牌哈希存数据库”，不是服务端读各调用方的令牌文件。** 这样每个令牌文件只需要它的使用者能读，收费服务不用跨用户读文件；停用一个调用方只改一行数据。
2. **每个数据库函数自己认令牌**，所以 `authorize` 只有一次数据库往返，不用在服务进程里做缓存。
3. **调用前的 `authorize` 放在 transport 包装里**，不是放在各 worker 的业务代码里。好处是只在真的要发请求的那一刻才登记，本地就能解析的文档、配置不全没发出去的调用都不会留下空记录。代价是第二期做“拒绝”时，被拒的信号要从 transport 这一层传回业务代码（到时用一个专门的异常，各调用点按设计稿 6.5 的表做降级）。
4. **用量在 `billing_call` 结束时才上报**，这样才知道结果有没有被采用。代价是进程在这之间被杀会变成“未回报”，后台单列。
5. **结果多了一种 `REJECTED`**（设计稿接口一节只写了成功、失败、不确定三种）。设计稿 6.5 要求“模型回了但结果没被采用”的不扣额度、成本单列，必须能和成功区分开。
6. **汇总接口只给最细的行，由网页自己加总。** 数据库函数不用拼动态分组，行数上限 5000；数据量大了以后（第四期看板）再加按月的预汇总。
7. **收费服务里不存公司名和塘名**（本期）。第二期做面积核定时，计费对象会带着名称登记进来。
8. **检测报告识别本期不带塘编号、也不发布到线上的出口进程。** 线上没有真实调用，出口跑的是旧代码，它的数据库契约有专门的启动检查，动它风险大于收益。
9. **`farm.koi_score_claim` 多返回两个键**（迁移 112）是本期唯一改到现有农事数据库函数的地方，为的是记下“哪口池”。

## 需要用户裁定 / 同意

- 本计划本身（L2 开发前要用户同意方案）。
- 合并到 main、执行迁移 110 / 111 / 112、建数据库账号和系统用户、装新单元、改两层 nginx、发布——每一步上线前单独请用户同意。
- `qwen3-vl-plus`、`qwen4-max` 等模型的单价：上线后由平台管理员按百炼官方价格页在“模型成本”里填。锦鲤评分每秒成本：建议先按“服务器月费 ÷ 当月秒数 × 该进程占用比例”估一个数填上，第二期定价前再校准。

## 验证记录

（实施时填写：每个任务跑过的命令、结果、截图位置。）

### Task 12（2026-12-08，分支 `claude/llm-billing` @a377809 + 本任务提交，基线 6eac214）

**测试库**：`scripts/dev/live_test_db.sh reset` 在本分支停在 `next/024`（`024 requires contract90`，与本期无关），所以改用专用容器
`HUAI_TEST_PG_NAME=huahai-billing-t12-pg16 HUAI_TEST_PG_PORT=55920 scripts/dev/live_test_db.sh up`（同样停在 024），再以属主身份按序手工执行
`next/025 … 101`，然后从主库克隆审计库 `huahai_farm_audit_live`，再对主库执行 110 → 112 → 111（审计库只补 112），最后按脚本格式手写
`.local/farm-dev/{owner,runtime,audit-owner,audit-runtime}-dsn`。脚本本身未改。审计库要在 110 **之前**克隆：否则审计库里也有授给
`huahai_billing_service` 的对象，110 回退脚本 `DROP ROLE huahai_billing_service` 会因为“别的库还有依赖”失败（见下方问题 2）。每次需要“干净库”都按这个流程重建。

**Step 1**：新增 `tests/billing/test_billing_end_to_end_postgres.py`（真库 + 后台线程里的 uvicorn 收费服务 + 真 `BillingClient` + 假百炼 transport），2 个用例都通过：
计量调用落进管理汇总且成本按 0.8 / 2.7 算对；收费服务不可达时用量落留存、换指向真服务的客户端 `flush()` 补报 1 笔且只 1 笔、再 `flush()` 返回 0。

**Step 2**（Python 用 `uv run --frozen --all-extras python -m pytest`；每类失败都在 `scripts/ci/known_failures.txt` 和基线 6eac214 的临时 worktree 上核对过）：

| 命令 | 结果 | 结论 |
|---|---|---|
| `pytest tests/billing -q`（干净库） | 65 passed，0 skip | 通过 |
| `pytest tests --ignore=tests/farm -q -p no:cacheprovider`（照 CI 加 `--with-requirements deploy/remote-sensing/requirements.lock`，否则 4 个遥感用例缺 numpy 收集失败） | 3659 passed / 448 skipped / 14 failed | 12 条都在 known_failures.txt 且基线同样失败；另 2 条 `tests/farm_integration/test_iot_postgres.py`（需库，CI 不跑）在基线对同一个库同样失败——全部既有 |
| `pytest tests/farm -q`（加 `--continue-on-collection-errors`；不加时第 1 个收集错误 `test_channel_calibrations_postgres.py` 找不到 `test_postgres_calibration_adapter` 就中止，基线相同） | 干净库：分支 4454 passed / 231 failed / 192 errors；基线 4433 passed / 229 failed / 192 errors | 失败集合逐条对比：基线有的分支都有，分支多出的只有本期新增的 2 个用例（`test_kb_recognition_worker_postgres.py::test_kb_success_is_metered`、`::test_kb_invalid_result_is_metered_as_rejected`），失败原因与同文件里基线也失败的 14 条相同（整套跑时库被前面的用例改过，`farm.kb_recognition_claim` 不存在）；该文件在干净库单独跑 17 passed。其余失败来自写死的端口（55461 / 55239 / 55811 等）、库名断言、共享库互相污染和测试替身过时，与本期无关 |
| `python3 -m unittest discover -s scripts/release -p 'test_*.py'` | 29 OK | 通过 |
| `cd admin-web && npm ci && npx tsc -b --pretty false` | 0 错误 | 通过 |
| `VITE_ADMIN_MODE=demo npx vitest run` | 2925 passed / 8 failed | 8 条都在 `CommandScreen.aeration.test.tsx`、`ScreenDisabledEntries.test.tsx`，基线同两个文件同样 8 failed——既有 |
| `npm run build:api` | 通过 | 通过 |

nginx 后台路由表那条既有失败（`test_nginx_route_map_exactly_matches_current_admin_openapi`）的差异只有 `role-definitions` 三行，收费路由与代码一致。

**Step 3 本地手点**（全部只听 127.0.0.1，没碰任何远程主机）：收费服务用真库 store（`SET ROLE huahai_billing_service`）起在 58096；
8081 用 `create_admin_app(InMemoryAdminRepository, billing_client=真 BillingClient + 本地登记的 ADMIN 令牌)` 起在 58081（账号和口令照
`tests/admin/test_billing_admin_api.py` 的本地测试账号，库里没有可直接用的本地平台管理员）；`admin-web` 以
`VITE_ADMIN_MODE=api VITE_ADMIN_LOCAL_API=http://127.0.0.1:58081` 起在 4193。内存仓库读不出总览，首页显示“管理数据暂不可用”，但侧栏和收费页面不受影响。

- 平台超管：侧栏“人员与公司 → AI 用量与成本”能进；用量页能看到 Step 1 造的两笔（12000/3000 → ¥0.0177、10000/2000 → ¥0.0134）。截图 `.local/billing-t12/01-usage-summary-platform.jpg`。
- “模型成本”给没价格的 `qwen4-max` 登记一档本地测试价（输入 2.4 / 输出 9.6，仅为测试值，不是官方价）→ 列表显示新价，库里 `billing.model_prices` 新增一行、`created_by` 是后台用户编号而不是网页传的值。截图 `.local/billing-t12/02-price-dialog-qwen4-max.jpg`、`03-models-after-save.jpg`。
- 公司管理员：侧栏“人员与公司”下只有“人员”，直接打开 `?workspace=billing` 被带回首页；在页面里直接请求 `GET /billing/models`、`/billing/features`、`/billing/usage/summary` 都返回 403 `ROLE_FORBIDDEN`。截图 `.local/billing-t12/04-company-no-billing-entry.jpg`。

**发现的问题（未改代码，交终审裁定）**：
1. 计费区库测试不能在同一个库上重跑：`test_billing_111_postgres.py` 的 4 个用例假定 `billing.usage_records` 为空，而 `test_billing_store_postgres.py`、本任务的端到端测试和 `tests/farm` 里的计量用例都会真提交用量行。干净库第一次跑 65 passed，同库再跑 111 那 4 个就失败。
2. 照 `live_test_db.sh up` 的顺序（先跑完全部 `next/*.sql` 再克隆审计库），审计库里也会有收费区对象，`test_billing_110_postgres.py::test_migration_reruns_and_down_refuses_with_data` 会因为 110 回退脚本 `DROP ROLE huahai_billing_service` 遇到别的库还有依赖而失败。线上如果同一实例里有别的库也装了 110，回退也会这样失败。
3. 合并提醒：origin/main（99cda07）在基线之后给 `docs/DEPLOYMENT.md` 加了第 19 节（锦鲤月报），本分支的收费服务也用第 19 章，合并时要重新编号。（已处理：本地合并 origin/main 时收费章改为第 20 章，引用一并更新。）
