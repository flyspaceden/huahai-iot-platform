# 地块预警和种植记录 第 4 期 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 地块的土壤湿度、pH 越过国家标准线（或公司自设的线）并持续时出预警，基地气象站测到暴雨、大风、高温、作物低温时按基地出一条预警，两种预警都能像塘口预警一样认领、处理、填措施、传照片，并按同一个开关提醒保险公司；地块能记施肥、灌溉、打药、修剪、采收、巡园六种种植记录；保险公司在“预警”“养殖记录”两类里看到这些；AI 分析报告第五、七节对地块和天气也有内容。

**Architecture:** 地块的土壤预警**不新增预警种类**：现有 `kind='WATER'` 的含义本来就是“某个单元的某个指标越线”，地块直接沿用整条链路（评价、处理、提醒、保险查看、报告），只在显示文字和可选措施上按单元类型区分。国家标准线作为“默认提醒项”在评价时临时合进去，公司自己设了同一指标就以自设的为准。基地天气预警是新种类 `WEATHER`（不挂在任何单元上，挂在基地上，多一列 `hazard` 区分暴雨 / 大风 / 高温 / 低温），由一个新模块在每轮评价里按固定的标准线判断。种植记录是一张新表，照片复用现有的现场照片。

**Tech Stack:** PostgreSQL（迁移 100 / 101）、Python 3（`src/huahai_iot_farm`）、React + TypeScript + vitest（admin-web）、原生微信小程序（另一个仓库）。不加新依赖。

**Spec:** `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（2026-12-05 定稿）§5 第 4 行、§6.3（第五、七节）、§9.1、§9.2、§10、§13.5、§14 第 4 行；用户 2026-12-07 的四个决定（见 Global Constraints 第一条）。第 2 期计划 `docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md`（下面叫“二期计划”），第 3 期计划 `docs/plans/INSURER_SOIL_NUTRIENTS_PHASE3_PLAN_20261205.md`。

## Global Constraints

- **用户 2026-12-07 的决定（逐字照做）：**
  - 土壤预警默认线取较重一档：**中旱及以上**才报；pH **低于 4.5 或高于 9.0** 才报。
  - 天气预警：大风按 **8 级（瞬时风速 ≥ 17.2 m/s）**；暴雨看**近 24 小时雨量 ≥ 50 mm**；高温 **≥ 35 ℃**；低温**按作物定线**，哪种作物到线就写明哪种。
  - 天气预警范围：**配了气象站的基地都开**。
  - 种植记录：都填类型、时间、说明、照片；**施肥和打药另外选填“用了什么、用量”**。
  - 地块病虫害风险（原设计让 AI 写）：**本期不做**。
- 只在本机做：不部署、不推送、不上传小程序、不连生产。整件事是 **L2**：合并、发布、执行迁移各要用户单独同意。
- 平台分支：本计划所在的 `claude/insurer-phase45-plans-20261208`（基于 main @8300e3b），开发接着在这个分支上做。小程序：在 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-phase45-20261208` 从 `origin/main`（@ceb2849）开分支 `claude/mini-field-alerts-records-20261208`。
- 两个仓库是**公开**的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实人名、真实公司名和保险公司名。
- 迁移放 `sql/baseline/next/100…101`，回退放 `rollback/`，写法照 094–099。重定义现有函数时**逐字继承现行定义**，只改写明的那几处，并在文件头写“已核对：这个函数在 X 之后没有被重定义过”。改约束前先在本机库用 `pg_constraint` 查出约束的真实名字，不要猜。
- **塘口的全部现有预警行为不变**：塘口的开始、升级、恢复、提醒、处理、保险提醒、报告第五节，结果要和改之前一样。每个改到预警路径的任务都要跑一遍现有的塘口预警测试。
- 只用真实设备上报的合格读数（来源 `DEVICE`、质量 `GOOD`）判断；测试发生器、人工数据不触发预警。
- 每条默认线都写明依据的标准编号；标准口径和探头口径不同的写“参照”。标准线只放在 `ai_report_standards.py` 一处（新加的也放这里），评价器和报告共用。
- 保险公司看不到没授权的地块、没开的种类；拿不到一律 404 或“不可用”，和现在一致。九类数据不增加新种类。
- 时间一律北京时间。界面全中文，不出现技术词（不出现 WATER、WEATHER、FIELD 这类字样）。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例；`tests/farm` 全量只在最后一个任务跑一次（本机基线：main 上 56 failed / 18 errors，都是原有的，不算本期引入）。
- 禁止 `git stash`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **天气预警被当成设备预警处理**：代码里不少地方写的是“不是 WATER 就当 DEVICE”（例如 `ai_report_facts._alert_text`、`alert_cases._view`、`suggestion`）。`WEATHER` 进来后每一处分支都要有自己的一支，不能显示成“设备离线”（Task 4 用例：天气预警的列表项、详情、提醒文字、报告文字都不出现“设备”）。
2. **公司对同一指标自设了线又停用**：停用就是“这一项不报”，不能退回国家标准线继续报（Task 3 用例）。
3. **只管一部分地块的成员看天气预警**：能看这个基地里任意一个在用单元的人都能看到；一个单元都看不了的人看不到，也拿不到详情（Task 4 用例）。
4. **保险公司只授权了一块地、没开“预警”**：这块地的土壤预警和所在基地的天气预警都拿不到，也收不到提醒（Task 6 用例）。
5. **种植记录挂了别的地块（或别家公司）的照片**：拒绝保存（Task 5 用例）；作废的记录保险公司和报告都看不到（Task 6、Task 10 用例）。

## 本期不做（都有去处）

- 地块病虫害风险提示（AI 写）：用户定本期不做；报告第六节对地块维持现状。
- 公司大屏的地块画面：第 5 期。
- 过湿、电导率、土壤温度没有标准线，不设默认线；公司可以自设（见“数据约定 C1”）。
- 种植记录不能改，只能作废后重记（理由：记录要作理赔依据，改了说不清；和养殖记录的“作废”做法一致）。
- 后台网页不做种植记录的录入页（种植记录在小程序里记；网页只在保险大屏里看）。
- 天气预警的线不做设置页：线是国家标准，写在代码里（`ai_report_standards.py`）。

## 查实的现状（2026-12-08，@8300e3b）

