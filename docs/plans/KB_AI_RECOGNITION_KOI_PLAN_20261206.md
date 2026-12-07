# 知识库拍照 AI 识别：加「锦鲤」品种 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 识别品种加「锦鲤」（键 `koi`），只给锦鲤公司；AI 只从锦鲤病害库里挑；候选里有国家规定须报告的疫病时显示黄框。

**Architecture:** `koi` 只进识别自己的品种清单，不进普通知识页的品种清单。是否给「锦鲤」由公司类型决定：后端读 `farm.company_business_type()`，数据库函数再查一次。候选快照直接用现有 `koi_disease_guide.build(False)`。黄框文字由后端放进 `result.report_notice`，两端只显示。

**Tech Stack:** Python 3.12 + FastAPI + psycopg（`uv run --frozen pytest`）；PostgreSQL 迁移（`sql/baseline/next`）；admin-web React 19 + vitest；小程序原生 + `node:test`。

**Spec:** `docs/plans/KB_AI_RECOGNITION_KOI_DESIGN_20261206.md`（下称“设计稿”）。原功能：`KB_AI_RECOGNITION_DESIGN_20261205.md`、接口约定 `KB_AI_RECOGNITION_API_CONTRACT_20261205.md`。

## Global Constraints

- 品种键 `koi`，名称 `锦鲤`。锦鲤公司 = `farm.company_business_type() = 'KOI'`（后端用现有 `koi_manual.is_koi(tx)`）。
- 锦鲤公司的品种顺序：`koi` 第一，其余按原顺序；其他公司的 `species` 与现在逐字相同。
- 非锦鲤公司发 `koi`、重新识别 `koi` 记录：422 `KB_RECOGNITION_SPECIES_INVALID`；判对错选 `koi` 条目作答案：422 `KB_RECOGNITION_ANSWER_INVALID`。
- 知识库版本串：`koi:{锦鲤库 version}+pathogen:{病原库 version}`。
- 黄框原文（一字不改）：`疑似二类动物疫病：照片只能提示疑似，确诊须送检（如 PCR）。疑似时请先向当地农业农村主管部门报告，不要自行用药，不要转移鱼和水。`
- 黄框条件：候选里有 `species_key == "koi"` 且该条目在锦鲤库里带 `reportable` 标记（现为 `khv`、`svc`、`cev`、`aeromonas`，读资料得到，不写死）。带标记的候选里没有 `category == "virus"` 的，去掉 `（如 PCR）` 这 7 个字符，其余不变。只在详情里给，列表里为 `null`。
- 不换模型，不改 `PROMPT_VERSION`，不改锦鲤病害资料，不改其他品种的行为，不改 nginx，不动识别开关。
- 090 / 091 / 092 已上线，不改这三个文件；数据库改动只在新迁移 093。
- 两个仓库都是公开的：提交、PR 里不能有密钥、密码、真实手机号、服务器地址。
- 不推送、不部署、不执行生产迁移、不上传小程序——这些都要用户另外同意（见文末“上线”）。
- 平台仓工作目录 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-kbr-koi-20261206`（分支 `claude/kb-recognition-koi`）。任务 1→2→3→4 在这里按顺序做。小程序任务 5、6 在另一个仓库，可与平台任务同时进行。
- admin-web 类型检查用 `npm run typecheck`（`tsc -b`），不用 `tsc --noEmit`。

## Review Focus

1. 水产公司绕过界面用接口硬发 `koi`（新建和重新识别两条路）→ 都应 422，库里不留记录。测试在任务 1（库）和任务 3（接口）。
2. 锦鲤病害资料文件读不到或损坏 → 只影响「锦鲤」这一项（清单里不出现锦鲤），其他品种的识别和说明文字过滤照常。测试在任务 2。
3. 公司由锦鲤改成水产后留下的旧锦鲤记录 → 能看、能判（不能选锦鲤条目），没有“重新识别”，候选不能点进详情，页面不报错。测试在任务 3。
4. 黄框只该在详情出现：鱼类通用库的嗜水气单胞菌不出、列表不出、只有细菌那条时不带“（如 PCR）”。测试在任务 2、3。
5. 迁移 093 重复执行、以及库里已有锦鲤记录时回滚 → 重复执行无报错；回滚被拒绝且数据不动。测试在任务 1。

---

### Task 1: 迁移 093（放开 `koi`，按公司类型把关）

**Files:**
- Create: `sql/baseline/next/093_kb_recognition_koi.sql`
- Create: `sql/baseline/next/rollback/093_kb_recognition_koi_down.sql`
- Create: `tests/farm/test_kb_recognition_093_postgres.py`
- Modify: `docs/DEPLOYMENT.md`（第 18 节）、`tests/farm/test_kb_recognition_deploy_doc.py`

**Interfaces:**
- Produces: `farm.kb_recognition_create(...)`、`farm.kb_recognition_retry(...)` 签名不变；新增行为：`koi` 只在锦鲤公司可用，否则 `HUAI_REASON:KB_RECOGNITION_SPECIES_INVALID`（ERRCODE `22023`）。

- [ ] **Step 1: 写失败的测试** `tests/farm/test_kb_recognition_093_postgres.py`

  照 `test_kb_recognition_092_postgres.py` 的开头写：模块夹具用 owner 自动提交连接依次执行 090、093_down、093、093；数据用例用 `tx_database()` 事务，结束回滚。事务里用 owner 执行 `UPDATE iot.organizations SET business_type='KOI' WHERE organization_id=%s`（`ORG`）把演练公司临时变成锦鲤公司。建任务不能用 090 测试里的 `_create`（品种写死 `'fish'`），自己写一个带 `species` 参数的同形函数。用例：

  ```python
  def test_koi_create_only_in_koi_company(c):
      # 水产公司：SPECIES_INVALID，且 kb_recognition_jobs 没有新行
      # 改成 KOI 后：成功，行的 species_key == 'koi'
  def test_koi_retry_blocked_after_company_type_change(c):
      # KOI 公司建 koi 任务 → 改回 AQUACULTURE → kb_recognition_retry 报 SPECIES_INVALID
      # 同一事务里 fish 任务的 retry 照常成功
  def test_species_check_constraint_single_and_lists_koi(c):
      # pg_constraint 里 farm.kb_recognition_jobs 上定义含 species_key 的 CHECK 恰好 1 条，且定义含 'koi'
  def test_down_refuses_when_koi_rows_exist(c):
      # 有 koi 行时执行 093_down 报错，错误文字含“锦鲤识别记录”；行还在
  ```

- [ ] **Step 2: 跑测试确认失败**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_093_postgres.py -q`
  Expected: FAIL（093 文件不存在）。没起本机测试库时是 skip——那就先起库（`.local/farm-dev/owner-dsn`），这组测试不能跳过。

