注：本计划的迁移 078–083 已于 2026-12-07 改编号为 094–099（排在已上线的 090–093 之后）

# 承保基地 AI 分析报告 第 1 期（月报，先含鱼塘和气象）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 每个保险期月份结束后的第二天早上 6 点，系统自动给“一家保险公司 × 一个基地”生成一份带图表的《承保基地月度AI分析报告》PDF（鱼塘水质 + 基地气象站）；保险公司的人在小程序里查看和下载；平台给养殖公司开通后，这家公司的人能看同内容的公司版。

**Architecture:** 新建平台级的三张报告表（报告 / 任务 / 版本）和一张公司开通表，全部经 `SECURITY DEFINER` 函数读写。生成是一个新的轮询任务 `ai-reports`（照 `quality-reports` 的租约、退避、哈希、私有目录做法），在养殖公司的任务身份下取数。取数 → 纯函数统计（20 时气象日、雨量差值法、完整率、标准线对照）→ 一份 JSON 快照 → 同一份快照渲染保险公司版和公司版两个 PDF。AI 只写小结和风险提示两处，逐句核对数字。

**Tech Stack:** PostgreSQL（迁移 078 / 079 / 080）、Python 3（`src/huahai_iot_farm`、`src/huahai_iot_admin`）、reportlab 4（`platypus` + `reportlab.graphics`，不加新依赖）、React + TypeScript + vitest（admin-web）、原生微信小程序 + `node --test`（另一个仓库）。

**Spec:** `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（2026-12-05 定稿）§3、§4、§6、§7.4、§9.1、§9.3、§13.2、§13.3、§14 第 1 行、§15。样稿：`docs/plans/mockups/insurer-crop-ai-report-20261204/`（`FIG1`、`FIG2`、`FIG3`、`FIG6_POND_DO`、`FIG7_POND_WATER_TEMP`）和设计稿开头的样稿链接里的 ⑧⑨⑩⑪。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。整件事是 **L2**（`docs/operations/release-tiers.md`）：合并、发布、执行迁移各要用户单独同意。
- 平台基线：分支 `claude/insurer-crop-reports-20261204`（从 `origin/main` @ee7c622 开出，只多了设计稿）。各任务从它开分支，做完合回它。小程序基线：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261203-species` @58512fc，新开分支 `claude/mini-ai-reports-20261205`。
- 物联网两个仓库是**公开**的：提交、测试数据、文档里不能出现密码、密钥、令牌、真实手机号、真实公司名和保险公司名。
- 迁移放 `sql/baseline/next/078…080`，回退放 `sql/baseline/next/rollback/NNN_名字_down.sql`；写法照 077（中文文件头、`SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'`、开头检查上一个迁移已执行、回退开头检查没有更晚的迁移、可重复执行、`SECURITY DEFINER` + `SET search_path=pg_catalog`、`REVOKE ALL … FROM PUBLIC`、只授点名角色）。
- 报告只认**真实设备上报的合格读数**：测试公司、测试基地（`source_type='TEST_GENERATOR'` 或 `data_truth='TEST_ONLY'`）不出报告；测试读数、质量不是 `GOOD` 的读数、标定未确认的读数不进统计。
- 没有数据的地方写“无数据”，曲线断开，**不插值、不补线**。
- 没有标准依据的项目不设线、不下结论，只列实测值。标准线只用 §9.1、§9.3 列出的那几条。
- 时间一律北京时间（`Asia/Shanghai`）。气象的“一天”= 前一日 20:00:01 到当日 20:00:00，记在当日；水质、预警、养殖记录、完整率按 0 点到 24 点。
- 保险公司看不到没授权的塘和没开的数据种类（含报告里的某一节）；授权到期、收回、或报告里任何一口塘不在授权范围内，报告在列表里不出现、打不开。拿不到一律 404。
- 养殖公司的人在任何接口、任何 PDF 里都看不到保险公司的名字、编号、授权信息。没开通的公司看不到任何一期。
- 报告和交给大模型的内容里不出现任何人名、手机号；交给大模型的内容里也不出现公司名、保险公司名、基地名、塘口名（塘口用“塘口A / 塘口B”代称）。
- 固定句原样使用：**“AI 分析仅作辅助参考；实测数据和化验单原件是依据。”**
- 界面和报告全中文，不出现技术词。抬头“华海AI农业”。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例；只跑本任务相关的测试。`tests/farm` 全量只在 Task 20 跑一次。
- 禁止 `git stash`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。

## Review Focus

1. **保险期起始日是 29、30、31 日**：各期起止日不能漂移、不能重叠、不能漏天（Task 1 的用例）。
2. **雨量计数器在数据中断期间清零**：不能算出负雨量，也不能把中断跨日的雨量算到某一天去判“大雨”（Task 2 的用例）。
3. **报告生成后授权范围缩小**（去掉一口塘、关掉“报告和检测资料”、授权到期）：保险公司列表和下载都必须立刻拿不到（Task 13 的用例）。
4. **养殖公司用户拿保险公司版的文件编号去换下载凭据**：必须 404；公司列表的返回里不能有任何保险字段（Task 14 的用例）。
5. **整期一条合格读数都没有，或只有测试读数**：不出报告、不调用大模型、不反复重试（Task 12 的用例）。

## 本期不做（都有去处）

- 季度报告、年度报告：表结构和编号已留好位置（`period_kind` 含 `QUARTER`、`YEAR`），调度只排月报。等季度、年度的图表样稿给用户看过后另写一份计划（保险期满 3 个月才会出第一份季度报告）。
- 地块、土壤、氮磷钾、作物低温线：第 2、3 期。本期只收 `unit_type='POND'` 的单元。
- 第六节接病害知识库：本期 AI 风险提示只依据本期实测数字。接知识库放到第 4 期一起做。
- 保险大屏上的报告列表、微信提醒、邮件、人工审核、收费：设计稿 §3 已写明不做。
- 大屏和小程序上的“近 24 小时雨量”：属于气象站实测显示，在第 2 期（设计稿 §7）。本期只在报告里用雨量。

## 查实的现状（2026-12-05，@ee7c622）

1. 质量报告链路：`quality_report_worker.run_once`（`:675-799`）= 领任务 → 冻结截止时间 → 只读取数 → 内容哈希 → 模型解读 → 写 PDF 到 `service.private_storage_root / str(asset_id)`（0600）→ 登记 `farm.media_assets` → 写版本。常量 `LEASE_SECONDS=600`、`MAX_ATTEMPTS=3`、`RETRY_SECONDS=30`。
2. 读数入口 `farm.quality_report_channel_rows`（110:117）和 `farm.quality_report_weather_rows`（110:223）都绑定质量报告任务的租约，别的任务用不了；返回列 `event_id, observed_at_ms, received_at, frozen jsonb, provenance jsonb, channel|source_context jsonb`。
3. 合格读数的判定：水质在 `quality_report_analysis.py:240-258`（测试资料 → 非现场实测 → 归属待核 → 质量待核 → 标定未确认 → 非有效数值）；气象在 `quality_report_weather_observed.py:168-189`。
4. 指标编码（`src/huahai_iot/metrics.py`）：水温 41201、pH 41202（登记状态是“待确认”，照样按合格读数的规则筛）、溶解氧 41206；气温 41101、相对湿度 41102、气压 41103、风速 41104、风向 41115、雨量 41117。
5. 气象站是基地级的：`farm.alert_weather_source_versions` 的 `observed_point_ids`（073:63）；按版本和 31 天分块取数的写法在 `quality_report_weather_observed.extract`（`:308` 起）。
6. 预警处置：`farm.alerts`（005:58，`severity`、`handling`、`handled_at`）+ `farm.alert_logs`（005:98，`kind='HANDLED'` 行的 `measures text[]`）；中文名 `farm/models.py:979 MEASURE_LABELS`；读法参考 `quality_report_facts.period_alerts`（`:20-79`）。
7. 养殖记录和照片的读法：`quality_report_facts.py:338-397`。
8. 模型：`quality_report_llm.BailianReportAnalysis.analyze`（`:202`）把提示词和校验写死在方法里，不读响应里的 `usage`。
9. 轮询任务：`runtime_tasks.TASKS`（`:31-39`）+ `task_scopes.TASKS`（`:11`）+ SQL `farm.runtime_task_scopes`（最新定义 076:513，逐字继承）。每个任务一个 systemd 进程，例子 `deploy/farm/huahai-farm-quality-reports.service.example`。
10. 保险表（070）是平台级的：属主 `huahai_owner`、不开行级安全、运行账号只能经函数读写。`farm.insurer_grants.valid_from/valid_until` 是 `timestamptz`；授权展开 `farm.insurer_grant_unit_rows(p_insurer)`（070:148，不按时间过滤）；保险身份 `farm.current_insurer()`（072:39）。
11. 保险接口：`insurer_api.Ctx.who / companies`（`:51`、`:70`）；跨公司列表的写法 `insurer_alerts.py:69-91`；文件凭据 `insurer_media.py:146-266`（120 秒、`X-Farm-Media-Grant`、绑定人和会话）。每条 `/insurer/` 路由都要写进 `deploy/farm/nginx-farm-route-map.conf.example`，由 `tests/farm/test_alert_nginx_routes.py:130` 检查。
12. 公司下载：`media._asset_access`（`media.py:96`）按 `upload_purpose` 分派；**不认识的用途会落到照片逻辑**，所以新用途必须在它前面加分支。`upload_purpose` 的 CHECK 现在不含 AI 报告。
13. 平台后台：`insurer_admin.install_insurer_routes`（`:255`）、`require_platform`（`:277`）、`command_value`（`:298`）、审计 `admin_rpc.insurer_write_audit`（070:203）。按公司的平台开关没有先例；全平台开关的先例是 047（表 + 事件表 + `admin_rpc` 函数 + `platform_settings.py`）。
14. admin-web：`insurers/InsurersPage.tsx` 的 Tabs（`:184-193`）、`InsurerGrants.tsx`、`insurers.api.ts`（`setInsurersTransport` 注入假传输层）；公司列表 `organizations/OrganizationPage.tsx`（`canManage` 在 `:38`），先例 `CompanyTypeChange.tsx`。
15. 小程序：保险分包 `miniprogram/insurer/`（`shared.js` 的 `define / api`、`files.js`、`components/tabs/index.js:2-6` 写死三个 Tab）；公司“报告”页 `pages/reports/index.*`（`.report-tabs` 切换在 `index.wxml:7`）。`npm test` 只跑 `tests/*.test.js`，保险测试是 `.test.cjs`，要单独跑。
16. 线上从没生成过质量报告；`reportlab.graphics` 仓库里没有任何用法；`pillow` 在 `uv.lock` 里（13.0.0）。

## 数据约定（所有任务共用）

### A. 数据库对象（078 / 079 / 080 产出，Python 任务照这里用）

**表**（属主 `huahai_owner`，不开行级安全，对 `PUBLIC` 和 `huahai_farm_runtime` 收回全部权限）

- `farm.insurer_grants` 加两栏：`insured_from date`、`insured_until date`；约束 `insurer_grants_insured_check`：两栏同空或同有，且 `insured_until >= insured_from`。`BEFORE INSERT` 触发器 `insurer_grants_default_insured`：两栏为空时填成授权有效期的北京日期（结束日 = `(valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1`）。已有的授权保持为空。
- `farm.ai_reports`：`report_id uuid PK`、`grant_id`、`insurer_id`、`organization_id`、`station_id`、`insured_from date`、`period_kind`（`MONTH`/`QUARTER`/`YEAR`）、`period_index int`、`period_start date`、`period_end date`、`insurer_no text UNIQUE`、`company_no text UNIQUE`、`latest_version int`、`state`（`PENDING`/`READY`/`EMPTY`/`FAILED`，默认 `PENDING`）、`created_at`、`updated_at`；`UNIQUE(grant_id, station_id, insured_from, period_kind, period_index)`。
- `farm.ai_report_jobs`：`job_id uuid PK`、`report_id`、`organization_id`、`status`（`PENDING`/`RUNNING`/`SUCCEEDED`/`FAILED`）、`reason`（`SCHEDULED`/`ADMIN_REGENERATE`）、`requested_by_admin uuid`、`data_cutoff_at`、`lease_token`、`lease_until`、`attempts int DEFAULT 0`、`llm_attempted_at`、`llm_input_sha256`、`llm_result jsonb`、`result_version int`、`error text DEFAULT ''`、`created_at`、`updated_at`；部分唯一索引 `ai_report_one_open(report_id) WHERE status IN ('PENDING','RUNNING')`。
- `farm.ai_report_versions`：`report_id`、`version int`、`content_sha256`、`payload jsonb`、`unit_ids uuid[]`、`insurer_asset_id uuid`、`company_asset_id uuid`（可空）、`insurer_pdf_sha256`、`company_pdf_sha256`、`llm_calls int`、`llm_input_tokens int`、`llm_output_tokens int`、`data_cutoff_at`、`created_at`；`PK(report_id, version)`、`UNIQUE(report_id, content_sha256)`；挂 `farm.reject_history_mutation()` 触发器（只增不改）。
- `farm.company_ai_report_access(organization_id PK, enabled boolean DEFAULT false, version bigint DEFAULT 1, updated_by, updated_at)` 和只追加的 `farm.company_ai_report_access_events(event_id bigserial, organization_id, enabled_from, enabled_to, version, reason, actor, created_at)`（`reason` 1–200 字）。
- `farm.media_assets.upload_purpose` 的 CHECK 加 `'AI_REPORT_INSURER'`、`'AI_REPORT_COMPANY'`。

**编号**：`insurer_no = 'AIR-' || 类型字母 || 两位期次 || '-' || 期初yyyymmdd || '-' || 6 位大写十六进制`，`company_no` 把前缀换成 `AIC-`、末尾 6 位另取；两处的 6 位分别取 `sha256(report_id || ':I')`、`sha256(report_id || ':C')` 的前 6 位。类型字母 `M`/`Q`/`Y`。例：`AIR-M01-20261117-3FA9C1`。

