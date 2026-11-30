# 资质与检测资料：分类 + 归属层级 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 资料分成“资质证照 / 检测报告 / 其他资料”，并能挂在公司、基地或塘上；资质与其他资料不再走样本和识别流程；三端（后端、后台网页含大屏、小程序）按分类和归属显示。

**Architecture:** `farm.lab_documents` 加 `category`、`scope_level`、`station_ids`、`valid_until` 四列（迁移 062）。可见范围统一由一个 SQL 片段生成（公司级 / 所在基地的基地级 / 本塘级），列表、详情、原件授权、大屏都用它。`LAB_REPORT` 走原有样本 + 识别任务；另两类只存原件和归属，不建样本、不建识别任务、不进质量报告。

**Tech Stack:** Python（psycopg、pydantic、pytest）、PostgreSQL（RLS）、React + Vite + vitest（admin-web）、微信小程序原生 JS（node:test）。

**Spec:** `docs/plans/LAB_DOCUMENT_CATEGORY_DESIGN_20261129.md`（D1–D6 已确认）

**工作目录：**
- 平台：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-doc-category-20261129`，分支 `claude/doc-category`
- 小程序：Task 8 开始时从 `claude/mini-release-20261128`（98d6e39）新建 worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-doc-category-20261129`，分支 `claude/mini-doc-category`

## Global Constraints

- 分类代码与显示名固定：`QUALIFICATION`=资质证照，`LAB_REPORT`=检测报告，`OTHER`=其他资料。
- 归属代码与标签固定：`COMPANY`=公司，`STATION`=基地，`UNIT`=本塘（列表标签用“本塘”）。
- 请求不带 `category` 时一律按 `LAB_REPORT` + `UNIT` 处理，行为与现在完全一致（已发布小程序必须继续能用）。
- 已有资料迁移后为 `LAB_REPORT` + `UNIT`，`unit_ids` 不变。
- `category ≠ LAB_REPORT`：`samples` 必须为空；不写 `lab_document_samples`；不建 `lab_extraction_jobs`；不写外发受理记录；不进质量报告；新版本不触发质量报告失效。
- 写权限：`COMPANY` 只有 `tx.is_company_permission_owner()`；`STATION` 每个基地都要 `tx.resource("station", id)` 通过；`UNIT` 用现有 `_write_units`。都还需要 `lab.edit`。
- 读权限：`COMPANY`——本公司任一基地/塘有共享读（`read_scope_sql` 能命中任一塘）即可看；`STATION`——对其中任一基地有共享读；`UNIT`——与现在一样。大屏账号受 `iam_stations` 限制，公司级资料只在它授权的基地塘口下出现。
- 基地级可见性按塘**当前**所属基地实时计算（以后新建的塘自动能看到）。
- 有效期 `valid_until`：只对 `QUALIFICATION` 可填，可空；过期判定按 Asia/Shanghai 当天日期 `> valid_until`，显示“已过期”。
- 新迁移只放 `sql/baseline/next/062_lab_document_category.sql`，回退 `sql/baseline/next/rollback/062_lab_document_category_down.sql`（BEGIN + SET LOCAL lock_timeout/statement_timeout，可重复执行）。
- 文案（逐字）：
  - 检测报告识别状态 `EGRESS_WAIT`：`需对照原件手工填写`（有候选时同样文案）。
  - VISUAL_PENDING_ISSUE：`这份文件含扫描页或图片，系统只能读出可复制的文字和表格，请对照原件核对、补填`
  - `EGRESS_WAIT` 的 error 原文在小程序/后台**不再显示**（与上一条重复）。
- 文件名猜分类关键词（先资质后检测，都不中为其他）：资质证照 `执照 许可 证书 资质 荣誉 合格证 养殖证 登记证`；检测报告 `检测 检验 报告 化验 水质 药残`。用户手选过分类后不再自动改。
- 默认标题：文件名去掉最后一个扩展名（`资质荣誉.pdf` → `资质荣誉`）；拍照无文件名时不填。
- 大屏分组顺序：资质证照 → 检测报告 → 其他资料；组内 公司 → 基地 → 本塘，同层按 `created_at` 新的在前。分组在前端对已加载的条目做，接口每页上限从 20 提到 50（设计稿 §3.3 原写“服务端分组排序”，改为前端分组：keyset 分页按时间不变，避免改游标；资料量小，影响可忽略）。

