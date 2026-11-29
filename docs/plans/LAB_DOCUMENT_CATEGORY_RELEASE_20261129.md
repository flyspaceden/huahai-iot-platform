# 资质与检测资料：分类与归属 发布清单（2026-11-29，**未发布，需用户逐次放行**）

设计：`LAB_DOCUMENT_CATEGORY_DESIGN_20261129.md`；计划：`LAB_DOCUMENT_CATEGORY_PLAN_20261129.md`。

| 部分 | 来源 |
|---|---|
| 后端 + 迁移 062 + 网页 / 大屏 | 平台分支 `claude/doc-category`（基于 514fe78），发布前以最终提交 SHA 打标签 |
| 小程序 | 小程序分支 `claude/mini-doc-category`（基于 98d6e39，提交 4cd4a6d） |

本次不改 nginx：新增的只是已有接口的查询参数和返回字段（`/lab-documents` 的 `category`、`scope_level`、`station_id`，`quality-report-options` 的 `station_options`、`can_edit_company_lab`），大屏资料路径不变。

## 发布顺序（不能调换）

1. **备份**：生产库 `pg_dump`（至少 `farm.lab_documents`、`farm.lab_document_versions`、`farm.invalidate_quality_reports` 函数定义），记下当前 API / worker release 目录和网页当前 `index.html`。
2. **执行迁移 062**：`sql/baseline/next/062_lab_document_category.sql`（可重复执行）。**必须先于新后端代码**：新代码读写 `category`、`scope_level`、`station_ids`、`valid_until` 四列，没有这些列会直接报错。旧后端在 062 之后照常工作（新列有默认值，已有资料全部是“塘级检测报告”）。
   - 执行后核对：`SELECT category,scope_level,count(*) FROM farm.lab_documents GROUP BY 1,2` 只有 `LAB_REPORT / UNIT`。
3. **后端换新 release 并重启**：管理 API（`huahai-iot-admin`）和同一份代码的 worker——检测资料识别（`huahai-farm-lab-documents`）、质量报告（`huahai-farm-quality-reports`，含 `@` 实例）。识别 worker 不重启的话，新识别结果仍写旧的扫描件提示（接口两句都认，不出错，只是文案旧）。
4. **网页（后台 + 大屏）**：新资源增量上传到静态目录，**不覆盖、不删旧的带 hash 文件**，最后一步替换 `index.html`。必须在第 3 步之后：新网页靠 `station_options` 决定能否选“基地”归属，旧后端没有这一项时只能选公司/塘，不会出错但功能不全。
5. **小程序**：上传开发版 → 用户体验版验收 → 提审。必须在第 3 步之后。旧版小程序不带 `category` 保存，后端按检测报告处理，行为不变，所以新后端上线后旧小程序可以继续用。

## 注意

- **大屏资料分页游标会失效一次**：后端分页把游标和查询语句绑定，本次查询变了。发布瞬间正打开着“更多资料”的大屏，再翻页会得到 409（游标已变化），网页提示刷新后重新读第一页即可，不影响数据。
- 大屏分段（资质证照 / 检测报告 / 其他资料）在网页里按已读到的行排；翻页后新行会插进已显示的段。
- 库里已存的识别结果可能仍带旧提示“部分图像内容尚未识别……”，接口过滤过时提示时新旧两句都认，不需要改数据。

## 回退（按发布的反方向；每步只回退到上一步状态）

| 步骤 | 回退做法 | 前提 / 说明 |
|---|---|---|
| 5 小程序 | 体验版切回上一开发版；已提审的撤回审核 | 无数据影响 |
| 4 网页 | 把 `index.html` 换回备份的旧文件（旧 hash 资源没删，直接生效） | 无数据影响 |
| 3 后端 | API 和 worker 的 release 指回旧目录，重启 | 旧后端不认识公司级 / 基地级资料：这类资料在旧后端里**看不到**（旧代码只按 `unit_ids` 里的塘查，这两级的 `unit_ids` 为空），但数据还在；塘级资质/其他资料在旧后端里按普通资料显示（没有样本）。回到新后端后恢复 |
| 2 迁移 062 | `sql/baseline/next/rollback/062_lab_document_category_down.sql` | **只有库里没有非默认数据才能回退**：没有资质/其他资料、没有公司级/基地级资料、没有填有效期。脚本先检查，有这类数据就报错停止，不删任何数据。已经有人上传了这类资料时，不回退 062，只回退代码（062 对旧后端无害） |

## 发布后检查

- 后台“检测资料”页：分类列、分类筛选可用；新建一份公司级“资质证照”，不出现样本和识别进度。
- 小程序塘口页进“检测资料”：能看到公司级 + 本基地级 + 本塘资料，每条带“公司 / 基地 / 本塘”标签。
- 大屏某口塘“品质与安全检测”：按三段显示，预览、下载正常。
- 质量报告：资质/其他资料不出现在“机构检测原件引用”里，新建资质资料不触发报告重算。
