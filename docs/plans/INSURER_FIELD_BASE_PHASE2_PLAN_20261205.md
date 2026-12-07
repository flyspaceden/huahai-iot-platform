注：本计划的迁移 078–083 已于 2026-12-07 改编号为 094–099（排在已上线的 090–093 之后）

# 地块底座 第 2 期（地块登记设备、土壤读数、气象站实测、报告加上地块）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 平台管理员能在后台新建地块、填作物、给地块登记盒子和土壤探头、指定基地的气象站；养殖公司和保险公司的人在小程序和保险大屏上看到地块的土壤四项读数、设备是否在线、基地气象站七项实测；AI 分析报告里出现地块（一览、土壤监测、图 4、作物低温）。

**Architecture:** 设备登记的总闸在数据库的四个函数里（只认 `POND`），Python 和网页那一层只认“单元编号”，所以放开只需要重定义这四个函数，让它们也认 `FIELD`。作物、土壤质地、田间持水量放在一张新的“地块档案”小表里。气象站实测新做一个“只按基地读”的数据库函数，公司和保险两侧共用一个 Python 模块算七项和近 24 小时雨量。保险侧把“只有塘才有”的一个开关改成“各类单元各开哪几类”的一张表。报告部分在第 1 期的快照里加地块。

**Tech Stack:** PostgreSQL（迁移 081 / 082 / 083）、Python 3（`src/huahai_iot_farm`）、React + TypeScript + vitest（admin-web）、原生微信小程序（另一个仓库）。不加新依赖。

**Spec:** `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（2026-12-05 定稿）§3、§4、§6.3（二、四乙）、§6.4（图 4）、§7、§9.1（作物低温）、§9.2（干旱、酸碱度）、§13.1、§13.2、§13.5、§14 第 2 行。样稿 ③（小程序地块详情）、`mockups/…/FIG4.svg`。第 1 期计划：`docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md`（下面叫“一期计划”）。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。整件事是 **L2**：合并、发布、执行迁移各要用户单独同意。
- 平台基线：分支 `claude/insurer-crop-reports-20261204`。小程序基线：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261203-species` @58512fc，分支 `claude/mini-field-base-20261205`（一期的小程序分支先合回时，从合回后的位置开）。
- 两个仓库是**公开**的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实公司名。
- **地块在代码里的类型是 `FIELD`**（`farm.production_units.unit_type` 只有 `POND / COOP / FIELD / OTHER`）。不新增类型，不新增“种植公司”这种公司类型。
- 迁移放 `sql/baseline/next/081…083`，回退放 `rollback/`，写法照 077（见一期计划 Global Constraints）。重定义现有函数时**逐字继承现行定义**，只改写明的那几处，并在文件头写“已核对：这些函数在 077 之后没有被重定义过”。现行定义的位置以 `sql/baseline/live_schema_before_20261114.sql`（下面叫“基线快照”）和 `sql/baseline/next/` 里最后一次定义为准。
- **塘口的全部现有功能不变。** 每个改到塘口路径的任务都要跑一遍对应的现有塘口测试。
- 只显示真实设备上报的合格读数（来源 `DEVICE`、质量 `GOOD`）；测试发生器、人工数据不进这些页面。没有数据写“无数据”或“还没有读数”，不显示 0。
- 探头换算的氮磷钾（41307 / 41308 / 41309）**不采集、不显示**：地块读数只给 41301（土壤温度）、41302（土壤湿度）、41303（电导率）、41304（pH）。
- 保险公司看不到没授权的地块和没开的数据种类；拿不到一律 404 或“不可用”，和塘口现在的做法一致。九类数据不增加新种类。
- 时间一律北京时间。雨量显示叫“**近 24 小时雨量**”，不叫“今日雨量”。
- 界面全中文，不出现技术词。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例；`tests/farm` 全量只在最后一个任务跑一次。
- 禁止 `git stash`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。

## Review Focus

1. **放开总闸后塘口登记设备的流程变了样**：给塘口登记盒子、探头的每一步结果必须和放开前一样（Task 1 的用例）。
2. **只有地块、没有塘的基地**：必须能登记盒子、能读到气象站实测（Task 1、Task 4 的用例）。
3. **保险公司拿没授权的地块或没开的种类**：地块的读数、设备、气象站实测一律拿不到（Task 6 的用例）。
4. **气象站断了数或刚重启**：近 24 小时雨量不能算出负数，中断时要标“不完整”，不能当成 0（Task 4 的用例）。
5. **地块没填土壤质地和田间持水量**：报告只列实测湿度，不判干旱（Task 10 的用例）。

## 本期不做（都有去处）

- 氮磷钾化验值、化验单挂地块、图 5：第 3 期。
- 地块的预警、种植记录：第 4 期。本期报告第五节对地块写“地块预警尚未开通”。
- 公司大屏的地块画面：第 5 期（`farm.screen_pond_current_channels`、`screen_ponds.py` 本期不动）。
- 地块的 AI 分析（现有的是水质分析，只给塘）。
- 首页指标的自定义：地块卡片固定显示土壤四项，本期不做“地块指标设置”页面。

## 查实的现状（2026-12-05，@ee7c622）

1. 设备登记总闸：`farm.pond_admin_unit(selected_unit uuid, actor uuid)`（基线快照 `:24416`，条件 `u.unit_type='POND'`）。直接带同样条件的还有 `admin_rpc.pond_options(station uuid, action text)`（`:10642`，返回的每一项没有 `unit_type`）、`farm.pond_point_options(selected_unit uuid, selected_at timestamptz)`（`:24885`）、`farm.pond_gateway_relations(selected_unit uuid, selected_at timestamptz)`（`:24622`）。其余约 35 个函数（`admin_rpc.require_pond`、各 `*_for_pond`）都经过它，自己不看类型，也没有“必须是水”的假设。`sql/baseline/next/` 里没有重定义过这四个。
2. Python 后台（`pond_request_context.py:26`、`gateway_onboarding.py`、`sensor_config_api.py` 等）只要求带 `unit_id`，不看类型。网页的选塘组件是 `admin-web/src/AdminPondContext.tsx`（`AdminPondScope`，调 `GET /ponds`），文字写死“塘口”。
3. 归属和读数不看类型：`farm.collection_pond_assignment`、`farm.iot_unit_telemetry`、`farm.overview_iot`、`farm.can_read_unit`。
4. 后台网页**没有新建地块的表单**：`admin-web/src/FarmUnitRegistry.tsx` 只列、只建 `POND`。接口 `POST /organizations/{org}/units` 能建 `FIELD`（`models.py:301 UnitCreate`）。`PATCH /units/{id}` 对地块只能改名和状态（`unit_profiles.py:125`）。
5. 单元上没有作物字段。病虫害知识库的四个作物编码是 `lychee`、`longan`、`cherry_tomato`、`agarwood`（`src/huahai_iot_admin/species_knowledge.py:15`）。
6. 首页概览 `overview.py`：指标是全公司一份（默认水质四项，`:29`），地块卡片现在是四个“未接入”。
7. 保险侧：`insurer_api.py:82` 的 `pond_only`；用在 `insurer_monitor.py:216/226/235`、`insurer_alerts.py:97/123`、`insurer_records.py:136`、`insurer_media.py:208`（另 `:109` 写死）、`insurer_insight.py:62`、`insurer_home.py:32/120`。现有测试断言地块“不可用”：`tests/farm/test_insurer_monitor_postgres.py:144-163`。
8. 气象站：配置表 `farm.alert_weather_sources`（`observed_point_ids` 是 `iot.measurement_points.point_id`）；读写接口 `GET / PUT /stations/{id}/weather-sources`（`api.py:289/293`，`alert_weather.SourceSave`）还在用，但**网页和小程序都没有入口**。读实测的现有函数都要传一口塘（`alert_weather_observed.py:22` 写死 `POND`）。只按基地读、但绑定报告任务的写法在 `sql/postgresql/farm/110_*.sql:223 farm.quality_report_weather_rows`。
9. 保险公司的“天气”`GET /insurer/units/{id}/weather`（`insurer_insight.py:91`）现在只有腾讯的实时天气和预报，不看塘还是地块。
10. 读数新旧的现有规则：`device_board.py:31-46`，`DELAYED_AFTER` 30 分钟、`OFFLINE_AFTER` 6 小时。
11. 保险大屏：`admin-web/src/insurerScreen/model.ts:24/48-51`、`InsurerPondPanel.tsx:176`（“暂时只有档案”）。
12. 小程序：地块类型同样是 `FIELD`。`insurer/shared.js:9 POND_ONLY`、`insurer/unit/index.js:37`、`insurer/home/view.js:30`（“地块的读数暂未接入”）；公司侧 `pages/unit/index.js:27`、`index.wxml:43`；`services/overview.js:4` 只有四个水质指标名。曲线用自带组件 `hh-sparkline`。
13. 保险授权只认 `business_type='AQUACULTURE'` 的公司（070:157 等）。线上三个种植基地都挂在这种公司下面，不挡路，本期不改。

