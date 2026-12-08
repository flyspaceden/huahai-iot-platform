# 锦鲤月度养殖报告 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 每家锦鲤公司每月 1 号北京时间 6:00 后自动出一份上个月的《锦鲤月度养殖报告》PDF（水质、预警和病害风险、鱼群变化、生长、品相、照片参赛、全部鱼附表），公司负责人和管全公司的管理员在小程序锦鲤首页「月度报告」里按月查看、下载。

**Architecture:** 单独一套，不碰保险报告：新表 `farm.koi_monthly_reports`（迁移 102，一家公司一个月一行，带状态、租约、重试时间、月底在养数、文件）。生成挂在现有例行任务 `koi-routine` 的最后一步：取数（鱼、水质）→ 拼事实 → 排 PDF → 登记文件并改状态。取数直接用只读 SQL（这些表的行级安全只按公司隔离，例行任务的系统账号在本公司内可读），不经过带权限检查的页面读取函数，不给系统账号加任何权限，不写 SECURITY DEFINER 函数。PDF 只**导入** `ai_report_pdf.py` / `ai_report_charts.py` 的现成函数，不改这两个文件。

**Tech Stack:** PostgreSQL（迁移 102）、Python 3（`src/huahai_iot_farm`，psycopg3、reportlab，均已有）、原生微信小程序（另一个仓库，`node --test`）。不加新依赖。

**Spec:** `docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md`（用户 2026-12-08 确认）。执行的人两份都要读。

## Global Constraints

- **用户定的（逐字照做）：**
  - 给锦鲤老板看，**不给保险公司**；按月自动出 PDF；正文只放汇总和“值得注意的鱼”，全部鱼明细放附表。
  - 鱼的进出、换池、改状态**按录入时间算月份**（流水 `recorded_at`、建档 `created_at`、删档 `deleted_at`），不按 `effective_date`；补录的在明细里注明“补录，实际日期 X 月 X 日”；月初在养数接上月报告的月底数。
- **保险报告零改动**：不改 `ai_report_*.py`、`insurer_ai_reports.py`、`farm.ai_report_*` 表和函数、`runtime_task_scopes`。只允许从 `ai_report_pdf` / `ai_report_charts` **导入**。最后一个任务要跑一遍保险报告现有测试证明没受影响。
- **读数据出错算生成失败，绝不当成“没有数据”**；没有记录写“本月没有记录”，不写 0。
- 报告里**不写药名**，不写诊断结论；病害风险沿用 `koi_disease_risk.NOTE` 的口径。
- 结论句由程序写，**不调大模型**。
- 时间一律北京时间（`ZoneInfo("Asia/Shanghai")`）。月份区间 = `[当月 1 日 00:00, 次月 1 日 00:00)`。出报告时刻 = 次月 1 日 06:00 以后。
- 失败重试：最多 5 次，失败后依次等 30 分钟、1 小时、2 小时、4 小时；第 5 次失败停在 `FAILED`。
- 谁能看（后端唯一判定，`koi_monthly_api.can_view`）：`tx.is_company_permission_owner()` 为真（公司超级管理员），或成员 `role_code in ('MANAGER', 'COMPANY_ADMIN')`（场长、公司管理员）且 `scope_mode == 'ALL_COMPANY'`。能下载 = 能看且（`tx.is_company_permission_owner()`，或 `reports.download` 在 `tx.permissions()` 里）。其余一律 404（含养殖员、技术员、保险查看替身 `INSURER_VIEWER`、只看大屏的账号、别的公司）。非锦鲤公司 404（`koi_manual.require_koi`）。小程序不自己判断谁能看，入口显不显示以列表接口返回 200 还是 404 为准。
- 四档文字用代码里现有的：优秀 / 正常 / 注意 / 危险。评分档用 `koi_scores.BAND_LABEL`，报告里写成“评分档：前 10% 档”这种说法，不写“全公司前 10%”。
- 衍生指标（非离子氨、水温日变化、pH 日波动）本期不进月报，数据说明里写一句。
- 两个仓库是**公开**的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实人名、真实公司名。测试公司名用“示例锦鲤场”。
- 只在本机做：不推送、不部署、不上传小程序、不连生产。整件事是 **L2**（有迁移）：推送、合并、发布、执行迁移各要用户单独同意。
- 平台分支：本计划所在的 `claude/koi-monthly-report-design-20261208`（基于 main @6eac214），开发接着在这个分支上做，工作区 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-monthly-20261208`。小程序：在 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-monthly-20261208` 从 `origin/main`（@9987860）新建工作区，分支 `claude/mini-koi-monthly-report-20261208`。
- 迁移编号 102：动手前执行 `git fetch origin && git ls-tree --name-only origin/main sql/baseline/next/ | tail -3`，被占就顺延并全文替换。写法照 094–101，回退放 `rollback/`。改 `media_assets_upload_purpose_check` 时**逐字保留 094 里的八个值**再加一个。
- 本机测试库：用已在跑的容器 `huahai-p45b-pg16`（端口 55942，结构已到 101）。把 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-phase45-20261208/.local/farm-dev/` 里的 `owner-dsn`、`runtime-dsn`、`audit-owner-dsn`、`audit-runtime-dsn`、`test-pg-password` 复制到本工作区 `.local/farm-dev/`（目录 700、文件 600，不进 git）。**绝不使用端口 55801、55461**（`scripts/dev/live_test_db.sh` 默认是 55801，不要不带参数跑它）。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例，只跑相关文件；`tests/farm` 全量只在最后一个任务跑一次（本机基线：main 上 56 failed / 18 errors 是原有的）。
- 禁止 `git stash`、`git add -A`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`。

## Review Focus

1. **12 月才补录的 11 月死鱼**：必须进 12 月报告的“死亡”并标“补录，实际日期 11 月 28 日”，11 月报告不变；12 月的月初数 = 11 月报告存下的月底数，加减式成立。（Task 2 用例）
2. **读探头序列时数据库出错**：这份报告记失败并排重试，状态不是“本月无数据”，也不出缺水质的 PDF。（Task 6 用例）
3. **例行任务每 10 分钟跑一轮、可能两个进程同时跑**：同一公司同一月只出一份、只登记一个文件；月报出错不影响预警开启、每日摘要、清视频。（Task 6 用例）
4. **没权限的人拿到文件编号直接调通用下载接口**：普通养殖员、只管部分池的管理员、保险查看替身、别的公司，一律 404。（Task 7 用例）
5. **一条鱼同月内卖出又改回在养、或建档当月就删档**：加减式两边都记，月底在养数仍然对得上；不在养的鱼删档不减在养数。（Task 2 用例）

---

## 约定（各任务共用）

### A. 表 `farm.koi_monthly_reports`（Task 1 建）

| 列 | 类型 | 说明 |
|---|---|---|
| `report_id` | uuid PK | `gen_random_uuid()` |
| `organization_id` | uuid NOT NULL | 引用 `iot.organizations` |
| `month` | date NOT NULL | 当月 1 日；CHECK `extract(day from month)=1` |
| `state` | text NOT NULL DEFAULT `'QUEUED'` | `QUEUED` / `RUNNING` / `READY` / `EMPTY` / `FAILED` |
| `attempts` | int NOT NULL DEFAULT 0 | 已失败几次，0–5 |
| `next_attempt_at` | timestamptz NOT NULL DEFAULT `clock_timestamp()` | 到点才能领 |
| `lease_token` | uuid | `RUNNING` 时非空 |
| `lease_until` | timestamptz | `RUNNING` 时非空；租约 15 分钟 |
| `closing_keeping` | int | 月底在养数；`READY`、`EMPTY` 必填 |
| `asset_id` | uuid | `READY` 必填；`(organization_id, asset_id)` 引用 `farm.media_assets` |
| `pdf_sha256` | text | `READY` 必填 |
| `payload` | jsonb | `READY` 必填（约定 B） |
| `error` | text | 给后台看的中文说明，不带异常原文 |
| `generated_at` | timestamptz | `READY`、`EMPTY` 必填 |
| `created_at` | timestamptz NOT NULL DEFAULT `clock_timestamp()` | |