## Review Focus

1. **旧版小程序保存**：不带 `category`/`scope_level` 的 V2 请求必须照旧要求样本、照旧建识别任务 → Task 3 `test_legacy_request_without_category_keeps_lab_report_flow`。
2. **大屏账号与他司**：大屏账号只看到授权基地塘口下的公司级/基地级资料；他司资料任何层级都看不到 → Task 4 `test_screen_scope_limits_company_and_station_documents`、`test_other_company_never_sees_any_level`。
3. **只有某口塘权限的人传基地级/公司级**：应 403，但能看到本基地的基地级、本公司的公司级 → Task 3 `test_pond_only_actor_cannot_write_station_or_company`、Task 4 `test_pond_only_reader_sees_company_and_own_station`。
4. **检测报告改成资质**：原样本全部停用，质量报告事实不再包含该资料；反向改回需补样本 → Task 3 `test_switch_lab_report_to_qualification_deactivates_samples`、Task 4 `test_quality_facts_only_take_lab_report`。
5. **塘换基地 / 新建塘**：基地级资料随塘当前基地出现，新建塘立即可见 → Task 4 `test_station_documents_follow_current_station_of_pond`。

---

### Task 1: 迁移 062（列、约束、索引、报告失效触发器）

**Files:**
- Create: `sql/baseline/next/062_lab_document_category.sql`
- Create: `sql/baseline/next/rollback/062_lab_document_category_down.sql`
- Test: `tests/farm/test_lab_document_category_postgres.py`（新建；仿 `tests/farm/test_water_analysis_postgres.py` 的库夹具：本机专用测试库，无则 skip；模块开头 DOWN、UP、UP）

**Interfaces:**
- Produces（列）：`category text NOT NULL DEFAULT 'LAB_REPORT'`（CHECK 三选一）、`scope_level text NOT NULL DEFAULT 'UNIT'`（CHECK 三选一）、`station_ids uuid[] NOT NULL DEFAULT '{}'`、`valid_until date NULL`。
- Produces（约束 `lab_document_scope_shape`）：`UNIT` → `cardinality(unit_ids)>0 AND cardinality(station_ids)=0`；`STATION` → `cardinality(station_ids)>0 AND cardinality(unit_ids)=0`；`COMPANY` → 两者都为 0。原 `cardinality(unit_ids)>0` 约束删除；`lab_document_subject_shape` 改为只约束 `UNIT` 级（非 `UNIT` 级 unit_id、batch_id 都必须为 NULL）。
- Produces（约束）：`valid_until IS NULL OR category='QUALIFICATION'`。
- Produces：`station_ids` GIN 索引 `lab_document_station_ids`。
- Produces：`farm.invalidate_quality_reports` 对 `lab_document_versions` 插入时，若 `NEW.payload->>'category'` 存在且 ≠ `LAB_REPORT` 则跳过（缺省视为 `LAB_REPORT`）。

