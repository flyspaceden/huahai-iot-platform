# 氨氮、亚硝酸盐 AI 分析（物联网后端 + 大屏）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 物联网平台每 10 分钟为没有氨氮/亚硝酸盐探头的塘算出一份“AI 分析”结果存表，大屏、小程序接口、农贸市场导出都读这一份。

**Architecture:** 纯函数模块 `water_analysis_model.py` 负责全部计算、取整、文案和“读取时的过期判断”；常驻进程 `water_analysis.py` 沿用 `market_export.py` 的系统任务身份，按公司取数、调用纯函数、写入迁移 061 的“每塘最新分析”表；大屏 snapshot、农事 API、`market_export.build_index` 各加一处读取。不改共用文件，不重定义现有函数。

**Tech Stack:** Python ≥3.11、FastAPI、psycopg3、PostgreSQL 16（强制 RLS）、pytest；admin-web 为 React + TypeScript + Vite + vitest。

**Spec:** `docs/AI_WATER_ANALYSIS_DESIGN_20261128.md`（本仓库）。配套计划：小程序 `docs/plans/AI_WATER_ANALYSIS_MINIAPP_PLAN_20261128.md`；农贸市场网站在爱买买仓库 `docs/superpowers/plans/2026-11-28-huahai-market-ai-analysis.md`。

**工作目录与基线：** `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-ai-water-analysis-20261128`，分支 `claude/ai-water-analysis`，基于 `236a15e`（= 线上 `e6e5505` + 农贸市场导出 `b1d7fc7` + 文档）。

**执行方式（用户已固定）：** 子代理逐任务做；写代码 `opus` + `medium`；每任务审查 `opus` + `high`；互不冲突的任务并行（各自独立工作目录/分支后合并）；全部完成后终审 `opus` + `xhigh`。可并行的组合：Task 1 ∥ Task 2 ∥ Task 7；Task 1、2 完成后 Task 3 ∥ Task 4 ∥ Task 5 ∥ Task 6。

## Global Constraints

- **不动共用文件**：`runtime.py`、`task_scopes.py`、`runtime_tasks.py`、`service.py`、`repository.py`、`docs/DEPLOYMENT.md`。部署说明写新文件。
- **不重定义现有 SQL 对象**：`farm.overview_iot`、`farm.koi_unit_telemetry`、`farm.iot_unit_telemetry`、`farm.can_read_unit`、`farm.ensure_runtime_task_actor`、历史投影契约函数（`sql/postgresql/farm/150*、159*、160*`）。
- 取曲线只用 `farm.koi_unit_telemetry`，不用 `farm.iot_unit_telemetry`。
- **AI 分析值不得写入遥测、不得占用指标码 41207/41208、不得进入预警或通知。**
- 界面文字用“AI 分析”，**不出现“估算”二字**。“氨氮”指总氨氮（以 N 计）。
- 读数取舍同 `market_export.usable`：来源为空或 `DEVICE`；质量 `BAD`、`MISSING` 不用，`GOOD`、`SUSPECT`、空都用。
- 时间：存储与接口一律 UTC `YYYY-MM-DDTHH:MM:SSZ`；昼夜划分按北京时间（固定 UTC+8）。
- 迁移放 `sql/baseline/next/061_pond_water_analysis.sql`，回退放 `sql/baseline/next/rollback/061_pond_water_analysis_down.sql`，可重复执行，文件头按 `next/060` 写法。061 被占用则顺延并同步改文档。
- 测试力度按仓库 `CLAUDE.md`：只测主流程和权限安全，只跑相关文件，不跑全量。
- 不推送、不部署、不连线上。服务器动作只写进部署文档，执行前要用户放行。
- 提交：一个任务一次提交，`feat(ai-water): …` 风格，只 `git add` 具体文件，结尾带 `Co-Authored-By` 行。
- 新增 farm API 路由必须同时在 `deploy/farm/nginx-farm-route-map.conf.example` 加白名单。

## 结果结构 v1（三端共用，全计划以此为准）

存表的 `payload` 与接口返回的结构相同：

```
status          "OK" | "NO_DATA"
reason          null | "INPUT_STALE" | "NOT_ENOUGH_HISTORY" | "INPUT_INVALID" | "STALE_RESULT"
analyzed_at     UTC 时间
method_version  1
level           "LOW" | "MEDIUM" | "HIGH" | null（NO_DATA 时为 null）
fraction_text   如 "6.5%" | null
items           [{key, label, unit, grade, value?, value_text?, low?, low_text?, high?, high_text?, extra_text?}]
conclusion      文字 | null
advice          文字 | null
inputs          [{label, value_text, observed_at}]
fraction_hours  [[小时起点毫秒, 占比百分数], …]   北京时间今天各小时，最多 24 个
limitation      固定文字
```

`items` 固定顺序与文字（**NO_DATA 时也给出 key/label/unit/grade，其余键不出现**）：

| key | label | unit | grade | 备注 |
|---|---|---|---|---|
| `tan` | 氨氮 | mg/L | ROUGH | 带 low/high |
| `no2` | 亚硝酸盐 | mg/L | ROUGH | 带 low/high |
| `nh3` | 有毒氨（非离子氨） | mg/L | ROUGH | `extra_text` = `占氨氮 6.5%` |
| `tan_limit` | 氨氮警戒线 | mg/L | FIRM | 无 low/high |

塘有 41207 通道 → 不出 `tan`、`nh3`；有 41208 通道 → 不出 `no2`；两者都有 → 不产生分析（表里无行）。

`limitation` = `由水温、pH、溶氧推算，不是探头实测。倒藻、连续阴雨、刚换水时误差会变大；用药、换水前请以化验为准。AI 分析结果不触发预警。`

## Review Focus