- `UNIQUE (organization_id, month)`。
- 行级安全照 044：`company_boundary`，`USING (organization_id = farm.company()) WITH CHECK (同)`，`FORCE ROW LEVEL SECURITY`。
- 授权：`REVOKE ALL … FROM PUBLIC`；`huahai_farm_runtime` 得 `SELECT`、`INSERT (organization_id, month)`、`UPDATE (state, attempts, next_attempt_at, lease_token, lease_until, closing_keeping, asset_id, pdf_sha256, payload, error, generated_at)`。没有 DELETE。
- `media_assets_upload_purpose_check` 增加 `'KOI_MONTHLY_REPORT'`。

### B. 快照 `payload`（Task 4 拼，Task 5 排版，存进表）

数值都是数字（小数保留 2 位，体长 1 位），排版时再转文字；没有的是 `null`，不是 0。日期是 `YYYY-MM-DD` 字符串。

```json
{
  "month": "2026-11",
  "days": ["2026-11-01", "…", "2026-11-30"],
  "ranges_version": "2026-11-25.1",
  "overview": {
    "ponds": 3, "keeping": 42, "created": 5, "sold": 2, "culled": 1, "dead": 1,
    "alerts": 4, "completeness": 0.87,
    "lines": ["本月 3 口池水质有 2 天进入“注意”或“危险”，集中在 1 号池的氨氮。"]
  },
  "ponds": [{
    "unit_id": "…", "name": "1 号池", "data_days": 28,
    "indicators": [
      {"key": "temp", "name": "水温", "unit": "℃", "source": "PROBE",
       "mean": 18.42, "min": 15.1, "max": 21.3, "data_days": 28,
       "band_days": {"GREAT": 20, "OK": 6, "WARN": 2, "DANGER": 0},
       "daily": [18.2, null, "…每天一个，与 days 等长"]},
      {"key": "kh", "name": "KH 碱度", "unit": "mg/L", "source": "MANUAL",
       "mean": 95.0, "min": 90.0, "max": 100.0, "data_days": 2, "band_days": {"GREAT": 2, "OK": 0, "WARN": 0, "DANGER": 0},
       "readings": [{"date": "2026-11-03", "value": 90.0, "level": "GREAT"}]}
    ]
  }],
  "alerts": {"total": 4, "rows": [
    {"pond": "1 号池", "metric": "氨氮", "count": 3,
     "worst": {"at": "2026-11-12 07:40", "level": "CRITICAL", "value": 1.2}}]},
  "risks": [{"pond": "1 号池", "name": "烂鳃病", "days": 3}],
  "stock": {
    "opening": 40, "created": 5, "sold": 2, "culled": 1, "dead": 1, "restored": 1, "deleted": 0, "closing": 42,
    "changes": [{"kind": "DEAD", "code": "K-012", "variety": "红白", "pond": "1 号池",
                 "recorded_on": "2026-12-05", "effective_on": "2026-11-28", "backfilled": true}],
    "moves": [{"code": "K-003", "variety": "大正", "from": "1 号池", "to": "2 号池",
               "recorded_on": "2026-11-10", "effective_on": "2026-11-10", "backfilled": false}]
  },
  "growth": {
    "comparable": 12, "mean": 1.8,
    "by_variety": [{"variety": "红白", "count": 5, "mean": 2.1}],
    "fastest": [{"code": "K-001", "variety": "红白", "pond": "1 号池", "before": 30.0, "after": 34.5, "delta": 4.5}],
    "slowest": []
  },
  "scores": {
    "scored": 10, "bands": {"TOP10": 1, "TOP25": 3, "TOP50": 4, "REST": 2},
    "improved": [{"code": "K-001", "variety": "红白", "pond": "1 号池", "before": 70, "after": 82, "delta": 12}],
    "declined": []
  },
  "media": {"photos": 30, "fish_with_photos": 14, "videos": 2,
            "shows": [{"code": "K-001", "show_name": "示例品评会", "show_year": 2026, "class_name": "45 部", "placing": "优胜"}]},
  "appendix": [{"code": "K-001", "variety": "红白", "sex": "FEMALE", "birth_year": 2024, "pond": "1 号池",
                "status": "KEEPING", "length": 34.5, "growth": 4.5, "score": 82, "band": "TOP25", "photos": 3}]
}
```

- `changes.kind`：`CREATED` / `SOLD` / `CULLED` / `DEAD` / `RESTORED` / `DELETED`。`backfilled` = `effective_on` 不在本月内（`CREATED`、`DELETED`、`RESTORED` 没有业务日期，`effective_on` 为 `null`、`backfilled` 为 `false`）。
- 探头指标那一条如果这口池同月也有手工读数，多带一个 `"manual_readings": [{"date", "value", "level"}]`。
- `fastest`/`slowest`/`improved`/`declined` 各最多 5 条；可比的鱼不足 2 条时 `slowest` 为空（免得同一条鱼既最快又最慢）；`improved` 只收 `delta>0`，`declined` 只收 `delta<0`。
- `appendix` 的范围：月底未删档且（月底在养，或本月有 `SOLD`/`CULLED`/`DEAD` 变动）的鱼；按池名、再按编号排序。

### C. 接口 `GET /organizations/{organization_id}/koi/monthly-reports`（Task 7 建，Task 8 用）

```json
{"can_download": true,
 "items": [{"month": "2026-11", "state": "READY", "asset_id": "…", "generated_at": "2026-12-01T06:10:03+08:00"},
           {"month": "2026-10", "state": "EMPTY", "asset_id": null, "generated_at": "…"}]}
```

- 按月份倒序，最多 36 条。`state` 对外四种：`READY`、`EMPTY`、`FAILED`、`PENDING`（库里的 `QUEUED` 和 `RUNNING` 都报 `PENDING`）。`asset_id` 只在 `READY` 时给。
- 没权限或不是锦鲤公司：404。
- 文件走通用的 `POST …/media/{asset_id}/access-url` 与 `GET …/download`。

### D. 生成步骤的出错说明（写进 `error` 列）

| 情况 | 文字 |
|---|---|
| 还会重试 | `月度报告生成暂未完成，将自动重试` |
| 5 次都失败 | `月度报告生成失败，请检查服务端诊断` |

---

## 文件一览

平台（新建）：
- `sql/baseline/next/102_koi_monthly_reports.sql`、`sql/baseline/next/rollback/102_koi_monthly_reports_down.sql`
- `src/huahai_iot_farm/koi_monthly_fish.py` — 鱼群加减式、明细、换池、生长、品相、照片参赛、附表
- `src/huahai_iot_farm/koi_monthly_water.py` — 每池每指标按日统计、四档天数、手工读数、预警、病害风险天数
- `src/huahai_iot_farm/koi_monthly_facts.py` — 拼快照、概况数字、结论句、“本月无数据”判断
- `src/huahai_iot_farm/koi_monthly_pdf.py` — 排 PDF
- `src/huahai_iot_farm/koi_monthly_worker.py` — 排期、领任务、生成、登记、失败重试
- `src/huahai_iot_farm/koi_monthly_api.py` — 列表接口、文件权限
- `scripts/koi_monthly_report_reset.py` — 运维把某公司某月重置回排队
- 测试：`tests/farm/test_koi_monthly_102_postgres.py`、`test_koi_monthly_fish.py`、`test_koi_monthly_fish_postgres.py`、`test_koi_monthly_water.py`、`test_koi_monthly_facts.py`、`test_koi_monthly_pdf.py`、`test_koi_monthly_worker_postgres.py`、`test_koi_monthly_api_postgres.py`
- `docs/plans/KOI_MONTHLY_REPORT_ACCEPTANCE_20261208.md`

