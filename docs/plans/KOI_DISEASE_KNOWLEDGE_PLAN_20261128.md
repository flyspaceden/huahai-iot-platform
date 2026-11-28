# 锦鲤病害知识库 + 鱼池页病害风险提示 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 锦鲤小程序里能查锦鲤病害知识（图片 + 国标用药参考，不写休药期），鱼池页在水质落进某种病的高发条件时显示“病害风险提示”。

**Architecture:** 锦鲤单独一份资料文件 `koi_disease_knowledge.json`，9 条引用现有病原知识库，其余新写；后端把它展开成接口形状，并在鱼池看板响应里加 `disease_risks`（纯函数，只用看板已算好的 18 项指标）。小程序在锦鲤分包里加列表页和详情页，鱼池页加风险提示区。不加数据库表、不加迁移、不加权限码。

**Tech Stack:** Python / FastAPI（`uv run --extra dev python -m pytest`）；微信原生小程序（`node tests/<name>.test.cjs`）。

**Spec:** `docs/plans/KOI_DISEASE_KNOWLEDGE_DESIGN_20261128.md`（本仓库，同目录）。执行者两份都要读。

**工作目录**
- 后端：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-disease-20261128`，分支 `claude/koi-disease`（基于 `claude/pathogen-guide` 127a8f2）。
- 小程序：新建 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-disease-20261128`，分支 `claude/mini-koi-disease`，基于 `claude/mini-pathogen` 2995d5e（从 `huahai-iot-miniapp` 仓库 `git worktree add`）。`miniprogram/config.js` 是 gitignore 的，永不提交。

## Global Constraints

- 不改水产公司的任何显示：`GET …/knowledge` 的响应、`pathogen_knowledge.json` 的内容、大屏、水产小程序页面都不变。
- 锦鲤接口任何情况下都不返回 `withdrawal`（包括引用的 9 条）。
- 开关 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 不等于 `true` 时，接口不返回 `dose` / `course` / `not_for` / `notes`；`indication`、`applies_to`、`koi_warning` 始终返回。
- 用药只照国家标准原文：剂量、适用对象、适应证逐字照抄；病毒病不列化学药（只列国家批准疫苗和原文主治对得上的国标中药）；禁用药（`drug_guide.banned`）不得出现在用药列表里。
- 药只列适用对象对得上的：原文点名“鲤”，或点名鲤科鱼并带“等鱼类 / 等鱼”，或“鱼 / 淡水鱼 / 淡水养殖鱼类 / 鲤科鱼类 / 水产养殖动物”这类统称 → 列；只点名了别的鱼且没有“等” → 不列。
- 原文带“无鳞鱼禁用”的药必须有 `koi_warning`，文字固定为：`原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。`
- 风险规则的高发温度段必须有公开权威出处（国家 / 行业标准的诊断规程、WOAH 水生动物手册、农业农村部或全国水产技术推广总站正式出版物、同行评议论文）；病原知识库里的 `user-water` / `user-disease` 不能单独作出处。没有出处的规则不上。
- 风险提示措辞不得像确诊：不出现“已感染”“发病”“确诊”“概率”。固定说明文字：`根据水质条件给出的环境线索，不是诊断，也不代表鱼已发病。`
- 观赏鱼说明固定文字：`锦鲤为观赏鱼，此处不列休药期；以上药物参考的是国家批准的水产养殖用兽药。`
- 免责声明沿用病原知识库 `drug_guide.disclaimer` 原文，不改一个字。
- 图片只用公开授权（CC0 / CC BY / CC BY-SA / 公有领域）的真实照片，不用线描图和插画；下载前必须列清单给用户点头。
- 手工填的水质数只有 24 小时内的才参与“需留意”判断。
- 鱼池列表（`/koi/pools`）的注意 / 危险项数不受风险提示影响。
- 不推送、不部署、不上传小程序；凭据不进提交。提交信息沿用 `type(scope): 描述`，结尾带 `Co-Authored-By` 行。
- 测试只守主要功能，不过度测试。

## Review Focus

1. 水温停更 / 异常 / 未接入时：`disease_risks.watch` 与 `season` 都为空（Task 4 测试）。
2. 资料文件读不到或格式错：鱼池看板照常返回，`disease_risks` 为 `null`（Task 4 测试）。
3. 超过 24 小时的手工数处于“注意”：不触发“需留意”，只算“季节提醒”（Task 4 测试）。
4. 新小程序配旧后端（看板没有 `disease_risks`、知识接口 404）：鱼池页只显示入口，知识页显示“暂不可用”，不报错（Task 6、Task 7 测试）。
5. 没有 `iot.knowledge.read` 的人：提示照常显示但点不进；知识接口 403（Task 5、Task 6 测试）。

## 文件结构

