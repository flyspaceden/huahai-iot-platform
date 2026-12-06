# 氮磷钾化验值第 3 期 本机验收记录（2026-12-06）

状态：**本机贯通测试、全量测试对照、本机眼看已做完。没有部署，没有碰任何服务器或线上库。**

对应设计与计划：`docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（验收标准见 §14 第 3 行）、
`docs/plans/INSURER_SOIL_NUTRIENTS_PHASE3_PLAN_20261205.md`（Task 9）。部署步骤在 `docs/DEPLOYMENT.md` §16.12。

本期和第 2 期在同一个分支、同一次测试里验收（被测代码、测试库、全量对照、admin-web 和小程序结果都相同），
共用部分见 `docs/plans/INSURER_FIELD_BASE_PHASE2_ACCEPTANCE_20261205.md` 第 1、3 节，这里只写本期自己的部分。
本记录里的公司名、保险公司名、手机号全部是测试自动生成的假值；化验机构名用“示例检测中心”。

---

## 1. 贯通测试（新增 `tests/farm/test_soil_nutrients_end_to_end_postgres.py`，提交 `9b60ca2`）

一条用例，走真实 HTTP（公司接口、保险接口）：

1. 先给东平 1 号塘传一份水质化验单、给保险公司开这口塘的“报告和检测资料”，存下塘口在公司侧和保险侧的检测资料列表和两边的原件下载结果。
2. 公司接口建地块“荔枝一区”；照 `test_insurer_media_postgres` 的写法上传一份化验单图片（拿上传凭据、传文件、确认），
   样本关联到地块，结果四项：碱解氮 85、有效磷 22.5、速效钾 160（mg/kg），有机质 21.3（g/kg）。
3. **不填日期**正式保存 → 422，提示“地块的土壤化验要填采样日期或报告日期”；填采样日期（6 天前）→ 201。
4. 公司成员：`…/units/{id}/soil-nutrients` 三项依次是 N 85 四级、P 22.5 二级、K 160 二级（有机质不算进来）；采样日期、
   机构“示例检测中心”、`stale=false`、分级依据“全国第二次土壤普查养分分级”、`document_id` / `asset_id` 对得上；换凭据下载到的原件字节和上传的完全相同。
5. 保险人员：只开“读数”时氮磷钾和原件凭据都 404；开“报告和检测资料”后返回和公司侧**完全相同**，检测资料列表里有这份化验单，
   走保险侧原件流程（`…/insurer/units/{id}/media/{asset}/access` → 下载）拿到同一份文件（即“查看化验单”对地块可用）。
6. 另一块没有化验的地块：公司侧和保险侧都返回 `{"available": false, "items": []}`（页面显示“还没有化验数据”）。
7. 收回授权后氮磷钾和原件都 404；塘口的检测资料列表和两边原件下载和第 1 步完全相同。

## 2. 自动测试结果

| 范围 | 结果 |
|---|---|
| 贯通测试，跑完全量的库（56411）和只有表结构的新库（56413，077 底子 + 078–083）各一次 | 都 passed |
| 本期新增的测试（`test_soil_nutrients.py`、`test_soil_nutrient_reads_postgres.py`、`test_insurer_soil_nutrients_postgres.py`、`test_lab_field_samples_postgres.py`、`test_ai_report_soil.py`、`test_ai_report_field_rows_postgres.py` 的化验部分） | 在 `tests/farm` 全量里都通过（不在失败名单里） |
| `tests/farm` 全量之前 / 之后对照、admin-web、小程序 | 和第 2 期同一次，见第 2 期记录第 3 节；新增失败的说明也在那里 |

小程序除了 `npm test`，还要单独跑 `node --test tests/*.test.cjs`（`npm test` 不跑这些；保险侧的氮磷钾卡片测试在 `tests/insurer-unit.test.cjs` 里），
本次 435 / 435 passed。地块详情的化验卡片测试在 `tests/soil-nutrients.test.js`（`npm test` 会跑）。

本期**没有数据库迁移**，不需要迁移演练。

## 3. 用眼睛看

截图和 PDF 都在主工作区 `.superpowers/sdd/INSURER_FIELD_BASE_PHASE2_PLAN_20261205/task-11-shots/`（不进仓库）：

- `p3-admin-lab-editor-field.png`：后台“检测资料”编辑页，样本归属选“地块 · 示例基地 / 荔枝一区”，机构“示例检测中心”，填了采样日期。
  （本机演示模式下检测资料接口是用浏览器里的假接口补的，没有走真实后端。）
- `p2p3-insurer-screen-field.png`：保险大屏地块面板里的氮磷钾卡片（三项数值、分级、采样日期、机构、查看化验单入口）。
- `report-fields-npk.pdf`（5 页）和 `report-fields-npk-p-1…5.png`：带氮磷钾的报告。“四（乙）、土壤监测”下有“氮磷钾化验值”表：
  荔枝一区 / 荔枝 / 采样日期 / 示例检测中心 / 碱解氮 85 四级偏低、有效磷 22.5 二级较丰富、速效钾 160 二级较丰富，
  “分级依据：全国第二次土壤普查养分分级”；图 7 三项在六级色带里的位置；风险提示里有“荔枝一区碱解氮四级偏低……”；
  “数据说明”里有“有 1 份化验单未填采样日期，未列入本期”（造数时另放了一份没有日期的化验单）。

对照样稿 ②③：卡片和表格的内容、顺序一致。**小问题**（不影响验收）：图 7 点旁写“地块A 荔枝一区”“地块A 85”，表格里只写“荔枝一区”，
图上的“地块A”前缀是代号，可以考虑去掉。

## 4. 设计稿 §14 第 3 行逐条对应

| 验收条目 | 证据 |
|---|---|
| 上传一张土壤化验单并关联到地块，地块详情出现三项化验值、分级、日期和原件入口 | 贯通测试第 2–5 步（公司侧和保险侧三项、分级、采样日期、机构、原件下载）；`test_soil_nutrient_reads_postgres`、`test_soil_nutrients.py`（分级）；小程序 `tests/soil-nutrients.test.js`；截图 `p2p3-insurer-screen-field.png`。**小程序页面没有截图**（见第 5 节） |
| 没有化验的地块显示“还没有化验数据” | 贯通测试第 6 步（`{"available": false, "items": []}`）；小程序 `soil-nutrients.test.js`（这个返回显示“还没有化验数据”） |
| 保险公司没开“报告和检测资料”时看不到 | 贯通测试第 5、7 步（只开读数时 404、收回后 404）；`test_insurer_soil_nutrients_postgres::test_category_grant_and_shared_documents` |
| （新规则）地块化验没填日期不能正式保存；报告不列没有日期的、并写明几份 | 贯通测试第 3 步（422 和提示原文）；`test_lab_field_samples_postgres::test_field_npk_needs_a_date_before_it_counts`；`test_ai_report_field_rows_postgres::test_lab_values_and_undated_count_under_the_report_task_identity`；PDF 数据说明 |

## 5. 没有做的

- **小程序截图未做（需要开发者工具登录）**：地块详情的化验卡片、保险侧地块的化验卡片、上传页都只有单元测试，没有在微信开发者工具里看过。
- **真机**：没有在手机上看过。
- **真实化验单的识别效果**：没有拿真实的国标土壤化验单试图片识别；贯通测试的化验结果是直接填的。
  识别出来的名字或单位不对（如以 P₂O₅ / K₂O 计、单位 g/kg）时不会显示成氮磷钾，要平台管理员上传后核对（§16.12.4）。
- 后台“检测资料”编辑页的截图用的是演示模式 + 浏览器假接口，不是真实后端。
- 没有部署，没有合并，没有推送。