平台（修改，各只加几行）：
- `src/huahai_iot_farm/runtime_tasks.py` — `koi_routine_once` 最后加一步
- `src/huahai_iot_farm/media.py` — `_asset_access` 加一个用途分支
- `src/huahai_iot_farm/api.py` — 注册列表路由

小程序（新建工作区）：
- `miniprogram/services/koi-monthly.js`（新）、`miniprogram/koi/monthly/index.{js,json,wxml,wxss}`（新）、`miniprogram/app.json`（`koi` 分包加一页）、`miniprogram/components/koi-home/index.{js,wxml,wxss}`（加入口）、`tests/koi-monthly.test.cjs`（新）

**可同时做的任务：** Task 1、2、3、5、8 互不依赖（都只依赖上面的约定）。Task 4 等 2、3；Task 6 等 1、4、5；Task 7 等 1；Task 9 最后。

---

### Task 1: 迁移 102（报告表、文件用途）

**Files:**
- Create: `sql/baseline/next/102_koi_monthly_reports.sql`
- Create: `sql/baseline/next/rollback/102_koi_monthly_reports_down.sql`
- Test: `tests/farm/test_koi_monthly_102_postgres.py`

**Interfaces:**
- Produces: 约定 A 的表、约束、授权；`media_assets.upload_purpose` 可取 `'KOI_MONTHLY_REPORT'`。

- [ ] **Step 1: 写失败的测试**（照 `tests/farm/test_koi_photo_scores_048_postgres.py` 的写法连库）

```python
def test_runtime_can_queue_one_report_per_month(database, koi_company):
    # 用运行账号、在公司上下文里：插入 (organization_id, month='2026-11-01') 成功，state 默认 'QUEUED'
    # 同一 (organization_id, month) 再插一次 → psycopg.errors.UniqueViolation
    # month='2026-11-02' → psycopg.errors.CheckViolation

def test_other_company_rows_invisible(database, koi_company):
    # 属主账号给另一家公司插一行；运行账号在本公司上下文 SELECT count(*) 仍只看到自己的

def test_state_shape_and_purpose(database, koi_company):
    # UPDATE state='READY' 但 asset_id 为空 → CheckViolation
    # UPDATE state='RUNNING' 但 lease_token 为空 → CheckViolation
    # media_assets 插入 upload_purpose='KOI_MONTHLY_REPORT' 成功；'AI_REPORT_COMPANY' 仍成功
    # 运行账号 DELETE FROM farm.koi_monthly_reports → InsufficientPrivilege
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/farm/test_koi_monthly_102_postgres.py -q`
Expected: FAIL（表不存在）

- [ ] **Step 3: 写迁移和回退**

照约定 A。状态形状用一个 CHECK：`RUNNING` ⇔ `lease_token`、`lease_until` 都非空；`READY` ⇒ `asset_id`、`pdf_sha256`、`payload`、`closing_keeping`、`generated_at` 非空；`EMPTY` ⇒ `closing_keeping`、`generated_at` 非空且 `asset_id` 为空；`attempts BETWEEN 0 AND 5`。文件头照 094–101 写说明和“可重复执行”。回退：删表，把 `media_assets_upload_purpose_check` 恢复成 094 的八个值（回退前提：没有 `KOI_MONTHLY_REPORT` 的行，有就报错停下）。

- [ ] **Step 4: 把迁移套到本机库，跑测试确认通过**

Run: `psql "$(cat .local/farm-dev/owner-dsn)" -v ON_ERROR_STOP=1 -f sql/baseline/next/102_koi_monthly_reports.sql && uv run pytest tests/farm/test_koi_monthly_102_postgres.py -q`
Expected: PASS；迁移再执行一遍不报错。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/102_koi_monthly_reports.sql sql/baseline/next/rollback/102_koi_monthly_reports_down.sql tests/farm/test_koi_monthly_102_postgres.py
git commit -m "feat(koi): 月度报告表和文件用途（迁移 102）"
```

---

### Task 2: 鱼群部分（加减式、生长、品相、照片参赛、附表）

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_fish.py`
- Test: `tests/farm/test_koi_monthly_fish.py`（纯函数）、`tests/farm/test_koi_monthly_fish_postgres.py`（取数）

**Interfaces:**
- Produces:
  - `class LedgerMismatch(Exception)` — 加减式对不上。
  - `read(tx, start: datetime, end: datetime) -> dict` — 只读 SQL 取原始行：`{"fish": [...], "events": [...], "photos": [...], "scores": [...], "shows": [...], "ponds": {unit_id: name}}`。不调用 `tx.require`，不经过 `koi_fish.py` 的函数。`fish` 含已删档的（要算删档）；`events`、`shows` 取 `recorded_at < end` 的全部；`photos` 取未作废的全部（要找月初以前的体长）；`scores` 取 `state='SUCCEEDED'` 的。
  - `build(rows: dict, start: datetime, end: datetime, opening: int | None) -> dict` — 纯函数，返回 `{"stock", "growth", "scores", "media", "appendix"}`（约定 B 的同名部分）。`opening` 为 `None` 时自己倒推月初数。加减式不成立抛 `LedgerMismatch`。

**口径（实现必须照做）：**
- 某时刻 T 的在养：`created_at < T`、未在 T 前删档、且“T 前最后一条 STATUS 流水的 `to_value`”为 `KEEPING`（没有流水就是在养）。流水按 `recorded_at` 排序。
- 本月变动（时间都在 `[start, end)`，转成北京时间日期写 `recorded_on`）：
  - `CREATED`：`created_at` 在本月。
  - STATUS 流水 `recorded_at` 在本月：`KEEPING→SOLD/CULLED/DEAD` 记对应一类；`非在养→KEEPING` 记 `RESTORED`；非在养之间互改（如 `SOLD→DEAD`）不进加减式、不进明细。
  - `DELETED`：`deleted_at` 在本月，且删档那一刻这条鱼在养；不在养的鱼删档不记。
  - MOVE 流水 `recorded_at` 在本月进 `moves`（`from_value`/`to_value` 是 unit_id，换成池名）。
- `closing` 独立按“end 时刻的在养”数出来；`opening + created − sold − culled − dead + restored − deleted == closing` 不成立就抛 `LedgerMismatch`。
- 生长：只用 `media_kind='PHOTO'`、未作废、`length_cm` 非空的照片，按 `taken_at`。`after` = 本月内最后一张的体长，`before` = `start` 之前最后一张的体长，两者都有才算可比；`delta = after − before`。
- 品相：评分所属照片的 `taken_at` 认月份；只用 `SUCCEEDED` 且评分的 `length_cm` 等于照片现在的 `length_cm`（照 `koi_scores._stale`）。每条鱼取本月最新一次（按照片 `taken_at`，同一张照片多次评分取 `finished_at` 最新）。和 `start` 之前最新一次比，**两次 `model_version` 相同才比**。
- `media.videos`：`media_kind='VIDEO'`、未作废、`taken_at` 在本月。`media.shows`：未作废、`recorded_at` 在本月。