## 数据约定（所有任务共用）

### A. 数据库（081 / 082 / 083）

- **081**
  - 表 `farm.field_profiles(organization_id, unit_id, crop_code, crop_name, soil_texture, field_capacity_pct, version bigint, updated_by, updated_at)`，主键 `(organization_id, unit_id)`，外键到 `farm.production_units`。`crop_code` 只能是 `lychee / longan / cherry_tomato / agarwood / other`；`crop_name` 1–40 字（前四种由程序填成中文名，`other` 由人填）；`soil_texture` 可空，只能是 `SAND / LOAM / CLAY`；`field_capacity_pct numeric(5,2)` 可空，大于 0、不超过 100（按**体积含水率**填）。只追加的 `farm.field_profile_events(event_id bigserial, organization_id, unit_id, version, before_value jsonb, after_value jsonb, actor, created_at)`。两张表的行级安全、属主、授权照 `farm.unit_profile_revisions` 那一类公司内表的写法。
  - 四个函数放开到 `u.unit_type IN ('POND','FIELD')`；`farm.pond_admin_unit` 和 `admin_rpc.pond_options` 的返回里多一个 `unit_type`。函数名不改。
- **082**：`farm.station_weather_rows(selected_station uuid, since_ms bigint, until_ms bigint) RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamptz, frozen jsonb, provenance jsonb, source_context jsonb)`。函数体照 110:223 `farm.quality_report_weather_rows` 的现行定义，改三处：① 去掉报告任务和租约的检查，换成“调用人能读这个基地里至少一个在用单元（`farm.can_read_unit`）”，不能读报 `HUAI_REASON:RESOURCE_NOT_FOUND`；② 测点取 `farm.alert_weather_sources` 的当前行（不按版本），没有配置或测点为空时返回空；③ 去掉截止时间，一次最多 8 天、最多 12000 行。属主和授权照原函数（只授 `huahai_farm_runtime`）。（2026-12-05 执行时补：加第 4 个参数 `metric_codes integer[] DEFAULT NULL`，在 12000 行上限之前只留点名的指标；气象实测分两次取——雨量 41117 取 24 小时、其余六项取 6 小时，避免读数多时雨量被截断。）
- **083**（要等一期的 079 和本期的 081）：重定义 `farm.ai_report_grants`、`farm.ai_report_enqueue`、`farm.ai_report_context`：“至少有一口在用的塘”改成“至少有一个在用的塘或地块”；`ai_report_context` 的 `units` 每项多 `unit_type`、`crop_code`、`crop_name`、`soil_texture`、`field_capacity_pct`（塘口后四项为 `null`）。`farm.ai_report_channel_rows` 的单元范围跟着 `ai_report_context` 走，不用改。

### B. 接口

农事侧（前缀 `/api/iot/farm/v1`，`ORG = /organizations/{organization_id}`）

- `GET ORG/units/{unit_id}/field-profile` → `{unit_id, crop_code, crop_name, soil_texture, field_capacity_pct, version}`；没填过时各项 `null`、`version` 为 0。要 `structure.unit.read`。
- `PUT ORG/units/{unit_id}/field-profile`，请求体 `{client_command_id, expected_version, crop_code, crop_name?, soil_texture?, field_capacity_pct?}` → 同上。要 `structure.unit.update`；单元不是 `FIELD` 报 422。
- `GET ORG/stations/{station_id}/weather-observed` → 下面的“气象实测”结构。要 `iot.weather.read`。
- `GET ORG/overview`：每个单元的 `telemetry.items` 按单元类型取指标（地块固定土壤四项）；最外层多一个 `field_metric_codes: [41302, 41301, 41303, 41304]`。
- `GET /insurer/units/{unit_id}`：多一个 `crop: {code, name} | null`。
- `GET /insurer/units/{unit_id}/readings`、`/readings/series`、`/devices`：地块可用；地块的读数只含土壤四项。
- `GET /insurer/units/{unit_id}/weather`：多一个 `observed` 键（“气象实测”结构，没配气象站时 `configured: false`）。
- `GET /insurer/home`：地块也有 `readings`、`offline`、`status`。
- 不新增 `/insurer/` 路由。

**气象实测结构**（公司和保险两侧相同）

```json
{
  "configured": true,
  "station_name": "…",
  "items": [
    {"code": "air_temp", "label": "气温", "value_text": "23.4", "unit": "℃", "observed_at": "2026-12-05T14:59:30+08:00", "state": "AVAILABLE"},
    {"code": "humidity", "label": "相对湿度", "value_text": "71", "unit": "%RH", "observed_at": "…", "state": "AVAILABLE"},
    {"code": "pressure", "label": "气压", "value_text": null, "unit": "hPa", "observed_at": null, "state": "NO_DATA"},
    {"code": "wind_speed", "label": "风速", "value_text": "2.1", "unit": "m/s", "observed_at": "…", "state": "STALE"},
    {"code": "wind_dir", "label": "风向", "value_text": "东北", "unit": null, "observed_at": "…", "state": "AVAILABLE"},
    {"code": "rain_24h", "label": "近 24 小时雨量", "value_text": "12.6", "unit": "mm", "observed_at": "…", "state": "AVAILABLE", "incomplete": false},
    {"code": "light", "label": "光照", "value_text": "38200", "unit": "lux", "observed_at": "…", "state": "AVAILABLE"}
  ]
}
```

- 七项的顺序固定；单位以 `src/huahai_iot/metrics.py` 里登记的为准。指标编码：气温 41101、相对湿度 41102、气压 41103、风速 41104、光照 41105、风向 41115、雨量 41117。
- `state`：最新一条合格读数在 30 分钟以内 `AVAILABLE`；30 分钟到 6 小时 `STALE`（照样给值和时间）；6 小时内没有 `NO_DATA`（`value_text` 为 `null`）。两个时长用 `device_board.DELAYED_AFTER`、`OFFLINE_AFTER`。
- 风向：角度换成 16 方位的中文（北、北东北、东北、东东北、东……），北为 0°，每方位 22.5°。
- 近 24 小时雨量：取过去 24 小时的累计读数，用一期的 `ai_report_rain.RainCounter` 算 `total`；窗口里有超过 1 小时的中断时 `incomplete: true`；24 小时内合格读数不到 2 条时 `NO_DATA`。
- `configured: false` 时 `items` 为 `[]`。

### C. 保险侧“各类单元开哪几类”

`insurer_api.py` 里：

```python
UNIT_CATEGORIES = {
    "POND": frozenset({"READINGS", "DEVICES", "ALERTS", "AI", "RECORDS", "DOCUMENTS"}),
    "FIELD": frozenset({"READINGS", "DEVICES"}),   # 第 3 期加 DOCUMENTS，第 4 期加 ALERTS、RECORDS
}
def supports(self, tx, category: str) -> bool: ...   # 取代 pond_only
```

`PROFILE`、`PHOTOS`、`WEATHER` 对所有单元一直可用，不进这张表。小程序和保险大屏各有一份同样内容的表。

### D. 报告快照（在一期“数据约定 B”上加，`schema` 改成 `"ai-report-facts-v2"`）

- `units[]` 每项多 `type`（`POND` / `FIELD`）；地块的 `species` 放作物名；别名塘口用“塘口A…”，地块用“地块A…”。
- 新键 `soil`（授权没开 `READINGS` 时不出现；基地没有地块时不出现；有地块但没数据时为 `null`）：

```json
"soil": {
  "units": [{"key": "f1", "valid_days": 30,
    "temp": {"mean": "21.3", "min": "17.8", "max": "24.9"},
    "humidity": {"mean": "24.6", "min": "18.2", "max": "31.5"},
    "ec": {"mean": "0.42", "min": "0.35", "max": "0.55"},
    "ph": {"mean": "5.8", "min": "5.6", "max": "6.0", "band": "无酸化或碱化"},
    "drought": {"days": {"轻旱": 3, "中旱": 0, "重旱": 0, "特旱": 0}, "texture": "壤土", "capacity": "32.0"}}],
  "days": ["2026-11-17"],
  "humidity_daily_mean": {"f1": ["24.1"]},
  "rain_days": [false]
}
```

- `drought` 在地块没填土壤质地或田间持水量时为 `null`。
- `weather.hazards` 里多出作物低温的条目，例如 `{"day": "2026-12-11", "label": "达到荔枝寒害临界温度", "text": "日最低气温 4.6 ℃", "standard": "QX/T 258-2015"}`。
- 新键 `field_notes: ["地块预警尚未开通"]`（基地有地块时）。
- 一期已经生成的 `v1` 快照不重算、不重画（PDF 是定稿）。

