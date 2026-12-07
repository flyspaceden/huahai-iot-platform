注：本计划的迁移 078–083 已于 2026-12-07 改编号为 094–099（排在已上线的 090–093 之后）

# 氮磷钾化验值 第 3 期（化验单挂到地块、显示化验值和分级、报告加上氮磷钾）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 土壤化验单能关联到地块；系统从化验结果里认出氮、磷、钾三项，在地块详情（小程序、保险大屏）显示最近一次化验的数值、分级、采样日期、检测机构和“查看化验单”；保险公司开了“报告和检测资料”才看得到；AI 分析报告的土壤监测一节加上氮磷钾和图 5。

**Architecture:** 化验结果已经按样本存在 `farm.lab_document_samples.payload`（检测项目名是自由文字）。新做一个纯函数模块认名字、认单位、分级；再做一个读取模块按“这个地块最近一次带氮磷钾的化验”取数，公司和保险两侧各接一条路由。数据库不用改（样本本来就可以挂任何单元，卡的是程序里的可选单元目录和文字）。保险侧在第 2 期的“各类单元开哪几类”表里给地块加上“报告和检测资料”。

**Tech Stack:** Python 3（`src/huahai_iot_farm`）、React + TypeScript + vitest（admin-web）、原生微信小程序（另一个仓库）。**没有数据库迁移**，不加新依赖。