- [ ] **Step 1: 写失败的测试**（`test_koi_monthly_fish.py`，手写行数据，时间用带时区的 datetime）

```python
NOV, DEC, JAN = month("2026-11"), month("2026-12"), month("2027-01")  # 北京时间各月 1 日 00:00

def test_backfilled_death_counts_in_month_recorded():
    # 一条鱼 10 月建档；STATUS KEEPING→DEAD，effective_date=2026-11-28，recorded_at=2026-12-05 10:00+08
    nov = build(rows, NOV, DEC, opening=None)["stock"]
    assert (nov["opening"], nov["dead"], nov["closing"]) == (1, 0, 1)
    dec = build(rows, DEC, JAN, opening=nov["closing"])
    assert dec["stock"]["dead"] == 1 and dec["stock"]["closing"] == 0
    assert dec["stock"]["changes"] == [{"kind": "DEAD", "code": "K-012", "variety": "红白", "pond": "1 号池",
        "recorded_on": "2026-12-05", "effective_on": "2026-11-28", "backfilled": True}]

def test_sold_then_restored_and_created_then_deleted_in_same_month():
    # 鱼 A：11 月内 KEEPING→SOLD 再 SOLD→KEEPING；鱼 B：11 月建档、11 月删档；鱼 C：10 月已 SOLD、11 月删档
    s = build(rows, NOV, DEC, opening=None)["stock"]
    assert (s["opening"], s["created"], s["sold"], s["restored"], s["deleted"], s["closing"]) == (1, 1, 1, 1, 1, 1)

def test_wrong_opening_raises():
    with pytest.raises(LedgerMismatch):
        build(rows, NOV, DEC, opening=99)

def test_growth_needs_length_before_and_in_month():
    # 鱼 A：10-20 体长 30.0，11-25 体长 34.5 → 可比，delta 4.5；鱼 B：只有 11 月体长 → 不可比
    g = build(rows, NOV, DEC, opening=None)["growth"]
    assert g["comparable"] == 1 and g["mean"] == 4.5 and g["fastest"][0]["delta"] == 4.5 and g["slowest"] == []

def test_scores_skip_stale_and_other_model():
    # 鱼 A：10 月 70 分（模型 m1），11 月 82 分（m1）→ improved delta 12
    # 鱼 B：10 月 60 分（m0），11 月 75 分（m1）→ 计入 bands，不进 improved/declined
    # 鱼 C：11 月评分的 length_cm 与照片现在的不同 → 不计入
    sc = build(rows, NOV, DEC, opening=None)["scores"]
    assert sc["scored"] == 2 and [(i["code"], i["delta"]) for i in sc["improved"]] == [("A", 12)]
    assert sc["declined"] == []
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_fish.py -q`，Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `build(rows, start, end, opening)`**（纯函数，照上面口径）

- [ ] **Step 4: 跑测试确认通过** — 同上命令，Expected: PASS

- [ ] **Step 5: 写取数的失败测试**（`test_koi_monthly_fish_postgres.py`，用 `koi_fixtures` 的 `koi_company`、`koi_unit`、`koi_clients`）

```python
def test_read_as_task_actor_without_fish_permissions(database, koi_company, koi_clients, koi_unit):
    # 用 admin 客户端经接口建 2 条鱼、其中 1 条改成已出售、传 1 张带体长的照片
    # 再用例行任务的系统账号（照 tests/farm/test_runtime_tasks_postgres.py 取 actor）开事务调用 read(tx, start, end)
    # 断言：len(rows["fish"]) == 2；events 里有 1 条 STATUS；photos 1 条；不抛 403
    out = build(rows, start, end, opening=None)
    assert out["stock"]["created"] == 2 and out["stock"]["sold"] == 1 and out["stock"]["closing"] == 1
```

- [ ] **Step 6: 实现 `read(tx, start, end)`**，跑两份测试确认通过

Run: `uv run pytest tests/farm/test_koi_monthly_fish.py tests/farm/test_koi_monthly_fish_postgres.py -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_fish.py tests/farm/test_koi_monthly_fish.py tests/farm/test_koi_monthly_fish_postgres.py
git commit -m "feat(koi): 月度报告鱼群部分（按录入时间记账）"
```

---

### Task 3: 水质部分（按日统计、四档天数、手工读数、预警、病害风险）

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_water.py`
- Test: `tests/farm/test_koi_monthly_water.py`

**Interfaces:**
- Consumes（现有，只调用不改）：`koi_board._probe_readings(tx, unit_ids, now)`、`koi_board._latest`、`koi_board._valid_channel`、`koi_board._telemetry_rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets)`（出错返回 `None`）、`koi_board.parse_rows(item, rows)`、`koi_board.to_ms`、`koi_indicators.INDICATORS` / `rate`、`koi_manual.points(tx, unit_id, indicator, time_from, time_to)`、`koi_disease_risk.evaluate(items, rules, names, version, now)`、`huahai_iot_admin.koi_disease_guide.catalog()` / `entry_names()`、`alert_settings._metric_lookup()`。
- Produces:
  - `class WaterReadFailed(Exception)`
  - `SAMPLES_PER_DAY = 48`、`CHUNK_DAYS = 10`（一次查询 480 段，库函数上限 500）
  - `daily_means(points: list[tuple[datetime, float]], days: list[date]) -> list[float | None]` — 纯函数，按北京时间日期分组取平均。
  - `indicator_stats(key: str, daily: list[float | None]) -> dict | None` — 纯函数；全空返回 `None`；否则 `{"mean","min","max","data_days","band_days"}`，`band_days` 按 `rate(key, 日平均)` 计数，`rate` 返回 `None` 的指标（电导率、TDS）`band_days` 为 `None`。
  - `risk_days(daily_by_key: dict[str, list[float | None]], days, rules, names, version) -> list[dict]` — 纯函数；每天用当天日平均拼出 `evaluate` 要的 items（`state='OK'`、`level=rate(...)`、`source='DEVICE'`、`value`、`value_text`、`name`、`unit`、`key`），统计每个 `watch` 条目出现的天数，返回 `[{"name", "days"}]`（天数多的在前）。
  - `read(tx, start: datetime, end: datetime, now: datetime) -> dict` — 返回 `{"ponds": [...], "alerts": {...}, "risks": [...], "completeness": float | None}`（约定 B）。任何一路探头序列读出错（`_telemetry_rows` 返回 `None`）抛 `WaterReadFailed`；病害资料读不到也抛 `WaterReadFailed`。

**口径：**
- 池 = 本公司 `status='ACTIVE'`、`unit_type='POND'` 的生产单元，按名称排序。
- 探头指标：`INDICATORS` 里 `kind == 'PROBE'` 且这口池有探头读数的；序列取“现在最新那一路探头”（同看板）；按 10 天一段分块查，每天 48 段。
- 手工：`kh`、`gh`、`chlorine` 一律手工；`tan`、`nitrite`、`nitrate` 这口池没有探头读数时用手工。手工指标的 `readings` 列出每次（日期、数值、档位），`mean/min/max` 按各次读数算，`data_days` = 有读数的天数，`band_days` 按每次读数所在天的最差档计。同一指标探头和手工都有时只出探头那一条，手工读数挂在同一条的 `"manual_readings"` 里。
- 预警：`farm.alerts` 里 `kind='WATER'`、`opened_at` 在本月、单元是上述池的；按（池，指标）分组计数；`worst` 取 `severity='CRITICAL'` 优先、再取 `opened_at` 最早的一条，`value` 用 `peak_value`。
- `completeness`：每口池“任一探头指标有日平均的天数 ÷ 当月天数”，各池取平均；没有任何池有探头时为 `None`。

- [ ] **Step 1: 写失败的测试**

```python
def test_daily_means_group_by_beijing_day():
    days = [date(2026, 11, 1), date(2026, 11, 2)]
    pts = [(dt("2026-10-31T23:30:00+00:00"), 10.0),   # 北京时间 11-01 07:30
           (dt("2026-11-01T02:00:00+00:00"), 20.0),   # 北京时间 11-01 10:00
           (dt("2026-11-01T17:00:00+00:00"), 30.0)]   # 北京时间 11-02 01:00
    assert daily_means(pts, days) == [15.0, 30.0]

