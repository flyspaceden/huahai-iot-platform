# 五个品种病虫害知识库 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 大屏和小程序都能按品种（鱼类通用、罗非鱼、荔枝、龙眼、圣女果、沉香）查病虫害知识和登记用药。

**Architecture:** 作物一份资料文件按品种标注，罗非鱼一份资料文件引用现有病原库；后端一个通用模块按品种组装并按“详细用药”开关裁剪；大屏把资料打进网页包显示简明版，小程序走两条新接口显示详细版。内容整理（查出处、对照表、图片）与写程序并行，程序测试用测试夹具，不依赖真实内容。

**Tech Stack:** Python / FastAPI（`huahai_iot_admin`、`huahai_iot_farm`）、pytest；React 19 + vitest（admin-web，`VITE_ADMIN_MODE=demo`）；原生微信小程序 + node 测试。

**Spec:** `docs/plans/SPECIES_PEST_KNOWLEDGE_DESIGN_20261202.md`（用户 2026-12-02 定稿）

## Global Constraints

- 平台工作目录 `huahai-iot-platform-species-knowledge-20261202`，分支 `claude/species-knowledge`，基于 79ce538。小程序新建工作目录 `huahai-iot-miniapp-species-knowledge-20261202`，分支 `claude/mini-species-knowledge`，基于 `claude/mini-release-20261129-insurer` fe2b59b。
- 并行任务各用自己的 worktree 和分支，完成后合回；**并行 worktree 里禁止 `git stash`**。
- 不加数据库表和迁移；不改 `pathogen_knowledge.json` 的内容；不改锦鲤病害库和锦鲤页面；不动 `disease_demo_*`。
- “鱼类通用”的页面表现和接口 `GET {ORG}/knowledge` 的返回不变。
- 一味药**只有在一手出处核实过**才能写进资料；核实不了的不列，并在对照表里写“未能核实”。不许凭记忆写剂量、安全间隔期、休药期。
- 只算当前有效的农药登记；高毒、限制使用的农药不列；每条病虫害最多 6 种有效成分。
- 按有效成分 + 含量剂型列药，不写商品名、厂家。
- 出处范围：国标行标、农业农村部和全国农技中心公开资料、中国农药信息网登记数据、省级农业部门和农科院公开技术资料、FAO 技术文件、水产养殖用药明白纸、兽药质量标准、WOAH 手册。教材不算。
- 图片只用公开授权（CC0 / CC BY / CC BY-SA / 公有领域）的真实照片；**下载前把清单交给用户同意**；每张登记 credit、license、source_url。
- 作物免责声明原文（逐字）：`以上用药为参考建议，不构成植保处方。用药前请核对农药标签，按标签登记的作物、用量和安全间隔期使用，并咨询当地植保技术人员。因用药产生的后果由使用者自行承担，平台不承担法律责任。`
- 开关关闭时接口不返回的字段：作物药 `dose / method / phi / max_uses / notes`；罗非鱼药 `dose / course / withdrawal / not_for / notes`。始终返回：作物药 `name / type / registered_crop / target / group_basis`，罗非鱼药 `name / type / prescription / applies_to / indication`。
- 品种 key 固定：`fish`（鱼类通用）、`tilapia`、`lychee`、`longan`、`cherry_tomato`、`agarwood`，顺序即显示顺序。
- 密码、密钥不写进任何提交的文件。推送、部署、小程序上传各自要用户明确同意，不在本计划内执行。
- 测试做该做的，不过度：每个任务跑自己的测试，联调任务做一次全量对比（后端对 79ce538，admin-web，小程序对 fe2b59b），新增失败必须为 0。

## Review Focus

1. 荔枝、龙眼共用的条目里，某味药只登记在其中一个作物上——选另一个品种时这味药不能出现。
2. 资料文件缺失或 JSON 损坏——新接口返回 503 `KNOWLEDGE_UNAVAILABLE`，现有 `/knowledge` 和病原、锦鲤图片照常。
3. 小程序连到还没升级的后端（没有 `/knowledge/species`，返回 404）——品种选择不显示，页面和现在一样能用。
4. 条目没有登记药物（`NO_REGISTERED_DRUG`）或没有图片——详情页正常显示“未查到登记药物”“图片待补”，不空白、不报错。
5. 未知品种 key、`fish`、带特殊字符的 key 请求 `/knowledge/species/{key}`——一律 404，不泄露文件路径。

## 数据约定（所有任务共用）

### A. `src/huahai_iot_admin/data/crop_pest_knowledge.json`

```json
{
  "version": "2026.12.02-c1",
  "species": [{"key": "lychee", "name": "荔枝", "latin": "Litchi chinensis", "crop_class": "FRUIT", "crop_names": ["荔枝"]}],
  "categories": [{"id": "DISEASE", "name": "病害"}, {"id": "PEST", "name": "虫害"}],
  "sources": [{"id": "…", "title": "…", "kind": "…", "locator": "…", "url": "…"}],
  "drug_guide": {
    "version": "2026.12.02-c1", "reviewed_on": "2026-12-xx", "edition": "禁限用农药名录版本说明",
    "disclaimer": "（Global Constraints 里的作物免责声明）",
    "banned": [{"name": "…", "scope": "ALL", "basis": ["source-id"]}]
  },
  "entries": [{
    "id": "litchi-downy-blight", "name": "霜疫霉病", "aliases": ["…"], "latin": "…",
    "kind": "DISEASE", "category": "OOMYCETE", "species": ["lychee", "longan"],
    "parts": "…", "period": "…", "conditions": ["…"], "signs": "…", "confirmation": "…",
    "actions": ["…"], "quarantine": {"text": "…", "basis": ["source-id"]},
    "images": [{"file": "crop-xxx-1.webp", "thumb": "crop-xxx-1-thumb.webp", "kind": "SYMPTOM", "caption": "…", "credit": "…", "license": "…", "source_url": "…"}],
    "treatment": {"status": "REGISTERED", "summary": "…", "basis": ["source-id"], "drugs": [{
      "name": "有效成分 + 含量剂型", "type": "CHEMICAL", "species": ["lychee"],
      "registered_crop": "登记作物原文", "target": "防治对象原文", "group_basis": "",
      "dose": "…", "method": "…", "phi": "…", "max_uses": "…", "notes": "…", "basis": ["source-id"]}]},
    "sources": ["source-id"]
  }]
}
```