**Spec:** `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（2026-12-05 定稿）§3、§4（第 1、20 条）、§6.3（四乙）、§6.4（图 5）、§8、§9.2（氮磷钾分级表）、§13.4、§14 第 3 行。样稿 ①（演示化验单）、②③ 的“土壤养分（氮磷钾）”卡片、`mockups/…/FIG5.svg`。一期计划：`INSURER_AI_REPORT_PHASE1_PLAN_20261205.md`；二期计划：`INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md`。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。整件事是 **L2**（改 `insurer_*` 文件和权限判断）：合并、发布各要用户单独同意。
- 平台基线：分支 `claude/insurer-crop-reports-20261204`。小程序分支 `claude/mini-soil-nutrients-20261205`（从二期小程序分支合回后的位置开）。
- 两个仓库是**公开**的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实公司名、真实检测机构名（测试里用“示例检测中心”）。
- 地块在代码里的类型是 `FIELD`。
- 只显示**真实化验单**里的数值。探头换算的氮磷钾（41307–41309）不采集、不显示；化验值不写进探头读数那条通道。
- 认不出名字或单位不是 mg/kg 的检测项目，**不显示成氮磷钾**，留在化验单明细里。
- 一次化验都没有的地块显示“**还没有化验数据**”，不显示 0。
- 分级用全国第二次土壤普查养分分级（界线见“数据约定 A”）。页面和报告上“依据”一栏写“**全国第二次土壤普查养分分级**”，不加“不是国家标准”的说明，也**不能写成“国家标准”**。
- 结论只写分级和方向性提示，**不写施肥用量**。
- 采样日期超过 12 个月的，标“**已超过一年**”。
- 保险公司：归“报告和检测资料”这一类；没开这一类、没授权这个地块、或这份化验单还关联了没授权的单元，一律拿不到（404 或“不可用”，和塘口检测资料现在的规矩一致）。
- 养殖公司侧沿用检测资料现有的权限：能看这份资料的人才能看由它得出的化验值。
- 塘口的全部现有功能不变（检测资料的上传、核对、养殖报告）。
- 界面全中文，不出现技术词。正式页面上不出现“演示样例”“演示数据”字样。
- **不要过度测试**；`tests/farm` 全量只在最后一个任务跑一次。禁止 `git stash`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。

## Review Focus

1. **化验单上的写法和别名表差一点**（“碱解氮(N)”“有效磷（P）”“速效钾 ”带括号或空格）：要认得出；“全氮”“全磷”“缓效钾”这些不是这三项的**不能**认成氮磷钾（Task 1 的用例）。
2. **单位不是 mg/kg**（g/kg、%）：不显示成氮磷钾，不能把数值直接拿来分级（Task 1 的用例）。
3. **一份化验单同时关联了已授权和没授权的地块**：保险公司拿不到这份单子的数值和原件（Task 4 的用例）。
4. **放开地块后，有人给地块生成“养殖报告”**：必须拒绝，报告中心的下拉里也不能出现地块（Task 2 的用例）。
5. **数值正好落在分级界线上**（碱解氮 120、150）：结果要固定，前后端一致（Task 1 的用例）。

## 本期不做（都有去处）

- 公司大屏的“四个作物一览”表（样稿 ②）：第 5 期。
- 施肥用量建议、把氮磷钾写进探头：设计稿 §3 已写明不做。
- 检测项目的别名由人在后台维护：本期别名写在代码里一处，以后要加再说。

## 查实的现状（2026-12-05，@ee7c622）

1. 化验结果存在 `farm.lab_document_samples`（`sql/postgresql/farm/111_lab_documents_v2.sql:21`）：`unit_id` 或 `batch_id` 二选一，**数据库不看单元类型**；`active=false` 是已移除的样本；`payload` 是 `{sample:{institution, report_number, sample_number, sample_matrix, species_name, sampled_at, sample_date, report_date, sampling_location}, results:[{name, raw_result, qualifier, value, unit, method, lod, loq, page, analyte_form}], …}`（`quality_report_models.py:57-95`）。`sample_date` 和 `sampled_at` 互斥。
2. `farm.lab_documents`（062 之后）：`status`（`ACTIVE`/`INACTIVE`）、`category`（`LAB_REPORT` 等）、`scope_level`（检测报告固定 `UNIT`）、`unit_ids`、`current_version`。
3. 挡住地块的只有三处：`quality_reports.py:179`（可选单元目录 `u.unit_type='POND'`，返回里没有 `unit_type`）；文字 `lab_models.py:55-56`“每个样本须明确关联一口塘或一个批次”和 `quality_report_models.py:111-114`；网页和小程序的文字。
4. 没有任何代码把检测项目名对到指标或分级；没有“某个单元最近一次化验”的接口。
5. 上传和核对的界面：admin-web 的“检测资料”页（`QualityLabDocuments.tsx`、`QualityLabV2Editor.tsx:90/119/123`）和小程序 `pages/reports/materials/edit/`（`index.wxml:14-15`“关联塘口 / 关联批次”）。平台超级管理员在 admin-web 里被当成公司负责人，**现在就能替公司上传和核对**，不用补。
6. 公司侧按单元列资料：`GET ORG/lab-documents?unit_id=`（`quality_reports.py:850-870`，`pond_documents_sql` + `lab_visibility_sql`，不看单元类型）。看原件：`POST ORG/media/{asset_id}/access-url` → `GET ORG/media/{asset_id}/download`（`authorize_asset`，`quality_reports.py:1037`，不看单元类型）。
7. 保险侧：`GET /insurer/units/{id}/documents`（`insurer_media.py:205`）对地块返回“不可用”；`_document_asset`（`:108`）写死只认塘；资料的范围条件在 `_LAB`（`:67-75`：在用、塘级归属、这个单元在 `unit_ids` 里、且 `unit_ids` 全在授权范围内）。
8. 代码里没有“演示样例”字样，检测资料也没有“测试资料”标记；正式页面不会带出这类字样。
9. 二期做完后：保险侧有 `insurer_api.UNIT_CATEGORIES` 和 `supports`；小程序地块详情（公司侧 `pages/unit`，保险侧 `insurer/unit`）和保险大屏地块面板已经有土壤读数、设备、气象站实测；报告快照里有 `soil.units[]`。

## 数据约定（所有任务共用）

### A. 认名字、认单位、分级（Task 1 产出）

- 三项和别名（按这个顺序匹配，一份样本里同一项有两个结果时取排在前面的别名）：
  - 氮 `N`：碱解氮、水解性氮、速效氮
  - 磷 `P`：有效磷、速效磷
  - 钾 `K`：速效钾
- 名字先整理再比：去掉所有空白；去掉末尾的括号和里面的内容（全角半角都算，例如“碱解氮(N)”“有效磷（P2O5 计）”不算——**括号里有 `P2O5`、`K2O` 的不认**，因为那是换算成氧化物的数，和分级表对不上）；整理后必须和别名**完全相等**。
- 单位先整理再比：去掉空白、转小写；认这几种写法：`mg/kg`、`mg·kg-1`、`mg·kg⁻¹`、`mgkg-1`、`毫克/千克`、`毫克每千克`。其它一律不认。
- 结果的 `qualifier` 必须是 `VALUE`，`value` 能转成非负数。
- 分级界线（mg/kg），**落在界线上的值归到较高的一级**：

| 级别 | 叫法 | 碱解氮 | 有效磷 | 速效钾 |
|---|---|---|---|---|
| 1 | 一级丰富 | >150 | >40 | >200 |
| 2 | 二级较丰富 | 120–150 | 20–40 | 150–200 |
| 3 | 三级中等 | 90–<120 | 10–<20 | 100–<150 |
| 4 | 四级偏低 | 60–<90 | 5–<10 | 50–<100 |
| 5 | 五级缺乏 | 30–<60 | 3–<5 | 30–<50 |
| 6 | 六级极缺 | <30 | <3 | <30 |

- 方向性提示：1、2 级“氮含量充足”；3 级“氮含量中等”；4、5、6 级“氮偏低，建议补充氮肥，具体用量请农技人员确定”（磷、钾同理，换成“磷”“磷肥”、“钾”“钾肥”）。
- 依据的文字：`BASIS = "全国第二次土壤普查养分分级"`。

### B. “最近一次化验”结构（Task 3 产出，公司和保险两侧相同）

```json
{
  "available": true,
  "sampled_on": "2026-12-01",
  "institution": "示例检测中心",
  "document_id": "…", "asset_id": "…",
  "stale": false,
  "basis": "全国第二次土壤普查养分分级",
  "items": [
    {"code": "N", "element": "氮", "name": "碱解氮", "value_text": "85", "unit": "mg/kg", "grade": 4, "grade_label": "四级偏低", "hint": "氮偏低，建议补充氮肥，具体用量请农技人员确定"},
    {"code": "P", "element": "磷", "name": "有效磷", "value_text": "22.5", "unit": "mg/kg", "grade": 2, "grade_label": "二级较丰富", "hint": "磷含量充足"},
    {"code": "K", "element": "钾", "name": "速效钾", "value_text": null, "unit": "mg/kg", "grade": null, "grade_label": null, "hint": "这次化验没有这一项"}
  ]
}
```

- 取哪一次：这个地块的在用样本里（资料在用、分类是检测报告、样本直接关联这个地块），按采样日期从新到旧，取第一份**至少认出一项**的。采样日期 = `sample_date`，没有就取 `sampled_at` 的北京日期，再没有取 `report_date`；三个都没有的排在最后，`sampled_on` 为 `null`（页面写“采样日期未填”）。
- `items` 固定三项、顺序氮磷钾；这次化验里没有的那一项 `value_text`、`grade` 为 `null`。`name` 用化验单上认出的那个别名。
- `stale`：`sampled_on` 距今天（北京日期）超过 12 个月。
- 一份都没有：`{"available": false, "items": []}`。

### C. 接口

- `GET /api/iot/farm/v1/organizations/{organization_id}/units/{unit_id}/soil-nutrients` → 结构 B。要 `lab.read` 或 `lab.edit`，并且只算这个人看得到的资料；单元不是地块报 422。
- `GET /api/iot/farm/v1/insurer/units/{unit_id}/soil-nutrients` → 结构 B。归 `DOCUMENTS`；单元不是地块返回 `{"available": false, "items": []}`。
- `GET /insurer/units/{unit_id}/documents`：地块可用（`reports` 为空，`lab_documents` 照规矩给）。地块资料的原件凭据和下载走现有两条路由。
- `GET ORG/quality-report-options`：`unit_options` 每项多 `unit_type`；地块也在里面，但 `can_generate` 恒为假。
- 报告快照（在二期“数据约定 D”上加）：`soil.units[]` 每项多 `nutrients`：`{"sampled_on", "institution", "stale", "items":[{"code","name","value","grade","grade_label"}]} | null`（取**报告期结束日及以前**最近的一次）。`schema` 仍是 `"ai-report-facts-v2"`，`ENGINE_VERSION` 改成 `"ai-report-engine-v3"`。

### D. 测试代码里的简写和帮手

- 和二期计划“数据约定 E”相同：`PREFIX`、`data`、`error`、`scene.owner` / `scene.org` / `scene.pond` 的含义，`ins`、`grant`、`revoke`，以及 `tests/farm/field_scene.py` 的 `make_field`。二期还没合回时，Task 2、3 自己建 `field_scene.py` 并只写 `make_field`（不带 `crop`）。
- `scene.worker_without_lab`：一个既没有 `lab.read` 也没有 `lab.edit` 的成员（按 `permissions.py` 的角色表挑角色，用 `scene.person(…)` 建）。
- `R(name, value, unit="mg/kg", qualifier="VALUE")`：一条检测结果（Task 1 的测试里定义）。
- 新文件 `tests/farm/soil_lab_scene.py`（Task 3 建，Task 4、8、9 复用）：`soil_lab(scene_or_ins, unit, *, sample_date=None, institution="示例检测中心", results=(), also_units=()) -> SimpleNamespace(document_id, asset_id)`，用属主连接往 `media_assets`、`lab_documents`、`lab_document_versions`、`lab_document_samples` 各插一行（分类检测报告、归属到 `unit` 和 `also_units`、样本只挂 `unit`）；`deactivate(scene, doc)` 把资料改成停用。

## 任务总览与并行

| 批 | 任务 | 说明 |
|---|---|---|
| 一 | T1 认名字和分级、T2 化验单可以挂地块（后端 + 后台网页） | 可同时，都不依赖一期、二期 |
| 二 | T3 最近一次化验（公司接口）（要 T1） | |
| 三 | T4 保险侧接口（要 T3，**还要二期 Task 6 合回**）；T6 小程序公司侧（要 T3 的接口约定，**还要二期 Task 8 合回**） | 可同时 |
| 四 | T5 保险大屏（要 T4，**还要二期 Task 7**）；T7 小程序保险侧（要 T4 的接口约定，**还要二期 Task 9**） | 可同时 |
| 五 | T8 报告加上氮磷钾（**要一期全部和二期 Task 10 合回**）；T9 部署文档和联调 | 先 T8 后 T9 |

---

### Task 1：认名字、认单位、分级

**Files:**
- Create: `src/huahai_iot_farm/soil_nutrients.py`
- Test: `tests/farm/test_soil_nutrients.py`

**Interfaces:**
- Produces:
  - `CODES = ("N", "P", "K")`、`ELEMENTS = {"N": "氮", "P": "磷", "K": "钾"}`、`ALIASES`、`BOUNDS = {"N": (150, 120, 90, 60, 30), "P": (40, 20, 10, 5, 3), "K": (200, 150, 100, 50, 30)}`、`GRADE_LABELS`、`BASIS`
  - `nutrient_code(name: str) -> str | None`、`unit_ok(unit: str | None) -> bool`
  - `grade(code: str, value: Decimal) -> int`、`hint(code: str, grade: int | None) -> str`
  - `pick(results: list[dict]) -> dict[str, dict]`：从一份样本的 `results` 里挑出认得的，返回 `{"N": {"name", "value": Decimal}, …}`（只含认出的）
  - `items(picked: dict) -> list[dict]`：结构 B 里的三项

- [ ] **Step 1: 写失败的测试**

```python
R = lambda name, value, unit="mg/kg", qualifier="VALUE": {"name": name, "value": value, "unit": unit, "qualifier": qualifier}

