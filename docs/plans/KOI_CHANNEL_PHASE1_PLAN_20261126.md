# 锦鲤通道 第 1 步（水质通道）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 平台能开“锦鲤”类型的公司；锦鲤公司的人登录物联网小程序后看到锦鲤专用的鱼池首页（全部 18 项水质指标带四档评级）、指标详情页、手工填数页和 AI 每日摘要；水产公司一切不变。

**Architecture:** 公司表加 `business_type`。后端新增一组只对锦鲤公司开放的 `/koi/...` 接口，评级、算出来的指标、当天分析、摘要全部在后端算好，小程序只负责显示。四档范围和说明文字放在后端代码里（带版本号）。预警沿用现有 v2 预警（`farm.alert_items`），只换锦鲤公司的默认线。

**Tech Stack:** Python 3 + FastAPI + psycopg3 + PostgreSQL（后端）；React 19 + Vite + TS（admin-web）；原生微信小程序 + Vant Weapp（小程序）；阿里云百炼（摘要文字）。

**Spec:** `docs/plans/KOI_CHANNEL_DESIGN_20261125.md`（本计划只覆盖其第 11 节的“步骤 1”；鱼档案和品相评分另写计划）。

## 仓库与基线

| 部分 | 目录 | 分支 | 基线 |
|---|---|---|---|
| 后端 + admin-web | `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-20261125` | `claude/koi-channel` | a90ce31 |
| 小程序 | 新建工作目录 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126`（从 `huahai-iot-miniapp-user-system-20261123` 的仓库 `git worktree add -b claude/mini-koi … 9c317b4`） | `claude/mini-koi` | 9c317b4 |

小程序新工作目录缺 gitignore 的 `miniprogram/config.js`：从 `huahai-iot-miniapp-user-system-20261123/miniprogram/config.js` 拷一份（本机联调时把 `apiBaseUrl` 指向本机后端）。

## Global Constraints

- 水产公司（`business_type='AQUACULTURE'`，所有现有公司）的界面、接口返回、预警行为不得有任何变化。每个改到共用代码的任务都要带一条“水产不变”的测试。
- 迁移文件用 `sql/baseline/next/040_…` 起的编号（028–039 留给别的会话），每个配 `rollback/NNN_*_down.sql`，写法照 `027_member_profile_edit.sql`：中文头注释、可重复执行、`BEGIN; SET LOCAL lock_timeout='5s'`。不改历史投影契约里登记的函数（清单见 `sql/postgresql/farm/150、159、160`）；每个迁移头部写明“不涉及历史投影函数指纹契约”，并在迁移前后各查一次 `farm._history_contract_ok()` 保持为 t。
- 新增农事路由必须同步：`deploy/farm/nginx-farm-route-map.conf.example`、`docs/DEPLOYMENT.md` 加一节、`tests/admin/test_farm_deployment_assets.py:43` 里写死的路由总数（现为 245）。不允许 DELETE 路由。
- 所有 `/koi/...` 接口对非锦鲤公司返回 409，`reason_code="KOI_ONLY"`。
- 评级用词固定四个：优秀 / 正常 / 注意 / 危险（代码里 `GREAT / OK / WARN / DANGER`）。
- 界面文字不出现“夺冠”“概率”。摘要和说明文字不出现具体药名和剂量。
- 小程序样式只用 `app.wxss` 里现有的 CSS 变量（主色是 `--accent`），不写死颜色；需要的新颜色加成变量并同步 `styles/tokens.js`。
- 时间一律按 `Asia/Shanghai`（沿用 `alert_engine.DEFAULT_TIMEZONE`）。
- 测试只测主要功能。后端单测：`uv run pytest <文件> -q`；带 `_postgres` 的测试先 `scripts/dev/live_test_db.sh up`（注意端口 55801 可能被别的会话占用，冲突时按脚本里的变量换端口）。小程序：在 `miniprogram/` 下 `node --test ../tests/<文件>` 和 `npm run check`。
- 每个任务一个提交，信息格式 `feat(koi): …` / `feat(miniapp/koi): …`。不推送、不部署。

## Review Focus

设计稿没逐条写、但真实使用中最容易出问题的五种情况。每条的测试已放进对应任务。

1. **探头掉线或读数停更**：该指标显示“数据已停更”、不给评级，也不拿去算非离子氨。（任务 6）
2. **探头给出负数或离谱的数**（参考视频里就有 −0.104）：显示“读数异常”、不给评级、不画进当天最高最低。（任务 3、6）
3. **同一鱼池同一指标有两路探头**：取最近更新的那一路，不报错、不重复显示。（任务 6）
4. **公司类型对不上**：水产公司的人调锦鲤接口被拒；锦鲤公司被平台改回水产后，小程序下次进入回到水产界面，不白屏。（任务 6、9）
5. **手工填错**：多打一位、填未来时间、网络抖动重复提交，都要拦住或幂等；填错的可以作废。（任务 5）

---

## 第一部分 后端与 admin-web

### Task 1: 公司类型

**Files:**
- Create: `sql/baseline/next/040_org_business_type.sql`、`sql/baseline/next/rollback/040_org_business_type_down.sql`
- Modify: `src/huahai_iot_admin/company_opening.py:67`（`OpenCompanyRequest`）、`src/huahai_iot_admin/postgres_repository.py:751,1213`、`src/huahai_iot_admin/models.py:245`（`OrganizationRecord`）、`src/huahai_iot_admin/phase2.py:59,201`（`OrganizationPatch`、`_organization_json`）、`src/huahai_iot_admin/api.py:258`、`src/huahai_iot_farm/api.py:519-540`（`my_companies` 的三处 SELECT）、`src/huahai_iot_farm/service.py:259-301`（`bootstrap`）
- Test: `tests/farm/test_koi_business_type_040_postgres.py`

**Interfaces:**
- Produces:
  - 列 `iot.organizations.business_type text NOT NULL DEFAULT 'AQUACULTURE' CHECK (business_type IN ('AQUACULTURE','KOI'))`
  - `admin_rpc.open_company(p_name, p_display_name, p_phone, p_phone_hash, p_password_hash, p_command_id uuid, p_business_type text DEFAULT 'AQUACULTURE')`，返回的 jsonb 多一个 `business_type`；幂等摘要 `payload_hash` 把 `business_type` 算进去
  - `admin_rpc.update_organization` 的 changes 多认一个键 `business_type`
  - `admin_rpc.query_company_management` 和 `admin_rpc.organization_json` 的每行多一个 `business_type`
  - `POST /api/iot/admin/v1/organizations/open` 请求体可选 `business_type`；`PATCH /organizations/{id}` 可改 `business_type`
  - `GET /api/iot/farm/v1/me/companies` 每行多 `business_type`；`GET …/bootstrap` 的 `organization` 多 `business_type`
  - SQL 函数 `farm.company_business_type() RETURNS text`（STABLE，返回当前公司的类型，供后面的任务用）

- [ ] **Step 1: 写失败测试**（照 `tests/farm/test_farm_postgres.py` 的 `database` / `clients` 夹具）

```python
def test_existing_company_defaults_to_aquaculture(database, clients):
    rows = clients.farmer.get(f"{PREFIX}/me/companies").json()["data"]
    assert {r["business_type"] for r in rows} == {"AQUACULTURE"}
    boot = clients.farmer.get(f"{ORG_PATH}/bootstrap").json()["data"]
    assert boot["organization"]["business_type"] == "AQUACULTURE"

def test_open_koi_company(database, admin_client):
    body = {"name": "测试锦鲤场", "display_name": "张三", "phone": "13800000001",
            "password": "Koi-test-1234", "business_type": "KOI", "command_id": str(uuid4())}
    created = admin_client.post(f"{ADMIN_PREFIX}/organizations/open", json=body).json()
    assert created["business_type"] == "KOI"
    again = admin_client.post(f"{ADMIN_PREFIX}/organizations/open", json=body).json()
    assert again["organization_id"] == created["organization_id"]   # 幂等

def test_reject_unknown_business_type(database, admin_client):
    r = admin_client.post(f"{ADMIN_PREFIX}/organizations/open", json={**valid_body(), "business_type": "PIG"})
    assert r.status_code == 422

def test_platform_admin_can_change_type(database, admin_client, org_id):
    r = admin_client.patch(f"{ADMIN_PREFIX}/organizations/{org_id}", json={"business_type": "KOI", **version_fields(org_id)})
    assert r.json()["business_type"] == "KOI"