- `crop_class`：`FRUIT`（荔枝、龙眼）、`VEGETABLE`（圣女果）、`HERBAL`（沉香）。`crop_names`：登记作物原文里算“点名”的写法；圣女果为 `["番茄", "樱桃番茄"]`，沉香为 `["沉香", "白木香", "土沉香"]`。
- `category`：`FUNGUS` 真菌、`OOMYCETE` 卵菌、`BACTERIA` 细菌、`VIRUS` 病毒、`NEMATODE` 线虫、`OTHER` 其他病原（植原体、藻类等）、`INSECT` 昆虫、`MITE` 螨类。`kind=DISEASE` 只能配前六种，`PEST` 只能配后两种。
- `drug.type`：`CHEMICAL` 化学、`BIOLOGICAL` 生物、`BOTANICAL` 植物源、`MINERAL` 矿物源。
- `drug.species`：这味药对条目里哪些品种有登记，必须是条目 `species` 的子集、非空。
- `drug.group_basis`：按大类登记时写归组依据（出处 + 一句说明）；点名登记时为空串。为空串时 `registered_crop` 必须包含该药每个 `species` 的某个 `crop_names`。
- `drug.warning`（可选）：常显提醒，不属于开关裁剪字段，接口始终原样返回，大屏和小程序在药名下常显（开关关时也显示）。目前只用于沉香按“林木”大类登记的药（用户 2026-12-02 裁定），原文：`登记作物为林木，标签未规定沉香叶、沉香药材的安全间隔期；采叶、采香前请咨询当地植保或林业部门。`
- `banned.scope`：`ALL`（全面禁用，所有品种显示）或 `RESTRICTED`（在蔬菜、瓜果、茶叶、菌类、中草药材上禁用，三类作物都显示；沉香类别归属查不实时，沉香不显示 `RESTRICTED` 并在 `edition` 里注明）。
- `treatment.status`：`REGISTERED`（`drugs` 非空）或 `NO_REGISTERED_DRUG`（`drugs` 为空）。
- `quarantine`、`aliases` 可省略。图片 `kind`：`SYMPTOM` 症状、`PEST` 虫体、`MICROSCOPE` 显微、`FIELD` 田间。图片文件名匹配 `[a-z0-9-]{1,64}\.webp`，前缀 `crop-`。

### B. `src/huahai_iot_admin/data/tilapia_disease_knowledge.json`

照 `koi_disease_knowledge.json` 的写法：

```json
{
  "version": "2026.12.02-t1",
  "categories": [{"id": "parasite", "name": "寄生虫"}, {"id": "bacteria", "name": "细菌"}, {"id": "virus", "name": "病毒"}, {"id": "fungus", "name": "真菌／水霉"}],
  "sources": [],
  "entries": [
    {"id": "streptococcus", "ref": "streptococcus", "category": "bacteria", "actions": ["…"], "tilapia_note": "…",
     "drugs": [{"name": "病原库里该条目的药名原样"}],
     "treatment": {"status": "…", "summary": "…", "prevention": ["…"], "basis": ["…"]}},
    {"id": "tilv", "name": "罗非鱼湖病毒病", "latin": "…", "category": "virus", "hosts": "…", "signs": "…", "confirmation": "…",
     "reportable": {"text": "…", "basis": ["…"]}, "actions": ["…"], "images": [],
     "treatment": {"status": "…", "summary": "…", "prevention": ["…"], "basis": ["…"], "drugs": []}, "sources": ["…"]}
  ]
}
```

- 引用条目的 `drugs` 只能是病原库原条目已有的药名（不追加新药）；只留原文 `applies_to` 能涵盖罗非鱼的（统称或带“等”的列举都算；原文写明禁用、慎用且罗非鱼落在其中的不留）。
- 新写条目的药按病名收：原文主治写了该病名才列；药的字段同病原库（含 `applies_to`、`withdrawal`）。
- `reportable` 只给二类动物疫病，以农业农村部公告第 573 号原文为准。
- 图片前缀 `tilapia-`。`status` 取值同病原库（`APPROVED_DRUGS / VACCINE_PREVENTION / NO_APPROVED_DRUG`）。

### C. 接口

`GET /api/iot/farm/v1/organizations/{organization_id}/knowledge/species`

```json
{"detail_enabled": false, "items": [
  {"key": "fish", "name": "鱼类通用", "group": "AQUATIC", "source": "PATHOGEN", "count": 21},
  {"key": "tilapia", "name": "罗非鱼", "group": "AQUATIC", "source": "SPECIES", "count": 13},
  {"key": "lychee", "name": "荔枝", "group": "CROP", "source": "SPECIES", "count": 11}]}
```