1. 探头出水或被挪动（溶氧读数为 0、相邻小时跳变超过 3 mg/L）→ 这些小时不参与计算，不能因此算出“高”。测试在 Task 1。
2. 探头断线超过 30 分钟，或分析进程停了 → 三处都显示“暂无分析”，不显示旧数。写入侧测试在 Task 1（`INPUT_STALE`），读取侧在 Task 1（`present` 的 `STALE_RESULT`）。
3. 刚装探头、历史不足一个完整夜和一个完整白天 → `NOT_ENOUGH_HISTORY`，不报错。测试在 Task 1。
4. 读数文字不是数（空串、`ERR`、`NaN`）或时间在未来 → 该点丢弃（复用 `market_export.series_points`）；当前值因此缺失时按 `INPUT_STALE`。测试在 Task 3。
5. 一口塘取数或计算抛异常 → 记日志、跳过这口塘，其余塘照常，进程不退出；该塘旧行靠读取侧 30 分钟规则自然失效。测试在 Task 3。

---

### Task 0: 环境与计划入库

**Files:**
- Modify: `docs/README.md`（登记设计稿、本计划、小程序计划）

- [ ] **Step 1:** 按仓库 README 准备 `.venv`（`uv sync --all-extras`）。
- [ ] **Step 2:** 起独立测试库：`HUAI_TEST_PG_NAME=huahai-aiwater-pg16 HUAI_TEST_PG_PORT=55861 scripts/dev/live_test_db.sh up`。已知它会停在 `next/024`（见 `docs/plans/KOI_CHANNEL_PHASE1_LEDGER_20261126.md:68`）：之后的 `next/025`–`060` 用属主 DSN 逐个手工 `psql -v ON_ERROR_STOP=1 -f` 套用。确认 `.local/farm-dev/owner-dsn`、`runtime-dsn` 已生成。
- [ ] **Step 3:** 跑一个现有库测试确认环境：`.venv/bin/python -m pytest tests/farm/test_market_export_postgres.py -q`，预期通过（不是跳过）。
- [ ] **Step 4:** 在 `docs/README.md` 列表区按第 120 行的格式登记三行（设计稿、本计划、小程序计划）；提交 `docs(ai-water): 登记设计与实施计划`。

### Task 1: 纯函数模型

**Files:**
- Create: `src/huahai_iot_farm/water_analysis_model.py`
- Create: `tests/farm/fixtures/water_analysis_yx_10min.json`（从 `.local/ai-water-analysis-20261128/yx_10min.json` 原样复制；测试1塘 11-21 至 11-28 真实读数的 10 分钟桶）
- Test: `tests/farm/test_water_analysis_model.py`

**Interfaces:**
- Produces（全部无 IO）：
  - 常量：`METHOD_VERSION = 1`、`FRESH_MS = 1_800_000`、`BUCKET_MS = 600_000`、`HOUR_MS = 3_600_000`、`HISTORY_MS = 144 * HOUR_MS`、`K_REAERATION = 0.04`、`N_PER_O2 = 0.05`、`TAU_BASE = 0.75`、`TAU_SURPLUS = 2.0`、`NH3_LIMIT = 0.02`、`LIMITATION`（上文固定文字）、`ITEM_META`（上表的 key → label/unit/grade）。
  - `nh3_fraction(ph: float, temp_c: float) -> float`
  - `do_saturation(temp_c: float, salinity_ppt: float) -> float`
  - `hourly(points: list[tuple[int, float]]) -> dict[int, float]`（小时起点毫秒 → 该小时各点平均）
  - `clean_do(hours: dict[int, float]) -> dict[int, float]`
  - `analyse(now_ms: int, current: dict, series: dict, keys: tuple[str, ...]) -> dict`
    - `current` = `{"temp": (值, 观测毫秒) | None, "ph": …, "do": …, "sal": …}`，`sal` 单位 ppm，可为 None。
    - `series` = `{"do": [(毫秒, 值)…], "temp": […], "ph": […]}`，10 分钟桶的点。
    - `keys`：本塘要出的项，是 `("tan","no2","nh3","tan_limit")` 的子序列。
    - 返回“结果结构 v1”的完整 dict。
  - `present(row: dict | None, now_ms: int) -> dict | None`：`row` = `{"computed_at": datetime, "status", "method_version", "payload"}`；`row` 为 None 返回 None；`computed_at` 距 `now_ms` 超过 `FRESH_MS` 时返回 `status="NO_DATA"`、`reason="STALE_RESULT"`、`level=None`、`items` 只留 key/label/unit/grade、`conclusion/advice/fraction_text` 置 None、`inputs/fraction_hours` 置空；否则原样返回 payload。
  - `market_view(presented: dict | None) -> dict | None`：只保留农贸市场契约允许的内容。`OK` → `{"status":"OK","analyzed_at","level","items":[{key,label,unit,value,low,high}]}`，其中 `value/low/high` 取 `value_text/low_text/high_text`，只留 `tan`、`no2`；`NO_DATA` → `{"status":"NO_DATA","items":[{key,label,unit}]}`；没有 `tan`、`no2` 任何一项或入参为 None → None。

- [ ] **Step 1: 写失败的测试**