### E. 测试代码里的简写和帮手

- `PREFIX` = `/api/iot/farm/v1`；`data(response)`、`error(response, status)` 用 `tests/farm/people_scene.py` 现成的。
- 公司侧测试里的 `scene.owner`、`scene.org`、`scene.pond`、`scene.station` 是简写，分别指 `scene.client("超管")`（先 `scene.person("超管", "COMPANY_ADMIN", …)`，照 `insurer_scene.py:64` 的写法）、`str(scene.ids.org)`、`scene.ids.units["east"][0]`、`scene.ids.east`。保险侧测试用现成的 `ins`（`ins.client` 是保险人员，`ins.farm` 是公司超管）和 `grant(ins, units, categories)`（返回授权编号）、`revoke(ins, grant_id)`。
- 新文件 `tests/farm/field_scene.py`（Task 3 建，后面的任务和三期复用）：
  - `make_field(scene_or_ins, *, name="荔枝一区", station=None, crop=None) -> str`：用属主连接往 `farm.production_units` 插一行 `unit_type='FIELD'`（照 `people_scene.py:83` 那一句；默认放在东平基地）；给了 `crop` 就再写一行 `farm.field_profiles`。
  - `soil_probe(ins, unit, values: dict[int, str], *, minutes_ago=5)`（Task 6 加）：给这个单元灌读数，照 `test_insurer_monitor_postgres.py:24 _probe` 的写法。
- 迁移测试（Task 1、2、10）里的 `tx`、`run_migration`、`call`、`make_station`、`make_unit(tx, unit_type, station=…)`、`as_platform`、`add_field`：照 `tests/farm` 里现有迁移测试的写法，写在第一个用到它的测试文件里；`reportable_grant`、`claimed_job`、`as_task` 是一期计划 Task 8 的帮手。

## 任务总览与并行

| 批 | 任务 | 说明 |
|---|---|---|
| 一 | T1 迁移 081、T2 迁移 082 | 可同时 |
| 二 | T3 地块档案接口和首页概览（要 T1）；T4 气象实测模块和公司接口（要 T2，**还要一期的 Task 2、3 两个纯函数模块合回**） | 可同时 |
| 三 | T5 后台网页（要 T1、T3）；T6 保险侧接口（要 T3、T4）；T8 小程序公司侧（要 T3、T4 的接口约定） | 可同时 |
| 四 | T7 保险大屏（要 T6）；T9 小程序保险侧（要 T6 的接口约定） | 可同时 |
| 五 | T10 报告加上地块（**要一期全部合回**，再加 T1、T3）；T11 部署文档和联调 | 先 T10 后 T11 |

T1–T9 不依赖一期的报告部分（只有 T4 借用一期的两个纯函数模块），可以和一期同时做。T10 等一期合回后再做；一期没合回时，T11 先只做底座部分的联调，T10 做完后补一次。

---

### Task 1：迁移 081（地块档案表、放开设备登记总闸）

**Files:**
- Create: `sql/baseline/next/081_field_device_context.sql`、`sql/baseline/next/rollback/081_field_device_context_down.sql`
- Test: `tests/farm/test_field_081_postgres.py`（事务内执行迁移、最后回滚，照 `tests/farm/test_insurer_077_postgres.py` 的 `_tx()`）

**Interfaces:**
- Produces: “数据约定 A”的 081 部分。

要点：
- 开头检查 077 已执行。**不检查 078–080**（这样和一期谁先上线都行；文件头写明）。回退开头检查 083 没有执行。
- 四个函数逐字继承基线快照里的现行定义，只把 `u.unit_type='POND'` 换成 `u.unit_type IN ('POND','FIELD')`；`pond_admin_unit` 的返回加 `'unit_type',item.unit_type`；`pond_options` 因为取的是 `pond_admin_unit` 的结果，自然带上。属主和授权照原样重设一遍。回退脚本恢复成原定义，并在有地块已经登记了盒子时拒绝回退（提示先把盒子移走）。
- `field_profiles` 加一个触发器：单元不是 `FIELD` 时拒绝写入。

- [ ] **Step 1: 写失败的测试**

```python
def test_field_can_pass_the_device_gate_and_pond_is_unchanged(tx):
    pond, field = make_unit(tx, "POND"), make_unit(tx, "FIELD")
    before = call(tx, "farm.pond_admin_unit", pond, ADMIN)
    assert call(tx, "farm.pond_admin_unit", field, ADMIN) is None            # 迁移前不认地块
    run_migration(tx, "081_field_device_context.sql")
    after = call(tx, "farm.pond_admin_unit", pond, ADMIN)
    assert {k: v for k, v in after.items() if k != "unit_type"} == before and after["unit_type"] == "POND"
    assert call(tx, "farm.pond_admin_unit", field, ADMIN)["unit_type"] == "FIELD"
    assert call(tx, "farm.pond_admin_unit", make_unit(tx, "COOP"), ADMIN) is None

def test_station_with_only_fields_lists_them_for_onboarding(tx):
    run_migration(tx, "081_field_device_context.sql")
    station = make_station(tx); field = make_unit(tx, "FIELD", station=station)
    as_platform(tx)
    items = call(tx, "admin_rpc.pond_options", station, "gateway.create")["items"]
    assert [(i["unit_id"], i["unit_type"]) for i in items] == [(str(field), "FIELD")]

def test_gateway_onboarding_for_a_field(tx):
    run_migration(tx, "081_field_device_context.sql")
    station = make_station(tx); field = make_unit(tx, "FIELD", station=station); as_platform(tx)
    made = call(tx, "admin_rpc.gateway_onboarding_create_for_pond", station, field, "地块盒子", "", SERIAL, KEY_HASH, TRACE)
    assert made is not None
    assert tx.execute("SELECT unit_id FROM farm.gateway_pond_targets WHERE unit_id=%s", (field,)).fetchone()

def test_field_profile_only_for_fields_and_rollback(tx):
    run_migration(tx, "081_field_device_context.sql")
    with pytest.raises(Exception):
        insert_profile(tx, make_unit(tx, "POND"), crop_code="lychee", crop_name="荔枝")
    insert_profile(tx, make_unit(tx, "FIELD"), crop_code="lychee", crop_name="荔枝")
    run_migration(tx, "rollback/081_field_device_context_down.sql")
    assert call(tx, "farm.pond_admin_unit", make_unit(tx, "FIELD"), ADMIN) is None
```

（`make_unit`、`make_station`、`as_platform` 等复用 `tests/farm/test_initial_gateway_onboarding_postgres.py` 的建场景写法；没有的在本测试文件里补。）

- [ ] **Step 2: 跑测试确认失败** — 先 `scripts/dev/live_test_db.sh up`，再 `uv run pytest tests/farm/test_field_081_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；再跑塘口登记的现有测试** — `uv run pytest tests/farm/test_initial_gateway_onboarding_postgres.py tests/farm/test_pond_crossbase_selector_postgres.py tests/farm/test_device_create_permissions_postgres.py tests/farm/test_collection_postgres.py -q`，预期全部通过。手工演练迁移 → 回退 → 迁移，输出写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 081 地块档案表，设备登记放开到地块"`

---

### Task 2：迁移 082（按基地读气象站读数）

**Files:**
- Create: `sql/baseline/next/082_station_weather_rows.sql`、`sql/baseline/next/rollback/082_station_weather_rows_down.sql`
- Test: `tests/farm/test_station_weather_082_postgres.py`

**Interfaces:**
- Produces: `farm.station_weather_rows(selected_station, since_ms, until_ms)`（见“数据约定 A”）。

要点：开头检查 077 已执行；只新增一个函数，回退只删它。行的筛选条件（指标白名单、配置版本对齐、`state='STORED'`）逐字照 110:223。

- [ ] **Step 1: 写失败的测试**

```python
def test_rows_for_a_station_that_has_only_fields(scene):
    station, field = field_only_station(scene)                      # 没有塘
    point = weather_point(scene, station, readings={41101: ["23.4"], 41117: ["1.2", "1.5"]})
    set_weather_source(scene, station, [point])
    as_member(scene, can_read=[field])
    rows = call_rows(scene, "farm.station_weather_rows", station, MS(-3600), MS(0))
    assert sorted({r["frozen"]["metric_code"] for r in rows}) == ["41101", "41117"]

def test_nothing_without_configuration_and_404_without_any_readable_unit(scene):
    station, field = field_only_station(scene)
    as_member(scene, can_read=[field])
    assert call_rows(scene, "farm.station_weather_rows", station, MS(-3600), MS(0)) == []
    as_member(scene, can_read=[])
    with pytest.raises(Exception, match="RESOURCE_NOT_FOUND"):
        call_rows(scene, "farm.station_weather_rows", station, MS(-3600), MS(0))

def test_window_is_capped(scene):
    station, field = field_only_station(scene); as_member(scene, can_read=[field])
    with pytest.raises(Exception, match="VALIDATION_FAILED"):
        call_rows(scene, "farm.station_weather_rows", station, MS(-9 * 86400), MS(0))
```