1. 预警表 `farm.alerts`（`sql/baseline/next/005_farm_alerts_v2.sql:58`）：`kind` 只能是 `WATER / DEVICE`（行内约束，没起名字）；`unit_id`、`station_id` 都可空；`CHECK (kind <> 'WATER' OR (unit_id IS NOT NULL AND metric_code IS NOT NULL))`。同塘同指标只能有一条进行中：唯一索引 `alerts_one_active_water(organization_id, unit_id, metric_code) WHERE condition='ACTIVE' AND kind='WATER'`（:90）。`farm.alert_items`（:25）是“某单元某指标”的线，`unit_id NOT NULL`，比较是“低于下限 / 高于上限，不含等于”（`alert_engine.level_of`，:86）。
2. 评价器 `alert_engine.evaluate`（:580）：先挑“有开启的提醒项或有进行中预警”的单元（:597-610），每个单元在保存点里跑 `_evaluate_unit`（:533）→ `_evaluate_item`（:406）；写死 `kind='WATER'` 的地方在 :329、:331、:420、:437、:545。`_evaluate_unit` 对“不在开启项里”的进行中预警按 `ITEM_DISABLED / ITEM_DELETED` 关闭（:557-559）。单元评完后按读数里的盒子评设备离线（`_evaluate_devices`，:670）。
3. 后台评价进程挑公司：`farm.runtime_task_scopes` 的 `evaluate` 分支（`sql/baseline/next/095_ai_report_worker.sql:815-818`）只挑“有在用的塘”或“有开启提醒项”或“有进行中预警”的公司。`095` 是这个函数最后一次定义。
4. 预警查看与处理 `alert_cases.py`：`KINDS = ("WATER","DEVICE")`（:41）；可见范围 `_visible`（:133）——挂单元的按单元范围，不挂单元的只给全公司范围的人；`_view`（:161）只对 WATER 给指标名和单位；`_series`（:321）只对 WATER 给曲线；处理时只对 DEVICE 校验措施（`DEVICE_MEASURES`，:491、:553）；照片必须属于这个单元（`_photos`，:486）。
5. 措施：`models.py:978 AlertMeasure` 是固定的八个（开增氧机、换水、停止投喂、减少投喂、用药、设备检修、误报、其他），中文名 `MEASURE_LABELS`（:983）；`alert_logs.measures` 是 `text[]`，库里没有约束。网页一份在 `admin-web/src/alerts/api.ts`（`measureOptions`），小程序一份在 `pages/alerts/detail/index.js`。
6. 显示名：`alert_view.py:13 TYPE_LABELS = {"WATER": "水质预警", "DEVICE": …}`；小程序 `pages/alerts/detail/index.wxml` 写死“水质预警”。
7. 接收人：`alert_delivery._recipients`（:77）——挂单元的取这个单元的接收人，不挂单元的取管理者。
8. 提醒设置 `alert_settings.py`：可选指标是全公司一份水质指标（`metric_options()`，:45，来自 `pond_alerts`）；单元列表 `overview()` 用 `overview.visible_units`，**已经包含地块**，但地块选不到任何土壤指标。
9. 保险提醒：`farm.insurer_alert_enqueue`（`076_insurer_alert_push.sql:319`）只收 `kind='WATER' AND unit_id IS NOT NULL`（:331）；发送记录表 `farm.insurer_alert_deliveries` 的 `unit_id NOT NULL`（:118），唯一键 `(alert_id, user_id, channel, purpose)`（不含单元）；资格判断 `farm.insurer_alert_block_reason(insurer, user, unit)`（:299）看“这个单元开了 ALERTS 且在有效期内”。
10. 保险查看：`insurer_api.UNIT_CATEGORIES`（:24）`FIELD` 现在是 `READINGS / DEVICES / DOCUMENTS`；小程序 `insurer/shared.js:10-13`、保险大屏 `admin-web/src/insurerScreen/model.ts:54` 各一份。`insurer_alerts._fetch`（:58）和单元列表（:113）、详情（:122）都写死 `kind="WATER"`。`insurer_records`（:131）对非塘口返回 `available: false`。
11. 种植：现在没有任何种植记录。`farm.production_events` 绑塘期（鱼），不适合。照片：地块的照片走 `UNIT_ONLY` 归属（`sql/postgresql/farm/106_photo_unit_only.sql`），现场照片页已经能给地块拍照。生产权限有 `production.read`、`production.observation` 等（`permissions.py`）。
12. 报告：`ai_report_facts.FIELD_NOTE = "地块预警尚未开通"`（:60）、写入在 :1108；预警只按 `unit_id = ANY(单元)` 取（`_alerts`，:172），地块一格写“不计”（:1133-1135）；养殖记录只按塘口取（:1138-1141）；`ai_report_pdf.TEMPLATE_VERSION = "ai-report-template-v4"`（:44），第五节末尾的地块说明在 `_field_notes`（:850）。
13. 气象实测：`weather_observed.read`（:205）读 `farm.station_weather_rows`（迁移 098），雨量用一期的 `ai_report_rain.RainCounter`（近 24 小时）；`ai_report_standards.py` 里已有 `WIND_GRADES`（8 级 17.2）、`HOT_DAY = 35`、`CROP_COLD`、`TOMATO_FROST`、`DROUGHT_LOAM`（60/50/40/30）、`DROUGHT_SHIFT`（砂土 −5、黏土 +5）、`SOIL_PH_BANDS`；`ai_report_stats.drought_grade`（:252）、`crop_cold`（:276）。
14. 路由白名单：新路由要同时加进 `deploy/farm/nginx-farm-route-map.conf.example` 和 `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（两层 nginx），线上发布时照抄。

## 建造者替用户定的（计划里照此做，用户可以推翻）

1. **严重程度**：土壤——中旱为“预警”、重旱为“严重”；pH 越线只有“预警”。天气——暴雨（近 24 小时 ≥ 50 mm）为“预警”、≥ 100 mm（大暴雨）为“严重”；大风 ≥ 17.2 m/s（8 级）为“预警”、≥ 24.5 m/s（10 级）为“严重”；高温只有“预警”；低温到作物线为“预警”，只有圣女果低于 0.0 ℃（中霜冻）为“严重”（荔枝、龙眼的标准不分轻重，不升级）。
2. **持续多久才报**：土壤沿用塘口的“持续若干分钟”，默认线取 **60 分钟**。天气不用持续时长，按窗口判断：大风看最近 10 分钟里有没有一次到线；高温、低温看最近 10 分钟的读数是不是**全部**到线（至少 2 条）；暴雨直接看近 24 小时雨量。恢复：大风最近 30 分钟没有一次到线；高温、低温最近 30 分钟全部回到线内；暴雨近 24 小时雨量回到 50 mm 以下。
3. **低温线**：荔枝、龙眼只在 11 月到次年 3 月判断，线是日最低气温 ≤ 5.0 ℃；圣女果全年判断，线是 ≤ 1.0 ℃（轻霜冻）；沉香和后加的作物没有线。基地里有好几种作物时，取最高的那条线，预警里写明到线的是哪几种。
4. **措施**：土壤预警可选“灌溉、排水、调节酸碱度、设备检修、误报、其他”；天气预警可选“排水、加固设施、防寒保温、遮阳降温、误报、其他”。
5. **自设线**：地块的提醒设置页能为土壤四项自设线（和塘口同一套界面、同一个权限，也就是现在能设塘口提醒线的人）。设了就以自设的为准，预警写“自设线”；停用就是不报。设计稿写的是“由平台管理员设”，这里改成和塘口一样由公司里能设提醒的人设——**请用户确认**。
6. **谁能看、谁收提醒**：土壤预警跟地块走（和塘口一样）。天气预警：能看这个基地里任意一个在用单元的人都能看；提醒发给这个基地所有单元的接收人（去重），一个都没有时发给管理者。
7. **地块也会有“设备离线”预警**：地块有土壤读数后，它的盒子断线和塘口一样出“设备离线”。
8. **保险公司**：天气预警归“预警”这一类；保险公司在这个基地里只要有一个单元开了“预警”，就能看到这个基地的天气预警，也按同一个开关收提醒。单元的预警列表里同时列出所在基地的天气预警。
9. **种植记录**：会记养殖记录的人（“生产观察”权限）就能记；能看养殖记录的人就能看；记错了由本人或公司管理员作废。时间可以补记最近 30 天内的，不能填将来的时间。施肥、打药的“用了什么”最多 30 字、“用量”最多 20 字（如“25 公斤”），说明最多 300 字，照片最多 9 张。保险公司看到的种植记录不带照片，只写“有几张照片”（照片在“现场照片”那一类里看，没开就看不到）。

## 数据约定（所有任务共用）

### A. 数据库（100 / 101）

- **100 `100_field_weather_alerts.sql`**（开头检查 099 已执行）：
  - `farm.alerts`：把 `kind` 的约束换成 `kind IN ('WATER','DEVICE','WEATHER')`（约束名照库里查到的原名重建）；加列 `hazard text`，约束 `hazard IS NULL OR hazard IN ('RAIN','WIND','HEAT','COLD')`；加约束 `kind <> 'WEATHER' OR (unit_id IS NULL AND station_id IS NOT NULL AND hazard IS NOT NULL AND metric_code IS NOT NULL)`、`kind = 'WEATHER' OR hazard IS NULL`。新唯一索引 `alerts_one_active_weather ON farm.alerts(organization_id, station_id, hazard) WHERE condition='ACTIVE' AND kind='WEATHER'`。`metric_code`：暴雨 41117、大风 41104、高温和低温 41101。
  - 重定义 `farm.insurer_alert_enqueue`（继承 076 的现行定义）：`kind='WATER'` 的路径一字不改；新增 `kind='WEATHER'` 的路径——资格人 = 保险成员里“这个基地至少有一个单元对他 `insurer_alert_block_reason(...) IS NULL`”的人，`insurer_alert_deliveries.unit_id` 写这个人在这个基地里**能收提醒的单元里 `unit_id` 最小的一个**（只作资格复核和跳转用）；`RECOVER` 路径照原样（取已发 OPEN 的人）。
  - 重定义 `farm.runtime_task_scopes`（继承 095 的现行定义），`evaluate` 分支多两个条件：“有在用的地块”或“有配了测点的气象站（`farm.alert_weather_sources.observed_point_ids` 非空）”。
  - 回退：先确认没有 `kind='WEATHER'` 的预警和发送记录（有就拒绝回退，提示先关闭并清理），再恢复三处原定义、删索引和列、恢复原约束。
- **101 `101_planting_records.sql`**（开头检查 099 已执行，不依赖 100）：
  - `farm.planting_records(record_id uuid PK DEFAULT gen_random_uuid(), organization_id uuid NOT NULL, station_id uuid NOT NULL, unit_id uuid NOT NULL, record_type text NOT NULL CHECK IN ('FERTILIZE','IRRIGATE','SPRAY','PRUNE','HARVEST','PATROL'), occurred_at timestamptz NOT NULL, note text CHECK (note IS NULL OR char_length(note) <= 300), material_name text CHECK (≤ 30 字), material_amount text CHECK (≤ 20 字), photo_ids uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(photo_ids) <= 9), client_command_id uuid NOT NULL, created_by uuid NOT NULL REFERENCES farm.business_users, created_at timestamptz NOT NULL DEFAULT clock_timestamp(), voided_at timestamptz, voided_by uuid REFERENCES farm.business_users, UNIQUE (organization_id, client_command_id), FOREIGN KEY (organization_id, station_id, unit_id) REFERENCES farm.production_units(organization_id, station_id, unit_id))`。
  - 约束：`record_type IN ('FERTILIZE','SPRAY') OR (material_name IS NULL AND material_amount IS NULL)`；`(voided_at IS NULL) = (voided_by IS NULL)`。
  - 触发器：单元不是 `FIELD` 拒绝写入（照 097 `field_profiles` 的写法）。
  - 索引 `(organization_id, unit_id, occurred_at DESC, record_id DESC)`。行级安全、属主、授权照 097 的 `farm.field_profiles`。
  - 回退：表里有数据时拒绝回退。

### B. 接口

农事侧（前缀 `/api/iot/farm/v1`，`ORG = /organizations/{organization_id}`）

- 现有预警接口（列表、详情、认领、处理、备注）原样用，返回里每项多两个键：`unit_type`（`POND / FIELD / null`）、`hazard`（`RAIN / WIND / HEAT / COLD / null`）；天气预警的 `unit_id` 为 `null`、`station_name` 是基地名。列表按单元筛时（`unit_id=`），**同时列出这个单元所在基地的天气预警**。
- 处理接口的 `measures` 按种类校验：塘口水质不变（不加校验）；地块土壤只能从 `SOIL_MEASURES` 里选；天气只能从 `WEATHER_MEASURES` 里选；不符报 422 `VALIDATION_FAILED`。
- `GET / PUT ORG/units/{unit_id}/alert-items`（现有，`api.py:1383/1387`）：地块返回的可选指标是土壤四项；每项多 `source: "CUSTOM" | "STANDARD" | null`（`STANDARD` = 没自设、正在按国家标准判断；`null` = 不判断），`STANDARD` 项附 `standard_text`（如“土壤湿度低于田间持水量的 50%（中旱）报预警，低于 40%（重旱）报严重，参照 GB/T 32136-2015”）。保存时地块只接受土壤四项。
- 种植记录（新）：
  - `GET ORG/units/{unit_id}/planting-records?cursor=&limit=`（默认 20、最多 50）→ `{items: [PlantingRecord], next_cursor}`，按 `occurred_at` 新的在前；默认不含作废的，`include_voided=true` 时含。要 `production.read`，并且能看这个单元。
  - `POST ORG/units/{unit_id}/planting-records`，请求体 `{client_command_id, record_type, occurred_at, note?, material_name?, material_amount?, photo_ids?}` → `PlantingRecord`。要 `production.observation`。同一个 `client_command_id` 再发一次返回同一条。
  - `POST ORG/units/{unit_id}/planting-records/{record_id}/void` → `PlantingRecord`。本人或公司管理员（`tx.is_company_permission_owner()`）可以作废；已作废的再作废原样返回。
  - `PlantingRecord = {record_id, unit_id, record_type, type_label, occurred_at, note, material_name, material_amount, photos: [{photo_id}], recorder_name, created_at, voided: bool}`。`type_label`：施肥、灌溉、打药、修剪、采收、巡园。

保险侧

- `UNIT_CATEGORIES["FIELD"]` 改成 `READINGS / DEVICES / DOCUMENTS / ALERTS / RECORDS`（三份一起改）。
- `GET /insurer/alerts`、`/insurer/units/{id}/alerts`、`/insurer/units/{id}/alerts/{alert_id}`：同时给地块的土壤预警和基地天气预警（单元列表含所在基地的天气预警）。天气预警的项里 `unit_id` 填这个保险人员在该基地能看预警的单元里名字排第一的那个（只用于跳详情），多 `place: "某某基地（全基地）"`。天气预警的详情不给曲线（`series: null`）。
- `GET /insurer/units/{id}/records`：地块返回 `{available: true, cycles: [], daily: [], events: {items: [], next_cursor: null}, planting: {items: [InsurerPlanting], next_cursor}}`；塘口多一个 `planting: null`，其余不变。`InsurerPlanting = {record_id, type_label, occurred_at, note, material_name, material_amount, photo_count, recorder_name}`，不含作废的。
- 不新增 `/insurer/` 路由。

### C. 预警规则

**C1 地块土壤（`kind='WATER'`，挂地块）**

- 国家标准默认项（只对 `FIELD`，评价时临时合进去，不写进 `farm.alert_items`）：
  - 41302 土壤湿度，只在地块档案填了土壤质地和田间持水量时才有：`warn_low = fc × (50 + shift) / 100`、`crit_low = fc × (40 + shift) / 100`，保留两位小数，`shift` 取 `DROUGHT_SHIFT`（砂土 −5、壤土 0、黏土 +5）。例：壤土 32.0 → 16.00 / 12.80；砂土 20.0 → 9.00 / 7.00；黏土 40.0 → 22.00 / 18.00。
  - 41304 pH：`warn_low = 4.5`、`warn_high = 9.0`，没有严重线。所有地块都有。
  - `sustain_minutes = 60`；开始盯的时间取单元的 `created_at`，地块档案改过就取档案的 `updated_at`（取较晚的）。
- 公司在 `farm.alert_items` 里有同一单元同一指标的行（不论开没开）→ 以那一行为准，不用默认项。
- `threshold_text`：默认项在现有文字后面加“（中旱，参照 GB/T 32136-2015）”/“（重旱，参照 GB/T 32136-2015）”/“（中度及以上酸化，参照 HJ 964-2018）”/“（中度及以上碱化，参照 HJ 964-2018）”；自设项在现有文字前面加“自设线：”。塘口的文字不变。
- 新常量放 `ai_report_standards.py`：`SOIL_ALERT_PH = (Decimal("4.5"), Decimal("9.0"))`、`SOIL_ALERT_DROUGHT = (50, 40)`、`SOIL_ALERT_SUSTAIN_MINUTES = 60`。

**C2 基地天气（`kind='WEATHER'`，挂基地）**

- 判断哪些基地：本公司里 `farm.alert_weather_sources.observed_point_ids` 非空、基地在用、基地里至少有一个在用单元。读数用 `farm.station_weather_rows`（雨量取 24 小时；风速、气温取 30 分钟），合格读数的筛法和 `weather_observed` 相同。
- 每个基地每种灾害同时只有一条进行中。下表的“窗口”都以本轮评价时刻为终点：

| hazard | 开始（预警） | 升为严重 | 恢复 | 读数不够时 |
|---|---|---|---|---|
| RAIN | 近 24 小时雨量 ≥ 50.0 mm | ≥ 100.0 mm | < 50.0 mm | 24 小时内合格读数不到 2 条：不开、不恢复 |
| WIND | 最近 10 分钟有一条 ≥ 17.2 m/s | 有一条 ≥ 24.5 m/s | 最近 30 分钟至少 1 条、且全部 < 17.2 | 最近 10 分钟没有读数：不开；30 分钟没有读数：不恢复 |
| HEAT | 最近 10 分钟至少 2 条、全部 ≥ 35.0 ℃ | 无 | 最近 30 分钟至少 2 条、全部 < 35.0 | 同左：条数不够不动 |
| COLD | 最近 10 分钟至少 2 条、全部 ≤ 线 L | 基地有圣女果且全部 < 0.0 ℃ | 最近 30 分钟至少 2 条、全部 > L | 同左 |

- 低温线 L：取基地里在用地块的作物（`farm.field_profiles.crop_code`）适用的线里最高的一条：荔枝、龙眼在北京时间 11、12、1、2、3 月为 5.0 ℃；圣女果全年 1.0 ℃；其他没有线。基地没有适用的线时不判断，已有的进行中低温预警按 `CROP_LINE_ENDED` 关闭。气象站配置被取消时，这个基地进行中的天气预警按 `WEATHER_SOURCE_REMOVED` 关闭。两个关闭原因的中文：“作物低温线已不适用”“基地气象站已取消”。
- 升为严重后不降级，直到恢复（和塘口一样）。`peak_value` 取最极端的值（雨量、风速、高温取最大，低温取最小），`last_value` 取本轮的值。
- `threshold_text`：
  - RAIN：“近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）”，严重时“≥ 100 mm（大暴雨，…）”。
  - WIND：“瞬时风速 ≥ 17.2 m/s（参照 8 级，GB/T 28591-2012）”，严重时“≥ 24.5 m/s（参照 10 级，…）”。
  - HEAT：“气温 ≥ 35 ℃（参照 QX/T 595-2021）”。
  - COLD：写到线的作物和各自的标准，例如“气温 ≤ 5.0 ℃，达到荔枝、龙眼寒害临界温度（参照 QX/T 258-2015、QX/T 168-2012）”“气温 ≤ 1.0 ℃，达到圣女果轻霜冻线（参照 QX/T 88-2008）”；严重时“气温低于 0.0 ℃，圣女果中霜冻（参照 QX/T 88-2008）”。
- 标题（列表、提醒、报告共用，`alert_view.TYPE_LABELS` 扩成按 `kind + unit_type + hazard` 取）：塘口“水质预警”（不变）、地块“土壤预警”、天气“暴雨预警 / 大风预警 / 高温预警 / 低温预警”。
- 写库和写处理记录的方式（`OPEN / ESCALATE / RECOVER / CLOSED` 这几种 `alert_logs.kind`）照 `_evaluate_item` 现在的写法，这样现有的提醒规划器不用改就能接上。

**C3 措施**

- `AlertMeasure` 加 `IRRIGATE`（灌溉）、`DRAIN`（排水）、`ADJUST_PH`（调节酸碱度）、`REINFORCE`（加固设施）、`COLD_PROTECT`（防寒保温）、`HEAT_PROTECT`（遮阳降温），中文名进 `MEASURE_LABELS`。
- `alert_cases.SOIL_MEASURES = {IRRIGATE, DRAIN, ADJUST_PH, DEVICE_REPAIR, FALSE_ALARM, OTHER}`；`WEATHER_MEASURES = {DRAIN, REINFORCE, COLD_PROTECT, HEAT_PROTECT, FALSE_ALARM, OTHER}`。
- 处理天气预警时传的照片必须属于这个基地里的单元。

### D. 报告快照（在三期的快照上加，`schema` 版本号加一，以执行时的现行值为准）

- `alerts.items[]` 含地块的土壤预警和这个基地的天气预警（授权开了 `ALERTS` 才有）；天气预警的 `unit` 写“全基地”，`text` 用 `threshold_text` 去掉括号里的标准号之后的部分（例如“近 24 小时雨量 ≥ 50 mm（暴雨）”）。单元一览里地块的“本期预警数”照实写（不再写“不计”）。
- 删掉 `field_notes` 和 `FIELD_NOTE`（第五节不再写“地块预警尚未开通”）。
- `records` 之外新键 `planting`（授权开了 `RECORDS` 且基地有地块时出现）：`{"counts": {"施肥": 3, "灌溉": 5, …}, "items": [{"day": "2026-12-03", "unit": "f1", "type": "施肥", "note": "…", "material": "复合肥 25 公斤"}], "omitted": 0}`；`items` 最多 30 条（新的在前），多出的计入 `omitted`；不含作废的。
- `ai_report_pdf.TEMPLATE_VERSION` 改成 `"ai-report-template-v5"`。已经生成的报告不重算、不重画。
- 程序写的句子（`ai_report_llm` 候选）：地块土壤预警、天气预警按现有“预警”候选的写法各出一句，例如“本期地块A出现土壤预警 2 次，均已处理”“本期基地出现暴雨预警 1 次”；严重项必列里已有的“灾害性天气”规则不变。

### E. 测试代码里的简写和帮手

- 沿用二期计划“数据约定 E”的全部帮手（`field_scene.make_field`、`soil_probe` 等）。
- Task 3 新建 `tests/farm/weather_scene.py`（Task 4、6、10 复用）：`weather_station(scene_or_ins, *, station=None) -> None`（给基地配气象站测点，写 `farm.alert_weather_sources`）、`weather_rows(scene_or_ins, code: int, values: list[tuple[int, str]])`（按“几分钟前、值”灌气象读数，照二期 `test_station_weather_098_postgres.py` 的灌法）。
- 迁移测试（Task 1、2）的 `tx`、`run_migration`、`call` 照二期 Task 1 的写法。
- `member_with(scene, permissions: list[str], *, units: list[str]) -> client`（Task 1 加进 `tests/farm/field_scene.py`，后面的任务共用）：建一个只管这几个单元、只有这几项权限的成员并返回他的客户端；按权限而不是按角色名建，照 `people_scene.person(..., scopes=…)` 和角色系统（013）现有测试的给权限写法。

## 任务总览与并行

| 批 | 任务 | 说明 |
|---|---|---|
| 一 | T1 迁移 100、T2 迁移 101 | 可同时 |
| 二 | T3 地块土壤预警（要 T1）；T5 种植记录接口（要 T2） | 可同时 |
| 三 | T4 基地天气预警（要 T3：两个任务都改 `alert_engine.py`、`alert_cases.py`，必须先后做） | T5 没做完可以继续做 |
| 四 | T6 保险侧（要 T3、T4、T5）；T8 小程序公司侧（要 T3–T5 的接口约定，小程序仓库） | 可同时 |
| 五 | T7 后台网页（要 T6）；T9 小程序保险侧（要 T6 的接口约定）；T10 报告（要 T3–T5，只改 `ai_report_*`） | 可同时 |
| 六 | T11 部署文档、联调和验收记录 | 最后 |

---

### Task 1：迁移 100（天气预警种类、保险提醒接受天气、评价进程挑公司）

**Files:**
- Create: `sql/baseline/next/100_field_weather_alerts.sql`、`sql/baseline/next/rollback/100_field_weather_alerts_down.sql`
- Modify: `tests/farm/field_scene.py`（加 `member_with`，见“数据约定 E”；本任务自己不用，先建好给 Task 4、5 用）
- Test: `tests/farm/test_field_alerts_100_postgres.py`

**Interfaces:**
- Produces: “数据约定 A”的 100 部分。

- [ ] **Step 1: 写失败的测试**

```python
def test_weather_alert_shape_and_one_active_per_hazard(tx):
    run_migration(tx, "100_field_weather_alerts.sql")
    station = make_station(tx)
    insert_alert(tx, kind="WEATHER", station=station, hazard="RAIN", metric_code=41117)
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert_alert(tx, kind="WEATHER", station=station, hazard="RAIN", metric_code=41117)
    insert_alert(tx, kind="WEATHER", station=station, hazard="WIND", metric_code=41104)   # 另一种灾害可以
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_alert(tx, kind="WEATHER", station=station, hazard=None, metric_code=41117)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_alert(tx, kind="WATER", unit=make_unit(tx, "POND"), metric_code=41206, hazard="RAIN")