- [ ] **Step 1: 写失败测试** `test_062_columns_defaults_and_existing_rows`（插一条旧形状资料 → 读出 `category='LAB_REPORT'`、`scope_level='UNIT'`、`station_ids='{}'`）、`test_062_scope_shape_rejects_mismatch`（`COMPANY` 带 unit_ids、`STATION` 空 station_ids、`UNIT` 空 unit_ids、`LAB_REPORT` 带 valid_until 各一条，均抛 `psycopg.errors.CheckViolation`）、`test_062_company_and_station_rows_accepted`、`test_062_non_lab_report_version_does_not_invalidate_reports`（插 `payload.category='QUALIFICATION'` 的版本，已有报告状态不变；插不带 category 的版本，报告失效）、`test_062_down_restores_previous_shape`（DOWN 后列不存在，再 UP 成功）。
- [ ] **Step 2: 运行确认失败**：`pytest tests/farm/test_lab_document_category_postgres.py -k 062 -v` → FAIL（列不存在）。
- [ ] **Step 3: 写 062 与回退脚本。** 触发器函数用 `CREATE OR REPLACE FUNCTION` 保留原逻辑，只在开头加跳过判断；回退脚本先恢复原函数体（从 `sql/postgresql/farm/108_quality_reports.sql` 及后续覆盖它的最新定义取原文），再删约束/索引/列并恢复原 `cardinality(unit_ids)>0` 与 `lab_document_subject_shape`。回退前若存在非 `UNIT` 级行则 `RAISE EXCEPTION '存在公司级或基地级资料，不能回退 062'`。
- [ ] **Step 4: 运行确认通过**：同上命令 → PASS。
- [ ] **Step 5: 提交** `feat(lab-docs): 迁移 062 资料分类与归属层级列`

### Task 2: 保存请求模型

**Files:**
- Modify: `src/huahai_iot_farm/lab_models.py`（`LabSaveV2`）
- Test: `tests/farm/test_lab_models_v2.py`（追加）

**Interfaces:**
- Produces：`LabSaveV2` 新字段 `category: Literal["QUALIFICATION","LAB_REPORT","OTHER"] = "LAB_REPORT"`、`scope_level: Literal["COMPANY","STATION","UNIT"] = "UNIT"`、`station_ids: list[UUID] = []`（≤200，去重）、`unit_ids: list[UUID] = []`（≤1000，去重）、`valid_until: date | None = None`。`samples` 下限改为 0，由校验器决定。
- 校验（中文报错，接入 `quality_report_api.py:19-66` 的翻译）：
  - `LAB_REPORT`：samples ≥1；scope_level 必须 `UNIT`；station_ids、unit_ids 必须为空（归属由样本汇总）；valid_until 必须为空。
  - 非 `LAB_REPORT`：samples 必须为空；`UNIT` 需 unit_ids ≥1 且 station_ids 空；`STATION` 需 station_ids ≥1 且 unit_ids 空；`COMPANY` 两者都空；valid_until 只允许 `QUALIFICATION`。

- [ ] **Step 1: 写失败测试** `test_default_category_is_lab_report_and_requires_samples`、`test_qualification_rejects_samples`、`test_scope_level_requires_matching_ids`（参数化 6 个错配）、`test_valid_until_only_for_qualification`、`test_lab_report_cannot_set_station_scope`。
- [ ] **Step 2: 运行确认失败**：`pytest tests/farm/test_lab_models_v2.py -v`。
- [ ] **Step 3: 实现字段与 `model_validator`。** 命令摘要（幂等回执用）必须包含新字段，且旧请求（不带新字段）的摘要与现在逐字一致——新字段取默认值时不进入摘要。
- [ ] **Step 4: 运行确认通过**，并跑 `pytest tests/farm/test_lab_source.py tests/farm/test_lab_api_v2.py -v` 确认回执摘要未变。
- [ ] **Step 5: 提交** `feat(lab-docs): 保存请求支持分类、归属与有效期`

### Task 3: 保存逻辑（不带样本的资料、改分类、写权限）

**Files:**
- Modify: `src/huahai_iot_farm/lab_documents.py`（`save_v2` :521-659、`_persist` :475-511、`queue_source_extraction` 调用处 :641、`_write_units` 附近新增 `_write_scope`）
- Modify: `src/huahai_iot_farm/quality_report_api.py:342-386`（`save_lab`：非 `LAB_REPORT` 跳过 `materialize` 之后的识别相关步骤但仍封存原件）
- Test: `tests/farm/test_lab_document_category.py`（新建；`from tests.farm.test_lab_documents_v2 import MemoryTx` 并按需扩展夹具支持新列）

