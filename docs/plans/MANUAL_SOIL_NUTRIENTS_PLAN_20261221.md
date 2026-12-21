# 直接填写土壤化验值（氮磷钾）开发计划

**目标：** 没有化验单原件时，也能在后台和小程序直接填地块的碱解氮、有效磷、速效钾；公司大屏、小程序、保险公司页面、AI 报告一起生效。

**设计稿：** `docs/plans/MANUAL_SOIL_NUTRIENTS_DESIGN_20261221.md`（用户 2026-12-21 批准）。档位 **L2**。

**做法：** 新建两张表和一个后端模块 `soil_nutrient_entries.py`；只改 `soil_nutrient_reads.latest()` 一处取数；后台在基地页地块行加抽屉；小程序在 `planting` 分包加一页。

## 通用约束

- 公开仓库：测试数据和截图只用“示例”名称，不写真实公司、基地、人名、手机号。
- 界面不写“手动填写”之类的来源标记（用户决定）；少放说明文字。
- 只测主流程和权限安全（`CLAUDE.md`）；不许用 skip 顶替数据库测试。
- 不碰化验单那套代码（`lab_documents.py`、`quality_report*`）。不碰探头参考值。
- 本机测试库：容器 `huahai-soil-entry-pg16`（127.0.0.1:55831），DSN 在平台主工作区的 `.local/farm-dev/`；干净模板库 `soil_entry_base`（到迁移 150）。
- 只在本地提交，不推送。

## 接口约定（前后端都按这个写）

根路径 `/organizations/{org}/units/{unit}/soil-nutrient-entries`：

**一条记录（Entry）**

```json
{
  "entry_id": "uuid", "unit_id": "uuid", "version": 2, "status": "ACTIVE",
  "sampled_on": "2026-12-18",
  "n_value": "96", "p_value": "18.5", "k_value": null,
  "institution": "示例检测中心",
  "created_at": "…", "created_by_name": "示例管理员",
  "updated_at": "…", "updated_by_name": "示例管理员",
  "history": [
    {"version": 2, "at": "…", "actor_name": "示例管理员",
     "before": {"sampled_on": "2026-12-18", "n_value": "90", "p_value": "18.5", "k_value": null, "institution": null, "status": "ACTIVE"},
     "after":  {"sampled_on": "2026-12-18", "n_value": "96", "p_value": "18.5", "k_value": null, "institution": "示例检测中心", "status": "ACTIVE"}}
  ]
}
```

- 数值一律是去掉尾零的字符串或 `null`。`history` 新的在前，第 1 版的 `before` 为 `null`。
- `GET` → `{"items": [Entry…], "can_edit": bool}`，按 `sampled_on` 倒序、`created_at` 倒序，含停用的，最多 100 条。
- `POST` 请求体：`client_command_id, sampled_on, n_value, p_value, k_value, institution` → 201 不强求，沿用现有写接口的返回码；返回 Entry。
- `PATCH /{entry_id}` 请求体：`client_command_id, expected_version, sampled_on, n_value, p_value, k_value, institution, status`（整条给全）→ Entry。
- 错误：422 `VALIDATION_FAILED`（中文原因）、409 `VERSION_CONFLICT`、403 `SCOPE_FORBIDDEN`、404。

**校验（后端为准）：** 三项至少填一项；每项大于 0、不超过 10000、最多两位小数；采样日期不晚于北京今天、不早于 2000-01-01；机构去空白后最多 80 字，空白当没填；内容和现在完全一样时 422“内容没有变化”。

## 审查重点

1. 别的公司、管不到这块地、没有 `lab.edit`、只看大屏的账号、保险公司账号都写不进去；列表也不能跨公司读。
2. 同一次提交重发不多记一条；两个人同时改，后一个报 409。
3. 取数：日期新的优先；同一天化验单优先；没日期的化验单排最后；停用的不参加；报告按期末截止。
4. 保险公司没开“报告和检测资料”、收回授权后看不到直接填的数；修改记录不出现在保险公司接口里。
5. 直接填的没有原件编号：`_nutrients`（公司大屏）不能拿空编号去查化验单版本；三处页面都不出“查看化验单”。
6. 报告里不再说“来自上传的化验单”“化验单原件是依据”。

---

### 任务 1：迁移 152