def test_insurer_enqueue_weather_goes_to_people_with_alerts_on_any_unit_of_the_base(tx):
    run_migration(tx, "100_field_weather_alerts.sql")
    station = make_station(tx)
    a, b = make_unit(tx, "FIELD", station=station), make_unit(tx, "FIELD", station=station)
    grant_alerts(tx, units=[b])                      # 只给 b 开了“预警”
    alert = insert_alert(tx, kind="WEATHER", station=station, hazard="WIND", metric_code=41104)
    assert call_enqueue(tx, alert, "OPEN") == 2      # 一个人 × 两个渠道
    assert delivery_units(tx, alert) == {str(b)}
    other = insert_alert(tx, kind="WEATHER", station=make_station(tx), hazard="RAIN", metric_code=41117)
    assert call_enqueue(tx, other, "OPEN") == 0      # 别的基地一个单元都没授权

def test_pond_water_enqueue_unchanged(tx):
    before = pond_water_enqueue_result(tx)           # 迁移前后对同一条塘口预警的结果一致
    run_migration(tx, "100_field_weather_alerts.sql")
    assert pond_water_enqueue_result(tx) == before

def test_evaluate_scope_picks_field_only_and_weather_only_companies(tx):
    run_migration(tx, "100_field_weather_alerts.sql")
    field_org, weather_org = org_with_only_field(tx), org_with_only_weather_source(tx)
    assert {field_org, weather_org} <= scoped_orgs(tx, "evaluate")
