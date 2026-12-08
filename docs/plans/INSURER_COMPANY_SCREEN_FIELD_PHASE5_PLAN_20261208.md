# 公司大屏的地块画面 第 5 期 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 养殖公司自己的大屏（基地大屏、公司大屏、平台大屏里选到某个基地时）现在只能选塘口；改成能选塘口或地块，选地块时按样稿 ② 显示：土壤四项实时读数、最近一次氮磷钾化验值和分级、同基地各地块的化验值一览、基地地图（不变）、气象站七项实测、预警与处置。选塘口的画面完全不变。

**Architecture:** 不新增路由（线上两层 nginx 不用改）。大屏目录 `GET /screens/{slug}/ponds` 的每项多 `unit_type`，地块也列进去；快照 `GET /screens/{slug}/ponds/{unit_id}/snapshot` 对地块返回一个新的“地块快照”结构，由新模块 `screen_fields.py` 拼出来，数据全部复用第 2–4 期已有的读法（土壤读数、`soil_nutrient_reads.latest`、`weather_observed`、预警列表）。塘口专用的路由（曲线、历史通道、增氧建议、预警解释）对地块照旧 404。网页在 `CommandScreen` 的选择框里分“塘口 / 地块”两组，选到地块时换成新组件 `ScreenFieldView`。

**Tech Stack:** Python 3（`src/huahai_iot_admin`、`src/huahai_iot_farm`）、React + TypeScript + vitest（admin-web）。不加数据库迁移，不加新依赖。

**Spec:** `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md` §11、§14 第 5 行；样稿 ②（地块大屏，1440×900，见下面“画面”一节，原稿在 Claude 设计稿 `project/Screen-Plot.dc.html`）；第 4 期计划 `docs/plans/INSURER_FIELD_ALERTS_RECORDS_PHASE4_PLAN_20261208.md`（下面叫“四期计划”）。

## Global Constraints

- 只在本机做：不部署、不推送、不连生产。本期改 `src/huahai_iot_admin`（大屏读权限路径），按 `docs/operations/release-tiers.md` 属于 **L2**：合并、发布各要用户单独同意。
- 分支：接着四期在 `claude/insurer-phase45-plans-20261208` 上做（**要等四期全部完成**，因为预警块要显示四期的土壤预警和天气预警）。
- 仓库是**公开**的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实人名、真实公司名。演示和测试数据用“荔枝一区”“示例检测中心”这类名字。
- **选塘口的画面、接口返回、刷新频率一律不变**。塘口快照的现有测试（`tests/admin/test_screen_ponds.py`、`admin-web/src/useScreenPond*.test.tsx`、`CommandScreen*.test.tsx`）必须全部照常通过，不准为了通过去改它们的断言（地块相关的新断言另写）。
- 只显示真实设备上报的合格读数；基地是测试数据（`TEST_ONLY`）时照塘口现在的做法标出来。没有数据写“无数据”/“还没有读数”/“还没有化验数据”，不显示 0。
- 不加新路由、不改 nginx。不加数据库迁移。
- 样稿 ② 里的“施肥建议”**不做**（示例文案，正式内容要农技人员确认，本期没有来源）；“演示数据”角标只在演示 / 测试数据时出现。
- 时间一律北京时间；界面全中文，不出现技术词。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例。
- 禁止 `git stash`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **选塘口时多发了地块的请求，或地块走进了塘口的取数**：塘口路径的请求和渲染与改前完全一样（Task 2 用例对照现有快照夹具）；选地块时不请求曲线、历史通道、增氧建议（Task 2 用例）。
2. **大屏幕账号（不是人的那种）看地块**：能看本基地它被授权的地块，看不到别的基地的地块，也拿不到它们的快照（Task 1 用例）。
3. **地块没装探头、没化验、基地没配气象站**：三块各自写“还没有读数”“还没有化验数据”“本基地没有配气象站”，页面不报错（Task 1、Task 2 用例）。
4. **只管一块地的成员打开大屏**：选择框里只有他能看的那块地；“同基地各地块一览”也只列他能看的地块（Task 1 用例）。
5. **地块快照每 5 秒刷一次压垮数据库**：地块快照 60 秒刷一次（土壤探头几分钟才报一次），塘口仍是 5 秒（Task 2 用例）。

## 本期不做