```python
import json
from pathlib import Path
from huahai_iot_farm import water_analysis_model as m

FIX = json.loads((Path(__file__).parent / "fixtures" / "water_analysis_yx_10min.json").read_text())
ALL = ("tan", "no2", "nh3", "tan_limit")

def run(now_ms, keys=ALL):
    def latest(name):
        pts = [p for p in FIX[name] if now_ms - m.FRESH_MS <= p[0] <= now_ms]
        return (pts[-1][1], pts[-1][0]) if pts else None
    cut = lambda name: [tuple(p) for p in FIX[name] if now_ms - m.HISTORY_MS <= p[0] <= now_ms]
    return m.analyse(now_ms, {k: latest(k) for k in ("temp", "ph", "do", "sal")},
                     {k: cut(k) for k in ("do", "temp", "ph")}, keys)

def item(result, key):
    return next(i for i in result["items"] if i["key"] == key)

def test_fraction_and_saturation():
    assert abs(m.nh3_fraction(8.0, 20.0) - 0.0381) < 0.0005
    assert abs(m.do_saturation(20.0, 0.0) - 9.09) < 0.03
    assert m.do_saturation(20.0, 4.3) < m.do_saturation(20.0, 0.0)

def test_stable_afternoon_is_low():           # 11-25 15:00 北京
    r = run(1795590000000)
    assert r["status"] == "OK" and r["level"] == "LOW" and r["method_version"] == 1
    assert 0.10 <= item(r, "tan")["value"] <= 0.25
    assert 0.02 <= item(r, "no2")["value"] <= 0.08
    assert item(r, "tan")["low"] < item(r, "tan")["value"] < item(r, "tan")["high"]
    assert [i["key"] for i in r["items"]] == list(ALL)
    assert r["conclusion"] and r["advice"] and r["limitation"] == m.LIMITATION
    assert "估算" not in json.dumps(r, ensure_ascii=False)

def test_high_ph_afternoon_lowers_limit():    # 11-27 15:00 北京，pH 约 8.58
    r = run(1795762800000)
    assert r["level"] in ("LOW", "MEDIUM")      # 有毒氨约 0.0197，贴着 0.02 的线
    assert 11.0 <= float(r["fraction_text"].rstrip("%")) <= 13.5
    assert 0.14 <= item(r, "tan_limit")["value"] <= 0.19
    assert "pH" in r["conclusion"]
    assert 1 <= len(r["fraction_hours"]) <= 24

def test_probe_out_of_water_is_not_high():    # 11-23 02:00、15:00：前一天探头读 0，被剔除后历史不足
    for now in (1795370400000, 1795417200000):
        r = run(now)
        assert r["status"] == "NO_DATA" and r["reason"] == "NOT_ENOUGH_HISTORY" and r["level"] is None
        assert [set(i) for i in r["items"]] == [{"key", "label", "unit", "grade"}] * 4

def test_stale_input_is_no_data():            # 11-28 04:00：探头 02:39 后无读数
    r = run(1795809600000)
    assert r["status"] == "NO_DATA" and r["reason"] == "INPUT_STALE"

def test_real_probe_items_are_dropped():
    r = run(1795590000000, keys=("no2", "tan_limit"))
    assert [i["key"] for i in r["items"]] == ["no2", "tan_limit"] and r["level"] == "LOW"

def test_text_rounding():
    r = run(1795590000000)
    assert item(r, "tan")["value_text"] == f'{item(r, "tan")["value"]:.1f}'
    assert len(item(r, "no2")["value_text"].split(".")[1]) == 2
    assert len(item(r, "nh3")["value_text"].split(".")[1]) == 3

def test_present_and_market_view():
    from datetime import UTC, datetime, timedelta
    payload = run(1795590000000)
    now = datetime.fromtimestamp(1795590000, UTC)
    row = {"computed_at": now, "status": "OK", "method_version": 1, "payload": payload}
    assert m.present(row, 1795590000000 + 60_000) == payload
    old = m.present(row, 1795590000000 + m.FRESH_MS + 1)
    assert old["status"] == "NO_DATA" and old["reason"] == "STALE_RESULT" and old["level"] is None
    assert m.present(None, 0) is None
    view = m.market_view(payload)
    assert set(view) == {"status", "analyzed_at", "level", "items"}
    assert [set(i) for i in view["items"]] == [{"key", "label", "unit", "value", "low", "high"}] * 2
    assert all(isinstance(i["value"], str) for i in view["items"])
    assert m.market_view(old) == {"status": "NO_DATA", "items": [
        {"key": "tan", "label": "氨氮", "unit": "mg/L"}, {"key": "no2", "label": "亚硝酸盐", "unit": "mg/L"}]}
    assert m.market_view(None) is None
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/farm/test_water_analysis_model.py -q`，预期全部失败（模块不存在）。

- [ ] **Step 3: 实现 `water_analysis_model.py`**

算法以设计稿第 5 节为准，参考实现在 `.local/ai-water-analysis-20261128/proto10.py`（同样输入下 `tan/no2/level` 应与它一致）。签名和测试没有定死的部分：