```

- [ ] **Step 2: 跑测试确认失败**：`uv run pytest tests/farm/test_koi_business_type_040_postgres.py -q`，预期因字段不存在失败。
- [ ] **Step 3: 写迁移 040 和回退**。要点：加列；`open_company` 换签名（回退文件里 DROP 新签名、恢复旧签名）；补 `GRANT INSERT(business_type)`（011 头部是列级授权）；`update_organization` 加一支 CASE；两个列表函数加字段；新建 `farm.company_business_type()` 并授权给 `huahai_farm_runtime`。
- [ ] **Step 4: 改 Python**：请求模型加 `business_type: Literal["AQUACULTURE","KOI"] = "AQUACULTURE"`；记录模型和两个 `_organization_json` 带出该字段；`my_companies` 三处 SELECT 加 `o.business_type`；`bootstrap` 的 `organization` 带出。
- [ ] **Step 5: 跑测试确认通过**，再跑 `uv run pytest tests/admin -q -k "organization or company_opening"` 确认原有测试不坏。
- [ ] **Step 6: 提交** `feat(koi): 公司加类型（水产养殖/锦鲤），开通公司、公司列表、小程序公司信息带出类型`

### Task 2: admin-web 开通公司选类型

**Files:**
- Modify: `admin-web/src/organizations/OpenCompanyDrawer.tsx`、`admin-web/src/organizations/companyOpening.api.ts`、`admin-web/src/organizations/OrganizationPage.tsx`
- Create: `admin-web/src/organizations/CompanyTypeChange.tsx`（照 `CompanyRename.tsx` 的写法）

**Interfaces:**
- Consumes: Task 1 的 `business_type` 请求字段和返回字段。

- [ ] **Step 1**: 开通表单加一组单选“公司类型”：水产养殖（默认）/ 锦鲤，提交时带 `business_type`。
- [ ] **Step 2**: 公司列表加一列“类型”，显示“水产养殖”或“锦鲤”。
- [ ] **Step 3**: 公司行操作里加“改类型”，弹窗确认文案：“改为锦鲤后，这家公司的人下次进入小程序会看到锦鲤专用界面；原有的塘和预警设置不变。”调用 `PATCH /organizations/{id}`。
- [ ] **Step 4**: 运行 `admin-web/package.json` 里现有的测试和构建脚本，全部通过；本机起后台，手动开一家锦鲤公司，列表里类型显示正确。
- [ ] **Step 5: 提交** `feat(admin-web/koi): 开通公司可选类型，公司列表显示并可改类型`

### Task 3: 指标目录、四档评级、算出来的指标（纯函数）

**Files:**
- Create: `src/huahai_iot_farm/koi_indicators.py`、`src/huahai_iot_farm/koi_derived.py`、`src/huahai_iot_farm/koi_texts.py`
- Test: `tests/farm/test_koi_indicators.py`、`tests/farm/test_koi_derived.py`

**Interfaces:**
- Produces（`koi_indicators.py`）：
  - `RANGES_VERSION = "2026-11-25.1"`
  - `Indicator`（冻结 dataclass）：`key, name, unit, group, kind, metric_code, manual_allowed, bands, sane_min, sane_max`。`kind ∈ {"PROBE","DERIVED","MANUAL"}`，`group ∈ {"core","important","stability","manual"}`，`bands` 是按 `GREAT, OK, WARN` 顺序排的 `(level, low, high)` 闭区间列表（`None` 表示不封口）。
  - `INDICATORS: dict[str, Indicator]`，顺序即显示顺序；`GROUP_TITLES = {"core":"核心指标","important":"重要指标","stability":"稳定性","manual":"手工测试"}`
  - `rate(key: str, value: float) -> str | None`：超出 `[sane_min, sane_max]` 返回 `None`；依次看 GREAT、OK、WARN 的区间，落进哪个返回哪个（所以边界值归更好的一档）；都不落且该指标有危险档返回 `"DANGER"`，没有危险档返回 `"WARN"`；`bands` 为空返回 `None`。
  - `danger_line(key) -> tuple[float|None, float|None]`：危险档的下界和上界（给默认预警线和曲线用）
- Produces（`koi_derived.py`）：
  - `unionized_ammonia(tan_mg_l: float, ph: float, temp_c: float) -> float`
  - `swing(values: list[float]) -> float | None`（少于 2 个点返回 None）
- Produces（`koi_texts.py`）：`TEXTS: dict[str, dict]`，每个指标 `{"intro","effect","action"}` 三段中文。

18 个指标（key / 名称 / 单位 / 组 / 类型 / 指标编号 / 可手工）和区间，数值照设计稿 5.2：

| key | 名称 | 单位 | 组 | 类型 | 编号 | 手工 | GREAT | OK | WARN | 危险 | 合理范围 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| temp | 水温 | ℃ | core | PROBE | 41201 | 否 | 18–25 | 12–28 | 4–30 | 有 | −5–45 |
| do | 溶解氧 | mg/L | core | PROBE | 41206 | 否 | ≥8 | ≥6 | ≥5 | 有 | 0–30 |
| ph | pH | 空 | core | PROBE | 41202 | 否 | 7.0–8.0 | 6.8–8.5 | 6.5–9.0 | 有 | 0–14 |
| tan | 氨氮 | mg/L | core | PROBE | 41207 | 是 | ≤0.02 | ≤0.1 | ≤0.25 | 有 | 0–100 |
| nitrite | 亚硝酸盐 | mg/L | core | PROBE | 41208 | 是 | ≤0.05 | ≤0.1 | ≤0.25 | 有 | 0–100 |
| nitrate | 硝酸盐 | mg/L | important | PROBE | 41212 | 是 | ≤20 | ≤40 | ≤80 | 有 | 0–1000 |
| orp | ORP | mV | important | PROBE | 41213 | 否 | 300–400 | 250–450 | 200–500 | 有 | −1000–1500 |
| salinity | 盐度 | ppm | important | PROBE | 41210 | 否 | ≤1000 | 无 | ≤5000 | 有 | 0–65535 |
| turbidity | 浊度 | NTU | important | PROBE | 41203 | 否 | ≤5 | ≤10 | ≤20 | 有 | 0–4000 |
| cyano | 蓝绿藻 | cells/mL | important | PROBE | 41209 | 否 | ≤2000 | ≤10000 | ≤20000 | 有 | 0–300000 |
| ec | 电导率 | μS/cm | important | PROBE | 41204 | 否 | 不评级 | | | 无 | 0–100000 |
| tds | TDS | ppm | important | PROBE | 41211 | 否 | 不评级 | | | 无 | 0–65535 |
| nh3 | 非离子氨 | mg/L | stability | DERIVED | — | 否 | ≤0.01 | ≤0.02 | ≤0.05 | 有 | 0–100 |
| temp_swing | 水温日变化 | ℃ | stability | DERIVED | — | 否 | ≤2 | ≤3 | ≤5 | 有 | 0–50 |
| ph_swing | pH 日波动 | 空 | stability | DERIVED | — | 否 | ≤0.3 | ≤0.5 | ≤1.0 | 有 | 0–14 |
| kh | KH 碱度 | mg/L | manual | MANUAL | — | 是 | 100–200 | 75–250 | ≥50 | 有 | 0–2000 |
| gh | GH 硬度 | mg/L | manual | MANUAL | — | 是 | 100–250 | 60–300 | 无（其余都算注意） | 无 | 0–2000 |
| chlorine | 余氯 | mg/L | manual | MANUAL | — | 是 | 0–0 | 无 | 无 | 有 | 0–20 |

表里 OK、WARN 写的是“放宽后的整段”，因为按顺序判断，先落进 GREAT 的不会再看 OK。

- [ ] **Step 1: 写失败测试**

```python
import pytest
from huahai_iot_farm import koi_indicators as k
from huahai_iot_farm.koi_derived import unionized_ammonia, swing

@pytest.mark.parametrize("key,value,level", [
    ("temp", 24.1, "GREAT"), ("temp", 25, "GREAT"), ("temp", 25.1, "OK"), ("temp", 28, "OK"),
    ("temp", 30, "WARN"), ("temp", 30.1, "DANGER"), ("temp", 4, "WARN"), ("temp", 3.9, "DANGER"),
    ("do", 8, "GREAT"), ("do", 6, "OK"), ("do", 5, "WARN"), ("do", 4.99, "DANGER"),
    ("ph", 7.0, "GREAT"), ("ph", 6.8, "OK"), ("ph", 8.6, "WARN"), ("ph", 9.01, "DANGER"), ("ph", 6.49, "DANGER"),
    ("tan", 0.02, "GREAT"), ("tan", 0.25, "WARN"), ("tan", 0.26, "DANGER"),
    ("nitrite", 0.03, "GREAT"), ("nitrite", 0.3, "DANGER"),
    ("nitrate", 18, "GREAT"), ("nitrate", 81, "DANGER"),
    ("orp", 342, "GREAT"), ("orp", 199, "DANGER"), ("orp", 501, "DANGER"), ("orp", 460, "WARN"),
    ("salinity", 620, "GREAT"), ("salinity", 3000, "WARN"), ("salinity", 5001, "DANGER"),
    ("nh3", 0.001, "GREAT"), ("nh3", 0.06, "DANGER"),
    ("ph_swing", 0.7, "WARN"), ("temp_swing", 1.8, "GREAT"),
    ("kh", 120, "GREAT"), ("kh", 49, "DANGER"), ("kh", 260, "WARN"),
    ("gh", 40, "WARN"), ("gh", 500, "WARN"),
    ("chlorine", 0, "GREAT"), ("chlorine", 0.01, "DANGER"),
])
def test_rate(key, value, level):
    assert k.rate(key, value) == level