def test_indicator_stats_counts_band_days_and_skips_empty():
    assert indicator_stats("temp", [None, None]) is None
    s = indicator_stats("ec", [300.0, None, 320.0])
    assert s["data_days"] == 2 and s["band_days"] is None and s["mean"] == 310.0

def test_read_raises_when_series_query_fails(monkeypatch):
    # 假 tx：一口池、水温有探头读数；把 koi_board._telemetry_rows 换成返回 None
    with pytest.raises(WaterReadFailed):
        read(tx, start, end, now)

def test_risk_days_counts_watch_days():
    # 规则：某病 temp 在 [15,25]、stressors=["tan"]；3 天里 2 天氨氮日平均落在“注意”
    assert risk_days(daily, days, rules, {"e1": "示例病"}, "v1") == [{"name": "示例病", "days": 2}]
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_water.py -q`，Expected: FAIL

- [ ] **Step 3: 实现四个纯函数和 `read`**

- [ ] **Step 4: 跑测试确认通过** — 同上命令，Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_water.py tests/farm/test_koi_monthly_water.py
git commit -m "feat(koi): 月度报告水质部分（读出错算失败）"
```

---

### Task 4: 拼快照（概况、结论句、无数据判断）

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_facts.py`
- Test: `tests/farm/test_koi_monthly_facts.py`

**Interfaces:**
- Consumes: Task 2 `build(...)` 的返回、Task 3 `read(...)` 的返回。
- Produces:
  - `month_bounds(month: date) -> tuple[datetime, datetime, list[date]]` — 北京时间 `[1 日 00:00, 次月 1 日 00:00)` 和当月每一天。
  - `assemble(month: date, fish: dict, water: dict) -> dict` — 约定 B 的整个 payload（含 `overview`、`ranges_version`）。
  - `is_empty(payload: dict) -> bool` — 设计稿 §6.5：所有池都没有任何指标数据，且 `stock.changes`、`stock.moves` 为空、`media.photos == 0`、`media.videos == 0`、`scores.scored == 0`、`media.shows` 为空。

**结论句规则（`overview.lines`，按顺序，有才写，最多 5 句；句式照抄）：**
1. 水质：有“注意/危险”天数时 `本月 {池数} 口池中，{池名} 的{指标名}有 {n} 天进入“注意”或“危险”。`（取天数最多的一条）；否则有水质数据时 `本月各池水质日均值都在“优秀”或“正常”。`
2. 预警：`本月共 {n} 次预警，最多的是{池名}的{指标名}（{m} 次）。`；0 次时 `本月没有预警。`
3. 鱼群：`月底在养 {closing} 条，本月新建档 {a} 条、卖出 {b} 条、淘汰 {c} 条、死亡 {d} 条。`
4. 生长：`本月 {n} 条鱼有可比体长，平均长了 {mean} 厘米。`（`comparable == 0` 不写）
5. 品相：`本月 {n} 条鱼有评分，其中 {k} 条在“前 10% 档”。`（`scored == 0` 不写）

- [ ] **Step 1: 写失败的测试**

```python
def test_assemble_overview_and_lines():
    p = assemble(date(2026, 11, 1), FISH, WATER)   # FISH/WATER 是约定 B 里示例数字的最小版本
    assert p["month"] == "2026-11" and len(p["days"]) == 30
    assert p["overview"]["keeping"] == FISH["stock"]["closing"] and p["overview"]["alerts"] == 4
    assert p["overview"]["lines"][2] == "月底在养 42 条，本月新建档 5 条、卖出 2 条、淘汰 1 条、死亡 1 条。"
    assert not any("药" in line for line in p["overview"]["lines"])

def test_is_empty_only_when_nothing_at_all():
    assert is_empty(assemble(date(2026, 11, 1), EMPTY_FISH, EMPTY_WATER)) is True
    assert is_empty(assemble(date(2026, 11, 1), EMPTY_FISH, WATER)) is False       # 有水质
    assert is_empty(assemble(date(2026, 11, 1), ONE_MOVE_FISH, EMPTY_WATER)) is False  # 只有一次换池

def test_month_bounds_december():
    start, end, days = month_bounds(date(2026, 12, 1))
    assert start.isoformat() == "2026-12-01T00:00:00+08:00" and end.isoformat() == "2027-01-01T00:00:00+08:00" and len(days) == 31
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_facts.py -q`，Expected: FAIL
- [ ] **Step 3: 实现三个函数**
- [ ] **Step 4: 跑测试确认通过** — Expected: PASS
- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_facts.py tests/farm/test_koi_monthly_facts.py
git commit -m "feat(koi): 月度报告快照、概况和结论句"
```

---

### Task 5: 排 PDF

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_pdf.py`
- Test: `tests/farm/test_koi_monthly_pdf.py`

**Interfaces:**
- Consumes: 约定 B 的 payload；从 `ai_report_pdf` 导入 `FONT, MARGIN, WIDTH, INK, MUTED, PANEL, _style, _p, _table, _tiles, _Story, _canvas_with_total`，从 `ai_report_charts` 导入 `line_charts`。**不改这两个文件**；哪个函数不合用就在本模块另写。
- Produces:
  - `TEMPLATE_VERSION = "koi-monthly-template-v1"`、`TITLE = "锦鲤月度养殖报告"`
  - `render(payload: dict, path: Path, *, company_name: str, generated_at: datetime) -> None` — 写到 `path`，出错时删掉半成品。

**版面（设计稿 §7，章节按顺序；没内容的章节保留标题并写“本月没有记录”）：**
- 页眉：`{公司名}　锦鲤月度养殖报告　{YYYY 年 M 月}`；页脚：`生成时间 {YYYY-MM-DD HH:MM}　第 N 页 / 共 M 页`。
- 一、本月概况：数字块（鱼池数、在养鱼数、新建档、卖出、淘汰、死亡、预警次数、水质数据完整度 `87%`，`None` 写“无探头”），下面列 `overview.lines`。
- 二、水质：每口池一小节。指标表列：指标、来源（探头/手工）、月平均、最低、最高、有数据天数、优秀/正常/注意/危险天数（`band_days` 为 `None` 写“不评级”）。探头指标里属于 `core` 组的（水温、溶解氧、pH、氨氮、亚硝酸盐）各画一张每日曲线（`line_charts`，没有数据的不画）。手工读数另列“日期、指标、数值、档位”表。
- 三、预警和病害风险：预警表（池、指标、次数、最严重一次的时间和读数）；病害风险表（池、名称、出现天数），表下写 `koi_disease_risk.NOTE`。
- 四、鱼群变化：加减式一行（`月初在养 40 + 新建档 5 − 卖出 2 − 淘汰 1 − 死亡 1 + 改回在养 1 − 删档 0 = 月底在养 42`）；变动明细表（类型、编号、品种、池、录入日期、实际日期；`backfilled` 的在实际日期后加“（补录）”）；换池表。
- 五、生长：按品种表；“长得最快”“长得最慢”两张表。表前写 `本月 N 条鱼有可比体长`。
- 六、品相：评分档表（`评分档：前 10% 档` 等四行和条数）；“进步最多”“退步最多”两张表。
- 七、照片和参赛：三个数字；参赛表。
- 八、数据说明：设计稿 §7.8 的各条，加“评分档是评分模型按参照鱼划的分数线，不是本公司内部排名”“非离子氨、水温日变化、pH 日波动本期不列入月报”“水质曲线取当前在用的那一路探头”“指标分档标准版本 {ranges_version}”。
- 附表：全部鱼明细（编号、品种、性别、出生年、池、状态、体长、本月增长、评分、评分档、本月照片数），状态和性别写中文。

- [ ] **Step 1: 写失败的测试**（照 `tests/farm/test_ai_report_pdf.py` 用 `pypdf` 取文字，去掉空白后比对）

```python
def test_render_contains_sections_and_backfill_mark(tmp_path):
    render(SAMPLE, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=dt("2026-12-01T06:10:00+08:00"))
    text = pdf_text(tmp_path / "r.pdf")
    for needle in ("锦鲤月度养殖报告", "2026年11月", "示例锦鲤场", "一、本月概况", "四、鱼群变化",
                   "月初在养40+新建档5−卖出2−淘汰1−死亡1+改回在养1−删档0=月底在养42",
                   "2026-11-28（补录）", "评分档：前10%档", "附表", "不是诊断"):
        assert needle in text
    assert "全公司前10%" not in text

