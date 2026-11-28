# 氨氮、亚硝酸盐 AI 分析（小程序）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 小程序塘口详情页在读数卡片下方显示“AI 水质分析”卡片，点“查看依据”进入依据页。

**Architecture:** 一个新的服务文件负责请求和把接口结果整理成页面直接可用的数据（纯函数，可单测）；塘口页并发多发一个请求并渲染卡片；依据页是一个新页面，自己再取一次数。老版本小程序不调用新接口，不受影响。

**Tech Stack:** 微信原生小程序（WXML/WXSS/JS），`node:test`。

**Spec:** 物联网平台仓库 `docs/AI_WATER_ANALYSIS_DESIGN_20261128.md` 第 6.3、6.6、7 节；接口返回结构见 `docs/plans/AI_WATER_ANALYSIS_PLAN_20261128.md` 的“结果结构 v1”。样稿：<https://claude.ai/artifact/6fg9uancrnXZ7mjUYeLamF>（小程序两张）。

**工作目录与基线（已与锦鲤会话确认）：** 小程序仓库，从 `claude/mini-koi` 的 `9d60430` 新开：在 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126` 里执行 `git worktree add ../huahai-iot-miniapp-ai-water-20261128 -b claude/mini-ai-water 9d60430`。做完后分支交给“锦鲤养殖数据通道与冠军识别模型”会话合并并上传。“寄生虫病毒知识库图片和用药”会话的 `claude/mini-pathogen` 也基于同一提交、也会在 `app.json` 加页面，合并时那一处手动合。

**执行方式（用户已固定）：** 写代码 `opus` + `medium`；审查 `opus` + `high`；终审 `opus` + `xhigh`。两个任务顺序做。

## Global Constraints

- 界面文字用“AI 分析”，**不出现“估算”二字**。
- 只在塘口详情页显示；首页多塘列表不显示。
- 显示条件：`unit.unit_type === 'POND'` 且有 `iot.telemetry.read` 权限，且接口返回的 `water_analysis` 不为 null。
- 请求路径不带 `/organizations/`（`services/api.js` 自动加前缀）：`/units/{unit_id}/water-analysis`。
- 数值显示直接用接口给的 `value_text`、`low_text`、`high_text`、`extra_text`、`fraction_text`，不在小程序里再取整。
- 依据页底部必须显示接口返回的 `limitation` 整句。
- AI 分析不接入小程序的提醒、订阅消息。
- 不改 `pages/unit` 以外的现有页面，不改 `components/unit-summary`。
- 上传、设体验版、提审、发布都要用户单独授权；版本号在本机的 `miniprogram/config.js`（不入库）。
- 提交：一个任务一次提交，`feat(miniapp/ai-water): …` 风格，只 `git add` 具体文件，结尾带 `Co-Authored-By` 行。

## Review Focus

1. 后端还没上线新接口（返回 404）或网络失败 → 塘口页其余内容照常显示，AI 分析卡片不出现，不弹错误。测试在 Task 1。
2. 接口返回 `NO_DATA`（探头断线）→ 卡片显示各项 `—` 和“暂无分析”，不显示风险等级。测试在 Task 1。
3. 用户在请求返回前切走或换了塘 → 旧结果不写进页面（沿用页面现有的 `sequence`/`active()` 守卫）。测试在 Task 1。
4. 没有 `iot.telemetry.read` 权限或不是塘 → 不发请求。测试在 Task 1。
5. 接口返回的结构不认识（缺 `items`、`status` 不是两种之一）→ 当作没有分析，不报错。测试在 Task 1。

---

### Task 1: 服务与塘口页卡片

**Files:**
- Create: `miniprogram/services/water-analysis.js`
- Modify: `miniprogram/pages/unit/index.js`、`index.wxml`、`index.wxss`
- Test: `tests/water-analysis.test.js`

**Interfaces:**
- Produces（`services/water-analysis.js`）：
  - `read(f, unitId)`：`f.api.get('/units/' + encodeURIComponent(unitId) + '/water-analysis')`，返回接口原始对象。
  - `analysisView(raw)`：入参是接口返回的 `water_analysis`。结构不认识或为 null → `null`。否则返回：
    ```
    { ok: 布尔（status === 'OK'）,
      levelText: '低' | '中' | '高' | ''，levelClass: 'is-low' | 'is-medium' | 'is-high' | '',
      cells:  [{ key, label, valueText（NO_DATA 时为 '—'）, unit, note（'范围 0.1–0.4' | '暂无分析'） }]   只含 tan、no2,
      rows:   [{ label, text }]   只含 nh3（'0.013 mg/L（占氨氮 6.5%）'）和 tan_limit（'0.31 mg/L'），NO_DATA 时 text 为 '—',
      conclusion, advice（没有则为 ''）, analyzedText（'15:00 分析'，按本机时区 HH:mm）,
      detail: { table: [{ label, valueText, rangeText, gradeText（'粗估' | '较准'） }]（四个 item 之外再加一行 '有毒氨占比' 取 fraction_text、'较准'）,
                inputs: [{ label, text }], limitation } }
    ```
  - 页面 `data` 新增 `waterAnalysis`（`analysisView` 的结果或 null）。
  - 页面方法 `waterAnalysisDetail()`：`f.route('/pages/waterAnalysis/index' + f.query({ unit_id }))`。

- [ ] **Step 1: 写失败的测试**（`tests/water-analysis.test.js`；纯函数直接 `require`，页面部分用 `tests/page-harness.js` 的 `page(route, f, platform)`，搭法照现有页面测试）

```js
const OK = { status: 'OK', level: 'LOW', analyzed_at: '2026-11-27T07:00:00Z', fraction_text: '6.5%', conclusion: '结论', advice: '建议',
  limitation: '由水温、pH、溶氧推算，不是探头实测。', inputs: [{ label: '水温', value_text: '20.2 ℃', observed_at: '2026-11-27T07:00:00Z' }], fraction_hours: [],
  items: [
    { key: 'tan', label: '氨氮', unit: 'mg/L', grade: 'ROUGH', value_text: '0.2', low_text: '0.1', high_text: '0.4' },
    { key: 'no2', label: '亚硝酸盐', unit: 'mg/L', grade: 'ROUGH', value_text: '0.05', low_text: '0.01', high_text: '0.10' },
    { key: 'nh3', label: '有毒氨（非离子氨）', unit: 'mg/L', grade: 'ROUGH', value_text: '0.013', extra_text: '占氨氮 6.5%' },
    { key: 'tan_limit', label: '氨氮警戒线', unit: 'mg/L', grade: 'FIRM', value_text: '0.31' }] };