- `nh3_fraction`：`1 / (10 ** (0.09018 + 2729.92 / (T + 273.15) - pH) + 1)`。
- `do_saturation`：Benson–Krause，`exp(-139.34411 + 1.575701e5/Tk - 6.642308e7/Tk² + 1.2438e10/Tk³ - 8.621949e11/Tk⁴ - S·(0.017674 - 10.754/Tk + 2140.7/Tk²))`，`S` 为千分比。
- `clean_do`：去掉值 ≤ 0.2 的小时；相邻两小时相差 > 3 时两个小时都去掉。
- 当前值：`temp`、`ph`、`do` 任一缺失或观测时间距 `now_ms` 超过 `FRESH_MS` → `INPUT_STALE`。`sal` 缺失按 0。pH 不在 4–11、水温不在 0–45、溶氧不在 0–40 → `INPUT_INVALID`。
- 夜 = 北京时间 20:00 起的 10 个小时段，白天 = 06:00 起的 14 个小时段；每段需要两端的溶氧小时值和段首的水温小时值。夜间有效段 < 8 不用；取最近 3 个完整夜 `R` 的中位数；白天有效段 < 11 → `NOT_ENOUGH_HISTORY`。“最近完整白天”：`now` 北京时间 ≥ 20 点取当天，否则取前一天。“最近完整夜”：≥ 6 点取昨晚起的夜，否则取前晚。
- `TAN = clamp(Pn·TAU_BASE + max(0, Pn − Un)·TAU_SURPLUS, 0.02, 5)`，范围 `×0.5`–`×2`；`NO2 = TAN·r`（近 24 小时清洗后溶氧小时最低值 ≥5 → 0.25，≥3 → 0.5，否则 1.0），范围 `×0.25`–`×2`；`NH3 = TAN·f`；警戒线 `0.02 / f`。
- 产氧减弱：最近完整白天的 `G` < 前面最多 3 个白天 `G` 中位数的一半。
- 等级只看实际出的项：`nh3 > 0.05` 或 `no2 > 0.25` → HIGH；`nh3 > 0.02` 或 `no2 > 0.1` → MEDIUM；否则 LOW；产氧减弱再升一档。
- 取整：`tan`、`tan_limit` ≥ 0.1 一位小数，否则两位；`no2` 两位；`nh3` 三位；占比一位小数加 `%`。`value/low/high` 存取整后的数，`*_text` 存对应文字。
- `fraction_hours`：北京时间今天 0 点到 `now` 所在小时，凡 pH、水温小时值都有的小时算一个 `[小时起点毫秒, 一位小数的百分数]`。
- `inputs`：水温、pH、溶解氧、盐度（有才列）各一条当前值（带观测时间），再加“昨夜溶氧”（夜首 → 夜尾小时值，如 `10.5 → 7.7 mg/L`）和“夜间耗氧”（`约 0.25 mg/L/时`）两条（`observed_at` 为 None）。
- 文案（最终措辞上线前给用户过目，实现先用下面这套）：
  - pH 句（`f ≥ 6%` 时放在最前）：`pH {ph} 偏高，有毒氨占比升到 {f}，氨氮警戒线降到 {limit} mg/L。`
  - 等级句 LOW：`估计氨氮 {tan} mg/L，低于警戒线；亚硝酸盐偏低。`；MEDIUM：`估计有毒氨或亚硝酸盐已超过标准线。`；HIGH：`估计有毒氨或亚硝酸盐明显偏高。`（只提到实际出的项；只有亚硝酸盐时 LOW 写 `估计亚硝酸盐 {no2} mg/L，偏低。`）
  - 产氧减弱句（放在最后）：`白天产氧明显减弱（阴天或藻类衰退），藻类吸收的氨氮变少。`
  - 建议 LOW：`按日常管理即可，下午 3 点前后可加测一次氨氮核对。`；MEDIUM：`今天加测氨氮和亚硝酸盐；适当减少投喂，傍晚提前开增氧机。`；HIGH：`尽快化验氨氮和亚硝酸盐；减喂或停喂，加开增氧机，准备换水。`

- [ ] **Step 4:** 同一条 pytest 命令，预期全部通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 推算模型纯函数与真实数据测试`。

### Task 2: 迁移 061

**Files:**
- Create: `sql/baseline/next/061_pond_water_analysis.sql`
- Create: `sql/baseline/next/rollback/061_pond_water_analysis_down.sql`
- Test: `tests/farm/test_water_analysis_postgres.py`

**Interfaces:**
- Produces：
  - 表 `farm.pond_water_analysis(organization_id uuid, unit_id uuid, computed_at timestamptz NOT NULL, status text NOT NULL CHECK (status IN ('OK','NO_DATA')), method_version integer NOT NULL, payload jsonb NOT NULL, PRIMARY KEY (organization_id, unit_id), FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id) ON DELETE CASCADE)`。权限套路同 060 第 55–68 行：属主 `huahai_owner`、ENABLE + FORCE RLS、策略 `company_boundary`、对 `PUBLIC` 和 `huahai_farm_runtime` 都 `REVOKE ALL`。
  - `farm.pond_water_analysis_units() RETURNS jsonb`：系统任务专用（守卫同 060 的 `market_public_registry`）。返回本公司状态为 `ACTIVE`、类型为塘的塘口数组 `[{"unit_id": …}]`，按 `unit_id` 排序。
  - `farm.pond_water_analysis_store(selected_unit uuid, new_status text, new_method integer, new_payload jsonb) RETURNS void`：VOLATILE，系统任务专用；塘不属于本公司 → `HUAI_REASON:RESOURCE_NOT_FOUND`；upsert，`computed_at = clock_timestamp()`。
  - `farm.pond_water_analysis_clear(selected_unit uuid) RETURNS void`：系统任务专用，删除该塘的行（塘不再适用时调用）。
  - `farm.pond_water_analysis_read(selected_unit uuid) RETURNS jsonb`：STABLE SECURITY DEFINER，**不要求系统任务身份**；`farm.can_read_unit(selected_unit)` 为假或没有行 → NULL；否则 `{"computed_at", "status", "method_version", "payload"}`，查询显式带 `organization_id = farm.company()`。
  - 四个函数都 `OWNER TO huahai_owner`、`REVOKE ALL … FROM PUBLIC`、`GRANT EXECUTE … TO huahai_farm_runtime`、`SET search_path TO 'pg_catalog','pg_temp'`。

- [ ] **Step 1: 写失败的测试**（fixture 与辅助函数 `database`、`companies`、`world`、`as_task_actor`、`as_member`、`as_owner` 的写法照 `tests/farm/test_market_export_postgres.py`；同样在模块里先执行 DOWN、UP、UP）

```python
PAYLOAD = {"status": "OK", "level": "LOW", "items": []}

def test_task_identity_stores_and_reads(world):
    with as_task_actor(world, world.company_a) as tx:
        assert {"unit_id": str(world.pond_a)} in tx.one("SELECT farm.pond_water_analysis_units() AS u")["u"]
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Json(PAYLOAD)))
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'NO_DATA',1,%s)", (world.pond_a, Json({"status": "NO_DATA"})))
        row = tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"]
    assert row["status"] == "NO_DATA" and row["method_version"] == 1 and row["computed_at"]

def test_member_can_read_but_not_store(world):
    with as_member(world, world.company_a) as tx:
        assert tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"]["status"] == "NO_DATA"
        with pytest.raises(Exception, match="RUNTIME_TASK_IDENTITY_REQUIRED|SCOPE_FORBIDDEN"):
            tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Json(PAYLOAD)))