后端（新建）
- `docs/plans/KOI_DISEASE_CONTENT_TABLE_20261128.md` — 内容对照表（Task 1）
- `docs/plans/KOI_DISEASE_IMAGE_CANDIDATES_20261128.md` — 图片候选清单（Task 2）
- `src/huahai_iot_admin/data/koi_disease_knowledge.json` — 资料文件（Task 3）
- `src/huahai_iot_admin/koi_disease_guide.py` — 读资料、展开引用、生成接口形状（Task 3 读取部分，Task 5 `build`）
- `src/huahai_iot_farm/koi_disease_risk.py` — 风险判断纯函数（Task 4）
- `tests/test_koi_disease_catalog.py`（Task 3）、`tests/farm/test_koi_disease_risk.py`（Task 4）、`tests/farm/test_koi_disease_guide_api.py`（Task 5）

后端（修改）
- `src/huahai_iot_farm/koi_board.py` — `board()` 加 `disease_risks`（Task 4）
- `src/huahai_iot_admin/pathogen_guide.py` — `media_path()` 放行锦鲤图片（Task 5）
- `src/huahai_iot_farm/api.py`、`src/huahai_iot_farm/permissions.py` — 新路由与权限分支（Task 5）
- `deploy/farm/nginx-farm-route-map.conf.example`、`docs/DEPLOYMENT.md`（Task 5）
- `src/huahai_iot_admin/data/pathogen_media/koi-*.webp`（Task 2）

小程序（新建）
- `miniprogram/services/koi-disease.js`、`miniprogram/koi/disease/index.*`、`miniprogram/koi/disease/detail/index.*`、`tests/koi-disease-pages.test.cjs`（Task 7）

小程序（修改）
- `miniprogram/services/koi.js`、`miniprogram/components/koi-home/index.{js,wxml,wxss}`、`tests/koi-home.test.cjs`、`tests/koi-service.test.cjs`（Task 6）
- `miniprogram/app.json`（Task 7）

## 执行顺序

- Task 1 → Task 3（顺序）。
- Task 2 第一步（候选清单）在 Task 1 完成后就可以开始；用户点头后再做下载步骤。Task 2 的下载步骤改 `koi_disease_knowledge.json`，必须排在 Task 3 之后，且不与 Task 5 同时改这个文件（Task 5 不改它）。
- Task 3 完成后：Task 4、Task 5 可并行（各自独立工作目录，文件不重叠）。
- Task 6、Task 7 可并行，也可与 Task 4、Task 5 并行（接口形状以本计划为准）。
- Task 8 最后。之后做最终审查。
- 模型：写代码 opus medium；审查（含验收）opus high；最终审查 opus xhigh。

---

### Task 1: 内容对照表

**Files:**
- Create: `docs/plans/KOI_DISEASE_CONTENT_TABLE_20261128.md`
- 读：`docs/plans/PATHOGEN_DRUG_TABLE_20261128.md`（74 味药，适应证原文已逐格核过）、`src/huahai_iot_admin/data/pathogen_knowledge.json`

**Interfaces:**
- Produces: 对照表，Task 3 照表写资料文件。表分六节，节名固定：`## 1 条目清单`、`## 2 新条目内容`、`## 3 引用条目的药名清单`、`## 4 新条目的药`、`## 5 风险规则`、`## 6 出处`。

- [ ] **Step 1: 定条目清单（第 1 节）**

引用 9 条：`ich` `trichodina` `chilodonella` `dactylogyrus` `gyrodactylus` `lernaea` `myxozoa` `aeromonas` `veronii`。
新写 8 条候选及固定 id：`khv` 锦鲤疱疹病毒病、`svc` 鲤春病毒血症、`cev` 鲤浮肿病、`saprolegnia` 水霉病、`argulus` 鱼鲺病、`columnaris` 烂鳃病（柱状黄杆菌）、`lepidorthosis` 竖鳞病、`ichthyobodo` 鱼波豆虫病。
每条候选给出“会感染鲤 / 锦鲤”的权威出处；查不到的标“不上”并写原因。分类只用 `virus` / `bacteria` / `parasite` / `fungus`。

- [ ] **Step 2: 写每条的文字内容（第 2 节）**

新条目：中文名、拉丁名、宿主、症状、怎么确认、处置步骤（3–6 条）。引用的 9 条：只写处置步骤（锦鲤口径：隔离病鱼、停止并池和调鱼、检查水质、请执业兽医等；不写“记录池塘及批次”这类水产说法），以及用药状态、一句说明、预防措施（不出现“休药期”三个字）。
`khv`、`svc`：查《一、二、三类动物疫病病种名录》（农业农村部公告第 573 号）核对类别，查《动物防疫法》关于发现疑似疫病报告的条款，写出上报提示原文依据；`cev` 也核对是否在名录内，在就同样写。

- [ ] **Step 3: 引用条目的药名清单（第 3 节）**