（写读数的辅助函数复用 `tests/farm/test_koi_fast_series_045_postgres.py` 的 `gateway`、`store`，照 `tests/farm/test_insurer_monitor_postgres.py:24 _probe` 的写法。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_station_weather_082_postgres.py -q`
- [ ] **Step 3: 写迁移和回退。**
- [ ] **Step 4: 跑测试确认通过；手工演练迁移 → 回退 → 迁移。**
- [ ] **Step 5: 提交** — `git commit -m "feat(sql): 082 按基地读气象站读数"`

---

### Task 3：地块档案接口和首页概览

**Files:**
- Create: `src/huahai_iot_farm/field_profiles.py`
- Modify: `src/huahai_iot_farm/api.py`（在 `:762` 单元详情路由旁边加两条路由）、`src/huahai_iot_farm/unit_profiles.py:29,125`（面积塘和地块都能改，编号仍只给塘）、`src/huahai_iot_farm/overview.py:29,455-535`、`src/huahai_iot_farm/permissions.py`（`route_permission` 给新路由）、`deploy/farm/nginx-farm-route-map.conf.example`
- Test: `tests/farm/test_field_profiles_postgres.py`、`tests/farm/test_overview.py`（补一条）

**Interfaces:**
- Consumes: Task 1 的表。
- Produces:
  - `field_profiles.CROPS = {"lychee": "荔枝", "longan": "龙眼", "cherry_tomato": "圣女果", "agarwood": "沉香"}`、`TEXTURES = {"SAND": "砂土", "LOAM": "壤土", "CLAY": "黏土"}`
  - `class FieldProfileSave(m.Command)`：`expected_version: int`、`crop_code: Literal[…五种]`、`crop_name: str | None`、`soil_texture: Literal[…] | None`、`field_capacity_pct: Decimal | None`；`crop_code == "other"` 时 `crop_name` 必填，其余四种 `crop_name` 由程序填。
  - `read(tx, unit_id) -> dict`、`save(tx, unit_id, body) -> dict`、`crop_of(tx, unit_id) -> dict | None`（给保险侧用，返回 `{code, name}`）
  - `overview.FIELD_METRICS = [41302, 41301, 41303, 41304]`
  - 两条路由和概览返回的改动见“数据约定 B”。

要点：
- `save`：`tx.resource("unit", unit_id)` 之后确认是 `FIELD`；版本不符 409；用 `tx.command("field-profile:<unit_id>")` 做幂等（照 `unit_profiles.patch`）；每次保存写一条 `field_profile_events`。
- `overview.read`：向 `farm.overview_iot` 查的指标 = 公司设置的指标 ∪（这一页有地块时的）`FIELD_METRICS`；组装每个单元时，塘和其它类型用公司设置的指标，地块用 `FIELD_METRICS`（占位的“未接入”也按各自的指标补）。塘口卡片的结果必须和现在一样。

- [ ] **Step 1: 写失败的测试**

```python
def test_save_and_read_a_field_profile(scene):
    field = make_field(scene)
    url = f"{PREFIX}/organizations/{scene.org}/units/{field}/field-profile"
    assert data(scene.owner.get(url)) == {"unit_id": str(field), "crop_code": None, "crop_name": None,
                                          "soil_texture": None, "field_capacity_pct": None, "version": 0}
    body = {"client_command_id": str(uuid4()), "expected_version": 0, "crop_code": "lychee",
            "soil_texture": "LOAM", "field_capacity_pct": "32.0"}
    saved = data(scene.owner.put(url, json=body))
    assert (saved["crop_name"], saved["version"]) == ("荔枝", 1)
    assert scene.owner.put(url, json={**body, "client_command_id": str(uuid4())}).status_code == 409   # 版本旧了

def test_only_fields_and_only_with_permission(scene):
    body = {"client_command_id": str(uuid4()), "expected_version": 0, "crop_code": "longan"}
    assert scene.owner.put(f"{PREFIX}/organizations/{scene.org}/units/{scene.pond}/field-profile", json=body).status_code == 422
    field = make_field(scene)
    assert scene.worker.put(f"{PREFIX}/organizations/{scene.org}/units/{field}/field-profile", json=body).status_code == 403

def test_overview_gives_soil_metrics_to_fields_and_keeps_ponds():      # tests/farm/test_overview.py，假 tx
    result = overview.read(FakeTx(units=[POND, FIELD], readings=[soil(FIELD, 41302, "24.6"), water(POND, 41206, "6.5")]),
                           iot_enabled=True, now=NOW)
    by = {u["unit_type"]: [i["metric_code"] for i in u["telemetry"]["items"]] for u in result["units"]["items"]}
    assert by == {"POND": [41206, 41201, 41202, 41207], "FIELD": [41302, 41301, 41303, 41304]}
    assert result["field_metric_codes"] == [41302, 41301, 41303, 41304]
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_field_profiles_postgres.py tests/farm/test_overview.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试** — 上面那条，加 `uv run pytest tests/farm/test_overview_postgres.py tests/farm/test_unit_profiles.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(farm): 地块档案（作物、土壤质地），首页地块卡片显示土壤四项"`

---

### Task 4：气象站实测（公司接口）

**Files:**
- Create: `src/huahai_iot_farm/weather_observed.py`
- Modify: `src/huahai_iot_farm/api.py`（在 `:248` 基地天气路由旁边加一条）、`src/huahai_iot_farm/permissions.py`、`deploy/farm/nginx-farm-route-map.conf.example`
- Test: `tests/farm/test_weather_observed.py`（假 tx）、`tests/farm/test_weather_observed_postgres.py`（一条）

**Interfaces:**
- Consumes: Task 2 `farm.station_weather_rows`；一期 Task 2 `ai_report_rain.RainCounter`、`GAP_SECONDS`；一期 Task 3 `ai_report_stats.accept_weather`。
- Produces:
  - `ITEMS = (("air_temp", 41101), ("humidity", 41102), ("pressure", 41103), ("wind_speed", 41104), ("wind_dir", 41115), ("rain_24h", 41117), ("light", 41105))`
  - `direction_text(degrees: Decimal) -> str`
  - `summarize(rows: Iterable[dict], *, now: datetime) -> list[dict]`（纯函数，返回七项）
  - `read(tx, station_id, *, now=None) -> dict`（“气象实测”结构）

要点：`read` 先 `tx.require("iot.weather.read")` 和 `tx.resource("station", station_id)`；基地没有配置气象站测点时直接返回 `{"configured": False, "station_name": …, "items": []}`；否则调一次 `farm.station_weather_rows`（过去 24 小时）。数值显示：雨量 1 位小数，其余按读数原样的十进制字符串（照 `alert_settings._num`）。标签和单位从 `huahai_iot.metrics` 取，雨量那一项的标签固定“近 24 小时雨量”。

- [ ] **Step 1: 写失败的测试**

```python
NOW = datetime(2026, 12, 5, 15, 0, tzinfo=LOCAL)
row = lambda code, value, minutes_ago: weather_row(code, value, NOW - timedelta(minutes=minutes_ago))

def test_seven_items_in_fixed_order_with_states():
    rows = [row(41101, "23.4", 1), row(41104, "2.1", 90), row(41115, "47", 1),
            row(41117, "3.0", 600), row(41117, "9.3", 300), row(41117, "15.6", 1)]
    items = summarize(rows, now=NOW)
    assert [i["code"] for i in items] == ["air_temp", "humidity", "pressure", "wind_speed", "wind_dir", "rain_24h", "light"]
    by = {i["code"]: i for i in items}
    assert (by["air_temp"]["value_text"], by["air_temp"]["state"]) == ("23.4", "AVAILABLE")
    assert by["wind_speed"]["state"] == "STALE" and by["humidity"]["state"] == "NO_DATA"
    assert by["wind_dir"]["value_text"] == "东北"
    assert (by["rain_24h"]["label"], by["rain_24h"]["value_text"], by["rain_24h"]["incomplete"]) == ("近 24 小时雨量", "12.6", True)

def test_counter_reset_is_never_negative_and_one_reading_is_no_data():
    rows = [row(41117, "8.4", 50), row(41117, "0.0", 40), row(41117, "0.6", 1)]
    assert {i["code"]: i for i in summarize(rows, now=NOW)}["rain_24h"]["value_text"] == "0.6"
    assert {i["code"]: i for i in summarize([row(41117, "8.4", 5)], now=NOW)}["rain_24h"]["state"] == "NO_DATA"

def test_bad_or_test_readings_are_ignored():
    rows = [weather_row(41101, "99", NOW, quality="BAD"), weather_row(41101, "88", NOW, source_type="TEST_GENERATOR")]
    assert {i["code"]: i for i in summarize(rows, now=NOW)}["air_temp"]["state"] == "NO_DATA"

def test_direction_text():
    assert [direction_text(Decimal(d)) for d in ("0", "22.5", "349", "180")] == ["北", "北东北", "北", "南"]
```