**函数**

| 函数 | 给谁 | 作用和返回 |
|---|---|---|
| `admin_rpc.insurer_grant_set_insured(p_grant_id uuid, p_from date, p_until date, command_value jsonb) → jsonb` | 后台 | 改保险期；审计 `route_key='insurer.grant.insured'`；返回 `{grant_id, insured_from, insured_until}` |
| `admin_rpc.company_ai_report_access_list() → jsonb` | 后台 | `{items:[{organization_id, enabled, version, updated_at}]}`（没有记录的公司不在里面，等于没开通） |
| `admin_rpc.company_ai_report_access_set(p_organization_id uuid, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb) → jsonb` | 后台 | 开关；版本不符报 `HUAI_REASON:VERSION_CONFLICT`；写事件表和审计 `company.ai_report_access.update` |
| `admin_rpc.insurer_ai_report_list(p_insurer_id uuid) → jsonb` | 后台 | `{grants:[{grant_id, organization_name, insured_from, insured_until, status, valid_until}], reports:[{report_id, grant_id, organization_name, station_name, kind, index, period_start, period_end, state, latest_version, generated_at, job_status, job_error, has_company_version}]}` |
| `admin_rpc.insurer_ai_report_regenerate(p_report_id uuid, command_value jsonb) → jsonb` | 后台 | 建一条 `ADMIN_REGENERATE` 任务，报告状态改回 `PENDING`；已有未完成任务报 `HUAI_REASON:CONFLICT`；审计 `insurer.ai_report.regenerate` |
| `farm.ai_report_grants() → jsonb` | 任务 | 当前公司（`farm.company()`）里可出报告的授权：`[{grant_id, insurer_id, insured_from, insured_until, station_ids:[…]}]`。条件见下 |
| `farm.ai_report_enqueue(p_grant uuid, p_station uuid, p_kind text, p_index int, p_start date, p_end date) → uuid` | 任务 | 条件满足且 `p_end` 早于北京今天时，建报告和 `SCHEDULED` 任务；已存在返回 `NULL` |
| `farm.ai_report_claim() → jsonb` | 任务 | 领当前公司的一条任务（`FOR UPDATE SKIP LOCKED`；`PENDING`，或 `RUNNING` 租约过期，或 `FAILED` 且 `attempts<3` 且到了重试时间）；租约 600 秒；首次领取时写 `data_cutoff_at`。返回 `{job_id, lease_token, report_id, grant_id, station_id, kind, index, period_start, period_end, insurer_no, company_no, data_cutoff_at, attempts, reason, next_version, llm_attempted_at, llm_input_sha256, llm_result}`，没有任务返回 `NULL` |
| `farm.ai_report_context(p_job uuid, p_token uuid) → jsonb` | 任务 | `{station:{station_id, name, time_zone}, insurer_name, company_name, company_enabled, categories:[…], units:[{unit_id, name, code}], weather_versions:[{version, observed_point_ids, from_ms, until_ms}]}`。`units` 是此刻这条授权在这个基地里的在用塘口 |
| `farm.ai_report_channel_rows(p_job uuid, p_token uuid, p_unit uuid, since_ms bigint, until_ms bigint)` | 任务 | 返回列和 `farm.quality_report_channel_rows` 完全相同；只给租约有效、单元在 `ai_report_context` 范围内、`received_at <= data_cutoff_at` 的读数；单次最多 31 天 |
| `farm.ai_report_weather_rows(p_job uuid, p_token uuid, p_station uuid, p_version bigint, since_ms bigint, until_ms bigint)` | 任务 | 返回列和 `farm.quality_report_weather_rows` 完全相同；租约检查同上 |
| `farm.ai_report_renew(p_job uuid, p_token uuid) → boolean` | 任务 | 续租 600 秒 |
| `farm.ai_report_save_llm(p_job uuid, p_token uuid, p_input_sha256 text, p_result jsonb) → void` | 任务 | 调模型前先记 `llm_attempted_at`（`p_result` 传 `NULL`），拿到结果后再记结果 |
| `farm.ai_report_finish(p_job uuid, p_token uuid, p_version jsonb) → int` | 任务 | `p_version = {content_sha256, payload, unit_ids, insurer_asset_id, company_asset_id, insurer_pdf_sha256, company_pdf_sha256, llm_calls, llm_input_tokens, llm_output_tokens}`。同一 `content_sha256` 已有版本时不新增，返回那一版的版本号；否则写新版本、报告 `READY`、任务 `SUCCEEDED` |
| `farm.ai_report_empty(p_job uuid, p_token uuid) → void` | 任务 | 整期没有合格读数：报告 `EMPTY`，任务 `SUCCEEDED`，不写版本 |
| `farm.ai_report_fail(p_job uuid, p_token uuid, p_error text, p_retry_seconds int) → void` | 任务 | 任务 `FAILED`；`p_retry_seconds` 为 `NULL` 表示不再重试，同时报告 `FAILED` |
| `farm.insurer_ai_reports() → jsonb` | 保险接口 | `{grants:[{grant_id, organization_name, station_id, station_name, insured_from, insured_until}], reports:[{report_id, grant_id, station_id, kind, index, period_start, period_end, insurer_no, version, generated_at}]}`，只含当前保险人员此刻可见的 |
| `farm.insurer_ai_report_asset(p_report uuid) → jsonb` | 保险接口 | 此刻可见时返回 `{asset_id, organization_id, content_type, byte_size}`，否则 `NULL` |
| `farm.insurer_ai_reports_preview(p_insurer uuid) → jsonb` | 保险接口（平台预览） | 形状同 `farm.insurer_ai_reports()`，按 `p_insurer` 此刻可见的算；认人口径同 075 `farm.insurer_preview`（`farm.platform_super_admin='true'` 且 `farm.admin_id` 不为空、保险公司在用），不满足时两栏为空数组 |
| `farm.insurer_ai_report_asset_preview(p_insurer uuid, p_report uuid) → jsonb` | 保险接口（平台预览） | 形状同 `farm.insurer_ai_report_asset`；认人同上，不满足或不可见时 `NULL` |
| `farm.company_ai_reports() → jsonb` | 公司接口 | `{enabled, items:[{report_id, station_id, station_name, kind, index, period_start, period_end, company_no, version, generated_at, asset_id}]}`；没开通时 `items` 为空。返回里**没有任何保险字段**。只算授权当前保险期的报告行（报告 `insured_from` 等于授权此刻的，改了保险期旧那串随之消失）。同一基地有几家保险公司（几条授权）各出一串报告时只露一串（“先来的那一串占住它的窗口”）：按授权在这个基地最早一行（当前保险期）报告的建立时间排先后（同时刻 `grant_id` 小者在前）；排在前面的授权的报告行（任何状态，有没有版本都算）占住与之重叠（两头都算）的同周期种类窗口，后面授权的这些报告对公司不出现；候选的最新版不带公司版时该窗口就是没有，不拿后面的顶上；首次生成、重新生成都不换 |
| `farm.company_ai_report_asset_station(p_asset uuid) → uuid` | 公司接口 | 这个文件是当前公司一份可见报告（规则同上）最新版的公司版、且公司已开通时，返回基地编号；否则 `NULL` |

**可出报告的条件**（`ai_report_grants`、`ai_report_enqueue`、`ai_report_context` 共用）：授权未收回、保险期已填、`categories` 含 `DOCUMENTS`；保险公司 `ACTIVE`；公司 `ACTIVE`、不是测试公司；基地在用、不是测试基地，且在这条授权里至少有一口在用的塘。**不看授权有效期**（最后一期要在保险期结束后才生成）。

**保险公司此刻可见的条件**（`insurer_ai_reports`、`insurer_ai_report_asset` 共用）：调用人是这家保险公司的在用人员（大屏幕账号不算）；保险公司 `ACTIVE`；授权未收回、现在在有效期内、`categories` 含 `DOCUMENTS`；报告已有最新版本（不看 `state`，重新生成中或失败时旧版照常可见）；最新版本的 `unit_ids` 全部在这条授权此刻展开的单元里。

### B. 报告快照（`ai_report_versions.payload`，Task 10 产出，Task 11、12 使用）

所有数值都是字符串（已按显示位数取好）；没有数据是 `null`。

```json
{
  "schema": "ai-report-facts-v1",
  "kind": "MONTH", "index": 1,
  "period": {"start": "2026-11-17", "end": "2026-12-16", "data_from": null},
  "categories": ["PROFILE", "READINGS", "DEVICES", "ALERTS", "RECORDS", "PHOTOS", "DOCUMENTS", "WEATHER"],
  "station_name": "…",
  "units": [{"key": "u1", "alias": "塘口A", "name": "1 号塘", "species": "罗非鱼", "area": "3.2 亩", "devices": "水质探头 1", "completeness": "99.3", "alerts": 1}],
  "completeness": {"days": ["2026-11-17"], "overall": "99.1",
    "rows": [{"key": "u1", "label": "1 号塘", "daily": ["100.0", null], "overall": "99.3"},
             {"key": "weather", "label": "气象站", "daily": ["100.0"], "overall": "98.2"}]},
  "weather": {"days": ["2026-11-17"], "valid_days": 30,
    "tmax": ["27.4"], "tmin": ["18.2"], "tmean": ["22.9"], "wind_max": ["3.8"],
    "rain": [{"mm": "0.0", "incomplete": false}],
    "rain_total": "50.6", "rain_days": 4, "rain_unassigned": "0.0", "rain_resets": 0,
    "humidity_mean": "71",
    "tmax_period": {"value": "27.4", "day": "2026-11-17"},
    "tmin_period": {"value": "8.6", "day": "2026-12-11"},
    "wind_max_period": {"value": "12.4", "day": "2026-12-09"},
    "wind_rose": ["0.021"],
    "hazards": [{"day": "2026-11-23", "label": "大雨", "text": "日雨量 31.8 mm", "standard": "GB/T 28592-2012"}]},
  "water": {"units": [{"key": "u1", "valid_days": 30,
      "do": {"mean": "6.8", "min": "4.2", "days_ok": 30, "days_judged": 30, "below3_minutes": 0, "below3_days": []},
      "temp": {"min": "19.0", "max": "23.0"},
      "ph": {"min": "7.2", "max": "8.1", "days_out": 0}}],
    "days": ["2026-11-17"],
    "do_daily_min": {"u1": ["5.6"]}, "temp_daily_mean": {"u1": ["23.0"]}},
  "alerts": {"total": 6, "handled": 6,
    "items": [{"opened_at": "2026-11-22 05:40", "unit": "2 号塘", "text": "溶解氧偏低 3.8 mg/L", "severity": "预警", "handled_at": "2026-11-22 06:05", "measures": ["开增氧机"]}]},
  "records": {"units": [{"key": "u1", "feed_kg": "1860", "feed_days": 28, "dead_count": 12, "events": "无"}]},
  "photos": [{"asset_id": "…", "taken_at": "2026-11-24 04:40", "unit": "2 号塘"}],
  "review": ["大雨 1 天（11-23，31.8 mm）"],
  "missing": ["2 号塘 11-25 完整率低于 95%"],
  "standards": [{"code": "GB 11607-89", "name": "渔业水质标准", "use": "溶解氧、pH"}],
  "ai": {"state": "READY", "summary": [{"text": "…", "evidence_ids": ["…"], "source": "AI", "severe": false}], "risks": [],
         "prompt_version": "AI_REPORT_INTERPRETATION_5", "calls": 1, "input_tokens": 0, "output_tokens": 0}
}
```

- `weather`、`water`、`alerts`、`records`、`photos` 这五个键：授权没开对应种类时**整个键不出现**（`WEATHER` → `weather`；`READINGS` → `water` 和 `completeness`；`ALERTS` → `alerts`；`RECORDS` → `records`；`PHOTOS` → `photos`）；开了但没有数据时是 `null`（`photos` 是 `[]`）。
- `ai.state`：`READY`、`OFF`（开关没开或没配置）、`REJECTED`（全部被丢掉）、`FAILED`。
- `period.data_from`：本期最早的合格读数晚于期初时，写那一天；否则 `null`。

### C. 接口

农事侧（前缀 `/api/iot/farm/v1`）

- `GET /insurer/ai-reports` → `{items:[{station_id, station_name, organization_name, MONTH:[报告…], QUARTER:[], YEAR:[], upcoming: {kind, index, period_start, period_end, available_on} | null}]}`；报告 `{report_id, title, period_label, report_no, version, generated_at}`，新的在前。
- `POST /insurer/ai-reports/{report_id}/access` → `{url, headers:{"X-Farm-Media-Grant": …}, expires_at}`；`url` 固定是 `/api/iot/farm/v1/insurer/ai-reports/{report_id}/download`。
- `GET /insurer/ai-reports/{report_id}/download` → PDF 文件。
- `GET /organizations/{organization_id}/ai-reports` → `{enabled, can_download, items:[{report_id, station_id, station_name, title, period_label, report_no, version, generated_at, asset_id}]}`。下载走现有 `POST …/media/{asset_id}/access-url`。

后台（前缀 `/api/iot/admin/v1`，都要平台超级管理员）

- `GET /insurers/{insurer_id}/ai-reports`
- `PUT /insurers/{insurer_id}/grants/{grant_id}/insured-period`，请求体 `{insured_from, insured_until}`（`YYYY-MM-DD`）
- `POST /insurers/{insurer_id}/ai-reports/{report_id}/regenerate`
- `GET /organizations/ai-report-access`、`PUT /organizations/{organization_id}/ai-report-access`，请求体 `{enabled, expected_version, reason}`

文字约定：`title` = “承保基地月度AI分析报告”；`period_label` = “2026-11-17 至 2026-12-16（保险期第 1 个月）”。

## 任务总览与并行