逐条逐药列一行：药名（与 `pathogen_knowledge.json` 完全一致）、适用对象原文、列 / 不列、理由。口径见 Global Constraints。原文带“无鳞鱼禁用”的标“加警示”。

- [ ] **Step 4: 新条目的药（第 4 节）**

先在 74 味药表里找适应证原文对得上新条目病名的；再查国家兽药基础数据库标准原文和当年《水产养殖用药明白纸》有没有表外的药。每味药一行，字段与病原知识库的 `drugs[]` 相同但没有休药期：药名、类型（CHEMICAL / TCM / VACCINE / DISINFECTANT）、是否处方药、适用对象原文、适应证原文、用法用量原文、疗程、不能用于、注意事项、出处。查不到一手原文的字段写“见产品说明书”。病毒病只列疫苗和中药。

- [ ] **Step 5: 风险规则（第 5 节）**

每条一行：条目 id、高发温度下限、上限、相关水质指标（只能从 `do` `ph` `tan` `nitrite` `nh3` `temp_swing` `ph_swing` `salinity` `turbidity` 里选）、温度段出处（含原文摘句，不超过 15 个字的引用 + 位置）、相关指标的出处。查不到温度段出处的条目不写规则；查不到相关指标出处的，相关指标留空。

- [ ] **Step 6: 出处（第 6 节）并提交**

每个出处：id（`koi-` 开头，已在病原知识库里的沿用原 id）、标题、定位（条款 / 页码）、网址。

```bash
git add docs/plans/KOI_DISEASE_CONTENT_TABLE_20261128.md
git commit -m "docs(koi): 锦鲤病害内容对照表"
```

**审查要点（给任务审查者）：** 逐格回原文核对第 3、4、5 节；检查禁用药没有被列入；检查没有休药期。

---

### Task 2: 图片

**Files:**
- Create: `docs/plans/KOI_DISEASE_IMAGE_CANDIDATES_20261128.md`
- Create（用户点头后）: `src/huahai_iot_admin/data/pathogen_media/koi-<entry>-<n>.webp` 与 `koi-<entry>-<n>-thumb.webp`
- Modify（用户点头后）: `src/huahai_iot_admin/data/koi_disease_knowledge.json`（只改新条目的 `images`）

**Interfaces:**
- Consumes: Task 1 第 1 节的最终新条目清单；Task 3 的资料文件。
- Produces: 每个新条目 1–3 张图，`images[]` 每项 `{file, thumb, kind, caption, credit, license, source_url}`，`kind` 取 `SYMPTOM` / `MICROSCOPE` / `ELECTRON`。

- [ ] **Step 1: 候选清单**

只为新条目找图（引用的 9 条沿用已有图片）。来源：Wikimedia Commons、PMC 开放获取论文（CC BY）。每张一行：条目、类别、图片说明、作者、授权、来源页网址、原图网址。只收真实照片。提交清单。

- [ ] **Step 2: 停下，把清单交给主会话转给用户点头**

状态报 `NEEDS_CONTEXT`，说明“候选清单已写好，等用户同意下载”。没有用户同意不得下载任何图片。

- [ ] **Step 3: 下载并转 WebP（用户点头后）**

大图最长边 1280、缩略图最长边 320，`cwebp -q 80`；做法与文件命名参照 `docs/plans/PATHOGEN_IMAGE_CANDIDATES_20261128.md` 和已有的 `pathogen_media/` 文件。下载下来发现不是照片的，丢弃并在清单里标注。

- [ ] **Step 4: 写进资料文件并跑测试**

Run: `uv run --extra dev python -m pytest tests/test_koi_disease_catalog.py -q`
Expected: PASS（图片文件存在、文件名合规、有作者和授权）

- [ ] **Step 5: Commit**

```bash
git add docs/plans/KOI_DISEASE_IMAGE_CANDIDATES_20261128.md src/huahai_iot_admin/data/pathogen_media/koi-*.webp src/huahai_iot_admin/data/koi_disease_knowledge.json
git commit -m "feat(koi): 锦鲤病害图片"
```

---

### Task 3: 资料文件与读取

**Files:**
- Create: `src/huahai_iot_admin/data/koi_disease_knowledge.json`
- Create: `src/huahai_iot_admin/koi_disease_guide.py`
- Test: `tests/test_koi_disease_catalog.py`
- Modify: `pyproject.toml`（如 package-data 没有覆盖 `data/*.json`，补上）

**Interfaces:**
- Consumes: Task 1 的对照表；`huahai_iot_admin.pathogen_guide._catalog()`。
- Produces（Task 4、5 用）:
  - `koi_disease_guide.CATALOG_PATH: Path`
  - `koi_disease_guide.catalog() -> dict` — 按文件修改时间缓存的原始内容；文件缺失或 JSON 错时抛异常。
  - `koi_disease_guide.entry_names() -> dict[str, str]` — 条目 id → 中文名（引用条目取病原知识库的名字）。
  - `koi_disease_guide.media_names() -> set[str]` — 新条目登记的全部图片文件名（`file` 与 `thumb`）。