（第一个用例里雨量 3.0 → 9.3 → 15.6 相隔 5 小时，属于中断，所以 `incomplete` 为真；合计 12.6。）

Postgres 那一条：只有地块的基地配了气象站后，成员能从 `GET …/stations/{id}/weather-observed` 读到 `configured: true` 和气温；没有 `iot.weather.read` 的人 403。

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_weather_observed.py tests/farm/test_weather_observed_postgres.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过**，加 `uv run pytest tests/farm/test_weather.py tests/farm/test_alert_weather_observed.py -q`。
- [ ] **Step 5: 提交** — `git commit -m "feat(farm): 基地气象站实测七项和近 24 小时雨量"`

---

### Task 5：后台网页（新建地块、作物、选“塘口或地块”、指定气象站）

**Files:**
- Create: `admin-web/src/FarmFieldRegistry.tsx`、`admin-web/src/FarmFieldRegistry.test.tsx`、`admin-web/src/StationWeatherSources.tsx`、`admin-web/src/StationWeatherSources.test.tsx`
- Modify: `admin-web/src/FarmWorkspace.tsx`（“基地与生产单元”标签里，在 `FarmUnitRegistry` 下面放 `FarmFieldRegistry` 和 `StationWeatherSources`）、`admin-web/src/AdminPondContext.tsx`（`AdminPond` 加 `unit_type`；下拉的标签和提示文字）、`admin-web/src/deviceBoard/InstallWizard.tsx:22`、`admin-web/src/deviceBoard/AddProbeGuide.tsx:36`、`admin-web/src/deviceBoard/BoxMoveDialog.tsx:260`、`admin-web/src/deviceBoard/SensorMoveDialog.tsx:134`（只改文字）、`admin-web/src/AdminPondContext.test.tsx`

**Interfaces:**
- Consumes: `POST ORG/units`（`unit_type: "FIELD"`）、`PATCH ORG/units/{id}`、`GET / PUT ORG/units/{id}/field-profile`、`GET / PUT ORG/stations/{id}/weather-sources`（请求体 `alert_weather.SourceSave`：`client_command_id, expected_version, provider, observed_point_ids, reason`；保存时 `provider` 原样带回读到的值）、`GET /ponds`（每项多 `unit_type`）。

界面和文字：
- **地块**（标题“地块”）：列表列出名称、作物、面积、状态；“新建地块”表单：名称（必填）、管理组（必填）、面积和单位、作物（下拉：荔枝 / 龙眼 / 圣女果 / 沉香 / 其他；选“其他”时出现“作物名称”）、土壤质地（下拉：不填 / 砂土 / 壤土 / 黏土）、田间持水量（数字框，说明“按体积含水率填，单位 %。填了土壤质地和这一项，报告才会按国家标准判定干旱。”）。保存 = 先建单元，再存地块档案；第二步失败时提示“地块已建好，作物还没保存，请在列表里点这个地块再保存一次。”
- **选塘的地方**：下拉标签“塘口或地块”，选项前面带类型（“塘口 · 1 号塘”“地块 · 荔枝一区”）；空的时候“这个基地还没有塘口或地块”；按钮“重新读取”。安装向导第一步“选择塘口或地块”，搬盒子“装到哪口塘或哪块地”。
- **基地气象站**（标题“基地气象站”）：选基地 → 列出可选的测点（来自 `point_options`）打勾 → 填原因 → 保存。说明文字：“气象站属于整个基地，这个基地的塘口和地块共用它的读数。测点要先在设备登记里接好，并且最近 7 天报过气象读数，才会出现在这里。”没有可选测点时：“这个基地还没有报过气象读数的测点。”
- 气象站的盒子在没有塘的基地怎么登记：和别的盒子一样走安装向导，选这个基地的任意一个地块；登记好以后到“基地气象站”里把它的测点勾上。在“基地气象站”的说明下面加这一句。

- [ ] **Step 1: 写失败的测试**

```tsx
it('新建地块：先建单元再存作物', async () => {
  const calls = mockClient({ 'POST /units': FIELD_UNIT, 'PUT /units/f1/field-profile': PROFILE })
  render(<FarmFieldRegistry {...props} />)
  await user.click(await screen.findByRole('button', { name: '新建地块' }))
  await user.type(screen.getByLabelText('地块名称'), '荔枝一区')
  await user.selectOptions(screen.getByLabelText('管理组'), 'g1')
  await user.selectOptions(screen.getByLabelText('作物'), 'lychee')
  await user.click(screen.getByRole('button', { name: '保存' }))
  expect(calls.map(c => c.key)).toEqual(['POST /units', 'PUT /units/f1/field-profile'])
  expect(calls[0].body).toMatchObject({ unit_type: 'FIELD', name: '荔枝一区' })
  expect(await screen.findByText('荔枝')).toBeInTheDocument()
})

it('选塘的下拉也列出地块，并带类型', async () => {
  mockPonds([{ ...POND, unit_type: 'POND', name: '1 号塘' }, { ...POND, unit_id: FIELD_ID, unit_type: 'FIELD', name: '荔枝一区' }])
  renderScope({ operation: 'gateway_create' })
  const select = await screen.findByLabelText('当前塘口或地块')
  expect(within(select).getByRole('option', { name: '地块 · 荔枝一区' })).toBeInTheDocument()
})

it('指定基地气象站：勾测点、填原因、保存时带回原来的天气来源', async () => {
  const calls = mockClient({ 'GET /stations/s1/weather-sources': SOURCES, 'PUT /stations/s1/weather-sources': SAVED })
  render(<StationWeatherSources {...props} />)
  await user.click(await screen.findByLabelText('气象站测点 A'))
  await user.type(screen.getByLabelText('原因'), '新装气象站')
  await user.click(screen.getByRole('button', { name: '保存' }))
  expect(calls.at(-1)!.body).toMatchObject({ provider: 'TENCENT_LOCATION', observed_point_ids: ['p1'], expected_version: 3 })
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/FarmFieldRegistry.test.tsx src/StationWeatherSources.test.tsx src/AdminPondContext.test.tsx`
- [ ] **Step 3: 实现**（组件从 `'./design'` 引；`FarmUnitRegistry.tsx` 不动）。
- [ ] **Step 4: 跑检查** — `cd admin-web && npm run typecheck && npx vitest run src/FarmFieldRegistry.test.tsx src/StationWeatherSources.test.tsx src/AdminPondContext.test.tsx src/deviceBoard src/GatewayOnboardingPortal.test.tsx src/SensorOnboardingPortal.test.tsx && npm run build`，预期全部通过（现有用例里断言“塘口”文字的，跟着新文字改）。演示模式里把三处界面各看一遍，截图路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 新建地块和作物、设备登记可选地块、指定基地气象站"`

---

### Task 6：保险侧接口（地块的读数、设备、气象站实测）

**Files:**
- Modify: `src/huahai_iot_farm/insurer_api.py:82-84`（`pond_only` 换成 `UNIT_CATEGORIES` 和 `supports`）、`insurer_monitor.py:132-239`、`insurer_home.py:20-125`、`insurer_insight.py:62,91-113`、`insurer_alerts.py:97,123`、`insurer_records.py:136`、`insurer_media.py:208`（后四处只把 `ctx.pond_only(tx)` 换成 `ctx.supports(tx, "<这一类>")`，行为不变）、`src/huahai_iot_farm/insurer_catalog.py:11-30`、`admin-web/src/insurers/insurers.api.ts:106-116`（九类说明的兜底副本）
- Test: `tests/farm/test_insurer_field_postgres.py`；改 `tests/farm/test_insurer_monitor_postgres.py:144-163`、`tests/farm/test_insurer_insight_postgres.py` 里断言“地块不可用”的那几句

**Interfaces:**
- Consumes: Task 3 `field_profiles.crop_of`、`overview.FIELD_METRICS`；Task 4 `weather_observed.read`。
- Produces: “数据约定 B”里保险侧的改动；“数据约定 C”的 `UNIT_CATEGORIES`、`supports`。

