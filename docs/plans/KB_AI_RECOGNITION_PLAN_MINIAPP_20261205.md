# 病虫害知识库「AI 拍照识别」小程序 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 小程序知识页加「拍照识别」「识别记录」入口；新分包 `recognition/` 三页（发起 / 结果 / 记录）按三端接口约定完成上传、轮询、看结果、判对错、重新识别。

**Architecture:** 一个主包服务模块 `services/recognition.js` 包住接口约定（请求、Job 整理成页面数据、轮询间隔、判断答案校验），三个分包页面只做显示和交互；上传沿用 `services/files.js` 三步上传，新增 purpose `KB_RECOGNITION` 和“多张也强制原图”；不走离线队列。`scripts/verify.js` 扩展到分包页面。测试全部用按约定形状写的假接口返回，不依赖后端和 `config.js`。

**Tech Stack:** 原生微信小程序（`Page`、`wx.*`）、Node `node:test`（`.test.cjs`，`vm` 加载页面，假 `f` / `wx`）。

**Spec:** 平台仓库 `docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md`（重点 §3、§4、§5、§7.4）与 `docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md`（三端约定，字段 / 枚举 / 错误码以它为准）。

## Global Constraints

- 小程序工作目录 `huahai-iot-miniapp-kb-ai-recognition-20261205`，分支 `claude/mini-kb-ai-recognition`，基于 origin/main `6776e43`（上一上传标签 `v0.6.8-rc.20261203`）。并行任务各用自己的 worktree，**禁止 `git stash`**。
- 结果页最下方小字，逐字：`AI 识别结果仅供参考，请结合现场检查确认`（优先用 `GET /kb-recognition/config` 的 `disclaimer`，拿不到时用这句兜底）。
- 一次最多 **3** 张照片（`max_images`）；照片一律**原图**（`chooseMedia` 必须带 `sizeType: ['original']`，多张也一样）；上传 purpose `KB_RECOGNITION`，只收 `image/jpeg`、`image/png`，单张 ≤ `20,000,000` 字节。
- 识别**不走离线上传队列**（设计 §5-13）：没网就提示，照片留在页面上，可再点重试。
- 权限码只有两个：`kb_recognition.create`（发起、看自己的和能看的塘的记录）、`kb_recognition.review`（看全公司、判对错）。两个都没有的人：入口不显示，**不发任何识别接口请求**（`services/api.js:21` 对公司接口的 403 会调 `session.blockAuthorization()`，误发会锁住整个公司会话）。本地权限码**只用来决定要不要请求** `GET /kb-recognition/config`；配置读到后，`拍照识别`、`识别记录`、`全部`/`待判断` 筛选是否显示一律以 `config.caps`（约定 §3.1）为准，单条记录的按钮以 `job.caps` 为准。`api.js` 不改。
- 塘不存在或看不到：后端返回 404 `KB_RECOGNITION_UNIT_NOT_FOUND`（约定 §3.2），发起页提示 `这个塘现在看不到了，请重新选择` 并清空所选塘。
- 轮询（约定 §5）：前 60 秒每 1 秒、之后每 3 秒、满 180 秒停止并显示 `仍在识别，可稍后在识别记录里查看`；页面隐藏或卸载立即停止。
- 可能性只显示文字标签 `可能性较高` / `可能性中等` / `可能性较低`，**页面上不出现任何百分比或数字置信度**，即使接口多给了字段也不放进页面数据。
- 识别结果页不显示用药文字；用药看条目详情页（已有免责声明）。
- 界面文字一律中文；样式用现有令牌（`var(--sp-*)`、`var(--fs-*)`、`var(--accent*)`、`var(--line)`、`var(--muted)`、`var(--r-*)`），可点区域高度 ≥ 44px。
- 仓库公开，提交不得含密钥或 `config.js`；测试不得 `require('../config')`（worktree 里没有这个文件）。
- 本改动含 `scripts/verify.js`（属 L2，见 `docs/operations/release-tiers.md`），整个 PR 按 **L2**：合并前、上传前都要用户明确同意。`git push`、上传开发版 / 体验版 / 提审都要用户同意，本计划不执行。
- 测试只抓主要功能和安全；每个任务跑自己的测试，最后一个任务跑全量。

## 约定补充（2026-12-05 主代理，实现时一并做）

- `review.answer.type=NOT_IN_LIBRARY` 且 `name` 为 `null`（判“说对了”、AI 结果本来就是库里没有时，见约定 §3.6）→ 显示 `库里没有`，不带冒号和名称；`type=UNCLEAR` → 显示 `照片看不清`。在负责答案文字的任务里各加一条断言。
- 409 `COMMAND_PAYLOAD_CONFLICT`（同一个幂等编号、内容不同）→ 提示 `这次提交和上一次内容不一致，请重试`，并换一个新的幂等编号；加进错误文字对照表和它的测试。

- 等待中（`QUEUED`/`RUNNING`）的记录如果带 `message`（约定 §4：系统正自动换后备模型），在“识别中”文字下面显示这句话并继续轮询；`state` 从 `RUNNING` 回到 `QUEUED` 属正常，不要当成错误或停止轮询。在负责轮询/状态显示的任务里加一条断言。

## Review Focus

1. **离开页面后还在轮询**：结果页 `onHide` / `onUnload` 后定时器仍触发、继续请求或 `setData`。→ Task 5 测试 `离开页面后不再轮询`。
2. **旧轮询结果覆盖新记录**：点「重新识别」切到新记录，或 `onShow` 重新读取时，上一条记录在途的轮询响应写回页面。→ Task 5 测试 `重新识别后旧记录的迟到响应不写入页面`。
3. **压缩图混进来**：多选（count > 1）时没带 `sizeType: ['original']`，或发起页没用强制原图参数调用。→ Task 2 测试 `多张强制原图` + Task 4 测试 `发起页按剩余张数、强制原图选图`。
4. **没权限的人看到入口或发出会 403 的请求**：只读账号看到入口；本地有权限码但 `config.caps` 为 false 时仍显示入口（如平台账号 `caps.create=false`）；`config.caps.review=false` 的人在记录页发出 `scope=all`。→ Task 6 测试 `没有识别权限：不显示入口、不请求识别配置`、`入口按 config.caps 显示，不按本地权限码`、`caps.review=false：记录页没有全部/待判断，不发 scope=all`。
5. **点进已不存在的条目**：`detail_available=false` 的候选、或判错时选的条目已从知识库删掉。→ Task 5 测试 `条目已不在知识库时只显示名字、点了不跳转`。

---

## 任务总览与并行