资料文件顶层字段：`version`（`"2026.11.28-k1"`）、`drug_note`（观赏鱼说明固定文字）、`categories`、`sources`、`entries`、`risk_rules`。条目结构见设计稿第 7 节：
- 引用条目：`id`、`ref`、`category`、`actions`、`treatment{status, summary, prevention, basis}`、`drugs[{name, koi_warning?}]`、可选 `koi_note`。
- 新条目：`id`、`name`、`latin`、`category`、`hosts`、`signs`、`confirmation`、`actions`、`images`（本任务先写 `[]`，Task 2 补）、`treatment{status, summary, drugs[], prevention, basis}`、`sources`，`khv` / `svc`（及对照表认定的其他疫病）带 `reportable{text, basis}`。
- 规则：`{id, entry, temp{min?, max?}, stressors[], basis[]}`。

- [ ] **Step 1: 写失败的测试 `tests/test_koi_disease_catalog.py`**

```python
STRESSOR_KEYS = {"do", "ph", "tan", "nitrite", "nh3", "temp_swing", "ph_swing", "salinity", "turbidity"}
SCALELESS_WARNING = "原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。"
DRUG_NOTE = "锦鲤为观赏鱼，此处不列休药期；以上药物参考的是国家批准的水产养殖用兽药。"

def test_refs_and_drug_names_resolve():
    # 每个 ref 在病原知识库里存在；drugs 清单里每个 name 都是被引用条目里的药名；条目 id 不重复

def test_no_withdrawal_and_no_banned_drug():
    # 整份锦鲤文件里没有 "withdrawal" 键，treatment.summary / prevention / actions 里没有“休药期”；
    # drug_note == DRUG_NOTE；新条目的药名不含任何禁用药名片段（片段取法同 tests/test_pathogen_catalog.py）

def test_scaleless_drugs_carry_warning():
    # 引用清单与新条目里，凡原文 applies_to / not_for / notes 含“无鳞鱼”的药，koi_warning == SCALELESS_WARNING

def test_virus_entries_list_no_chemical_drug():
    # category == "virus" 的条目，药只有 VACCINE / TCM

def test_every_rule_is_sourced():
    # rule.entry 是已有条目；temp 至少有 min 或 max 且 min < max；stressors ⊆ STRESSOR_KEYS；
    # basis 非空、每个 id 在锦鲤 sources 或病原 sources 里，且至少一个不是 user-water / user-disease

def test_sources_and_images():
    # 锦鲤 sources 的 id 全部以 "koi-" 开头；所有 basis id 可解析；
    # 新条目每张图的 file / thumb 匹配 ^[a-z0-9-]{1,64}\.webp$、以 "koi-" 开头、文件存在、credit / license / source_url 非空
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --extra dev python -m pytest tests/test_koi_disease_catalog.py -q`
Expected: FAIL（文件不存在）

- [ ] **Step 3: 照对照表写 `koi_disease_knowledge.json`，写 `koi_disease_guide.py` 的 `catalog()` / `entry_names()` / `media_names()`**