```

（`insert_alert`、`grant_alerts`、`call_enqueue`、`delivery_units`、`pond_water_enqueue_result`、`scoped_orgs`、`org_with_only_*` 写在本测试文件里；保险场景照 `tests/farm/test_insurer_076_postgres.py` 的建法。）

- [ ] **Step 2: 跑测试确认失败** — 先 `scripts/dev/live_test_db.sh up`，再 `uv run pytest tests/farm/test_field_alerts_100_postgres.py -q`
- [ ] **Step 3: 写迁移和回退**（三处重定义逐字继承，文件头写核对结论）。
- [ ] **Step 4: 跑测试确认通过；再跑塘口相关的现有测试** — `uv run pytest tests/farm/test_insurer_076_postgres.py tests/farm/test_alert_engine_postgres.py -q`，预期全部通过。手工演练迁移 → 回退 → 迁移，输出写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 100 基地天气预警种类，保险提醒和评价范围接上地块与气象站"`

---

### Task 2：迁移 101（种植记录表）

**Files:**
- Create: `sql/baseline/next/101_planting_records.sql`、`sql/baseline/next/rollback/101_planting_records_down.sql`
- Test: `tests/farm/test_planting_101_postgres.py`

**Interfaces:**
- Produces: `farm.planting_records`（“数据约定 A”的 101 部分）。