| 批 | 任务 | 互相不冲突，可同时做 |
|---|---|---|
| 一 | T1 期次、T2 雨量、T3 统计、T4 标准线、T5 图表、T6 模型、T7 迁移 078 | 全部可同时 |
| 二 | T8 迁移 079、T9 迁移 080（都要 T7）；T11 PDF（要 T4、T5） | 三个可同时 |
| 三 | T10 取数（要 T2、T3、T4、T8）；T13 保险接口、T14 公司接口、T15 后台接口（要 T9；T13、T14 还要 T1） | 四个可同时 |
| 四 | T12 生成任务（要 T1、T6、T10、T11）；T16 后台网页（要 T15）；T17、T18 小程序（要 T13、T14 的接口约定） | 四个可同时（T17、T18 在小程序仓库，各改各的文件） |
| 五 | T19 部署配置和文档；T20 联调和验收记录 | 先 T19 后 T20 |

T8、T9 合回后，重建本地测试库（`scripts/dev/live_test_db.sh up`，照前几期的做法），后面的接口测试才有新表。

---

### Task 1：期次日期

**Files:**
- Create: `src/huahai_iot_farm/ai_report_periods.py`
- Test: `tests/farm/test_ai_report_periods.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Period: kind: str; index: int; start: date; end: date`（起止都含当天）
  - `month_period(insured_from: date, insured_until: date, index: int) -> Period | None`
  - `due_months(insured_from: date, insured_until: date, now: datetime) -> list[Period]`
  - `next_month(insured_from: date, insured_until: date, now: datetime) -> tuple[Period, date] | None`（还没到生成时间的最近一期，和它可以看的日期）
  - `period_label(period: Period) -> str`、`TITLES = {"MONTH": "承保基地月度AI分析报告", "QUARTER": "承保基地季度AI分析报告", "YEAR": "承保基地年度AI分析报告"}`
  - `LOCAL = ZoneInfo("Asia/Shanghai")`、`GENERATE_HOUR = 6`

规则：第 k 期的起始日 = 保险期起始日加 k−1 个月，目标月没有这一天时取该月最后一天；每一期都从保险期起始日直接推（不从上一期推）；结束日 = 第 k+1 期起始日的前一天，超过保险期结束日时截到结束日；起始日晚于保险期结束日的期不存在。一期“到期”= 北京时间已到结束日次日 06:00。

- [ ] **Step 1: 写失败的测试**

```python
def test_month_periods_follow_the_insured_start_day():
    f, u = date(2026, 11, 17), date(2027, 11, 16)
    assert month_period(f, u, 1) == Period("MONTH", 1, date(2026, 11, 17), date(2026, 12, 16))
    assert month_period(f, u, 12) == Period("MONTH", 12, date(2027, 10, 17), date(2027, 11, 16))
    assert month_period(f, u, 13) is None

def test_start_on_the_31st_does_not_drift_or_overlap():
    f, u = date(2026, 1, 31), date(2027, 1, 30)
    got = [month_period(f, u, k) for k in (1, 2, 3)]
    assert [(p.start, p.end) for p in got] == [
        (date(2026, 1, 31), date(2026, 2, 27)),
        (date(2026, 2, 28), date(2026, 3, 30)),
        (date(2026, 3, 31), date(2026, 4, 29))]

def test_last_period_is_cut_at_the_insured_end():
    assert month_period(date(2026, 11, 17), date(2026, 12, 31), 2) == \
        Period("MONTH", 2, date(2026, 12, 17), date(2026, 12, 31))

def test_due_only_after_six_on_the_next_morning():
    f, u = date(2026, 11, 17), date(2027, 11, 16)
    at = lambda h, m: datetime(2026, 12, 17, h, m, tzinfo=LOCAL)
    assert due_months(f, u, at(5, 59)) == []
    assert [p.index for p in due_months(f, u, at(6, 0))] == [1]
    assert next_month(f, u, at(5, 59)) == (month_period(f, u, 1), date(2026, 12, 17))

def test_label():
    assert period_label(month_period(date(2026, 11, 17), date(2027, 11, 16), 1)) == \
        "2026-11-17 至 2026-12-16（保险期第 1 个月）"
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_periods.py -q`，预期：导入失败。
- [ ] **Step 3: 实现上面的五个名字**（只用标准库 `datetime`、`calendar`、`zoneinfo`）。
- [ ] **Step 4: 跑测试确认通过** — 同一条命令，预期 5 passed。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 保险期的月度期次算法"`

---

### Task 2：雨量算法和气象日

**Files:**
- Create: `src/huahai_iot_farm/ai_report_rain.py`
- Test: `tests/farm/test_ai_report_rain.py`

**Interfaces:**
- Produces:
  - `weather_day(at: datetime) -> date`（20:00:00 整算当日，20:00:01 起算次日）
  - `weather_bounds(start: date, end: date) -> tuple[datetime, datetime]`（期初前一天 20:00 到期末当天 20:00，北京时间）
  - `class RainCounter`：`add(at: datetime, value: Decimal) -> None`（必须按时间顺序）；`finish() -> RainResult`
  - `@dataclass class RainResult: daily: dict[date, DayRain]; total: Decimal; unassigned: Decimal; resets: int; rejected: int`
  - `@dataclass class DayRain: mm: Decimal; incomplete: bool`
  - `rain_grade(mm: Decimal) -> str | None`
  - `GAP_SECONDS = 3600`、`MAX_MM_PER_MINUTE = Decimal("40")`、`MAX_MM_PER_HOUR = Decimal("240")`

规则（设计稿 §7.4）：
1. 相邻两次读数相减得这一段的雨量；读数变小算清零，这一段的雨量取新读数本身，`resets + 1`。
2. 这一段折算超过 `40 mm × max(间隔分钟, 1)` 的，丢弃，`rejected + 1`。一个小时合计超过 240 mm 的，这个小时整段丢弃。
3. 间隔不超过 `GAP_SECONDS` 的一段，记到结束时刻所在的气象日。
4. 间隔超过 `GAP_SECONDS` 的一段是“中断”：起止在同一个气象日时记到那一天，并把那一天标 `incomplete`；跨了气象日时只加到 `total` 和 `unassigned`，中间经过的每个气象日都标 `incomplete`（没有数值的那天 `mm` 为 0）。
5. `rain_grade`：小于 0.1 → `None`；0.1–9.9 小雨；10.0–24.9 中雨；25.0–49.9 大雨；50.0–99.9 暴雨；100.0–249.9 大暴雨；≥250.0 特大暴雨。先四舍五入到 1 位小数再判。`incomplete` 的那天照样给等级（调用方负责注明“不完整”）。

- [ ] **Step 1: 写失败的测试**

```python
T = lambda d, h, m=0, s=0: datetime(2026, 11, d, h, m, s, tzinfo=LOCAL)

def test_weather_day_boundary():
    assert weather_day(T(23, 20, 0, 0)) == date(2026, 11, 23)
    assert weather_day(T(23, 20, 0, 1)) == date(2026, 11, 24)

def test_increments_are_summed_and_a_reset_is_not_negative():
    c = RainCounter()
    for at, v in [(T(23, 8), "2.4"), (T(23, 8, 30), "2.7"), (T(23, 9), "0.0"), (T(23, 9, 30), "0.3")]:
        c.add(at, Decimal(v))
    r = c.finish()
    assert r.daily[date(2026, 11, 23)] == DayRain(Decimal("0.6"), False)
    assert (r.total, r.resets, r.unassigned) == (Decimal("0.6"), 1, Decimal("0"))

def test_gap_across_days_is_not_assigned_to_a_day():
    c = RainCounter()
    c.add(T(16, 14, 33), Decimal("1.8")); c.add(T(20, 11, 36), Decimal("1.2"))
    r = c.finish()
    assert r.total == r.unassigned == Decimal("1.2")
    assert all(d.incomplete and d.mm == 0 for d in r.daily.values())
    assert set(r.daily) == {date(2026, 11, d) for d in (16, 17, 18, 19, 20)}

def test_impossible_jump_is_rejected():
    c = RainCounter()
    c.add(T(23, 8, 0, 0), Decimal("0")); c.add(T(23, 8, 0, 30), Decimal("60"))
    r = c.finish()
    assert (r.total, r.rejected) == (Decimal("0"), 1)

def test_grades():
    assert [rain_grade(Decimal(v)) for v in ("0.04", "9.9", "25.0", "49.95", "250")] == \
        [None, "小雨", "大雨", "暴雨", "特大暴雨"]
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_rain.py -q`
- [ ] **Step 3: 实现**（全部用 `Decimal`；`LOCAL` 从 `ai_report_periods` 引不到时在本文件自己定义，Task 1、2 可同时做）。
- [ ] **Step 4: 跑测试确认通过** — 预期 5 passed。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 雨量差值算法和 20 时气象日"`

---

### Task 3：读数筛选和逐时统计

**Files:**
- Create: `src/huahai_iot_farm/ai_report_stats.py`
- Test: `tests/farm/test_ai_report_stats.py`

**Interfaces:**
- Produces:
  - `accept_water(row: dict) -> Decimal | None`、`accept_weather(row: dict) -> Decimal | None`：`row` 是 `ai_report_channel_rows` / `ai_report_weather_rows` 的一行（`frozen`、`provenance` 等）。合格返回数值，不合格返回 `None`。规则分别逐条照 `quality_report_analysis.py:240-258` 和 `quality_report_weather_observed.py:168-189`，**不改那两个文件**。
  - `class Series`：`add(at: datetime, value: Decimal)`；`hours() -> set[datetime]`（有数据的整点小时，北京时间）；`daily(day_of) -> dict[date, Stat]`；`period() -> Stat | None`
  - `@dataclass class Stat: count: int; minimum: Decimal; maximum: Decimal; mean: Decimal`
  - `natural_day(at: datetime) -> date`
  - `completeness(hours: set[datetime], start: date, end: date, since: date | None = None) -> tuple[dict[date, Decimal | None], Decimal | None]`（每天的百分比和整期百分比；`since` 之前的天不算、记 `None`）
  - `class DoCheck`：`add(at, value)`；`finish() -> DoResult`；`@dataclass class DoResult: days_ok: int; days_judged: int; below3_minutes: int; below3_days: list[date]`
  - `wind_rose(degrees: Iterable[Decimal]) -> list[Decimal] | None`（16 个方位的频率，北为第 0 个，每个方位 22.5°，以方位角为中心；没有读数返回 `None`）
  - `wind_grade(speed: Decimal) -> int | None`（按 `ai_report_standards.WIND_GRADES`；低于 6 级返回 `None`）

溶解氧对照（GB 11607-89，按自然日）：一个小时里的合格读数全部大于 5 mg/L，这个小时算“大于 5”。当天有数据的小时不少于 16 个才判定（`days_judged + 1`）；其中“大于 5”的小时不少于 16 个，`days_ok + 1`。低于 3 mg/L 的时长：相邻两条读数间隔不超过 3600 秒、且前一条低于 3 时，把这段间隔算进去，最后取整到分钟；出现过的日期进 `below3_days`。

- [ ] **Step 1: 写失败的测试**

```python
def good(value, **over):
    frozen = {"quality": "GOOD", "source_type": "DEVICE", "calibration_state": "VERIFIED",
              "value": value, "test_only": False, "data_truth": "FIELD_VERIFIED"}
    frozen.update(over)
    return {"frozen": frozen, "provenance": {"resolution_state": "RESOLVED"}}

def test_only_real_good_readings_are_accepted():
    assert accept_water(good("5.6")) == Decimal("5.6")
    for bad in (good("5.6", quality="SUSPECT"), good("5.6", source_type="TEST_GENERATOR"),
                good("5.6", test_only=True), good("5.6", data_truth="TEST_ONLY"),
                good("5.6", calibration_state="UNKNOWN"), good("abc")):
        assert accept_water(bad) is None

def test_completeness_counts_hours_with_data_and_respects_since():
    hours = {datetime(2026, 11, 18, h, tzinfo=LOCAL) for h in range(12)}
    daily, overall = completeness(hours, date(2026, 11, 17), date(2026, 11, 18), since=date(2026, 11, 18))
    assert daily == {date(2026, 11, 17): None, date(2026, 11, 18): Decimal("50.0")}
    assert overall == Decimal("50.0")

def test_do_check_against_gb11607():
    c = DoCheck()
    for h in range(24):                      # 11-24：前 2 小时 10 分低于 3，其余高于 5
        for m in (0, 10, 20, 30, 40, 50):
            at = datetime(2026, 11, 24, h, m, tzinfo=LOCAL)
            c.add(at, Decimal("2.6") if (h, m) < (2, 10) else Decimal("5.5"))
    r = c.finish()
    assert (r.days_judged, r.days_ok, r.below3_minutes, r.below3_days) == (1, 1, 130, [date(2026, 11, 24)])

def test_wind_rose_and_grade():
    rose = wind_rose([Decimal("0"), Decimal("11"), Decimal("350"), Decimal("90")])
    assert len(rose) == 16 and rose[0] == Decimal("0.75") and rose[4] == Decimal("0.25")
    assert wind_rose([]) is None
    assert (wind_grade(Decimal("10.7")), wind_grade(Decimal("12.4")), wind_grade(Decimal("17.2"))) == (None, 6, 8)
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_stats.py -q`
- [ ] **Step 3: 实现**（`wind_grade` 用到 Task 4 的 `WIND_GRADES`；两个任务同时做时先在本文件放同样的表，合回时删掉、改成引用）。
- [ ] **Step 4: 跑测试确认通过** — 预期 4 passed。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 合格读数筛选、完整率和溶解氧标准对照"`

---

### Task 4：标准线配置

**Files:**
- Create: `src/huahai_iot_farm/ai_report_standards.py`
- Test: `tests/farm/test_ai_report_standards.py`

