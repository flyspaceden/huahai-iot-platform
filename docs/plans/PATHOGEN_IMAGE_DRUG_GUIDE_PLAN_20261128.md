# 病原知识库配图 + 国标用药建议 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 21 条病原配上真实图片和按国家标准整理的用药建议；大屏显示简明版，小程序显示详细版（受开关控制）。

**Architecture:** 内容仍放在 `src/huahai_iot_admin/data/pathogen_knowledge.json`，图片放在同目录的 `pathogen_media/`，两端共用这一份。大屏通过 Vite 把 JSON 和图片打进网页。小程序通过现有 `GET …/knowledge` 新增的 `pathogens` 字段取内容，通过一个新的带登录图片路由取图。不改数据库。

**Tech Stack:** Python 3 / FastAPI / pytest（uv）；React 19 + Vite + vitest（admin-web）；微信小程序原生 + node 测试脚本；cwebp 压图。

**Spec:** `docs/plans/PATHOGEN_IMAGE_DRUG_GUIDE_DESIGN_20261128.md`（执行者必须同时读设计稿和本计划）

## Global Constraints

- 平台工作目录 `huahai-iot-platform-pathogen-guide-20261128`，分支 `claude/pathogen-guide`（基于 236a15e）。小程序在任务 6 新建工作目录 `huahai-iot-miniapp-pathogen-20261128`，分支 `claude/mini-pathogen`，基于 `claude/mini-koi` 9d60430。
- 只在本地开发和验证。部署、上传小程序、推送都要另外得到用户同意。
- **只列适应证和适用品种都对得上的药**。查不到一手原文的，剂量和休药期写 `见产品说明书`。病毒条目只列疫苗和原文主治该病毒病的国家批准中药，不列化学药（用户 2026-11-28 裁定）。公告 250 号里的禁用药不能出现在 `drugs` 里。
- 剂量、休药期照抄原文，不换算，不给“推荐值”。
- 图片只用公有领域 / CC0 / CC BY / CC BY-SA / 机构明确允许转载的真实照片，不用 AI 生成的图。**下载前先把候选清单交给用户点头。**
- 免责声明全文（两端一致，一个字不改）：
  `以上用药为参考建议，不构成诊疗处方。用药前请核对药品说明书，并咨询执业兽医；处方药须凭执业兽医处方使用。因用药产生的后果由使用者自行承担，平台不承担法律责任。`