def test_other_company_sees_nothing(world):
    with as_member(world, world.company_b) as tx:
        assert tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"] is None
    with as_task_actor(world, world.company_b) as tx:
        with pytest.raises(Exception, match="RESOURCE_NOT_FOUND"):
            tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Json(PAYLOAD)))

def test_clear_removes_row(world):
    with as_task_actor(world, world.company_a) as tx:
        tx.execute("SELECT farm.pond_water_analysis_clear(%s)", (world.pond_a,))
        assert tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"] is None
```

  `world` 里的字段名以 market 测试的实际夹具为准；没有的（如 `pond_a`、`company_b`）在本文件自己造。

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/farm/test_water_analysis_postgres.py -q`，预期失败（函数不存在）。
- [ ] **Step 3:** 写 061 与回退脚本。文件头按 060；“类型为塘”的判断列以 `farm.production_units` 实际列为准（小程序端判断用的是 `unit_type = 'POND'`）；回退脚本 `DROP FUNCTION IF EXISTS` 四个函数再 `DROP TABLE IF EXISTS`。
- [ ] **Step 4:** 同一条 pytest 命令，预期全部通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 迁移 061 每塘最新分析表与读写函数`。

### Task 3: 分析进程

**Files:**
- Create: `src/huahai_iot_farm/water_analysis.py`
- Create: `deploy/farm/huahai-farm-water-analysis.service.example`、`deploy/farm/farm-water-analysis.env.example`
- Create: `docs/AI_WATER_ANALYSIS_DEPLOYMENT_20261128.md`
- Test: `tests/farm/test_water_analysis.py`、`tests/farm/test_water_analysis_deploy.py`

**Interfaces:**
- Consumes：Task 1 的 `analyse`、常量；Task 2 的 `pond_water_analysis_units/store/clear`；`market_export` 的 `read_latest`、`read_chunk`、`series_points`、`chunks`、`usable`、`to_ms`、`number`（只导入，不改）；`task_scopes.execute`、`runtime.build_farm_service`、`runtime_tasks._stop_signals`（同 `market_export.main` 的用法）。
- Produces：
  - `METRICS = {"temp": 41201, "ph": 41202, "do": 41206, "tan": 41207, "no2": 41208, "sal": 41210}`
  - `plan_unit(readings: list[dict]) -> dict | None`：入参是 `overview_iot` 里某一口塘的全部 reading 行。缺 41201/41202/41206 任一通道，或同时有 41207 和 41208 通道 → None；否则 `{"keys": (...), "channels": {"temp": row, "ph": row, "do": row, "sal": row | None}}`，同指标多路时取 `observed_at` 最新的一路（都没有读数取第一路）。“有通道”= 出现了该指标码的行，不管有没有读数。
  - `analyse_company(service, actor: dict, company_id: str, *, now: datetime | None = None, cache: dict | None = None, stopping=None) -> dict`：返回 `{"units": n, "stored": n, "cleared": n, "failed": n}`。
  - `run_once(service, company_id, *, now=None, cache=None, stopping=None) -> dict`（包一层 `task_scopes.execute`，写法同 `market_export.export_once`）
  - `run_forever(service, company_id, *, interval_seconds: int, stopping, cache=None) -> None`
  - `main(argv=None, *, service_factory=None) -> int`：参数 `--company-id`（必填 UUID）、`--interval-seconds`（必填，60–3600）、`--execute`、`--once`、`--print`（只算不写，结果打到标准输出）。

- [ ] **Step 1: 写失败的测试**（`FakeService` 照 `tests/farm/test_market_export.py:172-187`：`run(actor, org, fn)` 返回 `fn(self)`，`one()` 按 SQL 子串分派并记录调用）

```python
def test_plan_unit_selects_items():
    base = [row(41201), row(41202), row(41206)]
    assert wa.plan_unit(base)["keys"] == ("tan", "no2", "nh3", "tan_limit")
    assert wa.plan_unit(base + [row(41207)])["keys"] == ("no2", "tan_limit")
    assert wa.plan_unit(base + [row(41208)])["keys"] == ("tan", "nh3", "tan_limit")
    assert wa.plan_unit(base + [row(41207), row(41208)]) is None
    assert wa.plan_unit([row(41201), row(41206)]) is None

def test_company_round_stores_each_eligible_pond():
    service = FakeService(units=[POND_A, POND_B, POND_KOI], readings=READINGS, series=SERIES)
    out = wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache={})
    assert out == {"units": 3, "stored": 2, "cleared": 1, "failed": 0}
    assert {call.unit for call in service.stores} == {POND_A, POND_B}
    assert service.stores[0].status in ("OK", "NO_DATA") and service.stores[0].method == 1

def test_one_pond_failure_does_not_stop_the_round():
    service = FakeService(units=[POND_A, POND_B], readings=READINGS, series=SERIES, explode_on=POND_A)
    out = wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache={})
    assert out["failed"] == 1 and out["stored"] == 1

def test_non_numeric_and_future_points_are_dropped():
    service = FakeService(units=[POND_A], readings=READINGS, series=with_garbage(SERIES))
    assert wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache={})["failed"] == 0

def test_second_round_reads_only_the_tail():
    service, cache = FakeService(units=[POND_A], readings=READINGS, series=SERIES), {}
    wa.analyse_company(service, ACTOR, COMPANY, now=NOW, cache=cache)
    first = len(service.chunk_calls)
    wa.analyse_company(service, ACTOR, COMPANY, now=NOW + timedelta(minutes=10), cache=cache)
    assert len(service.chunk_calls) - first <= 3      # 每个指标只补读最后一段