def test_unrated_and_abnormal():
    assert k.rate("ec", 410) is None and k.rate("tds", 205) is None
    assert k.rate("tan", -0.104) is None          # 负数：读数异常，不评级
    assert k.rate("ph", 15) is None

def test_catalog_shape():
    assert list(k.INDICATORS)[:5] == ["temp", "do", "ph", "tan", "nitrite"]
    assert len(k.INDICATORS) == 18
    assert {i.key for i in k.INDICATORS.values() if i.manual_allowed} == {"tan", "nitrite", "nitrate", "kh", "gh", "chlorine"}
    assert k.danger_line("do") == (5, None) and k.danger_line("orp") == (200, 500)

def test_unionized_ammonia():
    assert unionized_ammonia(1.0, 7.0, 25.0) == pytest.approx(0.00566, rel=0.02)
    assert unionized_ammonia(1.0, 8.5, 25.0) == pytest.approx(0.1525, rel=0.02)
    assert unionized_ammonia(0.0, 8.0, 25.0) == 0.0

def test_swing():
    assert swing([7.2, 7.9, 7.4]) == pytest.approx(0.7)
    assert swing([7.2]) is None

def test_texts_complete():
    from huahai_iot_farm.koi_texts import TEXTS, FORBIDDEN_TERMS
    for key in k.INDICATORS:
        for part in ("intro", "effect", "action"):
            text = TEXTS[key][part]
            assert 10 <= len(text) <= 200
            assert not any(term in text for term in FORBIDDEN_TERMS)
```

- [ ] **Step 2: 跑测试确认失败**：`uv run pytest tests/farm/test_koi_indicators.py tests/farm/test_koi_derived.py -q`
- [ ] **Step 3: 实现 `koi_indicators.py`**，按上表填数据。
- [ ] **Step 4: 实现 `koi_derived.py`**。非离子氨公式（Emerson 1975）：

```python
def unionized_ammonia(tan_mg_l, ph, temp_c):
    pka = 0.09018 + 2729.92 / (temp_c + 273.15)
    return tan_mg_l / (10 ** (pka - ph) + 1)
```

- [ ] **Step 5: 写 `koi_texts.py`**。`FORBIDDEN_TERMS = ("高锰酸钾","敌百虫","硫酸铜","福尔马林","甲醛","聚维酮碘","土霉素","恩诺沙星","抗生素","夺冠","概率")`。每个指标三段：是什么、对锦鲤的影响、超标或偏低怎么办（只写管理措施：换水、增氧、遮光、清洗滤材、停喂、补碱、除氯）。溶解氧三段照样稿（https://claude.ai/artifact/8CkeRdNs6s4SnHrzNqoBWX#artboard-Detail）原文；其余按同样的口气和长度写，写完交用户过目。
- [ ] **Step 6: 跑测试确认通过。**
- [ ] **Step 7: 提交** `feat(koi): 锦鲤水质指标目录、四档评级、非离子氨与日波动计算、指标说明文字`

### Task 4: 登记硝酸盐和 ORP 两个指标

**Files:**
- Modify: `src/huahai_iot/metrics.py:207-271,660`、`sql/postgresql/001_schema.sql:117,175`、`src/huahai_iot_admin/metadata_repository.py:76`
- Create: `scripts/register_koi_metric_catalog.py`（照 `scripts/register_weather_metric_catalog.py`）
- Test: `tests/test_metrics.py`（加两条）

**Interfaces:**
- Produces: 指标 `41212 硝酸盐 mg/L`、`41213 氧化还原电位（ORP） mV`，两个都 `display="15m", recommended="15m", display_seconds=900, recommended_seconds=900`，默认状态 `CONSISTENT`；`PHYSICAL_SANITY_RANGES[41212] = (0.0, 100_000.0)`、`[41213] = (-2000.0, 2000.0)`。

不加探头模板：装哪款探头还没定（设计稿第 12 节），定了再补 `water_sensor_templates.json`。

- [ ] **Step 1: 写失败测试**

```python
def test_koi_metrics_registered():
    from huahai_iot.metrics import METRIC_REGISTRY, PHYSICAL_SANITY_RANGES
    assert METRIC_REGISTRY[41212].name == "硝酸盐" and METRIC_REGISTRY[41212].unit == "mg/L"
    assert METRIC_REGISTRY[41213].unit == "mV"
    assert PHYSICAL_SANITY_RANGES[41213] == (-2000.0, 2000.0)
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 改 `metrics.py`、种子 SQL、内存仓库。** `metrics.py` 文件头要求新编码走协议变更流程：在提交说明里写明这两个编码是新增、不改任何已有编码。
- [ ] **Step 4: 写登记脚本**，走现有审批接口（`/metric-change-requests` → review → apply），白名单只含 41212、41213。
- [ ] **Step 5: 跑 `uv run pytest tests/test_metrics.py tests/test_water_sensor_templates.py -q`，全部通过。**
- [ ] **Step 6: 提交** `feat(koi): 登记硝酸盐（41212）和 ORP（41213）两个水质指标`

### Task 5: 手工填数

**Files:**
- Create: `sql/baseline/next/041_koi_manual_readings.sql`、`sql/baseline/next/rollback/041_koi_manual_readings_down.sql`、`src/huahai_iot_farm/koi_manual.py`
- Modify: `src/huahai_iot_farm/api.py`（注册路由）、`src/huahai_iot_farm/models.py`、`src/huahai_iot_farm/permissions.py:3,266`、`src/huahai_iot_farm/permission_items.py`（`_ROWS`、`ROLE_DEFAULT_ITEMS`）、nginx 路由示例、`docs/DEPLOYMENT.md`、`tests/admin/test_farm_deployment_assets.py`（路由数 +3）
- Test: `tests/farm/test_koi_manual_postgres.py`

**Interfaces:**
- Consumes: `koi_indicators.INDICATORS`、`rate`；`farm.company_business_type()`。
- Produces:
  - 表 `farm.koi_manual_readings(reading_id uuid PK, organization_id, unit_id, indicator text, value numeric, measured_at timestamptz, recorded_by uuid, recorded_at timestamptz, voided_at timestamptz NULL, voided_by uuid NULL)`，开行级安全、按公司隔离（照 `farm.alert_items` 的策略）
  - 权限码 `koi.water.submit`（中文名“填手工水质”）。默认给：公司超级管理员、场长、技术员、养殖员（FARMER）。迁移里同步 `farm.permission_items` / `farm.role_default_items`（照 013 的写法，`tests/farm/test_role_system_013_postgres.py:211` 要求代码和库一致）
  - `koi_manual.require_koi(tx) -> None`：当前公司不是锦鲤时抛 409 `KOI_ONLY`（后面的任务共用）
  - `POST {ORG_PATH}/units/{unit_id}/koi/manual-readings`，体 `{command_id, indicator, value, measured_at}` → 201 `{reading_id, indicator, value, level, warning}`；`warning` 仅余氯大于 0 时为 `"检出余氯，对锦鲤有毒：请立即停止进水并除氯。"`，否则 `null`
  - `GET {ORG_PATH}/units/{unit_id}/koi/manual-readings?indicator=&limit=` → `{items:[{reading_id, indicator, value, level, measured_at, recorded_by_name, voided}]}`
  - `POST {ORG_PATH}/koi/manual-readings/{reading_id}/voids`，体 `{command_id}` → `{reading_id, voided:true}`；只有录入人或持 `iot.alerts.configure` 的人能作废
  - `koi_manual.latest(tx, unit_id) -> dict[str, dict]`：每个指标最近一条未作废的 `{value, measured_at}`
  - `koi_manual.points(tx, unit_id, indicator, time_from, time_to) -> list[dict]`

- [ ] **Step 1: 写失败测试**