**Interfaces:**
- Consumes：Task 2 的 `LabSaveV2` 字段；Task 1 的列。
- Produces：`_write_scope(tx, scope_level: str, station_ids: list, unit_ids: list) -> None`（按 Global Constraints 的写权限，失败抛现有 403/404 FarmError）。
- Produces：版本 payload 新增 `category`、`scope_level`、`station_ids`、`valid_until`（ISO 日期或 null）；非 `LAB_REPORT` 的 payload `samples` 为 `[]`、`unit_ids` 为请求值、无 `source.extractor_profile` 依赖。
- Produces：`lab_documents` 行同步写 `category`、`scope_level`、`station_ids`、`valid_until`、`unit_ids`（非 `LAB_REPORT` 用请求值）。

- [ ] **Step 1: 写失败测试**
  - `test_legacy_request_without_category_keeps_lab_report_flow`：旧形状请求 → 1 个样本、1 个识别任务、payload `category='LAB_REPORT'`。
  - `test_qualification_company_creates_no_samples_or_job`：公司负责人保存 → `tx.samples == {}`、`tx.jobs == {}`、无受理记录、行 `scope_level='COMPANY'`。
  - `test_station_scope_checks_every_station`：两个基地其一无写权 → 403，且未写任何行。
  - `test_pond_only_actor_cannot_write_station_or_company`：只有塘写权 → `STATION`、`COMPANY` 都 403，`UNIT` 成功。
  - `test_switch_lab_report_to_qualification_deactivates_samples`：先建检测报告（2 样本），再保存为资质/`UNIT` → 两个样本 `active=False`，新版本不建任务。
  - `test_switch_back_to_lab_report_requires_samples`：资质改回检测报告不带样本 → 422。
  - `test_valid_until_persisted_on_row_and_payload`。
- [ ] **Step 2: 运行确认失败**：`pytest tests/farm/test_lab_document_category.py -v`。
- [ ] **Step 3: 实现。** 分支点只有一处：`save_v2` 里 `if body.category == "LAB_REPORT": <现有样本+识别路径>`，否则 `_write_scope` → 停用旧样本 → 写行与版本。改分类/归属时，旧范围与新范围都要过写权限（与现有“旧、新塘都校验”一致）。
- [ ] **Step 4: 运行确认通过**，并回归 `pytest tests/farm/test_lab_documents_v2.py tests/farm/test_lab_extraction_jobs.py tests/farm/test_lab_api_v2.py -v`。
- [ ] **Step 5: 提交** `feat(lab-docs): 资质与其他资料不走样本和识别，支持公司/基地归属`

### Task 4: 可见范围（列表、详情、原件、质量报告）

**Files:**
- Modify: `src/huahai_iot_farm/quality_reports.py`（`read_scope_sql` 旁新增可见性函数；`list_lab` :764-792；`validate_filters` :465；原件授权 :960-982）
- Modify: `src/huahai_iot_farm/lab_documents.py`（`_read_units` :60 改为按文档三层判断）
- Modify: `src/huahai_iot_farm/quality_report_facts.py:393-405`（只取 `category='LAB_REPORT'`）
- Modify: `src/huahai_iot_farm/quality_report_api.py:201`（新筛选参数透传）
- Test: `tests/farm/test_lab_document_category_postgres.py`（追加）

**Interfaces:**
- Produces：`lab_visibility_sql(tx, alias: str = "d") -> tuple[str, list]`——当前用户能看到该文档（三层）。
- Produces：`pond_documents_sql(alias: str = "d") -> str`——给定塘参数 `%(unit)s`（uuid）时该塘应列出的文档：`COMPANY` 全部；`STATION` 且塘当前 `station_id = ANY(station_ids)`；`UNIT` 且 `unit = ANY(unit_ids)` 并保留现有 v1/v2 payload `unit_ids` 判定。Task 5 复用。
- Produces：`permissions(tx, ...)`（`quality_reports.py:57`）返回值新增 `"can_edit_company_lab": LAB_EDIT in allowed and tx.is_company_permission_owner()`。Task 6、Task 8 用它决定是否显示“公司”选项。
- Produces：`GET /lab-documents` 新筛选 `category`（三选一）、`scope_level`（三选一）、`station_id`（uuid：该基地的基地级 + 公司级 + 基地内塘级）；`unit_id` 改为用 `pond_documents_sql`。返回行含四个新列。