- [ ] **Step 3: 写 `093_kb_recognition_koi.sql`**

  文件头注释、`BEGIN; SET LOCAL lock_timeout/statement_timeout`、属主与授权的 `DO $grants$` 块照 092 的格式；写明“可重复执行”和回退文件。内容：

  1. 前置检查：`to_regclass('farm.kb_recognition_jobs')` 与 `to_regprocedure('farm.company_business_type()')` 任一为空就 `RAISE EXCEPTION`。
  2. 换 CHECK（一条语句，可重复执行）：

     ```sql
     ALTER TABLE farm.kb_recognition_jobs
       DROP CONSTRAINT IF EXISTS kb_recognition_jobs_species_key_check,
       ADD CONSTRAINT kb_recognition_jobs_species_key_check
         CHECK (species_key IN ('fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood', 'koi'));
     ```

  3. `CREATE OR REPLACE FUNCTION farm.kb_recognition_create`：函数体逐字抄 090（第 299–365 行），只改品种判断那一段为：

     ```sql
     IF p_species_key IS NULL
        OR p_species_key NOT IN ('fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood', 'koi')
        OR (p_species_key = 'koi' AND farm.company_business_type() IS DISTINCT FROM 'KOI') THEN
       RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_SPECIES_INVALID' USING ERRCODE = '22023';
     END IF;
     ```

  4. `CREATE OR REPLACE FUNCTION farm.kb_recognition_retry`：函数体逐字抄 090（第 367–422 行），在“同号重放”那段之后、取 `admin` 之前加：

     ```sql
     IF src.species_key = 'koi' AND farm.company_business_type() IS DISTINCT FROM 'KOI' THEN
       RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_SPECIES_INVALID' USING ERRCODE = '22023';
     END IF;
     ```

     放在重放判断之后，是为了让已经成功过的同号请求仍然幂等返回。
  5. 两个函数的 `OWNER TO huahai_owner`、`REVOKE ALL … FROM PUBLIC`、`GRANT EXECUTE … TO huahai_farm_runtime`。

- [ ] **Step 4: 写 `093_kb_recognition_koi_down.sql`**

  先 `IF EXISTS (SELECT 1 FROM farm.kb_recognition_jobs WHERE species_key = 'koi') THEN RAISE EXCEPTION '093 回退被拒绝：库里已有锦鲤识别记录（训练数据，不能删）。需要回退请先从备份恢复或与负责人确认处理办法'`；否则把 CHECK 恢复成 6 个值，并把两个函数恢复成 090 的原文（逐字抄 090）。文件头写明这个闸门。