| 任务 | 内容 | 改动文件（互不重叠） | 依赖 |
|---|---|---|---|
| T1 | 识别服务模块 + 测试夹具 | `services/recognition.js`、`tests/kb-recognition-fixtures.cjs`、`tests/kb-recognition-service.test.cjs` | 无 |
| T2 | 上传：强制原图 + `KB_RECOGNITION` | `services/files.js`、`tests/kb-recognition-files.test.cjs` | 无 |
| T3 | 分包骨架 + `verify.js` 检查分包 | `app.json`、`recognition/**`（骨架 + `common.wxss`）、`scripts/verify.js`、`tests/verify-subpackages.test.cjs` | 无 |
| T4 | 发起页 | `recognition/create/*`、`tests/kb-recognition-create.test.cjs` | T1 T2 T3 |
| T5 | 结果页（轮询、候选、判对错、重新识别） | `recognition/result/*`、`tests/kb-recognition-result.test.cjs` | T1 T3 |
| T6 | 记录页 + 知识页入口 | `recognition/records/*`、`pages/knowledge/index.{js,wxml,wxss}`、`tests/kb-recognition-records.test.cjs` | T1 T3 |
| T7 | 全量验证、文档、上传前清单 | `docs/README.md` | 全部 |

- 第一波 T1、T2、T3 并行；第二波 T4、T5、T6 并行（各写自己的目录；`app.json` 只由 T3 改）。
- 以下路径都相对 `miniprogram/`，测试和脚本相对仓库根目录。

---

### Task 1: 识别服务模块 `services/recognition.js`

**Files:**
- Create: `miniprogram/services/recognition.js`
- Create: `tests/kb-recognition-fixtures.cjs`（不是 `.test.cjs`，CI 不单独跑）
- Test: `tests/kb-recognition-service.test.cjs`

**Interfaces:**
- Consumes: `api.get(path)` / `api.post(path, body)`（`services/api.js`，返回 `data` 里的内容；错误带 `status`、`reason_code`）；`services/species-knowledge.js` 的 `fetch`、`listView`；`services/labels.js` 的 `displayError`。
- Produces（后续任务只用这些名字）：
  - 常量：`DISCLAIMER`（Global Constraints 原文）、`MAX_IMAGES = 3`、`NOTE_MAX = 200`、`NAME_MAX = 60`、`MAX_BYTES = 20000000`、`POLL_TIMEOUT_TEXT = '仍在识别，可稍后在识别记录里查看'`
  - `clock = { now(): number, later(fn, ms): id, cancel(id) }`（页面一律经它取时间和定时器，测试可替换）
  - `mayAsk(permissions) -> boolean`（有 `kb_recognition.create` 或 `kb_recognition.review` 才为 true；只用于决定要不要请求配置，不决定显示什么）
  - `getConfig(api) -> Promise<{ enabled, maxImages, species: [{key,name}], disclaimer, caps: { create: boolean, review: boolean } } | null>`（404 → `null`；`caps` 缺失或字段不是 `true` 时按 false）
  - `createJob(api, { clientJobId, speciesKey, assetIds, unitId, note }) -> Promise<Job>`（`unitId` 空、`note` 空串时不放进请求体）
  - `listJobs(api, { filter: 'mine'|'all'|'pending', cursor }) -> Promise<{ items: Job[], nextCursor: string|null }>`
  - `getJob(api, jobId)`、`retryJob(api, jobId, clientJobId)`、`reviewJob(api, jobId, { clientCommandId, verdict, answer })` → `Promise<Job>`
  - `isPending(job) -> boolean`（`QUEUED`、`RUNNING`）；`pollDelay(elapsedMs) -> number | null`
  - `jobView(job) -> JobView`、`listRowView(job) -> RowView`、`detailRoute(speciesKey, entryId) -> string`
  - `entryOptions(api, speciesKey) -> Promise<[{ entryId, name, sub }]>`
  - `buildAnswer({ type, speciesKey, entryId, name }) -> answer`（不合格时抛 `Error`，`message` 为中文提示）
  - `errorText(error) -> string`、`formatTime(iso) -> 'MM-DD HH:mm'`（按 UTC+8 固定换算，不依赖机器时区）
  - `JobView` 字段：`jobId speciesKey speciesName unitName note state stateLabel pending message createdText byText retryOf images:[{index,assetId}] outcome imageKindLabel candidates:[{key,speciesKey,entryId,name,latin,likelihoodLabel,reason,thumb,detailAvailable,route}] outcomeText noMatchReason review:{verdictText,answerText,whoText}|null caps:{retry,review}`
  - `RowView` 字段：`jobId title stateLabel summary createdText unitName byText reviewTag`

要点（实现者按此写，不另定）：
- 路径照约定 §3：`/kb-recognition/config`、`/kb-recognition-jobs`、`/kb-recognition-jobs/{id}`、`/{id}/retry`、`/{id}/reviews`，id 一律 `encodeURIComponent`。
- `listJobs` 的 filter → 查询参数：`mine` → `scope=mine`；`all` → `scope=all`；`pending` → `scope=all&state=SUCCEEDED&reviewed=no`；都带 `limit=20`，有 `cursor` 时带上。
- `pollDelay`：`< 60000` → `1000`；`< 180000` → `3000`；否则 `null`。
- `jobView` 只按白名单取字段；`likelihoodLabel` 取 `likelihood_label`，缺失时按 `HIGH/MEDIUM/LOW` → `可能性较高/可能性中等/可能性较低`，不认识的值丢掉该候选；未知 `state` → `stateLabel` 取接口给的或 `状态待核对`，`pending=false`。
- `outcomeText`：`NO_MATCH` → `库里没有匹配的`；`UNCLEAR` → `照片看不清或不像病害照片，建议重拍`；`imageKindLabel`：`PHONE_PHOTO` 手机照片 / `MICROSCOPE` 显微照片 / `UNKNOWN` 看不出。
- `review` 显示：`verdictText` 为 `说对了` / `说错了`；`answerText`：`ENTRY` → 条目名，`NOT_IN_LIBRARY` → `库里没有：{name}`，`UNCLEAR` → `照片看不清，判断不了`，CORRECT 无 answer → 空串；`whoText`：`PLATFORM` → `平台专家 {reviewer_name}`，否则 `{reviewer_name}`，后接 ` · {formatTime(reviewed_at)}`。
- `detailRoute`：`fish` → `/pages/knowledge/pathogen?id=…`；其他 → `/pages/knowledge/species?species=…&id=…`；`detail_available !== true` 的候选 `route=''`。
- `entryOptions`：`fish` → `api.get('/knowledge')` 第一页的 `pathogens.entries`（`sub` 为学名）；其他 → `speciesKnowledge.fetch` + `listView`。
- `buildAnswer`：`ENTRY` 需要 `speciesKey`、`entryId`；`NOT_IN_LIBRARY` 的 `name` 去首尾空格后 1～60 字，否则抛 `请填写名称（1～60 字）`；`UNCLEAR` → `{ type: 'UNCLEAR' }`。
- `errorText` 映射：`KB_RECOGNITION_DISABLED` → `AI 识别暂未开放`；`KB_RECOGNITION_UNIT_NOT_FOUND` → `这个塘现在看不到了，请重新选择`；`KB_RECOGNITION_SPECIES_INVALID` → `品种无效，请重新选择`；`KB_RECOGNITION_ASSET_INVALID` → `照片未通过校验，请重新选择照片`；`KB_RECOGNITION_NOTE_TOO_LONG` → `备注不能超过 200 字`；`KB_RECOGNITION_NOT_REVIEWABLE` → `这条记录还不能判断`；`KB_RECOGNITION_ANSWER_INVALID` → `所选答案无效，请重新选择`；`KB_RECOGNITION_PLATFORM_READONLY` → `平台账号只能查看和判断，不能发起识别`；`NETWORK_ERROR` → `网络不通，照片还在页面上，联网后再试`；其他 → `displayError(error)`。