```python
def test_submit_and_read(koi_clients, koi_unit):
    r = post(koi_clients.farmer, f"{ORG}/units/{koi_unit}/koi/manual-readings",
             {"indicator": "kh", "value": 120, "measured_at": now_iso()})
    assert r.status_code == 201 and r.json()["data"]["level"] == "GREAT"
    items = koi_clients.farmer.get(f"{ORG}/units/{koi_unit}/koi/manual-readings?indicator=kh").json()["data"]["items"]
    assert items[0]["value"] == 120 and items[0]["voided"] is False

def test_chlorine_warning(koi_clients, koi_unit):
    data = post(koi_clients.farmer, f"{ORG}/units/{koi_unit}/koi/manual-readings",
                {"indicator": "chlorine", "value": 0.1, "measured_at": now_iso()}).json()["data"]
    assert data["level"] == "DANGER" and "余氯" in data["warning"]

@pytest.mark.parametrize("body", [
    {"indicator": "kh", "value": 12000},                    # 超出合理范围
    {"indicator": "kh", "value": -1},
    {"indicator": "do", "value": 6},                        # 不允许手工的指标
    {"indicator": "kh", "value": 120, "measured_at": "2099-01-01T00:00:00+08:00"},   # 未来时间
])
def test_reject_bad_input(koi_clients, koi_unit, body):
    r = post(koi_clients.farmer, f"{ORG}/units/{koi_unit}/koi/manual-readings", {"measured_at": now_iso(), **body})
    assert r.status_code == 422

def test_same_command_is_idempotent(koi_clients, koi_unit):
    cid = str(uuid4()); body = {"command_id": cid, "indicator": "gh", "value": 150, "measured_at": now_iso()}
    a = koi_clients.farmer.post(url(koi_unit), json=body).json()["data"]["reading_id"]
    b = koi_clients.farmer.post(url(koi_unit), json=body).json()["data"]["reading_id"]
    assert a == b

def test_void(koi_clients, koi_unit): ...          # 作废后 latest() 不再返回它，列表里 voided=True
def test_aquaculture_company_refused(clients, unit):
    r = post(clients.farmer, f"{ORG_PATH}/units/{unit()}/koi/manual-readings", {"indicator": "kh", "value": 120, "measured_at": now_iso()})
    assert r.status_code == 409 and r.json()["reason_code"] == "KOI_ONLY"
def test_viewer_cannot_submit(koi_clients, koi_unit): ...   # 只看职责 403
```

测试文件里建 `koi_clients` / `koi_unit` 夹具：把测试公司 `business_type` 改成 KOI 并建一个塘，放进 `tests/farm/koi_fixtures.py` 供后面的任务复用。`measured_at` 早于 30 天前也按 422 拒绝。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 写迁移 041（表、策略、权限码同步）和回退。**
- [ ] **Step 4: 实现 `koi_manual.py` 和三条路由**（照 `alert_settings.save_unit_items` 的写法，用 `tx.command(route_key, body, apply)` 做幂等，`tx.resource("unit", unit_id)` 限定范围）。
- [ ] **Step 5: 登记 nginx 路由示例、部署文档、路由总数。**
- [ ] **Step 6: 跑本文件测试、`tests/farm/test_role_system_013_postgres.py`、`tests/admin/test_farm_deployment_assets.py`，全部通过。**
- [ ] **Step 7: 提交** `feat(koi): 手工水质填数（提交、列表、作废）和“填手工水质”权限`

### Task 6: 鱼池看板接口

**Files:**
- Create: `src/huahai_iot_farm/koi_board.py`
- Modify: `src/huahai_iot_farm/api.py`、nginx 路由示例、`docs/DEPLOYMENT.md`、路由总数（+2）
- Test: `tests/farm/test_koi_board.py`（纯函数）、`tests/farm/test_koi_board_postgres.py`

**Interfaces:**
- Consumes: Task 3 的目录和计算；Task 5 的 `require_koi`、`latest`；现有 `farm.overview_iot(units, stations, codes)`（`overview.reading_view` 在 `overview.py:352`）取最新读数；现有 `FarmIotReader`（`src/huahai_iot_admin/farm_read.py:82`）取过去 24 小时序列。
- Produces:
  - `koi_board.build_items(probe: dict[int, list[dict]], manual: dict[str, dict], day_series: dict[str, list[float]], now) -> list[dict]`（纯函数，一项一个指标）
    - `probe[metric_code]` 是该指标各路探头的最新读数列表，每条 `{value, observed_at, freshness_seconds, display_seconds, gateway_id, channel_id}`
  - 每项的形状：

    ```json
    {"key":"do","name":"溶解氧","unit":"mg/L","group":"core","kind":"PROBE",
     "state":"OK","state_text":"","level":"OK","value":6.8,"value_text":"6.8",
     "source":"PROBE","observed_at":"2026-11-25T14:00:00+08:00","manual_allowed":false,
     "channel":{"gateway_id":"…","channel_id":"…"}}
    ```
    - `state` 取值和 `state_text`：`OK`（空）、`STALE`（“数据已停更”）、`ABNORMAL`（“读数异常”）、`NOT_CONNECTED`（“未接入”）、`NOT_MEASURED`（“还没测”）、`MISSING_INPUT`（“缺少××数据”，××是缺的原始指标名，用顿号连接）
    - 只有 `state=="OK"` 才有 `level`；其余 `level` 为 `null`、`value` 可为 `null`
    - 停更判断：`freshness_seconds > max(3 * display_seconds, 1800)`
    - 同一指标多路探头：取 `observed_at` 最新的一路
    - 探头没数据但有手工数：`source="MANUAL"`、`state="OK"`、按手工数评级
    - 非离子氨：氨氮、pH、水温三项都是探头来源且 `state=="OK"` 才算
    - 水温日变化、pH 日波动：用过去 24 小时的序列，覆盖不足 12 小时按 `MISSING_INPUT`（文字“数据不足 12 小时”）；序列里超出合理范围的点先剔除
  - `koi_board.build_notices(items: list[dict]) -> list[dict]`（纯函数，规则见下面 `notices`）
  - `GET {ORG_PATH}/koi/pools` → `{ranges_version, items:[{unit_id, name, station_id, warn_count, danger_count}]}`（当前用户有权看的全部鱼池）
  - `GET {ORG_PATH}/units/{unit_id}/koi/board` → `{unit:{unit_id,name}, ranges_version, summary, notices, groups:[{key,title,items:[…]}], can_submit_manual, can_configure_alert}`
    - `summary`：Task 8 之前先固定返回 `null`
    - `notices`：算出来的和手工的指标里处于 WARN / DANGER 的，每条 `{key, level, text}`。文字固定：`ph_swing` →“pH 一天内波动 {v}，偏大。通常是碱度（KH）偏低，建议测一次 KH。”；`temp_swing` →“水温一天内变化 {v}℃，偏大，注意保温或遮阳。”；`nh3` →“非离子氨 {v} mg/L，偏高，建议减少投喂并换水。”；`kh` →“KH {v} mg/L，偏离建议范围，pH 可能不稳。”；`gh` →“GH {v} mg/L，偏离建议范围。”；`chlorine` →“检出余氯，请立即除氯。”。另外水温读数正常且低于 12℃ 时加一条 `{key:"temp", level:"OK"或"WARN", text:"低温期，少喂或停喂。"}`（设计稿 5.3：越冬不算故障）
  - 读权限：与现有 `GET …/units/{unit_id}/iot/series` 相同（`iot.telemetry.read`，在 `permissions.route_permission` 里登记）

- [ ] **Step 1: 写纯函数失败测试**（`tests/farm/test_koi_board.py`）