def test_names_are_recognised_despite_brackets_and_spaces():
    assert [nutrient_code(n) for n in ("碱解氮", "碱解氮(N)", " 水解性氮 ", "有效磷（P）", "速效钾 (K)")] == ["N", "N", "N", "P", "K"]
    assert [nutrient_code(n) for n in ("全氮", "全磷", "缓效钾", "有效磷（P2O5 计）", "速效钾(K2O)", "有机质")] == [None] * 6

def test_only_mg_per_kg_counts():
    assert all(unit_ok(u) for u in ("mg/kg", " MG/KG ", "mg·kg-1", "mg·kg⁻¹", "毫克/千克"))
    assert not any(unit_ok(u) for u in ("g/kg", "%", "", None, "mg/L"))

def test_grades_and_boundaries():
    D = Decimal
    assert [grade("N", D(v)) for v in ("150.1", "150", "120", "119.9", "60", "30", "29.9")] == [1, 2, 2, 3, 4, 5, 6]
    assert [grade("P", D(v)) for v in ("41", "20", "10", "5", "3", "2.9")] == [1, 2, 3, 4, 5, 6]
    assert [grade("K", D(v)) for v in ("201", "150", "100", "50", "30", "12")] == [1, 2, 3, 4, 5, 6]

def test_pick_and_items():
    picked = pick([R("有机质", "21.3", "g/kg"), R("速效氮", "70"), R("碱解氮", "85"), R("有效磷", "22.5"),
                   R("速效钾", "1.2", "g/kg"), R("速效钾", "<30", qualifier="LT")])
    assert {k: (v["name"], v["value"]) for k, v in picked.items()} == {"N": ("碱解氮", Decimal("85")), "P": ("有效磷", Decimal("22.5"))}
    n, p, k = items(picked)
    assert (n["grade_label"], n["hint"]) == ("四级偏低", "氮偏低，建议补充氮肥，具体用量请农技人员确定")
    assert (p["grade"], p["hint"], p["value_text"]) == (2, "磷含量充足", "22.5")
    assert (k["value_text"], k["grade"], k["hint"]) == (None, None, "这次化验没有这一项")
    assert "kg/亩" not in json.dumps([n, p, k], ensure_ascii=False)
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_soil_nutrients.py -q`
- [ ] **Step 3: 实现**（只用标准库；`value_text` 用化验单上的十进制写法，去掉多余的尾零）。
- [ ] **Step 4: 跑测试确认通过** — 预期 4 passed。
- [ ] **Step 5: 提交** — `git commit -m "feat(lab): 土壤氮磷钾化验项目的识别和分级"`

---

### Task 2：化验单可以挂到地块（后端 + 后台网页）

**Files:**
- Modify: `src/huahai_iot_farm/quality_reports.py:171-190`（可选单元目录）和生成养殖报告时核对单元的地方；`src/huahai_iot_farm/lab_models.py:55-56`、`src/huahai_iot_farm/quality_report_models.py:111-114`（两句提示文字）；`admin-web/src/qualityReportTypes.ts:23`、`admin-web/src/QualityLabV2Editor.tsx:90,119,123`、`admin-web/src/QualityLabDocuments.tsx:39,63,83`，以及报告中心里选塘的下拉（只列塘口）
- Test: `tests/farm/test_lab_field_samples_postgres.py`、`admin-web/src/QualityLabV2Editor.test.tsx`（补一条）

**Interfaces:**
- Produces: `quality-report-options` 的 `unit_options` 每项多 `unit_type`，含地块（`can_generate: false`）；给地块生成养殖报告报 422“养殖报告只适用于塘口”。

文字：
- 后端两句提示改成“每个样本须明确关联一口塘、一个地块或一个批次”“请明确选择一口塘、一个地块或一个批次”。
- 网页（`QualityLabV2Editor.tsx`）：“样本归属”下拉（`:123`）的选项前带类型（“塘口 · 东平 / 1 号塘”“地块 · 东平 / 荔枝一区”），空选项写“请选择塘口、地块或明确批次”；报错（`:90`）写“请上传原件、填写资料名称，并为每个样本选择塘口、地块或批次”；资质和其他资料的“所属塘口”多选（`:119`）改叫“所属塘口或地块”，选项同样带类型。
- 网页（`QualityLabDocuments.tsx:39`）：列表上方的筛选下拉标签改成“塘口或地块”，空选项“全部塘口和地块”。
- 归属标签（列表和详情里显示“塘”/“本塘”的地方，网页和小程序都一样）：这份资料关联的单元全是地块时写“地块”，全是塘口时保持原文字，两种都有时写“塘口和地块”；不知道类型时保持原文字。
- 报告中心生成养殖报告的下拉只列 `unit_type === 'POND'`。

- [ ] **Step 1: 写失败的测试**

```python
def test_a_lab_report_can_be_attached_to_a_field(scene):
    field = make_field(scene)
    options = data(scene.owner.get(f"{PREFIX}/organizations/{scene.org}/quality-report-options"))["unit_options"]
    row = next(o for o in options if o["unit_id"] == str(field))
    assert (row["unit_type"], row["can_generate"], row["can_edit_lab"]) == ("FIELD", False, True)
    assert all(o["unit_type"] == "POND" for o in options if o["unit_id"] != str(field))
    saved = scene.owner.post(f"{PREFIX}/organizations/{scene.org}/lab-documents", json=soil_lab_body(scene, unit=field))
    assert saved.status_code == 201
    listed = data(scene.owner.get(f"{PREFIX}/organizations/{scene.org}/lab-documents", params={"unit_id": str(field)}))
    assert [d["document_id"] for d in listed["items"]] == [saved.json()["data"]["document_id"]]