`GET …/knowledge/species/{key}`（`key` 只接受 `tilapia / lychee / longan / cherry_tomato / agarwood`，其余 404 `RESOURCE_NOT_FOUND`）

- 作物返回：`{species:{key,name,latin,group:"CROP",crop_class}, version, detail_enabled, categories, drug_guide:{version,reviewed_on,edition,disclaimer,banned:[{name,scope,basis:[{id,title,locator}]}]}, entries:[…]}`。条目字段同文件，去掉 `species`；`sources`、各处 `basis` 展开成 `[{id,title,locator}]`；`drugs` 只留 `species` 含该 key 的药并去掉 `species` 字段；过滤后 `drugs` 为空而文件里 `status=REGISTERED` 时，返回 `status="NO_REGISTERED_DRUG"`，`summary` 改为 `未查到登记在{品种名}上的药物；以农艺、物理和生物措施为主。`。
- 罗非鱼返回：`{species:{key:"tilapia",name:"罗非鱼",group:"AQUATIC"}, version, detail_enabled, categories, drug_guide（同病原库 drug_guide，banned 的 basis 展开）, entries}`；条目形状同 `koi_disease_guide.build` 的条目，用 `tilapia_note` 代替 `koi_note`，没有 `koi_warning`，**保留 `withdrawal`**（受开关控制）。
- 权限 `iot.knowledge.read`；资料读不到或组装失败返回 503 `KNOWLEDGE_UNAVAILABLE`“品种知识暂不可用”。

---

## 任务总览与并行

| 任务 | 内容 | 依赖 | 可并行 |
|---|---|---|---|
| T1 | 后端通用模块 + 夹具 + 资料骨架 | — | 与 C0–C4 并行 |
| T2 | 农事接口、权限、nginx、图片放行 | T1 | 与 T3、T4 并行 |
| T3 | 大屏品种切换与作物、罗非鱼页面 | T1 | 与 T2、T4 并行 |
| T4 | 小程序品种选择与通用详情页 | 接口约定 | 与 T2、T3 并行 |
| C0 | 作物禁限用清单、出处表、品种表 | — | C0–C4 互相并行 |
| C1 | 荔枝 + 龙眼内容 | — | |
| C2 | 圣女果内容 | — | |
| C3 | 沉香内容 | — | |
| C4 | 罗非鱼内容 | — | |
| M1 | 合并内容进资料文件 + 对照表 + 图片清单 | T1、C0–C4 | — |
| ⏸ | **把图片清单交给用户同意** | M1 | — |
| I1 | 下载并处理图片、登记进资料 | 用户同意 | — |
| V1 | 联调、全量对比、验收记录、上线说明 | 全部 | — |

内容任务 C0–C4 只写 `docs/plans/species_content/` 下各自的文件，不碰资料文件；资料文件只有 T1（建骨架）、M1、I1 写。

---

### Task T1: 后端通用模块、测试夹具、资料骨架

**Files:**
- Create: `src/huahai_iot_admin/species_knowledge.py`
- Create: `src/huahai_iot_admin/data/crop_pest_knowledge.json`、`src/huahai_iot_admin/data/tilapia_disease_knowledge.json`（骨架：约定里的顶层键齐全，`species` 四个品种填好，`entries`、`sources`、`banned` 为空，免责声明填好）
- Create: `tests/fixtures/species/crop_pest_fixture.json`、`tests/fixtures/species/tilapia_fixture.json`
- Modify: `src/huahai_iot_admin/pathogen_guide.py`（`media_path` 的放行名单）
- Test: `tests/test_species_knowledge.py`

**Interfaces:**
- Consumes: `pathogen_guide.DATA`、`pathogen_guide._catalog`、`pathogen_guide.MEDIA_DIR`
- Produces:
  - `SPECIES_ORDER: tuple[str, ...] = ("fish", "tilapia", "lychee", "longan", "cherry_tomato", "agarwood")`
  - `CROP_PATH: Path`、`TILAPIA_PATH: Path`（测试用 `monkeypatch.setattr` 指到夹具）
  - `crop_catalog() -> dict`、`tilapia_catalog() -> dict`（按文件修改时间缓存；缺失或损坏直接抛出）
  - `species_list() -> list[dict]`（约定 C 的 `items`）
  - `build(key: str, detail_enabled: bool) -> dict`（未知 key 或 `fish` 抛 `KeyError`）
  - `media_names() -> set[str]`
  - `CROP_DETAIL_FIELDS = ("dose", "method", "phi", "max_uses", "notes")`

夹具要求：作物夹具含 2 个品种（`lychee`、`longan`）、4 条：`fixture-shared`（两品种共用，两味药，一味只登记荔枝、一味两个都登记）、`fixture-lychee-drug-only`（两品种共用，唯一一味药只登记荔枝）、`fixture-no-drug`（只属荔枝，`NO_REGISTERED_DRUG`）、`fixture-quarantine`（只属荔枝，带 `quarantine` 和一味按大类登记的药）；罗非鱼夹具含 1 条引用（`ref: "trichodina"`，`drugs` 取病原库该条目的第一味药名）和 1 条新写（带 `reportable`、带一味含 `withdrawal` 的药）。夹具里的文字标明“测试夹具”。

- [ ] **Step 1: 写失败的测试** `tests/test_species_knowledge.py`（fixture `species` 用 monkeypatch 把两个路径指到夹具并清缓存）