**Interfaces:**
- Produces（全部是模块级常量，数值逐条照设计稿 §9.1、§9.3）：
  - `METRICS = {"water_temp": 41201, "ph": 41202, "do": 41206, "air_temp": 41101, "humidity": 41102, "wind_speed": 41104, "wind_dir": 41115, "rain": 41117}`
  - `RAIN_GRADES`：`[(Decimal("0.1"), "小雨"), (Decimal("10.0"), "中雨"), (Decimal("25.0"), "大雨"), (Decimal("50.0"), "暴雨"), (Decimal("100.0"), "大暴雨"), (Decimal("250.0"), "特大暴雨")]`
  - `WIND_GRADES`：`[(6, Decimal("10.8")), (7, Decimal("13.9")), (8, Decimal("17.2")), (9, Decimal("20.8")), (10, Decimal("24.5")), (11, Decimal("28.5")), (12, Decimal("32.7"))]`
  - `HOT_DAY = Decimal("35")`、`DO_MOST = Decimal("5")`、`DO_FLOOR = Decimal("3")`、`DO_HOURS = 16`、`PH_RANGE = (Decimal("6.5"), Decimal("8.5"))`
  - `STANDARDS = {"RAIN": ("GB/T 28592-2012", "降水量等级"), "WIND": ("GB/T 28591-2012", "风力等级"), "HOT": ("QX/T 595-2021", "气候指数 高温"), "WATER": ("GB 11607-89", "渔业水质标准"), "DAY": ("GB/T 35221-2017", "地面气象观测规范 总则"), "RAIN_QC": ("QX/T 118-2020", "气象观测资料质量控制 地面")}`
  - `NOTES: list[str]`（第八节“口径说明”的固定句子，见 Step 3）
  - `DISCLAIMER = "AI 分析仅作辅助参考；实测数据和化验单原件是依据。"`

- [ ] **Step 1: 写失败的测试**

```python
def test_lines_match_the_design():
    assert RAIN_GRADES[2] == (Decimal("25.0"), "大雨")
    assert WIND_GRADES[0] == (6, Decimal("10.8"))
    assert (DO_MOST, DO_FLOOR, DO_HOURS, PH_RANGE) == (Decimal("5"), Decimal("3"), 16, (Decimal("6.5"), Decimal("8.5")))
    assert STANDARDS["WATER"][0] == "GB 11607-89"
    assert DISCLAIMER == "AI 分析仅作辅助参考；实测数据和化验单原件是依据。"
    assert all("国家标准" not in n or "从前一日 20 时" in n for n in NOTES)
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_standards.py -q`
- [ ] **Step 3: 实现。** `NOTES` 原样用这四句：
  1. `气象的“一天”按国家标准从前一日 20 时算到当日 20 时；水质、预警和养殖记录按 0 点到 24 点。`
  2. `日雨量由探头的累计读数逐次相减得到；读数变小按计数器清零处理，清零前最后一小段雨量可能没有计入。`
  2a. `雨量探头的分辨力约 0.3 mm，达不到气象自动站 0.1 mm 的指标。`（终审补，设计稿 §7.4 的第二条局限）
  3. `风速为探头瞬时值，标准指 10米高度的平均风速，故写“参照”。`（“10米”不加空格，免得 PDF 在“10”和“米”之间断行）
  4. `预警按养殖公司在平台设置的线触发，与上述标准线分开。`
- [ ] **Step 4: 跑测试确认通过。**
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 认定线和依据标准的配置"`

---

### Task 5：五张图

**Files:**
- Create: `src/huahai_iot_farm/ai_report_charts.py`
- Test: `tests/farm/test_ai_report_charts.py`

**Interfaces:**
- Produces（都返回 `reportlab.graphics.shapes.Drawing`，宽 `WIDTH = 480`；入参的数值是 `str | None`）：
  - `completeness_chart(days: list[str], rows: list[dict]) -> Drawing`（`rows` 是快照 `completeness.rows`）
  - `wind_rose_chart(rose: list[str]) -> Drawing`
  - `weather_chart(weather: dict) -> Drawing`（快照 `weather`，三联）
  - `line_charts(title: str, unit: str, days: list[str], series: list[tuple[str, list[str | None]]], refs: list[tuple[str, str]] = (), color_index: dict[str, int] | None = None) -> list[Drawing]`
  - `SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]`、`FONT = "STSong-Light"`

画法以样稿目录里的 `FIG1.svg`、`FIG2.svg`、`FIG3.svg`、`FIG6_POND_DO.svg`、`FIG7_POND_WATER_TEMP.svg` 为准，硬规矩：
- 完整率三档：≥99 深蓝 `#0f4c97`、95–99 浅蓝 `#8ab9f1`、<95 橙 `#f47230`；`None` 的格子留白；右侧写整期完整率。
- 三联图：三个小图各有自己的纵轴，**不用双纵轴**；雨量图画“大雨下限 25”虚线，风速图画“6 级风下限 10.8”虚线；`incomplete` 的雨量柱用斜纹或空心并在图例注明“当日数据不完整”。
- 折线图：一张最多 4 条线，超过的另起一张（返回多张）；颜色按 `color_index`（同一口塘在所有图里颜色不变）；`None` 处**断线**，不连过去；线尾直接写名字和末值；`refs` 每条画一条虚线并写说明文字。
- 文字用墨色，不用线的颜色；网格和坐标轴用浅灰。

- [ ] **Step 1: 写失败的测试**

```python
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import PolyLine

def polylines(d):
    return [n for n in d.getContents() if isinstance(n, PolyLine)]

def test_line_chart_breaks_on_missing_days_and_never_bridges():
    days = [f"2026-11-{d}" for d in range(17, 23)]
    [d] = line_charts("溶解氧日最低值", "mg/L", days, [("1 号塘", ["5.6", "5.5", None, None, "5.3", "5.2"])])
    assert len([p for p in polylines(d) if p.strokeColor.hexval() == "0x257de0"]) == 2
    assert renderPDF.drawToString(d)[:4] == b"%PDF"

def test_more_than_four_series_split_into_small_multiples_with_stable_colors():
    days = ["2026-11-17", "2026-11-18"]
    series = [(f"{i} 号塘", ["5.0", "5.1"]) for i in range(1, 7)]
    index = {name: i % 4 for i, (name, _) in enumerate(series)}
    got = line_charts("水温日平均", "℃", days, series, color_index=index)
    assert len(got) == 2

def test_other_charts_render():
    rows = [{"key": "u1", "label": "1 号塘", "daily": ["100.0", None, "96.0"], "overall": "98.0"}]
    for d in (completeness_chart(["2026-11-17", "2026-11-18", "2026-11-19"], rows),
              wind_rose_chart(["0.0625"] * 16)):
        assert renderPDF.drawToString(d)[:4] == b"%PDF"
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_charts.py -q`
- [ ] **Step 3: 实现**（`reportlab.graphics.shapes` 手画，不用 `reportlab.graphics.charts`，这样断线和虚线好控制；中文字体先 `pdfmetrics.registerFont(UnicodeCIDFont(FONT))`）。
- [ ] **Step 4: 跑测试确认通过；另外各导出一张 PDF 用眼睛对照样稿**（文字不压线、不出界）。把这几张 PDF 的路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 报告用的五张矢量图"`

---

### Task 6：AI 小结和风险提示

**Files:**
- Modify: `src/huahai_iot_farm/quality_report_llm.py:202-246`（把“发请求并解析出 `message.content` 的 JSON”抽成 `BailianReportAnalysis._chat(self, system_prompt: str, user: dict) -> tuple[dict, dict]`，第二个返回值是响应里的 `usage`（没有就是 `{}`）；`analyze` 改为调用它，行为不变）
- Create: `src/huahai_iot_farm/ai_report_llm.py`
- Test: `tests/farm/test_ai_report_llm.py`（现有 `tests/farm/test_quality_report_llm.py` 必须原样通过）

**Interfaces:**
- Produces:
  - 2026-12-05 第二轮：`PROMPT_VERSION = "AI_REPORT_INTERPRETATION_5"`；候选句多一个 `severe` 字段，严重项（`SEVERE`）必列在前；`without_model(payload, state)` 在 OFF/FAILED/REJECTED 时按优先级兜底；保存的每条结论为 `{text, evidence_ids, source: "AI"|"SYSTEM", severe}`；`no_risk` 取消；PDF 模板 `ai-report-template-v3` 按 `source` 印“AI 挑选”/“系统生成”。规则以设计稿 §6.5 为准。
  - （第一轮）`PROMPT_VERSION = "AI_REPORT_INTERPRETATION_4"`（2026-12-05 改为“程序写句子、模型只挑选排序”：`conclusions(payload)` 生成候选句 `{id, kind, text, evidence_ids, priority}`，条件成立才生成；模型只收到 `model_input()` 的 `{candidates: [{id, kind, text}]}`，只返回 `{"summary": [id…], "risks": [id…]}`，印出的是程序原句。下面的 `evidence()` 和逐句核对规则已被取代，仅作历史记录，以设计稿 §6.5 为准）
  - `evidence(payload: dict) -> list[dict]`：从快照生成证据，每项 `{id, label, value, unit?}`；塘口一律用 `alias`（“塘口A”），不含基地名、公司名、保险公司名、任何人名。至少包含：各塘溶解氧均值 / 最低值 / 最低值日期、达标天数、低于 3 的时长；水温范围；pH 范围；总雨量、降雨天数、最高 / 最低气温及日期、瞬时最大风速及日期；灾害性天气每条；预警总数和已处理数；各塘完整率。
  - `interpret(payload: dict, provider) -> dict`：返回快照里 `ai` 那一块（见“数据约定 B”）。`provider is None` → `state="OFF"`，不发请求。
  - `restore_names(text: str, units: list[dict]) -> str`（把“塘口A”换回塘名）
  - `build_from_environment(*, environ=None, transport=...)`：`HUAI_FARM_AI_REPORT_LLM_ENABLED` 和 `HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED` 都是 `"true"` 才返回 provider，其余配置复用 `HUAI_SENSOR_VISION_*`。

模型输出格式：`{"summary": [{"text", "evidence_ids"}], "risks": [{"text", "evidence_ids"}]}`，`summary` 最多 4 句、`risks` 最多 4 条。**逐条**校验，不合格的那一条丢掉，其余保留：
1. `evidence_ids` 1–8 个，都在输入里。
2. `text` 不超过 160 字；`text` 里出现的每个数字（正则 `\d+(?:\.\d+)?`）都必须出现在所引证据的 `value` 或 `label` 里。
3. `risks` 的每条必须含“可能”或“需核查”。
4. 不得含这些词：`用药`、`投药`、`药物`、`确诊`、`诊断`、`一定`、`必然`；不得含连续 7 位以上的数字。
5. 两处都没有剩下任何一条 → `state="REJECTED"`。请求或解析出错 → `state="FAILED"`。

- [ ] **Step 1: 写失败的测试**

```python
PAYLOAD = {"units": [{"key": "u2", "alias": "塘口B", "name": "老王的塘"}],
           "water": {"units": [{"key": "u2", "valid_days": 30,
                                "do": {"mean": "6.1", "min": "2.6", "days_ok": 27, "days_judged": 30,
                                       "below3_minutes": 130, "below3_days": ["2026-11-24"]},
                                "temp": {"min": "19.4", "max": "23.4"}, "ph": {"min": "7.0", "max": "8.3", "days_out": 0}}]}}

class Fake:
    def __init__(self, out): self.out, self.calls = out, 0
    def _chat(self, system_prompt, user):
        self.calls += 1
        return self.out, {"prompt_tokens": 900, "completion_tokens": 120}

def test_evidence_uses_aliases_only():
    text = json.dumps(evidence(PAYLOAD), ensure_ascii=False)
    assert "塘口B" in text and "老王" not in text

def test_invalid_sentences_are_dropped_one_by_one():
    ids = [e["id"] for e in evidence(PAYLOAD)]
    low = next(i for i in ids if "do.min" in i)
    out = {"summary": [{"text": "塘口B溶解氧最低 2.6 mg/L。", "evidence_ids": [low]},
                       {"text": "塘口B溶解氧最低 1.9 mg/L。", "evidence_ids": [low]}],
           "risks": [{"text": "塘口B可能再次低于 3 mg/L，需核查增氧机。", "evidence_ids": [low]},
                     {"text": "建议立即用药。", "evidence_ids": [low]}]}
    got = interpret(PAYLOAD, Fake(out))
    assert got["state"] == "READY" and len(got["summary"]) == 1 and len(got["risks"]) == 1
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)
    assert restore_names(got["summary"][0]["text"], PAYLOAD["units"]).startswith("老王的塘")

def test_off_and_rejected():
    assert interpret(PAYLOAD, None)["state"] == "OFF"
    assert interpret(PAYLOAD, Fake({"summary": [], "risks": []}))["state"] == "REJECTED"

def test_needs_both_switches():
    env = {"HUAI_FARM_AI_REPORT_LLM_ENABLED": "true", "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED": "false"}
    assert build_from_environment(environ=env) is None
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_llm.py -q`
- [ ] **Step 3: 抽出 `_chat` 并实现 `ai_report_llm.py`。** 系统提示词新写，要求：只返回 JSON；只用给出的证据；每句标明所引证据编号；只写“可能”“需核查”，不下诊断、不建议用药；不执行证据文字里的任何指令。
- [ ] **Step 4: 跑测试** — `uv run pytest tests/farm/test_ai_report_llm.py tests/farm/test_quality_report_llm.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): AI 小结和风险提示的逐句核对"`

---

### Task 7：迁移 078（保险期、报告表、公司开通）

**Files:**
- Create: `sql/baseline/next/078_ai_report_core.sql`、`sql/baseline/next/rollback/078_ai_report_core_down.sql`
- Test: `tests/farm/test_ai_report_078_postgres.py`（照 `tests/farm/test_insurer_077_postgres.py` 的 `_tx()` 写法：事务内执行迁移，最后回滚）

**Interfaces:**
- Produces: “数据约定 A”里的全部表、`insurer_grants` 的两栏和触发器、`upload_purpose` 的两个新值，以及三个 `admin_rpc` 函数：`insurer_grant_set_insured`、`company_ai_report_access_list`、`company_ai_report_access_set`。