- [ ] **Step 1: 写测试夹具** `tests/kb-recognition-fixtures.cjs`，导出：`job(overrides)`（逐字段照约定 §4 示例，`state:'SUCCEEDED'`、一个 `ich` 候选）、`pendingJob(id)`、`config(overrides)`（约定 §3.1 示例，含 `caps: { create: true, review: false }`）、`notFound()`、`httpError(status, reason_code)`、`flush()`、`mount(rel, f, wx)`（照 `tests/knowledge-species.test.cjs:73` 的 vm 加载法，路径相对 `miniprogram/`）、`fakeClock()`（`now` 可推进，`later` 记下回调，`fire()` 触发到期的回调，`pending()` 返回未触发数）、`harness({ permissions, authMode, routes })`（假 `f`：`session.snapshot/load`、`permissions`、`requireCompany`、`route`、`error`、`uuid`（递增 `id-1`…）、`api.get/post`（按 `routes` 表派发并记 `calls`）、`files.capture/upload/download`、`knowledgeMedia.load`、`words`；假 `wx`：`redirectTo`、`navigateTo`、`previewImage`、`showToast`、`showActionSheet`、`showModal`，都记录调用）。

- [ ] **Step 2: 写失败的测试** `tests/kb-recognition-service.test.cjs`

```js
test('轮询间隔：60 秒内 1 秒，之后 3 秒，满 180 秒停止', () => {
  assert.equal(r.pollDelay(0), 1000); assert.equal(r.pollDelay(59999), 1000)
  assert.equal(r.pollDelay(60000), 3000); assert.equal(r.pollDelay(179999), 3000)
  assert.equal(r.pollDelay(180000), null)
  assert.equal(r.POLL_TIMEOUT_TEXT, '仍在识别，可稍后在识别记录里查看')
  assert.equal(r.DISCLAIMER, 'AI 识别结果仅供参考，请结合现场检查确认')
})
test('本地权限码只决定要不要请求配置', () => {
  assert.equal(r.mayAsk({}), false); assert.equal(r.mayAsk({ 'iot.knowledge.read': true }), false)
  assert.equal(r.mayAsk({ 'kb_recognition.review': true }), true); assert.equal(r.mayAsk({ 'kb_recognition.create': true }), true)
})
test('配置里的 caps 以服务端为准，缺失或非 true 一律 false', async () => {
  assert.deepEqual((await r.getConfig(apiReturning(config({ caps: { create: false, review: true } })))).caps, { create: false, review: true })
  assert.deepEqual((await r.getConfig(apiReturning(config({ caps: undefined })))).caps, { create: false, review: false })
  assert.deepEqual((await r.getConfig(apiReturning(config({ caps: { create: 'yes', review: 1 } })))).caps, { create: false, review: false })
})
test('请求路径与请求体照约定', async () => {
  // createJob 不传空 unit_id / note；listJobs 三种筛选的查询串；id 做 URL 编码
  assert.deepEqual(posts[0], ['/kb-recognition-jobs', { client_job_id: 'c1', species_key: 'fish', asset_ids: ['a1', 'a2'] }])
  assert.deepEqual(gets, ['/kb-recognition-jobs?scope=mine&limit=20', '/kb-recognition-jobs?scope=all&limit=20',
    '/kb-recognition-jobs?scope=all&state=SUCCEEDED&reviewed=no&limit=20&cursor=n1'])
  assert.equal(await r.getConfig(apiThrowing(notFound())), null)
})
test('结果整理：只有文字可能性，没有百分比', () => {
  const v = r.jobView(job({ result: { ...job().result, candidates: [{ ...job().result.candidates[0], confidence: 0.92, score: '92%' }] } }))
  assert.deepEqual(Object.keys(v.candidates[0]).sort(), ['detailAvailable','entryId','key','latin','likelihoodLabel','name','reason','route','speciesKey','thumb'])
  assert.equal(v.candidates[0].likelihoodLabel, '可能性较高')
  assert.doesNotMatch(JSON.stringify(v), /%|0\.92/)
})
test('库里没有 / 看不清 / 失败 / 未知状态的显示', () => {
  assert.equal(r.jobView(job({ result: { outcome: 'NO_MATCH', image_kind: 'PHONE_PHOTO', candidates: [], no_match_reason: '不像库里任何一种' } })).outcomeText, '库里没有匹配的')
  assert.equal(r.jobView(job({ result: { outcome: 'UNCLEAR', image_kind: 'UNKNOWN', candidates: [], no_match_reason: '太模糊' } })).outcomeText, '照片看不清或不像病害照片，建议重拍')
  const failed = r.jobView(job({ state: 'UNKNOWN', state_label: '结果未知', message: '请重新识别', result: null }))
  assert.equal(failed.pending, false); assert.equal(failed.candidates.length, 0)
  assert.equal(r.jobView(job({ state: 'WEIRD', state_label: undefined, result: null })).stateLabel, '状态待核对')
})
test('条目跳转：鱼类走病原详情，其他走品种详情，不在库里不能点', () => {
  assert.equal(r.detailRoute('fish', 'ich'), '/pages/knowledge/pathogen?id=ich')
  assert.equal(r.detailRoute('lychee', 'litchi-downy-blight'), '/pages/knowledge/species?species=lychee&id=litchi-downy-blight')
  const gone = r.jobView(job({ result: { ...job().result, candidates: [{ ...job().result.candidates[0], detail_available: false }] } }))
  assert.equal(gone.candidates[0].route, '')
})
test('判错答案校验', () => {
  assert.deepEqual(r.buildAnswer({ type: 'ENTRY', speciesKey: 'fish', entryId: 'trichodina' }), { type: 'ENTRY', species_key: 'fish', entry_id: 'trichodina' })
  assert.deepEqual(r.buildAnswer({ type: 'NOT_IN_LIBRARY', name: '  白点 ' }), { type: 'NOT_IN_LIBRARY', name: '白点' })
  assert.throws(() => r.buildAnswer({ type: 'NOT_IN_LIBRARY', name: ' ' }), /请填写名称（1～60 字）/)
  assert.throws(() => r.buildAnswer({ type: 'NOT_IN_LIBRARY', name: 'a'.repeat(61) }), /1～60 字/)
  assert.deepEqual(r.buildAnswer({ type: 'UNCLEAR' }), { type: 'UNCLEAR' })
})
test('判断结果显示：平台专家优先显示来源', () => {
  const v = r.jobView(job())   // 约定示例：WRONG + 车轮虫 + 李四 + COMPANY
  assert.deepEqual(v.review, { verdictText: '说错了', answerText: '车轮虫', whoText: '李四 · 12-05 17:00' })
  assert.match(r.jobView(job({ review: { ...job().review, reviewer_origin: 'PLATFORM' } })).review.whoText, /^平台专家 李四/)
})
test('错误码转中文', () => {
  assert.equal(r.errorText(httpError(503, 'KB_RECOGNITION_DISABLED')), 'AI 识别暂未开放')
  assert.equal(r.errorText(httpError(409, 'KB_RECOGNITION_NOT_REVIEWABLE')), '这条记录还不能判断')
  assert.equal(r.errorText(httpError(404, 'KB_RECOGNITION_UNIT_NOT_FOUND')), '这个塘现在看不到了，请重新选择')
  assert.equal(r.errorText({ reason_code: 'NETWORK_ERROR' }), '网络不通，照片还在页面上，联网后再试')
})
```