- [ ] **Step 5: 跑测试通过，并回归 090 / 092 的库测试**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_093_postgres.py tests/farm/test_kb_recognition_090_postgres.py tests/farm/test_kb_recognition_092_postgres.py -q`
  Expected: PASS。注意 090 测试的模块夹具会重新执行 090（把两个函数换回旧版）——所以 093 测试的模块夹具必须自己再执行 093，不依赖执行顺序。

- [ ] **Step 6: 部署文档与文档测试**

  `tests/farm/test_kb_recognition_deploy_doc.py` 的 `test_deploy_units_and_doc` 加一行：`assert "093_kb_recognition_koi.sql" in doc and "093_kb_recognition_koi_down.sql" in doc`。跑一次确认失败，再改 `docs/DEPLOYMENT.md` 第 18 节：迁移表加 093 一行（内容、回退及“有锦鲤记录就拒绝回退”）；新增一小节“18.x 加锦鲤品种（093）”，写清顺序“备份 → 093 → 后端 → 网页 → 小程序”、093 可在旧代码运行时提前执行（旧代码不会发 `koi`）、回退闸门。跑测试通过。

- [ ] **Step 7: Commit**

  ```bash
  git add sql/baseline/next/093_kb_recognition_koi.sql sql/baseline/next/rollback/093_kb_recognition_koi_down.sql tests/farm/test_kb_recognition_093_postgres.py tests/farm/test_kb_recognition_deploy_doc.py docs/DEPLOYMENT.md
  git commit -m "feat(kb-recognition): migration 093 allows koi species for koi companies"
  ```

---

### Task 2: 知识模块认 `koi`（快照、品种清单、药名、黄框文字）

**Files:**
- Modify: `src/huahai_iot_farm/kb_recognition_knowledge.py`
- Test: `tests/farm/test_kb_recognition_knowledge.py`

**Interfaces:**
- Consumes: `huahai_iot_admin.koi_disease_guide.build(False)`、`.catalog()`（现有）。
- Produces（任务 3 要用，名字和签名以此为准）：
  - `KOI: str = "koi"`、`KOI_NAME: str = "锦鲤"`
  - `SPECIES_KEYS: tuple[str, ...]` = 原清单 + `("koi",)`
  - `species_options(koi: bool = False) -> list[dict]`：`koi=True` 且锦鲤资料读得到时，在最前面加 `{"key": "koi", "name": "锦鲤"}`；读不到就不加，不抛错。
  - `snapshot("koi") -> Snapshot`：16 条，`version` 按 Global Constraints。
  - `drug_terms(species_key: str | None = None) -> frozenset[str]`：只有 `species_key == "koi"` 时才并入锦鲤库的药名（锦鲤资料坏了不连累其他品种）。`validate` 里改成 `drug_terms(snap.species_key)`。
  - `REPORT_NOTICE: str`（Global Constraints 的原文）
  - `report_notice(candidates: list[dict]) -> str | None`：`candidates` 是存库形状（每项有 `species_key`、`entry_id`）。锦鲤资料读不到时返回 `None`。

- [ ] **Step 1: 写失败的测试**（加到 `tests/farm/test_kb_recognition_knowledge.py`）

  先把 `test_snapshot_fish_and_crop_and_tilapia` 里 `k.snapshot("koi")` 那两行改成 `k.snapshot("nope")`（未知键仍抛 `UnknownSpecies`）。新增：

  ```python
  def test_koi_snapshot_options_and_prompt(species):
      from huahai_iot_admin import koi_disease_guide
      s = k.snapshot("koi")
      ids = {c.entry_id for c in s.entries}
      assert len(s.entries) == len(koi_disease_guide.catalog()["entries"])
      assert {"khv", "svc", "cev", "columnaris", "argulus", "ich"} <= ids
      assert s.version.startswith("koi:") and "+pathogen:" in s.version
      assert k.find_entry("koi", "khv").name == "锦鲤疱疹病毒病"
      assert k.find_entry("koi", "ich").name == "小瓜虫"          # 引用条目的名称取病原库
      assert "koi" not in [o["key"] for o in k.species_options()]
      assert k.species_options(koi=True)[0] == {"key": "koi", "name": "锦鲤"}
      assert [o["key"] for o in k.species_options(koi=True)][1:] == [o["key"] for o in k.species_options()]
      assert "本次品种：锦鲤。" in k.build_prompt(s)
      r = k.validate(_raw(candidates=[{"entry_id": "khv", "likelihood": "HIGH", "reason": "鳃坏死"}]), s)
      assert r["candidates"][0]["species_key"] == "koi" and r["candidates"][0]["name"] == "锦鲤疱疹病毒病"


  def test_report_notice():
      koi = lambda *ids: [{"species_key": "koi", "entry_id": i} for i in ids]
      assert k.REPORT_NOTICE == ("疑似二类动物疫病：照片只能提示疑似，确诊须送检（如 PCR）。"
                                 "疑似时请先向当地农业农村主管部门报告，不要自行用药，不要转移鱼和水。")
      assert k.report_notice(koi("ich", "cev")) == k.REPORT_NOTICE
      assert k.report_notice(koi("aeromonas", "khv")) == k.REPORT_NOTICE
      assert k.report_notice(koi("aeromonas")) == k.REPORT_NOTICE.replace("（如 PCR）", "")
      assert k.report_notice(koi("ich", "columnaris")) is None
      assert k.report_notice([{"species_key": "fish", "entry_id": "aeromonas"}]) is None
      assert k.report_notice([]) is None


  def test_broken_koi_catalog_only_affects_koi(species, monkeypatch, tmp_path):
      from huahai_iot_admin import koi_disease_guide
      monkeypatch.setattr(koi_disease_guide, "CATALOG_PATH", tmp_path / "missing.json")
      monkeypatch.setattr(koi_disease_guide, "_cache", None)
      assert "koi" not in [o["key"] for o in k.species_options(koi=True)]
      with pytest.raises(k.KnowledgeUnavailable):
          k.snapshot("koi")
      assert k.report_notice([{"species_key": "koi", "entry_id": "khv"}]) is None
      assert k.snapshot("fish").entries and k.drug_terms("fish")   # 其他品种照常
  ```

- [ ] **Step 2: 跑测试确认失败**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_knowledge.py -q`
  Expected: 三个新用例 FAIL，其余 PASS。