要点：
- `readings`：地块只留 `metric_code in FIELD_METRICS` 的行，按 `FIELD_METRICS` 的顺序排；`series` 的 `channel_key` 也只认这些行。`devices`：地块用**没筛过**的全部读数行分组（气象站盒子装在这个地块上时也算它的设备）。
- `_profile`：地块的 `crop` 取 `crop_of`；`species` 对地块放 `[crop.name]`（没填时 `[]`）。
- `insurer_home`：`_ponds` 改成取 `POND` 和 `FIELD`；`_readings` 对地块用 `FIELD_METRICS`；地块开了 `DEVICES` 时也算 `offline`；预警数仍只算塘。
- `weather`：第一次事务里顺便取 `weather_observed.read`（`WEATHER` 的替身已有 `iot.weather.read`），放进返回的 `observed`。读实测出错时 `observed` 给 `{"configured": true, "items": [], "error": true}`，不影响天气预报。
- 九类说明改三处：读数和曲线 →“探头当前读数、历史曲线（塘口水质、地块土壤）”；设备状态不变；天气 →“塘或地块所在基地的天气和预报；基地有气象站时还有气象站实测”。

- [ ] **Step 1: 写失败的测试**

```python
def test_field_readings_devices_and_series(ins):
    field = make_field(ins, crop="lychee")
    soil_probe(ins, field, {41302: "24.6", 41301: "21.3", 41307: "88"})       # 41307 是探头换算的氮
    grant(ins, [str(field)], ["PROFILE", "READINGS", "DEVICES"])
    base = f"{PREFIX}/insurer/units/{field}"
    items = data(ins.client.get(base + "/readings"))["items"]
    assert [i["metric_code"] for i in items] == [41302, 41301]                 # 没有 41307
    assert data(ins.client.get(base))["crop"] == {"code": "lychee", "name": "荔枝"}
    assert data(ins.client.get(base + "/devices"))["items"][0]["status"] == "NORMAL"
    series = data(ins.client.get(base + "/readings/series", params={"channel_key": items[0]["channel_key"], "range": "24h"}))
    assert series["points"]

def test_field_without_grant_or_category_gets_nothing(ins):
    field = make_field(ins); soil_probe(ins, field, {41302: "24.6"})
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/readings").status_code == 404      # 没授权
    grant(ins, [str(field)], ["PROFILE"])
    for path in ("/readings", "/devices", "/weather"):
        assert ins.client.get(f"{PREFIX}/insurer/units/{field}{path}").status_code == 404     # 没开这一类
    grant(ins, [str(field)], ["PROFILE", "READINGS", "ALERTS", "AI", "RECORDS", "DOCUMENTS"])
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/alerts"))["available"] is False   # 第 4 期才有
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/documents"))["available"] is False  # 第 3 期才有

def test_weather_carries_station_observed_values(ins, weather_station):
    grant(ins, [ins.pond_a], ["PROFILE", "WEATHER"])
    observed = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/weather"))["observed"]
    assert observed["configured"] is True and observed["items"][0]["code"] == "air_temp"

def test_home_shows_field_readings_and_offline(ins):
    field = make_field(ins); soil_probe(ins, field, {41302: "24.6"}, minutes_ago=7 * 60)
    grant(ins, [str(field)], ["PROFILE", "READINGS", "DEVICES"])
    unit = find_unit(data(ins.client.get(f"{PREFIX}/insurer/home")), field)
    assert unit["readings"][0]["metric_code"] == 41302 and unit["offline"] is True
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_insurer_field_postgres.py -q`
- [ ] **Step 3: 实现，并改掉两个旧测试文件里“地块读数不可用”的断言**（改成新行为；“地块的预警、AI、养殖记录、资料不可用”的断言保留）。
- [ ] **Step 4: 跑测试** — `uv run pytest tests/farm/test_insurer_field_postgres.py tests/farm/test_insurer_monitor_postgres.py tests/farm/test_insurer_home_postgres.py tests/farm/test_insurer_insight_postgres.py tests/farm/test_insurer_alerts_postgres.py tests/farm/test_insurer_records_postgres.py tests/farm/test_insurer_media_postgres.py tests/farm/test_insurer_catalog.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(insurer): 保险公司看地块的土壤读数、设备和基地气象站实测"`

---

### Task 7：保险大屏的地块面板

**Files:**
- Modify: `admin-web/src/insurerScreen/model.ts:24,48-51`、`admin-web/src/insurerScreen/InsurerPondPanel.tsx:176-177`、`admin-web/src/insurerScreen/insurerScreen.api.ts`（加 `weather(unitId)`，演示数据里的地块开上读数、设备、天气）
- Create: `admin-web/src/insurerScreen/WeatherObserved.tsx`
- Test: `admin-web/src/insurerScreen/insurerScreen.test.tsx`（补）

**Interfaces:**
- Consumes: `GET /insurer/units/{id}/weather` 的 `observed`；`readings`、`devices` 对地块可用。
- Produces: `model.ts` 里 `UNIT_SECTIONS = { POND: ['READINGS','DEVICES','ALERTS','AI','DOCUMENTS'], FIELD: ['READINGS','DEVICES','WEATHER'] }`；`panelSections(unit)` 按它和授权的种类取交集（前面总有 `PROFILE`）。

界面：地块面板依次是档案（作物、面积）、“土壤读数”（四项，点一项看曲线，和塘口面板同一套组件）、“设备状态”、“气象站实测”（七项小格子；`STALE` 的在数值下面写“X 分钟前”或“X 小时前”；`NO_DATA` 写“无数据”；雨量 `incomplete` 时加“数据有中断，实际可能更多”；`configured` 为假时整块写“这个基地还没有气象站”）。塘口面板不变。只开了档案的地块写“这个地块只开放了档案。”概览里的在线数把开了设备状态的地块也算上。

- [ ] **Step 1: 写失败的测试**

```tsx
it('地块面板显示土壤读数、设备和气象站实测', async () => {
  useDemo({ units: [field({ categories: ['PROFILE', 'READINGS', 'DEVICES', 'WEATHER'] })], weather: OBSERVED })
  render(<InsurerScreen />); await openUnit('荔枝一区')
  expect(await screen.findByText('土壤读数')).toBeInTheDocument()
  expect(screen.getByText('近 24 小时雨量')).toBeInTheDocument()
  expect(screen.queryByText(/暂时只有档案/)).toBeNull()
})

it('没开的种类不出现，也不去请求', async () => {
  const calls = useDemo({ units: [field({ categories: ['PROFILE', 'READINGS'] })] })
  render(<InsurerScreen />); await openUnit('荔枝一区')
  expect(screen.queryByText('气象站实测')).toBeNull()
  expect(calls.paths()).not.toContainEqual(expect.stringMatching(/\/weather$|\/devices$/))
})

it('在线数把开了设备状态的地块也算上', () => {
  expect(overview(home([unit(), field({ categories: ['PROFILE', 'DEVICES'] })])).devices.total).toBe(2)
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/insurerScreen`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `cd admin-web && npm run typecheck && npx vitest run src/insurerScreen && npm run build`。演示模式里看一遍地块面板和塘口面板，截图路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 保险大屏的地块面板显示土壤读数、设备和气象站实测"`

---

### Task 8：小程序 — 养殖公司的地块详情和首页卡片（小程序仓库）

**Files:**
- Create: `miniprogram/services/field-monitor.js`、`miniprogram/components/weather-observed/index.{js,json,wxml,wxss}`
- Modify: `miniprogram/pages/unit/index.js:18-47`、`index.wxml:16-47`、`index.wxss`、`index.json`；`miniprogram/services/overview.js:4`（指标名兜底表加 41301 土壤温度、41302 土壤湿度、41303 土壤电导率、41304 土壤pH）
- Test: `tests/field-monitor.test.js`、`tests/unit-field-page.test.js`

**Interfaces:**
- Consumes: `GET /overview?unit_id=`（地块的 `telemetry.items` 已是土壤四项）、`GET /units/{id}/iot/series?gateway_id&channel_id&time_from&time_to&buckets=48`、`GET /device-board?unit_id=`、`GET /stations/{station_id}/weather-observed`。
- Produces:
  - `field-monitor.js`：`observedView(raw) -> {configured, rows:[{label, valueText, unit, note}], empty}`、`seriesPoints(raw) -> number[]`、`deviceRows(raw) -> [{name, statusText, tone, lastText}]`
  - 组件 `<weather-observed value="{{observed}}"/>`（Task 9 也用）

页面（只在 `unit.unit_type === 'FIELD'` 时出现，塘口页面不变）：
- 读数卡片还是 `<unit-summary>`。地块上点一项读数不跳到“本塘读数”页，而是在卡片下面展开“曲线”：24 小时 / 7 天两个按钮 + `<hh-sparkline>`；没有点时写“这段时间没有读数”。
- “设备”：每台一行（名称、状态小标签、“最后数据 …”）；一台都没有写“这个地块还没有登记设备”。要有 `iot.telemetry.read` 或 `collection.read` 才显示。
- “气象站实测”：七项两列；`note` 的写法同 Task 7；没配气象站写“这个基地还没有气象站”。要有 `iot.weather.read` 才显示。
- 入口行“本塘预警”“本塘读数与提醒”对地块不显示（地块预警在第 4 期）。