- 地块的曲线和历史（塘口的“指标与趋势”详情）：地块画面不放“全部指标与趋势 ›”链接。
- 施肥建议、病虫害提示。
- 保险大屏（二期已做，这一期不动）。
- 地块的地图图形：基地地图沿用现有，地块没画边界就不显示。

## 查实的现状（2026-12-08，@8300e3b）

1. 大屏后端在 `src/huahai_iot_admin/screens.py:927-1010`：目录 `GET /screens/{slug}/ponds`（:927）、严重预警（:934）、快照（:941）、预警解释（:949）、资料目录（:956）、资料原件（:965）、历史通道（:993）、曲线（:1004），都经过 `screen_ponds._context`（`src/huahai_iot_admin/screen_ponds.py:101`），它在 :108 只取 `u.unit_type='POND'`；目录 `catalog`（:202）把 `_context` 的行原样返回（行里已经有 `unit_type`）。
2. 大屏事务：`screen_ponds._actor`（:79）分两种——大屏幕账号（`screen_account`，不是人）和“只看大屏的人”（`screen_surface`）；两种都只看 `iam_stations` 里这一个基地。资料走 `screen_pond_documents._run`（:22 起）同样的两种事务。
3. 读数权限：塘口实时读数的库函数 `farm.screen_pond_current_channels`（`sql/postgresql/farm/160_current_channel_legacy_barrier.sql`）和二期的 `farm.station_weather_rows`（`sql/baseline/next/098_station_weather_rows.sql:56`）都只靠 `farm.can_read_unit` 判断能不能读，所以大屏事务能读本基地的单元就能读气象站。前者只认塘口，地块的土壤读数改用二期首页的读法（`overview.py` 的地块四项，`FIELD_METRICS`，:31）。
4. `weather_observed.read`（:205）开头先过 `weather.target`（要“看天气”权限），大屏事务不一定有；取数和算七项的部分（`_rows`、`summarize`）不看权限。
5. 氮磷钾：`soil_nutrient_reads.latest(tx, unit_id, *, visibility=…)`（:34）返回三期“结构 B”；分级界线 `soil_nutrients.BOUNDS`（:18）、`GRADE_LABELS`（:19）、`BASIS`（:20）。大屏读资料的可见范围是 `quality_reports.lab_visibility_sql`（`screen_pond_documents.py` 里在用）。
6. 网页：`admin-web/src/CommandScreen.tsx:129` 是“塘口”选择框（`pond.catalog.items`，`pondName`）；取快照在 `admin-web/src/useScreenPond.ts:33`，每 5 秒一次，结果交给 `parseScreenPondSnapshot`（`screenPondData.ts`）；提示文字在 :45（“请选择塘口查看数据”等）。保险大屏二期已有可复用的展示组件：`admin-web/src/insurerScreen/SoilNutrients.tsx`、气象实测和土壤读数块（`InsurerPondPanel.tsx` 里）。
7. 资料原件路由 `…/ponds/{unit_id}/documents/{document_id}/versions/{version}/original` 已在线上白名单里（塘口大屏在用），地块直接复用。

## 数据约定

### A. 目录

`GET /screens/{slug}/ponds` 的 `items` 里地块也列出（塘口在前、地块在后，各自按 `code, unit_id`），每项本来就有的 `unit_type` 照给。`SCREEN_POND_DIRECTORY_TOO_LARGE` 的上限按塘口加地块的总数算。

### B. 地块快照（`GET /screens/{slug}/ponds/{unit_id}/snapshot`，`unit_id` 是地块时）