- [ ] **Step 1: 写失败测试**（真实库，建：公司 A 两基地 S1/S2，S1 下塘 P1/P2，S2 下塘 P3；公司 B 一基地一塘）
  - `test_unit_filter_lists_company_station_and_own_pond`：P1 筛选得到 公司级 + S1 基地级 + P1 塘级，不含 S2 基地级、P2 塘级。
  - `test_station_documents_follow_current_station_of_pond`：新建 S1 下塘 P4 → 立即列出 S1 基地级；P2 移到 S2 后不再列出 S1 基地级。
  - `test_pond_only_reader_sees_company_and_own_station`：只有 P1 读权的人能看到公司级与 S1 基地级、看不到 S2 基地级。
  - `test_other_company_never_sees_any_level`。
  - `test_category_and_scope_filters`。
  - `test_original_download_authorized_by_visibility`：只有 P1 读权的人能下公司级原件、不能下 S2 基地级原件（403）。
  - `test_quality_facts_only_take_lab_report`。
  - `test_permissions_include_company_edit_flag`：公司负责人为 True，只有塘权的人为 False。
- [ ] **Step 2: 运行确认失败**：`pytest tests/farm/test_lab_document_category_postgres.py -v`。
- [ ] **Step 3: 实现两个 SQL 函数并替换各调用点。** 公司级的“本公司有共享读”用 `EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=d.organization_id AND (<read_scope_sql>))`；大屏只看大屏角色返回 `FALSE` 的现有例外保持不变。
- [ ] **Step 4: 运行确认通过**，并回归 `pytest tests/farm -k "lab or quality_report" -q`。
- [ ] **Step 5: 提交** `feat(lab-docs): 资料按公司/基地/塘三层可见`

### Task 5: 大屏资料接口

**Files:**
- Modify: `src/huahai_iot_admin/screen_pond_documents.py:37-69`（列表）及同文件原件读取
- Modify: `src/huahai_iot_admin/screens.py:956-963`（`limit` 上限 50）
- Test: `tests/admin/test_screen_pond_documents_category.py`（新建；用 Task 4 的库夹具建数据，直接调用 `list_documents` 所用的事务函数，或抽出纯 SQL 读取函数 `_rows(tx, unit_id)` 以便测试）

**Interfaces:**
- Consumes：Task 4 `pond_documents_sql`。
- Produces：列表每项新增 `category`、`scope_level`、`valid_until`（ISO 日期或 null）；顺序仍为 `created_at DESC, document_id DESC`。原件读取对三层同样可用。

- [ ] **Step 1: 写失败测试** `test_screen_lists_three_levels_with_category_fields`、`test_screen_scope_limits_company_and_station_documents`（大屏账号 `iam_stations=[S1]`：P1 下有公司级与 S1 基地级；该账号无法读 P3）、`test_screen_original_for_company_document`、`test_screen_limit_accepts_50_rejects_51`。
- [ ] **Step 2: 运行确认失败**：`pytest tests/admin/test_screen_pond_documents_category.py -v`。
- [ ] **Step 3: 实现**：WHERE 中的塘匹配换成 `pond_documents_sql`，其余（ACTIVE、原件校验、MIME）不变。
- [ ] **Step 4: 运行确认通过**，并回归 `pytest tests/admin -k screen -q`。
- [ ] **Step 5: 提交** `feat(screen-docs): 大屏资料含公司/基地级并返回分类`

### Task 6: 后台网页“检测资料”列表与编辑器

**Files:**
- Modify: `admin-web/src/qualityReportTypes.ts`、`admin-web/src/qualityLabV2.ts`（类型、`validLabV2`、保存体）
- Modify: `admin-web/src/QualityLabDocuments.tsx`（列表分类列、归属标签、分类/归属筛选；旧 `LabEditor` 只保留给 v1 资料，不加新字段）
- Modify: `admin-web/src/QualityLabV2Editor.tsx`（分类单选、归属选择、有效期、非检测报告隐藏样本区；选文件时猜分类与去扩展名标题）
- Create: `admin-web/src/labDocumentCategory.ts`（纯函数与常量）
- Test: `admin-web/src/labDocumentCategory.test.ts`、`admin-web/src/QualityLabV2Editor.test.tsx`（若已存在则追加，否则新建）