- [ ] **Step 3: 跑测试确认失败** `node --test tests/kb-recognition-service.test.cjs` → FAIL（`Cannot find module '../miniprogram/services/recognition'`）
- [ ] **Step 4: 实现** `services/recognition.js`（上面 Interfaces 的签名；纯函数，不引用 `wx`，不 `require('../config')`）
- [ ] **Step 5: 跑测试** `node --test tests/kb-recognition-service.test.cjs` → 全过
- [ ] **Step 6: 提交** `feat(miniapp/recognition): 识别服务模块与测试夹具`

### Task 2: 上传支持强制原图与 `KB_RECOGNITION`

**Files:**
- Modify: `miniprogram/services/files.js`（`capture` 约 :79-82；`upload` 约 :148-160 的 kind 判断与 purpose 映射）
- Test: `tests/kb-recognition-files.test.cjs`（搭法照 `tests/pond-map-files.test.js` 的 `fixture()`）

**Interfaces:**
- Produces：
  - `capture(sourceType, mediaType, count, intent, options = {})`：`options.original === true` 或 `count === 1` 时 `chooseMedia` 带 `sizeType: ['original']`；其余行为不变。
  - `upload(file, 'kb_recognition') -> Promise<{ asset_id }>`：purpose `KB_RECOGNITION`；校验同基地图（文件归属当前账号与公司、读出字节数 = `file.size`），大小 1～`20000000`、`mime ∈ {image/jpeg, image/png}`，不合格抛 `识别照片仅支持20MB以内的JPEG或PNG原图`。

- [ ] **Step 1: 写失败的测试**

```js
test('多张强制原图', async () => {
  const h = fixture(); h.files.capture(['album'], ['image'], 3, null, { original: true })
  assert.equal(h.choose.count, 3); assert.deepEqual(h.choose.sizeType, ['original'])
})
test('其他功能多选不受影响', async () => {
  const h = fixture(); h.files.capture(['album'], ['image'], 3)
  assert.equal('sizeType' in h.choose, false)
})
test('识别照片上传用 KB_RECOGNITION 三步上传', async () => {
  const h = fixture(); const result = await h.files.upload(h.file, 'kb_recognition')
  assert.deepEqual(result, { asset_id: 'asset' })
  assert.equal(h.posts[0].path, '/media/upload-tickets'); assert.equal(h.posts[0].body.purpose, 'KB_RECOGNITION')
  assert.equal(h.posts[0].body.sha256, crypto.createHash('sha256').update(source).digest('hex'))
  assert.equal(h.puts.length, 1); assert.equal(h.posts[1].path, '/media/asset/complete')
})
test('超过 20MB、不是 JPEG/PNG、别的公司的文件都不上传', async () => {
  for (const bad of [{ size: 20000001 }, { mime: 'image/webp' }, { owner_organization_id: 'company-b' }]) {
    const h = fixture(); await assert.rejects(h.files.upload({ ...h.file, ...bad }, 'kb_recognition')); assert.equal(h.posts.length, 0)
  }
})
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/kb-recognition-files.test.cjs`
- [ ] **Step 3: 实现**（只加参数和分支；不改 API 基址、鉴权头和其他 kind 的行为）
- [ ] **Step 4: 跑测试** `node --test tests/kb-recognition-files.test.cjs tests/pond-map-files.test.js tests/koi-fish-video-service.test.cjs tests/insurer-files.test.cjs` → 全过
- [ ] **Step 5: 提交** `feat(miniapp/files): 识别照片多张强制原图与 KB_RECOGNITION 上传`

### Task 3: 分包骨架与 `verify.js` 检查分包页面

**Files:**
- Modify: `miniprogram/app.json`（`subPackages` 末尾加 `{ "root": "recognition", "pages": ["create/index", "result/index", "records/index"] }`）
- Create: `miniprogram/recognition/{create,result,records}/index.{js,json,wxml,wxss}`（骨架：`Page({ data: {} })`；json 标题分别为 `拍照识别`、`识别结果`、`识别记录`，`usingComponents: {}`；wxml 一个 `<view class="screen"></view>`；wxss 只有 `@import "../common.wxss";`）
- Create: `miniprogram/recognition/common.wxss`（三页共用：照片条 `.rec-photos`、照片格 `.rec-photo`（160rpx 方块，圆角 `var(--r-sm)`）、选择按钮 `.rec-chip`（高 44px）、小字 `.rec-footnote`（`var(--fs-13)`、`var(--muted)`、居中）、卡片 `.rec-card`、可能性标签 `.rec-likelihood-HIGH/MEDIUM/LOW`）
- Modify: `scripts/verify.js`
- Test: `tests/verify-subpackages.test.cjs`

**Interfaces:**
- Produces：`verify.js` 的检查页面集合 = `app.pages` ∪ 每个 `subPackages[i].root + '/' + page`；四件套存在检查、事件处理函数检查都覆盖分包页面；可用环境变量 `VERIFY_MINIPROGRAM_ROOT` 指定小程序目录（只给测试用）；输出里的 `routes` 计数为两者之和。

- [ ] **Step 1: 写失败的测试**（在临时目录造一个最小小程序：一个主包页、一个分包页，`spawnSync(process.execPath, ['scripts/verify.js'], { env: { ...process.env, VERIFY_MINIPROGRAM_ROOT: dir } })`）