- [ ] **Step 3: 实现**（`kb_recognition_knowledge.py`）

  - `snapshot`：`koi` 分支用 `koi_disease_guide.build(False)`，类别名用它的 `categories`；读取失败照现有写法抛 `KnowledgeUnavailable`。
  - `build_prompt`、服务里取品种名都要能拿到“锦鲤”：`build_prompt` 里改用 `species_options(koi=True)` 找名称。
  - `drug_terms("koi")`：在现有三份资料之外再遍历 `koi_disease_guide.catalog()["entries"]`，现有循环体已同时认 `treatment.drugs[].name` 和条目自己的 `drugs[].name`。
  - `report_notice`：从 `koi_disease_guide.catalog()["entries"]` 取 `{id: category}`（只取带 `reportable` 的）。

- [ ] **Step 4: 跑测试通过**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_knowledge.py tests/farm/test_kb_recognition_worker_postgres.py -q`
  Expected: PASS（识别进程调用 `kb.snapshot` / `build_prompt` 的签名没变）。

- [ ] **Step 5: Commit**

  ```bash
  git add src/huahai_iot_farm/kb_recognition_knowledge.py tests/farm/test_kb_recognition_knowledge.py
  git commit -m "feat(kb-recognition): koi snapshot, species option and report notice"
  ```

---

### Task 3: 接口按公司类型给「锦鲤」

**Files:**
- Modify: `src/huahai_iot_farm/kb_recognition_service.py`
- Modify: `docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md`
- Test: `tests/farm/test_kb_recognition_api.py`

**Interfaces:**
- Consumes: 任务 2 的 `kb.KOI`、`kb.species_options(koi)`、`kb.report_notice(candidates)`；`koi_manual.is_koi(tx) -> bool`。
- Produces（接口回包，任务 4、5、6 要用）：
  - `GET /kb-recognition/config` 的 `species`：锦鲤公司第一项是 `{"key":"koi","name":"锦鲤"}`。
  - Job 的 `result` 多一个键 `report_notice: string | null`（只在详情里有文字，列表里恒为 `null`）。
  - `caps.retry`：`koi` 记录而当前公司不是锦鲤公司时为 `false`。
  - 候选的 `detail_available`、`thumb`：`koi` 候选而当前公司不是锦鲤公司时为 `false` / `null`。

- [ ] **Step 1: 写失败的测试**（`tests/farm/test_kb_recognition_api.py`）

  `FakeTx.__init__` 加参数 `koi=False`；`FakeTx.one` 里在抛 `AssertionError` 之前加一支：SQL 含 `company_business_type` 时返回 `{"business_type": "KOI" if self.koi else "AQUACULTURE"}`。新增用例：

  ```python
  KOI_CANDIDATES = [{"species_key": "koi", "entry_id": "khv", "name": "锦鲤疱疹病毒病", "latin": "CyHV-3",
                     "likelihood": "HIGH", "reason": "鳃坏死", "thumb": "koi-khv-1-thumb.webp"}]


  def koi_row():
      return {**job_row(candidates=KOI_CANDIDATES), "species_key": "koi"}


  def test_config_species_by_company_type():
      keys = lambda koi: [s["key"] for s in make_client(FakeTx({CREATE}, koi=koi), kb_settings=settings())
                          .get(BASE + "/kb-recognition/config").json()["data"]["species"]]
      assert keys(True)[:3] == ["koi", "fish", "tilapia"]
      assert "koi" not in keys(False) and keys(True)[1:] == keys(False)


  def test_koi_create_only_for_koi_company(tmp_path):
      asset = uuid4(); jpeg(tmp_path, asset)
      body = {"client_job_id": str(uuid4()), "species_key": "koi", "asset_ids": [str(asset)]}
      tx = FakeTx({CREATE}, job=koi_row())
      assert reason(make_client(tx, kb_settings=settings(), root=tmp_path).post(BASE + "/kb-recognition-jobs", json=body), 422) \
          == "KB_RECOGNITION_SPECIES_INVALID"
      assert tx.called("kb_recognition_create") == []
      tx = FakeTx({CREATE}, job=koi_row(), koi=True)
      created = make_client(tx, kb_settings=settings(), root=tmp_path).post(BASE + "/kb-recognition-jobs", json=body)
      assert created.status_code == 201 and tx.called("kb_recognition_create")[0][1] == "koi"


  def test_koi_job_view_notice_and_former_koi_company():
      def show(koi, include_reasons=True):
          return svc.job_view(koi_row(), actor=ME, view="COMPANY", perms=frozenset({CREATE, REVIEW}), enabled=True,
                              include_reasons=include_reasons, koi=koi)
      detail = show(True)
      assert detail["species_name"] == "锦鲤" and detail["caps"]["retry"] is True
      assert detail["result"]["report_notice"].startswith("疑似二类动物疫病")
      assert detail["result"]["candidates"][0]["detail_available"] is True
      assert show(True, include_reasons=False)["result"]["report_notice"] is None
      former = show(False)   # 公司已不是锦鲤公司
      assert former["caps"]["retry"] is False and former["caps"]["review"] is True
      assert former["result"]["candidates"][0]["detail_available"] is False
      assert former["result"]["candidates"][0]["thumb"] is None
      assert svc.job_view(job_row(), actor=ME, view="COMPANY", perms=frozenset({CREATE}), enabled=True,
                          include_reasons=True)["result"]["report_notice"] is None


  def test_review_koi_answer_only_in_koi_company():
      answer = {"verdict": "WRONG", "answer": {"type": "ENTRY", "species_key": "koi", "entry_id": "cev"}}
      def send(koi):
          job = job_row(); tx = FakeTx({REVIEW}, job=job, koi=koi)
          response = make_client(tx, kb_settings=settings()).post(
              BASE + f"/kb-recognition-jobs/{job['job_id']}/reviews", json={"client_command_id": str(uuid4()), **answer})
          return response, tx
      ok, tx = send(True)
      assert ok.status_code == 200 and tx.called("kb_recognition_add_review")[0][4].obj == {
          "type": "ENTRY", "species_key": "koi", "entry_id": "cev", "name": "鲤浮肿病"}
      assert reason(send(False)[0], 422) == "KB_RECOGNITION_ANSWER_INVALID"
  ```

- [ ] **Step 2: 跑测试确认失败**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_api.py -q`
  Expected: 四个新用例 FAIL；旧用例 PASS。