```python
def test_species_list_order_and_counts(species):
    items = species.species_list()
    assert [i["key"] for i in items][:4] == ["fish", "tilapia", "lychee", "longan"]
    assert items[0] == {"key": "fish", "name": "鱼类通用", "group": "AQUATIC", "source": "PATHOGEN",
                        "count": len(pathogen_guide._catalog()["entries"])}
    assert next(i for i in items if i["key"] == "lychee")["count"] == 4
    assert next(i for i in items if i["key"] == "longan")["count"] == 2

def test_crop_build_filters_drugs_by_species(species):
    lychee, longan = species.build("lychee", True), species.build("longan", True)
    shared = lambda g: next(e for e in g["entries"] if e["id"] == "fixture-shared")
    assert len(shared(lychee)["treatment"]["drugs"]) == 2
    assert len(shared(longan)["treatment"]["drugs"]) == 1
    assert all("species" not in d for e in lychee["entries"] for d in e["treatment"]["drugs"])
    assert "species" not in lychee["entries"][0]

def test_crop_status_downgrades_when_no_drug_left(species):
    item = next(e for e in species.build("longan", True)["entries"] if e["id"] == "fixture-lychee-drug-only")
    assert item["treatment"]["drugs"] == [] and item["treatment"]["status"] == "NO_REGISTERED_DRUG"
    assert item["treatment"]["summary"] == "未查到登记在龙眼上的药物；以农艺、物理和生物措施为主。"

def test_switch_off_strips_detail_fields(species):
    off = species.build("lychee", False)
    drugs = [d for e in off["entries"] for d in e["treatment"]["drugs"]]
    assert drugs and all(set(species.CROP_DETAIL_FIELDS).isdisjoint(d) for d in drugs)
    assert all({"name", "type", "registered_crop", "target", "group_basis"} <= set(d) for d in drugs)
    t_off = species.build("tilapia", False)
    assert all({"dose", "course", "withdrawal", "not_for", "notes"}.isdisjoint(d)
               for e in t_off["entries"] for d in e["treatment"]["drugs"])

def test_tilapia_keeps_withdrawal_when_on_and_expands_ref(species):
    on = species.build("tilapia", True)
    assert any("withdrawal" in d for e in on["entries"] for d in e["treatment"]["drugs"])
    ref = next(e for e in on["entries"] if e["id"] == "trichodina")
    assert ref["name"] == "车轮虫" and ref["images"] and ref["treatment"]["drugs"][0]["applies_to"]

def test_basis_and_sources_are_expanded(species):
    g = species.build("lychee", True)
    assert all(set(b) == {"id", "title", "locator"} for e in g["entries"] for b in e["sources"])
    assert g["drug_guide"]["disclaimer"].startswith("以上用药为参考建议，不构成植保处方。")

def test_unknown_key_and_fish_raise(species):
    for key in ("fish", "mango", "../x", ""):
        with pytest.raises(KeyError): species.build(key, True)

def test_media_path_allows_species_images_and_survives_broken_species_file(species, monkeypatch, tmp_path):
    # 夹具登记的图片名在 media_names() 里；把 CROP_PATH 指到损坏文件后，
    # pathogen_guide.media_path("ich-1.webp") 仍返回路径
```

- [ ] **Step 2: 跑测试确认失败** `pytest tests/test_species_knowledge.py -q` → 失败（模块不存在）
- [ ] **Step 3: 实现** `species_knowledge.py`。作物分支新写；罗非鱼分支照 `koi_disease_guide.build` 的条目展开逻辑写，区别只有：不去 `withdrawal`、`tilapia_note`、无 `koi_warning`、`drug_guide` 无 `koi_note`。`species_list()` 里某份资料读不到时，跳过它负责的品种并记警告，不抛出。
- [ ] **Step 4: 改 `pathogen_guide.media_path`**：放行名单再并入 `species_knowledge.media_names()`，与锦鲤那段各自独立 `try/except`（一份坏了不影响另一份）。
- [ ] **Step 5: 跑测试** `pytest tests/test_species_knowledge.py tests/test_pathogen_catalog.py tests/test_koi_disease_catalog.py tests/farm/test_pathogen_guide_api.py -q` → 全过
- [ ] **Step 6: 提交** `feat(species-knowledge): 品种知识通用模块、夹具与资料骨架`

### Task T2: 农事接口、权限、nginx 示例

**Files:**
- Modify: `src/huahai_iot_farm/api.py`（在 `/knowledge/pathogen-media/{filename}` 路由后面加两条）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（第 87 行后加 2 行）
- Modify: `DEPLOYMENT.md`（新增一小节：两条白名单、无迁移、需重发后台网页和小程序）
- Test: `tests/farm/test_species_knowledge_api.py`

**Interfaces:**
- Consumes: `species_knowledge.species_list / build`、`drug_detail_switch.enabled(tx)`、`run(request, organization_id, load)`、`fail(code, message, status)`
- Produces: 约定 C 的两条路由。`route_permission("GET", "…/knowledge/species")` 与 `…/knowledge/species/lychee` 都应返回 `"iot.knowledge.read"`（现有逻辑按资源 `knowledge` 判定，若不是则补）。

nginx 两行（机构 ID 的正则照第 86 行）：
`…/knowledge/species$` 与 `…/knowledge/species/[a-z_]{1,32}$`。

- [ ] **Step 1: 写失败的测试**（搭法照 `tests/farm/test_koi_disease_guide_api.py`；monkeypatch 两个路径到夹具）