def test_render_empty_sections_say_no_record(tmp_path):
    render(SAMPLE_NO_FISH, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=dt("2026-12-01T06:10:00+08:00"))
    assert "本月没有记录" in pdf_text(tmp_path / "r.pdf")

def test_render_failure_leaves_no_file(tmp_path):
    with pytest.raises(KeyError):
        render({}, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=dt("2026-12-01T06:10:00+08:00"))
    assert not (tmp_path / "r.pdf").exists()
```

`SAMPLE` 取约定 B 的示例并补齐 30 天。

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_pdf.py -q`，Expected: FAIL
- [ ] **Step 3: 实现 `render`**
- [ ] **Step 4: 跑测试确认通过，并用 Read 工具打开生成的 PDF 目测一遍**（表格不溢出页边、曲线有图、页码正确）；顺带跑 `uv run pytest tests/farm/test_ai_report_pdf.py -q` 确认保险报告排版测试照常通过
- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_pdf.py tests/farm/test_koi_monthly_pdf.py
git commit -m "feat(koi): 月度报告 PDF 排版"
```

---

### Task 6: 生成任务（排期、租约、登记、失败重试）并挂进例行任务

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_worker.py`
- Create: `scripts/koi_monthly_report_reset.py`
- Modify: `src/huahai_iot_farm/runtime_tasks.py`（`koi_routine_once`，约 257–281 行）
- Test: `tests/farm/test_koi_monthly_worker_postgres.py`

**Interfaces:**
- Consumes: Task 1 的表；`koi_monthly_fish.read/build/LedgerMismatch`；`koi_monthly_water.read/WaterReadFailed`；`koi_monthly_facts.month_bounds/assemble/is_empty`；`koi_monthly_pdf.render`；`service.run(actor, company_id, callback)`；`service.private_storage_root`。
- Produces:
  - `MAX_ATTEMPTS = 5`、`RETRY_SECONDS = (1800, 3600, 7200, 14400)`、`LEASE_MINUTES = 15`、`GENERATE_HOUR = 6`、`PURPOSE = "KOI_MONTHLY_REPORT"`
  - `due_month(now: datetime) -> date | None` — 纯函数：北京时间当月 1 日 06:00 以前返回 `None`，否则返回上个月 1 日。
  - `run_once(service, actor, company_id, *, now: datetime) -> str` — 返回 `"none"`（没到点 / 已有结果 / 没到重试时间 / 别人在做）、`"ready"`、`"empty"`、`"failed"`。从不向外抛异常（内部全部接住并记日志）。
  - `koi_routine_once` 返回值多一项 `"monthly": <上面的字符串>`。

**步骤口径：**
1. `due_month(now)` 为 `None` → `"none"`。
2. 领任务（一个事务）：`INSERT … (organization_id, month) ON CONFLICT DO NOTHING`；然后 `UPDATE … SET state='RUNNING', lease_token=新 uuid, lease_until=now()+15 分钟 WHERE organization_id=… AND month=… AND (state='QUEUED' AND next_attempt_at<=clock_timestamp() OR state='RUNNING' AND lease_until<=clock_timestamp()) RETURNING report_id, attempts`。没更新到行 → `"none"`。
3. 取数（一个只读用途的事务）：`month_bounds` → 上月报告行（`month = 本月 − 1 月` 且 `state IN ('READY','EMPTY')`）的 `closing_keeping` 作 `opening`，没有就 `None` → `fish.read` + `fish.build` → `water.read` → `assemble`。公司名从 `iot.organizations.name` 读。
4. `is_empty(payload)` → 更新为 `EMPTY`（带 `closing_keeping`、`generated_at`，清租约）→ `"empty"`。
5. 否则：`asset_id = uuid4()`，`render` 写到 `private_storage_root / str(asset_id)`，`chmod 0o600`，算 sha256。
6. 登记（一个事务）：插 `media_assets`（照 `ai_report_worker._finish`：`upload_state='VERIFIED'`、`content_type='application/pdf'`、`upload_purpose=PURPOSE`、`object_key=str(asset_id)`）；`UPDATE … SET state='READY', asset_id, pdf_sha256, payload, closing_keeping, generated_at, lease_token=NULL, lease_until=NULL, error=NULL WHERE report_id=… AND lease_token=<自己的>`；没更新到行（租约被别人接走）就抛错让事务回滚，并删掉刚写的文件 → `"none"`。
7. 第 3–6 步任何异常（含 `WaterReadFailed`、`LedgerMismatch`）：删掉刚写的文件；另开事务 `UPDATE … WHERE report_id=… AND lease_token=<自己的>`：`attempts+1`；`attempts+1 < 5` 时 `state='QUEUED'`、`next_attempt_at = now() + RETRY_SECONDS[attempts]`、`error` 用约定 D 第一句；否则 `state='FAILED'`、`error` 用第二句；清租约 → `"failed"`。日志只记报告编号和异常类型，不记异常原文。
- `koi_routine_once`：在清视频之后调用 `koi_monthly_worker.run_once(service, actor, company_id, now=at)`；`run_once` 本身不抛，但外面仍包一层 `try/except Exception` 记日志，保证前三步的返回值不受影响。
- `scripts/koi_monthly_report_reset.py --dsn-file <属主 DSN 文件> --organization <uuid> --month YYYY-MM`：把该行改回 `state='QUEUED', attempts=0, next_attempt_at=now(), error=NULL`，清 `asset_id/pdf_sha256/payload/closing_keeping/generated_at/租约`，并把原 `asset_id` 的 `media_assets.upload_state` 改成 `'FAILED'`（旧文件不再可下载）；没有这一行就报错退出。DSN 只从文件读，不接受命令行明文。

- [ ] **Step 1: 写失败的测试**（用 `koi_fixtures`；`service` 的存储目录指到 `tmp_path`；系统账号照 `tests/farm/test_runtime_tasks_postgres.py` 的取法）