- [ ] **Step 3: 实现**（`kb_recognition_service.py`）

  - `config`：`"species": kb.species_options(koi=koi_manual.is_koi(tx))`。
  - `create_job`：品种键检查之后，`koi` 且 `not koi_manual.is_koi(tx)` → `KB_RECOGNITION_SPECIES_INVALID`（在调库之前）。
  - `retry_job`：不加代码——库函数会抛 `KB_RECOGNITION_SPECIES_INVALID`，`_call` 已把它翻成 422。
  - `job_view(..., koi: bool = False)`、`_result(row, knowledge, include_reasons, koi)`：按 Interfaces 的四条回包规则改。`report_notice` 用存库的原始候选算（`kb.report_notice(stored.get("candidates") or [])`），只在 `include_reasons` 为真时算。
  - `_Knowledge.species_name` 改用 `kb.species_options(koi=True)`（记录上的品种名与当前公司类型无关）。
  - `_show`、`list_jobs`：各调一次 `koi_manual.is_koi(tx)` 传进 `job_view`（列表整页只查一次）。
  - `resolve_answer(row, verdict, answer, *, koi: bool = False)`：`WRONG` + `ENTRY` + `species_key == kb.KOI` + `not koi` → `_invalid_answer()`。`add_review` 传 `koi=koi_manual.is_koi(tx)`。“说对了”选候选的那条路不改（AI 给的候选本来就在记录里）。