- [ ] **Step 1: 写失败的测试**

```python
def test_planting_record_only_for_fields_and_material_only_for_fertilize_or_spray(tx):
    run_migration(tx, "101_planting_records.sql")
    field, pond = make_unit(tx, "FIELD"), make_unit(tx, "POND")
    insert_planting(tx, field, record_type="FERTILIZE", material_name="复合肥", material_amount="25 公斤")
    with pytest.raises(psycopg.Error):
        insert_planting(tx, pond, record_type="PATROL")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_planting(tx, field, record_type="PATROL", material_name="复合肥")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_planting(tx, field, record_type="PATROL", photo_ids=[uuid4() for _ in range(10)])

def test_other_company_cannot_read(tx):
    run_migration(tx, "101_planting_records.sql")
    insert_planting(tx, make_unit(tx, "FIELD"), record_type="IRRIGATE")
    as_company(tx, other_org(tx))
    assert tx.execute("SELECT count(*) FROM farm.planting_records").fetchone()[0] == 0

def test_rollback_refuses_when_rows_exist(tx):
    run_migration(tx, "101_planting_records.sql")
    insert_planting(tx, make_unit(tx, "FIELD"), record_type="HARVEST")
    with pytest.raises(psycopg.Error):
        run_migration(tx, "rollback/101_planting_records_down.sql")
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_planting_101_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；手工演练迁移 → 回退 → 迁移。**
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 101 种植记录表"`

---

### Task 3：地块土壤预警（默认线、自设线、显示文字和措施）

**Files:**
- Create: `src/huahai_iot_farm/soil_alert_rules.py`、`tests/farm/weather_scene.py`
- Modify: `src/huahai_iot_farm/ai_report_standards.py`（“数据约定 C1”的三个常量）、`src/huahai_iot_farm/alert_engine.py`（`evaluate` 挑单元 :597-610、`_evaluate_unit` :533、`_evaluate_item` 的 `threshold_text` 调用）、`src/huahai_iot_farm/alert_settings.py`（按单元类型给可选指标和 `source`）、`src/huahai_iot_farm/alert_cases.py`（`SOIL_MEASURES`、`WEATHER_MEASURES`、按种类校验措施、`_view` 多 `unit_type`）、`src/huahai_iot_farm/alert_view.py`（标题按单元类型）、`src/huahai_iot_farm/models.py`（`AlertMeasure`、`MEASURE_LABELS` 一次加齐六个新措施）
- Test: `tests/farm/test_soil_alerts_postgres.py`

**Interfaces:**
- Consumes: 二期 `field_profiles`（`farm.field_profiles`）、`ai_report_standards.DROUGHT_SHIFT`。
- Produces:
  - `soil_alert_rules.default_items(unit: dict, profile: dict | None) -> dict[int, dict]`：返回 `{metric_code: 虚拟提醒项}`，虚拟项的键和 `farm.alert_items` 一行相同，另加 `"source": "STANDARD"`、`"standard_suffix": "…"`（见 C1）。
  - `soil_alert_rules.merge(configured: dict[int, dict], defaults: dict[int, dict]) -> dict[int, dict]`：自设行（不论开没开）覆盖默认项。
  - `alert_cases.SOIL_MEASURES`、`alert_cases.WEATHER_MEASURES`（frozenset，见 C3）。
  - `alert_view.type_label(kind: str, unit_type: str | None, hazard: str | None) -> str`。
  - `weather_scene.weather_station(...)`、`weather_scene.weather_rows(...)`（见“数据约定 E”，本任务先建好给 Task 4 用）。

- [ ] **Step 1: 写失败的测试**

```python
def test_drought_default_opens_after_60_minutes_and_escalates(scene):
    field = make_field(scene, crop="lychee"); save_profile(scene, field, texture="LOAM", capacity="32.0")
    soil_probe(scene, field, {41302: "15.9"}, minutes_ago=61)
    run_evaluate(scene, minutes_later=0)
    alert = only_active(scene, field)
    assert alert["severity"] == "WARNING" and "中旱，参照 GB/T 32136-2015" in alert["threshold_text"]
    soil_probe(scene, field, {41302: "12.7"}, minutes_ago=0); run_evaluate(scene)
    assert only_active(scene, field)["severity"] == "CRITICAL"

def test_no_drought_line_without_texture_and_capacity_but_ph_always(scene):
    field = make_field(scene, crop="longan")
    soil_probe(scene, field, {41302: "1.0", 41304: "4.4"}, minutes_ago=61); run_evaluate(scene)
    assert [a["metric_code"] for a in active(scene, field)] == [41304]

def test_custom_item_overrides_standard_and_disabled_means_silent(scene):
    field = make_field(scene); save_profile(scene, field, texture="LOAM", capacity="32.0")
    save_items(scene, field, [{"metric_code": 41302, "enabled": False, "warn_low": "20", "sustain_minutes": 10}])
    soil_probe(scene, field, {41302: "5.0"}, minutes_ago=61); run_evaluate(scene)
    assert active(scene, field) == []
    save_items(scene, field, [{"metric_code": 41302, "enabled": True, "warn_low": "20", "sustain_minutes": 10}])
    run_evaluate(scene, minutes_later=11)
    assert only_active(scene, field)["threshold_text"].startswith("自设线：")

def test_field_settings_offer_soil_metrics_only(scene):
    field = make_field(scene)
    got = data(scene.owner.get(f"{PREFIX}/organizations/{scene.org}/units/{field}/alert-items"))
    assert sorted(i["metric_code"] for i in got["items"]) == [41301, 41302, 41303, 41304]
    assert {i["metric_code"]: i["source"] for i in got["items"]}[41304] == "STANDARD"
    error(scene.owner.put(f"{PREFIX}/organizations/{scene.org}/units/{field}/alert-items",
                          json=items_body([41206])), 422)

def test_soil_measures_checked_and_label(scene):
    field = make_field(scene); alert = open_soil_alert(scene, field)
    error(handle(scene, alert, ["AERATOR_ON"]), 422)
    assert data(handle(scene, alert, ["IRRIGATE"]))["handling"] == "HANDLED"
    assert alert_title(scene, alert) == "土壤预警"

def test_pond_alerts_unchanged(scene):
    # 同一组塘口读数，改动前后开始、升级、恢复和文字完全一样（照现有评价器测试的一个用例对照）
    assert pond_alert_trace(scene) == POND_TRACE_BEFORE
```