```json
{
  "unit_id": "…", "unit_type": "FIELD", "name": "荔枝一区", "station_name": "…",
  "crop": {"code": "lychee", "name": "荔枝"},
  "as_of": "2026-12-10T15:00:00+08:00",
  "scope_fingerprint": "…", "test_only": false, "truth_label": "…",
  "readings": [
    {"code": 41301, "label": "土壤温度", "value_text": "22.4", "unit": "℃", "observed_at": "…", "state": "AVAILABLE"},
    {"code": 41302, "label": "土壤湿度", "value_text": "31.5", "unit": "%", "observed_at": "…", "state": "STALE"},
    {"code": 41303, "label": "电导率", "value_text": null, "unit": "mS/cm", "observed_at": null, "state": "NO_DATA"},
    {"code": 41304, "label": "pH", "value_text": "5.8", "unit": null, "observed_at": "…", "state": "AVAILABLE"}
  ],
  "nutrients": {"available": true, "sampled_on": "2026-11-05", "institution": "示例检测中心", "document_id": "…", "version": 1, "stale": false, "basis": "全国第二次土壤普查养分分级",
                "items": [{"code": "N", "element": "氮", "name": "碱解氮", "value_text": "96", "unit": "mg/kg", "grade": 3, "grade_label": "三级中等", "range_text": "90–120 为中等"}]},
  "base_fields": [
    {"unit_id": "…", "name": "荔枝一区", "crop_name": "荔枝", "selected": true,
     "N": {"value_text": "96", "grade_short": "中等"}, "P": {"value_text": "18.5", "grade_short": "中等"}, "K": null}
  ],
  "weather": {"configured": true, "station_name": "…", "items": ["…二期“气象实测结构”的七项…"]},
  "alerts": {"items": ["…和塘口快照的预警项同一结构…"]}
}
```

- `readings` 固定四项、顺序照样稿（土壤温度、土壤湿度、电导率、pH）；`state` 的口径和二期首页地块卡片相同（30 分钟内 `AVAILABLE`，30 分钟到 6 小时 `STALE`，更久或没有 `NO_DATA`）；单位和中文名取指标目录。
- `nutrients`：三期“结构 B”，每项多 `range_text`，`document_id` 旁多 `version`（打开原件要用）；没有化验时 `{"available": false, "items": []}`。可见范围用大屏的资料可见范围（`quality_reports.lab_visibility_sql`），和塘口大屏看化验单一致。
- `range_text`：由新函数 `soil_nutrients.range_text(code, grade)` 按 `BOUNDS` 给出——一级“高于 150 为丰富”、二到五级“120–150 为较丰富”“90–120 为中等”“60–90 为偏低”“30–60 为缺乏”、六级“低于 30 为极缺”（磷、钾各用自己的界线）。`grade_short` 是 `GRADE_LABELS` 去掉“一级”等前缀后的两到三个字。
- `base_fields`：本基地里这个大屏事务能看的在用地块（按 `code, unit_id`），每块各自最近一次化验的三项；某项没有为 `null`，整块没化验时三项都是 `null`。最多 12 块，多出的不列（页面写“另有 N 块未列出”，`base_fields_more: N`）。
- `weather`：二期“气象实测结构”；没配气象站 `{"configured": false, "items": []}`。
- `alerts`：这块地的进行中和处理中的预警（土壤、设备离线）加上本基地进行中的天气预警，结构、条数上限和塘口快照的预警块相同。
- 塘口的快照结构一个字不变（不加 `unit_type` 之外的任何键；`unit_type` 塘口快照里原来就有则照旧，没有就不加）。

### C. 塘口专用路由对地块

预警解释、历史通道、曲线、严重预警排除参数：传地块的 `unit_id` 一律 404（和现在一样）。资料目录和资料原件：地块可用（三期已允许化验单挂地块）。

### D. 网页

- 选择框标签从“塘口”改成“塘口 / 地块”，`<optgroup label="塘口">`、`<optgroup label="地块">`；基地只有塘口时不显示地块组，反之亦然；提示文字“请选择塘口查看数据”改成“请选择塘口或地块查看数据”（只在基地里有地块时改，没有地块时保持原文）。
- 选到地块：中间和右侧换成 `ScreenFieldView`；刷新间隔 60 秒；不发曲线、历史通道、增氧建议请求。
- 画面（样稿 ②，1440×900）：
  - 顶部：地块名（大字）、“种植基地 某某基地”、测试数据角标、数据时间。
  - 左栏从上到下：“土壤实时读数（探头）”四格；“土壤养分（氮磷钾）”卡片（“化验值”标签、化验日期和机构、“查看化验单”按钮、三格各带分级标签和 `range_text`、一行“结论：…”）；“同基地各地块一览（化验值，mg/kg）”表，列为 地块 / 速效氮 / 速效磷 / 速效钾，值后跟分级，当前地块那一行底色加深。
  - 右栏从上到下：基地地图（现有组件，不变）；“气象站实时读数”七项；“预警与处置”（现有预警块组件）。