条目顺序：病毒 → 细菌 → 真菌 → 寄生虫。对照表里标“不上”的条目不写。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run --extra dev python -m pytest tests/test_koi_disease_catalog.py tests/test_pathogen_catalog.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/huahai_iot_admin/data/koi_disease_knowledge.json src/huahai_iot_admin/koi_disease_guide.py tests/test_koi_disease_catalog.py pyproject.toml
git commit -m "feat(koi): 锦鲤病害资料文件与读取"
```

---

### Task 4: 风险判断与鱼池看板

**Files:**
- Create: `src/huahai_iot_farm/koi_disease_risk.py`
- Modify: `src/huahai_iot_farm/koi_board.py`（`board()`，约 430–458 行）
- Test: `tests/farm/test_koi_disease_risk.py`

**Interfaces:**
- Consumes: `koi_disease_guide.catalog()`、`koi_disease_guide.entry_names()`；看板指标项（`key` `name` `unit` `state` `level` `value` `value_text` `source` `observed_at`，见 `koi_board._item`）。
- Produces:
  - `koi_disease_risk.NOTE = "根据水质条件给出的环境线索，不是诊断，也不代表鱼已发病。"`
  - `koi_disease_risk.MANUAL_MAX_AGE = timedelta(hours=24)`
  - `koi_disease_risk.evaluate(items: list[dict], rules: list[dict], names: dict[str, str], version: str, now: datetime) -> dict` — 纯函数。
  - `koi_disease_risk.for_items(items: list[dict], now: datetime) -> dict | None` — 读资料并调用 `evaluate`；资料读不到或格式错时记一条 warning 日志并返回 `None`。
  - 看板响应新增 `"disease_risks": for_items(items, now)`。

`evaluate` 返回：

```python
{
  "version": version,
  "watch": [{"entry": "khv", "name": "锦鲤疱疹病毒病",
             "text": "水温 20℃ 处于高发温度段，同时溶解氧（注意）、非离子氨（危险）",
             "reasons": [{"key": "do", "name": "溶解氧", "value_text": "5.2", "unit": "mg/L", "level": "WARN"}]}],
  "season": [{"entry": "ich", "name": "小瓜虫"}],
  "temp_text": "20",     # 水温不是 OK 时为 None
  "note": NOTE,
}
```

规则（设计稿第 8 节）：水温项 `state != "OK"` → `watch`、`season` 都空；水温在 `[min, max]`（含端点，缺的一边不限）才算命中；命中后 `stressors` 里 `state == "OK"` 且 `level in ("WARN", "DANGER")` 的指标进 `reasons`（`source == "MANUAL"` 的还要求 `observed_at` 距 `now` 不超过 24 小时）；有 `reasons` → `watch`，否则 → `season`；同一条目多条规则命中只出一条、取较高一档（`watch` 时合并 `reasons`、按指标去重）；`watch`、`season` 各自按资料文件里条目的顺序排。文字里评级写“注意”“危险”。

- [ ] **Step 1: 写失败的测试 `tests/farm/test_koi_disease_risk.py`**

用手写的 `items`（只需 `temp` 和几项 stressor）和手写的 `rules`，不依赖真实资料文件：

```python
def test_temp_in_window_with_stressor_is_watch():        # watch 一条，reasons 含 do，text 含“溶解氧（注意）”
def test_temp_in_window_without_stressor_is_season():    # season 一条，watch 空
def test_temp_outside_window_gives_nothing():
def test_stale_or_abnormal_temp_gives_nothing():         # temp state 为 STALE / ABNORMAL / NOT_CONNECTED，temp_text is None
def test_old_manual_reading_does_not_count():            # MANUAL、observed_at 25 小时前、WARN → season；23 小时前 → watch
def test_same_entry_two_rules_takes_higher_tier():       # 一条规则 season、一条 watch → 只出 watch 一条
def test_order_follows_catalog_and_wording_is_not_diagnostic():   # 顺序；text / note 不含 已感染、发病、确诊、概率（note 里的“已发病”属于否定句，单独断言 note == NOTE）
def test_broken_catalog_returns_none(monkeypatch):       # catalog() 抛异常 → for_items 返回 None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --extra dev python -m pytest tests/farm/test_koi_disease_risk.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `koi_disease_risk.py`，并在 `koi_board.board()` 的返回里加 `disease_risks`**

`pools()` 不动。`board()` 里只多这一个字段，其他字段和顺序不变。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run --extra dev python -m pytest tests/farm/test_koi_disease_risk.py tests/farm/test_koi_board.py -q`
Expected: PASS

- [ ] **Step 5: 在看板的数据库测试里加一条断言**

在 `tests/farm/test_koi_board_postgres.py` 现有的看板用例里加：响应含 `disease_risks`，且键为 `version` `watch` `season` `temp_text` `note`。数据库测试需要本机测试库，跑不了就在报告里写明没跑。

- [ ] **Step 6: Commit**

```bash
git add src/huahai_iot_farm/koi_disease_risk.py src/huahai_iot_farm/koi_board.py tests/farm/test_koi_disease_risk.py tests/farm/test_koi_board_postgres.py
git commit -m "feat(koi): 鱼池看板加病害风险提示"
```

---

### Task 5: 知识接口、权限与图片放行

**Files:**
- Modify: `src/huahai_iot_admin/koi_disease_guide.py`（加 `build`）
- Modify: `src/huahai_iot_admin/pathogen_guide.py`（`media_path()`）
- Modify: `src/huahai_iot_farm/api.py`（锦鲤路由区，约 1290 行附近）
- Modify: `src/huahai_iot_farm/permissions.py`（`route_permission`，约 288–293 行）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`、`docs/DEPLOYMENT.md`
- Test: `tests/farm/test_koi_disease_guide_api.py`

**Interfaces:**
- Consumes: Task 3 的 `catalog()`、`media_names()`；`pathogen_guide._catalog()`；`koi_manual.require_koi(tx)`。
- Produces:
  - `koi_disease_guide.build(detail_enabled: bool) -> dict`
  - `GET {ORG_PATH}/koi/disease-knowledge` → `build(os.getenv("HUAI_PATHOGEN_DRUG_DETAIL_ENABLED") == "true")`
  - `route_permission(".../koi/disease-knowledge", "GET") == "iot.knowledge.read"`

`build` 返回：