```python
def reading(value, age=60, display=600, gw="g1", ch="c1"): ...   # 造一条探头读数

def test_all_eighteen_indicators_always_present():
    items = build_items({}, {}, {}, NOW)
    assert [i["key"] for i in items] == list(INDICATORS)
    assert by(items, "do")["state"] == "NOT_CONNECTED"
    assert by(items, "kh")["state"] == "NOT_MEASURED"
    assert by(items, "nh3")["state"] == "MISSING_INPUT" and "氨氮" in by(items, "nh3")["state_text"]

def test_stale_probe_has_no_level_and_blocks_derived():
    probe = {41201: [reading(24)], 41202: [reading(7.4)], 41207: [reading(0.02, age=7200, display=900)]}
    items = build_items(probe, {}, {}, NOW)
    assert by(items, "tan")["state"] == "STALE" and by(items, "tan")["level"] is None
    assert by(items, "nh3")["state"] == "MISSING_INPUT"

def test_abnormal_value():
    items = build_items({41207: [reading(-0.104)]}, {}, {}, NOW)
    assert by(items, "tan")["state"] == "ABNORMAL" and by(items, "tan")["level"] is None

def test_two_probes_takes_latest():
    probe = {41206: [reading(5.5, age=600, ch="old"), reading(6.8, age=60, ch="new")]}
    item = by(build_items(probe, {}, {}, NOW), "do")
    assert item["value"] == 6.8 and item["channel"]["channel_id"] == "new"

def test_manual_fills_in_when_no_probe():
    item = by(build_items({}, {"nitrite": {"value": 0.03, "measured_at": NOW}}, {}, NOW), "nitrite")
    assert item["source"] == "MANUAL" and item["level"] == "GREAT"

def test_probe_wins_over_manual():
    item = by(build_items({41208: [reading(0.2)]}, {"nitrite": {"value": 0.03, "measured_at": NOW}}, {}, NOW), "nitrite")
    assert item["source"] == "PROBE" and item["level"] == "WARN"

def test_low_temperature_notice():
    assert any(n["key"] == "temp" and "少喂" in n["text"] for n in build_notices(build_items({41201: [reading(9)]}, {}, {}, NOW)))
    assert not any(n["key"] == "temp" for n in build_notices(build_items({41201: [reading(20)]}, {}, {}, NOW)))

def test_derived_ok():
    probe = {41201: [reading(25)], 41202: [reading(8.5)], 41207: [reading(1.0)]}
    item = by(build_items(probe, {}, {"ph": [8.1, 8.5, 8.8] * 20}, NOW), "nh3")
    assert item["level"] == "DANGER" and item["value"] == pytest.approx(0.1525, rel=0.02)
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `build_items`，跑通纯函数测试。**
- [ ] **Step 4: 写接口失败测试**（`tests/farm/test_koi_board_postgres.py`）：锦鲤公司 `GET /koi/pools` 返回建好的鱼池；`GET /units/{id}/koi/board` 的 `groups` 四组、共 18 项；填一条 KH=40 后 `notices` 里有 `kh`、`pools` 的 `danger_count==1`；水产公司调用 409 `KOI_ONLY`；别家公司的鱼池 404。
- [ ] **Step 5: 实现两条路由和读数装配，登记 nginx 路由示例、部署文档、路由总数。**
- [ ] **Step 6: 跑本任务两个测试文件和 `tests/admin/test_farm_deployment_assets.py`，全部通过。**
- [ ] **Step 7: 提交** `feat(koi): 鱼池列表与鱼池看板接口（18 项指标评级、停更与异常处理、提示）`

### Task 7: 指标详情接口

**Files:**
- Create: `src/huahai_iot_farm/koi_detail.py`
- Modify: `src/huahai_iot_farm/api.py`、nginx 路由示例、`docs/DEPLOYMENT.md`、路由总数（+1）
- Test: `tests/farm/test_koi_detail.py`、`tests/farm/test_koi_detail_postgres.py`

**Interfaces:**
- Consumes: Task 6 的 `build_items`；Task 5 的 `points`；`FarmIotReader`；`koi_texts.TEXTS`；`danger_line`；现有 `alert_settings._unit_rows(tx, unit_id)`（读本鱼池该指标的预警线）。
- Produces:
  - `koi_detail.day_stats(points: list[tuple[datetime, float]], now, prev_hour: float|None, yesterday: float|None, last_week: float|None) -> dict | None`（纯函数）。`points` 是当天 0 点到现在的点；空则返回 `None`。返回 `{"min":{"v","t"},"max":{"v","t"},"mean","spread","vs_prev_hour","vs_yesterday","vs_last_week"}`，“当前值”取 `points` 最后一个点的值；后三项是“当前值减对比值”，对比值缺失为 `null`。
  - `GET {ORG_PATH}/units/{unit_id}/koi/indicators/{key}?range=1d|3d|7d|30d`（默认 `1d`，其他值 422，未知 `key` 404）→

    ```json
    {"indicator":{"key","name","unit","group","kind"},
     "current":{…同看板的一项…},
     "bands":[{"level":"GREAT","low":8,"high":null}, …],
     "alert_line":{"low":5,"high":null},
     "range":"1d",
     "series":[{"t":"…","v":6.8}],
     "manual_points":[{"t":"…","v":0.03}],
     "day_stats":{…},
     "related":[…同看板的项，取同一鱼池 core 组里除自己外的全部…],
     "texts":{"intro","effect","action"},
     "alert_target":{"gateway_id","channel_id"},
     "can_configure_alert":true}
    ```
    - 序列分段数：`1d→48, 3d→72, 7d→84, 30d→120`
    - `alert_line` 取本鱼池该指标现有的预警线（`warn_low` / `warn_high`）；没设过或不是探头指标为 `null`
    - 算出来的指标：`nh3` 的 `series` 用三路原始序列按段对齐后逐段计算，任一路缺该段就跳过；两个日波动指标 `series` 为每天一个点（当天最高减最低），`range=1d` 时返回空数组
    - 手工指标：`series` 为空，`manual_points` 有值；`day_stats` 为 `null`
    - `alert_target` 仅探头指标且已接入时有值，否则 `null`

- [ ] **Step 1: 写纯函数失败测试**

```python
def test_day_stats():
    pts = [(at("05:10"), 5.8), (at("09:00"), 7.0), (at("15:20"), 8.4), (at("16:00"), 6.8)]
    s = day_stats(pts, at("16:00"), prev_hour=7.0, yesterday=6.5, last_week=None)
    assert s["min"] == {"v": 5.8, "t": iso("05:10")} and s["max"]["v"] == 8.4
    assert s["mean"] == pytest.approx(7.0) and s["spread"] == pytest.approx(2.6)
    assert s["vs_prev_hour"] == pytest.approx(-0.2) and s["vs_yesterday"] == pytest.approx(0.3)
    assert s["vs_last_week"] is None

def test_day_stats_empty():
    assert day_stats([], at("16:00"), None, None, None) is None