- [ ] **Step 4: 跑测试通过，回归识别全部测试**

  Run: `uv run --frozen pytest tests/farm/test_kb_recognition_*.py tests/admin/test_farm_deployment_assets.py -q`
  Expected: PASS。库测试里如有用例写死“六个品种”，按新行为改断言（水产公司仍是六个）。

- [ ] **Step 5: 更新接口约定**（`KB_AI_RECOGNITION_API_CONTRACT_20261205.md`）

  §3.1 写明锦鲤公司的 `species` 第一项是锦鲤、其他公司没有；§3.2、§3.5 加“非锦鲤公司发 / 重新识别 `koi` → 422 `KB_RECOGNITION_SPECIES_INVALID`”；§3.6 加“非锦鲤公司不能选 `koi` 条目作答案”；§4 的 `result` 加 `report_notice`（含黄框原文和显示规则）及 `caps.retry`、`detail_available` 的新条件。

- [ ] **Step 6: Commit**

  ```bash
  git add src/huahai_iot_farm/kb_recognition_service.py tests/farm/test_kb_recognition_api.py docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md
  git commit -m "feat(kb-recognition): offer koi species to koi companies only"
  ```

---

### Task 4: 电脑后台（锦鲤条目目录 + 黄框）

**Files:**
- Modify: `admin-web/src/kbRecognition/kbKnowledgeCatalog.ts`、`kbRecognition.api.ts`、`KbResultView.tsx`、`KbEntryPreview.tsx`、`admin-web/src/kb-recognition.css`
- Test: `admin-web/src/kbRecognition/kbKnowledgeCatalog.test.ts`、`KbResultView.test.tsx`、`KbStartPanel.test.tsx`

**Interfaces:**
- Consumes: 任务 3 的回包（`species` 顺序、`result.report_notice`）。
- Produces: `kbEntryOptions('koi')` / `findKbEntry('koi', id)`；`KbResult.report_notice?: string | null`。

- [ ] **Step 1: 写失败的测试**

  - `kbKnowledgeCatalog.test.ts` 新增：`kbEntryOptions('koi')` 条数等于 `koi_disease_knowledge.json` 的 `entries.length`、id 不重复；`findKbEntry('koi','ich')?.name === '小瓜虫'`（引用条目取病原库）且 `signs`、`images.length` 有值；`findKbEntry('koi','khv')?.name === '锦鲤疱疹病毒病'`；`findKbEntry('fish','khv')` 为 `undefined`。
  - `KbResultView.test.tsx` 新增：`result.report_notice` 有文字时，页面上有这段文字（`role="note"`），且在候选列表之前；为 `null` 或没有这个键时不出现；`outcome` 不是 `CANDIDATES` 时不出现。
  - `KbStartPanel.test.tsx` 新增：`config.species` 第一项是 `{ key: 'koi', name: '锦鲤' }` 时，直接提交的 `species_key` 是 `'koi'`。

- [ ] **Step 2: 跑测试确认失败**

  Run: `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition`
  Expected: 目录和黄框的新用例 FAIL；发起面板的新用例直接 PASS（现有逻辑就是取第一项，这条只是防回归）。

- [ ] **Step 3: 实现**

  - `kbKnowledgeCatalog.ts`：`import koiCatalog from '../../../src/huahai_iot_admin/data/koi_disease_knowledge.json'`；`koi` 分支把每条变成 `EntryLike`：带 `ref` 的取病原库同 id 条目的 `name / latin / signs / confirmation / images`，`id` 用锦鲤条目自己的；不带 `ref` 的原样。文件头注释里的品种说明加上锦鲤。
  - `kbRecognition.api.ts`：`KbResult` 加 `report_notice?: string | null`。
  - `KbResultView.tsx`：`CANDIDATES` 分支里、“AI 认为可能是”标题之前：`{result.report_notice && <p className="kb-report-notice" role="note">{result.report_notice}</p>}`。
  - `kb-recognition.css`：`.kb-report-notice` 用现有警示色变量（`--warn` 左边线、`--warn-weak` 底、`--warn-ink` 字），间距用文件里已有的变量，字重加粗。
  - `KbEntryPreview.tsx`：`target.species_key === 'koi'` 时，底部那句改成“用药与详细资料请在小程序的锦鲤病害知识里查看”。