```python
def test_species_list_route(client): r = client.get(ORG.format(org) + "/knowledge/species"); assert r.status_code == 200 and r.json()["items"][0]["key"] == "fish" and r.json()["detail_enabled"] is False
def test_species_detail_route_respects_switch(client_on, client_off): ...  # on 有 dose/phi，off 没有
def test_unknown_or_fish_key_is_404(client):
    for key in ("fish", "mango", "a" * 40, "Lychee"): assert client.get(ORG.format(org) + f"/knowledge/species/{key}").status_code == 404
def test_broken_catalog_is_503_and_knowledge_route_untouched(client, monkeypatch, tmp_path): ...  # 503 KNOWLEDGE_UNAVAILABLE；GET /knowledge 仍 200
def test_route_permission(): assert route_permission("GET", PATH + "/knowledge/species") == "iot.knowledge.read" == route_permission("GET", PATH + "/knowledge/species/lychee")
def test_nginx_example_lists_both_routes(): ...  # 示例文件里两行都在，且正则能匹配 /knowledge/species/cherry_tomato、不匹配 /knowledge/species/../x
```

- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现两条路由**：`load(tx)` 里先 `drug_detail_switch.enabled(tx)`，再组装；`KeyError` → 404；其他异常记警告 → 503。不调用 `require_koi`。
- [ ] **Step 4: 跑测试** `pytest tests/farm/test_species_knowledge_api.py tests/farm/test_koi_disease_guide_api.py tests/farm/test_pathogen_guide_api.py -q` → 全过
- [ ] **Step 5: 提交** `feat(farm-api): 品种知识两条接口、白名单示例与部署说明`

### Task T3: 大屏品种切换

**Files:**
- Create: `admin-web/src/speciesKnowledge.ts`（读两份资料 + 病原库，产出各品种的简明版条目）
- Create: `admin-web/src/SpeciesKnowledge.tsx`（品种切换条 + 作物档案 + 罗非鱼档案）
- Modify: `admin-web/src/PathogenKnowledge.tsx`（“病原档案”栏目里接入）
- Modify: `admin-web/src/CommandScreen.tsx`（外层页签和弹窗标题改名；把基地类型传给 `KnowledgeWorkspace`）
- Modify: `admin-web/src/platform/PlatformSettingsPage.tsx`（`ENABLE_NOTICE`）
- Modify: `admin-web/src/pathogen-knowledge.css`
- Test: `admin-web/src/SpeciesKnowledge.test.tsx`，并更新受改名影响的现有测试

**Interfaces:**
- Consumes: 约定 A、B 的文件结构；`mediaUrl(file)`；`PathogenImages`、`DrugSummary`
- Produces:
  - `speciesOptions: {key: string; name: string; group: 'AQUATIC' | 'CROP'}[]`（顺序同 `SPECIES_ORDER`；资料里条目数为 0 的品种不出现）
  - `cropEntries(key: string): CropEntry[]`、`tilapiaEntries(): PathogenEntryLike[]`
  - `defaultSpecies(stationType?: string): string`
  - `<SpeciesSwitch value onChange/>`、`<CropArchive speciesKey/>`、`<TilapiaArchive/>`
  - `KnowledgeWorkspace` 新增可选属性 `stationType?: string`

要点：
- 浏览器记住上次选择：`localStorage` 键 `huahai.kb.species`；没有记录时 `stationType === 'CROP'` → `lychee`（若它不在 `speciesOptions` 里则 `fish`），其余 `fish`。
- 选 `fish` 时渲染的内容与现在逐字相同（现有 `PathogenKnowledge.test.tsx` 不改断言即通过，改名处除外）。
- 作物档案：分类按钮“全部 / 病害 / 虫害”；搜索匹配 `name aliases latin signs`；详情依次为图片、别名与学名、为害部位、常发时期、发生条件、症状、怎么确认、防治措施、检疫提示（有才显示）、登记药物（只显示 `name`、类型、`registered_crop`、`target`，按大类登记的加“按大类登记”标记；**不渲染 `dose / method / phi / max_uses / notes`**）、禁限用清单（按该品种 `crop_class` 过滤，默认收起）、依据、作物免责声明。
- 罗非鱼档案：版式同鱼类通用的病原档案；引用条目在前端按约定 B 展开；药名下固定显示 `applies_to` 原文；有 `reportable` 显示“疫病上报提示”。
- 选作物时栏目按钮文字“病原档案”显示为“病虫害档案”。
- `CommandScreen`：外层页签“病菌／病毒／寄生虫”→“病虫害”；知识库弹窗标题里的“病毒病菌／寄生虫知识库”→“病虫害知识库”。
- `ENABLE_NOTICE` 改为：`打开前请确认微信小程序服务类目已包含相关类目（兽药、农药用药内容）；所有用药内容仍为参考建议`。

- [ ] **Step 1: 写失败的测试**（用 `vi.mock` 把两份资料换成 `tests/fixtures/species/` 的夹具）

```tsx
it('默认鱼类通用，内容与原来一致', …)            // 渲染 KnowledgeWorkspace，仍能看到“小瓜虫”，切换条存在
it('种植基地第一次打开默认荔枝', …)               // stationType="CROP"，无 localStorage → 选中荔枝
it('记住上次选的品种', …)                         // 选龙眼 → 重新渲染仍是龙眼
it('荔枝与龙眼共用条目的药按品种过滤', …)         // 荔枝 2 味、龙眼 1 味
it('大屏不显示用量和安全间隔期', …)               // 夹具里的 dose、phi 文本不在文档中
it('未登记药物与无图片的条目正常显示', …)         // “未查到登记药物”“图片待补”
it('罗非鱼引用条目显示原文适用对象', …)
it('选作物时栏目叫病虫害档案，并显示作物免责声明', …)
```