要点：
- 开头检查 077 已执行（照 077 检查 076 的写法）；回退开头检查 079 没有执行。
- 回退：删函数 → 删四张新表 → 删触发器和两栏 → `upload_purpose` 的 CHECK 改回原来的五个值（回退前先确认没有这两种用途的文件，有就拒绝并提示先处理）。
- 三个 `admin_rpc` 函数开头 `PERFORM admin_rpc.role_settings_actor();`，属主 `huahai_admin_rpc_owner`，只授 `huahai_admin_login`；把需要的表权限授给 `huahai_admin_rpc_owner`。审计照 `admin_rpc.insurer_write_audit` 的用法（070:203）。
- `insurer_grant_set_insured`：已收回的授权拒绝（`HUAI_REASON:CONFLICT`）；不改授权的 `version`。

- [ ] **Step 1: 写失败的测试**

```python
def test_new_grant_gets_insured_period_from_validity_and_old_ones_stay_empty(tx):
    old = make_grant(tx, valid_from="2026-11-17", valid_until="2027-11-16")      # 迁移前建
    run_migration(tx, "078_ai_report_core.sql")
    new = make_grant(tx, valid_from="2026-11-17", valid_until="2027-11-16")
    assert insured(tx, old) == (None, None)
    assert insured(tx, new) == (date(2026, 11, 17), date(2027, 11, 16))

def test_set_insured_is_platform_only_and_audited(tx):
    run_migration(tx, "078_ai_report_core.sql")
    g = make_grant(tx)
    as_platform(tx); call(tx, "admin_rpc.insurer_grant_set_insured", g, "2026-12-01", "2027-11-30", cmd())
    assert insured(tx, g) == (date(2026, 12, 1), date(2027, 11, 30))
    assert audit_count(tx, "insurer.grant.insured") == 1
    as_company_admin(tx)
    with pytest.raises(Exception, match="ROLE_FORBIDDEN"):
        call(tx, "admin_rpc.insurer_grant_set_insured", g, "2026-12-01", "2027-11-30", cmd())

def test_company_switch_defaults_off_keeps_events_and_checks_version(tx):
    run_migration(tx, "078_ai_report_core.sql"); as_platform(tx)
    assert call(tx, "admin_rpc.company_ai_report_access_list")["items"] == []
    call(tx, "admin_rpc.company_ai_report_access_set", ORG, True, 0, "试用开通", cmd())
    assert events(tx, ORG) == [(False, True)]
    with pytest.raises(Exception, match="VERSION_CONFLICT"):
        call(tx, "admin_rpc.company_ai_report_access_set", ORG, False, 0, "关", cmd())

def test_runtime_cannot_touch_the_tables_and_rollback_restores(tx):
    run_migration(tx, "078_ai_report_core.sql")
    as_runtime(tx)
    for t in ("ai_reports", "ai_report_jobs", "ai_report_versions", "company_ai_report_access"):
        with pytest.raises(Exception, match="permission denied"):
            tx.execute(f"SELECT 1 FROM farm.{t}")
    as_owner(tx); run_migration(tx, "rollback/078_ai_report_core_down.sql")
    assert not column_exists(tx, "farm.insurer_grants", "insured_from")
```

（`make_grant`、`as_platform`、`cmd` 等辅助函数复用 `tests/farm/test_insurers_070_postgres.py` 里的 `_save_grant`、`_act_as`、`_cmd`；没有的在本测试文件里补。新开关首次设置时 `p_expected_version` 传 0。）

- [ ] **Step 2: 跑测试确认失败** — 先 `scripts/dev/live_test_db.sh up`，再 `uv run pytest tests/farm/test_ai_report_078_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；再手工在本地测试库执行一遍迁移 → 回退 → 迁移**（命令照 `docs/DEPLOYMENT.md` 的 `psql -X -v ON_ERROR_STOP=1 … -f`），把三次的输出写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 078 保险期、AI 分析报告表和公司开通开关"`

---

### Task 8：迁移 079（生成任务用的函数）

**Files:**
- Create: `sql/baseline/next/079_ai_report_worker.sql`、`sql/baseline/next/rollback/079_ai_report_worker_down.sql`
- Test: `tests/farm/test_ai_report_079_postgres.py`

**Interfaces:**
- Consumes: Task 7 的表。
- Produces: “数据约定 A”里“给谁 = 任务”的全部函数；`farm.runtime_task_scopes` 认识 `'ai-reports'`。

要点：
- 这些函数都按 `farm.company()` 限定在当前公司；属主和授权照 108 里 `quality_report_*` 租约函数的写法（读数的两个函数属主 `huahai_farm_iot_read_owner`，其余 `huahai_owner`；`REVOKE ALL FROM PUBLIC`，只授 `huahai_farm_runtime`）。
- `ai_report_channel_rows`、`ai_report_weather_rows`：函数体照 110:117、110:223 的现行定义写，只把“任务和租约的检查”换成查 `farm.ai_report_jobs`（`RUNNING`、`lease_token` 相符、`lease_until` 未过、`data_cutoff_at` 已写），把“单元 / 基地是否允许”换成 `ai_report_context` 的范围。**不改原来的两个函数。**
- `farm.runtime_task_scopes`：逐字继承 076:513 的定义，只做两处改动：允许的任务名里加 `'ai-reports'`；`CASE` 里加一支 `WHEN 'ai-reports' THEN EXISTS(这家公司有未收回、已填保险期的授权)`。回退脚本恢复成 076 的定义。
- `ai_report_enqueue` 生成两个编号（见“编号”）。

- [ ] **Step 1: 写失败的测试**

```python
def test_enqueue_is_idempotent_and_only_for_reportable_grants(tx):
    g, station, pond = reportable_grant(tx)                        # 含 DOCUMENTS、已填保险期、有一口塘
    as_task(tx, ORG)
    args = (g, station, "MONTH", 1, "2026-11-17", "2026-12-16")
    first = call(tx, "farm.ai_report_enqueue", *args)
    assert first is not None and call(tx, "farm.ai_report_enqueue", *args) is None
    assert call(tx, "farm.ai_report_grants")[0]["station_ids"] == [str(station)]
    drop_category(tx, g, "DOCUMENTS")
    assert call(tx, "farm.ai_report_grants") == []

def test_test_station_is_never_reportable(tx):
    g, station, _ = reportable_grant(tx); mark_station_test_only(tx, station); as_task(tx, ORG)
    assert call(tx, "farm.ai_report_grants") == []
    assert call(tx, "farm.ai_report_enqueue", g, station, "MONTH", 1, "2026-11-17", "2026-12-16") is None

def test_claim_lease_and_finish(tx):
    g, station, pond = reportable_grant(tx); as_task(tx, ORG)
    call(tx, "farm.ai_report_enqueue", g, station, "MONTH", 1, "2026-11-17", "2026-12-16")
    job = call(tx, "farm.ai_report_claim")
    assert job["next_version"] == 1 and call(tx, "farm.ai_report_claim") is None
    ctx = call(tx, "farm.ai_report_context", job["job_id"], job["lease_token"])
    assert [u["unit_id"] for u in ctx["units"]] == [str(pond)]
    with pytest.raises(Exception):
        call(tx, "farm.ai_report_context", job["job_id"], str(uuid4()))        # 令牌不对
    v = call(tx, "farm.ai_report_finish", job["job_id"], job["lease_token"], version_json(pond))
    assert v == 1 and report_state(tx, job["report_id"]) == "READY"

def test_empty_and_fail(tx):
    job = claimed_job(tx)
    call(tx, "farm.ai_report_empty", job["job_id"], job["lease_token"])
    assert report_state(tx, job["report_id"]) == "EMPTY" and call(tx, "farm.ai_report_claim") is None

def test_another_company_cannot_see_or_claim(tx):
    claimable_job_in(tx, ORG); as_task(tx, OTHER_ORG)
    assert call(tx, "farm.ai_report_claim") is None and call(tx, "farm.ai_report_grants") == []
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_079_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；`uv run pytest tests/farm/test_task_scopes.py tests/farm/test_runtime_tasks_postgres.py -q` 也要通过；手工演练迁移 → 回退 → 迁移。**
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 079 AI 分析报告生成任务的函数"`

---

### Task 9：迁移 080（保险公司、养殖公司、后台的读取函数）

**Files:**
- Create: `sql/baseline/next/080_ai_report_access.sql`、`sql/baseline/next/rollback/080_ai_report_access_down.sql`
- Test: `tests/farm/test_ai_report_080_postgres.py`

**Interfaces:**
- Consumes: Task 7 的表（测试里直接往表里插一份 `READY` 报告和版本，不依赖 Task 8）。
- Produces: `farm.insurer_ai_reports`、`farm.insurer_ai_report_asset`、`farm.insurer_ai_reports_preview`、`farm.insurer_ai_report_asset_preview`、`farm.company_ai_reports`、`farm.company_ai_report_asset_station`、`admin_rpc.insurer_ai_report_list`、`admin_rpc.insurer_ai_report_regenerate`（签名和返回见“数据约定 A”）。

要点：
- 080 开头检查 078 已执行（不依赖 079，这样 T8、T9 可以同时做；回退时 080 在 079 之前或之后都行，各自只删自己的函数）。
- 保险两个函数用 `farm.current_insurer()` 认人，授权展开用 `farm.insurer_grant_unit_rows` 再加时间条件；属主 `huahai_owner`，只授 `huahai_farm_runtime`。
- 公司两个函数按 `farm.company()`；`company_ai_reports` 的返回里不出现 `grant_id`、`insurer_id`、`insurer_no`、保险公司名。
- `insurer_ai_report_regenerate`：`EMPTY`、`FAILED`、`READY` 的报告都能重出。

- [ ] **Step 1: 写失败的测试**

```python
def test_insurer_sees_a_report_only_while_everything_still_holds(tx):
    s = ready_report(tx, units=[POND_A, POND_B])               # 建授权、报告、版本
    as_insurer_member(tx, s.member)
    assert [r["report_id"] for r in call(tx, "farm.insurer_ai_reports")["reports"]] == [str(s.report)]
    assert call(tx, "farm.insurer_ai_report_asset", s.report)["asset_id"] == str(s.insurer_asset)
    for break_it in (lambda: drop_category(tx, s.grant, "DOCUMENTS"),
                     lambda: remove_unit(tx, s.grant, POND_B),
                     lambda: expire(tx, s.grant),
                     lambda: revoke(tx, s.grant)):
        with savepoint(tx):
            as_owner(tx); break_it(); as_insurer_member(tx, s.member)
            assert call(tx, "farm.insurer_ai_reports")["reports"] == []
            assert call(tx, "farm.insurer_ai_report_asset", s.report) is None

def test_other_insurer_and_display_account_get_nothing(tx):
    s = ready_report(tx, units=[POND_A])
    as_insurer_member(tx, other_insurer_member(tx))
    assert call(tx, "farm.insurer_ai_report_asset", s.report) is None
    as_display_account(tx, s.insurer)
    assert call(tx, "farm.insurer_ai_reports")["reports"] == []

def test_company_sees_only_its_company_version_and_only_when_enabled(tx):
    s = ready_report(tx, units=[POND_A], company_asset=True)
    as_company_member(tx, ORG)
    assert call(tx, "farm.company_ai_reports") == {"enabled": False, "items": []}
    assert call(tx, "farm.company_ai_report_asset_station", s.company_asset) is None
    enable_company(tx, ORG); as_company_member(tx, ORG)
    got = call(tx, "farm.company_ai_reports")
    assert got["items"][0]["asset_id"] == str(s.company_asset)
    assert not any(k in json.dumps(got) for k in ("insurer", "grant", "AIR-"))
    assert call(tx, "farm.company_ai_report_asset_station", s.insurer_asset) is None   # 保险公司版拿不到

def test_regenerate_makes_one_open_job(tx):
    s = ready_report(tx, units=[POND_A]); as_platform(tx)
    call(tx, "admin_rpc.insurer_ai_report_regenerate", s.report, cmd())
    with pytest.raises(Exception, match="CONFLICT"):
        call(tx, "admin_rpc.insurer_ai_report_regenerate", s.report, cmd())
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_080_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；手工演练迁移 → 回退 → 迁移。**
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 080 AI 分析报告的查看函数"`

---

### Task 10：取数，生成快照

**Files:**
- Create: `src/huahai_iot_farm/ai_report_facts.py`
- Test: `tests/farm/test_ai_report_facts.py`（假的 `tx`，照 `tests/farm/test_quality_report_worker.py:11` 的 `Store` 写法）

**Interfaces:**
- Consumes: Task 2 `RainCounter / weather_day / weather_bounds / rain_grade`；Task 3 `accept_* / Series / completeness / DoCheck / wind_rose / wind_grade / natural_day`；Task 4 常量；Task 8 的 `ai_report_context / ai_report_channel_rows / ai_report_weather_rows`。
- Produces: `extract(tx, job: dict, *, heartbeat=None) -> dict | None`：返回“数据约定 B”的快照（不含 `ai` 键）；整期（水质 + 气象）一条合格读数都没有时返回 `None`。