```python
def test_due_month():
    assert due_month(dt("2026-12-01T05:59:00+08:00")) is None
    assert due_month(dt("2026-12-01T06:00:00+08:00")) == date(2026, 11, 1)
    assert due_month(dt("2026-12-20T12:00:00+08:00")) == date(2026, 11, 1)

def test_generates_once_and_registers_file(...):
    # 公司有 1 口池、1 条 11 月建档的鱼
    assert run_once(service, actor, org, now=dt("2026-12-01T06:05:00+08:00")) == "ready"
    row = report_row(org, "2026-11-01")
    assert row["state"] == "READY" and row["closing_keeping"] == 1 and row["lease_token"] is None
    assert (tmp_path / str(row["asset_id"])).stat().st_size > 1000
    assert media_row(row["asset_id"])["upload_purpose"] == "KOI_MONTHLY_REPORT"
    assert run_once(service, actor, org, now=dt("2026-12-01T06:15:00+08:00")) == "none"   # 不重出
    assert count_media(org, "KOI_MONTHLY_REPORT") == 1

def test_read_failure_is_failed_not_empty_and_retries_later(monkeypatch, ...):
    monkeypatch.setattr(koi_monthly_water, "read", raise_(koi_monthly_water.WaterReadFailed("temp")))
    assert run_once(service, actor, org, now=NOW) == "failed"
    row = report_row(org, "2026-11-01")
    assert row["state"] == "QUEUED" and row["attempts"] == 1 and row["error"] == "月度报告生成暂未完成，将自动重试"
    assert row["next_attempt_at"] - db_now() > timedelta(minutes=29)
    assert run_once(service, actor, org, now=NOW) == "none"          # 没到重试时间
    assert list(tmp_path.iterdir()) == []                             # 没留半成品

def test_fifth_failure_stops(...):
    # 先把行设成 attempts=4、state='QUEUED'、next_attempt_at 已过；再失败一次
    assert report_row(org, "2026-11-01")["state"] == "FAILED"

def test_empty_month(...):
    # 公司只有 1 口池、没有鱼、没有读数
    assert run_once(service, actor, org, now=NOW) == "empty" and report_row(...)["asset_id"] is None

def test_routine_survives_monthly_error(monkeypatch, ...):
    monkeypatch.setattr(koi_monthly_worker, "run_once", raise_(RuntimeError("boom")))
    out = runtime_tasks.koi_routine_once(service, actor, org, now=NOW)
    assert "seeded" in out and "summaries" in out and "purged" in out
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_worker_postgres.py -q`，Expected: FAIL
- [ ] **Step 3: 实现 `koi_monthly_worker.py`，改 `koi_routine_once`，写重置脚本**
- [ ] **Step 4: 跑测试确认通过；再跑 `uv run pytest tests/farm/test_runtime_tasks.py tests/farm/test_koi_summary.py -q` 确认例行任务原有测试照常通过**（`test_runtime_tasks.py` 里对 `koi_routine_once` 返回值的断言若是整字典相等，按新增的 `monthly` 键更新）
- [ ] **Step 5: 手动试一次重置脚本**：对测试库里刚生成的那行执行，确认行回到 `QUEUED`、旧文件登记变 `FAILED`
- [ ] **Step 6: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_worker.py src/huahai_iot_farm/runtime_tasks.py scripts/koi_monthly_report_reset.py tests/farm/test_koi_monthly_worker_postgres.py tests/farm/test_runtime_tasks.py
git commit -m "feat(koi): 月度报告生成任务挂进锦鲤例行任务"
```

---

### Task 7: 列表接口和文件权限

**Files:**
- Create: `src/huahai_iot_farm/koi_monthly_api.py`
- Modify: `src/huahai_iot_farm/media.py`（`_asset_access`，在 `AI_REPORT_COMPANY` 分支后面加一支）
- Modify: `src/huahai_iot_farm/api.py`（在锦鲤路由那一段注册，照 `ai_report_company_api.install` 的调用方式）
- Test: `tests/farm/test_koi_monthly_api_postgres.py`

**Interfaces:**
- Consumes: Task 1 的表；`koi_manual.require_koi(tx)`；`tx.is_company_permission_owner()`、`tx.membership()`、`tx.permissions()`；`repository.fail`。
- Produces:
  - `can_view(tx) -> bool`、`can_download(tx) -> bool`（Global Constraints 的口径）
  - `list_reports(tx) -> dict`（约定 C）
  - `authorize_asset(tx, asset: dict, *, purpose: str) -> dict` — `purpose` 只认 `VIEW`/`DOWNLOAD`；`upload_purpose != 'KOI_MONTHLY_REPORT'` → 404；不是锦鲤公司或 `not can_view` → 404；`DOWNLOAD` 且 `not can_download` → 403；`asset_id` 不是某行 `state='READY'` 报告当前的 `asset_id` → 404。
  - `install(router, run, service)` — 注册 `GET /organizations/{organization_id}/koi/monthly-reports`。
- `media._asset_access`：`if row.get("upload_purpose") == "KOI_MONTHLY_REPORT": return koi_monthly_api.authorize_asset(tx, row, purpose=purpose)`（函数内延迟导入），排在“记录引用 / 上传者本人”等通用分支之前。

- [ ] **Step 1: 写失败的测试**（`koi_clients`：`admin` 场长·全公司、`reviewer` 养殖员·全公司、`farmer` 养殖员·单基地、`viewer` 只看·全公司；另建一个场长但范围只有一个基地的成员 `manager_scoped`，建法照 `koi_fixtures` 里现有成员；用属主账号直接插一行 `READY` 报告和对应的 `media_assets`、在存储目录放一个小 PDF）

```python
URL = "/organizations/{org}/koi/monthly-reports"

def test_company_wide_manager_can_list(...):
    body = admin.get(URL).json()
    assert body["items"] == [{"month": "2026-11", "state": "READY", "asset_id": ASSET, "generated_at": ANY}]
    assert isinstance(body["can_download"], bool)

def test_others_get_404(...):
    for client in (farmer, reviewer, viewer, manager_scoped):
        assert client.get(URL).status_code == 404
    # 保险查看替身、只看大屏的账号：照 tests/farm/test_ai_report_company_postgres.py 里的建法各取一个客户端 → 404
    # 把公司改回水产养殖（set_business_type("AQUACULTURE")）后 admin 也 404

def test_file_access_follows_same_rule(...):
    can = admin.get(URL).json()["can_download"]
    assert admin.post(f"/organizations/{org}/media/{ASSET}/access-url", json={"purpose": "VIEW"}).status_code == 200
    assert admin.post(f"…/media/{ASSET}/access-url", json={"purpose": "DOWNLOAD"}).status_code == (200 if can else 403)
    assert farmer.post(f"…/media/{ASSET}/access-url", json={"purpose": "VIEW"}).status_code == 404
    assert manager_scoped.post(f"…/media/{ASSET}/access-url", json={"purpose": "VIEW"}).status_code == 404
    # 把报告行的 asset_id 换成另一个文件后，旧 ASSET → 404（只认报告当前的文件）

def test_queued_and_running_report_as_pending(...):
    # 再插一行 2026-10 state='RUNNING'（带租约）→ items 里该月 state == "PENDING"、asset_id is None