- [ ] **Step 2: 跑测试确认失败** `cd admin-web && npx vitest run src/SpeciesKnowledge.test.tsx`（环境变量 `VITE_ADMIN_MODE=demo`）
- [ ] **Step 3: 实现**（先 `speciesKnowledge.ts`，再组件，再接入）
- [ ] **Step 4: 跑测试** `npm test -- src/SpeciesKnowledge.test.tsx src/PathogenKnowledge.test.tsx src/PathogenDrugGuide.test.tsx src/platform` → 全过；`npm run build` 通过
- [ ] **Step 5: 提交** `feat(admin-web): 大屏知识库按品种切换，新增作物与罗非鱼档案`

### Task T4: 小程序品种选择与通用详情页

**Files（小程序仓库，新 worktree）:**
- Create: `miniprogram/services/species-knowledge.js`
- Create: `miniprogram/pages/knowledge/species.js`、`species.wxml`、`species.wxss`、`species.json`
- Modify: `miniprogram/pages/knowledge/index.js`、`index.wxml`、`index.wxss`、`index.json`（标题 `养殖种植知识`）
- Modify: `miniprogram/app.json`（`pages` 里在 `pages/knowledge/pathogen` 后加 `pages/knowledge/species`）
- Test: `tests/knowledge-species.test.cjs`，并更新 `tests/knowledge-pathogen.test.cjs` 里受影响的断言

**Interfaces:**
- Consumes: 约定 C 的两条接口；`f.api.get`；`services/knowledge-media.js`（图片下载，沿用病原详情页的用法）
- Produces（`species-knowledge.js`）：
  - `list(api) -> Promise<{items, detailEnabled} | null>`（接口 404 时返回 `null`）
  - `listView(guide) -> {categories, entries}`（列表字段：`id name sub categoryId categoryName thumb`；作物 `sub` 用别名或学名）
  - `detailView(guide, id) -> object | null`（把作物和罗非鱼两种条目整理成详情页一套字段）
  - `CROP_DISCLAIMER`（Global Constraints 原文，后端没返回时兜底）

要点：
- `index` 页“病害与用药”页签顶部加一排横向滚动的品种选择。先请求 `/knowledge/species`：返回 `null`（旧后端）或只有 `fish` 时不显示这一排，页面和现在完全一样。
- 选中的品种存 `wx.setStorageSync('knowledge_species', key)`；再次进入沿用；存的 key 不在清单里时回到 `fish`。
- 选 `fish`：走现有 `/knowledge` 数据和现有 `pathogen` 详情页，不改。
- 选其他品种：请求 `/knowledge/species/{key}`；分类筛选用返回的 `categories`；点条目进 `/pages/knowledge/species?species={key}&id={id}`。
- 详情页分区：图片（可点开大图，下载失败保持占位）、基本信息、症状、发生条件（作物）、怎么确认、防治措施、检疫或疫病上报提示、用药参考、禁限用清单、出处、免责声明。
  - 作物药：始终显示有效成分、类型、登记作物、防治对象；`group_basis` 非空显示“按大类登记：{group_basis}”；开关开时加用量、施用方法、安全间隔期、每季最多使用次数、注意事项。**即使后端多给了字段，开关关时也不放进页面**（照 `pathogen.js` 的 `drugView` 写法）。
  - 罗非鱼药：字段同病原详情页；`applies_to` 固定显示为“原文适用对象：…”。
  - `NO_REGISTERED_DRUG` 显示“未查到登记药物”，`NO_APPROVED_DRUG` 显示“暂无国家批准的针对性药物”。
- 没有 `iot.knowledge.read` 时沿用现有“暂无知识权限”表现。

- [ ] **Step 1: 写失败的测试**（搭法照 `tests/knowledge-pathogen.test.cjs` 和 `page-harness`）

```js
test('旧后端没有品种接口时不显示品种选择，病害列表照常', …)
test('选荔枝后读取 /knowledge/species/lychee 并按病害、虫害筛选', …)
test('记住上次选的品种；存的品种不存在时回到鱼类通用', …)
test('详情页：开关关时不显示用量和安全间隔期，即使接口返回了', …)
test('详情页：开关开时显示用量、施用方法、安全间隔期、每季最多次数', …)
test('详情页：按大类登记的药显示归组依据', …)
test('详情页：未登记药物、没有图片时不报错', …)
test('罗非鱼详情页：固定显示原文适用对象，开关开时有休药期', …)
test('切换公司或离开页面后，迟到的响应不写入页面', …)
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/knowledge-species.test.cjs`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试** `node --test tests/knowledge-species.test.cjs tests/knowledge-pathogen.test.cjs tests/koi-disease-pages.test.cjs` → 全过；`node scripts/verify.js` 通过
- [ ] **Step 5: 提交** `feat(miniapp/knowledge): 知识页按品种选择，新增作物与罗非鱼详情页`

### Task C0: 作物禁限用清单、出处表、品种表

**Files:** Create `docs/plans/species_content/crop_common.json`、`docs/plans/species_content/crop_common.md`