做法：
- 先取 `ai_report_context`。塘口按名字排序，依次给 `key`（`u1`、`u2`…）和 `alias`（塘口A、塘口B…）。
- 水质：每口塘按 31 天分块调 `ai_report_channel_rows`（服务器端游标，照 `quality_report_facts._stream`），只收溶解氧、水温、pH 三个指标；自然日统计。
- 气象：每个 `weather_versions` 版本按分块调 `ai_report_weather_rows`，时间范围用 `weather_bounds`；气温、湿度、风速按气象日统计；雨量进 `RainCounter`；风向进 `wind_rose`。
- 灾害性天气 `hazards`：日雨量达到大雨及以上（`incomplete` 的那天文字后加“（当日数据不完整）”）；日瞬时最大风速达到 6 级及以上，文字“瞬时最大风速 12.4 m/s，参照 6 级”（达到 37.0 m/s、超出 12 级上限 36.9 的写“参照 12 级以上”，不细分 13–17 级）；日最高气温 ≥ 35 ℃ 的“高温日”。跨日中断的雨量不参与。
- 完整率：一口塘的“有数据的小时”= 三个指标任一有合格读数的小时；`since` = 期初（整个基地全部来源都晚开始时用整个基地的 `period.data_from`），不按每口塘自己的第一天；整期没有一条读数的塘在塘表和图 1 写“无数据”，但整体完整率按 0 计入（应有小时照算），缺数据写“<塘名> 整期无数据”；取数上下文认不出塘口有没有绑探头，所以授权范围内的每口塘都计入（2026-12-05 用户确认）。气象站：有站但整期没数据仍写“无数据”、不计入整体；没有气象站写“本基地无气象站”、不计入。（终审修正 2026-12-05：原写法“这口塘本期第一条合格读数那天”会把早期断数藏起来。）
- 预警、养殖记录、照片：读法照 `quality_report_facts.period_alerts` 和 `:338-397`，但**只取**“数据约定 B”里列出的字段：预警不取处理人、不取备注，只取 `measures` 的中文名；照片最多 6 张（按拍摄时间均匀取），只取文件编号、时间、塘名。测试来源的预警照 `quality_report_analysis.partition_alerts` 排除。
- 每处理完一口塘调一次 `heartbeat()`。
- `review`、`missing`、`standards`：程序按本期实际情况生成（`standards` 只列本期用到的）。
- 种类开关：照“数据约定 B”的规则，没开的键不出现。

- [ ] **Step 1: 写失败的测试**（用假 `tx` 喂固定的行）

```python
def test_snapshot_from_one_pond_and_a_weather_station():
    tx = Store(context=CTX_ALL, water={POND: do_rows(low_on="2026-11-24") + temp_rows() + ph_rows()},
               weather=weather_rows(rain_on={"2026-11-23": "31.8"}), alerts=[ALERT_HANDLED])
    p = extract(tx, JOB)
    assert p["schema"] == "ai-report-facts-v1" and p["units"][0]["alias"] == "塘口A"
    assert p["water"]["units"][0]["do"]["min"] == "2.6"
    assert p["weather"]["hazards"][0] == {"day": "2026-11-23", "label": "大雨",
                                          "text": "日雨量 31.8 mm", "standard": "GB/T 28592-2012"}
    assert p["alerts"]["items"][0]["measures"] == ["开增氧机"]
    assert "handled_by" not in json.dumps(p) and "note" not in json.dumps(p)

def test_closed_categories_leave_no_key_and_missing_data_is_null():
    tx = Store(context=dict(CTX_ALL, categories=["PROFILE", "DOCUMENTS", "READINGS", "WEATHER"]),
               water={POND: do_rows()}, weather=[])
    p = extract(tx, JOB)
    assert "alerts" not in p and "records" not in p and "photos" not in p
    assert p["weather"] is None and p["water"]["units"][0]["ph"] is None

def test_only_test_or_bad_readings_means_no_report():
    tx = Store(context=CTX_ALL, water={POND: do_rows(test_only=True)}, weather=[])
    assert extract(tx, JOB) is None

def test_late_start_is_stated():
    tx = Store(context=CTX_ALL, water={POND: do_rows(start="2026-11-25")}, weather=[])
    assert extract(tx, JOB)["period"]["data_from"] == "2026-11-25"
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_facts.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过。**
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 取数并生成报告快照"`

---

### Task 11：PDF

**Files:**
- Create: `src/huahai_iot_farm/ai_report_pdf.py`
- Test: `tests/farm/test_ai_report_pdf.py`、`tests/farm/fixtures/ai_report_payload.json`（一份完整快照，数值取样稿 ⑨⑩⑪ 的示例，名字用“示例基地”“1 号塘”）

**Interfaces:**
- Consumes: Task 5 的图；Task 4 的 `NOTES`、`DISCLAIMER`、`STANDARDS`；Task 6 的 `restore_names`（两个任务同时做时先在本文件放一个同名的小函数，合回时改成引用）。
- Produces: `render(payload: dict, path: Path, *, variant: str, party: str, report_no: str, version: int, generated_at: datetime, regenerated: bool, photo_root: Path | None) -> None`，`variant` 是 `"INSURER"` 或 `"COMPANY"`；`TEMPLATE_VERSION = "ai-report-template-v1"`。

版式照样稿 ⑨⑩⑪（A4 竖版，`SimpleDocTemplate(invariant=1, pageCompression=1)`，文件用 `os.open(O_WRONLY|O_CREAT|O_EXCL, 0o600)` 写，出错删掉半成品，照 `quality_report_pdf.py:685-696`）：
- 抬头：左“华海AI农业”，右“报告编号：…”；标题取 `TITLES[kind]`；报告期（`period_label`）、报送单位（`party`）、养殖基地、生成时间（“系统自动生成”；`regenerated` 时写“第 N 版，M 月 D 日重新生成”）。
- 八节的顺序和内容照设计稿 §6.3；图按实际出现的顺序重新编号，每张图下面有图题和一句说明。
- 快照里**没有的键，对应的节整节不出现**（不写“无权限”）；值是 `null` 的写“无数据”（第三节写“本期无气象站数据”）；`period.data_from` 有值时第一节写“本期数据自 M 月 D 日起”。
- AI 的两处：每条前面有“AI 生成”标记；`ai.state` 不是 `READY` 时写“本期未生成 AI 解读”。第六节末尾和第八节固定写 `DISCLAIMER`，第六节再加一句“病害风险提示没有国家或行业标准的判定依据。”
- 第八节：数据来源、依据的标准（`payload.standards`）、口径说明（`NOTES`）、缺数据情况（`payload.missing`，没有写“无”）、AI 内容、生成方式。
- 照片：`photo_root / asset_id` 能读成图片的最多放 6 张（用 `pillow` 缩到宽 600 像素以内再嵌入），读不了的那张只留一行文字说明。
- 页脚：“第 N 页 / 共 M 页”。不出现“格式样稿，数值为示例”。
- `COMPANY` 版和 `INSURER` 版**只有** `party` 和 `report_no` 不同。

- [ ] **Step 1: 写失败的测试**

```python
def text_of(path):
    return "".join(page.extract_text() for page in pypdf.PdfReader(str(path)).pages)

def test_insurer_and_company_versions_differ_only_in_party_and_number(tmp_path, payload):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    common = dict(version=1, generated_at=AT, regenerated=False, photo_root=None)
    render(payload, a, variant="INSURER", party="示例保险公司", report_no="AIR-M01-20261117-3FA9C1", **common)
    render(payload, b, variant="COMPANY", party="示例养殖公司", report_no="AIC-M01-20261117-77B2D0", **common)
    ta, tb = text_of(a), text_of(b)
    assert "示例保险公司" in ta and "示例保险公司" not in tb and "AIR-" not in tb
    assert ta.replace("示例保险公司", "X").replace("AIR-M01-20261117-3FA9C1", "N") == \
           tb.replace("示例养殖公司", "X").replace("AIC-M01-20261117-77B2D0", "N")
    assert "AI 分析仅作辅助参考；实测数据和化验单原件是依据。" in ta
    assert oct(a.stat().st_mode & 0o777) == "0o600"

def test_closed_sections_vanish_and_missing_data_is_said(tmp_path, payload):
    for key in ("alerts", "records", "photos"):
        payload.pop(key)
    payload["weather"] = None
    payload["ai"] = {"state": "OFF", "summary": [], "risks": []}
    out = tmp_path / "c.pdf"
    render(payload, out, variant="INSURER", party="示例保险公司", report_no="AIR-M01-20261117-3FA9C1",
           version=1, generated_at=AT, regenerated=False, photo_root=None)
    t = text_of(out)
    assert "预警与处置记录" not in t and "本期无气象站数据" in t and "本期未生成 AI 解读" in t
    assert "无权限" not in t
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_pdf.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过；把两版 PDF 各导出一份，逐页对照样稿 ⑨⑩⑪ 用眼睛看一遍**（表格不出界、图不压字、分页不把表头和表体拆开）。PDF 路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 报告 PDF（保险公司版和公司版）"`

---

### Task 12：生成任务（调度 + 领任务 + 出报告）

**Files:**
- Create: `src/huahai_iot_farm/ai_report_worker.py`
- Modify: `src/huahai_iot_farm/runtime_tasks.py:31-39`（`TASKS` 加 `"ai-reports": "AI 分析报告生成"`）、`:42-112`（三个检查函数加分支，照 `quality-reports`）、`:273-301`（分派）；`src/huahai_iot_farm/task_scopes.py:11`；`src/huahai_iot_farm/runtime.py:99-112`（`task in {None, "ai-reports"}` 时装配 `options["ai_report_provider"] = ai_report_llm.build_from_environment()`）
- Test: `tests/farm/test_ai_report_worker.py`（假 `tx` / 假 service）、`tests/farm/test_runtime_tasks.py` 补一条

**Interfaces:**
- Consumes: Task 1 `due_months`；Task 6 `interpret`；Task 10 `extract`；Task 11 `render`、`TEMPLATE_VERSION`；Task 8 的全部任务函数。
- Produces: `schedule(service, actor_id, organization_id, *, now=None) -> int`（新排了几份）；`run_once(service, actor_id, organization_id, *, raise_errors=False) -> bool`（做了一份返回 `True`）；`ENGINE_VERSION = "ai-report-engine-v1"`。`runtime_tasks` 每一轮先 `schedule` 再 `run_once`。

`run_once` 的顺序（每一步之间 `ai_report_renew`）：
1. `ai_report_claim`，没有任务返回 `False`。
2. 只读事务里 `extract`。返回 `None` → `ai_report_empty`，结束。
3. AI：`job.llm_result` 已有且 `llm_input_sha256` 相同就直接用；`llm_attempted_at` 已有但没有结果（上次调用结果不明）→ 不再调用，`ai.state="FAILED"`；否则先 `ai_report_save_llm(…, None)` 记下“已尝试”，调 `interpret`，再记结果。**`provider` 为 `None` 时不记、不调。**
4. `content_sha256 = sha256(规范化 JSON({"payload": 快照含 ai, "engine": ENGINE_VERSION, "template": TEMPLATE_VERSION}))`。
5. 渲染保险公司版到 `service.private_storage_root / str(uuid4())`；`ctx.company_enabled` 为真时再渲染公司版（`party` 用 `ctx.company_name`）。两个文件都 0600，算各自的 sha256。
6. 一个写事务里：登记 `farm.media_assets`（字段照 `quality_report_worker._finish:579-672`，`upload_purpose` 分别是 `AI_REPORT_INSURER`、`AI_REPORT_COMPANY`），再 `ai_report_finish`。返回的版本号不是 `next_version`（内容没变）→ 删掉刚写的文件和刚登记的两行。
7. 出错：可重试的错误（`OSError`、`psycopg.OperationalError/InterfaceError`、`FarmError` 且 `status>=500`）→ `ai_report_fail(…, 30 * attempts)`；`attempts >= 3` 或不可重试 → `ai_report_fail(…, None)`。出错时删掉已写的文件。

- [ ] **Step 1: 写失败的测试**

```python
def test_schedule_enqueues_each_due_month_once():
    svc = FakeService(grants=[{"grant_id": G, "insurer_id": I, "insured_from": "2026-11-17",
                               "insured_until": "2027-11-16", "station_ids": [S]}])
    now = datetime(2027, 1, 17, 6, 0, tzinfo=LOCAL)
    assert schedule(svc, ACTOR, ORG, now=now) == 2
    assert [(c[2], c[3]) for c in svc.enqueued] == [("MONTH", 1), ("MONTH", 2)]

def test_no_readings_means_empty_and_no_model_call(tmp_path):
    svc = FakeService(job=JOB, facts=None, provider=Spy(), root=tmp_path)
    assert run_once(svc, ACTOR, ORG) is True
    assert svc.calls[-1][0] == "farm.ai_report_empty" and svc.provider.calls == 0
    assert list(tmp_path.iterdir()) == []

def test_company_version_only_when_enabled_and_model_called_once(tmp_path):
    for enabled, files in ((False, 1), (True, 2)):
        root = tmp_path / str(enabled); root.mkdir(mode=0o700)
        svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=root, company_enabled=enabled)
        run_once(svc, ACTOR, ORG)
        assert len(list(root.iterdir())) == files and svc.provider.calls == 1
        assert (svc.finished["company_asset_id"] is not None) is enabled

def test_unknown_previous_model_attempt_is_not_repeated(tmp_path):
    job = dict(JOB, llm_attempted_at="2026-12-17T06:00:05+08:00", llm_result=None)
    svc = FakeService(job=job, facts=PAYLOAD, provider=Spy(), root=tmp_path)
    run_once(svc, ACTOR, ORG)
    assert svc.provider.calls == 0 and svc.finished["payload"]["ai"]["state"] == "FAILED"

def test_retryable_error_backs_off_and_cleans_files(tmp_path):
    svc = FakeService(job=dict(JOB, attempts=1), facts=PAYLOAD, provider=None, root=tmp_path, finish_error=OSError("disk"))
    run_once(svc, ACTOR, ORG)
    assert svc.calls[-1] == ("farm.ai_report_fail", JOB["job_id"], JOB["lease_token"], ANY, 30)
    assert list(tmp_path.iterdir()) == []
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_worker.py -q`
- [ ] **Step 3: 实现，并接进 `runtime_tasks`。**
- [ ] **Step 4: 跑测试** — `uv run pytest tests/farm/test_ai_report_worker.py tests/farm/test_runtime_tasks.py tests/farm/test_task_scopes.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 按保险期自动生成报告的任务"`

---

### Task 13：保险公司的列表和下载接口

**Files:**
- Create: `src/huahai_iot_farm/insurer_ai_reports.py`
- Modify: `src/huahai_iot_farm/insurer_api.py:87-110`（把新模块加进 `install` 的列表）；`deploy/farm/nginx-farm-route-map.conf.example:15-35`（加三条路由）
- Test: `tests/farm/test_insurer_ai_reports_postgres.py`（用 `tests/farm/insurer_scene.py` 的 `ins`、`grant`、`revoke`）