- 新建 `sql/baseline/next/152_soil_nutrient_entries.sql`、`sql/baseline/next/rollback/152_soil_nutrient_entries_down.sql`，写法照 101（属主、强制行级隔离、触发器要求 FIELD、`REVOKE PUBLIC`）和 097 的地块档案。
- `farm.soil_nutrient_entries`：列见设计稿 5.1；约束：日期 ≥ 2000-01-01、三项至少一项、每项 `> 0 AND <= 10000`、机构 1–80 字、状态、版本 ≥ 1。外键 `(organization_id, unit_id)`。索引 `(organization_id, unit_id, sampled_on DESC, created_at DESC)`。
- `farm.soil_nutrient_entry_events`：主键 `(entry_id, version)`，`before_value` 只有第 1 版可空，`after_value` 必填，`actor`、`occurred_at`。
- 授权只给 `huahai_farm_runtime`：登记表 SELECT、INSERT 和可改列的 UPDATE；记录表 SELECT、INSERT。都没有 DELETE。
- 回退：表里有数据时拒绝。历史契约前后不变。
- 测试 `tests/farm/test_soil_entries_152_postgres.py`：只能挂地块、别家公司读不到、运行账号删不了也改不了记录表、有数据时回退被拒、可重复执行。

### 任务 2：后端登记接口

- 新建 `src/huahai_iot_farm/soil_nutrient_entries.py`（`listing`、`create`、`update`、`latest_entry`）。
- 权限：读用 `quality_reports.require_any({LAB_READ, LAB_EDIT})` + `unit_scope(read=True)`；写用 `tx.membership()`、`tx.require("lab.edit")`、`tx.resource("unit", …)`，单元须是在用的地块。先核权限和范围，再进 `tx.command`（重放旧回执也要过权限）。
- `api.py` 加三条路由；`permissions.py` 的 `units` 分支登记 `soil-nutrient-entries`：读返回 `None`（业务事务内判），写返回 `lab.edit`。
- `deploy/farm/nginx-farm-route-map.conf.example` 加 GET、POST、PATCH 三条，放在 `soil-nutrients` 后面。
- 测试 `tests/farm/test_soil_entries_postgres.py`：填、改、停用、恢复、重发、409、校验、各类没权限的人、跨公司。

### 任务 3：取数合并和报告文字

- `soil_nutrient_reads.latest()`：现有查询结果和 `latest_entry(tx, unit_id, as_of=…)` 比较，规则见“审查重点”3。直接填的返回 `document_id: None, asset_id: None`，其余键不变；项目名用“碱解氮、有效磷、速效钾”。
- `screen_fields._nutrients`：`document_id` 为空时不查版本，`version` 为 `None`。
- `ai_report_pdf.py:1109`、`ai_report_standards.py:165` 按设计稿 5.6 改，连同写死原句的测试和注释。
- 测试 `tests/farm/test_soil_entries_reads_postgres.py`：优先规则、停用后退回、保险公司能看到且没有原件和修改记录、授权没开或收回看不到、报告期末截止；公司大屏快照。

### 任务 4：后台抽屉（独立工作区，可与任务 1–3 同时做）

- 新建 `admin-web/src/places/SoilEntriesDrawer.tsx`；`places.api.ts` 加三个请求；`BasePage.tsx` 地块行加“化验值”（有 `lab.edit`、地块在用时显示）。
- 复用现有 `Drawer`、`FormRow`、`TextField`、`useCommand`（同一次提交重发用同一个编号）、`useUnsavedGuard`。
- 上面是表单，下面是列表：修改（带回表单）、停用、恢复、展开修改记录。409 时重读并提示。
- 测试 `SoilEntriesDrawer.test.tsx`：填一次、改一次、停用、没权限不显示入口。`npx tsc -b`。

### 任务 5：小程序填写页（独立仓库，可同时做）

- 新建 `miniprogram/planting/soil/index`；`app.json` 的 `planting` 分包登记；`soil-nutrients` 组件加 `canEdit` 属性和 `edit` 事件，卡片右上角“填写”；`pages/unit/index` 只在 `lab.edit` 时传 `canEdit`，保险公司页不传。
- 提交重试沿用同一个命令编号（照 `planting/shared.js` 的 `commandHolder`）；停用要二次确认；从填写页返回时地块详情重读。
- 没有化验数据、读取失败时，有权限的人也看得到“填写”。
- 测试：提交体和重试、没权限没有入口、保险公司页没有入口。

### 任务 6：部署说明、联调、终审

- `docs/DEPLOYMENT.md` 加第 33 章（迁移 152、nginx 两层、后端、网页、小程序；回退）。
- 本机起真后端、真库、后台页面走一遍主流程并截图；验收记录 `MANUAL_SOIL_NUTRIENTS_ACCEPTANCE_20261221.md`。
- 整支审查。

## 上线顺序

备份 → 临时库演练 → 迁移 152 → nginx 两层 → 后端 → 网页 → 小程序。**迁移必须先于后端**：新后端取数会读新表。每一步都要用户同意。