- 结论句由纯函数 `nutrientConclusion(items)` 按氮、磷、钾顺序把相同分级的合在一起：例如三项都“中等”→“氮、磷、钾都在中等水平。”；三项都“偏低”→“氮、磷、钾都偏低。”；“氮中等，磷缺乏，钾偏低。”；“氮较丰富，磷、钾丰富。”；某项这次没化验写“钾这次没有化验。”。
- 分级颜色：丰富、较丰富用绿；中等用蓝；偏低用橙；缺乏、极缺用红（和保险大屏 `SoilNutrients.tsx` 现有的颜色一致，直接复用它的映射）。

## 任务总览与并行

| 批 | 任务 | 说明 |
|---|---|---|
| 一 | T1 后端：目录放进地块、地块快照；T2 网页：选择框和地块画面（按“数据约定 B”的夹具做） | 可同时，改的文件不重叠 |
| 二 | T3 联调和验收记录 | 最后 |

---

### Task 1：后端（目录放进地块、地块快照）

**Files:**
- Create: `src/huahai_iot_admin/screen_fields.py`
- Modify: `src/huahai_iot_admin/screen_ponds.py`（`_context` 加参数 `unit_types: tuple[str, ...] = ("POND",)`；`catalog` 传 `("POND", "FIELD")`；`snapshot` 开头若选中的是地块就交给 `screen_fields.snapshot`）、`src/huahai_iot_admin/screen_pond_documents.py`（两处 `_context` 调用传 `("POND", "FIELD")`）、`src/huahai_iot_farm/weather_observed.py`（把 `read` 里“查到测点之后”的部分提成 `observed(tx, station_id, *, now, station_name) -> dict`，`read` 改为先过权限再调它，结果不变）、`src/huahai_iot_farm/soil_nutrients.py`（`range_text`、`grade_short`）
- Test: `tests/admin/test_screen_fields.py`（照 `tests/admin/test_screen_ponds.py` 的写法）、`tests/farm/test_soil_nutrients.py` 加两条

**Interfaces:**
- Consumes: 二期 `overview.FIELD_METRICS` 的地块读数读法、三期 `soil_nutrient_reads.latest`、四期的预警（`alert_cases` 列表，单元筛选已含基地天气预警）。
- Produces:
  - `screen_fields.snapshot(service, user, station, revision_id, config, unit_id) -> dict`（“数据约定 B”）。
  - `soil_nutrients.range_text(code: str, grade: int) -> str`、`soil_nutrients.grade_short(grade: int) -> str`。
  - `weather_observed.observed(tx, station_id, *, now: datetime, station_name: str | None) -> dict`。

- [ ] **Step 1: 写失败的测试**

```python
def test_range_text_and_short_label():
    assert range_text("N", 1) == "高于 150 为丰富"
    assert range_text("N", 3) == "90–120 为中等"
    assert range_text("P", 4) == "5–10 为偏低"
    assert range_text("K", 6) == "低于 30 为极缺"
    assert grade_short(2) == "较丰富"

def test_catalog_lists_fields_after_ponds(screen):
    field = make_field(screen, name="荔枝一区")
    items = catalog(screen)["items"]
    assert [i["unit_type"] for i in items] == ["POND"] * pond_count(screen) + ["FIELD"]

def test_field_snapshot_shape(screen):
    field = make_field(screen, crop="lychee"); soil_probe(screen, field, {41301: "22.4", 41304: "5.8"})
    soil_lab(screen, field, sample_date="2026-11-05", results=[R("碱解氮", "96"), R("有效磷", "18.5")])
    weather_station(screen)
    got = snapshot(screen, field)
    assert got["unit_type"] == "FIELD" and got["crop"]["name"] == "荔枝"
    assert [r["code"] for r in got["readings"]] == [41301, 41302, 41303, 41304]
    assert {r["code"]: r["state"] for r in got["readings"]}[41302] == "NO_DATA"
    assert got["nutrients"]["items"][0]["range_text"] == "90–120 为中等"
    assert got["base_fields"][0]["K"] is None and got["weather"]["configured"] is True

def test_empty_field_snapshot(screen):
    got = snapshot(screen, make_field(screen))
    assert got["nutrients"] == {"available": False, "items": []}
    assert got["weather"] == {"configured": False, "station_name": got["weather"]["station_name"], "items": []}
    assert all(r["state"] == "NO_DATA" for r in got["readings"])

def test_screen_account_scope(screen):
    mine, other_base = make_field(screen), make_field(screen, station=other_station(screen))
    account = screen_account(screen)                                    # 大屏幕账号，只看本基地
    assert snapshot(screen, mine, as_user=account)["unit_id"] == str(mine)
    with pytest.raises(FarmError):                                      # 别的基地 → 404
        snapshot(screen, other_base, as_user=account)

def test_member_with_one_field_sees_only_it(screen):
    a, b = make_field(screen, name="荔枝一区"), make_field(screen, name="龙眼一区")
    viewer = screen_viewer(screen, units=[a])
    assert [i["unit_id"] for i in catalog(screen, as_user=viewer)["items"]] == [str(a)]
    assert [f["unit_id"] for f in snapshot(screen, a, as_user=viewer)["base_fields"]] == [str(a)]

def test_pond_only_routes_still_404_for_fields(screen):
    field = make_field(screen)
    for call in (history_channels, series, alert_explanation):
        with pytest.raises(FarmError):
            call(screen, field)

def test_pond_snapshot_unchanged(screen):
    assert snapshot(screen, screen.pond) == POND_SNAPSHOT_BEFORE        # 改前先跑一次记下
```