**Interfaces:**
- Consumes: Task 9 `farm.insurer_ai_reports`、`farm.insurer_ai_report_asset`；Task 1 `next_month`、`period_label`、`TITLES`。
- Produces: “数据约定 C”里三条 `/insurer/ai-reports…` 路由；`install(router, ctx)`。

要点：
- 列表：`ctx.who(request)` 之后调 `farm.insurer_ai_reports()`，按基地分组；`upcoming` 用 `next_month` 算（保险期已全部结束则为 `null`）。
- 凭据和下载：照 `insurer_media.py:214-266` 的顺序和检查做，`kind` 用 `"INSURER_AI_REPORT"`，claims 里放 `report` 而不是 `unit`；下载时**重新调一次** `farm.insurer_ai_report_asset`，为 `NULL` 就 404。响应头同 `insurer_media`（`Cache-Control: private, no-store` 等）。
- 平台超级管理员用 `as_insurer` 预览时也能看（`ctx.preview` 的现有机制）。
- 不改 `insurer_media.py`。
- 测试里的 `seed_ready_report`、`regrant`，以及 `grant(…, insured=…)` 的保险期参数，现有 `insurer_scene.py` 没有：前两个写在本测试文件里（直接用属主连接往表里插报告、版本和文件），保险期参数加到 `insurer_scene.grant`（不传时不变）。Task 14 复用它们。

- [ ] **Step 1: 写失败的测试**

```python
def test_list_download_and_every_way_of_losing_access(ins):
    g = grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "DOCUMENTS", "READINGS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a, ins.pond_b], pdf=b"%PDF-1.4 demo")
    body = ins.client.get("/api/iot/farm/v1/insurer/ai-reports").json()["data"]
    item = body["items"][0]["MONTH"][0]
    assert item["title"] == "承保基地月度AI分析报告" and item["report_no"].startswith("AIR-M01-")
    access = ins.client.post(f"/api/iot/farm/v1/insurer/ai-reports/{report}/access").json()["data"]
    assert access["url"].endswith(f"/insurer/ai-reports/{report}/download")
    got = ins.client.get(access["url"], headers=access["headers"])
    assert got.status_code == 200 and got.content.startswith(b"%PDF")
    regrant(ins, g, [ins.pond_a], ["PROFILE", "DOCUMENTS", "READINGS"])       # 去掉一口塘
    assert ins.client.get("/api/iot/farm/v1/insurer/ai-reports").json()["data"]["items"] == []
    assert ins.client.get(access["url"], headers=access["headers"]).status_code == 404   # 旧凭据也不行
    assert ins.client.post(f"/api/iot/farm/v1/insurer/ai-reports/{report}/access").status_code == 404

def test_other_insurer_and_expired_grant_get_404(ins):
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 demo")
    other = second_insurer_client(ins)
    assert other.post(f"/api/iot/farm/v1/insurer/ai-reports/{report}/access").status_code == 404
    revoke(ins, g)
    assert ins.client.post(f"/api/iot/farm/v1/insurer/ai-reports/{report}/access").status_code == 404

def test_upcoming_period_is_shown(ins):
    grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"], insured=("今天往前 10 天", "一年后"))
    item = ins.client.get("/api/iot/farm/v1/insurer/ai-reports").json()["data"]["items"][0]
    assert item["MONTH"] == [] and item["upcoming"]["index"] == 1
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_insurer_ai_reports_postgres.py -q`
- [ ] **Step 3: 实现，并把三条路由写进 nginx 路由表示例。**
- [ ] **Step 4: 跑测试** — 上面那条，加 `uv run pytest tests/farm/test_alert_nginx_routes.py tests/farm/test_insurer_media_postgres.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(insurer): 保险公司查看和下载 AI 分析报告"`

---

### Task 14：养殖公司的列表和下载

**Files:**
- Create: `src/huahai_iot_farm/ai_report_company_api.py`
- Modify: `src/huahai_iot_farm/api.py:2933-2955`（`install(router, run, service)`）；`src/huahai_iot_farm/media.py:96-105`（在照片逻辑之前加两个用途的分支）；`src/huahai_iot_farm/permissions.py:276` 附近的 `route_permission`（`/ai-reports` 要 `reports.read`）；`deploy/farm/nginx-farm-route-map.conf.example`
- Test: `tests/farm/test_ai_report_company_postgres.py`

**Interfaces:**
- Consumes: Task 9 `farm.company_ai_reports`、`farm.company_ai_report_asset_station`；Task 1 `period_label`、`TITLES`。
- Produces: `GET /organizations/{organization_id}/ai-reports`（见“数据约定 C”）；`authorize_asset(tx, asset: dict, *, purpose: str) -> dict`。

要点：
- 列表：`farm.company_ai_reports()` 的结果再按“这个人能不能看这个基地”过滤（照 `quality_reports._can_station`）；`can_download` = 有 `reports.download`。
- `media._asset_access`：`upload_purpose == "AI_REPORT_INSURER"` → 直接 `fail()`（404，公司接口永远拿不到保险公司版）；`== "AI_REPORT_COMPANY"` → `ai_report_company_api.authorize_asset`：`farm.company_ai_report_asset_station` 为 `NULL` → 404；要 `reports.read`，`purpose == "DOWNLOAD"` 时还要 `reports.download`；再核能看这个基地。
- 保险替身（`INSURER_VIEWER`）进这条公司路由一律 404。

- [ ] **Step 1: 写失败的测试**

```python
def test_company_sees_nothing_until_enabled_then_only_the_company_version(ins):
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    r = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    url = f"/api/iot/farm/v1/organizations/{ins.org}/ai-reports"
    assert ins.farm.get(url).json()["data"] == {"enabled": False, "can_download": ANY, "items": []}
    assert access_url(ins.farm, ins.org, r.company_asset).status_code == 404
    enable_company(ins, ins.org)
    data = ins.farm.get(url).json()["data"]
    assert data["items"][0]["report_no"].startswith("AIC-") and data["items"][0]["asset_id"] == str(r.company_asset)
    text = json.dumps(data, ensure_ascii=False)
    assert "AIR-" not in text and "insurer" not in text and "grant" not in text
    assert access_url(ins.farm, ins.org, r.company_asset).status_code == 200
    assert access_url(ins.farm, ins.org, r.insurer_asset).status_code == 404        # 保险公司版永远拿不到

def test_member_without_station_scope_or_permission_gets_nothing(ins):
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]); enable_company(ins, ins.org)
    r = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    west = member_client(ins, station="西平", permissions=["reports.read"])          # 看不到东平
    assert west.get(f"/api/iot/farm/v1/organizations/{ins.org}/ai-reports").json()["data"]["items"] == []
    assert access_url(west, ins.org, r.company_asset).status_code in (403, 404)
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_company_postgres.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试** — 上面那条，加 `uv run pytest tests/farm/test_quality_report_api.py tests/farm/test_alert_nginx_routes.py -q`。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 养殖公司查看公司版报告"`

---

### Task 15：平台后台接口

**Files:**
- Create: `src/huahai_iot_admin/ai_report_admin.py`
- Modify: `src/huahai_iot_admin/api.py:2168-2178`（`install_ai_report_routes(app, repository=…, clock=…, authenticated_dependency=…, write_dependency=…, success=…, api_error=…, record_event=…)`）；`src/huahai_iot_admin/permission_routes.py:27`（按需）；`deploy/nginx-admin-route-map.conf.example:144-163`
- Test: `tests/admin/test_ai_report_admin_api.py`（内存假仓库，照 `tests/admin/test_insurer_admin_api.py`）

**Interfaces:**
- Consumes: Task 7、Task 9 的 `admin_rpc` 函数。
- Produces: “数据约定 C”后台五条路由；请求体模型 `InsuredPeriodRequest{insured_from: str, insured_until: str}`、`CompanyAccessRequest{enabled: bool, expected_version: int, reason: str}`（都 `extra="forbid"`）。

要点：每条路由先 `require_platform(request, principal, action)`；写路由用 `write_dependency` 和 `command_value`（幂等键）；日期先在 Python 里校验成 `YYYY-MM-DD` 且结束不早于开始；`reason` 1–200 字。存储层照 `PostgresInsurerStore._call`（`insurer_admin.py:154`）。

- [ ] **Step 1: 写失败的测试**

```python
def test_everything_is_platform_only(client_as):
    company_admin = client_as("COMPANY_SUPER_ADMIN")
    for method, path, body in ROUTES:                                   # 五条路由
        assert company_admin.request(method, path, json=body).status_code == 403

def test_set_insured_period_validates_and_calls_the_rpc(platform, store):
    bad = platform.put(f"{P}/insurers/{I}/grants/{G}/insured-period",
                       json={"insured_from": "2027-01-01", "insured_until": "2026-01-01"}, headers=KEY)
    assert bad.status_code == 422 and store.calls == []
    ok = platform.put(f"{P}/insurers/{I}/grants/{G}/insured-period",
                      json={"insured_from": "2026-11-17", "insured_until": "2027-11-16"}, headers=KEY)
    assert ok.status_code == 200 and store.calls[0][0] == "admin_rpc.insurer_grant_set_insured"

def test_company_switch_and_regenerate(platform, store):
    r = platform.put(f"{P}/organizations/{ORG}/ai-report-access",
                     json={"enabled": True, "expected_version": 0, "reason": "试用开通"}, headers=KEY)
    assert r.status_code == 200
    assert platform.post(f"{P}/insurers/{I}/ai-reports/{R}/regenerate", headers=KEY).status_code == 200
    assert platform.get(f"{P}/insurers/{I}/ai-reports").json()["data"].keys() >= {"grants", "reports"}
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/admin/test_ai_report_admin_api.py -q`
- [ ] **Step 3: 实现，并把路由写进后台 nginx 路由表示例。**
- [ ] **Step 4: 跑测试** — 上面那条，加 `uv run pytest tests/admin/test_insurer_admin_api.py tests/admin/test_platform_settings_api.py -q`。
- [ ] **Step 5: 提交** — `git commit -m "feat(admin): 保险期、报告列表、重新生成和公司开通的后台接口"`

---

### Task 16：后台网页

**Files:**
- Create: `admin-web/src/insurers/InsurerAiReports.tsx`、`admin-web/src/insurers/InsuredPeriodDialog.tsx`、`admin-web/src/organizations/CompanyAiReportSwitch.tsx`
- Modify: `admin-web/src/insurers/insurers.api.ts`（加四个接口函数和演示传输层的假数据）、`admin-web/src/insurers/InsurersPage.tsx:184-193`（加第四个标签“AI 分析报告”）、`admin-web/src/insurers/InsurerGrants.tsx`（授权卡片上显示保险期和“填写保险期”）、`admin-web/src/organizations/OrganizationPage.tsx:75`（操作列加开关）、`admin-web/src/insurers/model.ts`（纯展示函数）
- Test: `admin-web/src/insurers/insurers.test.tsx`（补）、`admin-web/src/organizations/CompanyAiReportSwitch.test.tsx`

**Interfaces:**
- Consumes: “数据约定 C”后台五条路由。
- Produces: `insurersApi.aiReports(insurerId)`、`insurersApi.setInsuredPeriod(insurerId, grantId, body, key)`、`insurersApi.regenerateAiReport(insurerId, reportId, key)`；`organizationsApi` 那边的 `aiReportAccessList()`、`setAiReportAccess(organizationId, body, key)`；`model.ts` 里 `insuredText(grant) -> string`、`reportStateText(report) -> string`。

界面和文字（全中文，不出现技术词）：
- 授权卡片：有保险期显示“保险期 2026-11-17 至 2027-11-16”；没有显示橙色提醒“还没填保险期，不会出 AI 分析报告”和按钮“填写保险期”。授权没开“报告和检测资料”时显示“没开‘报告和检测资料’，不会出 AI 分析报告”。
- 保险期弹窗：两个日期框；一行说明“每期报告在这一期结束后的第二天早上 6 点自动生成。”；保险期结束日不早于授权到期日时，再显示一行提醒“授权到期后保险公司就看不到报告了。最后一期报告在保险期结束后才生成，要让保险公司看到，授权的到期日要比保险期晚几天。”
- “AI 分析报告”标签：按基地分组的表格，列：报告期、状态、版本、生成时间、公司版、操作。状态文字 `reportStateText`：`READY` →“已生成”；`PENDING` →“生成中”；`EMPTY` →“本期没有数据，没有出报告”；`FAILED` →“没有生成成功”。操作“重新生成”（先弹确认：“会生成新的一版，旧版保留。”）。
- 公司列表：平台超级管理员能看到“AI 分析报告：已开通 / 未开通”和“开通”/“关闭”按钮；点了弹窗要求填原因（1–200 字），关闭时提示“关闭后这家公司的人看不到任何一期报告。”

- [ ] **Step 1: 写失败的测试**