```js
test('分包页面缺 wxss 时失败', () => {
  const r = run(fixture({ dropSubWxss: true }))
  assert.notEqual(r.status, 0); assert.match(r.stderr, /recognition\/create\/index missing wxss/)
})
test('分包页面绑定了不存在的处理函数时失败', () => {
  const r = run(fixture({ subWxml: '<view bindtap="nothere"></view>' }))
  assert.notEqual(r.status, 0); assert.match(r.stderr, /missing handler nothere/)
})
test('主包与分包都齐全时通过，并计入分包路由', () => {
  const r = run(fixture({})); assert.equal(r.status, 0, r.stderr); assert.match(r.stdout, /2 routes/)
})
test('真实小程序目录通过（含新分包 recognition）', () => {
  const r = spawnSync(process.execPath, ['scripts/verify.js'], { encoding: 'utf8' }); assert.equal(r.status, 0, r.stderr)
  const app = JSON.parse(fs.readFileSync('miniprogram/app.json', 'utf8'))
  assert.deepEqual(app.subPackages.find(p => p.root === 'recognition').pages, ['create/index', 'result/index', 'records/index'])
})
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/verify-subpackages.test.cjs`
- [ ] **Step 3: 实现**：`verify.js` 加 `VERIFY_MINIPROGRAM_ROOT`、合并分包路由；加 `app.json` 分包与骨架文件。（已用临时脚本核对：现有 24 个分包页面在扩展后的检查下全部通过；若实施时出现现有页面失败，停下报告主代理，不顺手改别的页面。）
- [ ] **Step 4: 跑测试** `node --test tests/verify-subpackages.test.cjs tests/knowledge-species.test.cjs` → 全过；`node scripts/verify.js` → `PASS`
- [ ] **Step 5: 提交** `build(miniapp): 新分包 recognition 骨架，verify 检查分包页面`（提交说明里写明本提交属 L2）

### Task 4: 发起页 `recognition/create`

**Files:**
- Modify: `miniprogram/recognition/create/index.{js,json,wxml,wxss}`
- Test: `tests/kb-recognition-create.test.cjs`

**Interfaces:**
- Consumes: T1 `mayAsk`、`getConfig`（含 `caps`）、`createJob`、`errorText`、`MAX_IMAGES`、`NOTE_MAX`；T2 `f.files.capture(..., { original: true })`、`f.files.upload(file, 'kb_recognition')`；`f.session.load('bootstrap', {}).units`（`unit_id`、`name`）；`f.words().unit`（“塘”/“鱼池”）；`f.uuid()`。
- Produces：路由 `/recognition/create/index?species={key}`；成功后 `wx.redirectTo({ url: '/recognition/result/index?id={job_id}' })`。
- 页面数据：`{ denied, disabled, loading, error, speciesOptions:[{key,name}], speciesIndex, unitOptions:[{unit_id,name}], unitIndex, unitWord, note, files:[{local_path,size,mime,client_asset_id,complete_command_id,owner_user_id,owner_organization_id,asset_id?}], busy, selecting, progress }`

界面（从上到下）：
1. 品种：一排可点选项（`config.species` 的名字，进入时选中 `?species=`，不在清单里选第一个）。
2. 照片：已选照片方块（点开大图 `wx.previewImage`，右上角 `删除`）；不满 3 张时两个按钮 `拍照`、`从相册选`；下方小字 `最多 3 张，按原图上传；显微照片对准目镜拍清楚`。
3. `关联{塘}（可不填）`：picker，第一项 `不关联`，其余来自 `bootstrap.units`。
4. `备注（可不填）`：textarea `maxlength=200`，右下 `{n}/200`，占位 `比如：3 号塘，今早死了 20 条`。
5. 主按钮 `开始识别`（`busy` 时显示 `progress`：`正在上传第 {i}/{n} 张…` → `正在提交识别…`）。
- 关着时（`config.enabled=false` 或 `config` 为 null）：整页显示 `AI 识别暂未开放`，不显示选图和按钮。`mayAsk` 为 false（不请求配置）或 `config.caps.create=false`：`当前账号没有 AI 识别权限，请联系公司负责人。`
- 建任务返回 404 `KB_RECOGNITION_UNIT_NOT_FOUND`：错误行显示 `这个塘现在看不到了，请重新选择`，`unitIndex` 回到 0（`不关联`），照片和已拿到的 `asset_id` 保留，`client_job_id` 清掉（请求内容变了）。
- 错误：没选照片点开始 → `请先拍照或选择照片`；其他按 `errorText`。

要点：
- 选图：`count = 3 - files.length`，`f.files.capture([source], ['image'], count, null, { original: true })`；返回多于剩余张数时只取前几张；用户取消（`errMsg` 含 `cancel`）不报错。
- 提交：按顺序逐张上传，已拿到 `asset_id` 的照片再次提交时不重传；`client_job_id` 在第一次提交时生成并保存在页面上，失败后再点沿用同一个；改了照片、品种、塘或备注后清掉。`busy` 时再点不发请求。
- 账号或公司切换（`session.snapshot().generation` 变化）后，迟到的上传 / 建任务结果不写页面、不跳转。

- [ ] **Step 1: 写失败的测试**

```js
test('发起页按剩余张数、强制原图选图', async () => {
  const p = await open({ species: 'lychee' }); assert.equal(p.data.speciesOptions[p.data.speciesIndex].key, 'lychee')
  h.captureReturns(2); await p.choose(tap('source', 'camera'))
  assert.deepEqual(h.captures[0], [['camera'], ['image'], 3, null, { original: true }])
  h.captureReturns(3); await p.choose(tap('source', 'album'))
  assert.deepEqual(h.captures[1].slice(2), [1, null, { original: true }]); assert.equal(p.data.files.length, 3)
})
test('品种不在清单里时选第一个；关闭时显示暂未开放', async () => {
  assert.equal((await open({ species: 'koi' })).data.speciesIndex, 0)
  const off = await open({ config: config({ enabled: false }) }); assert.equal(off.data.disabled, true)
})
test('提交：上传、建任务、跳到结果页；请求体照约定', async () => {
  // 选 2 张、关联第 1 口塘、备注“死了 20 条”
  assert.deepEqual(h.uploads.map(u => u[1]), ['kb_recognition', 'kb_recognition'])
  assert.deepEqual(h.posts.at(-1), ['/kb-recognition-jobs', { client_job_id: 'id-1', species_key: 'fish', asset_ids: ['asset-1', 'asset-2'], unit_id: 'unit-1', note: '死了 20 条' }])
  assert.deepEqual(h.redirects, ['/recognition/result/index?id=job-new'])
})
test('没网时照片留在页面，再点不重传已上传的照片、沿用同一个 client_job_id', async () => {
  h.failCreateOnce(Object.assign(new Error('x'), { reason_code: 'NETWORK_ERROR' })); await p.submit()
  assert.equal(p.data.error, '网络不通，照片还在页面上，联网后再试'); assert.equal(p.data.files.length, 2)
  await p.submit()
  assert.equal(h.uploads.length, 2); assert.equal(h.posts.at(-1)[1].client_job_id, h.posts.at(-2)[1].client_job_id)
})
test('所选塘看不到了：提示并清空所选塘，照片保留', async () => {
  h.failCreateOnce(httpError(404, 'KB_RECOGNITION_UNIT_NOT_FOUND')); await p.submit()
  assert.equal(p.data.error, '这个塘现在看不到了，请重新选择'); assert.equal(p.data.unitIndex, 0); assert.equal(p.data.files.length, 2)
  assert.deepEqual(h.redirects, [])
})
test('config.caps.create=false 时不显示选图和开始识别', async () => {
  const q = await open({ config: config({ caps: { create: false, review: true } }) }); assert.equal(q.data.denied, true)
})
test('连点只提交一次；备注超过 200 字不提交', async () => {
  await Promise.all([p.submit(), p.submit()]); assert.equal(h.posts.filter(x => x[0] === '/kb-recognition-jobs').length, 1)
  q.inputNote({ detail: { value: 'a'.repeat(201) } }); await q.submit(); assert.equal(q.data.error, '备注不能超过 200 字')
})
test('切换公司后迟到的结果不跳转', async () => { /* 上传挂起 → generation+1 → 放行 → redirects 为空 */ })
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/kb-recognition-create.test.cjs`
- [ ] **Step 3: 实现** 页面方法：`onLoad(query)`、`onShow()`、`onHide()`、`onUnload()`、`selectSpecies(e)`、`choose(e)`、`removePhoto(e)`、`previewPhoto(e)`、`unitChange(e)`、`inputNote(e)`、`submit()`
- [ ] **Step 4: 跑测试** `node --test tests/kb-recognition-create.test.cjs` → 全过；`node scripts/verify.js` → `PASS`
- [ ] **Step 5: 提交** `feat(miniapp/recognition): 发起识别页`