def test_farming_report_is_refused_for_a_field(scene):
    field = make_field(scene)
    made = scene.owner.post(f"{PREFIX}/organizations/{scene.org}/quality-reports", json=report_body(scene, unit=field))
    assert made.status_code == 422
```

```tsx
it('样本的下拉列出塘口和地块，并带类型', async () => {
  renderEditor({ unit_options: [{ ...POND_OPTION, unit_type: 'POND' }, { ...POND_OPTION, unit_id: 'f1', name: '荔枝一区', unit_type: 'FIELD', can_generate: false }] })
  const select = await screen.findByLabelText('样本归属')
  expect(within(select).getByRole('option', { name: /地块 · .*荔枝一区/ })).toBeInTheDocument()
})
```

（`soil_lab_body`、`report_body` 照 `tests/farm/test_lab_api_v2.py:39 v2_body()` 和 `test_quality_report_api.py` 里现成的请求体写；生成报告的路由和请求体以 `quality_report_api.py` 为准。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_lab_field_samples_postgres.py -q`；`cd admin-web && npx vitest run src/QualityLabV2Editor.test.tsx`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试** — 上面两条，加 `uv run pytest tests/farm/test_lab_api_v2.py tests/farm/test_lab_models_v2.py tests/farm/test_quality_report_api.py tests/farm/test_lab_document_category_postgres.py -q` 和 `cd admin-web && npm run typecheck && npx vitest run src/QualityLab*.test.tsx src/QualityReport*.test.tsx`，预期全部通过（断言旧文字的用例跟着改）。
- [ ] **Step 5: 提交** — `git commit -m "feat(lab): 检测资料的样本可以关联地块"`

---

### Task 3：最近一次化验（公司接口）

**Files:**
- Create: `src/huahai_iot_farm/soil_nutrient_reads.py`
- Modify: `src/huahai_iot_farm/api.py`（在单元详情路由旁边加一条）、`src/huahai_iot_farm/permissions.py`（`route_permission`）、`deploy/farm/nginx-farm-route-map.conf.example`
- Test: `tests/farm/test_soil_nutrient_reads_postgres.py`

**Interfaces:**
- Consumes: Task 1 `pick`、`items`、`BASIS`。
- Produces:
  - `latest(tx, unit_id, *, visibility: tuple[str, tuple] | None = None, within: list[str] | None = None, as_of: date | None = None, today: date | None = None) -> dict`（结构 B）。`visibility` 是公司侧的可见性条件（`quality_reports.lab_visibility_sql` 的结果）；`within` 是保险侧的授权单元集合（给了就要求资料的 `unit_ids` 全在里面）；`as_of` 给了就只看采样日期不晚于它的（报告用）。
  - `read(tx, unit_id) -> dict`（公司路由用：查权限、确认是地块、带公司侧可见性）

要点：一条 SQL 取这个地块的候选样本（`lab_document_samples s JOIN lab_documents d JOIN lab_document_versions v`（当前版本，取 `asset_id`）；`d.status='ACTIVE' AND d.category='LAB_REPORT' AND d.scope_level='UNIT' AND s.active AND s.unit_id=%s`），按采样日期从新到旧、再按 `d.updated_at` 从新到旧，最多 50 份；在 Python 里逐份 `pick`，取第一份认出东西的。

- [ ] **Step 1: 写失败的测试**