（`run_evaluate`、`only_active`、`active`、`save_profile`、`save_items`、`open_soil_alert`、`handle`、`alert_title`、`pond_alert_trace` 写在本测试文件里，照现有评价器测试的写法；`POND_TRACE_BEFORE` 在改代码前先跑一次记下来。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_soil_alerts_postgres.py -q`
- [ ] **Step 3: 实现。** `evaluate` 挑单元的条件加上“在用的 `FIELD`”；`_evaluate_unit` 对地块读出档案、算默认项、`merge` 后当作 `enabled` 用（“不在开启项里就关闭”的逻辑对合并后的结果判断）；`threshold_text` 按项的 `source` 加前后缀；可选指标的中文名和单位取指标目录，不写死。塘口的分支一行不改。
- [ ] **Step 4: 跑测试确认通过；再跑现有的塘口预警测试** — `uv run pytest tests/farm -q -k "alert and not insurer"`，和改前比失败数不增加。
- [ ] **Step 5: 提交** — `git commit -m "feat(alerts): 地块土壤预警（国标默认线、自设线、措施和标题）"`

---

### Task 4：基地天气预警

**Files:**
- Create: `src/huahai_iot_farm/weather_alert_rules.py`
- Modify: `src/huahai_iot_farm/ai_report_standards.py`（天气预警用的线：`RAIN_ALERT = (50, 100)`、`WIND_ALERT = (Decimal("17.2"), Decimal("24.5"))`、`HEAT_ALERT = 35`、`COLD_ALERT_MONTHS = (11, 12, 1, 2, 3)`、荔枝龙眼 5.0、圣女果 1.0 / 0.0；能复用已有常量的直接引用）、`src/huahai_iot_farm/weather_observed.py`（把近 24 小时雨量的计算提成公开函数，`summarize` 改为调用它，结果不变）、`src/huahai_iot_farm/alert_engine.py`（`evaluate` 末尾调 `weather_alert_rules.evaluate_stations`）、`src/huahai_iot_farm/alert_cases.py`（`KINDS` 加 `WEATHER`、`_visible`、`_view`、`suggestion`、`list_alerts` 按单元筛时并上所在基地的天气预警、处理时照片按基地校验、关闭原因中文）、`src/huahai_iot_farm/alert_delivery.py`（`_recipients`、`_managers` 对天气预警按基地取）、`src/huahai_iot_farm/alert_view.py`（天气四种标题）
- Test: `tests/farm/test_weather_alerts_postgres.py`

**Interfaces:**
- Consumes: Task 3 的 `alert_view.type_label`、`alert_cases.WEATHER_MEASURES`、`weather_scene`。
- Produces:
  - `weather_observed.rain_total(rows: Iterable[dict], *, now: datetime) -> tuple[Decimal | None, bool]`：近 24 小时雨量和“是否不完整”；合格读数不到 2 条时返回 `(None, …)`。
  - `weather_alert_rules.cold_line(crops: set[str], day: date) -> tuple[Decimal, list[str]] | None`：返回线和适用的作物中文名。
  - `weather_alert_rules.judge(hazard: str, rows: list[dict], *, now: datetime, line: Decimal | None = None, tomato: bool = False) -> tuple[str | None, Decimal | None, str | None]`：返回 `(动作 OPEN_WARNING / OPEN_CRITICAL / RECOVER / None, 本轮值, 文字)`，纯函数，只用来实现“数据约定 C2”的表。
  - `weather_alert_rules.evaluate_stations(tx, now: datetime, counts: dict) -> None`：counts 多 `weather_opened`、`weather_recovered`。

- [ ] **Step 1: 写失败的测试**

```python
def test_judge_table():
    now = at("2026-12-10T12:00:00+08:00")
    assert judge("WIND", rows(41104, [(3, "17.2")]), now=now)[0] == "OPEN_WARNING"
    assert judge("WIND", rows(41104, [(3, "24.5")]), now=now)[0] == "OPEN_CRITICAL"
    assert judge("WIND", rows(41104, [(25, "18.0"), (5, "9.0")]), now=now)[0] is None      # 30 分钟内还有一次到线
    assert judge("HEAT", rows(41101, [(8, "35.1"), (2, "34.9")]), now=now)[0] is None      # 不是全部到线
    assert judge("HEAT", rows(41101, [(8, "35.0"), (2, "36.2")]), now=now)[0] == "OPEN_WARNING"
    assert judge("COLD", rows(41101, [(8, "-0.1"), (2, "-0.5")]), now=now, line=Decimal("1.0"), tomato=True)[0] == "OPEN_CRITICAL"

def test_cold_line_by_crop_and_month():
    assert cold_line({"lychee", "agarwood"}, date(2026, 12, 10)) == (Decimal("5.0"), ["荔枝"])
    assert cold_line({"lychee"}, date(2026, 5, 10)) is None
    assert cold_line({"lychee", "cherry_tomato"}, date(2026, 1, 10)) == (Decimal("5.0"), ["荔枝"])   # 取最高的线
    assert cold_line({"agarwood"}, date(2026, 1, 10)) is None

def test_rain_alert_opens_escalates_recovers_once_per_base(scene):
    weather_station(scene)
    weather_rows(scene, 41117, [(600, "0.0"), (300, "30.0"), (1, "52.0")]); run_evaluate(scene)
    [alert] = weather_active(scene)
    assert alert["hazard"] == "RAIN" and alert["unit_id"] is None and alert["severity"] == "WARNING"
    weather_rows(scene, 41117, [(0, "101.0")]); run_evaluate(scene)
    assert weather_active(scene)[0]["severity"] == "CRITICAL"
    assert len(weather_active(scene)) == 1

def test_weather_visibility_follows_any_unit_in_base(scene):
    weather_station(scene); open_weather_alert(scene, "WIND")
    member = member_with(scene, ["iot.alerts.read"], units=[make_field(scene)])          # 这个基地里一块地
    outsider = member_with(scene, ["iot.alerts.read"], units=[unit_in_other_base(scene)])
    assert len(alert_list(member)) == 1 and alert_list(outsider) == []
    error(alert_detail(outsider, weather_alert_id(scene)), 404)

def test_weather_recipients_union_of_base_units(scene):
    weather_station(scene); a, b = make_field(scene), make_field(scene, name="荔枝二区")
    set_recipients(scene, a, ["甲"]); set_recipients(scene, b, ["甲", "乙"])
    assert planned_recipients(scene, open_weather_alert(scene, "HEAT")) == {"甲", "乙"}

def test_weather_measures_and_never_shown_as_device(scene):
    weather_station(scene); alert = open_weather_alert(scene, "COLD")
    error(handle(scene, alert, ["IRRIGATE"]), 422)
    assert data(handle(scene, alert, ["COLD_PROTECT"]))["handling"] == "HANDLED"
    shown = alert_detail(scene.owner, alert)
    assert shown["title"] == "低温预警" and "设备" not in json.dumps(shown, ensure_ascii=False)
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_weather_alerts_postgres.py -q`
- [ ] **Step 3: 实现。** `judge`、`cold_line` 是纯函数，先写它们；`evaluate_stations` 每个基地一个保存点（照 `evaluate` 对单元的做法：出错只跳过这个基地，计入 `failed_units`），加锁 `alert-weather:{org}:{station}`。全仓库搜一遍 `kind` 的分支（`grep -rn "\"DEVICE\"\|'DEVICE'" src/huahai_iot_farm`），凡是“不是 WATER 就当 DEVICE”的地方给 `WEATHER` 补一支，清单写进任务报告。
- [ ] **Step 4: 跑测试确认通过；再跑塘口预警和提醒的现有测试** — `uv run pytest tests/farm -q -k "alert and not insurer"`，和改前比失败数不增加。
- [ ] **Step 5: 提交** — `git commit -m "feat(alerts): 基地天气预警（暴雨、大风、高温、作物低温）"`

---

### Task 5：种植记录接口（公司侧）

**Files:**
- Create: `src/huahai_iot_farm/planting_records.py`
- Modify: `src/huahai_iot_farm/models.py`（`PlantingRecordCreate`）、`src/huahai_iot_farm/api.py`（三个路由，照 `/production/events` 那一组 :1709 的写法）
- Test: `tests/farm/test_planting_records_postgres.py`

**Interfaces:**
- Consumes: Task 2 的 `farm.planting_records`。
- Produces:
  - `planting_records.create(tx, unit_id: str, body: PlantingRecordCreate) -> dict`、`listing(tx, unit_id: str, *, cursor: str | None, limit: int, include_voided: bool) -> dict`、`void(tx, unit_id: str, record_id: str) -> dict`（返回“数据约定 B”的 `PlantingRecord` / 列表结构）。
  - `planting_records.TYPE_LABELS = {"FERTILIZE": "施肥", "IRRIGATE": "灌溉", "SPRAY": "打药", "PRUNE": "修剪", "HARVEST": "采收", "PATROL": "巡园"}`。
  - `planting_records.period_items(tx, unit_ids: list[str], left: datetime, right: datetime) -> list[dict]`（给 Task 10 用：期间内、不含作废，字段 `unit_id, record_type, occurred_at, note, material_name, material_amount`）。

- [ ] **Step 1: 写失败的测试**

```python
def test_create_list_void(scene):
    field = make_field(scene); photo = field_photo(scene, field)
    made = data(post_record(scene.owner, field, record_type="FERTILIZE", note="追肥",
                            material_name="复合肥", material_amount="25 公斤", photo_ids=[photo]))
    assert made["type_label"] == "施肥" and made["photos"] == [{"photo_id": photo}]
    assert [i["record_id"] for i in data(list_records(scene.owner, field))["items"]] == [made["record_id"]]
    data(void_record(scene.owner, field, made["record_id"]))
    assert data(list_records(scene.owner, field))["items"] == []
    assert data(list_records(scene.owner, field, include_voided=True))["items"][0]["voided"] is True