```

- [ ] **Step 2: 跑测试确认失败，实现 `day_stats`，跑通。**
- [ ] **Step 3: 写接口失败测试**：`range=7d` 返回的 `series` 不超过 84 个点；`range=2d` 返回 422；`key=nope` 返回 404；`kh` 填两次后 `manual_points` 有 2 个点且 `series==[]`；`do` 的 `bands[0]=={"level":"GREAT","low":8,"high":None}`；水产公司 409。
- [ ] **Step 4: 实现接口并登记路由。**
- [ ] **Step 5: 跑本任务测试和部署资产测试，全部通过。**
- [ ] **Step 6: 提交** `feat(koi): 指标详情接口（曲线、当天分析、关联指标、说明文字）`

### Task 8: 锦鲤默认预警线（自动开启）+ AI 每日摘要

**Files:**
- Create: `sql/baseline/next/042_koi_alert_defaults_and_summary.sql`、对应回退、`src/huahai_iot_farm/koi_alerts.py`、`src/huahai_iot_farm/koi_summary.py`、`deploy/farm/huahai-farm-koi-routine.service.example`
- Modify: `src/huahai_iot_farm/runtime_tasks.py:26`（`TASKS` 加 `"koi-routine": "锦鲤鱼池例行任务（开启默认预警、生成每日摘要）"`）、`src/huahai_iot_farm/runtime.py`（装配摘要用的模型客户端）、`src/huahai_iot_farm/koi_board.py`（`summary` 改为读表）、`docs/DEPLOYMENT.md`
- Test: `tests/farm/test_koi_summary.py`、`tests/farm/test_koi_alert_defaults_042_postgres.py`
- Consumes: 现有 `alert_settings._latest_readings(tx, unit_ids, codes)`（`alert_settings.py:128`）判断某鱼池某指标有没有探头读数。

**Interfaces:**
- Produces（预警）：`farm.alert_seed_defaults(org)` 对锦鲤公司改用下表；水产公司仍用原来的 5 行，一个字不改。只填 `warn_*`（预警级推小程序和服务号），`crit_*` 留空（不发短信；养殖场可在设置页自己加）。

  | 指标 | warn_low | warn_high | 持续分钟 |
  |---|---|---|---|
  | 41201 水温 | 4 | 30 | 15 |
  | 41206 溶解氧 | 5 | — | 5 |
  | 41202 pH | 6.5 | 9.0 | 15 |
  | 41207 氨氮 | — | 0.25 | 30 |
  | 41208 亚硝酸盐 | — | 0.25 | 30 |
  | 41212 硝酸盐 | — | 80 | 30 |
  | 41213 ORP | 200 | 500 | 30 |
  | 41210 盐度 | — | 5000 | 30 |
  | 41203 浊度 | — | 20 | 30 |
  | 41209 蓝绿藻 | — | 20000 | 30 |

  已经有默认值的公司（`ON CONFLICT DO NOTHING`）不受影响，所以水产公司改成锦鲤时原有规则不动。
- Produces（自动开启）：现有系统里公司默认值只是“未开启”的预填，要有人到设置页打开才生效。设计稿要求锦鲤鱼池接上探头就有默认预警，所以加：
  - 表 `farm.koi_alert_seeded(organization_id, unit_id, metric_code, seeded_at, PRIMARY KEY(organization_id, unit_id, metric_code))`，行级安全同上。记“这个鱼池这个指标已经自动开启过一次”。
  - `koi_alerts.seed_unit_items(tx) -> int`：对当前锦鲤公司的每个鱼池，凡是上表 10 个指标里“有探头读数、`farm.alert_items` 里没有这一行、`koi_alert_seeded` 里也没有记录”的，按公司默认值插入一行 `enabled=true` 的 `alert_items`，并记入 `koi_alert_seeded`。返回新开启的条数。非锦鲤公司直接返回 0。
  - 每个（鱼池，指标）只自动开启一次：养殖场之后关掉或删掉，不会被再次打开。
  - 由例行任务每 10 分钟调用一次，所以新接探头后最多 10 分钟默认预警生效。
- Produces（摘要）：
  - 表 `farm.koi_daily_summaries(organization_id, unit_id, summary_date date, source text CHECK IN ('AI','RULE'), text text, facts jsonb, model text NULL, prompt_version text, created_at, PRIMARY KEY(organization_id, unit_id, summary_date))`，行级安全同上
  - `farm.runtime_task_scopes`（最新定义在 `006:58`）加任务名 `koi-routine`，只挑 `business_type='KOI'` 的公司。任务每轮先调 `koi_alerts.seed_unit_items`，再调 `koi_summary.run_once`
  - `koi_summary.PROMPT_VERSION = "KOI_DAILY_SUMMARY_1"`
  - `koi_summary.build_facts(items: list[dict], day: dict[str, dict], alerts: list[dict], coverage_hours: float) -> dict`（纯函数）。`items` 是看板项；`day[key]` 是 `{"min","min_at","max","max_at","mean","warn_minutes","danger_minutes"}`
  - `koi_summary.fallback_text(facts) -> str`
  - `koi_summary.validate_text(text, facts) -> bool`
  - `koi_summary.run_once(tx, provider, now) -> int`：给当前公司每个鱼池补当天的摘要（当地时间 6 点以后才生成，已有则跳过），返回生成条数
  - 开关：`HUAI_FARM_KOI_SUMMARY_LLM_ENABLED=true` 且 `HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED=true` 才调模型；模型连接沿用 `HUAI_SENSOR_VISION_{ENDPOINT,ALLOWED_ORIGIN,MODEL,KEY_FILE}`。任一条件不满足走规则文字。
  - 看板 `summary` 形状：`{"date":"2026-11-25","text":"…","source":"AI","generated_at":"…"}`；当天还没生成返回 `null`

规则：
- `validate_text` 通过的条件：长度 20–300 字；不含 `koi_texts.FORBIDDEN_TERMS` 里的词；数字都有出处。查数字的办法：先把文字里形如 `HH:MM` 的时间取出来，每个都必须是 `facts` 里出现过的时间；再把剩下的数字（正则 `\d+(?:\.\d+)?`）逐个比对，必须等于 `facts` 里某个数值的原样、一位小数或两位小数写法，或等于 `coverage_hours`、某个时间的小时数、需要留意的指标个数。
- `fallback_text`：`coverage_hours < 12` →“数据不足，暂无摘要。”；没有任何 WARN / DANGER →“过去 24 小时各项指标都在正常范围。”；否则“过去 24 小时有 N 项指标需要留意：” 加上各项“名称最低/最高到 X 单位（档位）”，用分号连接。
- 模型调用不直接复用 `quality_report_llm.interpret`（它会丢掉模型写的正文）。照 `BailianReportAnalysis` 的请求写法新写一个 `BailianKoiSummary`，系统提示词要求：3–5 句、只用给出的事实、可以给管理建议（换水、增氧、遮光、清洗滤材、停喂）、不写药名和剂量。超时、空返回、校验不过都改用 `fallback_text`，`source="RULE"`。
- 界面上的“AI 生成，仅供参考”只在 `source=="AI"` 时显示（小程序任务 10 处理）。

- [ ] **Step 1: 写失败测试**

```python
FACTS = {"coverage_hours": 24, "indicators": {"do": {"name": "溶解氧", "unit": "mg/L", "min": 5.8, "min_at": "05:10",
         "max": 8.4, "max_at": "15:20", "mean": 7.1, "level_worst": "WARN"}}, "alerts": []}

def test_validate_accepts_grounded_text():
    assert validate_text("水质整体优。凌晨 05:10 溶解氧降到 5.8 mg/L，建议夜间加开增氧。", FACTS)

def test_validate_rejects_invented_number():
    assert not validate_text("溶解氧最低降到 4.2 mg/L，建议夜间加开增氧，注意观察鱼的状态。", FACTS)

def test_validate_rejects_drug_name():
    assert not validate_text("溶解氧降到 5.8 mg/L，建议全池泼洒高锰酸钾并加开增氧。", FACTS)

def test_fallback_texts():
    assert fallback_text({**FACTS, "coverage_hours": 5}) == "数据不足，暂无摘要。"
    calm = {"coverage_hours": 24, "indicators": {"do": {**FACTS["indicators"]["do"], "level_worst": "GREAT"}}, "alerts": []}
    assert fallback_text(calm) == "过去 24 小时各项指标都在正常范围。"
    assert fallback_text(FACTS).startswith("过去 24 小时有 1 项指标需要留意：溶解氧")

def test_run_once_uses_rule_when_model_fails(koi_tx, koi_unit_with_data):
    class Broken:
        def summarize(self, facts): raise TimeoutError()
    assert run_once(koi_tx, Broken(), at_local("06:30")) == 1
    row = summary_row(koi_tx, koi_unit_with_data)
    assert row["source"] == "RULE" and row["text"]
    assert run_once(koi_tx, Broken(), at_local("07:00")) == 0     # 当天不重复生成

def test_run_once_waits_until_six(koi_tx, koi_unit_with_data):
    assert run_once(koi_tx, None, at_local("05:30")) == 0