```python
def test_latest_recognised_sample_wins(scene):
    field = make_field(scene)
    soil_lab(scene, field, sample_date="2026-06-01", results=[R("碱解氮", "130"), R("有效磷", "8"), R("速效钾", "160")])
    newest = soil_lab(scene, field, sample_date="2026-12-01", institution="示例检测中心",
                      results=[R("碱解氮(N)", "85"), R("有效磷", "22.5"), R("有机质", "21.3", "g/kg")])
    soil_lab(scene, field, sample_date="2026-12-03", results=[R("有机质", "20", "g/kg")])      # 更新，但没有氮磷钾
    got = data(scene.owner.get(f"{PREFIX}/organizations/{scene.org}/units/{field}/soil-nutrients"))
    assert (got["available"], got["sampled_on"], got["institution"], got["stale"]) == (True, "2026-12-01", "示例检测中心", False)
    assert got["document_id"] == newest.document_id and got["asset_id"] == newest.asset_id
    assert [(i["code"], i["value_text"], i["grade"]) for i in got["items"]] == [("N", "85", 4), ("P", "22.5", 2), ("K", None, None)]
    assert got["basis"] == "全国第二次土壤普查养分分级"

def test_no_lab_data_inactive_documents_and_old_samples(scene):
    field = make_field(scene)
    url = f"{PREFIX}/organizations/{scene.org}/units/{field}/soil-nutrients"
    assert data(scene.owner.get(url)) == {"available": False, "items": []}
    doc = soil_lab(scene, field, sample_date="2025-10-01", results=[R("速效钾", "90")])
    assert data(scene.owner.get(url))["stale"] is True                       # 超过 12 个月
    deactivate(scene, doc)
    assert data(scene.owner.get(url)) == {"available": False, "items": []}

def test_permission_and_unit_type(scene):
    field = make_field(scene); soil_lab(scene, field, sample_date="2026-12-01", results=[R("速效钾", "90")])
    assert scene.worker_without_lab.get(f"{PREFIX}/organizations/{scene.org}/units/{field}/soil-nutrients").status_code == 403
    assert scene.owner.get(f"{PREFIX}/organizations/{scene.org}/units/{scene.pond}/soil-nutrients").status_code == 422
```

（`soil_lab`、`deactivate` 见“数据约定 D”。）

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_soil_nutrient_reads_postgres.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试确认通过。**
- [ ] **Step 5: 提交** — `git commit -m "feat(farm): 地块最近一次土壤化验的氮磷钾和分级"`

---

### Task 4：保险侧接口（要等二期 Task 6）

**Files:**
- Modify: `src/huahai_iot_farm/insurer_api.py`（`UNIT_CATEGORIES["FIELD"]` 加 `"DOCUMENTS"`）、`src/huahai_iot_farm/insurer_media.py:108-110`（`_document_asset` 里写死“只认塘”的判断改成 `ctx` 的 `supports(tx, "DOCUMENTS")` 同一张表；`/documents` 二期已经改用 `supports`，这里不用再动）并加新路由、`src/huahai_iot_farm/insurer_catalog.py`（“报告和检测资料”的说明加上“地块的土壤化验值”）、`admin-web/src/insurers/insurers.api.ts:106-116`、`deploy/farm/nginx-farm-route-map.conf.example:15-35`
- Test: `tests/farm/test_insurer_soil_nutrients_postgres.py`；改二期 `tests/farm/test_insurer_field_postgres.py` 里“地块的资料不可用”那一句

**Interfaces:**
- Consumes: Task 3 `soil_nutrient_reads.latest(tx, unit_id, within=list(tx.insurer_units))`；二期 `ctx.supports`。
- Produces: `GET /insurer/units/{unit_id}/soil-nutrients`；地块的 `/documents`、原件凭据和下载可用。

要点：新路由 `ctx.unit(request, unit_id, "DOCUMENTS", get, widen=True)`（和 `/documents` 一样要展开授权范围）；资料的范围条件和 `_LAB` 一致，由 `latest` 的 `within` 实现。新路由必须写进 nginx 路由表示例的第一个 map（`tests/farm/test_alert_nginx_routes.py:130` 会查）。

- [ ] **Step 1: 写失败的测试**