- 小程序详细用药开关：环境变量 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`，只有等于 `true` 才算打开，默认关闭。关闭时接口**不返回** `dose` / `course` / `withdrawal` / `not_for` / `notes` 这五个字段。
- 不改现有 `items`（饲料知识）的返回形状，不改 045 函数，不删 `farm-20261128-market`。
- 界面全部用中文，沿用两端现有的设计令牌和三态写法（加载中 / 出错 / 无权限）。
- **不要过度测试**（仓库 `CLAUDE.md`）：每个任务只写证明主流程和权限安全的少量用例。审查类子代理用 Sonnet + high；小问题只记录，不单独开修复轮。全量测试只在任务 7 跑一次。
- 提交信息沿用 `type(scope): 描述`，末尾加 `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`。

## Review Focus

1. 新小程序遇到旧后端（返回里没有 `pathogens`）：页面只显示饲料知识，不报错。→ 任务 6 测试
2. 图片下载失败或断网：显示占位图，文字和用药照常可读。→ 任务 6 测试
3. 开关关闭时，剂量等五个字段不出现在接口返回里（不只是前端隐藏）。→ 任务 4 测试
4. 图片路由的文件名带 `../` 或不在目录清单里：返回 404，读不到目录外的文件。→ 任务 4 测试
5. 没有图、没有药的条目：显示“图片待补”“目前没有国家批准的针对性药物”，不留空白。→ 任务 5、6 测试

## File Structure

平台仓库：
- `docs/plans/PATHOGEN_DRUG_TABLE_20261128.md`（新建）：用药对照表，每格带出处。
- `docs/plans/PATHOGEN_IMAGE_CANDIDATES_20261128.md`（新建）：图片候选清单和最终采用清单。
- `src/huahai_iot_admin/data/pathogen_knowledge.json`（改）：加 `images`、`treatment`、`drug_guide`，升版本。
- `src/huahai_iot_admin/data/pathogen_media/*.webp`（新建）：大图 `<id>-<n>.webp`，小图 `<id>-<n>-thumb.webp`。
- `pyproject.toml`（改）：package-data 加 `data/pathogen_media/*.webp`。
- `src/huahai_iot_admin/pathogen_guide.py`（新建）：读目录、裁剪成接口形状、校验图片文件名。
- `src/huahai_iot_admin/farm_read.py`（改）：`knowledge` 分支加 `pathogens`。
- `src/huahai_iot_farm/api.py`（改）：加图片路由。
- `deploy/farm/nginx-farm-route-map.conf.example`（改）：加一条白名单。
- `tests/test_pathogen_catalog.py`、`tests/farm/test_pathogen_guide_api.py`（新建）。
- `admin-web/src/pathogenMedia.ts`、`admin-web/src/PathogenDrugGuide.tsx`、`admin-web/src/PathogenDrugGuide.test.tsx`（新建）；`admin-web/src/PathogenKnowledge.tsx`、`admin-web/src/pathogen-knowledge.css`（改）。
- `docs/DEPLOYMENT.md`（改）：加一节上线步骤。

小程序仓库：
- `miniprogram/services/knowledge-media.js`（新建）：带登录下载图片，带缓存。
- `miniprogram/pages/knowledge/index.{js,wxml,wxss}`（改）：两个页签 + 病原列表。
- `miniprogram/pages/knowledge/pathogen.{js,json,wxml,wxss}`（新建）：病原详情。
- `miniprogram/app.json`（改）：登记新页面。
- `tests/knowledge-pathogen.test.cjs`（新建）。

---

### Task 1: 用药对照表（只查资料，不写代码）

**Files:**
- Create: `docs/plans/PATHOGEN_DRUG_TABLE_20261128.md`

**Interfaces:**
- Produces: 一张 21 条病原的表，任务 3 照着它写 JSON。每味药一行，列为：病原 id ｜ 药名 ｜ 类型（CHEMICAL / TCM / VACCINE / DISINFECTANT）｜ 是否处方药 ｜ 适用对象（原文）｜ 用法用量（原文）｜ 疗程（原文）｜ 休药期（原文）｜ 禁用对象（原文）｜ 注意事项 ｜ 出处（来源 id + 条款或页码 + 网址）。另有三张小表：每条病原的 `status` 和一句话 `summary`；预防措施；禁用药摘要（公告 250 号中与水产有关的条目）。文首列出所有来源，写明版本、发布日期、是否现行。

- [ ] **Step 1: 查现行依据。** 用 WebSearch / 网页读取逐项确认并记录网址：农业农村部最新一版《水产养殖用药明白纸》（写明年份和 1 号、2 号）；农业农村部公告第 250 号；GB 31650-2019 与 GB 31650.1-2022；SC/T 1132-2016 是否现行；中国兽药信息网“国家兽药基础数据库”里的兽药质量标准和说明书范本。发现被替代或废止的，记下现行的那一个。
- [ ] **Step 2: 逐条病原填表。** 规则：
  - 只有一手来源写明该适应证、且适用对象包含该病原宿主的药才列。
  - 查不到一手原文的格子写 `见产品说明书`。
  - 病毒 4 条：`status=VACCINE_PREVENTION`，列国家批准的疫苗和原文主治该病的中药，其余写预防措施。
  - 副溶血性弧菌、霍乱弧菌、沙门氏菌、金黄色葡萄球菌、肝吸虫囊蚴：`status=NOT_IN_FISH`，不列药。
  - 查不到批准药物的：`status=NO_APPROVED_DRUG`。其余：`status=APPROVED_DRUGS`。
- [ ] **Step 3: 独立核对。** 派一个审查子代理（Sonnet + high），只给它这张表。让它逐格打开出处核对四件事：出处里确有这味药、这个适应证、这个剂量；标准现行有效；药不在公告 250 号里；适用对象与病原宿主对得上。它只报告对不上的格子。
- [ ] **Step 4: 处理核对结果。** 对不上的格子改成 `见产品说明书`，或者删掉这味药；不凭印象修正。在表尾记下删改了哪些以及原因。
- [ ] **Step 5: 提交。** `git add docs/plans/PATHOGEN_DRUG_TABLE_20261128.md && git commit -m "docs(pathogen-guide): 用药对照表（逐格带出处，已独立核对）"`

### Task 2: 图片（候选清单 → 用户点头 → 下载压缩）

**Files:**
- Create: `docs/plans/PATHOGEN_IMAGE_CANDIDATES_20261128.md`
- Create: `src/huahai_iot_admin/data/pathogen_media/*.webp`
- Modify: `pyproject.toml:41`

**Interfaces:**
- Produces: 图片文件 `<病原id>-<序号>.webp`（长边 800px）和 `<病原id>-<序号>-thumb.webp`（长边 240px），序号从 1 起；清单文档里每张图有 `file / kind(MICROSCOPE|SYMPTOM|EM) / caption / credit / license / source_url`，任务 3 照抄进 JSON。

- [ ] **Step 1: 找候选。** 每条病原找 1～3 张，来源限 Wikimedia Commons、政府或学术机构公开图库等。逐张打开原始页面，确认授权和作者，确认图里就是这个病原或这个病的症状。写进清单：建议文件名、原图网址、作者、授权、原图大小、图片说明。找不到合格图片的条目写“图片待补”。
- [ ] **Step 2: 交给用户确认。** 把清单一次性发给用户（文件名、来源、大小），**得到同意后**才下载。用户划掉的不下载。
- [ ] **Step 3: 下载并压缩。** 每张原图下载到会话临时目录里各自的新空目录，用 `cwebp -q 80 -resize` 生成大图和小图，放进 `src/huahai_iot_admin/data/pathogen_media/`。单张大图不超过 120KB，超了就降质量。原图不进仓库。
- [ ] **Step 4: 更新打包配置。** `pyproject.toml` 的 `huahai_iot_admin` package-data 加上 `"data/pathogen_media/*.webp"`。
- [ ] **Step 5: 在清单里记录最终采用的图，并提交。** `git add docs/plans/PATHOGEN_IMAGE_CANDIDATES_20261128.md src/huahai_iot_admin/data/pathogen_media pyproject.toml && git commit -m "feat(pathogen-guide): 病原图片（公开授权，带出处）"`

### Task 3: 把内容写进知识库 + 结构校验

**Files:**
- Modify: `src/huahai_iot_admin/data/pathogen_knowledge.json`
- Test: `tests/test_pathogen_catalog.py`

**Interfaces:**
- Consumes: 任务 1 的对照表、任务 2 的图片清单。
- Produces（JSON 形状，任务 4、5 依赖）：
  - `entries[].images: [{file, thumb, kind, caption, credit, license, source_url}]`，可以是空数组。
  - `entries[].treatment: {status, summary, drugs: [{name, type, prescription, applies_to, indication, dose, course, withdrawal, not_for, notes, basis: [sourceId]}], prevention: [str], basis: [sourceId]}`。
  - 顶层 `drug_guide: {version, reviewed_on, mingbaizhi_edition, disclaimer, banned: [{name, basis}]}`（banned = 公告 250 号 + 明白纸 1 号停用兽药）。`indication` 为适应证原文，任何时候都返回（不受开关影响）。
  - 顶层 `version` 改为 `2026.11.28-r1`（实际完成日不同就用实际日期）。

- [ ] **Step 1: 写会失败的校验测试** `tests/test_pathogen_catalog.py`，共三条：

```python
def test_every_entry_has_images_and_treatment():
    # 每条都有 images（列表）和 treatment；status 属于四个枚举；summary 非空
    # APPROVED_DRUGS → drugs 非空；NO_APPROVED_DRUG / NOT_IN_FISH → drugs 为空
    # category == "virus" 的条目，drugs 里只允许 type in ("VACCINE", "TCM")

def test_every_drug_is_sourced_and_not_banned():
    # 每味药：name / applies_to / dose / withdrawal 为非空字符串；type 属于四个枚举；
    # prescription 是布尔；basis 非空且每个 id 都在顶层 sources 里
    # 药名不包含 drug_guide.banned 里任何一个 name
    # drug_guide.disclaimer 等于 Global Constraints 里的全文

def test_every_image_file_exists_with_license():
    # file 和 thumb 都在 data/pathogen_media/ 下真实存在，文件名匹配 ^[a-z0-9-]{1,64}\.webp$
    # 大图不超过 120 * 1024 字节；credit、license 非空；source_url 以 https:// 开头
```

- [ ] **Step 2: 跑一次确认失败。** `uv run pytest tests/test_pathogen_catalog.py -q`，预期 3 条失败（缺字段）。
- [ ] **Step 3: 写入内容。** 照任务 1 的表和任务 2 的清单，把 `images`、`treatment` 加到 21 条上；加顶层 `drug_guide`；把新来源加进 `sources[]`（沿用现有字段 `id/title/kind/status/url/locator`）；升 `version`。
- [ ] **Step 4: 改写原则文字。** `boundaries` 里“用药、休药期、出口合格结论需专业判断及适用检验依据。”改为“用药为参考建议，须核对药品说明书并咨询执业兽医；出口合格结论需适用检验依据。”。淀粉卵甲藻 `caution` 中“均不作为本条默认处方”一句按任务 1 的结果改写，保留“不按固定天数起捕”“不照搬境外剂量”的意思。任务 1 发现的标准替代或废止，加一条进 `corrections`。
- [ ] **Step 5: 跑测试确认通过。** `uv run pytest tests/test_pathogen_catalog.py -q`，预期 3 passed。再跑 `cd admin-web && npm test -- PathogenKnowledge KnowledgeDemo`，确认现有网页测试没被 JSON 改动弄坏（有写死旧版本号或旧文字的断言就同步改掉）。
- [ ] **Step 6: 提交。** `git commit -m "feat(pathogen-guide): 知识库写入图片与国标用药建议（2026.11.28-r1）"`

### Task 4: 后端接口（`pathogens` 字段 + 图片路由 + 开关）

**Files:**
- Create: `src/huahai_iot_admin/pathogen_guide.py`
- Modify: `src/huahai_iot_admin/farm_read.py:84-92`（`kind == "knowledge"` 分支）
- Modify: `src/huahai_iot_farm/api.py`（紧跟 `ORG_PATH + "/knowledge"` 路由之后）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（第 64 行 `/knowledge$` 之后）
- Modify: `docs/DEPLOYMENT.md`
- Test: `tests/farm/test_pathogen_guide_api.py`

**Interfaces:**
- Consumes: 任务 3 的 JSON 形状。
- Produces:
  - `pathogen_guide.build(detail_enabled: bool) -> dict`，返回：
    `{"version", "detail_enabled", "drug_guide", "categories", "entries": [{"id","name","latin","category","hosts","signs","confirmation","images","treatment"}]}`。
    `treatment.basis` 和每味药的 `basis` 展开成 `[{"id","title","locator"}]`。`detail_enabled` 为假时，每味药去掉 `dose/course/withdrawal/not_for/notes`。`images` 原样（只有文件名，不含地址）。
  - `pathogen_guide.media_path(filename: str) -> Path | None`：文件名必须匹配 `^[a-z0-9-]{1,64}\.webp$`，并且出现在目录某条 `images` 的 `file` 或 `thumb` 里，否则返回 `None`。
  - `GET {ORG_PATH}/knowledge` 的返回多一个 `"pathogens": build(os.getenv("HUAI_PATHOGEN_DRUG_DETAIL_ENABLED") == "true")`；`items` 等原有字段不变。
  - `GET {ORG_PATH}/knowledge/pathogen-media/{filename}`：与 `/knowledge` 相同的登录和权限（`iot.knowledge.read`，用 `service.context` 加现有权限检查的写法）；`media_path` 返回 `None` 时 404；否则 `FileResponse(media_type="image/webp")`，带 `Cache-Control: private, max-age=86400`。

- [ ] **Step 1: 写会失败的测试** `tests/farm/test_pathogen_guide_api.py`（不连数据库，直接测 `pathogen_guide`，路由用仓库里现有的 farm API 测试夹具写法）：

```python
def test_build_hides_dose_fields_when_detail_disabled():
    off = build(False); on = build(True)
    drug_off = first_drug(off); drug_on = first_drug(on)
    assert {"dose","course","withdrawal","not_for","notes"}.isdisjoint(drug_off)
    assert {"name","type","prescription","applies_to","basis"} <= set(drug_off)
    assert "dose" in drug_on and len(on["entries"]) == 21

def test_media_path_rejects_unknown_and_traversal():
    assert media_path("../pathogen_knowledge.json") is None
    assert media_path("..%2Fx.webp") is None
    assert media_path("not-in-catalog.webp") is None
    assert media_path(<目录里第一张图的 file>).is_file()

def test_knowledge_response_keeps_items_and_adds_pathogens():
    # FarmIotReader(None)(actor, org, None, "knowledge", {}) 的返回：
    # 仍有 items / version / policy；多了 pathogens，且 pathogens["detail_enabled"] is False（未设环境变量）
```

- [ ] **Step 2: 跑一次确认失败。** `uv run pytest tests/farm/test_pathogen_guide_api.py -q`，预期 ImportError。
- [ ] **Step 3: 实现 `pathogen_guide.py`、改 `farm_read.py`、加图片路由。**
- [ ] **Step 4: nginx 白名单。** 在 `deploy/farm/nginx-farm-route-map.conf.example` 的 `/knowledge$` 那行后面加一行：
  `"~^GET:/api/iot/farm/v1/organizations/<同一段 UUID 正则>/knowledge/pathogen-media/[a-z0-9-]{1,64}[.]webp$" 1;`
  如果 `tests/farm/test_alert_nginx_routes.py` 之类的测试会统计白名单条数，把数字同步更新。
- [ ] **Step 5: 跑测试确认通过。** `uv run pytest tests/farm/test_pathogen_guide_api.py tests/farm/test_alert_nginx_routes.py -q`，预期全过。
- [ ] **Step 6: 写上线步骤。** 在 `docs/DEPLOYMENT.md` 末尾加一节“病原配图与用药建议（2026-11-28）”，写明：无迁移；nginx 两层（边缘和中继）各加上面这一条；开关 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 放 `farm-api.env`，默认不设；顺序是后端和网页先上，小程序后上；上线前先核对线上 RELEASE-SHA 并合入；回退只需切回旧 release 并去掉那条白名单。
- [ ] **Step 7: 提交。** `git commit -m "feat(farm): 知识接口返回病原图片与用药建议，新增带登录的病原图片路由"`

### Task 5: 大屏（图片 + 国标用药参考）

**Files:**
- Create: `admin-web/src/pathogenMedia.ts`、`admin-web/src/PathogenDrugGuide.tsx`
- Modify: `admin-web/src/PathogenKnowledge.tsx`（病原档案的列表项和详情区）、`admin-web/src/pathogen-knowledge.css`
- Test: `admin-web/src/PathogenDrugGuide.test.tsx`

**Interfaces:**
- Consumes: 任务 3 的 JSON 形状；图片文件。
- Produces:
  - `pathogenMedia.ts`：`export function mediaUrl(file: string): string | undefined`，用 `import.meta.glob('../../src/huahai_iot_admin/data/pathogen_media/*.webp', {eager: true, query: '?url', import: 'default'})` 建表（图片会进 `/assets/`，不需要改 nginx）。
  - `PathogenDrugGuide.tsx`：`export function PathogenImages({entry})`（大图、图片说明、作者和授权；没有图时显示“图片待补”）和 `export function DrugSummary({entry})`（标题“国标用药参考”；“国家批准可用”后面只列药名，处方药标“处方药”；`NO_APPROVED_DRUG` 显示“目前没有国家批准的针对性药物”；`NOT_IN_FISH` 显示 `summary`；“禁止使用”取 `catalog.drug_guide.banned` 的名称；“依据”列来源标题；最后是免责声明全文）。**不渲染** `dose/course/withdrawal/not_for/notes`。

- [ ] **Step 1: 先取设计指导。** 按仓库规则，写界面前先看 `PathogenKnowledge.tsx` 现有的 `kb-*` 样式和 `admin-web/src/design/tokens.css`，新样式都加 `kb-drug-` / `kb-media-` 前缀，深色大屏和浅色后台两种外观都要能看。
- [ ] **Step 2: 写会失败的测试** `PathogenDrugGuide.test.tsx`：

```tsx
it('shows approved drug names, banned list, basis and disclaimer, but no dose', () => {
  // 取目录里第一条 status === 'APPROVED_DRUGS' 的条目渲染 <DrugSummary/>
  // 断言：每味药的 name 都在页面上；免责声明全文在页面上；
  // 每味药的 dose 文字不在页面上（dose 为“见产品说明书”的跳过这条断言）
})
it('shows placeholder for an entry without images and without drugs', () => {
  // 传入 {images: [], treatment: {status: 'NO_APPROVED_DRUG', summary: 'x', drugs: [], prevention: [], basis: []}}
  // 断言：“图片待补”和“目前没有国家批准的针对性药物”都在页面上
})
```

- [ ] **Step 3: 跑一次确认失败。** `cd admin-web && npm test -- PathogenDrugGuide`，预期找不到模块。
- [ ] **Step 4: 实现两个新文件，并接进 `PathogenKnowledge.tsx`。** 详情区顶部放 `<PathogenImages>`，在原有“宿主 / 条件 / 症状 / 确诊 / 处置”之后放 `<DrugSummary>`；左侧列表项前面加小图（用 `thumb`）。
- [ ] **Step 5: 跑测试和类型检查。** `npm test -- PathogenDrugGuide PathogenKnowledge` 全过；`npx tsc -b --pretty false` 无错误；`npm run build:api` 成功，并确认 `dist/api/assets/` 里有 webp 文件。
- [ ] **Step 6: 实际看一眼。** 用仓库现有的本地预览页（`command-preview.html` 或 `screen-local.html`）打开大屏 → 农事知识库 → 病菌／病毒／寄生虫，截图确认图片、用药块、免责声明都显示，且没有剂量。
- [ ] **Step 7: 提交。** `git commit -m "feat(admin-web): 大屏病原档案显示图片与国标用药参考"`

### Task 6: 小程序（病害与用药页签 + 详情页）

**Files（小程序仓库，新工作目录 `huahai-iot-miniapp-pathogen-20261128`）:**
- Create: `miniprogram/services/knowledge-media.js`
- Modify: `miniprogram/pages/knowledge/index.js`、`index.wxml`、`index.wxss`
- Create: `miniprogram/pages/knowledge/pathogen.js`、`pathogen.json`、`pathogen.wxml`、`pathogen.wxss`
- Modify: `miniprogram/app.json`（在 `pages/knowledge/index` 后登记 `pages/knowledge/pathogen`）
- Test: `tests/knowledge-pathogen.test.cjs`

**Interfaces:**
- Consumes: 任务 4 的接口。`GET /knowledge` 返回 `{items, pathogens?}`；图片在 `/knowledge/pathogen-media/<file>`（公司路径下，需登录头）。
- Produces:
  - `knowledge-media.js`：`createKnowledgeMedia({ config, session, platform })` 返回 `{ load(file, scope) -> Promise<string> }`。用 `platform.downloadFile` 加登录头（写法照 `services/files.js` 里取登录头的方式），同一公司内对同一个 `file` 只下载一次（内存缓存），同时最多 4 个下载；失败时 reject。不写死域名，地址由 `config.apiBaseUrl` + 公司路径拼出。
  - 列表页：`data.tab` 取 `'pathogens' | 'feed'`；有 `pathogens` 时默认 `'pathogens'`，没有时只显示饲料知识且不显示页签。`data.category` 取 `'all' | 'parasite' | 'bacteria' | 'virus'`；`data.query` 搜索名称。点一条跳到 `/pages/knowledge/pathogen?id=<id>`。
  - 详情页：自己再调一次 `GET /knowledge` 按 `id` 取条目。图片区可滑动，点图用 `wx.previewImage`；大图下方始终显示作者和授权。`detail_enabled` 为真时每味药一张卡（药名、处方药标记、适用对象、适应证、用法用量、疗程、休药期、不能用于、注意事项）；为假时只列药名、适用对象、适应证和处方药标记。之后是预防措施、禁用药、依据；页面底部固定免责声明全文。

- [ ] **Step 1: 建工作目录。** 在 `huahai-iot-miniapp` 仓库执行 `git worktree add -b claude/mini-pathogen ../huahai-iot-miniapp-pathogen-20261128 9d60430`。`config.js` 是 gitignore 的，从 `config.example.js` 复制一份。
- [ ] **Step 2: 写会失败的测试** `tests/knowledge-pathogen.test.cjs`（用 `tests/page-harness.js`，写法照 `tests/account-pages.test.js`），四条：

```js
// 1 新后端：/knowledge 返回 {items:[饲料一条], pathogens:{detail_enabled:false, entries:[两条], drug_guide:{disclaimer}}}
//   → index 页 data.tab === 'pathogens'，列表两条；选分类 'virus' 后只剩病毒那条
// 2 旧后端：返回 {items:[饲料一条]}（没有 pathogens）
//   → 不报错，data.tab === 'feed'，data.showTabs === false，饲料知识照常显示
// 3 详情页 detail_enabled:false → 页面数据里的药没有 dose；pathogen.wxml 含免责声明全文
//   详情页 detail_enabled:true  → 药带 dose、withdrawal
// 4 图片下载失败（media.load reject）→ 该图 data 里 url 为空、failed 为 true，页面其余数据照常
```

- [ ] **Step 3: 跑一次确认失败。** `node tests/knowledge-pathogen.test.cjs`，预期失败。
- [ ] **Step 4: 实现。** 沿用现有页面的 `requireCompany`、`sequence` 和 `active()` 防串公司写法，以及 `denied`、`loading`、`error` 三态。样式用现有 `ui-card`、`ui-row-link` 等类。图片先显示占位，下载完成后替换。
- [ ] **Step 5: 跑测试。** `node tests/knowledge-pathogen.test.cjs` 通过；再跑 `node tests/account-pages.test.js`，确认首页入口没被弄坏。
- [ ] **Step 6: 检查主包体积。** `du -sk miniprogram`（不含分包）仍低于 2048KB；没有任何 webp 被放进小程序目录。
- [ ] **Step 7: 提交。** `git commit -m "feat(miniapp): 养殖知识新增病害与用药（图片、用药建议、免责声明）"`

### Task 7: 联调验收 + 整体审查

**Files:**
- Create: `docs/plans/PATHOGEN_IMAGE_DRUG_GUIDE_ACCEPTANCE_20261128.md`

- [ ] **Step 1: 本机联调。** 用 `scripts/dev/live_test_db.sh up` 起本地库（卡在 next/024 时手动跳过），起本地后端。小程序 `config.js` 临时指向本机，在微信开发者工具里走一遍：养殖知识 → 病害与用药 → 列表 → 详情 → 图片能显示。开关分别设为不设和 `true` 各看一次。**结束后把 `config.js` 恢复原样。**
- [ ] **Step 2: 全量测试各跑一次。** 平台 `uv run pytest -q`；网页 `cd admin-web && npm test && npm run build:api`；小程序把 `tests/` 下的脚本全部跑一遍。与本次改动无关的旧失败只记录，不修。
- [ ] **Step 3: 整体审查。** 派一个审查子代理（Sonnet + high）看两个分支的全部改动，只查：五条 Review Focus；Global Constraints 有没有被违反（禁用药、病毒条目、免责声明全文、开关）；图片授权字段是否齐全。High 以上的问题修掉，其余记录。
- [ ] **Step 4: 写验收记录。** 记下实际跑过的命令和结果、截图位置、没做的事（真机、微信类目确认、生产部署），以及上线时用户要做的两件事：在微信后台确认服务类目后再决定是否打开开关；批准部署。
- [ ] **Step 5: 提交，并向用户汇报。** 部署、上传小程序开发版都要等用户明确同意，并先核对线上 RELEASE-SHA。