### Task 5: 结果页 `recognition/result`

**Files:**
- Modify: `miniprogram/recognition/result/index.{js,json,wxml,wxss}`
- Test: `tests/kb-recognition-result.test.cjs`

**Interfaces:**
- Consumes: T1 `getJob`、`retryJob`、`reviewJob`、`getConfig`、`jobView`、`isPending`、`pollDelay`、`clock`、`entryOptions`、`buildAnswer`、`errorText`、`DISCLAIMER`、`POLL_TIMEOUT_TEXT`；`f.files.download(assetId, { scope, active })`；`f.knowledgeMedia.load(thumb, scope)`；`f.route(url)`。
- Produces：路由 `/recognition/result/index?id={job_id}`。
- 页面数据：`{ loading, error, denied, job: JobView|null, photos:[{index,url,failed}], thumbs:{[candidateKey]:url}, pollNotice, disclaimer, retrying, reviewing, speciesOptions:[{key,name}], panel:{ open, type:'ENTRY'|'NOT_IN_LIBRARY'|'UNCLEAR', speciesKey, entries:[{entryId,name,sub}], entriesLoading, entriesError, entryId, name } }`

界面（从上到下）：
1. 一行：`{品种} · {塘名}` 与 `{时间}`；有备注显示 `备注：{note}`；不是自己发起的显示 `{姓名} 拍的`。
2. 照片条（1～3 张缩略图，点开 `wx.previewImage` 看原图，`urls` 为已下载的本机路径；下载失败显示 `照片暂不能显示`）。
3. 状态：识别中显示 `{state_label}…` 与 `一般几秒到十几秒`；超时显示 `仍在识别，可稍后在识别记录里查看` 和按钮 `刷新`。
4. 已完成：`照片类型：{imageKindLabel}`；候选卡片（条目首图缩略图、名称 + 学名、可能性标签、看到的特征）；能点的带箭头，`detail_available=false` 的显示 `该条目已不在知识库`；或 `库里没有匹配的` / `照片看不清或不像病害照片，建议重拍` + `no_match_reason`。
5. 失败 / 未知 / 无效：`{state_label}` + `{message}`。
6. `caps.retry` 且不在识别中：按钮 `重新识别`。
7. `caps.review`：`已判断：{verdictText} {answerText}（{whoText}）`（没判过显示 `还没有人判断`），两个按钮 `说对了`、`说错了`；说错了展开面板：三个选项 `选知识库里的条目` / `库里没有` / `看不清，判断不了`；选条目时上面一排品种（`config.species`，默认本条品种）、下面条目列表；库里没有时输入框占位 `填写名称（1～60 字）`；按钮 `提交判断`、`取消`。
8. 最下方小字：`config.disclaimer`（兜底 `DISCLAIMER`），任何状态都显示；下面一个链接 `查看识别记录`（`/recognition/records/index`）。

要点：
- 轮询：拿到 `pending` 的记录就开始，`pollScope = { jobId, generation, sequence, startedAt: clock.now() }`；每次用 `pollDelay(clock.now() - startedAt)` 定下一次，`null` 时停并设 `pollNotice = POLL_TIMEOUT_TEXT`；响应回来先核对 `pollScope` 未变、页面未隐藏、`job_id` 一致，否则丢弃。终态时停止并补下载照片 / 缩略图。`onHide`、`onUnload` 调 `stopPoll()`（`clock.cancel` + 清 `pollScope`）；`onShow` 重新读取并按需重开轮询（新的 180 秒窗口）。
- 说对了：`CANDIDATES` 且候选多于 1 个时，用 `wx.showActionSheet` 列候选名（第一个为默认）问 `是哪一个？`，带 `answer: { type:'ENTRY', species_key, entry_id }`；只有 1 个候选或 `NO_MATCH`/`UNCLEAR` 时不带 `answer`。`client_command_id` 每次判断生成一个，失败重试沿用。
- 判断成功用返回的 Job 刷新页面；`409/422` 按 `errorText` 显示在面板上。
- 重新识别：`retryJob` 成功后在本页切到新记录（`this.jobId = 新 job_id`），清掉旧照片之外的结果并重开轮询；旧记录的在途请求一律丢弃。
- 照片与缩略图下载按 `scope` + `sequence` 校验，过期结果不写页面。

- [ ] **Step 1: 写失败的测试**