- [ ] **Step 4: 跑测试与类型检查**

  Run: `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition src/spacing-tokens.test.ts && npm run typecheck`
  Expected: PASS，无类型错误。

- [ ] **Step 5: Commit**

  ```bash
  git add admin-web/src/kbRecognition admin-web/src/kb-recognition.css
  git commit -m "feat(admin-web): koi entries and report notice in KB recognition"
  ```

---

### Task 5: 小程序——识别服务与发起页

小程序仓库。新建工作目录（在任一小程序工作目录里执行）：

```bash
git fetch origin && git worktree add ../huahai-iot-miniapp-kbr-koi-20261206 -b claude/mini-kb-recognition-koi origin/main
```

`node_modules` 可从 `../huahai-iot-miniapp-release-20261206-kbr` 做软链接，**提交前删掉软链接**。

**Files:**
- Modify: `miniprogram/services/recognition.js`、`miniprogram/recognition/create/index.js`
- Test: `tests/kb-recognition-service.test.cjs`、`tests/kb-recognition-create.test.cjs`

**Interfaces:**
- Consumes: 任务 3 的回包；`GET /koi/disease-knowledge`（现有，返回 `{ entries: [{ id, name, latin, … }] }`）。
- Produces（任务 6 要用）：`jobView(job).reportNotice: string`（没有时为 `''`）；`detailRoute('koi', id)`。

- [ ] **Step 1: 写失败的测试**

  `tests/kb-recognition-service.test.cjs` 新增：

  ```js
  test('锦鲤：条目跳锦鲤病害详情，判错条目取锦鲤库，黄框文字进页面数据', async () => {
    assert.equal(r.detailRoute('koi', 'khv'), '/koi/disease/detail/index?id=khv')
    const api = { get: async url => { assert.equal(url, '/koi/disease-knowledge'); return { entries: [{ id: 'khv', name: '锦鲤疱疹病毒病', latin: 'CyHV-3' }, { id: '', name: '坏条目' }] } } }
    assert.deepEqual(await r.entryOptions(api, 'koi'), [{ entryId: 'khv', name: '锦鲤疱疹病毒病', sub: 'CyHV-3' }])
    assert.equal(r.jobView(job({ result: { ...job().result, report_notice: '疑似二类动物疫病：…' } })).reportNotice, '疑似二类动物疫病：…')
    assert.equal(r.jobView(job()).reportNotice, '')
    assert.equal(r.jobView(job({ result: { ...job().result, outcome: 'NO_MATCH', candidates: [], report_notice: 'x' } })).reportNotice, '')
  })
  ```

  `tests/kb-recognition-create.test.cjs` 新增：

  ```js
  test('清单里有锦鲤时默认选锦鲤，不管入口带的是哪个品种', async () => {
    const species = [{ key: 'fish', name: '鱼类' }, { key: 'koi', name: '锦鲤' }]
    assert.equal((await open({ species: 'fish', config: config({ species }) })).data.speciesIndex, 1)
  })
  ```

- [ ] **Step 2: 跑测试确认失败**

  Run: `node --test tests/kb-recognition-service.test.cjs tests/kb-recognition-create.test.cjs`
  Expected: 两个新用例 FAIL。

- [ ] **Step 3: 实现**

  - `detailRoute`：`koi` → `'/koi/disease/detail/index?id=' + enc(entryId)`。
  - `entryOptions`：`koi` → 读 `/koi/disease-knowledge`，过滤掉没有 `id` 或 `name` 的条目，`sub` 取 `latin`。
  - `jobView`：加 `reportNotice`（只在 `outcome === 'CANDIDATES'` 时取 `result.report_notice`，按字符串白名单取）。
  - 发起页 `load()`：`speciesOptions` 里有 `koi` 就选它，否则保持现在的逻辑。

- [ ] **Step 4: 跑测试通过**

  Run: `node --test tests/kb-recognition-service.test.cjs tests/kb-recognition-create.test.cjs`
  Expected: PASS。

- [ ] **Step 5: Commit**

  ```bash
  git add miniprogram/services/recognition.js miniprogram/recognition/create/index.js tests/kb-recognition-service.test.cjs tests/kb-recognition-create.test.cjs
  git commit -m "feat(recognition): koi species routes, entries and default"
  ```

---

### Task 6: 小程序——锦鲤病害页入口 + 结果页黄框

**Files:**
- Modify: `miniprogram/koi/disease/index.js`、`index.wxml`、`index.wxss`
- Modify: `miniprogram/recognition/result/index.wxml`、`index.wxss`
- Test: `tests/koi-disease-pages.test.cjs`、`tests/kb-recognition-result.test.cjs`