```

  `tests/farm/test_water_analysis_deploy.py`：对两个部署样例和部署文档做文本断言——单元里 `-m huahai_iot_farm.water_analysis`、`--execute`、`User=huahai-iot-admin`、`ProtectSystem=strict`、没有 `ReadWritePaths`（本进程不写文件）；env 样例含 `HUAI_FARM_TASK_INTERVAL_SECONDS=600` 和 `HUAI_WATER_ANALYSIS_COMPANY_ID`。

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/farm/test_water_analysis.py tests/farm/test_water_analysis_deploy.py -q`，预期失败。
- [ ] **Step 3: 实现**
  - 每轮：第一个事务取 `pond_water_analysis_units()` 和 `read_latest(tx, 全部塘, 六个指标码)`；按塘 `plan_unit`；None → `clear`；否则取曲线、`analyse`、`store`。每口塘各用一个 `service.run` 事务；塘与塘之间检查 `stopping`。
  - 当前值：选中通道那一行的 `value_text`/`observed_at`，经 `usable` 和 `number` 判断，不合格记为 None。
  - 曲线：对 `do`、`temp`、`ph` 各读 `[now − HISTORY_MS, now]`，10 分钟一桶，按 `market_export.chunks` 一天一段调 `read_chunk`，点经 `series_points` 过滤；`SCREEN_SOURCE_IDENTITY_REQUIRED` 时对半拆段（写法照 `market_export._read_segment`）。
  - 进程内缓存 `cache[(unit_id, metric)] = {"signature": (gateway_id, channel_id), "day": UTC 日期, "points": [...]}`：签名和日期都没变时只从“最后一个点往前 1 小时”读到现在并合并；否则整段重读。
  - 单口塘任何异常：`log.warning` 只记塘编号和异常类型名，`failed += 1`，继续下一口。
  - `main` 的 service 构造、`task_scopes.check`、信号处理、退出码照 `market_export.main`。
  - 部署文档写清：迁移 061 的执行与回退、单元与 env 的安装、只为华海农科（平台）起一个单元、手动跑一次（`--once --print`）、回退步骤、上线顺序（引用设计稿第 8 节）、“上线前先确认线上提交并合并、通知锦鲤与病原知识库会话”。
- [ ] **Step 4:** 同一条 pytest 命令，预期全部通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 分析进程与部署样例`。

### Task 4: 大屏 snapshot 带上分析结果

**Files:**
- Modify: `src/huahai_iot_admin/screen_ponds.py`（`snapshot()`，约 865–1041 行）
- Test: `tests/admin/test_screen_ponds.py`

**Interfaces:**
- Consumes：Task 1 的 `present`；Task 2 的 `farm.pond_water_analysis_read`。
- Produces：snapshot 返回 dict 新增键 `"water_analysis"`：`present(...)` 的结果或 None。门禁：`telemetry and "metrics" in config["modules"]`，不满足时为 None 且不查库。`module_status` 不加新键。

- [ ] **Step 1: 写失败的测试**（在现有手写 `Tx.one` 里、兜底断言之前加一个分支：SQL 含 `farm.pond_water_analysis_read` 时返回 `{"analysis": self.analysis}`）

```python
def test_snapshot_carries_water_analysis():
    tx = Tx(); tx.analysis = {"computed_at": NOW, "status": "OK", "method_version": 1, "payload": {"status": "OK", "level": "LOW", "items": []}}
    assert snapshot_with(tx)["water_analysis"]["level"] == "LOW"

def test_snapshot_water_analysis_requires_metrics_and_telemetry():
    tx = Tx(); tx.analysis = {"computed_at": NOW, "status": "OK", "method_version": 1, "payload": {"status": "OK"}}
    assert snapshot_with(tx, modules=["alerts"])["water_analysis"] is None
    assert snapshot_with(tx, permissions=[])["water_analysis"] is None
    assert not any("pond_water_analysis_read" in sql for sql in tx.seen)
```

  `snapshot_with`、`NOW`、`tx.seen` 用该文件里现成的等价写法；没有就在本文件补最小辅助。

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/admin/test_screen_ponds.py -q`，预期新用例失败、旧用例通过。
- [ ] **Step 3:** 在 `get(tx)` 里 `aeration_advice` 那段旁边读取并 `present(row, 现在的毫秒)`（用该函数里已有的 `now`），挂进返回 dict。
- [ ] **Step 4:** 同一条命令，预期全部通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 大屏 snapshot 返回 AI 分析`。

### Task 5: 农事 API 只读路由

**Files:**
- Modify: `src/huahai_iot_farm/api.py`（在 `koi_unit_board` 路由附近，约 1294 行）
- Modify: `src/huahai_iot_farm/water_analysis.py`（加 `read_unit`）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`
- Test: `tests/farm/test_water_analysis_api.py`

**Interfaces:**
- Consumes：Task 1 的 `present`；Task 2 的读取函数。
- Produces：
  - `water_analysis.read_unit(tx, unit_id, *, now: datetime | None = None) -> dict`：先 `tx.require("iot.telemetry.read")`、`tx.resource("unit", unit_id)`（顺序同 `koi_board.board`），返回 `{"water_analysis": present(...) 或 None}`。
  - `GET {ORG_PATH}/units/{unit_id}/water-analysis`，写法同 `koi_unit_board`（走内部 `run`）。
  - 路由白名单样例里新增这一条（格式照文件里现有的 `koi/board` 那一行）。

- [ ] **Step 1: 写失败的测试**