```python
{
  "version": "2026.11.28-k1",
  "detail_enabled": bool,
  "categories": [...],
  "drug_guide": {"version", "reviewed_on", "mingbaizhi_edition", "disclaimer", "banned": [{..., "basis": [{id, title, locator}]}],
                 "koi_note": "<drug_note 原文>"},
  "entries": [{
     "id", "name", "latin", "category", "hosts", "signs", "confirmation", "images", "actions",
     "koi_note"?, "reportable"?: {"text", "basis": [{id, title, locator}]},
     "treatment": {"status", "summary", "prevention", "basis": [{id, title, locator}],
                   "drugs": [{"name", "type", "prescription", "applies_to", "indication", "basis": [...],
                              "koi_warning"?, "dose"?, "course"?, "not_for"?, "notes"?}]},
  }],
}
```

- 引用条目：`name` `latin` `hosts` `signs` `confirmation` `images` 取病原知识库同 id 条目；`drugs` 按锦鲤文件清单的顺序，从被引用条目里按药名取整行，再加 `koi_warning`；其余取锦鲤文件。
- 每味药：去掉 `withdrawal`；`detail_enabled` 为假时再去掉 `dose` `course` `not_for` `notes`。
- `basis` id 先在锦鲤 `sources` 里找，再到病原 `sources` 里找。
- 路由先 `koi_manual.require_koi(tx)`（非锦鲤公司 409 `KOI_ONLY`）；资料读不到时回 503（原因码沿用仓库里已有的“暂不可用”类原因码，没有合适的就用 `KNOWLEDGE_UNAVAILABLE`）。
- `route_permission`：`resource == "koi"` 分支里，`p[1] == "disease-knowledge"` 且是读 → `"iot.knowledge.read"`，放在现有 `iot.telemetry.read` 返回之前。
- `pathogen_guide.media_path()`：放行名单 = 病原知识库登记的文件名 ∪ `koi_disease_guide.media_names()`（函数内延迟导入，避免循环导入）；锦鲤资料读不到时只用病原名单，不报错。

- [ ] **Step 1: 写失败的测试 `tests/farm/test_koi_disease_guide_api.py`**

```python
def test_build_never_returns_withdrawal_and_hides_dose_when_off():
    # off / on 两种：所有药都没有 withdrawal；off 时没有 dose/course/not_for/notes，on 时至少一味药有 dose；
    # applies_to、indication 始终有；带 koi_warning 的药 off 时也带
def test_ref_entries_are_expanded_and_filtered():
    # dactylogyrus：name == "指环虫"、images 非空、drugs 的药名集合 == 锦鲤文件清单，且不含“复方甲苯咪唑粉”
def test_drug_guide_keeps_disclaimer_and_adds_koi_note():
    # disclaimer 与病原接口相同；koi_note == DRUG_NOTE；banned 条数与病原接口相同
def test_reportable_entries_expand_basis():
    # khv 有 reportable.text，basis 每项键为 id/title/locator
def test_route_permission_and_media():
    # route_permission(.../koi/disease-knowledge, GET) == "iot.knowledge.read"；
    # route_permission(.../koi/pools, GET) 仍是 "iot.telemetry.read"；
    # media_names() 里的文件名 media_path() 能取到（Task 2 之前名单为空时跳过这条断言）
def test_aquaculture_knowledge_response_unchanged(monkeypatch):
    # FarmIotReader 的 knowledge 响应里 pathogens.entries 仍是 21 条，id 集合不含 khv
```

路由层再加一条：用 `tests/farm/test_pathogen_guide_api.py` 里同样的假 `service` 写法，或用 `koi_fixtures` 的数据库夹具，验证锦鲤公司 200、水产公司 409、没有 `iot.knowledge.read` 403（需要数据库的跑不了就在报告里写明）。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --extra dev python -m pytest tests/farm/test_koi_disease_guide_api.py -q`
Expected: FAIL

- [ ] **Step 3: 实现 `build`、路由、权限分支、`media_path` 放行**

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run --extra dev python -m pytest tests/farm/test_koi_disease_guide_api.py tests/farm/test_pathogen_guide_api.py tests/test_koi_disease_catalog.py -q`
Expected: PASS

- [ ] **Step 5: 网关白名单与部署说明**