```python
def test_insurer_sees_field_nutrients_and_the_original(ins):
    field = make_field(ins)
    doc = soil_lab(ins, field, sample_date="2026-12-01", institution="示例检测中心", results=[R("碱解氮", "85"), R("速效钾", "160")])
    grant(ins, [str(field)], ["PROFILE", "DOCUMENTS"])
    got = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/soil-nutrients"))
    assert [(i["code"], i["grade"]) for i in got["items"]] == [("N", 4), ("P", None), ("K", 2)]
    docs = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/documents"))
    assert docs["available"] is True and docs["reports"] == [] and docs["lab_documents"][0]["asset_id"] == doc.asset_id
    access = ins.client.post(f"{PREFIX}/insurer/units/{field}/media/{doc.asset_id}/access")
    assert access.status_code == 200

def test_category_grant_and_shared_documents(ins):
    field, other = make_field(ins), make_field(ins)
    shared = soil_lab(ins, field, also_units=[other], sample_date="2026-12-01", results=[R("碱解氮", "85")])
    a = grant(ins, [str(field)], ["PROFILE", "READINGS"])
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/soil-nutrients").status_code == 404        # 没开这一类
    b = grant(ins, [str(field)], ["PROFILE", "DOCUMENTS"])
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/soil-nutrients")) == {"available": False, "items": []}   # 单子还关联了没授权的地块
    assert ins.client.post(f"{PREFIX}/insurer/units/{field}/media/{shared.asset_id}/access").status_code == 404
    c = grant(ins, [str(field), str(other)], ["PROFILE", "DOCUMENTS"])
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}/soil-nutrients"))["available"] is True
    for g in (a, b, c): revoke(ins, g)
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/soil-nutrients").status_code == 404

def test_pond_gets_unavailable(ins):
    grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/soil-nutrients")) == {"available": False, "items": []}
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_insurer_soil_nutrients_postgres.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试** — 上面那条，加 `uv run pytest tests/farm/test_insurer_media_postgres.py tests/farm/test_insurer_field_postgres.py tests/farm/test_alert_nginx_routes.py tests/farm/test_insurer_catalog.py -q`，预期全部通过。
- [ ] **Step 5: 提交** — `git commit -m "feat(insurer): 保险公司看地块的氮磷钾化验值和化验单"`

---

### Task 5：保险大屏的“土壤养分”卡片（要等二期 Task 7）

**Files:**
- Create: `admin-web/src/insurerScreen/SoilNutrients.tsx`
- Modify: `admin-web/src/insurerScreen/model.ts`（`UNIT_SECTIONS.FIELD` 加 `'DOCUMENTS'`；加纯函数 `nutrientView(raw)`）、`InsurerPondPanel.tsx`、`insurerScreen.api.ts`（加 `soilNutrients(unitId)` 和演示数据）
- Test: `admin-web/src/insurerScreen/insurerScreen.test.tsx`（补）

**Interfaces:**
- Consumes: `GET /insurer/units/{id}/soil-nutrients`、`/documents`、原件凭据。
- Produces: `nutrientView(raw) -> {available, dateText, institution, stale, basis, cells:[{element, name, valueText, unit, gradeLabel, tone}], lines: string[], assetId}`；`tone`：1、2 级 `ok`，3 级 `plain`，4、5、6 级 `warn`，没有这一项 `muted`。

界面（照样稿 ②③ 的“土壤养分（氮磷钾）”卡片）：标题“土壤养分（氮磷钾）”，旁边小标签“化验值”；三格：项目名、数值、单位、分级；下面“结论：”一行行列出各项的方向性提示；底部“采样日期 2026-12-01 · 示例检测中心 · 依据：全国第二次土壤普查养分分级”和按钮“查看化验单”（走大屏现有的看原件流程）。`stale` 时日期后面加“（已超过一年）”。没有数据时整块写“还没有化验数据”。分级文字用墨色，颜色只用在旁边的小色块上。地块面板的“报告和检测资料”一节：先放这张卡片，下面是资料列表（地块没有“养殖报告”小标题）。

- [ ] **Step 1: 写失败的测试**

```tsx
it('地块面板显示氮磷钾化验值、分级和依据', async () => {
  useDemo({ units: [field({ categories: ['PROFILE', 'DOCUMENTS'] })], nutrients: NUTRIENTS })
  render(<InsurerScreen />); await openUnit('荔枝一区')
  expect(await screen.findByText('土壤养分（氮磷钾）')).toBeInTheDocument()
  expect(screen.getByText('四级偏低')).toBeInTheDocument()
  expect(screen.getByText(/依据：全国第二次土壤普查养分分级/)).toBeInTheDocument()
  expect(screen.queryByText(/国家标准|演示/)).toBeNull()
})

it('没有化验、超过一年、缺一项', () => {
  expect(nutrientView({ available: false, items: [] }).available).toBe(false)
  const v = nutrientView({ ...NUTRIENTS, stale: true })
  expect(v.dateText).toBe('采样日期 2026-12-01（已超过一年）')
  expect(v.cells[2]).toMatchObject({ element: '钾', valueText: '未检', tone: 'muted' })
})