```python
def test_read_unit_checks_permission_then_reads():
    tx = FakeTx(row={"computed_at": NOW, "status": "OK", "method_version": 1, "payload": {"status": "OK", "level": "LOW", "items": []}})
    assert wa.read_unit(tx, UNIT, now=NOW)["water_analysis"]["level"] == "LOW"
    assert tx.calls[:2] == [("require", "iot.telemetry.read"), ("resource", "unit", UNIT)]

def test_read_unit_without_row_is_null():
    assert wa.read_unit(FakeTx(row=None), UNIT, now=NOW) == {"water_analysis": None}

def test_route_is_registered_and_whitelisted():
    assert "/units/{unit_id}/water-analysis" in Path("src/huahai_iot_farm/api.py").read_text()
    assert "water-analysis" in Path("deploy/farm/nginx-farm-route-map.conf.example").read_text()
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/farm/test_water_analysis_api.py -q`，预期失败。
- [ ] **Step 3:** 实现三处改动。
- [ ] **Step 4:** 同一条命令通过；另跑 `.venv/bin/python -m pytest tests/farm/test_water_analysis.py -q` 确认 Task 3 的用例仍通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 小程序用的塘口 AI 分析只读接口`。

### Task 6: 农贸市场导出带上 `analysis`

**Files:**
- Modify: `src/huahai_iot_farm/market_export.py`（`build_index` 约 206–252 行、`export_company` 的 `first(tx)` 约 439–447 行）
- Modify: `docs/plans/MARKET_PUBLIC_EXPORT_PLAN_20261126.md`（“输出只含数据契约 v1 的键”一行补一句：v1 已增加可选键 `ponds[].analysis`，定义见爱买买仓库契约文档）
- Test: `tests/farm/test_market_export.py`

**Interfaces:**
- Consumes：Task 1 的 `present`、`market_view`；Task 2 的读取函数（系统任务身份下 `can_read_unit` 为真）。
- Produces：`build_index(registry, latest, now, company_name=None, analyses: dict | None = None)`，`analyses` 是 `{unit_id 字符串: market_view 的结果}`；某塘有非 None 的值时，该塘 dict 多一个键 `"analysis"`，否则**不出现这个键**。`first(tx)` 对每口登记的塘读一次并返回 `analyses`。

- [ ] **Step 1: 写失败的测试**

```python
def test_build_index_adds_analysis_only_when_present():
    view = {"status": "OK", "analyzed_at": "2026-11-27T07:00:00Z", "level": "LOW", "items": [
        {"key": "tan", "label": "氨氮", "unit": "mg/L", "value": "0.2", "low": "0.1", "high": "0.4"}]}
    pond = first_pond(me.build_index(REGISTRY, LATEST, NOW, analyses={UNIT_ID: view}))
    assert pond["analysis"] == view
    assert set(pond) == {"code", "name", "area_value", "area_unit", "readings", "analysis"}
    assert "analysis" not in first_pond(me.build_index(REGISTRY, LATEST, NOW, analyses={UNIT_ID: None}))
    assert "analysis" not in first_pond(me.build_index(REGISTRY, LATEST, NOW))

def test_export_reads_analysis_per_registered_pond():
    service = FakeService(analysis_row={"computed_at": NOW, "status": "OK", "method_version": 1, "payload": OK_PAYLOAD})
    me.export_company(service, ACTOR, COMPANY, tmp_path, now=NOW)
    index = json.loads((tmp_path / "index.json").read_text())
    assert first_pond(index)["analysis"]["status"] == "OK"
    assert "conclusion" not in json.dumps(index) and "advice" not in json.dumps(index)
```

  给现有 `FakeService.one` 加一个 `farm.pond_water_analysis_read` 分支（默认返回 `{"r": None}`），否则旧用例会撞上“未知 SQL”断言。

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/farm/test_market_export.py -q`，预期新用例失败。
- [ ] **Step 3:** 实现。`_checked_size` 等现有检查不动。
- [ ] **Step 4:** `.venv/bin/python -m pytest tests/farm/test_market_export.py tests/farm/test_market_export_postgres.py -q`，预期全部通过。
- [ ] **Step 5:** 提交 `feat(ai-water): 农贸市场导出带上 AI 分析`。

### Task 7: 大屏前端

**Files:**
- Create: `admin-web/src/WaterAnalysisPanel.tsx`、`admin-web/src/water-analysis.css`
- Modify: `admin-web/src/screenPondData.ts`（`ScreenPondSnapshot` 加可选字段 `water_analysis?: unknown`）
- Modify: `admin-web/src/CommandScreen.tsx`（`Detail` 类型、`detailTitles`、布局、弹窗分支）
- Modify: `admin-web/src/command-viewport.css`（把新面板高度算进最低高度）
- Modify: `admin-web/src/screenPond.fixtures.ts`（`pondSnapshot` 可带 `water_analysis`）
- Test: `admin-web/src/WaterAnalysisPanel.test.tsx`、`admin-web/src/CommandScreen.waterAnalysis.test.tsx`

**Interfaces:**
- Consumes：snapshot 字段 `water_analysis`（“结果结构 v1”）。
- Produces：
  - `export type WaterAnalysis`（与“结果结构 v1”一一对应）
  - `export function validWaterAnalysis(raw: unknown): raw is WaterAnalysis`（结构不对一律当作没有）
  - `export function WaterAnalysisPanel({ value, onDetails }: { value: unknown; onDetails: () => void })`：`value` 无效或为 null 时不渲染任何东西。
  - `export function WaterAnalysisDetail({ value }: { value: WaterAnalysis })`：依据弹窗内容。
  - `Detail` 新增取值 `'water'`，`detailTitles.water = 'AI 水质分析依据'`。

- [ ] **Step 1: 写失败的测试**