```

`tests/farm/test_koi_alert_defaults_042_postgres.py`：
- 锦鲤公司第一次打开预警设置后 `alert_defaults` 有上表 10 行且 `crit_*` 全空；水产公司仍是原来的 5 行、数值逐个等于 005 里的值。
- 锦鲤鱼池有水温和溶解氧读数、没有别的：`seed_unit_items` 返回 2，`alert_items` 里这两行 `enabled=true`、溶解氧 `warn_low==5`；再调一次返回 0。
- 把溶解氧那一行关掉（或整塘保存时去掉）后再调 `seed_unit_items`：返回 0，不会重新打开。
- 水产公司调用返回 0，`alert_items` 不变。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 写迁移 042 和回退**（`alert_seed_defaults` 加锦鲤分支、`koi_alert_seeded` 表、摘要表、`runtime_task_scopes` 加任务）。迁移前后各查一次 `farm._history_contract_ok()`。
- [ ] **Step 4: 实现 `koi_alerts.py`、`koi_summary.py`，接进 `runtime_tasks` 和 `runtime.py`，看板读摘要表。**
- [ ] **Step 5: 写 systemd 示例**（照 `deploy/farm/huahai-farm-weather.service.example`）：`python -m huahai_iot_farm.runtime_tasks --task koi-routine --interval-seconds 600 --all-companies --execute`；在 `docs/DEPLOYMENT.md` 加一节，写明三个开关和“不开模型也能用，出规则文字”。
- [ ] **Step 6: 跑本任务两个测试文件、`tests/farm/test_alert_settings_postgres.py`、`tests/farm/test_koi_board_postgres.py`，全部通过。**
- [ ] **Step 7: 提交** `feat(koi): 锦鲤鱼池默认预警线自动开启与每日摘要（模型不可用时出规则文字）`

---

## 第二部分 小程序

目录都相对 `huahai-iot-miniapp-koi-20261126/miniprogram/`。

### Task 9: 公司类型与底部菜单

**Files:**
- Modify: `services/farm.js:52-56`、`services/permissions.js:4-7`、`custom-tab-bar/index.js:35`、`custom-tab-bar/index.wxml`、`custom-tab-bar/index.wxss`
- Test: `../tests/koi-tabs.test.cjs`

**Interfaces:**
- Consumes: 后端 `bootstrap.organization.business_type`。
- Produces:
  - `farm.businessType() -> 'AQUACULTURE' | 'KOI'`：读 `session.load('bootstrap',{}).organization.business_type`，缺失或不认识的值一律当 `'AQUACULTURE'`
  - `farm.isKoi() -> boolean`
  - `farm.words() -> {unit: '鱼池' | '塘'}`
  - `permissions.visibleTabs(permissions, hasCompany, capabilities, screenViewer, businessType)`：第五个参数缺省等于 `'AQUACULTURE'`，此时返回值与改动前完全相同。`'KOI'` 时返回 `[{id:0, pagePath:'pages/home/index', text:'鱼池', icon:'koi-pool'}, {id:3, pagePath:'pages/user/index', text:'我的', icon:'3'}]`（“我的鱼”在第 2 步的计划里加，占 id 2）
  - 菜单图标 class 改为 `nav-{{item.icon || item.id}}`，新增 `.nav-koi-pool`（纯 CSS 画的水波）

- [ ] **Step 1: 写失败测试**

```js
test('水产公司的菜单不变', () => {
  const before = visibleTabs(ALL, true, CAPS, false)
  assert.deepEqual(visibleTabs(ALL, true, CAPS, false, 'AQUACULTURE'), before)
  assert.deepEqual(before.map(t => t.text), ['工作台', '我的塘', '照片', '我的'])
})
test('锦鲤公司只有鱼池和我的', () => {
  assert.deepEqual(visibleTabs(ALL, true, CAPS, false, 'KOI').map(t => [t.id, t.text]), [[0, '鱼池'], [3, '我的']])
})
test('类型缺失或不认识按水产处理', () => {
  assert.equal(businessTypeOf({}), 'AQUACULTURE')
  assert.equal(businessTypeOf({ organization: { business_type: 'PIG' } }), 'AQUACULTURE')
  assert.equal(businessTypeOf({ organization: { business_type: 'KOI' } }), 'KOI')
})
```

`businessTypeOf(bootstrap)` 是 `farm.businessType` 里拆出来的纯函数，放 `services/permissions.js` 导出。

- [ ] **Step 2: 跑 `node --test ../tests/koi-tabs.test.cjs` 确认失败。**
- [ ] **Step 3: 实现**。`custom-tab-bar/index.js` 的 `refreshNavigation()` 和 `farm.route()` 里的白名单校验都把 `businessType` 传进 `visibleTabs`。
- [ ] **Step 4: 跑本测试和现有的 `node --test ../tests/tabs*.test.cjs`，再 `npm run check`，全部通过。**
- [ ] **Step 5: 提交** `feat(miniapp/koi): 按公司类型切换底部菜单`

### Task 10: 鱼池首页

**Files:**
- Create: `services/koi.js`、`components/koi-home/index.{js,json,wxml,wxss}`
- Modify: `pages/home/index.js:24,60-102`、`pages/home/index.wxml`、`pages/home/index.json`、`app.wxss`（加 `--info`、`--info-weak` 和 `.pill-info`）、`styles/tokens.js`
- Test: `../tests/koi-service.test.cjs`、`../tests/koi-home.test.cjs`

**Interfaces:**
- Consumes: `GET /koi/pools`、`GET /units/{id}/koi/board`（Task 6、8）；`farm.isKoi()`。
- Produces（`services/koi.js`）：
  - `api.pools(f)`、`api.board(f, unitId)`、`api.indicator(f, unitId, key, range)`、`api.submitManual(f, unitId, body)`、`api.manualList(f, unitId, indicator)`、`api.voidManual(f, readingId)`
  - `levelView(level) -> {text, tone}`：`GREAT→{优秀, ok}`、`OK→{正常, info}`、`WARN→{注意, warn}`、`DANGER→{危险, crit}`、`null→{'', muted}`
  - `tileView(item) -> {key, name, valueText, unit, pillText, tone, hint}`：`state==='OK'` 时 `pillText` 是档位文字；不评级的指标（`level===null` 且 `state==='OK'`）`pillText='不评级'`；其他状态 `valueText='—'`、`pillText=item.state_text`；`source==='MANUAL'` 时 `hint='手工'`
  - `boardView(board) -> {groups:[{key,title,tiles}], summary, notices}`
  - `rememberPool(orgId, unitId)` / `recallPool(orgId, pools)`：记住上次看的鱼池（storage key `koi:pool:<orgId>`）；内部用纯函数 `recallPoolFrom(savedUnitId, pools) -> unitId | null`，记的鱼池不在列表里时取第一个，列表为空返回 `null`
- `components/koi-home`：属性 `alertCount`（首页从现有的 `f.alerts` 订阅里取未处理预警数传进来）；方法 `reload()`。结构从上到下：预警入口（`alertCount>0` 时显示“预警 N 条”，点击 `f.route('/pages/alerts/index')`）、鱼池切换（一个鱼池时不显示切换）、今日摘要卡（`summary` 为空显示“今天的摘要还没生成”）、提示条（`notices`）、四组指标格子（一行三个）。点格子：`f.route('/koi/metric/index' + f.query({unit_id, key}))`；手工组的格子且用户有填数权限时跳 `/koi/manual/index`。没有鱼池时用 `hh-empty` 显示“还没有鱼池，请管理员到‘我的 → 鱼池管理’里添加”。
- `pages/home`：`reload()` 拿到 bootstrap 后先判断 `f.isKoi()`，是则 `setData({isKoi:true})`、调用组件的 `reload()` 并返回，跳过概览、定位、天气；`onShow` 里的预警订阅保留。wxml 在 topbar 之后用 `wx:if="{{isKoi}}"` 放 `<koi-home id="koi"/>`，原有内容包进 `wx:else`。下拉刷新同样走组件的 `reload()`。

- [ ] **Step 1: 写失败测试**

```js
test('tileView 各种状态', () => {
  assert.deepEqual(pick(tileView({ key:'do', name:'溶解氧', unit:'mg/L', state:'OK', level:'OK', value_text:'6.8', source:'PROBE' })),
    { valueText:'6.8', pillText:'正常', tone:'info', hint:'' })
  assert.deepEqual(pick(tileView({ key:'cyano', name:'蓝绿藻', unit:'cells/mL', state:'NOT_CONNECTED', state_text:'未接入', level:null })),
    { valueText:'—', pillText:'未接入', tone:'muted', hint:'' })
  assert.equal(tileView({ key:'ec', state:'OK', level:null, value_text:'410' }).pillText, '不评级')
  assert.equal(tileView({ key:'nitrite', state:'OK', level:'GREAT', value_text:'0.03', source:'MANUAL' }).hint, '手工')
})
test('recallPool 记的鱼池没了就取第一个', () => {
  assert.equal(recallPoolFrom('gone', [{ unit_id:'a' }, { unit_id:'b' }]), 'a')
  assert.equal(recallPoolFrom('b', [{ unit_id:'a' }, { unit_id:'b' }]), 'b')
  assert.equal(recallPoolFrom('x', []), null)
})
```

`koi-home.test.cjs`（用 `tests/page-harness.js`）：水产 bootstrap 下首页 `data.isKoi` 为假且仍请求 `/overview`；锦鲤 bootstrap 下 `data.isKoi` 为真、请求了 `/koi/pools` 和 `/koi/board`、没有请求 `/overview`。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `services/koi.js`，跑通服务测试。**
- [ ] **Step 4: 实现组件和首页分支。** 版面照样稿 https://claude.ai/artifact/8CkeRdNs6s4SnHrzNqoBWX#artboard-Main ，颜色换成现有变量。摘要卡的“AI 生成，仅供参考”只在 `summary.source==='AI'` 时显示。
- [ ] **Step 5: 跑两个测试、现有首页测试、`npm run check`，全部通过。在开发者工具里分别用水产公司和锦鲤公司各看一遍首页。**
- [ ] **Step 6: 提交** `feat(miniapp/koi): 锦鲤鱼池首页（切换鱼池、今日摘要、四组指标）`

### Task 11: 曲线组件和指标详情页

**Files:**
- Create: `components/koi-chart/index.{js,json,wxml,wxss}`、`components/koi-chart/layout.js`、分包 `koi/metric/index.{js,json,wxml,wxss}`
- Modify: `app.json`（`subPackages` 加 `{"root":"koi","pages":["metric/index","manual/index"]}`）
- Test: `../tests/koi-chart-layout.test.cjs`、`../tests/koi-metric-page.test.cjs`

**Interfaces:**
- Consumes: `api.indicator`（Task 10）；`GET …/koi/indicators/{key}`（Task 7）；现有 `alerts.monitorUrl(f, {unit_id, gateway_id, channel_id})`（`services/alerts.js:326`）。
- Produces:
  - `layout.chartLayout({series, manualPoints, bands, alertLine, width, height, padding}) -> {yMin, yMax, line:[{x,y}], dots:[{x,y}], bandRect:{y,h}|null, alertYs:[y], yTicks:[{y,label}], xTicks:[{x,label}]}`
    - y 轴范围：数据、优秀区间、预警线三者合起来的最小最大值，上下各留 10%；全部为空时返回 `null`
    - `bandRect` 是“优秀”区间落在图内的部分；`xTicks` 三个（起点、中点、终点），跨度不超过一天时标签用 `HH:mm`，否则用 `MM/DD`
  - `components/koi-chart` 属性：`series`、`manualPoints`、`bands`、`alertLine`；canvas 2d 绘制（写法照 `components/hh-sparkline`），颜色取自 `styles/tokens.js`；没有数据时显示“这段时间没有数据”
- 指标详情页（参数 `unit_id`、`key`），从上到下：当前值大字加档位和建议范围一行字（由 `bands` 生成，例如“优秀：8 以上 · 低于 5 危险”）；四个时间按钮（最近一天 / 三天 / 七天 / 一个月，切换时重新请求）；曲线；当天分析六格（`day_stats` 为空整块不显示）；关联指标（点击换到那个指标）；三段说明文字；底部按钮“改预警线”（仅 `can_configure_alert && alert_target` 时显示，跳 `alerts.monitorUrl(...)`）；手工可填的指标另有“去填数”按钮。

- [ ] **Step 1: 写失败测试**

```js
test('y 轴包住数据、优秀区间和预警线', () => {
  const l = chartLayout({ series: pts([6.8, 7.4, 8.4, 5.8]), manualPoints: [], bands: [{ level:'GREAT', low:8, high:null }],
    alertLine: { low:5, high:null }, width:300, height:150, padding:{ l:30, r:8, t:8, b:20 } })
  assert.ok(l.yMin < 5 && l.yMax > 8.4)
  assert.equal(l.line.length, 4)
  assert.equal(l.alertYs.length, 1)
  assert.ok(l.bandRect.h > 0)
})
test('没有任何数据返回 null', () => {
  assert.equal(chartLayout({ series: [], manualPoints: [], bands: [], alertLine: null, width:300, height:150, padding:P }), null)
})
test('只有手工点也能画', () => {
  const l = chartLayout({ series: [], manualPoints: pts([120, 110]), bands: [{ level:'GREAT', low:100, high:200 }], alertLine:null, width:300, height:150, padding:P })
  assert.equal(l.dots.length, 2); assert.equal(l.line.length, 0)
})
test('跨度超过一天用日期做标签', () => {
  assert.match(chartLayout({ ...BASE, series: span('7d') }).xTicks[0].label, /^\d{2}\/\d{2}$/)
})
```

页面测试：进入时请求 `range=1d`；点“最近七天”后请求 `range=7d`；`day_stats:null` 时 data 里 `stats` 为空数组；`can_configure_alert:false` 时 `showAlertButton` 为假。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `layout.js`，跑通。**
- [ ] **Step 4: 实现曲线组件和详情页**，版面照样稿 https://claude.ai/artifact/8CkeRdNs6s4SnHrzNqoBWX#artboard-Detail 。快速连点时间按钮时只采用最后一次请求的结果（用仓库现有的 `scope` + 序号写法）。
- [ ] **Step 5: 跑两个测试和 `npm run check`，全部通过；在开发者工具里看一遍四个时间范围。**
- [ ] **Step 6: 提交** `feat(miniapp/koi): 指标详情页与带优秀区间、预警线的曲线`

### Task 12: 手工填数页

**Files:**
- Create: 分包 `koi/manual/index.{js,json,wxml,wxss}`
- Test: `../tests/koi-manual-page.test.cjs`

**Interfaces:**
- Consumes: `api.submitManual`、`api.manualList`、`api.voidManual`、`levelView`（Task 10）。
- 页面（参数 `unit_id`，可选 `key` 预选指标）：指标选择（KH 碱度、GH 硬度、余氯、氨氮、亚硝酸盐、硝酸盐）；数值输入（数字键盘）；测量时间（默认现在，用现有 `record-time` 组件）；“保存”。保存成功后显示档位；返回里有 `warning` 时用 `wx.showModal` 弹出、只有“知道了”一个按钮。下面列最近 10 条记录，自己录的或有预警配置权限的人可以“作废”（二次确认）。
- 提交用 `f.uuid()` 生成 `command_id`，保存按钮在请求期间禁用；失败后重试沿用同一个 `command_id`。
- 前端先拦：空值、非数字、负数提示“请填一个不小于 0 的数”；后端 422 用 `f.error(this, e)` 显示。

- [ ] **Step 1: 写失败测试**：填 `kh=120` 点保存，请求体含 `indicator:'kh'`、`value:120` 和一个 `command_id`；第一次请求失败后再点保存，两次请求的 `command_id` 相同；返回带 `warning` 时调用了 `wx.showModal`；输入 `-1` 不发请求且 `data.error` 非空。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现页面。**
- [ ] **Step 4: 跑测试和 `npm run check`，全部通过。**
- [ ] **Step 5: 提交** `feat(miniapp/koi): 手工水质填数页（保存、余氯警告、作废）`

### Task 13: “我的”页入口、叫法和人员职责

**Files:**
- Modify: `pages/user/index.{js,wxml}`、`pages/alerts/pond/index.{js,wxml}`、`pages/devices/index.{js,wxml}`、`pages/company/structure/index.{js,wxml}`、`people/add/index.{js,wxml}`、`people/person/index.{js,wxml}`、`people/list/index.{js,wxml}`
- Test: `../tests/koi-user-page.test.cjs`

**Interfaces:**
- Consumes: `farm.isKoi()`、`farm.words()`（Task 9）。
- “我的”页：锦鲤公司多一组“鱼池”，两个入口：“鱼池管理”（→ `/pages/company/structure/index`，需现有的结构管理权限）和“设备与报修”（→ `/pages/devices/index`）。锦鲤公司隐藏“批次历史”和“报告与检测”两个入口。水产公司不变。
- 叫法：上面列的三个复用页面里，界面文字和导航栏标题中的“塘”“塘口”在锦鲤公司显示为“鱼池”。做法：页面 `onShow` 里 `setData({words: f.words()})`，wxml 里把这些字换成 `{{words.unit}}`；导航栏标题用 `wx.setNavigationBarTitle`。
- 人员：锦鲤公司添加人员和改职责时只列两种——“管理员”（现有的公司超级管理员，仍按现有规则只能在允许的地方设）和“员工”（现有的养殖员 FARMER）；人员列表和详情里把这两种职责显示成这两个名字。水产公司不变。

- [ ] **Step 1: 写失败测试**：锦鲤 bootstrap 下“我的”页 data 里有 `koiEntries` 两项、`showBatchHistory===false`；水产 bootstrap 下 `koiEntries` 为空、`showBatchHistory` 与改动前一致；`people/add` 在锦鲤公司下职责选项为 `['员工']` 或 `['管理员','员工']`（取决于当前人能否设管理员）。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 跑本测试、现有的 user / people / alerts 相关测试、`npm run check`，全部通过。**
- [ ] **Step 5: 提交** `feat(miniapp/koi): 我的页鱼池入口、复用页面改叫鱼池、人员只显示管理员和员工`

### Task 14: 联调验收

**Files:**
- Create: `docs/plans/KOI_CHANNEL_PHASE1_ACCEPTANCE_20261126.md`（后端仓库）

- [ ] **Step 1**: 本机起测试库和后端，跑完 040–042。平台后台开一家锦鲤公司。
- [ ] **Step 2**: 用 `demo_generator` 或直接往测试库写读数，给一个鱼池造出水温、溶解氧、pH、氨氮、亚硝酸盐的 48 小时数据，其中溶解氧有一段低于 5。
- [ ] **Step 3**: 小程序用这家公司的管理员登录，逐项走查并记录结果：菜单是“鱼池 / 我的”；首页 18 项全部显示，没数据的显示“未接入”或“还没测”；溶解氧显示“危险”并收到预警；详情页四个时间范围、当天分析、说明文字正常；手工填 KH、余氯（检出时有警告）并作废一条；跑一次 `koi-routine` 任务后首页出现摘要、有探头的指标预警已自动开启；“我的”里能进鱼池管理和设备与报修。
- [ ] **Step 4**: 同一个人切到一家水产公司：菜单、工作台、我的塘、照片、我的，与基线 9c317b4 逐页对照无变化。再把锦鲤公司在后台改回水产，小程序重新进入后回到水产界面。
- [ ] **Step 5**: 跑 `uv run pytest tests/farm -q -k koi`、`uv run pytest tests/admin/test_farm_deployment_assets.py tests/farm/test_alert_settings_postgres.py tests/farm/test_role_system_013_postgres.py -q`、小程序 `npm test` 和全部 `koi-*.test.cjs`，把结果写进验收文档。
- [ ] **Step 6: 提交** `docs(koi): 第 1 步验收记录`

---

## 任务依赖

- 后端：1 →（2、3、4 可同时）→ 5 → 6 → 7 → 8。
- 小程序：9 可以和后端同时开工（只依赖 Task 1 定下的字段名）；10 依赖 6；11 依赖 7；12 依赖 5；13 只依赖 9；14 最后。
- 后端和小程序在不同仓库，互不冲突，可以两路同时做。

## 留到后面的事

- 硝酸盐、ORP 的探头模板：等探头型号定了再加。
- 氨氮、亚硝酸盐、硝酸盐的单位口径：等探头型号定了，对着说明书把 Task 3 的区间和 Task 8 的预警线校一次（改 `RANGES_VERSION`）。
- 上线前查生产库里 pH（41202）的 `registry_status`：如果是 `PENDING_CONFIRMATION`，确认它不影响 pH 入库和预警（`mqtt_v2_storage.metric_admitted_for_frozen_sample` 在这个状态下只放行 41204）。
- “我的鱼”菜单、鱼档案、拍照：第 2 步的计划。
- 品相评分：第 3 步，等模型基线。