it('没开报告和检测资料就不出现，也不请求', async () => {
  const calls = useDemo({ units: [field({ categories: ['PROFILE', 'READINGS'] })] })
  render(<InsurerScreen />); await openUnit('荔枝一区')
  expect(screen.queryByText('土壤养分（氮磷钾）')).toBeNull()
  expect(calls.paths()).not.toContainEqual(expect.stringMatching(/soil-nutrients/))
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/insurerScreen`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `cd admin-web && npm run typecheck && npx vitest run src/insurerScreen src/insurers && npm run build`。演示模式里对照样稿 ② 看一遍，截图路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(admin-web): 保险大屏地块面板显示氮磷钾化验值"`

---

### Task 6：小程序 — 养殖公司的地块详情和上传页（小程序仓库，要等二期 Task 8）

**Files:**
- Create: `miniprogram/services/soil-nutrients.js`、`miniprogram/components/soil-nutrients/index.{js,json,wxml,wxss}`
- Modify: `miniprogram/pages/unit/index.js`、`index.wxml`、`index.json`（地块详情加卡片）；`miniprogram/pages/reports/materials/edit/index.wxml:14-15,20-21`、`index.js:47,72`、`miniprogram/services/lab-v2.js:14,53,98-115`、`miniprogram/services/lab-category.js:5`（文字）；生成养殖报告选塘的地方只列塘口
- Test: `tests/soil-nutrients.test.js`、`tests/unit-field-page.test.js`（补一条）

**Interfaces:**
- Consumes: `GET /units/{id}/soil-nutrients`；现有 `f.files.download(assetId, {purpose: 'VIEW', scope, active})`。
- Produces: `nutrientView(raw) -> {available, dateText, institution, basisText, cells:[{element, name, valueText, unit, gradeLabel, tone}], lines, assetId, empty}`（内容和 Task 5 的同名函数一致）；组件 `<soil-nutrients value="{{nutrients}}" bind:open="openLab"/>`（Task 7 也用）。

页面和文字：
- 地块详情：在“设备”下面加卡片“土壤养分（氮磷钾）”，样子照样稿 ③；“查看化验单”用现有的看原件流程（`showMenu: false`）。要有 `lab.read` 或 `lab.edit` 才去读、才显示。没有数据写“还没有化验数据”。
- 上传页：“关联塘口”按钮改成“关联塘口或地块”（页面内部的 `mode: 'POND'` 取值不改），选择器标题“选择检测资料所属的塘口或地块”、空着时写“选择塘口或地块”，选项带类型；报错“请为每个样本明确选择一口塘、一个地块或一个批次”“请选择资料对应的塘、地块或批次”；提示“上传后将直接引用到所选塘／批次的报告中。”只在选的是塘或批次时显示；归属标签按 Task 2 那条规矩（全是地块写“本地块”）。

- [ ] **Step 1: 写失败的测试**

```js
test('化验值卡片：三项、分级、提示、依据', () => {
  const v = nutrientView(NUTRIENTS)
  assert.deepEqual(v.cells.map(c => [c.element, c.valueText, c.gradeLabel, c.tone]),
    [['氮', '85', '四级偏低', 'warn'], ['磷', '22.5', '二级较丰富', 'ok'], ['钾', '未检', '', 'muted']])
  assert.equal(v.dateText, '采样日期 2026-12-01')
  assert.equal(v.basisText, '依据：全国第二次土壤普查养分分级')
  assert.ok(v.lines.includes('氮偏低，建议补充氮肥，具体用量请农技人员确定'))
  assert.ok(!JSON.stringify(v).includes('国家标准'))
})

test('没有化验数据和超过一年', () => {
  assert.equal(nutrientView({ available: false, items: [] }).empty, '还没有化验数据')
  assert.equal(nutrientView({ ...NUTRIENTS, stale: true }).dateText, '采样日期 2026-12-01（已超过一年）')
  assert.equal(nutrientView({ ...NUTRIENTS, sampled_on: null }).dateText, '采样日期未填')
})

test('地块详情有检测资料权限才读化验值，塘口详情不读', async () => {
  const field = await openUnit({ unit_type: 'FIELD' }, { permissions: { 'lab.read': true } })
  assert.ok(field.requests.some(p => p.endsWith('/soil-nutrients')))
  const noLab = await openUnit({ unit_type: 'FIELD' }, { permissions: {} })
  assert.ok(!noLab.requests.some(p => p.endsWith('/soil-nutrients')))
  const pond = await openUnit({ unit_type: 'POND' }, { permissions: { 'lab.read': true } })
  assert.ok(!pond.requests.some(p => p.endsWith('/soil-nutrients')))
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd miniprogram && node --test ../tests/soil-nutrients.test.js ../tests/unit-field-page.test.js`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `cd miniprogram && npm test && npm run check && node --test ../tests/lab-materials-page.test.cjs`，预期全部通过（断言旧文字的用例跟着改）。
- [ ] **Step 5: 提交**（小程序仓库）— `git commit -m "feat(miniapp): 地块详情显示氮磷钾化验值，检测资料可以关联地块"`

---

### Task 7：小程序 — 保险公司看地块的化验值（小程序仓库，要等二期 Task 9）

**Files:**
- Modify: `miniprogram/insurer/shared.js`（`UNIT_CATEGORIES.FIELD` 加 `'DOCUMENTS'`）、`insurer/unit/index.js:11-21`（地块的 `DOCUMENTS` 同时读 `/documents` 和 `/soil-nutrients`）、`insurer/unit/view.js:143-153`、`insurer/unit/index.wxml:98-117`、`insurer/unit/index.json`
- Test: `tests/insurer-unit.test.cjs`、`tests/insurer-shared.test.cjs`（各补或改一条）

**Interfaces:**
- Consumes: Task 6 的 `<soil-nutrients>` 和 `nutrientView`；`GET /insurer/units/{id}/soil-nutrients`；现有 `insurer/files.js` 的 `download(f, unitId, assetId, {active})`。

要点：“报告和检测资料”一节对地块：先是化验值卡片，下面是资料分组列表；地块不出现“养殖报告”小标题。“查看化验单”走这一页现有的 `openDocument`（`showMenu: false` 不变，`tests/insurer-unit.test.cjs:179,251` 的断言不动）。`/soil-nutrients` 读失败时卡片写“化验值读取失败”，资料列表照常显示。

- [ ] **Step 1: 写失败的测试**

```js
test('地块开了报告和检测资料：读资料和化验值，显示卡片', async () => {
  const page = await load(fieldUnit({ categories: ['PROFILE', 'DOCUMENTS'] }), { '/units/u1/soil-nutrients': NUTRIENTS, '/units/u1/documents': DOCS })
  assert.deepEqual(page.requests.sort(), ['/units/u1', '/units/u1/documents', '/units/u1/soil-nutrients'])
  const section = page.data.sections.DOCUMENTS
  assert.equal(section.nutrients.cells[0].gradeLabel, '四级偏低')
  assert.equal(section.showReports, false)
})

test('塘口不读化验值', async () => {
  const page = await load(pond({ categories: ['PROFILE', 'DOCUMENTS'] }))
  assert.ok(!page.requests.includes('/units/u1/soil-nutrients'))
  assert.equal(page.data.sections.DOCUMENTS.showReports, true)
})

test('supports：地块有报告和检测资料', () => {
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'DOCUMENTS'), true)
  assert.equal(s.supports({ unit_type: 'FIELD' }, 'ALERTS'), false)
})
```

- [ ] **Step 2: 跑测试确认失败** — `node --test tests/insurer-*.test.cjs`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑检查** — `node --test tests/insurer-*.test.cjs && cd miniprogram && npm test && npm run check`，预期全部通过。
- [ ] **Step 5: 提交**（小程序仓库）— `git commit -m "feat(miniapp/insurer): 保险公司看地块的氮磷钾化验值"`

---

### Task 8：报告加上氮磷钾（要等一期全部和二期 Task 10 合回）

**Files:**
- Modify: `src/huahai_iot_farm/ai_report_facts.py`、`ai_report_charts.py`、`ai_report_pdf.py`、`ai_report_llm.py`、`ai_report_standards.py`、`ai_report_worker.py`（`ENGINE_VERSION = "ai-report-engine-v3"`）、`tests/farm/fixtures/ai_report_payload.json`
- Test: `tests/farm/test_ai_report_facts.py`、`test_ai_report_charts.py`、`test_ai_report_pdf.py` 各补一条

**Interfaces:**
- Consumes: Task 3 `soil_nutrient_reads.latest(tx, unit_id, as_of=period_end)`；Task 1 `BOUNDS`、`GRADE_LABELS`、`BASIS`。
- Produces:
  - 快照 `soil.units[].nutrients`（见“数据约定 C”）
  - `ai_report_charts.nutrient_chart(rows: list[dict]) -> Drawing`，`rows = [{"label": "地块A 荔枝一区", "N": "85" | None, "P": …, "K": …}]`
  - `ai_report_standards.STANDARDS["NPK"] = ("", "全国第二次土壤普查养分分级")`

规则：
- 取数：授权开了“报告和检测资料”（能出报告的授权都开了）时，每个地块取**报告期结束日及以前**最近的一次；生成任务在公司的任务身份下读，不带保险侧的范围条件（报告本身只含授权范围内的地块；化验单上还有别的地块不影响这一个地块的数值）。
- 第四节（乙）在土壤表后面加“氮磷钾化验值”表：地块、作物、采样日期、检测机构、碱解氮 / 有效磷 / 速效钾（数值和分级）；没有化验的地块那一行写“还没有化验数据”；超过一年的日期后加“（已超过一年）”。表下一句“分级依据：全国第二次土壤普查养分分级。”
- 图 5（照 `FIG5.svg`）：氮、磷、钾各一条横向分级色带，六段从浅到深用同一个色相；各地块的值是色带上的点，点旁写“地块名 数值”；数值超出色带右端的画在右端并照写数值；没有化验值的地块不画点。所有地块都没有化验值时不出这张图。文字用墨色。
- 第八节“依据的标准”里这一条只写“全国第二次土壤普查养分分级”，前面不带编号，**不出现“国家标准”四个字**。
- AI 证据：各地块三项的数值和分级（地块用代称）。AI 的风险提示里可以引用“氮偏低”这类分级，不得出现用量（一期的校验规则已经禁“用药”等词；再加禁词 `公斤/亩`、`kg/亩`、`斤/亩`）。

- [ ] **Step 1: 写失败的测试**

```python
def test_snapshot_takes_the_latest_lab_values_up_to_period_end():            # test_ai_report_facts.py
    labs = {"f-a": [lab("2026-11-20", N="85", P="22.5"), lab("2026-12-20", N="140")], "f-b": []}
    p = extract(Store(context=CTX_TWO_FIELDS, soil=SOIL_ROWS, labs=labs), JOB)       # 报告期到 2026-12-16
    a, b = p["soil"]["units"]
    assert a["nutrients"]["sampled_on"] == "2026-11-20"
    assert [(i["code"], i["value"], i["grade"]) for i in a["nutrients"]["items"]] == [("N", "85", 4), ("P", "22.5", 2), ("K", None, None)]
    assert b["nutrients"] is None

def test_nutrient_chart_draws_only_plots_with_values():                        # test_ai_report_charts.py
    d = nutrient_chart([{"label": "地块A", "N": "85", "P": "22.5", "K": None}, {"label": "地块B", "N": None, "P": None, "K": None}])
    assert renderPDF.drawToString(d)[:4] == b"%PDF"
    assert sum(isinstance(n, Circle) for n in d.getContents()) == 2

def test_pdf_shows_values_basis_and_never_says_national_standard(tmp_path, payload):   # test_ai_report_pdf.py
    text = render_text(tmp_path, payload)
    assert "氮磷钾化验值" in text and "四级偏低" in text and "还没有化验数据" in text
    assert "全国第二次土壤普查养分分级" in text
    assert "国家标准全国第二次" not in text and "kg/亩" not in text
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/farm/test_ai_report_facts.py tests/farm/test_ai_report_charts.py tests/farm/test_ai_report_pdf.py -q`
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑测试** — `uv run pytest tests/farm -q -k ai_report`，预期全部通过。导出一份带氮磷钾的 PDF，对照样稿 ⑤ 和 `FIG5.svg` 用眼睛看一遍，路径写进任务报告。
- [ ] **Step 5: 提交** — `git commit -m "feat(ai-report): 报告的土壤监测加上氮磷钾化验值和图 5"`

---

### Task 9：部署文档、联调和验收记录

**Files:**
- Modify: `docs/DEPLOYMENT.md`（加一节“氮磷钾化验值”）
- Create: `docs/plans/INSURER_SOIL_NUTRIENTS_PHASE3_ACCEPTANCE_20261205.md`
- Test: `tests/farm/test_soil_nutrients_end_to_end_postgres.py`（一条）

`docs/DEPLOYMENT.md` 新节写清：
1. 本期**没有数据库迁移**。顺序：后端 → 网页 → 小程序。要在二期（081–082）上线之后。
2. nginx：`/units/{id}/soil-nutrients`（公司侧）和 `/insurer/units/{id}/soil-nutrients`，边缘和中继两层都要加。
3. 回退：退回上一个后端和网页版本即可，数据不用动（已经挂到地块的化验单留着不受影响）。
4. 上线后平台管理员要做的事：在后台“检测资料”里上传土壤化验单，样本选对应的地块，核对检测项目的名字和单位（单位要是 mg/kg）；在保险授权里给地块开“报告和检测资料”。

- [ ] **Step 1: 写一条贯通测试并跑通。** 场景：建地块 → 通过接口上传一份土壤化验单并关联到地块（结果含碱解氮、有效磷、速效钾和一项单位是 g/kg 的有机质）→ 公司成员读到三项数值、分级、采样日期、机构，能换到原件的下载凭据 → 保险人员没开“报告和检测资料”时 404，开了以后读到同样的数值、能下载原件 → 另一个没有化验的地块返回“不可用” → 同基地塘口的检测资料列表和原件下载和之前一样。
- [ ] **Step 2: 跑一次 `tests/farm` 全量**（`uv run pytest tests/farm -q -p no:cacheprovider`）和 admin-web 的 `npm run typecheck && npm test && npm run build`，新增失败（应为 0）写进验收记录。
- [ ] **Step 3: 用眼睛看。** 后台“检测资料”编辑页、保险大屏的卡片、小程序两处地块详情和上传页各截一张图，对照样稿 ②③；有一期和二期的报告部分时再出一份带氮磷钾的 PDF。
- [ ] **Step 4: 写验收记录**，分开列：自动测试结果；截图位置；**没有做的**（真机、真实化验单的识别效果）；设计稿 §14 第 3 行每一条的对应证据。
- [ ] **Step 5: 提交** — `git commit -m "docs(plans): 氮磷钾化验值第 3 期部署步骤和验收记录"`

---

## 留给用户的事（上线前后）

1. 合并、发布、改 nginx、上传小程序：每一步都要你单独同意。
2. 送检土样，拿到化验单后由平台管理员上传并关联到地块。化验单上三项的单位要是 mg/kg，名字是“碱解氮 / 水解性氮 / 速效氮”“有效磷 / 速效磷”“速效钾”之一，系统才会显示成氮磷钾。
3. 在保险授权里给地块开“报告和检测资料”。