（`screen`、`catalog`、`snapshot`、`history_channels`、`series`、`alert_explanation`、`screen_account`、`screen_viewer` 照 `tests/admin/test_screen_ponds.py` 和 `tests/farm/test_screen_accounts_postgres.py` 的建法；`make_field`、`soil_probe` 来自 `tests/farm/field_scene.py`，`soil_lab`、`R` 来自三期的 `soil_lab_scene.py`，`weather_station` 来自四期的 `weather_scene.py`。用真库的用例放 `tests/admin/test_screen_fields_postgres.py`，纯函数的放 `test_screen_fields.py`。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/admin/test_screen_fields.py tests/admin/test_screen_fields_postgres.py -q`
- [ ] **Step 3: 实现。** 地块快照在同一个大屏事务里读完（读数、化验、气象、预警），不另开事务；气象调 `weather_observed.observed`，不过“看天气”权限（大屏事务能读本基地单元就能读气象站，见“查实的现状”第 3 条）。如果测试证明大屏幕账号读不到 `farm.station_weather_rows`，**停下来报告**，不要自己加迁移。
- [ ] **Step 4: 跑测试确认通过；再跑塘口大屏的现有测试** — `uv run pytest tests/admin/test_screen_ponds.py tests/admin/test_screen_pond_documents_category.py tests/admin/test_screen_canonical_channels.py tests/farm/test_screen_accounts_postgres.py tests/farm/test_station_weather_098_postgres.py -q`，全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(screen): 公司大屏目录放进地块，地块快照"`

---

### Task 2：网页（选择框分组、地块画面）

**Files:**
- Create: `admin-web/src/ScreenFieldView.tsx`、`admin-web/src/screenFieldData.ts`（`parseScreenFieldSnapshot`、`nutrientConclusion`）、`admin-web/src/screen-field.css`、`admin-web/src/screenField.fixtures.ts`（按“数据约定 B”）
- Modify: `admin-web/src/CommandScreen.tsx`（:129 选择框分组；选到地块时渲染 `ScreenFieldView`，不渲染塘口的指标、趋势、增氧建议面板）、`admin-web/src/useScreenPond.ts`（目录项带 `unit_type`；选到地块时用 `parseScreenFieldSnapshot`、60 秒刷新；提示文字）、`admin-web/src/screenPondSelection.ts`（如果选择记忆按类型区分需要改就改，`pondName` 对地块显示地块名）、`admin-web/src/screenPondData.ts`（目录解析接受 `FIELD`）
- Test: `admin-web/src/ScreenFieldView.test.tsx`、`admin-web/src/screenFieldData.test.ts`、`admin-web/src/useScreenPond.field.test.tsx`

**Interfaces:**
- Consumes: “数据约定 B、D”。复用 `admin-web/src/insurerScreen/SoilNutrients.tsx` 的分级颜色映射、二期保险大屏的气象实测展示、塘口大屏现有的基地地图和预警块组件（照原样传参）。
- Produces: `parseScreenFieldSnapshot(raw: unknown, catalog: ScreenPondCatalog, unitId: string): ScreenFieldSnapshot`、`nutrientConclusion(items: NutrientItem[]): string`。

- [ ] **Step 1: 写失败的测试**