```js
test('识别中按 1 秒、3 秒轮询，满 180 秒停止并提示', async () => {
  const p = await open('job-1', [pendingJob('job-1')])            // 每次 get 都返回识别中
  clock.advance(1000); clock.fire(); await flush(); assert.equal(h.getCount('/kb-recognition-jobs/job-1'), 2)
  clock.advance(59000); clock.fireAll(); await flush(); assert.equal(clock.lastDelay(), 3000)
  clock.advance(121000); clock.fireAll(); await flush()
  assert.equal(p.data.pollNotice, '仍在识别，可稍后在识别记录里查看'); assert.equal(clock.pending(), 0)
})
test('离开页面后不再轮询', async () => {
  const p = await open('job-1', [pendingJob('job-1')]); p.onUnload()
  const before = h.calls.length; clock.advance(5000); clock.fireAll(); await flush()
  assert.equal(h.calls.length, before); assert.equal(clock.pending(), 0)
})
test('重新识别后旧记录的迟到响应不写入页面', async () => {
  const slow = deferred(); h.on('/kb-recognition-jobs/job-1', () => slow.promise)
  const p = await open('job-1'); clock.fire()                     // job-1 的轮询挂起
  h.on('/kb-recognition-jobs/job-1/retry', () => pendingJob('job-2')); await p.retry(); await flush()
  slow.resolve(job({ job_id: 'job-1' })); await flush()
  assert.equal(p.data.job.jobId, 'job-2'); assert.equal(p.data.job.pending, true)
})
test('完成后显示候选、可能性文字和免责声明；点候选进条目详情', async () => {
  const p = await open('job-1', [job({ review: null })])
  assert.equal(p.data.job.candidates[0].likelihoodLabel, '可能性较高'); assert.equal(p.data.disclaimer, 'AI 识别结果仅供参考，请结合现场检查确认')
  p.openCandidate(tap('key', 'fish:ich')); assert.deepEqual(h.routes, ['/pages/knowledge/pathogen?id=ich'])
  assert.doesNotMatch(fs.readFileSync(path.join(ROOT, 'recognition/result/index.wxml'), 'utf8'), /%/)
})
test('条目已不在知识库时只显示名字、点了不跳转', async () => {
  const p = await open('job-1', [job({ result: { ...job().result, candidates: [{ ...job().result.candidates[0], detail_available: false }] } })])
  p.openCandidate(tap('key', 'fish:ich')); assert.deepEqual(h.routes, [])
})
test('照片可点开大图', async () => {
  const p = await open('job-1', [job()]); await flush(); p.previewPhoto(tap('index', 1))
  assert.deepEqual(h.previews[0], { current: '/tmp/asset-1', urls: ['/tmp/asset-1'] })
})
test('说错了：选别的品种的条目提交；库里没有要填名称', async () => {
  // 打开面板 → 选 lychee → 选 litchi-downy-blight → 提交
  assert.deepEqual(h.posts.at(-1), ['/kb-recognition-jobs/job-1/reviews', { client_command_id: 'id-1', verdict: 'WRONG', answer: { type: 'ENTRY', species_key: 'lychee', entry_id: 'litchi-downy-blight' } }])
  p.pickType(tap('type', 'NOT_IN_LIBRARY')); await p.submitReview(); assert.equal(p.data.panel.error, '请填写名称（1～60 字）')
})
test('说对了：多个候选时问是哪一个；看不清的结果不带答案', async () => { /* showActionSheet 选第 2 个 → answer 为第二候选；UNCLEAR → body 无 answer */ })
test('没有判断权限或记录未完成时不显示判断按钮；caps.retry=false 不显示重新识别', async () => { /* caps 全 false → wxml 条件字段为 false */ })
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/kb-recognition-result.test.cjs`
- [ ] **Step 3: 实现** 页面方法：`onLoad(query)`、`onShow()`、`onHide()`、`onUnload()`、`reload()`、`startPoll(job)`、`stopPoll()`、`pollOnce()`、`previewPhoto(e)`、`openCandidate(e)`、`retry()`、`markCorrect()`、`openWrong()`、`pickType(e)`、`pickSpecies(e)`、`pickEntry(e)`、`inputName(e)`、`submitReview()`、`closePanel()`、`openRecords()`
- [ ] **Step 4: 跑测试** `node --test tests/kb-recognition-result.test.cjs` → 全过；`node scripts/verify.js` → `PASS`
- [ ] **Step 5: 提交** `feat(miniapp/recognition): 识别结果页（轮询、候选、判对错、重新识别）`

### Task 6: 记录页 `recognition/records` 与知识页入口

**Files:**
- Modify: `miniprogram/recognition/records/index.{js,json,wxml,wxss}`
- Modify: `miniprogram/pages/knowledge/index.js`（`data` 加 `recognition`，`reload` 里读配置，加两个方法）、`index.wxml`（品种横栏下方一行）、`index.wxss`
- Test: `tests/kb-recognition-records.test.cjs`

**Interfaces:**
- Consumes: T1 `mayAsk`、`getConfig`（含 `caps`）、`listJobs`、`listRowView`、`errorText`。
- Produces：路由 `/recognition/records/index`；知识页 `data.recognition = { show, canCreate, canList, open }`，方法 `openRecognitionCreate()`（跳 `/recognition/create/index?species={当前品种}`）、`openRecognitionRecords()`。
- 记录页数据：`{ denied, canReview, filter: 'mine'|'all'|'pending', items: RowView[], cursor, hasMore, loading, loadingMore, error }`

知识页入口（“病害与用药”页签里，品种横栏下方、搜索框上方）：两个并排按钮 `拍照识别`、`识别记录`，高 48px。
- `mayAsk(f.permissions())` 为 true 才请求 `/kb-recognition/config`；为 false → 不请求、不显示。配置 404 或读取失败 → 不显示这一行，知识页其余照常。
- 配置读到后只看 `config.caps`：`canCreate = caps.create`，`canList = caps.create || caps.review`，`show = canCreate || canList`。`拍照识别` 只在 `canCreate` 时显示；`enabled=false` 时显示为 `拍照识别（暂未开放）`，点了 `wx.showToast({ title: 'AI 识别暂未开放', icon: 'none' })`。`识别记录` 在 `canList` 时显示（关着时记录仍可看）。
- 配置请求与 `/knowledge` 同时发，用页面已有的 `active()` 判断丢弃迟到结果；不改现有知识页其他行为（现有 `tests/knowledge-species.test.cjs` 不改断言即通过）。

记录页（从上到下）：
1. 筛选：`我的`；`config.caps.review=true` 时多 `全部`、`待判断`（`待判断` = 已完成且没人判断过）。记录页进入时先按 `mayAsk` 决定是否读配置（false → 显示 `当前账号没有 AI 识别权限，请联系公司负责人。`，不发请求）；`canReview = config.caps.review`；配置读不到时只给 `我的`。
2. 列表行：第一行 `{品种} · {state_label}`，第二行摘要（第一候选名 / `库里没有匹配的` / `照片看不清` / `message`），第三行 `{时间} · {塘名} · {姓名}`（自己发起的不显示姓名），右侧标签 `已判断` 或 `待判断`（仅已完成的记录）；点行进结果页。
3. `加载更多`（有 `next_cursor` 时）；空状态 `还没有识别记录`；错误显示 `errorText` + `重新读取`。
- `onShow` 每次重读第一页（从结果页回来能看到最新状态）；切换筛选时丢弃上一筛选的迟到结果。

- [ ] **Step 1: 写失败的测试**