def test_same_command_id_returns_same_record(scene):
    field = make_field(scene); cid = str(uuid4())
    first = data(post_record(scene.owner, field, record_type="PATROL", client_command_id=cid))
    assert data(post_record(scene.owner, field, record_type="PATROL", client_command_id=cid)) == first

def test_rejects_bad_input(scene):
    field, other = make_field(scene), make_field(scene, name="龙眼一区")
    error(post_record(scene.owner, field, record_type="PATROL", material_name="复合肥"), 422)
    error(post_record(scene.owner, field, record_type="PATROL", occurred_at=minutes_from_now(30)), 422)
    error(post_record(scene.owner, field, record_type="PATROL", occurred_at=days_ago(31)), 422)
    error(post_record(scene.owner, field, record_type="PATROL", photo_ids=[field_photo(scene, other)]), 422)
    error(post_record(scene.owner, scene.pond, record_type="PATROL"), 422)

def test_permissions(scene):
    field = make_field(scene)
    viewer = member_with(scene, ["production.read"], units=[field])
    error(post_record(viewer, field, record_type="PATROL"), 403)
    made = data(post_record(scene.owner, field, record_type="PATROL"))
    recorder = member_with(scene, ["production.read", "production.observation"], units=[field])
    error(void_record(recorder, field, made["record_id"]), 403)    # 不是本人、也不是管理员
    stranger = member_with(scene, ["production.read", "production.observation"], units=[make_field(scene, name="沉香一区")])
    error(list_records(stranger, field), 404)
```

（`field_photo` 照现场照片测试建一张归属这块地的照片。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_planting_records_postgres.py -q`
- [ ] **Step 3: 实现。** 照片校验：同公司、当前归属的单元是本地块、状态不是 `RETRACTED`。时间校验：不晚于现在 + 5 分钟、不早于 30 天前。`recorder_name` 取 `farm.business_users.display_name`。
- [ ] **Step 4: 跑测试确认通过。**
- [ ] **Step 5: 提交** — `git commit -m "feat(planting): 地块种植记录（记、看、作废）"`

---

### Task 6：保险侧（地块预警、天气预警、种植记录、提醒）

**Files:**
- Modify: `src/huahai_iot_farm/insurer_api.py`（`UNIT_CATEGORIES["FIELD"]`）、`src/huahai_iot_farm/insurer_alerts.py`（`_fetch`、单元列表、详情放开地块和天气；天气项的 `unit_id`、`place`）、`src/huahai_iot_farm/insurer_records.py`（地块分支、塘口多 `planting: null`）、`src/huahai_iot_farm/insurer_notify.py`（`build_message` :84 对地块写“土壤预警”、对天气写天气标题和基地名）、`src/huahai_iot_farm/insurer_catalog.py`（“预警”“养殖记录”两类的说明加上地块、天气、种植记录，见设计稿 §13.5）
- Test: `tests/farm/test_insurer_field_alerts_records_postgres.py`；改 `tests/farm/test_insurer_monitor_postgres.py:144-163` 里断言地块“不可用”的地方（只改 ALERTS、RECORDS 两项）

**Interfaces:**
- Consumes: Task 3、4 的预警，Task 5 的 `planting_records`，Task 1 的 `farm.insurer_alert_enqueue`。
- Produces: “数据约定 B”保险侧的结构。

- [ ] **Step 1: 写失败的测试**

```python
def test_field_alerts_and_base_weather_visible_only_with_alerts(ins):
    field = make_field(ins); weather_station(ins)
    soil = open_soil_alert(ins, field); weather = open_weather_alert(ins, "RAIN")
    gid = grant(ins, [field], ["READINGS"])
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts").json()["data"]["available"] is False
    revoke(ins, gid); grant(ins, [field], ["ALERTS"])
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts"))["items"]
    assert {i["alert_id"] for i in got} == {soil, weather}
    item = next(i for i in got if i["alert_id"] == weather)
    assert item["unit_id"] == str(field) and item["place"].endswith("（全基地）")
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts/{weather}"))["series"] is None

def test_weather_of_other_base_not_visible(ins):
    grant(ins, [make_field(ins)], ["ALERTS"])
    other = open_weather_alert(ins, "WIND", station=other_station(ins))
    assert other not in {i["alert_id"] for i in data(ins.client.get(f"{PREFIX}/insurer/alerts"))["items"]}

def test_field_records_show_planting_without_photos_and_voided(ins):
    field = make_field(ins); grant(ins, [field], ["RECORDS"])
    kept = add_planting(ins, field, record_type="SPRAY", material_name="波尔多液", photos=2)
    add_planting(ins, field, record_type="PATROL", voided=True)
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/records"))
    assert [i["record_id"] for i in got["planting"]["items"]] == [kept]
    assert got["planting"]["items"][0]["photo_count"] == 2 and "photos" not in got["planting"]["items"][0]

def test_pond_records_unchanged_except_planting_null(ins):
    pond = ins_pond(ins); grant(ins, [pond], ["RECORDS"])
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{pond}/records"))
    assert got["planting"] is None and got["available"] is True

def test_weather_push_planned_for_insurer_with_alerts_on_base(ins):
    field = make_field(ins); weather_station(ins); grant(ins, [field], ["ALERTS"]); push_on(ins)
    alert = open_weather_alert(ins, "WIND")
    assert planned_insurer_deliveries(ins, alert) == {(str(field), "MINIAPP"), (str(field), "WECHAT_OA")}
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_insurer_field_alerts_records_postgres.py -q`
- [ ] **Step 3: 实现。** 列表和详情改用 `kind IN ("WATER","WEATHER")`；天气项挑跳转单元时只在本事务的 `tx.insurer_units`（开了 ALERTS 的）里挑。
- [ ] **Step 4: 跑测试确认通过；再跑保险侧现有测试** — `uv run pytest tests/farm -q -k insurer`，和改前比失败数不增加。
- [ ] **Step 5: 提交** — `git commit -m "feat(insurer): 保险公司看地块预警、基地天气预警和种植记录"`

---

### Task 7：后台网页（预警中心、提醒设置、保险大屏的地块）

**Files:**
- Modify: `admin-web/src/alerts/api.ts`（标题、措施按种类：`measureOptions(kind, unitType)`）、预警中心列表和详情的组件（以 `alerts/` 目录下实际的为准；天气预警显示基地名和“全基地”，不显示曲线）、提醒设置页（地块显示土壤四项，`STANDARD` 项显示“按国家标准”和 `standard_text`）、`admin-web/src/insurerScreen/model.ts`（`UNIT_CATEGORIES.FIELD` 加 ALERTS、RECORDS）、保险大屏地块面板（照塘口的预警块、记录块，记录块对地块显示种植记录列表）
- Test: 对应的 `*.test.tsx` / `*.test.ts`（每处一个最小用例）

**Interfaces:**
- Consumes: “数据约定 B”的接口。

- [ ] **Step 1: 写失败的测试**

```ts
it('天气预警只给天气措施，标题不出现“设备”', () => {
  expect(measureOptions('WEATHER', null).map((o) => o.value)).toEqual(['DRAIN', 'REINFORCE', 'COLD_PROTECT', 'HEAT_PROTECT', 'FALSE_ALARM', 'OTHER'])
  expect(alertTitle({ kind: 'WEATHER', unit_type: null, hazard: 'COLD' })).toBe('低温预警')
})
it('地块土壤预警给土壤措施，塘口不变', () => {
  expect(measureOptions('WATER', 'FIELD').map((o) => o.value)).toEqual(['IRRIGATE', 'DRAIN', 'ADJUST_PH', 'DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'])
  expect(measureOptions('WATER', 'POND')).toEqual(POND_MEASURES_BEFORE)
})
it('保险大屏的地块面板出现预警和种植记录', async () => {
  renderFieldPanel({ categories: ['ALERTS', 'RECORDS'], records: plantingFixture })
  expect(await screen.findByText('种植记录')).toBeInTheDocument()
  expect(screen.getByText('施肥')).toBeInTheDocument()
})
it('提醒设置：地块的 pH 显示“按国家标准”', async () => {
  renderUnitSettings(fieldSettingsFixture)
  expect(await screen.findByText('按国家标准')).toBeInTheDocument()
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run <改到的测试文件>`
- [ ] **Step 3: 实现。** 措施的中文名和后端 `MEASURE_LABELS` 一致。
- [ ] **Step 4: 跑测试确认通过；`npx tsc -b` 无错；`npx vitest run src/alerts src/insurerScreen` 和改前比失败数不增加。**
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 预警中心和保险大屏显示地块预警、天气预警和种植记录"`

---