- [ ] **Step 1:** 找到农业农村部现行《禁限用农药名录》原文（官网或全国农技中心公开页），记下版本、发布日期、网址。
- [ ] **Step 2:** 把“禁止（停止）使用”的品种写成 `scope: "ALL"`，把“在蔬菜、瓜果、茶叶、菌类、中草药材上禁止使用”的写成 `scope: "RESTRICTED"`；名称照原文。
- [ ] **Step 3:** 查实沉香（白木香）是否按中草药材管理（《中国药典》收载“沉香”即可作为依据）；查不实就在 md 里写明，`edition` 里注明“沉香只显示全面禁用清单”。
- [ ] **Step 4:** 写 `crop_common.json`：`species`（四个品种的 key、name、latin、crop_class、crop_names）、`drug_guide`（version、reviewed_on、edition、disclaimer、banned）、通用 `sources`（名录、GB/T 8321 各部分、GB 2763、中国农药信息网）。`crop_common.md` 记每条的原文位置。
- [ ] **Step 5:** 提交 `docs(species-content): 作物禁限用清单与通用出处`

### Task C1 / C2 / C3: 作物内容（C1 荔枝+龙眼，C2 圣女果，C3 沉香）

三个任务做法相同，各写各的文件：

**Files:** Create `docs/plans/species_content/{lychee_longan|cherry_tomato|agarwood}.json` 与同名 `.md`

`.json` 形状：`{"sources": [...], "entries": [约定 A 的条目，images 留空数组], "image_candidates": [{"entry_id", "kind", "caption", "credit", "license", "source_url", "page_url", "why"}], "rejected": [{"name", "reason"}]}`

- [ ] **Step 1: 定条目。** 以设计稿 R3 的候选为起点，查作物病虫害防治的国标、行标、农业农村部和省级农业部门公开资料，定下每个品种 8–12 条；候选里查不到权威出处的移到 `rejected` 并写原因；出处里明确列为主要病虫害而候选没有的可以补，总数不超过 12。C1 里荔枝、龙眼共通的病虫害写成一条，`species` 写两个。
- [ ] **Step 2: 写知识字段。** `parts / period / conditions / signs / confirmation / actions` 每一项都要能在出处里找到，`.md` 里逐条记“字段 → 出处 id + 位置”。不写出处里没有的数字。
- [ ] **Step 3: 查登记药物。** 对每条病虫害，在中国农药信息网农药登记数据里按“登记作物 + 防治对象”查当前有效登记：
  - 点名登记的，`group_basis` 留空；按大类登记的（作物组或上位类群），写 `group_basis` 并给出归组的官方依据，找不到官方依据的不列。
  - 用量、方法、安全间隔期、每季最多次数：优先 GB/T 8321 原文；没有则取一个登记标签原文，`basis` 里记登记证号，`notes` 末尾加“不同产品标签有差别，以所购产品标签为准。”
  - 高毒、限制使用的不列；超过 6 种时按“标准点名 → 生物农药 → 低毒”取前 6，其余记在 `.md`。
  - 登记数据库查不了或查不实的，一律不列，`.md` 记“未能核实”。
  - 一条都没有时 `status: "NO_REGISTERED_DRUG"`，`summary` 写“未查到登记在该作物上的药物；以农艺、物理和生物措施为主。”
  - 属于全国农业植物检疫性有害生物的，加 `quarantine`（名录原文为依据）。
- [ ] **Step 4: 找图片候选。** 每条 1–3 张，只要授权明确的真实照片（Wikimedia Commons、政府或研究机构明确授权的公开图库）；记原图页面、作者、授权。**不下载。**
- [ ] **Step 5: 自查。** 每味药有 `basis` 且 `.md` 有原文位置；`drug.species ⊆ entry.species`；没有商品名、厂家。
- [ ] **Step 6: 提交** `docs(species-content): {品种} 病虫害内容与对照表`

### Task C4: 罗非鱼内容

**Files:** Create `docs/plans/species_content/tilapia.json`、`tilapia.md`（形状同上，`entries` 用约定 B）

- [ ] **Step 1: 定引用条目。** 从病原库 21 条里挑原文宿主涵盖罗非鱼且有权威出处说明罗非鱼会得的（候选：链球菌、嗜水气单胞菌、爱德华氏菌、小瓜虫、车轮虫、斜管虫、指环虫、三代虫）。每条的 `drugs` 只从病原库该条目已有的药里选：`applies_to` 原文是统称或带“等”的列举 → 留；写明禁用、慎用且罗非鱼落在其中 → 不留。`.md` 逐味记原文适用对象和判断。
- [ ] **Step 2: 定新写条目。** 候选：罗非鱼湖病毒病、传染性脾肾坏死病毒病、柱状黄杆菌病（烂鳃病）、弗朗西斯菌病、水霉病。每条要有 WOAH、FAO、国标行标或农业农村部出处；查不到的进 `rejected`。
- [ ] **Step 3: 新写条目的药。** 按病名收：水产养殖用药明白纸和兽药质量标准里主治写了该病名的才列；字段照病原库的药（`applies_to / indication / dose / course / withdrawal / not_for / notes / basis`），全部照原文。
- [ ] **Step 4:** 核对农业农村部公告第 573 号：属二类的加 `reportable`，文字照锦鲤库同类条目的写法。
- [ ] **Step 5:** 写 `actions`、`tilapia_note`（罗非鱼特有的发病特点，如高温季链球菌病，须有出处）、图片候选。
- [ ] **Step 6: 提交** `docs(species-content): 罗非鱼病害内容与对照表`

### Task M1: 合并内容、对照表、图片清单

**Files:**
- Modify: `src/huahai_iot_admin/data/crop_pest_knowledge.json`、`tilapia_disease_knowledge.json`
- Create: `docs/plans/SPECIES_PEST_CONTENT_TABLE_20261202.md`、`docs/plans/SPECIES_PEST_IMAGE_CANDIDATES_20261202.md`
- Create: `tests/test_species_catalog.py`