**Interfaces:**
- Produces（`labDocumentCategory.ts`）：`CATEGORY_LABELS: Record<LabCategory,string>`、`SCOPE_LABELS: Record<LabScope,string>`（`COMPANY:'公司', STATION:'基地', UNIT:'本塘'`）、`guessCategory(filename: string): LabCategory`、`titleFromFilename(filename: string): string`、`isExpired(validUntil: string | null, today: string): boolean`、`groupScreenDocuments<T extends {category:LabCategory; scope_level:LabScope; created_at:string}>(rows: T[]): {category: LabCategory; items: T[]}[]`（顺序按 Global Constraints，空组不返回）。类型 `LabCategory = 'QUALIFICATION'|'LAB_REPORT'|'OTHER'`、`LabScope = 'COMPANY'|'STATION'|'UNIT'`。

- [ ] **Step 1: 写失败测试**：`guessCategory('营业执照.pdf')==='QUALIFICATION'`、`guessCategory('2026水质检测报告.pdf')==='LAB_REPORT'`、`guessCategory('资质荣誉.pdf')==='QUALIFICATION'`、`guessCategory('合同.pdf')==='OTHER'`；`titleFromFilename('资质荣誉.pdf')==='资质荣誉'`、`titleFromFilename('a.b.pdf')==='a.b'`；`isExpired('2026-11-28','2026-11-29')===true`、`isExpired('2026-11-29','2026-11-29')===false`；`groupScreenDocuments` 混合输入的分组与组内顺序。编辑器：选“资质证照”时不渲染“样本”标题；无公司级权限时“公司”选项不出现；手选分类后再选文件不被覆盖。
- [ ] **Step 2: 运行确认失败**：`cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/labDocumentCategory.test.ts src/QualityLabV2Editor.test.tsx`。
- [ ] **Step 3: 实现。** “公司”选项是否显示取列表响应 `permissions.can_edit_company_lab`（Task 4）。
- [ ] **Step 4: 运行确认通过**，并 `npm run typecheck`。
- [ ] **Step 5: 提交** `feat(admin-web): 检测资料分类、归属与有效期`

### Task 7: 大屏“品质与安全检测”分组显示

**Files:**
- Modify: `admin-web/src/pondDocumentData.ts`（`PondDocument` 加三字段并校验：`category`/`scope_level` 必须在枚举内，`valid_until` 为 null 或 `YYYY-MM-DD`）
- Modify: `admin-web/src/ScreenPondDocuments.tsx`（`limit` 50；用 `groupScreenDocuments` 分三段，段标题“资质证照 N 份”等；每条显示归属标签和“有效期至 …/已过期”）
- Modify: `admin-web/src/screen-pond-documents.css`
- Test: `admin-web/src/ScreenPondDocuments.test.tsx`（追加）

**Interfaces:**
- Consumes：Task 5 响应字段；Task 6 `groupScreenDocuments`、`SCOPE_LABELS`、`isExpired`。

- [ ] **Step 1: 写失败测试** `groups documents by category with scope tags`、`shows expired tag for past valid_until`、`rejects unknown category in response`（解析抛“本塘资料返回不完整”）、`requests limit 50`。
- [ ] **Step 2: 运行确认失败**：`cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/ScreenPondDocuments.test.tsx`。
- [ ] **Step 3: 实现**，预览、下载、权限清理逻辑不动。
- [ ] **Step 4: 运行确认通过**；`npm run typecheck`；`npm run build:api`。
- [ ] **Step 5: 提交** `feat(screen-docs): 大屏资料按分类分段并标归属`

### Task 8: 小程序上传/编辑、列表与提示文案