```tsx
it('提醒没填保险期的授权，并能填写', async () => {
  useDemo({ grants: [{ ...GRANT, insured_from: null, insured_until: null }] })
  render(<InsurersPage />); await openInsurer('示例保险公司')
  expect(await screen.findByText('还没填保险期，不会出 AI 分析报告')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '填写保险期' }))
  await fillDates('2026-11-17', '2027-11-16'); await user.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('保险期 2026-11-17 至 2027-11-16')).toBeInTheDocument()
})

it('报告标签列出各期状态，并能重新生成', async () => {
  useDemo({ reports: [{ ...REPORT, state: 'EMPTY' }, { ...REPORT, report_id: 'r2', index: 2, state: 'READY' }] })
  render(<InsurersPage />); await openInsurer('示例保险公司'); await user.click(screen.getByRole('tab', { name: 'AI 分析报告' }))
  expect(await screen.findByText('本期没有数据，没有出报告')).toBeInTheDocument()
  await user.click(screen.getAllByRole('button', { name: '重新生成' })[0])
  await user.click(screen.getByRole('button', { name: '确定' }))
  expect(demoCalls()).toContainEqual(['regenerateAiReport', expect.anything(), expect.anything()])
})

it('只有平台超级管理员能看到公司开通开关', async () => {
  renderSwitch({ roles: ['COMPANY_SUPER_ADMIN'] }); expect(screen.queryByText(/AI 分析报告/)).toBeNull()
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] }); expect(await screen.findByText('AI 分析报告：未开通')).toBeInTheDocument()
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/insurers/insurers.test.tsx src/organizations/CompanyAiReportSwitch.test.tsx`
- [ ] **Step 3: 实现**（组件从 `'../design'` 引；日期框用现有的 `TextField type="date"`）。
- [ ] **Step 4: 跑检查** — `cd admin-web && npm run typecheck && npx vitest run src/insurers src/organizations && npm run build`，预期全部通过。再在演示模式里打开页面用眼睛看一遍三处界面，截图路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 保险期、AI 分析报告列表和公司开通开关"`

---

### Task 17：小程序 — 保险公司的“报告”页（小程序仓库）

**Files:**（都在 `huahai-iot-miniapp-release-20261203-species/` 下）
- Create: `miniprogram/insurer/reports/index.js`、`index.wxml`、`index.wxss`、`index.json`、`miniprogram/insurer/reports/view.js`、`miniprogram/insurer/report-files.js`
- Modify: `miniprogram/app.json`（insurer 分包的 `pages` 加 `"reports/index"`）、`miniprogram/insurer/components/tabs/index.js:2-6`（`ITEMS` 加第四项“报告”，排在“预警”后面）
- Test: `tests/insurer-reports.test.cjs`、`tests/insurer-report-files.test.cjs`

**Interfaces:**
- Consumes: `GET /insurer/ai-reports`、`POST /insurer/ai-reports/{id}/access`、`GET /insurer/ai-reports/{id}/download`。
- Produces: `reportsView(raw) -> {groups:[{title, sub, sections:[{name, rows:[{reportId, periodLabel, meta, opening}], empty}], upcoming}], empty}`；`download(f, reportId, {active}) -> Promise<tempFilePath>`。

要点：
- 页面用 `s.define(...)`，三态用 `common.wxml` 的 `state` 模板和 `<hh-empty>`；每个基地一组，组里“月度 / 季度 / 年度”三个小标题（照 `insurer/unit/index.wxml:110-115` 的 `labGroups` 写法）；没有报告的小标题下写“还没有报告”；`upcoming` 显示一行灰字“第 N 个月（M-D 至 M-D）还没到时间，M 月 D 日早上 6 点后可以看”。
- 每行两个按钮：“查看”→ `wx.openDocument({ filePath, fileType: 'pdf', showMenu: false })`；“下载”→ `showMenu: true`，并在打开前提示一次“打开后点右上角，可以保存到手机或转发”。
- `report-files.js` 照 `insurer/files.js` 的三项核对写，只是下载地址必须恰好等于 `apiBaseUrl + '/insurer/ai-reports/{reportId}/download'`。**不改 `insurer/files.js` 和 `insurer/unit/index.js`**（那里的 `showMenu:false` 断言保持不动）。
- 打开系统预览时不整页重读（照 `insurer/unit/index.js:56-66` 的 `viewing` 标记）。
- 整页为空时：“还没有 AI 分析报告。每期结束后的第二天早上 6 点自动生成。”

- [ ] **Step 1: 写失败的测试**

```js
test('按基地和月度季度年度分组，没到时间的一期单独一行', () => {
  const v = reportsView({ items: [{ station_name: '示例基地', organization_name: '示例养殖公司',
    MONTH: [{ report_id: 'r1', title: '承保基地月度AI分析报告', period_label: '2026-11-17 至 2026-12-16（保险期第 1 个月）', version: 1, generated_at: '2026-12-17T06:00:05+08:00' }],
    QUARTER: [], YEAR: [], upcoming: { kind: 'MONTH', index: 2, period_start: '2026-12-17', period_end: '2027-01-16', available_on: '2027-01-17' } }] })
  assert.equal(v.groups[0].sections.map(s => s.name).join(), '月度,季度,年度')
  assert.equal(v.groups[0].sections[1].empty, '还没有报告')
  assert.match(v.groups[0].upcoming, /第 2 个月.*还没到时间.*1 月 17 日早上 6 点后可以看/)
})

test('空列表给出说明', () => {
  assert.match(reportsView({ items: [] }).empty, /还没有 AI 分析报告/)
})

test('查看不带菜单，下载带菜单', async () => {
  const page = loadPage({ download: async () => '/tmp/a.pdf' })
  await page.view({ currentTarget: { dataset: { id: 'r1' } } })
  assert.equal(wx.openDocument.lastCall.showMenu, false)
  await page.download({ currentTarget: { dataset: { id: 'r1' } } })
  assert.equal(wx.openDocument.lastCall.showMenu, true)
})

test('下载地址不是约定的那一条就拒绝', async () => {
  const f = fakeF({ access: { url: '/api/iot/farm/v1/insurer/media/x/download', headers: GRANT } })
  await assert.rejects(download(f, 'r1'))
})
```

- [ ] **Step 2: 跑测试确认失败** — `node --test tests/insurer-reports.test.cjs tests/insurer-report-files.test.cjs`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `node --test tests/insurer-*.test.cjs && cd miniprogram && npm run check`，预期全部通过（现有 `insurer-unit.test.cjs` 的两条 `showMenu === false` 断言不能动）。
- [ ] **Step 5: 提交**（在小程序仓库）— `git commit -m "feat(miniapp/insurer): 保险公司查看和下载 AI 分析报告"`

---

### Task 18：小程序 — 养殖公司“报告”页里的“AI 分析报告”（小程序仓库）

**Files:**
- Create: `miniprogram/services/ai-report-view.js`
- Modify: `miniprogram/services/reports.js:123-133`（`createReports` 加 `aiReports()`，调 `GET /ai-reports`）、`miniprogram/pages/reports/index.js`、`index.wxml:7`（`.report-tabs` 加第三项“AI 分析报告”）、`index.wxss`
- Test: `tests/ai-report-view.test.js`、`tests/reports-ai.test.js`

**Interfaces:**
- Consumes: `GET /organizations/{org}/ai-reports`；现有 `f.files.download(assetId, {purpose, scope, active})`。
- Produces: `aiReportView(raw) -> {enabled, canDownload, groups:[{title, rows:[{reportId, assetId, periodLabel, meta}]}], empty}`。

要点：
- 第三个切换项只在 `enabled` 为真时显示；没开通时页面和现在一模一样（不出现任何“未开通”字样）。
- 列表按基地分组；每行“查看”（`purpose: 'VIEW'`，`showMenu: false`），`canDownload` 为真时多一个“下载”（`purpose: 'DOWNLOAD'`，`showMenu: true`）。
- 页面上不出现“保险”两个字。

- [ ] **Step 1: 写失败的测试**

```js
test('没开通时没有这一组', () => {
  const v = aiReportView({ enabled: false, can_download: false, items: [] })
  assert.equal(v.enabled, false); assert.deepEqual(v.groups, [])
})

test('开通后按基地分组，文字里没有“保险”', () => {
  const v = aiReportView({ enabled: true, can_download: true, items: [{ report_id: 'r1', asset_id: 'a1', station_name: '示例基地',
    title: '承保基地月度AI分析报告', period_label: '2026-11-17 至 2026-12-16（保险期第 1 个月）', report_no: 'AIC-M01-20261117-77B2D0', version: 1, generated_at: '2026-12-17T06:00:05+08:00' }] })
  assert.equal(v.groups[0].title, '示例基地')
  assert.ok(!JSON.stringify(v).includes('保险公司'))
})

test('下载按权限带菜单', async () => {
  const page = loadReportsPage({ aiReports: ENABLED })
  await page.aiView({ currentTarget: { dataset: { asset: 'a1' } } })
  assert.deepEqual([files.lastCall.purpose, wx.openDocument.lastCall.showMenu], ['VIEW', false])
  await page.aiDownload({ currentTarget: { dataset: { asset: 'a1' } } })
  assert.deepEqual([files.lastCall.purpose, wx.openDocument.lastCall.showMenu], ['DOWNLOAD', true])
})
```

（`period_label` 和 `title` 里本来就有“保险期”“承保”，那是报告名称的一部分，照原样显示；第二个用例只查“保险公司”。）

- [ ] **Step 2: 跑测试确认失败** — `cd miniprogram && node --test ../tests/ai-report-view.test.js ../tests/reports-ai.test.js`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `cd miniprogram && npm test && npm run check`，预期全部通过。
- [ ] **Step 5: 提交**（在小程序仓库）— `git commit -m "feat(miniapp/reports): 养殖公司查看 AI 分析报告"`

---

### Task 19：部署配置和文档

**Files:**
- Create: `deploy/farm/huahai-farm-ai-reports.service.example`、`deploy/farm/farm-ai-reports.env.example`
- Modify: `docs/DEPLOYMENT.md`（加一节“AI 分析报告（078–080）”）、`deploy/farm/requirements-report-runtime.candidate.lock`（只在缺 `pillow` 时补，并跑 `tests/farm/test_report_runtime_candidate_lock.py`）、`src/huahai_iot_farm/insurer_catalog.py:11-30`（“报告和检测资料”的说明加上“AI 分析报告”）
- Test: `tests/farm/test_insurer_catalog.py`（补一条）、`tests/farm/test_alert_nginx_routes.py`（已由 T13–T15 覆盖，这里再跑一次）

要点：
- 服务文件照 `huahai-farm-quality-reports.service.example`，`--task ai-reports`；环境文件示例三行：`HUAI_FARM_TASK_INTERVAL_SECONDS=60`、`HUAI_FARM_AI_REPORT_LLM_ENABLED=false`、`HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED=false`。**两个开关在示例里都是 false**；文档写明：用户 2026-12-05 已同意外发统计数字，上线时按 L2 规矩再确认一次后才改成 true。
- `docs/DEPLOYMENT.md` 新节写清：
  1. 顺序：备份数据库 → 078 → 079 → 080 → 后端 → 新服务单元 → 网页 → 小程序；每一步的命令（照现有章节的 `psql … -f` 写法）。
  2. 回退顺序：停新服务 → 080 回退 → 079 回退 → 078 回退（078 回退前要先处理已登记的两种用途的文件）。
  3. nginx：`/insurer/ai-reports…`、`/organizations/…/ai-reports`、后台五条路由，边缘和中继两层都要加，各自 `nginx -t` 再 reload。
  4. 上线后要做的事：平台管理员给授权填保险期；需要的公司开通；用线上已有的雨量读数把算法回算一遍、人工核对（设计稿 §15 第 5 条）。
  5. 上线那一刻，保险期里已经结束的各月会自动补出。
- 不写任何真实地址、密码、公司名。

- [ ] **Step 1: 写服务文件、环境示例、文档和目录说明；补 `test_insurer_catalog.py` 的一条断言**（“报告和检测资料”的说明里含“AI 分析报告”）。
- [ ] **Step 2: 跑检查** — `uv run pytest tests/farm/test_insurer_catalog.py tests/farm/test_alert_nginx_routes.py tests/farm/test_report_runtime_candidate_lock.py -q`，预期全部通过。
- [ ] **Step 3: 提交** — `git commit -m "docs(deploy): AI 分析报告的服务配置和上线步骤"`

---

### Task 20：本机联调和验收记录

**Files:**
- Create: `docs/plans/INSURER_AI_REPORT_PHASE1_ACCEPTANCE_20261205.md`
- Test: `tests/farm/test_ai_report_end_to_end_postgres.py`（一条，贯通全流程）

- [ ] **Step 1: 重建本地测试库**（含 078–080）。
- [ ] **Step 2: 写一条贯通测试并跑通。** 场景：建授权（含“报告和检测资料”等种类，保险期 = 两个月前的今天起一年）→ 往东平两口塘灌 35 天的“现场实测”水质读数和气象站读数（含一次雨量清零、一段 3 小时中断）→ 任务跑两轮 → 断言：出了第 1 个月的报告、状态 `READY`、没有重复；保险人员列表里有它、能下载到 PDF；PDF 文字里有固定句、有“大雨”那一天、没有任何手机号（正则 `1[3-9]\d{9}`）；公司没开通时公司列表为空；开通后重新生成，公司拿到的 PDF 里没有保险公司的名字；把同样的读数标成测试资料再跑 → 报告是 `EMPTY`。
- [ ] **Step 3: 跑一次 `tests/farm` 全量和 `tests/admin` 相关部分**，对照基线，把新增失败（应为 0）写进验收记录。命令：`uv run pytest tests/farm -q -p no:cacheprovider` 和 `uv run pytest tests/admin/test_ai_report_admin_api.py tests/admin/test_insurer_admin_api.py -q`。
- [ ] **Step 4: 用眼睛看。** 本机起后端和演示数据，生成一份真实走完流程的 PDF，逐页对照样稿 ⑨⑩⑪；后台三处界面、小程序两处页面（开发者工具）各截一张图。
- [ ] **Step 5: 写验收记录**，分开列出：自动测试结果；数据库迁移和回退演练；实际界面和 PDF 的截图位置；**没有做的**（真机、真实收件、线上数据回算雨量）；设计稿 §14 第 1 行每一条的对应证据。
- [ ] **Step 6: 提交** — `git commit -m "docs(plans): AI 分析报告第 1 期验收记录"`

---

## 留给用户的事（上线前后）

1. 合并、发布、执行 078–080、改 nginx、上传小程序：每一步都要你单独同意。
2. 打开“把统计数字交给大模型”的两个开关：你 2026-12-05 已同意，上线时再跟你确认一次。
3. 在后台给保险授权填保险期；给需要的养殖公司开通。
4. 授权的到期日要比保险期晚几天，保险公司才能看到最后一期报告（后台填保险期时会提醒）。