`deploy/farm/nginx-farm-route-map.conf.example` 在 `/koi/pools` 那一行旁边加一行（公司 id 的正则照抄相邻行）：
`"~^GET:/api/iot/farm/v1/organizations/<公司 id 正则>/koi/disease-knowledge$" 1;`
`docs/DEPLOYMENT.md` 在病原知识库那一节（搜 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`）后面加一小节：新路由、两层网关各加 1 行、无迁移、与病原知识库共用开关、必须与 `claude/pathogen-guide` 一起或之后上线、后端先小程序后。
Run: `uv run --extra dev python -m pytest tests/admin/test_farm_deployment_assets.py -q`（基线上已有 2 条失败，只确认没有新增失败）

- [ ] **Step 6: Commit**

```bash
git add src/huahai_iot_admin/koi_disease_guide.py src/huahai_iot_admin/pathogen_guide.py src/huahai_iot_farm/api.py src/huahai_iot_farm/permissions.py deploy/farm/nginx-farm-route-map.conf.example docs/DEPLOYMENT.md tests/farm/test_koi_disease_guide_api.py
git commit -m "feat(koi): 锦鲤病害知识接口"
```

---

### Task 6: 小程序鱼池页风险提示区

**Files:**
- Modify: `miniprogram/services/koi.js`（加 `riskView`，并导出）
- Modify: `miniprogram/components/koi-home/index.js`、`index.wxml`、`index.wxss`
- Test: `tests/koi-service.test.cjs`、`tests/koi-home.test.cjs`

**Interfaces:**
- Consumes: 看板响应的 `disease_risks`（Task 4 的形状；可能缺失或为 `null`）；`f.permissions()['iot.knowledge.read']`。
- Produces:
  - `koi.riskView(risks, canOpen) -> { watch: [{entry, name, text}], moreWatch: number, season: [{entry, name}], seasonText: string, note: string, has: boolean }`
    - `watch` 最多 3 条，其余条数放 `moreWatch`；`seasonText`：有 `watch` 时 `当前水温处于另外 N 种病害的高发温度段`，没有时 `当前水温 T℃，处于 N 种病害的高发温度段`；`has` = 有 watch 或 season；`risks` 缺失 / `null` / 不是对象 → 全空、`has: false`。
  - 路由：知识列表 `/koi/disease/index`；条目详情 `/koi/disease/detail/index` + `f.query({ id, risk })`（`risk` 是该条提示的 `text`，从季节提醒进去时不带）。

界面（设计稿第 10 节），放在“今日摘要”和现有 `koi-notices` 之间：
- `has` 为真：标题“病害风险提示”，右侧“病害知识 ›”；`watch` 逐条（名称 + 一行原因）；`moreWatch > 0` 时一行“还有 N 条”，点了展开全部；`season` 非空时一行 `seasonText`，点了展开名称列表，每个名称可点；最后一行 `note`。
- `has` 为假：只显示一行“病害知识 ›”。
- 没有知识权限（`canOpen` 为假）：不显示“病害知识 ›”和箭头，点条目没反应；`has` 为假时整块不显示。
- 换鱼池时先清空风险区（与 `notices` 同样处理）；展开状态不跨鱼池保留。
- 样式沿用锦鲤页现有浅色写法（`koi-notice`、`koi-summary`），不用报警红底。

- [ ] **Step 1: 写失败的测试**

`tests/koi-service.test.cjs` 加：`riskView` 的 4 条——5 条 watch → 3 条 + `moreWatch: 2`；只有 season → `seasonText` 含水温；`null` / `undefined` → `has: false`；`note` 透传。
`tests/koi-home.test.cjs` 加：看板带 `disease_risks` 时组件 data 有风险区数据；看板不带时 `has` 为假且不报错；点 watch 条目 → `f.route` 收到 `/koi/disease/detail/index?id=khv&risk=…`；没有 `iot.knowledge.read` 时点了不跳转。

- [ ] **Step 2: 跑测试确认失败**

Run: `node tests/koi-service.test.cjs && node tests/koi-home.test.cjs`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑测试确认通过**

Run: `node tests/koi-service.test.cjs && node tests/koi-home.test.cjs && node tests/koi-button-width.test.cjs`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add miniprogram/services/koi.js miniprogram/components/koi-home tests/koi-service.test.cjs tests/koi-home.test.cjs
git commit -m "feat(miniapp/koi): 鱼池页病害风险提示"
```

---

### Task 7: 小程序病害知识列表与详情

**Files:**
- Create: `miniprogram/services/koi-disease.js`
- Create: `miniprogram/koi/disease/index.{js,json,wxml,wxss}`
- Create: `miniprogram/koi/disease/detail/index.{js,json,wxml,wxss}`
- Modify: `miniprogram/app.json`（`koi` 分包 `pages` 加 `disease/index`、`disease/detail/index`）
- Test: `tests/koi-disease-pages.test.cjs`
- 参照：`miniprogram/pages/knowledge/index.*`、`pathogen.*`、`tests/knowledge-pathogen.test.cjs`

**Interfaces:**
- Consumes: `GET /koi/disease-knowledge`（Task 5 的形状）；`f.knowledgeMedia.load(file, scope)`；页面参数 `id`、`risk`。
- Produces:
  - `koiDisease.fetch(f) -> Promise<guide>`（`f.api.get('/koi/disease-knowledge')`）
  - `koiDisease.listView(guide) -> [{ id, name, items: [{ id, name, sign, thumb }] }]`（按 `categories` 顺序分组，空组不出）
  - `koiDisease.entryView(guide, id) -> view | null`（详情页的全部显示数据；`drugs[]` 每项 `{name, typeName, prescription, applies_to, indication, koiWarning, basis, dose?, course?, not_for?, notes?}`，永远没有 `withdrawal`，开关关时即使后端多给了剂量字段也不放进去）