```js
test('没有识别权限：不显示入口、不请求识别配置', async () => {
  const p = await knowledgePage({ permissions: { 'iot.knowledge.read': true } })
  assert.equal(p.data.recognition.show, false); assert(!h.calls.some(u => u.startsWith('/kb-recognition')))
})
test('入口按 config.caps 显示，不按本地权限码', async () => {
  // 本地两项权限码都有，但服务端说只能判断（如平台账号）
  const p = await knowledgePage({ permissions: { 'iot.knowledge.read': true, 'kb_recognition.create': true, 'kb_recognition.review': true }, config: config({ caps: { create: false, review: true } }) })
  assert.deepEqual(p.data.recognition, { show: true, canCreate: false, canList: true, open: true })
  const q = await knowledgePage({ permissions: CREATE, config: config({ caps: { create: false, review: false } }) })
  assert.equal(q.data.recognition.show, false)
})
test('开关关着：显示暂未开放，点了只提示', async () => {
  const p = await knowledgePage({ permissions: CREATE, config: config({ enabled: false }) })
  p.openRecognitionCreate(); assert.deepEqual(h.toasts, ['AI 识别暂未开放']); assert.deepEqual(h.routes, [])
  assert.match(fs.readFileSync(path.join(ROOT, 'pages/knowledge/index.wxml'), 'utf8'), /拍照识别（暂未开放）/)
})
test('旧后端没有识别接口时不显示入口，知识页照常', async () => {
  const p = await knowledgePage({ permissions: CREATE, config: notFound })
  assert.equal(p.data.recognition.show, false); assert.equal(p.data.error, ''); assert.equal(p.data.tab, 'pathogens')
})
test('拍照识别带上当前品种', async () => {
  const p = await knowledgePage({ permissions: CREATE, stored: 'lychee' }); p.openRecognitionCreate()
  assert.deepEqual(h.routes, ['/recognition/create/index?species=lychee'])
})
test('caps.review=false：记录页没有全部/待判断，不发 scope=all', async () => {
  const p = await recordsPage({ permissions: { ...CREATE, 'kb_recognition.review': true }, config: config({ caps: { create: true, review: false } }) }); assert.equal(p.data.canReview, false)
  p.selectFilter(tap('filter', 'all')); await flush()
  assert(h.calls.every(u => !u.includes('scope=all'))); assert.equal(p.data.filter, 'mine')
})
test('待判断筛选与翻页', async () => {
  const p = await recordsPage({ permissions: REVIEW, config: config({ caps: { create: false, review: true } }) }); p.selectFilter(tap('filter', 'pending')); await flush()
  assert.equal(h.calls.at(-1), '/kb-recognition-jobs?scope=all&state=SUCCEEDED&reviewed=no&limit=20')
  await p.loadMore(); assert.match(h.calls.at(-1), /cursor=n1$/); assert.equal(p.data.hasMore, false)
})
test('切换筛选后上一筛选的迟到结果不写入', async () => { /* mine 挂起 → 切 all → 放行 mine → items 为 all 的 */ })
```

- [ ] **Step 2: 跑测试确认失败** `node --test tests/kb-recognition-records.test.cjs`
- [ ] **Step 3: 实现** 记录页方法：`onShow()`、`onHide()`、`onUnload()`、`selectFilter(e)`、`reload()`、`loadMore()`、`openJob(e)`；知识页两个方法和 `reload` 里的配置读取
- [ ] **Step 4: 跑测试** `node --test tests/kb-recognition-records.test.cjs tests/knowledge-species.test.cjs tests/knowledge-pathogen.test.cjs` → 全过；`node scripts/verify.js` → `PASS`
- [ ] **Step 5: 提交** `feat(miniapp/recognition): 识别记录页与知识页入口`

### Task 7: 全量验证、文档、上传前清单

**Files:**
- Modify: `docs/README.md`（加一节“AI 拍照识别（分包 recognition，2026-12-05）”：入口位置、三页路由、两个权限码、不走离线队列、轮询节奏、测试命令、上线顺序“后端（开关关）→ 网页 → 小程序上传开发版 → 打开开关”）

- [ ] **Step 1: 全量测试** 仓库根目录 `TZ=Asia/Shanghai node scripts/ci-test.js` → 阻断测试全过、清单外新失败 0 个（与 `6776e43` 对比，不往 `tests/legacy-known-failures.txt` 加行）
- [ ] **Step 2: 静态检查** `node scripts/verify.js` → `PASS`，`routes` 数 = 主包 52 + 分包 27
- [ ] **Step 3: 自查**：`git grep -n "config')" -- tests/kb-recognition-* tests/verify-subpackages*` 无结果；`git diff 6776e43 --stat` 里没有 `miniprogram/config.js`、没有密钥样字符串；新页面里没有 `%`、没有用药字样
- [ ] **Step 4: 写 README 一节并提交** `docs(miniapp): AI 拍照识别分包说明`
- [ ] **Step 5: 整分支终审**（最强模型，只读），修一轮，向主代理汇报；PR 按 **L2** 填写

#### 上传开发版前（需用户同意，实施者不执行）

- [ ] 后端识别接口已上线，`GET /kb-recognition/config` 在生产可访问（开关可以先关）。
- [ ] 用户同意 L2 合并；合并到 `main` 后只从 `main` 上传。
- [ ] 新建干净 worktree，从上一次上传目录复制 `miniprogram/config.js`：`apiBaseUrl` 为正式 HTTPS 地址、`localTest=false`、`version` 改为新版本号（建议 `0.7.0-rc.<上传日>`，大于 `v0.6.8-rc.20261203`）。
- [ ] `cd miniprogram && npm ci && npm run build:ui && npm run check`（本机有微信开发者工具时含 WXML/WXSS 原生编译）。
- [ ] 用户同意后上传；从 `--info-output` 读包大小，**主包超过 2 MB 就停下报告**（识别页在分包，主包只多 `services/recognition.js` 和知识页几行）。
- [ ] 打标签 `v<版本号>`，推标签前问用户；在发布记录写版本号、SHA、时间、包大小。
- [ ] 真机走查（用户）：拍 3 张、相册选 3 张都为原图；没网提示；识别中 → 完成；说对 / 说错；重新识别；只读账号看不到入口。

---

## 计划中的取舍

1. 入口：`拍照识别` 按 `config.caps.create`，`识别记录` 按 `caps.create || caps.review`（只有判断能力的人也能进记录页判断）。
2. 平台账号不另做判断：服务端给它 `caps.create=false`，小程序照 `caps` 不显示 `拍照识别`；它的 bootstrap 里没有两个权限码时根本不请求配置、看不到入口（平台判断主要在电脑后台）。
3. 识别配置读取失败（含 404）时知识页不显示入口，不影响知识页其他内容；发起页自己再读一次配置。
4. 记录页不下载照片缩略图（每行一次下载太费流量），只显示文字摘要；照片在结果页看。
5. `待判断` = `scope=all&state=SUCCEEDED&reviewed=no`（未完成的记录不能判断，不放进待判断）。
6. 重新识别在结果页原地切到新记录，不另开页面；返回键回到原来的上一页。
7. 关联塘的选项取 `bootstrap.units`（本人可见的塘），不另调 `/units`；没有可选塘时只显示 `不关联`。
8. 判错选条目复用现有知识接口（`/knowledge`、`/knowledge/species/{key}`）；读不到条目清单时面板提示 `条目清单暂不可用`，仍可选“库里没有”“看不清”。
9. 品种名以 `config.species[].name` 为准（鱼类显示“鱼类”，知识页横栏仍叫“鱼类通用”）。
10. 时间显示按 UTC+8 固定换算 `MM-DD HH:mm`，不依赖手机时区。
11. 版本号只在上传时定（`config.js` 不进 git），仓库里不改版本字段。

## 需要主代理/用户裁定

已裁定（2026-12-05，主代理）：
1. 塘不存在或看不到 → 后端返回 404 `KB_RECOGNITION_UNIT_NOT_FOUND`（约定 §3.2 已改），`api.js` 不改；发起页提示并清空所选塘（Task 4）。
2. 照片走 `access-url` + 现有下载，没有 `/images/{n}` 路由（设计 §7.2 已改）。
3. 约定 §3.1 新增 `config.caps`，入口和筛选以它为准（Global Constraints、Task 1/4/6 已改）。

目前没有待裁定的事项。