**Files:**（小程序 worktree）
- Modify: `miniprogram/services/lab-v2.js`（保存体新字段；`jobLabel` 的 `EGRESS_WAIT` 两个分支改为 `需对照原件手工填写`；`jobError` 在 `error_code==='EGRESS_WAIT'` 时为空；非检测报告不读识别任务）
- Modify: `miniprogram/services/reports.js:130,139`（`labRow` 接受并校验三字段）
- Create: `miniprogram/services/lab-category.js`（与 Task 6 同名同义的 `guessCategory`、`titleFromFilename`、`isExpired`、标签常量；CommonJS）
- Modify: `miniprogram/pages/reports/materials/edit/index.{js,wxml,wxss}`（顶部“资料类型”；非检测报告只显示 名称/原件/归属/有效期（仅资质）/备注；归属选择：公司（有权限才显示）/基地多选/塘多选，默认从塘口页进入为本塘、从“我的”进入为公司（无公司权限则基地））
- Modify: `miniprogram/pages/reports/materials/index.{js,wxml,wxss}`（页签 全部/资质证照/检测报告/其他；行标签；塘口页进入带 `unit_id`，“我的”进入可按归属筛选）
- 后端 VISUAL_PENDING_ISSUE 文案在平台仓库 `src/huahai_iot_farm/lab_field_extraction.py:14` 改（随 Task 8 一起，在平台仓库单独提交）
- Test: `tests/lab-category.test.js`（新建）、`tests/lab-materials-page.test.cjs`（新建，用 `tests/production-page-harness`）

**Interfaces:**
- Consumes：Task 2 请求字段、Task 4 列表字段与筛选、`permissions.can_edit_company_lab`。

- [ ] **Step 0: 建 worktree**：`git -C /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261128 worktree add -b claude/mini-doc-category ../huahai-iot-miniapp-doc-category-20261129 98d6e39`。
- [ ] **Step 1: 写失败测试**：`lab-category.test.js` 与 Task 6 相同的猜分类/标题/过期断言；页面测试：选资质后 `data.showSamples===false` 且保存体 `samples` 为 `[]`、`category==='QUALIFICATION'`；旧资料（无 category）详情按检测报告渲染；`EGRESS_WAIT` 任务的 `jobLabel==='需对照原件手工填写'` 且 `jobError===''`；列表页签切换后请求带 `category`。
- [ ] **Step 2: 运行确认失败**：`node --test tests/lab-category.test.js tests/lab-materials-page.test.cjs`。
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 运行确认通过**；`node scripts/verify.js`；平台仓库 `pytest tests/farm/test_lab_field_extraction.py -v`（更新其中对旧文案的断言）。
- [ ] **Step 5: 提交**（两个仓库各一）`feat(mini-lab): 资料分类、归属与提示文案`、`fix(lab-docs): 扫描件提示改为大白话`

### Task 9: 全量验收与文档

**Files:**
- Modify: `docs/plans/LAB_DOCUMENT_CATEGORY_DESIGN_20261129.md`（顶部状态改“已实现，未发布”，记录大屏前端分组这一调整）
- Create: `docs/plans/LAB_DOCUMENT_CATEGORY_RELEASE_20261129.md`（发布顺序：备份 → 062 → 后端重启 → 外网 nginx（如接口路径未变则无需改）→ 网页 → 小程序上传开发版；每步回退命令；062 回退前提：无公司级/基地级资料）

- [ ] **Step 1**：平台 `pytest -q`（记录与基线 514fe78 相同的既有失败，不得新增）。
- [ ] **Step 2**：`cd admin-web && npm run typecheck && npm test`（既有 8 个失败：CommandScreen.aeration、ScreenDisabledEntries，不得新增）`&& npm run build:api`。
- [ ] **Step 3**：小程序 `node --test tests/` 与 `node scripts/verify.js`，再用微信开发者工具 CLI 编译检查。
- [ ] **Step 4**：本机库端到端：建公司级营业执照、S1 基地级养殖证、P1 检测报告，后台列表与大屏（demo 或本机 API）各看一次分组与标签。
- [ ] **Step 5**：提交 `docs(lab-docs): 分类与归属实现记录、发布清单`。发布需用户另行放行。