### Task 8：小程序 — 公司侧（预警、提醒设置、种植记录分包）（小程序仓库）

**Files（都在小程序仓库）：**
- Modify: `miniprogram/pages/alerts/detail/index.js`、`index.wxml`（标题按种类，措施按种类，天气预警显示基地名、不显示曲线）、预警列表页（天气项显示“某某基地（全基地）”）、提醒设置的单元页（地块显示土壤四项和“按国家标准”）、`miniprogram/pages/unit/index.js` / `index.wxml`（地块详情加“预警”块和“种植记录”入口，照塘口的预警块）、`miniprogram/app.json`（新分包）
- Create: 分包 `miniprogram/planting/`：`list/index.*`（某块地的种植记录，按时间倒序，可看作废的）、`new/index.*`（选类型、时间、说明，施肥 / 打药多两格，传照片走现有现场照片的上传服务）、`shared.js`（类型名、措施名）
- Test: `miniprogram/planting/shared.test.js` 和预警页的现有测试（仓库里用的测试方式为准）

**Interfaces:**
- Consumes: “数据约定 B”的公司侧接口；Task 3/4 的措施和标题规则。

要点：
- 主包已经接近 2 MB，新页面一律放分包；上传照片复用现有服务，不复制代码进分包。照片类别用现有类别码里最贴近“现场 / 其他”的一类，任务报告里写明用的是哪个。
- 新建页提交时生成一次 `client_command_id`，网络失败重试用同一个，不会记两条。
- 作废要二次确认，文案“作废后不能恢复，保险公司和报告里都不会再显示这条记录”。

- [ ] **Step 1: 写失败的测试**

```js
test('施肥和打药才有“用了什么、用量”', () => {
  assert.equal(needsMaterial('FERTILIZE'), true)
  assert.equal(needsMaterial('SPRAY'), true)
  assert.equal(needsMaterial('PATROL'), false)
})
test('天气预警措施和标题', () => {
  assert.deepEqual(measuresFor({ kind: 'WEATHER', unit_type: null }).map((m) => m.value),
    ['DRAIN', 'REINFORCE', 'COLD_PROTECT', 'HEAT_PROTECT', 'FALSE_ALARM', 'OTHER'])
  assert.equal(titleOf({ kind: 'WATER', unit_type: 'FIELD' }), '土壤预警')
  assert.equal(titleOf({ kind: 'WATER', unit_type: 'POND' }), '水质预警')
})
test('提交体：非施肥打药不带用料', () => {
  assert.deepEqual(buildBody({ record_type: 'PATROL', material_name: '复合肥' }, CID).material_name, undefined)
})
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过；用开发者工具的“代码质量”看主包大小没有超过 2 MB；在模拟器里走一遍：地块详情 → 记一条施肥（带照片）→ 列表出现 → 作废。**
- [ ] **Step 5: 提交** — `git commit -m "feat(mini): 地块预警、天气预警和种植记录（公司侧）"`

---

### Task 9：小程序 — 保险公司看地块的预警和种植记录（小程序仓库）

**Files（都在小程序仓库）：**
- Modify: `miniprogram/insurer/shared.js`（`UNIT_CATEGORIES.FIELD` 加 `ALERTS`、`RECORDS`）、`miniprogram/insurer/unit/index.*`（地块显示预警块和种植记录块）、保险侧预警列表和详情（天气项显示 `place`，详情不画曲线）
- Test: `miniprogram/insurer/shared.test.js`（改第 471 行那条断言）及保险单元页现有测试

**Interfaces:**
- Consumes: “数据约定 B”保险侧结构。

- [ ] **Step 1: 写失败的测试**

```js
test('地块开了预警和养殖记录', () => {
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'ALERTS'), true)
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'RECORDS'), true)
})
test('种植记录一行：类型、时间、用料、几张照片', () => {
  assert.equal(plantingLine({ type_label: '打药', material_name: '波尔多液', material_amount: '2 公斤', photo_count: 3 }),
    '打药 · 波尔多液 2 公斤 · 3 张照片')
})
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过；模拟器里用保险账号看一块开了“预警”“养殖记录”的地，能看到土壤预警、基地天气预警和种植记录；关掉授权后看不到。**
- [ ] **Step 5: 提交** — `git commit -m "feat(mini/insurer): 保险公司看地块预警和种植记录"`

---

### Task 10：报告第五、七节加上地块和天气

**Files:**
- Modify: `src/huahai_iot_farm/ai_report_facts.py`（`_alerts` 加本基地的天气预警；`_alert_text` 加天气一支；删 `FIELD_NOTE`；地块的预警数照实写；新键 `planting`；`schema` 版本加一）、`src/huahai_iot_farm/ai_report_pdf.py`（第五节天气行显示“全基地”、删 `_field_notes`；第七节加“种植记录”小表；`TEMPLATE_VERSION` 改 v5）、`src/huahai_iot_farm/ai_report_llm.py`（土壤、天气预警的候选句）
- Test: `tests/farm/test_ai_report_facts.py`、`tests/farm/test_ai_report_pdf.py`（各加少量用例；文件名以仓库里实际的为准）

**Interfaces:**
- Consumes: Task 5 的 `planting_records.period_items`、Task 4 的天气预警、“数据约定 D”。

- [ ] **Step 1: 写失败的测试**

```python
def test_facts_include_field_and_weather_alerts_and_planting(report_scene):
    facts = build_facts(report_scene, categories={"ALERTS", "RECORDS", "READINGS", "WEATHER"})
    texts = [i["text"] for i in facts["alerts"]["items"]]
    assert any("暴雨" in t for t in texts) and any(i["unit"] == "全基地" for i in facts["alerts"]["items"])
    assert "field_notes" not in facts
    assert facts["planting"]["counts"]["施肥"] == 1
    assert all(i["type"] != "巡园" for i in facts["planting"]["items"])   # 作废的巡园不进报告

def test_no_alerts_category_no_weather_alerts(report_scene):
    facts = build_facts(report_scene, categories={"RECORDS", "READINGS", "WEATHER"})
    assert "alerts" not in facts

def test_pdf_v5_has_planting_table_and_no_field_note(report_scene):
    text = pdf_text(render(build_facts(report_scene, categories=ALL)))
    assert "种植记录" in text and "地块预警尚未开通" not in text
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现。** 种植记录用别名（地块A…），和其他节一致；没有种植记录写“本期无种植记录”。
- [ ] **Step 4: 跑测试确认通过；再跑报告相关的现有测试** — `uv run pytest tests/farm -q -k ai_report`，和改前比失败数不增加。用本机样例生成一份 PDF 看一眼第五、七节，截图放进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 报告的预警和农事记录两节加上地块与天气"`

---

### Task 11：部署文档、联调和验收记录

**Files:**
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`、`deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（种植记录三个路由）、`docs/operations/deploy-history.md`（只写“待发布”说明，不写线上结果）
- Create: `docs/plans/INSURER_FIELD_ALERTS_RECORDS_PHASE4_ACCEPTANCE_20261208.md`

- [ ] **Step 1: 加白名单**（照现有 `/production/events` 那几行的正则写法），并写进验收记录的“上线步骤”：执行 100、101 → 两层 nginx 各加 3 条 → 发后端 → 发网页 → 上传小程序。
- [ ] **Step 2: 全量跑一次** — `PYTHONPATH=.:src uv run --frozen --all-extras pytest tests/farm -q -p no:cacheprovider --continue-on-collection-errors`，和 main 基线（56 failed / 18 errors）对照，新增失败为 0；`cd admin-web && npx tsc -b && npx vitest run`。
- [ ] **Step 3: 本机联调**（`scripts/dev/live_test_db.sh up` + 本机后端 + 网页）：按设计稿 §14 第 4 行逐条走一遍——地块土壤越线出预警、能认领处理；基地气象越线出一条预警；种植记录能记、保险公司能看；报告两节出现地块内容；塘口预警的一条现有流程不变。结果写进验收记录。
- [ ] **Step 4: 提交** — `git commit -m "docs: 第 4 期地块预警和种植记录的白名单与验收记录"`

## 留给用户的事（上线前后）

- 确认“建造者替用户定的”第 5 条：地块的自设线由公司里能设提醒的人设（不是只有平台管理员）。
- 上线要用户单独同意：合并、执行迁移 100 / 101、两层 nginx 加白名单、发后端和网页、上传小程序。
- 天气预警要气象站在线才有用：现在线上那台气象站从 11-13 20:00 起就没再上报，要先到现场查。
- 土壤干旱的默认线要地块档案填了**土壤质地**和**田间持水量**才生效，上线后平台管理员要给地块补这两项。