```tsx
// WaterAnalysisPanel.test.tsx
it('显示四个数、风险等级和 AI 分析标签', () => {
  render(<WaterAnalysisPanel value={okAnalysis} onDetails={vi.fn()} />)
  const panel = screen.getByRole('region', { name: 'AI 水质分析' })
  expect(within(panel).getByText('AI 分析')).toBeInTheDocument()
  expect(within(panel).getByText('风险：低')).toBeInTheDocument()
  for (const label of ['氨氮', '亚硝酸盐', '有毒氨（非离子氨）', '氨氮警戒线']) expect(within(panel).getByText(label)).toBeInTheDocument()
  expect(within(panel).getByText('范围 0.1–0.4')).toBeInTheDocument()
  expect(panel.textContent).not.toContain('估算')
})
it('暂无分析时四格显示横线，不显示风险等级', () => {
  render(<WaterAnalysisPanel value={noDataAnalysis} onDetails={vi.fn()} />)
  expect(screen.getAllByText('暂无分析').length).toBeGreaterThan(0)
  expect(screen.queryByText(/^风险：/)).toBeNull()
})
it('没有分析或结构不对时不渲染', () => {
  const { container } = render(<WaterAnalysisPanel value={null} onDetails={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
  expect(validWaterAnalysis({ status: 'OK' })).toBe(false)
})
it('依据内容包含可靠程度、用到的读数和限制说明', () => {
  render(<WaterAnalysisDetail value={okAnalysis} />)
  expect(screen.getAllByText('粗估').length).toBe(3)
  expect(screen.getAllByText('较准').length).toBe(2)
  expect(screen.getByText(/不是探头实测/)).toBeInTheDocument()
})

// CommandScreen.waterAnalysis.test.tsx（搭法照 CommandScreen.pondAlerts.test.tsx）
it('选塘后出现面板，点“查看依据”打开弹窗', async () => {
  /* snapshot 带 okAnalysis；选塘；findByRole('region',{name:'AI 水质分析'})；点“查看依据”；断言 dialog 标题 “AI 水质分析依据” */
})
```

  `okAnalysis`、`noDataAnalysis` 放在 `screenPond.fixtures.ts`，数值取 Task 1 里 11-25 15:00 的结果（氨氮 0.2、范围 0.1–0.4 即可，不必逐位一致）。

- [ ] **Step 2:** 在 `admin-web/` 下 `npx vitest run src/WaterAnalysisPanel.test.tsx src/CommandScreen.waterAnalysis.test.tsx`，预期失败。
- [ ] **Step 3: 实现**
  - 面板放在 `.command-map-and-sensors` 里 `ScreenSensorOverview` 之后：`<section className="command-panel water-analysis" aria-label="AI 水质分析">`。标题行：标题 + “AI 分析”标签 + 风险等级（低/中/高）+ 分析时间 + “查看依据”按钮；一行四格数值（粗估两项带 `范围 low–high`，`nh3` 带 `extra_text`）；一行结论 + 建议。
  - **单屏约束**：面板总高不超过约 150px，并把它加进 `command-viewport.css` 第 22 行的最低高度计算；高 ≤ 850 的断点下隐藏结论行（结论只在弹窗里看），保证地图不低于现有 `--command-map-min`。不改地图和现有面板的规则。
  - 颜色只用现有 `--sc-*`/`--pc-*` 变量：标签用 `--sc-info`，低/中/高分别用 `--sc-ok-ink`、`--sc-warn-ink`、`--sc-crit-ink` 及对应 `-weak` 底色；深浅主题都要可读。
  - 弹窗：在 `CommandScreen.tsx` 153–161 行的共用 `ScreenDetailDialog` 里加 `detail === 'water'` 分支渲染 `WaterAnalysisDetail`：结果表（项目/数值/范围/可靠程度，另加一行“有毒氨占比”取 `fraction_text`、可靠程度“较准”）、今天有毒氨占比柱状图（`fraction_hours`，纯 div 柱，带 `role="img"` 和文字说明）、用到的读数、三条“怎么算的”、`limitation`。
  - “怎么算的”固定三句：`夜里溶氧掉得快慢，反映塘里每天新产生多少氨氮；白天溶氧涨多少，反映藻类吃掉多少。`、`有毒氨占比和警戒线由 pH、水温直接算出，按《渔业水质标准》非离子氨 0.02 mg/L 换算。`、`盐度能减轻亚硝酸盐毒性。`
- [ ] **Step 4:** 同一条 vitest 命令通过；`npm run typecheck` 通过；`npm run build:api` 通过。
- [ ] **Step 5:** 起本地预览（真实组件 + 合成接口，做法同以往大屏任务），在 1920×1080、1366×768 两个尺寸、深浅两个主题下截图，存到 `.local/ai-water-analysis-20261128/screens/`，确认无纵向溢出、地图没有被挤掉。**截图交给用户确认摆放后才算完成。**
- [ ] **Step 6:** 提交 `feat(ai-water): 大屏 AI 水质分析面板与依据弹窗`。

### Task 8: 联调与收尾

**Files:**
- Modify: `docs/README.md`（登记部署文档）、`plan.md`（追加本功能进度）

- [ ] **Step 1:** 合并各任务分支后，在测试库里造一口有水温/pH/溶氧通道和 4 天读数的塘（可用 Task 1 的夹具数据灌入），用运行角色执行 `.venv/bin/python -m huahai_iot_farm.water_analysis --company-id <测试公司> --interval-seconds 600 --execute --once`，确认表里出现一行 `OK`，再用同一公司成员身份查 `farm.pond_water_analysis_read` 能读到。
- [ ] **Step 2:** 跑本功能相关的全部测试：`.venv/bin/python -m pytest tests/farm/test_water_analysis_model.py tests/farm/test_water_analysis_postgres.py tests/farm/test_water_analysis.py tests/farm/test_water_analysis_deploy.py tests/farm/test_water_analysis_api.py tests/farm/test_market_export.py tests/farm/test_market_export_postgres.py tests/admin/test_screen_ponds.py -q`；`admin-web` 下 `npm test`。全量 `tests/farm` 在这里跑一次。
- [ ] **Step 3:** 终审（`opus` + `xhigh`）：对照设计稿的“反目标”逐条检查（没有写遥测、没有占用 41207/41208、依据页有“不是探头实测”、农贸市场键可选、没动共用文件）。
- [ ] **Step 4:** 更新 `docs/README.md`、`plan.md`；提交 `docs(ai-water): 联调记录与文档同步`。
- [ ] **Step 5:** 向用户报告：本地完成、未部署；列出上线步骤（部署文档）和需要用户放行的每一步。上线前向“锦鲤养殖数据通道与冠军识别模型”“寄生虫病毒知识库图片和用药”两个会话确认线上当时的提交号并先合并。