const NO_DATA = { status: 'NO_DATA', level: null, analyzed_at: '2026-11-28T02:35:00Z', limitation: OK.limitation, inputs: [], fraction_hours: [],
  items: OK.items.map(({ key, label, unit, grade }) => ({ key, label, unit, grade })) };

test('analysisView：正常', () => {
  const v = analysisView(OK);
  assert.equal(v.ok, true); assert.equal(v.levelText, '低'); assert.equal(v.levelClass, 'is-low');
  assert.deepEqual(v.cells.map(c => [c.label, c.valueText, c.note]), [['氨氮', '0.2', '范围 0.1–0.4'], ['亚硝酸盐', '0.05', '范围 0.01–0.10']]);
  assert.deepEqual(v.rows.map(r => r.text), ['0.013 mg/L（占氨氮 6.5%）', '0.31 mg/L']);
  assert.deepEqual(v.detail.table.map(r => r.gradeText), ['粗估', '粗估', '粗估', '较准', '较准']);
  assert.equal(JSON.stringify(v).includes('估算'), false);
});
test('analysisView：暂无分析与坏结构', () => {
  const v = analysisView(NO_DATA);
  assert.equal(v.ok, false); assert.equal(v.levelText, '');
  assert.deepEqual(v.cells.map(c => [c.valueText, c.note]), [['—', '暂无分析'], ['—', '暂无分析']]);
  for (const bad of [null, undefined, {}, { status: 'OK' }, { status: 'X', items: [] }]) assert.equal(analysisView(bad), null);
});
test('塘口页：有权限的塘才请求，结果写入 waterAnalysis', async () => { /* f.api.get 记录路径；断言请求过 /units/<id>/water-analysis，data.waterAnalysis.cells.length === 2 */ });
test('塘口页：接口 404 或失败时不显示卡片、不报错，其余数据照常', async () => { /* water-analysis 抛错；断言 data.waterAnalysis === null、data.error 为空、overviewUnit 仍在 */ });
test('塘口页：没有 iot.telemetry.read 或不是塘时不请求', async () => { /* 断言没有 water-analysis 路径的调用 */ });
test('塘口页：请求返回前页面已隐藏，结果不写入', async () => { /* 先 onHide 再让请求返回；断言 data.waterAnalysis 仍为 null */ });
```

- [ ] **Step 2:** 在 `miniprogram/` 下 `node --test --test-concurrency=1 ../tests/water-analysis.test.js`，预期失败。
- [ ] **Step 3: 实现**
  - `services/water-analysis.js`：按 Interfaces。
  - `pages/unit/index.js`：`data` 加 `waterAnalysis: null`；`reload` 里换塘清空的地方一并清掉；在调用 `loadOverview` 的同一处并发调 `loadWaterAnalysis(...)`，守卫和 `loadOverview` 相同（`active()`、`sequence`），任何错误都只把 `waterAnalysis` 置 null，不走 `deny()`/`inaccessible()`，不设 `error`。
  - `index.wxml`：第 16 行 `<unit-summary …/>` 之后、第 17 行之前插入卡片（`wx:if="{{waterAnalysis}}"`）：标题“AI 水质分析”+“AI 分析”小标签 + 风险等级；两格大数字（氨氮、亚硝酸盐，下面一行 `note`）；两行（有毒氨、氨氮警戒线）；结论与建议（`ok` 时）；底部一行分析时间 + “查看依据”按钮（`bindtap="waterAnalysisDetail"`，高度不小于 44px）。
  - `index.wxss`：只加本卡片用的类；颜色用 `app.wxss` 现有变量（`--info`/`--info-weak` 做“AI 分析”标签，`--ok`、`--warn-strong`、`--crit-strong` 及对应 `-weak` 做低/中/高）。
- [ ] **Step 4:** 同一条测试命令通过；`npm test`、`npm run check` 通过。
- [ ] **Step 5:** 提交 `feat(miniapp/ai-water): 塘口页 AI 水质分析卡片`。

### Task 2: 依据页

**Files:**
- Create: `miniprogram/pages/waterAnalysis/index.js`、`index.json`、`index.wxml`、`index.wxss`
- Modify: `miniprogram/app.json`（主包 `pages` 列表里加 `pages/waterAnalysis/index`）
- Test: `tests/water-analysis.test.js`（追加）

**Interfaces:**
- Consumes：Task 1 的 `read`、`analysisView`。
- Produces：页面 `pages/waterAnalysis/index`，参数 `unit_id`。`data`：`{ view, unitName, loading, error, offline }`。

- [ ] **Step 1: 写失败的测试**（追加）

```js
test('依据页：加载后显示结果表、用到的读数和限制说明', async () => { /* onLoad({unit_id}) + onShow；断言 data.view.detail.table.length === 5、data.view.detail.limitation 含“不是探头实测” */ });
test('依据页：没有分析时显示空状态', async () => { /* 接口返回 {water_analysis: null}；断言 data.view === null 且 data.error 为空 */ });
test('依据页：已在 app.json 登记且四个文件齐全', () => { /* 读 app.json 的 pages；fs.existsSync 四个文件 */ });
```

- [ ] **Step 2:** 同一条测试命令，预期新用例失败。
- [ ] **Step 3: 实现**
  - `index.js`：`f.requireCompany(this)`、读 `unit_id`、`onShow` 取数、`onHide` 作废旧请求，写法照 `pages/unit/index.js`；登录过期、无权限的处理沿用该页同名辅助函数的做法。
  - `index.wxml`：标题“AI 分析依据”+“AI 分析”标签 + 塘名与分析时间；“分析结果”卡片（每行：项目、范围、数值、可靠程度小标签）；“用到的读数”卡片；“怎么算的”卡片（三句，文字同平台计划 Task 7）；底部黄色提示条显示 `limitation`（用全局 `.warning`）。`view` 为 null 时用 `hh-empty` 显示“这口塘暂时没有 AI 分析”。
  - `index.json`：标题“AI 分析依据”。
- [ ] **Step 4:** `npm test`、`npm run check` 通过（`check` 会验证新路由四个文件齐全）。
- [ ] **Step 5:** 在微信开发者工具里打开本 worktree，指向已部署新接口的后端（或本地后端），截塘口页和依据页各一张，存到本 worktree 的 `.local/ai-water/`，**交给用户确认样子**。后端还没上线时，这一步改为：截“接口不存在时页面照常”的图，并把真数据截图留到后端上线后补。
- [ ] **Step 6:** 提交 `feat(miniapp/ai-water): AI 分析依据页`。

---

## 交接与上传（不是子代理任务；每一步要用户放行）

1. 通知“锦鲤养殖数据通道与冠军识别模型”会话：分支 `claude/mini-ai-water` 已完成，请合并进下一次上传的基线（`app.json` 的页面列表与病原知识库分支有相邻改动，手动合）。
2. 上传开发版、设体验版、提审、发布由用户决定并授权；上传前按 `docs/releases/0.3.13-rc.20261115.md` 的规则打标签、记录回执。
3. 小程序可以早于或晚于后端上线：后端没有新接口时卡片不出现。