**Interfaces:**
- Consumes: 任务 5 的 `jobView().reportNotice`；`recognition.mayAsk`、`recognition.getConfig`（现有）。

- [ ] **Step 1: 写失败的测试**

  `tests/koi-disease-pages.test.cjs`（该文件有自己的 `harness`，`get` 选项可按地址返回）新增：

  - 权限有 `iot.knowledge.read` + `kb_recognition.create`，`/kb-recognition/config` 返回 `enabled: true, caps: { create: true, review: false }` → `p.data.recognition` 深等于 `{ show: true, canCreate: true, canList: true, open: true }`；`p.openRecognitionCreate()` 后最后一次跳转是 `/recognition/create/index?species=koi`；`p.openRecognitionRecords()` 跳 `/recognition/records/index`。
  - `enabled: false` → `open: false`，`openRecognitionCreate()` 不跳转（弹“AI 识别暂未开放”）。
  - 没有任何识别权限码 → 不请求 `/kb-recognition/config`，`recognition.show === false`，病害列表照常显示。
  - 配置请求失败 → 病害列表照常显示，`recognition.show === false`。
  - `index.wxml` 里有“拍照识别”“识别记录”。

  `tests/kb-recognition-result.test.cjs` 新增：记录的 `result.report_notice` 有文字 → `p.data.job.reportNotice` 等于它；`recognition/result/index.wxml` 源码里 `job.reportNotice` 那一行出现在 `wx:for="{{job.candidates}}"` 之前。

- [ ] **Step 2: 跑测试确认失败**

  Run: `node --test tests/koi-disease-pages.test.cjs tests/kb-recognition-result.test.cjs`
  Expected: 新用例 FAIL。

- [ ] **Step 3: 实现**

  - `koi/disease/index.js`：照 `pages/knowledge/index.js` 第 4–5、38–47、146–153 行的写法加 `recognition` 页面数据、读配置、两个按钮方法；区别只有一处——发起页地址固定带 `species=koi`。读配置与读病害资料同时发，互不影响。
  - `koi/disease/index.wxml`：标题下面、免责声明上面，放与 `pages/knowledge/index.wxml` 第 7 行相同的入口块。
  - `koi/disease/index.wxss`：把 `pages/knowledge/index.wxss` 里 `.recognition-entry*` 那 5 条规则抄过来（页面样式不共享）。
  - `recognition/result/index.wxml`：`CANDIDATES` 分支里、候选循环之前加 `<view wx:if="{{job.reportNotice}}" class="warning rec-report">{{job.reportNotice}}</view>`（`.warning` 是全局已有的黄色提示样式）；`index.wxss` 加 `.rec-report{font-weight:600}`。

- [ ] **Step 4: 跑全部测试和检查**

  Run（仓库根目录）: `TZ=Asia/Shanghai node scripts/ci-test.js && (cd miniprogram && npm run check)`
  Expected: 全部通过。

- [ ] **Step 5: Commit**（先删 `node_modules` 软链接）

  ```bash
  git add miniprogram/koi/disease miniprogram/recognition/result tests/koi-disease-pages.test.cjs tests/kb-recognition-result.test.cjs
  git commit -m "feat(koi): recognition entry on koi disease page and report notice"
  ```

---

## 做完之后

1. **本地验收（直接做，不用问）**：平台仓全量 `uv run --frozen pytest tests/farm/test_kb_recognition_*.py -q` 与 admin-web `npm test`；本机起锦鲤公司，电脑后台「AI 识别」里确认默认锦鲤、条目预览能开、水产公司没有锦鲤；平台超管进锦鲤公司判对错能选锦鲤条目。
2. **终审**：整条分支做一次全面审查（两个仓库各一次）。
3. **PR**：两个仓库各开一个 PR，等 CI 全绿。合并需要用户同意。

## 上线（不在开发任务里，每一步都要用户同意）

顺序固定：备份数据库 → 执行迁移 093 → 后端发布（接口和识别进程重启）→ 网页发布 → 小程序开发版上传（版本号从 `0.6.12-rc.<当天日期>` 起）。nginx 不改，识别开关不动。

- **迁移 093 回滚需要额外步骤**：一旦库里有锦鲤识别记录，回退脚本会拒绝执行，只能靠备份或另行处理。执行前要再提醒用户一次。
- 093 可以先于代码执行（旧代码不会发 `koi`）；反过来不行——代码先上的话，锦鲤公司能看到「锦鲤」但发起会被库拒绝。
- 上线后在服务器上用锦鲤库实调一次模型，确认能返回合格结果；再用锦鲤公司账号在小程序开发版真机走一遍。