```

（`access-url` 的请求体字段名以 `api.py` 现有路由为准，写测试前先看一眼。）

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest tests/farm/test_koi_monthly_api_postgres.py -q`，Expected: FAIL
- [ ] **Step 3: 实现模块、接 `media.py`、注册路由**
- [ ] **Step 4: 跑测试确认通过；再跑 `uv run pytest tests/farm/test_ai_report_company_postgres.py -q` 确认公司版 AI 报告的文件权限没被影响**
- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/koi_monthly_api.py src/huahai_iot_farm/media.py src/huahai_iot_farm/api.py tests/farm/test_koi_monthly_api_postgres.py
git commit -m "feat(koi): 月度报告列表接口和文件权限"
```

---

### Task 8: 小程序「月度报告」

**工作区：** `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-monthly-20261208`（从小程序仓库任一现有工作区执行 `git fetch origin && git worktree add -b claude/mini-koi-monthly-report-20261208 <该目录> origin/main`）。

**Files:**
- Create: `miniprogram/services/koi-monthly.js`
- Create: `miniprogram/koi/monthly/index.js`、`index.json`、`index.wxml`、`index.wxss`
- Modify: `miniprogram/app.json`（`koi` 分包 `pages` 末尾加 `"monthly/index"`）
- Modify: `miniprogram/components/koi-home/index.js`、`index.wxml`、`index.wxss`
- Test: `tests/koi-monthly.test.cjs`

**Interfaces:**
- Consumes: 约定 C 的接口；`f.api`、`f.files.download(assetId, {purpose, scope, active})`、`f.session.snapshot()`、`f.displayError`（都在 `services/farm.js`，照 `pages/reports/index.js` 的 `readAiPdf` 用法）。
- Produces（`services/koi-monthly.js`，纯函数，便于测试）：
  - `view(raw) -> { canDownload, items: [{ month, title, state, stateText, assetId, openable }] }` — `title` 如 `2026 年 11 月`；`stateText`：`READY`→`已生成`、`PENDING`→`生成中`、`EMPTY`→`本月没有数据，未生成报告`、`FAILED`→`生成失败`；`openable` 只有 `READY` 且有 `asset_id`。
  - `fetch(api, organizationId)` — `GET /organizations/{id}/koi/monthly-reports`。

**页面行为：**
- 锦鲤首页：今日摘要下面加一行入口「月度报告 ›」（样式照现有 `koi-risk-entry`）。首页读完鱼池后悄悄调一次 `fetch`：返回 200 才显示入口，404 或出错都不显示、也不报错；同一账号同一公司（`scopeKey` 不变）只问一次，换账号或换公司重新问。结果放在组件数据 `canMonthly`（布尔）。点了 `wx.navigateTo({ url: '/koi/monthly/index' })`。
- 月度报告页：进页读列表；读取中、出错（带重试）、空（“还没有月度报告，每月 1 号会自动生成上个月的”）三态；接口 404 时显示“没有查看权限”。每行显示 `title` 和 `stateText`；`openable` 的行点了用 `wx.openDocument` 打开（`showMenu` = `canDownload`，下载用途在 `canDownload` 时用 `DOWNLOAD`，否则 `VIEW`）；打开过程中该行显示“正在打开…”，不可重复点。账号或公司切换后旧请求结果丢弃（照 `koi-home` 的 `scopeKey` 做法）。

- [ ] **Step 1: 写失败的测试**（`node:test`，页面加载方式照 `tests/koi-fish-score-page.test.cjs` 用 `production-page-harness`）

```js
test('首页入口：列表接口 200 才显示，404 不显示也不报错', async () => {
  // 加载 koi-home 组件（照 tests/koi-fish-list.test.cjs 的加载方式），假 api 对 /koi/monthly-reports 返回 { can_download: true, items: [] }
  // → data.canMonthly === true；改成抛 { status: 404 } 重新加载 → data.canMonthly === false 且 data.error === ''
})

test('列表显示文字和能不能点', () => {
  const v = km.view({ can_download: false, items: [
    { month: '2026-11', state: 'READY', asset_id: 'a1', generated_at: 'x' },
    { month: '2026-10', state: 'EMPTY', asset_id: null, generated_at: 'x' },
    { month: '2026-09', state: 'PENDING', asset_id: null, generated_at: null }] })
  assert.deepEqual(v.items.map(i => [i.title, i.stateText, i.openable]), [
    ['2026 年 11 月', '已生成', true], ['2026 年 10 月', '本月没有数据，未生成报告', false], ['2026 年 9 月', '生成中', false]])
  assert.equal(v.canDownload, false)
})

test('页面：点已生成的一行用 VIEW 打开，不能下载时不显示分享菜单；404 显示没有查看权限', async () => {
  // 假 api 返回上面的列表；点第一行 → files.download 被调用 ('a1', { purpose: 'VIEW', … })，wx.openDocument 的 showMenu === false
  // 假 api 抛 { status: 404 } → data.error === '没有查看权限'，data.items 为空
})
```

- [ ] **Step 2: 跑测试确认失败** — Run: `node --test tests/koi-monthly.test.cjs`，Expected: FAIL
- [ ] **Step 3: 实现服务、页面、入口、`app.json`**
- [ ] **Step 4: 跑测试确认通过；再跑 `node --test tests/koi-fish-list.test.cjs tests/koi-disease-pages.test.cjs` 确认锦鲤首页相关原有测试照常通过**
- [ ] **Step 5: 提交**

```bash
git add miniprogram/services/koi-monthly.js miniprogram/koi/monthly miniprogram/app.json miniprogram/components/koi-home tests/koi-monthly.test.cjs
git commit -m "feat(koi): 小程序锦鲤月度报告入口和列表页"
```

---

### Task 9: 本机整体验收

**Files:**
- Create: `docs/plans/KOI_MONTHLY_REPORT_ACCEPTANCE_20261208.md`
- Modify: `docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md`（状态改“已实现，未发布”）

- [ ] **Step 1: 在本机测试库造一个月的真实样子的数据并跑一遍真流程**：示例锦鲤场 2 口池；其中 1 口有一个月的水温、pH、氨氮设备读数（照 `tests/farm/test_koi_detail_postgres.py` 造读数的方法），另 1 口只有手工 KH、GH；6 条鱼（含 1 条卖出、1 条 12 月补录的 11 月死亡、1 条换池、3 条两个月都有体长、2 条有评分）。先以 `now=2026-12-01 06:05` 跑 `koi_routine_once` 出 11 月报告，再以 `now=2027-01-01 06:05` 出 12 月报告。
- [ ] **Step 2: 用 Read 工具打开两份 PDF 逐节看**：11 月死鱼不在 11 月报告、在 12 月报告并标“（补录）”；12 月月初数 = 11 月月底数；曲线、四档天数、附表都对；没有药名。把 PDF 存到 `.local/koi-monthly-acceptance/`（不进 git），需要时发给用户看。
- [ ] **Step 3: 用 admin 客户端调列表接口和 `access-url`，确认能拿到文件；用 farmer 客户端确认 404。**
- [ ] **Step 4: 证明保险报告没受影响**

Run: `uv run pytest tests/farm/test_ai_report_worker.py tests/farm/test_ai_report_pdf.py tests/farm/test_ai_report_end_to_end_postgres.py tests/farm/test_ai_report_company_postgres.py tests/farm/test_insurer_ai_reports_postgres.py -q`
Expected: 全部 PASS；`git diff origin/main --stat -- src/huahai_iot_farm/ai_report_*.py src/huahai_iot_farm/insurer_ai_reports.py` 没有输出。

- [ ] **Step 5: 跑一次平台全量和小程序全量**

Run: `uv run pytest tests/farm -q`（对照基线 56 failed / 18 errors，不能多）；小程序 `node --test tests/`。

- [ ] **Step 6: 迁移可回退**：在一个临时库（或当前测试库先备份）执行回退脚本再重新套 102，都不报错。
- [ ] **Step 7: 写验收记录**（做了什么、每条 Review Focus 对应的用例和结果、已知不足、上线要做的事：执行迁移 102、发平台、传小程序，都待用户同意），提交。

```bash
git add docs/plans/KOI_MONTHLY_REPORT_ACCEPTANCE_20261208.md docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md
git commit -m "docs(koi): 月度报告本机验收记录"
```