```ts
it('结论句按氮磷钾顺序合并相同分级', () => {
  expect(nutrientConclusion(items('中等', '中等', '中等'))).toBe('氮、磷、钾都在中等水平。')
  expect(nutrientConclusion(items('偏低', '偏低', '偏低'))).toBe('氮、磷、钾都偏低。')
  expect(nutrientConclusion(items('中等', '缺乏', '偏低'))).toBe('氮中等，磷缺乏，钾偏低。')
  expect(nutrientConclusion(items('较丰富', '丰富', '丰富'))).toBe('氮较丰富，磷、钾丰富。')
  expect(nutrientConclusion(items('中等', '中等', null))).toBe('氮、磷都在中等水平，钾这次没有化验。')
})
it('选择框分塘口、地块两组；只有塘口时没有地块组', () => {
  renderCommand({ catalog: catalogWith(['POND', 'FIELD']) })
  expect(screen.getByRole('group', { name: '地块' })).toBeInTheDocument()
  renderCommand({ catalog: catalogWith(['POND']) })
  expect(screen.queryByRole('group', { name: '地块' })).toBeNull()
  expect(screen.getByText('请选择塘口查看数据')).toBeInTheDocument()
})
it('选地块：显示样稿 ② 的各块，不请求曲线和增氧建议，60 秒刷新', async () => {
  const calls = mockTransport(fieldSnapshotFixture)
  selectUnit('FIELD')
  expect(await screen.findByText('土壤实时读数（探头）')).toBeInTheDocument()
  expect(screen.getByText('土壤养分（氮磷钾）')).toBeInTheDocument()
  expect(screen.getByText('气象站实时读数')).toBeInTheDocument()
  expect(screen.queryByText('施肥建议')).toBeNull()
  expect(calls().some((u) => /series|history-channels|include_advice=true/.test(u))).toBe(false)
  expect(nextPollDelay()).toBe(60_000)
})
it('空地块三块都写清楚', async () => {
  selectUnit('FIELD', emptyFieldSnapshotFixture)
  expect(await screen.findByText('还没有化验数据')).toBeInTheDocument()
  expect(screen.getByText('本基地没有配气象站')).toBeInTheDocument()
  expect(screen.getAllByText('无数据')).toHaveLength(4)
})
it('选塘口和改前完全一样', async () => {
  selectUnit('POND')
  expect(renderedPondRequests()).toEqual(POND_REQUESTS_BEFORE)
  expect(nextPollDelay()).toBe(5_000)
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/ScreenFieldView.test.tsx src/screenFieldData.test.ts src/useScreenPond.field.test.tsx`
- [ ] **Step 3: 实现。** 照样稿 ② 写；颜色用 `screen-tokens.css` 里现有的变量，不写死新颜色。
- [ ] **Step 4: 跑测试确认通过；`npx tsc -b` 无错；`npx vitest run src/CommandScreen src/useScreenPond src/ScreenField src/screenPond` 全部通过；本机起网页，用 1440×900 截图对照样稿 ②，截图放进任务报告。**
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 公司大屏可以选地块，地块画面照样稿 ②"`

---

### Task 3：联调和验收记录

**Files:**
- Create: `docs/plans/INSURER_COMPANY_SCREEN_FIELD_PHASE5_ACCEPTANCE_20261208.md`
- Modify: `docs/operations/deploy-history.md`（只写“待发布：本期不加迁移、不改 nginx，只发后端和网页”）

- [ ] **Step 1: 本机联调**（`scripts/dev/live_test_db.sh up` + 本机后端 + 网页）：用公司超管、只管一块地的成员、大屏幕账号三种身份各打开一次大屏，按设计稿 §14 第 5 行走：选地块能看到样稿 ② 的内容；选塘口的画面不变（和改前截图对照）。结果和截图路径写进验收记录。
- [ ] **Step 2: 跑一次** `uv run pytest tests/admin -q` 和 `cd admin-web && npx tsc -b && npx vitest run`，和四期结束时比失败数不增加。
- [ ] **Step 3: 提交** — `git commit -m "docs: 第 5 期公司大屏地块画面的验收记录"`

## 留给用户的事

- 上线要用户同意：合并、发后端和网页（本期不加迁移、不改 nginx）。
- 地块画面要有数据才好看：地块装探头、基地气象站恢复上报、地块挂上化验单。