- [ ] **Step 1: 写校验测试** `tests/test_species_catalog.py`（针对真实资料文件）

```python
def test_species_and_entry_shape(): ...        # 四个品种齐全；每条必填键齐全；kind 与 category 搭配合法；id 唯一
def test_entry_counts(): ...                   # 每个品种 1–12 条（上限 12；少于 8 条须在对照表有说明，测试只卡上限和非空）
def test_every_drug_is_traceable(): ...        # 每味药 basis 非空且都在 sources 里；drug.species 非空且 ⊆ entry.species
def test_registered_crop_matches_species(): ...# group_basis 为空时 registered_crop 含对应 crop_names；否则 group_basis 非空
def test_status_matches_drugs(): ...           # REGISTERED ⇔ drugs 非空
def test_no_brand_or_maker_words(): ...        # 药名不含“公司”“有限”“牌”“®”
def test_banned_scopes_and_disclaimer(): ...   # scope ∈ {ALL, RESTRICTED}；disclaimer 与 Global Constraints 原文逐字相同
def test_tilapia_refs_resolve_and_drugs_exist_in_pathogen(): ...  # ref 存在；drugs 的 name 都在原条目里
def test_tilapia_reportable_has_basis(): ...
def test_images_metadata_complete(): ...       # 有 images 的每张：文件名规则、credit/license/source_url 非空（文件存在性留给 I1）
```

- [ ] **Step 2: 合并。** 把 `crop_common.json` 和三份作物内容并入 `crop_pest_knowledge.json`（`sources` 去重，id 冲突改名并同步引用）；C1 以外若出现跨任务的同一病虫害（如根结线虫、炭疽病在不同作物上是不同病原），**不合并**，各自保留、id 带品种前缀。把罗非鱼内容并入 `tilapia_disease_knowledge.json`。`images` 先留空。
- [ ] **Step 3: 写对照表**：按品种、按条目列出每味药的每个数字和原文位置，以及 `rejected` 和“未能核实”的清单。
- [ ] **Step 4: 写图片清单**：编号、所属条目、说明、作者、授权、原图页面网址、拟用文件名（`crop-…` / `tilapia-…`）。
- [ ] **Step 5: 跑测试** `pytest tests/test_species_catalog.py tests/test_species_knowledge.py -q` → 全过
- [ ] **Step 6: 提交** `feat(species-knowledge): 五个品种资料入库，对照表与图片候选清单`

### ⏸ 暂停点：图片清单交用户同意

把 `SPECIES_PEST_IMAGE_CANDIDATES_20261202.md` 交给用户，说明张数、来源站点和大约体积。用户同意哪些就下载哪些。**没有同意不执行 I1。**

### Task I1: 图片下载与处理

**Files:** Create `src/huahai_iot_admin/data/pathogen_media/crop-*.webp`、`tilapia-*.webp`；Modify 两份资料文件的 `images`；Modify `tests/test_species_catalog.py`

- [ ] **Step 1:** 逐张下载到一个新建的空目录（下载物当不可信数据处理），核对与清单页面的作者、授权一致；不一致的不收。
- [ ] **Step 2:** 转成 webp（长边 ≤ 1280）和缩略图（长边 ≤ 320），做法和体积照现有 `pathogen_media/` 里的图片；去掉元数据。
- [ ] **Step 3:** 在资料文件登记 `images`（file、thumb、kind、caption、credit、license、source_url）。
- [ ] **Step 4:** 测试补一条：登记的每个 `file`、`thumb` 在 `pathogen_media/` 里存在；`pathogen_media/` 里 `crop-`、`tilapia-` 开头的文件都被登记。跑 `pytest tests/test_species_catalog.py -q`。
- [ ] **Step 5:** 提交 `feat(species-knowledge): 五个品种病虫害图片`

### Task V1: 联调、全量对比、验收与上线说明

**Files:** Create `docs/plans/SPECIES_PEST_KNOWLEDGE_ACCEPTANCE_20261202.md`；Modify `DEPLOYMENT.md`（如有补充）

- [ ] **Step 1:** 所有分支合回 `claude/species-knowledge`（小程序合回 `claude/mini-species-knowledge`）。
- [ ] **Step 2: 后端全量对比**：全量 pytest，与 79ce538 的结果对比，新增失败为 0。
- [ ] **Step 3: admin-web**：`npm test` 全量、`npm run build`；在本机打开大屏知识库，逐个品种点一遍：切换、筛选、搜索、详情、图片、禁限用清单；确认“鱼类通用”与线上一致；确认网页上没有用量和安全间隔期。
- [ ] **Step 4: 小程序**：`node --test tests/*.cjs` 全量与 fe2b59b 对比；`node scripts/verify.js`。
- [ ] **Step 5: 接口实测**：本机起农事服务，开关关、开各请求一次五个品种，核对裁剪字段；请求 `fish`、未知 key 得 404。
- [ ] **Step 6: 写验收记录**：做了什么、测了什么、没测什么（微信开发者工具和真机界面需用户看）、每个品种的条目数、“未查到登记药物”的条目清单、“未能核实”清单。
- [ ] **Step 7:** `DEPLOYMENT.md` 核对：无迁移；农事 nginx 两层各 2 行；后台网页重新打包；小程序上传；上线前先核对线上 RELEASE-SHA 并合入其他会话已上线的提交。
- [ ] **Step 8: 提交** `docs(species-knowledge): 验收记录与上线说明`

之后做整分支最终审查（最强模型），修一轮，再向用户汇报并等待上线指示。