- [ ] **Step 1: 写失败的测试**

```js
test('气象实测：七项、没更新的写多久以前、雨量中断有说明', () => {
  const v = observedView({ configured: true, items: [
    { code: 'air_temp', label: '气温', value_text: '23.4', unit: '℃', observed_at: NOW, state: 'AVAILABLE' },
    { code: 'wind_speed', label: '风速', value_text: '2.1', unit: 'm/s', observed_at: AGO_90_MIN, state: 'STALE' },
    { code: 'pressure', label: '气压', value_text: null, unit: 'hPa', observed_at: null, state: 'NO_DATA' },
    { code: 'rain_24h', label: '近 24 小时雨量', value_text: '12.6', unit: 'mm', observed_at: NOW, state: 'AVAILABLE', incomplete: true }] }, NOW)
  assert.deepEqual(v.rows.map(r => [r.label, r.valueText, r.note]), [
    ['气温', '23.4', ''], ['风速', '2.1', '1 小时前'], ['气压', '无数据', ''], ['近 24 小时雨量', '12.6', '数据有中断，实际可能更多']])
})

test('没配气象站', () => {
  assert.equal(observedView({ configured: false, items: [] }).empty, '这个基地还没有气象站')
})

test('地块详情加载土壤曲线、设备和气象站，塘口详情不加载', async () => {
  const field = await openUnit({ unit_type: 'FIELD', station_id: 's1' })
  assert.ok(field.requests.some(p => p.includes('/stations/s1/weather-observed')))
  assert.ok(field.requests.some(p => p.includes('/device-board?unit_id=')))
  assert.ok(!field.requests.some(p => p.includes('/water-analysis')))
  const pond = await openUnit({ unit_type: 'POND', station_id: 's1' })
  assert.ok(!pond.requests.some(p => p.includes('/weather-observed')))
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd miniprogram && node --test ../tests/field-monitor.test.js ../tests/unit-field-page.test.js`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `cd miniprogram && npm test && npm run check`，预期全部通过。
- [ ] **Step 5: 提交**（小程序仓库）— `git commit -m "feat(miniapp): 地块详情显示土壤曲线、设备和基地气象站实测"`

---

### Task 9：小程序 — 保险公司看地块（小程序仓库）

**Files:**
- Modify: `miniprogram/insurer/shared.js:9`（`POND_ONLY` 换成 `UNIT_CATEGORIES`，内容同“数据约定 C”，并导出 `supports(unit, code)`）、`miniprogram/insurer/unit/index.js:37`、`insurer/unit/view.js:38,166`、`insurer/unit/index.wxml:119-130`、`insurer/unit/index.json`、`miniprogram/insurer/home/view.js:10-30`
- Test: `tests/insurer-shared.test.cjs:71`、`tests/insurer-unit.test.cjs:83-91`、`tests/insurer-home.test.cjs:22,40`（三处旧断言改成新行为）

**Interfaces:**
- Consumes: Task 8 的 `<weather-observed>` 和 `observedView`；保险侧接口的改动（“数据约定 B”）。

要点：
- 地块开了“读数和曲线”“设备状态”就照塘口的样子加载和显示；没在 `UNIT_CATEGORIES.FIELD` 里的几类（预警、AI、养殖记录、报告和检测资料）继续显示“暂无数据”、不发请求。
- “天气”一节：先放“气象站实测”（`observed.configured` 为真时），下面是原来的天气和预报；`configured` 为假时不出现这一块（只显示预报）。塘口和地块都一样。
- 页面标题按类型：“塘详情”或“地块详情”。档案里地块显示“作物”。
- 首页卡片：地块有读数就显示；没有时的提示从“地块的读数暂未接入”改成“还没有读数”。

- [ ] **Step 1: 改三处旧断言，写成新行为（失败的测试）**

```js
test('地块开了读数、设备、天气就去请求，没开放的几类不请求', async () => {
  const page = await load(fieldUnit({ categories: ['PROFILE', 'READINGS', 'DEVICES', 'WEATHER', 'ALERTS', 'DOCUMENTS'] }))
  assert.deepEqual(page.requests.sort(), ['/units/u1', '/units/u1/devices', '/units/u1/readings', '/units/u1/weather'])
  assert.equal(page.data.sections.ALERTS.state, 'none')
})

test('supports', () => {
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'READINGS'), true)
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'DOCUMENTS'), false)
  assert.equal(s.supports({ unit_type: 'POND' }, 'DOCUMENTS'), true)
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'PHOTOS'), true)
})

test('天气一节带气象站实测', () => {
  const v = weatherSectionView({ station_name: '示例基地', current: CURRENT, forecast: null, observed: OBSERVED })
  assert.equal(v.observed.rows[0].label, '气温')
})

test('首页地块没有读数时的提示', () => {
  assert.equal(homeView(home([fieldUnit({ readings: [] })])).groups[0].units[0].hint, '还没有读数')
})
```

- [ ] **Step 2: 跑测试确认失败** — `node --test tests/insurer-*.test.cjs`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `node --test tests/insurer-*.test.cjs && cd miniprogram && npm test && npm run check`，预期全部通过。
- [ ] **Step 5: 提交**（小程序仓库）— `git commit -m "feat(miniapp/insurer): 保险公司看地块的土壤读数、设备和气象站实测"`

---

### Task 10：报告加上地块（要等一期全部合回）

**Files:**
- Create: `sql/baseline/next/083_ai_report_fields.sql`、`sql/baseline/next/rollback/083_ai_report_fields_down.sql`
- Modify: `src/huahai_iot_farm/ai_report_standards.py`、`ai_report_stats.py`、`ai_report_facts.py`、`ai_report_charts.py`、`ai_report_pdf.py`、`ai_report_llm.py`、`ai_report_worker.py`（`ENGINE_VERSION = "ai-report-engine-v2"`）、`tests/farm/fixtures/ai_report_payload.json`（加两个地块）
- Test: `tests/farm/test_ai_report_083_postgres.py`、`tests/farm/test_ai_report_soil.py`、现有 `tests/farm/test_ai_report_facts.py`、`test_ai_report_pdf.py`、`test_ai_report_charts.py` 各补一条

**Interfaces:**
- Consumes: 一期的全部报告模块；Task 1 的 `farm.field_profiles`。
- Produces:
  - `ai_report_standards`：`METRICS` 加 `soil_temp 41301 / soil_humidity 41302 / soil_ec 41303 / soil_ph 41304`；`CROP_COLD = {"lychee": (Decimal("5.0"), "QX/T 258-2015", "荔枝寒害评估"), "longan": (Decimal("5.0"), "QX/T 168-2012", "龙眼寒害等级")}`、`CROP_COLD_MONTHS = (11, 12, 1, 2, 3)`；`TOMATO_FROST = [(Decimal("0.0"), Decimal("1.0"), "轻霜冻"), (Decimal("-1.5"), Decimal("0.0"), "中霜冻"), (None, Decimal("-1.5"), "重霜冻")]`（依据 `("QX/T 88-2008", "作物霜冻害等级")`）；`DROUGHT_LOAM = [(Decimal("60"), "轻旱"), (Decimal("50"), "中旱"), (Decimal("40"), "重旱"), (Decimal("30"), "特旱")]`、`DROUGHT_SHIFT = {"SAND": Decimal("-5"), "LOAM": Decimal("0"), "CLAY": Decimal("5")}`（依据 `("GB/T 32136-2015", "农业干旱等级")`）；`SOIL_PH_BANDS`（依据 `("HJ 964-2018", "环境影响评价技术导则 土壤环境")`）；`NOTES` 加两句（见 Step 3）。
  - `ai_report_stats`：`drought_grade(vwc: Decimal, capacity: Decimal, texture: str) -> str | None`、`soil_ph_band(ph: Decimal) -> str`、`crop_cold(crop_code: str, day: date, tmin: Decimal) -> str | None`
  - `ai_report_charts.line_charts(..., bands: list[bool] | None = None)`（`bands[i]` 为真的那一天画浅灰底）
  - 快照的改动见“数据约定 D”。