列表页：标题“病害知识”；顶部免责声明（取 `drug_guide.disclaimer`）；按分类分组，每行缩略图 + 名称 + 一句症状；点行进详情。
详情页版式与水产病原详情页相同（图片轮播可点开大图、图下作者 / 授权 / 来源；基本情况；怎么确认；处置步骤；用药参考；预防措施；禁用药默认收起；依据；免责声明），另外：
- 有 `reportable` 的，在标题下显示上报提示（醒目但不是红色报警样式）。
- 带 `risk` 参数进来的，标题下显示一行“来自鱼池风险提示：<risk>”。
- 用药区：药名下有 `koiWarning` 的常显；固定显示 `drug_guide.koi_note`；没有休药期一栏；开关关时显示“用法用量和疗程请按药品说明书执行，并咨询执业兽医。”
- 状态标签沿用水产详情页的写法（`NOT_IN_FISH`、`VACCINE_PREVENTION` 按有无疫苗区分）。
- 三种状态：读取中；没有 `iot.knowledge.read` → “暂无知识资料查看权限”；接口 404 / 报错 → “病害知识暂不可用” + 重试；`id` 找不到 → “没有找到这条病害资料”。
- 账号 / 公司切换后丢弃旧结果（照 `pathogen.js` 的 `same(scope)` 写法）。

- [ ] **Step 1: 写失败的测试 `tests/koi-disease-pages.test.cjs`**

```
1 列表：两类各一条 → 分组、缩略图走 knowledgeMedia.load、点行路由到 /koi/disease/detail/index?id=…
2 详情（开关关）：药没有 dose / withdrawal；koiWarning 显示；koi_note 显示；reportable 显示
3 详情（开关开）：有 dose；后端即使返回 withdrawal 也不进页面数据
4 带 risk 参数：页面数据里有来源行
5 没有知识权限：不请求接口，denied 为真
6 接口抛错（404）：显示“病害知识暂不可用”，不抛出
```

- [ ] **Step 2: 跑测试确认失败**

Run: `node tests/koi-disease-pages.test.cjs`
Expected: FAIL

- [ ] **Step 3: 实现服务、两页、注册路由**

- [ ] **Step 4: 跑测试确认通过**

Run: `node tests/koi-disease-pages.test.cjs && node tests/knowledge-pathogen.test.cjs && node tests/koi-tabs.test.cjs`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add miniprogram/services/koi-disease.js miniprogram/koi/disease miniprogram/app.json tests/koi-disease-pages.test.cjs
git commit -m "feat(miniapp/koi): 病害知识列表与详情"
```

---

### Task 8: 验收

**Files:**
- Create: `docs/plans/KOI_DISEASE_KNOWLEDGE_ACCEPTANCE_20261128.md`
- 参照：`docs/plans/PATHOGEN_IMAGE_DRUG_GUIDE_ACCEPTANCE_20261128.md`（本机起后端、用真实小程序代码连接口的做法）

- [ ] **Step 1: 全量测试对比基线**

后端：在 `claude/pathogen-guide` 127a8f2 与本分支各跑一次 `uv run --extra dev python -m pytest -q`，对比失败清单，不得有新增失败（基线已有失败照旧记录）。小程序：对 `claude/mini-pathogen` 2995d5e 与本分支各跑全部 `tests/*.test.cjs` / `*.test.js`，同样对比。

- [ ] **Step 2: 本机接口实测**

本机起后端，连一家锦鲤公司和一家水产公司，逐项记录：
- 锦鲤公司 `GET /koi/disease-knowledge`：开关关 / 开各一次；所有药无 `withdrawal`；关时无剂量类字段；条目数 = 资料文件条目数；每张图片经图片路由可取。
- 水产公司调同一接口 → 409；水产公司 `GET /knowledge` 的响应与 127a8f2 逐字节相同。
- 没有 `iot.knowledge.read` 的成员 → 403；鱼池看板仍 200 且带 `disease_risks`。
- 鱼池看板：造三组读数（水温在段内 + 溶氧“注意”；水温在段内水质正常；水温停更），`disease_risks` 分别是 watch / season / 空。
- 用小程序真实的 `services/koi-disease.js`、`services/knowledge-media.js` 代码连本机接口，列表和每个条目详情都能出数据，图片都能下载。

- [ ] **Step 3: 写验收记录并提交**

记录：每项结果、没做的事（微信开发者工具 / 真机没看）、上线清单（与 `claude/pathogen-guide` 的先后、网关白名单、无迁移、后端先小程序后）。

```bash
git add docs/plans/KOI_DISEASE_KNOWLEDGE_ACCEPTANCE_20261128.md
git commit -m "docs(koi): 锦鲤病害知识库验收记录"
```