规则（设计稿 §9.1、§9.2）：
- 干旱：土壤相对湿度 = 体积含水率 ÷ 田间持水量 × 100。壤土：50–60 轻旱、40–50 中旱、30–40 重旱、低于 30 特旱，60 及以上不旱；砂土各线减 5，黏土各线加 5。按每天的平均湿度判，统计各档的天数。没填质地或持水量的地块不判。报告写“参照”。
- 土壤 pH：低于 4.5“中度及以上酸化”、4.5–5.5“轻度酸化”、5.5–8.5“无酸化或碱化”、8.5–9.0“轻度碱化”、高于 9.0“中度及以上碱化”。按整期平均值标档位，写“参照”，不写“超标”。
- 作物低温：基地里有荔枝或龙眼地块时，11 月到次年 3 月里日最低气温 ≤ 5.0 ℃ 的那一天记一条“达到荔枝（龙眼）寒害临界温度”；有圣女果地块时按番茄霜冻三档记；沉香不设线。不评轻中重。
- 电导率、土壤温度、过湿：只列实测值。
- 图 4：各地块土壤湿度逐日平均，线尾写地块名；日雨量 ≥ 0.1 mm 的那一天画灰底；没有气象站时不画灰底，图注去掉“灰底为降雨日”。
- 第二节标题在有地块时是“承保塘口和地块一览”，列名“品种或作物”。第四节：有塘有“（甲）水质监测”，有地块有“（乙）土壤监测”（表：各地块四项的均值和范围、pH 档位、干旱天数或“未填土壤质地，只列实测值”；图 4）。第五节末尾在有地块时加一行“地块预警尚未开通”。
- `NOTES` 加：`干旱按地块的田间持水量折算土壤相对湿度后参照国家标准判定；没有填土壤质地和田间持水量的地块只列实测值。`、`土壤酸碱度的分档参照环评导则，仅作参考，不作“超标”结论。`

- [ ] **Step 1: 写失败的测试**

```python
def test_drought_ph_and_crop_cold_lines():                               # tests/farm/test_ai_report_soil.py
    D = Decimal
    assert [drought_grade(D(v), D("32"), "LOAM") for v in ("19.5", "17.0", "14.0", "11.0", "9.0")] == \
        [None, "轻旱", "中旱", "重旱", "特旱"]                            # 相对湿度 60.9 / 53.1 / 43.8 / 34.4 / 28.1
    assert drought_grade(D("17.0"), D("32"), "CLAY") == "中旱" and drought_grade(D("18.0"), D("32"), "SAND") is None   # 黏土各线加 5；砂土减 5，56.3 不旱
    assert [soil_ph_band(D(v)) for v in ("4.4", "5.0", "6.0", "8.7")] == \
        ["中度及以上酸化", "轻度酸化", "无酸化或碱化", "轻度碱化"]
    assert crop_cold("lychee", date(2026, 12, 11), D("4.6")) == "达到荔枝寒害临界温度"
    assert crop_cold("lychee", date(2026, 10, 30), D("4.6")) is None      # 不在 11 月到 3 月
    assert crop_cold("cherry_tomato", date(2026, 12, 11), D("0.5")) == "轻霜冻"
    assert crop_cold("agarwood", date(2026, 12, 11), D("-3")) is None

def test_snapshot_includes_fields_and_skips_drought_without_soil_profile():     # test_ai_report_facts.py
    ctx = dict(CTX_ALL, units=[POND_UNIT, field_unit("f-a", crop="lychee", texture="LOAM", capacity="32.0"),
                               field_unit("f-b", crop="longan", texture=None, capacity=None)])
    p = extract(Store(context=ctx, water={POND: do_rows()}, soil={"f-a": soil_rows(vwc="17.0"), "f-b": soil_rows(vwc="17.0")},
                      weather=weather_rows(tmin_on={"2026-12-11": "4.6"})), JOB)
    assert p["schema"] == "ai-report-facts-v2" and [u["type"] for u in p["units"]] == ["POND", "FIELD", "FIELD"]
    a, b = p["soil"]["units"]
    assert a["drought"]["days"]["轻旱"] > 0 and b["drought"] is None
    assert {h["label"] for h in p["weather"]["hazards"]} >= {"达到荔枝寒害临界温度", "达到龙眼寒害临界温度"}
    assert p["field_notes"] == ["地块预警尚未开通"]

def test_pdf_has_soil_section_and_pond_only_report_is_unchanged(tmp_path, payload):   # test_ai_report_pdf.py
    text = render_text(tmp_path, payload)
    assert "承保塘口和地块一览" in text and "土壤监测" in text and "地块预警尚未开通" in text
    for key in ("soil", "field_notes"):
        payload.pop(key)
    payload["units"] = [u for u in payload["units"] if u["type"] == "POND"]
    text = render_text(tmp_path, payload)
    assert "土壤监测" not in text and "承保塘口一览" in text

def test_context_lists_fields_with_crop(tx):                             # test_ai_report_083_postgres.py
    g, station, pond = reportable_grant(tx); field = add_field(tx, g, station, crop_code="lychee")
    job = claimed_job(tx)
    units = call(tx, "farm.ai_report_context", job["job_id"], job["lease_token"])["units"]
    assert {(u["unit_type"], u["crop_code"]) for u in units} == {("POND", None), ("FIELD", "lychee")}
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_soil.py tests/farm/test_ai_report_facts.py tests/farm/test_ai_report_pdf.py tests/farm/test_ai_report_083_postgres.py -q`
- [ ] **Step 3: 写 083 和回退，实现各模块的改动。** AI 证据里加：各地块四项的均值和范围、干旱天数、pH 档位、作物低温的每一条；地块用“地块A / 地块B”代称。
- [ ] **Step 4: 跑测试** — 上面那条，加一期的全部报告测试 `uv run pytest tests/farm -q -k ai_report`，预期全部通过。把带地块的 PDF 导出一份，对照样稿 ④⑤ 的地块部分和 `FIG4.svg` 用眼睛看一遍，路径写进任务报告。手工演练 083 迁移 → 回退 → 迁移。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 报告加上地块（一览、土壤监测、作物低温）"`

---

### Task 11：部署文档、联调和验收记录

**Files:**
- Modify: `docs/DEPLOYMENT.md`（加一节“地块底座（081–083）”）
- Create: `docs/plans/INSURER_FIELD_BASE_PHASE2_ACCEPTANCE_20261205.md`
- Test: `tests/farm/test_field_base_end_to_end_postgres.py`（一条）

`docs/DEPLOYMENT.md` 新节写清：
1. 顺序：备份数据库 → 081 → 082 →（一期的 078–080 已经上了才执行）083 → 后端 → 网页 → 小程序。081、082 不依赖一期，可以先上。
2. 回退顺序：083 → 082 → 081（081 回退前要先把登记在地块上的盒子移走）。
3. nginx：`/units/{id}/field-profile`（GET、PUT）、`/stations/{id}/weather-observed`（GET），边缘和中继两层都要加。保险侧没有新路由。
4. 上线后平台管理员要做的事：建地块、填作物；装好设备后登记；到“基地气象站”里勾测点；在保险授权里勾上地块和种类。
5. 上线前用线上已有的雨量读数把“近 24 小时雨量”回算几次降雨过程，人工核对（设计稿 §15 第 5 条）。

- [ ] **Step 1: 重建本地测试库**（含 081、082；一期已合回时含 078–080、083）。
- [ ] **Step 2: 写一条贯通测试并跑通。** 场景：只有地块的基地 → 建地块、存作物 → 走一遍登记盒子的函数 → 灌土壤四项和气象读数 → 配气象站测点 → 公司成员的首页概览里地块是土壤四项、`weather-observed` 七项有值 → 保险人员授权后能读地块的读数、设备、气象实测；收回授权后全部 404 → 同一基地的塘口各接口结果和之前一样。
- [ ] **Step 3: 跑一次 `tests/farm` 全量**（`uv run pytest tests/farm -q -p no:cacheprovider`）和 admin-web 的 `npm run typecheck && npm test && npm run build`，对照基线，新增失败（应为 0）写进验收记录。
- [ ] **Step 4: 用眼睛看。** 后台三处界面、保险大屏的地块面板、小程序两处页面（开发者工具）各截一张图；有一期时再出一份带地块的报告 PDF。
- [ ] **Step 5: 写验收记录**，分开列：自动测试结果；迁移和回退演练；截图位置；**没有做的**（真机、真实探头、线上雨量回算）；设计稿 §14 第 2 行每一条的对应证据。
- [ ] **Step 6: 提交** — `git commit -m "docs(plans): 地块底座第 2 期部署步骤和验收记录"`

---

## 留给用户的事（上线前后）

1. 合并、发布、执行 081–083、改 nginx、上传小程序：每一步都要你单独同意。
2. 地块要等真的装了盒子和土壤探头才有读数；种植基地要装了气象站才有实测。
3. 平台管理员在后台建地块、填作物（要判干旱的再填土壤质地和田间持水量）、登记设备、勾气象站测点、在保险授权里勾上地块。
