# 病虫害「AI 拍照识别」电脑农事后台（admin-web）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在电脑农事后台（「更多农事功能」）新增「AI 识别」页面：上传 1～3 张照片发起识别、轮询看结果、查识别记录、看大图、判对错；平台超级管理员进入公司后只能看和判。

**Architecture:** 新页面是 `FarmWorkspace` 的一个功能分区（与「基地分布图」「照片管理」同级，放在「资料与报告」组），代码集中在新目录 `admin-web/src/kbRecognition/`：一个接口与类型文件（逐字镜像三端接口约定）、一组展示组件（照片、结果、条目预览）、发起+轮询面板、记录表+详情抽屉+判断表单、页面容器。上传复用 `FarmFiles`（新增 purpose `KB_RECOGNITION` 与张数上限）；私有照片走现有 `FarmClient.mediaUrl`；候选缩略图与条目预览用网页已打包的知识库 JSON 与 `pathogenMedia.ts`，不新增后端接口。

**Tech Stack:** React 19 + TypeScript 5.9、vitest 3 + @testing-library/react（jsdom，`VITE_ADMIN_MODE=demo`）、现有 `design/` 组件（Button / Select / Textarea / Table / Drawer / Dialog / Pill / EmptyState / ErrorState）。

**Spec:** `docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md`（§3、§4、§5、§7.5）+ 三端接口约定 `docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md`（字段、枚举、错误码以约定为准，本计划不复述成别的形状）。

## Global Constraints

- 工作目录 `huahai-iot-platform-kb-ai-recognition-20261205`，分支 `claude/kb-ai-recognition`。本计划只改 `admin-web/`；后端、小程序另有计划。网页测试一律用按约定形状写的模拟回包，不依赖后端已完成。
- 结果下方小字原文（逐字，取自 `GET /kb-recognition/config` 的 `disclaimer`，测试里用这个值）：`AI 识别结果仅供参考，请结合现场检查确认`
- 一次最多 3 张照片（`config.max_images`，约定值 3）；照片 jpeg/png，每张 ≤ 20,000,000 字节；上传 purpose 固定 `KB_RECOGNITION`。
- 权限码：`kb_recognition.create`（AI 识别病虫害）、`kb_recognition.review`（判断识别结果）。两个都没有 → 看不到「AI 识别」分区。只有 `review` → 不显示发起区。
- 轮询（约定 §5）：发起或重新识别后对 `GET /kb-recognition-jobs/{id}` 轮询，前 60 秒每 1 秒、之后每 3 秒，满 180 秒停止并提示 `仍在识别，可稍后在识别记录里查看`；离开页面、换公司、换账号即停；上一次请求回来之前不发下一次。
- 可能性只显示文字标签（`likelihood_label`：可能性较高 / 可能性中等 / 可能性较低），页面任何地方不出现百分比。
- 页面里的入口与按钮**以服务端 `config.caps` 为准**（约定 §3.1）：`caps.create` 决定发起区与「重新识别」，`caps.review` 决定「全部/我的」范围选择；本地权限码只用来决定菜单里是否出现「AI 识别」分区。平台超级管理员（`caps.create` 恒为 false、`caps.review` 为 true）：能看全部记录、能判对错、能看到 `model` 字段；**不显示「开始识别」和「重新识别」**，发起区位置显示一行提示。即使 bootstrap 按“公司负责人”给了它全部权限码也一样。
- 用户能看到的文字一律中文；错误码按本计划的对照表翻成中文，未列的走现有 `farmError`。
- 大屏（`CommandScreen`、`PathogenKnowledge`、`SpeciesKnowledge`）**不加任何识别入口**，这些文件不改。
- 识别结果和条目预览里**不显示用药内容**（设计 §3“不做”）。
- 照片一律走 `POST /media/{asset_id}/access-url`（`FarmClient.mediaUrl`），后端保证能读这条记录的人（含平台超管、非上传者的判断人）都能取到。
- 仓库公开，提交不得含密钥；测试夹具里只用假编号、假姓名。
- 基线已知失败：`src/CommandScreen.aeration.test.tsx`、`src/ScreenDisabledEntries.test.tsx` 共 8 条在基线上就失败，与本功能无关，不要去修；最终对比时新增失败必须为 0。
- 类型检查以 `tsc -b`（`npm run typecheck`，CI 与 `build:api` 同口径）为准，不能只跑 `tsc --noEmit`。
- 改动档位 L1（不碰迁移、nginx、依赖）；不改 `admin-web/package.json`。推送、发布不在本计划内，各需用户同意。
- 每个任务一个提交，提交信息 `feat(admin-web): …` / `test(admin-web): …`。并行任务各用自己的 worktree，**并行 worktree 里禁止 `git stash`**。

## 约定补充（2026-12-05 主代理，实现时一并做）

- `review.answer.type=NOT_IN_LIBRARY` 且 `name` 为 `null`（判“说对了”、AI 结果本来就是库里没有时，见约定 §3.6）→ 显示 `库里没有`，不带冒号和名称；`type=UNCLEAR` → 显示 `照片看不清`。在负责答案文字的任务里各加一条断言。
- 409 `COMMAND_PAYLOAD_CONFLICT`（同一个幂等编号、内容不同）→ 提示 `这次提交和上一次内容不一致，请重试`，并换一个新的幂等编号；加进错误文字对照表和它的测试。

- 等待中（`QUEUED`/`RUNNING`）的记录如果带 `message`（约定 §4：系统正自动换后备模型），在“识别中”文字下面显示这句话并继续轮询；`state` 从 `RUNNING` 回到 `QUEUED` 属正常，不要当成错误或停止轮询。在负责轮询/状态显示的任务里加一条断言。

## Review Focus

1. 「开始识别」请求网络失败后用户再点一次 —— 必须带**同一个** `client_job_id`（约定的幂等键），不能多建一条、多扣一次费。测试：T3「网络失败后重试沿用同一 client_job_id」。
2. 轮询途中离开分区 / 换公司，或上一次 GET 还没回来 —— 不能再发请求、不能把旧公司的结果写进页面、不能并发叠请求。测试：T3「卸载后不再轮询」「上一次未返回不发下一次」。
3. 平台超级管理员的 bootstrap 权限里也有 `kb_recognition.create`（负责人通道）—— 页面只认 `config.caps.create=false`，不能出现「开始识别」「重新识别」，且分区照常可见。测试：T5「平台超管按 config.caps 只读+判断」。
4. 记录表里先点 A 再快速点 B，A 的详情晚到 —— 抽屉必须显示 B，A 的照片 blob 要释放。测试：T4「迟到的详情不覆盖当前抽屉」。
5. 某张照片 `access-url` 返回 403/过期 —— 该张显示“照片暂时无法查看”，候选、判断照常可用；关抽屉时已取到的 blob 全部 `revokeObjectURL`。测试：T2「单张照片失败不影响其余内容并释放地址」。

---

## 任务总览与并行

| 任务 | 内容 | 依赖 | 并行 |
|---|---|---|---|
| T1 | 接口与类型、错误文案、轮询节奏、幂等编号；`FarmFiles` 支持 `KB_RECOGNITION` 与张数上限 | 接口约定 | 最先做 |
| T2 | 展示组件：私有照片+大图、结果视图、知识条目目录与预览抽屉、样式 | T1 | — |
| T3 | 发起面板 + 轮询结果面板（含重新识别） | T1、T2 | 与 T4 并行 |
| T4 | 识别记录表（筛选/分页）+ 详情抽屉 + 判对错表单 | T1、T2 | 与 T3 并行 |
| T5 | 页面容器、权限/开关/平台状态、接入 `FarmWorkspace` 与 `App` | T3、T4 | — |
| T6 | 全量本地验证 | T1–T5 | 最后 |

文件归属（防并行冲突）：`kb-recognition.css` 由 T2 新建、T5 追加页面布局；T3、T4 不改 CSS（只用 T2 定义的类和 `design/` 组件）。`FarmWorkspace.tsx`、`App.tsx` 只有 T5 改。

## 文件结构

```
admin-web/src/kbRecognition/
  kbRecognition.api.ts        T1 类型 + kbRecognitionApi + kbErrorMessage + kbPollDelay + reuseCommandId
  kbKnowledgeCatalog.ts       T2 六个品种条目目录（按需动态 import，不进首屏包）
  KbPhotos.tsx                T2 私有照片缩略图 + 大图对话框
  KbResultView.tsx            T2 状态/候选/库里没有/看不清/小字
  KbEntryPreview.tsx          T2 条目只读预览抽屉
  useKbJobPolling.ts          T3
  KbStartPanel.tsx            T3
  KbLivePanel.tsx             T3
  KbRecords.tsx               T4（含筛选、表格、加载更多）
  KbJobDrawer.tsx             T4（详情 + 重新识别 + 判断）
  KbReviewForm.tsx            T4
  KbRecognitionPage.tsx       T5
  *.test.ts(x)                各任务自己的测试
admin-web/src/kb-recognition.css   T2 建，T5 追加
```

---

### Task T1: 接口、类型与上传入口

**Files:**
- Create: `admin-web/src/kbRecognition/kbRecognition.api.ts`、`admin-web/src/kbRecognition/testFixtures.ts`
- Modify: `admin-web/src/FarmFiles.tsx:18`（purpose 联合类型、`maxFiles` 属性）、`:126-130`（`imageOnly`/`maxBytes`/标题/选择文案/张数校验）
- Test: `admin-web/src/kbRecognition/kbRecognition.api.test.ts`、`admin-web/src/FarmFilesKb.test.tsx`

**Interfaces:**
- Produces（全部从 `kbRecognition.api.ts` 导出，字段名逐字照约定 §3、§4）：
  - 类型 `KbConfig`、`KbSpecies`、`KbJobState`（`'QUEUED'|'RUNNING'|'SUCCEEDED'|'FAILED_BEFORE_ATTEMPT'|'UNKNOWN'|'INVALID_RESULT'`）、`KbOutcome`、`KbImageKind`、`KbLikelihood`、`KbCandidate`（`reason?: string`，列表里没有）、`KbResult`、`KbAnswer`（`ENTRY`〔回包可带 `name`〕/`NOT_IN_LIBRARY`/`UNCLEAR` 三种的可辨识联合）、`KbReview`、`KbJobImage`、`KbJob`（含 `caps: {retry: boolean; review: boolean}`、`model?: string`）、`KbConfig` 含 `caps: { create: boolean; review: boolean }`（约定 §3.1）、`KbJobPage`（`{items, next_cursor}`）、`KbJobFilters`、`KbCreateJobBody`、`KbReviewBody`。
  - `isKbTerminal(state: KbJobState): boolean`（QUEUED/RUNNING 之外都是终态）。
  - `kbRecognitionApi(client: FarmClient, company: string)` → `{ config(signal?): Promise<KbConfig>; listJobs(filters: KbJobFilters, signal?): Promise<KbJobPage>; getJob(jobId: string, signal?): Promise<KbJob>; createJob(body: KbCreateJobBody, signal?): Promise<KbJob>; retryJob(jobId: string, clientJobId: string, signal?): Promise<KbJob>; reviewJob(jobId: string, body: KbReviewBody, signal?): Promise<KbJob> }`，路径一律经 `client.organizationPath(company, …)`，查询串用 `URLSearchParams` 且省略空值。
  - `type KbApi = ReturnType<typeof kbRecognitionApi>`。
  - `kbErrorMessage(reason: unknown): string`。
  - `kbPollDelay(elapsedMs: number): number | null`。
  - `reuseCommandId(slot: { current: { key: string; id: string } | null }, key: string): string`——同 key 返回旧编号，不同 key 生成新 `crypto.randomUUID()` 并写回 slot；调用方成功后把 `slot.current` 置 null。
  - `FarmFiles` 新属性 `maxFiles?: number`；purpose 联合新增 `'KB_RECOGNITION'`。

错误码对照（`kbErrorMessage` 的精确文案）：

| reason_code / 状态 | 文案 |
|---|---|
| `KB_RECOGNITION_DISABLED` | AI 识别暂未开放。 |
| `KB_RECOGNITION_SPECIES_INVALID` | 所选品种不可用，请重新选择。 |
| `KB_RECOGNITION_ASSET_INVALID` | 照片未通过核对，请清空照片后重新上传。 |
| `KB_RECOGNITION_NOTE_TOO_LONG` | 备注最多 200 字。 |
| `KB_RECOGNITION_PLATFORM_READONLY` | 平台账号只能查看和判断，不能发起或重新识别。 |
| `KB_RECOGNITION_NOT_REVIEWABLE` | 只有已完成的识别才能判断对错。 |
| `KB_RECOGNITION_ANSWER_INVALID` | 正确答案无效，请重新选择。 |
| `KB_RECOGNITION_UNIT_NOT_FOUND`（404，优先于下面的通用 404） | 这个塘现在看不到了，请重新选择 |
| 404（任意码） | 这条识别记录不存在，或你没有查看权限。 |
| 其余 | `farmError(reason)` |

- [ ] **Step 1: 写失败测试** `kbRecognition.api.test.ts`

```ts
it('kbPollDelay 按约定节奏', () => {
  expect(kbPollDelay(0)).toBe(1000); expect(kbPollDelay(59_999)).toBe(1000)
  expect(kbPollDelay(60_000)).toBe(3000); expect(kbPollDelay(179_999)).toBe(3000)
  expect(kbPollDelay(180_000)).toBeNull()
})
it('listJobs 只带非空筛选并按公司前缀', async () => {
  const request = vi.fn().mockResolvedValue({ items: [], next_cursor: null })
  const client = Object.assign(new FarmClient(), { request })
  await kbRecognitionApi(client, 'org-1').listJobs({ scope: 'all', species_key: 'fish', state: undefined, reviewed: 'no', from: '2026-12-01', to: '', limit: 20 })
  expect(request).toHaveBeenCalledWith('/organizations/org-1/kb-recognition-jobs?scope=all&species_key=fish&reviewed=no&from=2026-12-01&limit=20', 'GET', undefined, undefined)
})
it('retryJob 与 reviewJob 走约定路径与请求体', async () => {
  const request = vi.fn().mockResolvedValue(job()); const api = kbRecognitionApi(Object.assign(new FarmClient(), { request }), 'org-1')
  await api.retryJob('j1', 'c1'); expect(request).toHaveBeenLastCalledWith('/organizations/org-1/kb-recognition-jobs/j1/retry', 'POST', { client_job_id: 'c1' }, undefined)
  await api.reviewJob('j1', { client_command_id: 'r1', verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃' } })
  expect(request).toHaveBeenLastCalledWith('/organizations/org-1/kb-recognition-jobs/j1/reviews', 'POST', { client_command_id: 'r1', verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃' } }, undefined)
})
it.each([['KB_RECOGNITION_DISABLED', 503, 'AI 识别暂未开放。'], ['KB_RECOGNITION_PLATFORM_READONLY', 403, '平台账号只能查看和判断，不能发起或重新识别。'], ['RESOURCE_NOT_FOUND', 404, '这条识别记录不存在，或你没有查看权限。'], ['KB_RECOGNITION_UNIT_NOT_FOUND', 404, '这个塘现在看不到了，请重新选择']])('%s 翻成中文', (code, status, text) => {
  expect(kbErrorMessage(new FarmRequestError(code, 'x', status))).toBe(text)
})
it('reuseCommandId 同 key 复用、换 key 换号', () => {
  const slot = { current: null as { key: string; id: string } | null }
  const a = reuseCommandId(slot, 'k1'); expect(reuseCommandId(slot, 'k1')).toBe(a); expect(reuseCommandId(slot, 'k2')).not.toBe(a)
})
it('isKbTerminal', () => { expect(isKbTerminal('RUNNING')).toBe(false); expect(isKbTerminal('UNKNOWN')).toBe(true) })
```

`job()` 是测试文件内的夹具函数，返回约定 §4 示例形状的 `KbJob`（T2–T5 测试各自复制一份，或从 `kbRecognition/testFixtures.ts` 引用——由 T1 一并新建，导出 `kbJob(patch?: Partial<KbJob>): KbJob` 与 `kbConfig(patch?)`，内容取约定 §3.1、§4 原样示例）。

- [ ] **Step 2: 写失败测试** `FarmFilesKb.test.tsx`

```tsx
it('识别照片只收 JPEG/PNG、可多选', () => {
  render(<FarmFiles client={{} as FarmClient} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={vi.fn()} />)
  const input = screen.getByLabelText('选择上传文件')
  expect(screen.getByRole('region', { name: '上传识别照片' })).toBeVisible()
  expect(input).toHaveAttribute('accept', 'image/jpeg,image/png'); expect(input).toHaveAttribute('multiple')
})
it('超过 3 张或含 PDF 时拒绝并提示', () => {
  render(<FarmFiles client={{} as FarmClient} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={vi.fn()} />)
  const img = (n: string) => new File(['x'], n, { type: 'image/jpeg' })
  fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [img('1.jpg'), img('2.jpg'), img('3.jpg'), img('4.jpg')] } })
  expect(screen.getByRole('alert')).toHaveTextContent('最多3张照片，每张限20MB，支持JPEG、PNG。')
  expect(screen.queryByRole('button', { name: '上传并校验' })).not.toBeInTheDocument()
})
it('已选 2 张后再选 2 张也拒绝', () => { /* 先选 2 张成功出现 2 个“上传并校验”，再选 2 张 → 同一提示，按钮仍为 2 个 */ })
it('上传票据带 purpose KB_RECOGNITION', async () => { /* 照 FarmFilesLab.test.tsx 的 uploadFixture 写法，断言 upload-tickets 请求体 purpose === 'KB_RECOGNITION' */ })
```

- [ ] **Step 3: 跑测试确认失败** `cd admin-web && npm ci && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition/kbRecognition.api.test.ts src/FarmFilesKb.test.tsx` → FAIL（模块不存在 / purpose 不认）。
- [ ] **Step 4: 实现** `kbRecognition.api.ts`（含 `testFixtures.ts`）；`FarmFiles`：`imageOnly` 加入 `KB_RECOGNITION`，`maxBytes` 用 20_000_000，标题「上传识别照片」、选择文案「选择识别照片」；`maxFiles` 存在时 `已有未被拒绝的文件数 + 本次选中数 > maxFiles` 即报上表文案并不加入。其他 purpose 行为不变。
- [ ] **Step 5: 跑测试通过**，并回归 `VITE_ADMIN_MODE=demo npx vitest run src/FarmFilesLab.test.tsx src/FarmPondMaps.test.tsx` 全绿。
- [ ] **Step 6: 提交** `feat(admin-web): AI 识别接口类型与识别照片上传入口`

---

### Task T2: 展示组件（照片、结果、条目预览）

**Files:**
- Create: `admin-web/src/kbRecognition/KbPhotos.tsx`、`KbResultView.tsx`、`KbEntryPreview.tsx`、`kbKnowledgeCatalog.ts`、`admin-web/src/kb-recognition.css`
- Modify: `admin-web/src/spacing-tokens.test.ts:6-12`（`adminCss` 列表加 `'kb-recognition.css'`）
- Test: `admin-web/src/kbRecognition/KbResultView.test.tsx`、`KbPhotos.test.tsx`、`kbKnowledgeCatalog.test.ts`

**Interfaces:**
- Consumes: T1 的 `KbJob`、`KbCandidate`、`KbJobImage`、`kbJob()` 夹具。
- Produces:
  - `KbPhotos({ client, company, images, title }: { client: FarmClient; company: string; images: KbJobImage[]; title: string })`——每张一个按钮「查看第 N 张大图」（内含缩略图 `<img alt="识别照片 N">`）；点开 `Dialog`（size `md`，标题「识别照片 N」）显示原图 + 链接「在新窗口打开原图」（`target="_blank" rel="noreferrer"`，同 `FarmPondMaps` 的“放大原图”写法）。取图用 `client.mediaUrl(company, asset_id, 'VIEW', signal)`，单张失败显示「照片暂时无法查看」；`images` 变化或卸载时 abort 并 `releaseFarmMediaUrl` 全部已取到的地址。
  - `KbResultView({ job, disclaimer, onOpenEntry, showModel = false }: { job: KbJob; disclaimer: string; onOpenEntry?: (c: KbCandidate) => void; showModel?: boolean })`——不含照片和按钮，只渲染状态与结果。
  - `kbKnowledgeCatalog.ts`：`type KbEntryOption = { species_key: string; entry_id: string; name: string; latin: string; signs: string; confirmation: string; images: PathogenImage[] }`；`kbEntryOptions(speciesKey: string): KbEntryOption[]`（`fish` → `pathogen_knowledge.json` 全部条目；`tilapia` → `tilapiaEntries()`；作物 → `cropEntries(key)`）；`findKbEntry(speciesKey: string, entryId: string): KbEntryOption | undefined`。只经动态 `import('./kbKnowledgeCatalog')` 使用。
  - `KbEntryPreview({ target, onClose }: { target: { species_key: string; entry_id: string; name: string } | null; onClose: () => void })`——`Drawer`（size `lg`），标题为条目名；动态加载目录后显示学名、症状（`signs`）、确认方法（`confirmation`）、图片（复用 `PathogenImages`）、末行「用药与详细资料请在大屏「病虫害知识库」查看」；目录里查不到显示「该条目已不在当前知识库中」。

`KbResultView` 显示规则（文案逐字）：
- `QUEUED`/`RUNNING`：`role="status" aria-live="polite"` 区域显示 `{state_label}…`，下一行「通常几秒到十几秒」。
- `FAILED_BEFORE_ATTEMPT`/`UNKNOWN`/`INVALID_RESULT`：显示 `state_label`（Pill，`crit`）+ `message`。
- `SUCCEEDED` + `CANDIDATES`：标题「AI 认为可能是」；每个候选一行：缩略图（`mediaUrl(thumb)`，取不到显示「暂无图片」）、名称（`detail_available` 为 true 时是按钮「查看条目：{name}」调 `onOpenEntry`，否则纯文本并加「（已不在知识库）」）、学名、`likelihood_label` Pill、`reason`（有才显示）。照片类型一行：`PHONE_PHOTO` 手机照片 / `MICROSCOPE` 显微照片 / `UNKNOWN` 看不出照片类型。
- `SUCCEEDED` + `NO_MATCH`：「库里没有匹配的」+ `no_match_reason`。
- `SUCCEEDED` + `UNCLEAR`：「照片看不清或不像病害照片，建议重拍」+ `no_match_reason`。
- `SUCCEEDED` 时最下方 `<p className="kb-disclaimer">{disclaimer}</p>`。
- `showModel && job.model` 时加一行「模型：{model}」。

- [ ] **Step 1: 写失败测试** `KbResultView.test.tsx`

```tsx
const disclaimer = 'AI 识别结果仅供参考，请结合现场检查确认'
it('候选只显示文字可能性、不出现百分比，小字在最下方', () => {
  const { container } = render(<KbResultView job={kbJob()} disclaimer={disclaimer} />)
  expect(screen.getByText('可能性较高')).toBeVisible(); expect(container.textContent).not.toMatch(/%|％/)
  expect(container.querySelector('.kb-disclaimer')).toHaveTextContent(disclaimer)
  expect(screen.getByText('显微照片')).toBeVisible()
})
it('detail_available=false 不能点', () => {
  render(<KbResultView job={kbJob({ result: { ...kbJob().result!, candidates: [{ ...kbJob().result!.candidates[0], detail_available: false }] } })} disclaimer={disclaimer} onOpenEntry={vi.fn()} />)
  expect(screen.queryByRole('button', { name: /查看条目/ })).toBeNull(); expect(screen.getByText(/已不在知识库/)).toBeVisible()
})
it('列表形状（无 reason）也能渲染', () => { /* candidates[0] 删去 reason → 不抛错，名称可见 */ })
it.each([['NO_MATCH', '库里没有匹配的'], ['UNCLEAR', '照片看不清或不像病害照片，建议重拍']])('%s', (outcome, text) => { /* result.outcome=outcome, candidates=[], no_match_reason='原因' → 两段文字都可见 */ })
it('识别中用 aria-live 播报状态', () => {
  render(<KbResultView job={kbJob({ state: 'RUNNING', state_label: '识别中', result: null })} disclaimer={disclaimer} />)
  expect(screen.getByRole('status')).toHaveTextContent('识别中…'); expect(screen.queryByText(disclaimer)).toBeNull()
})
it('只有 showModel 且有 model 才显示模型', () => { /* showModel=false 时无「模型：」；true + model='qwen3.8-flash' 时可见 */ })
```

`KbPhotos.test.tsx`（Review Focus 5）：

```tsx
it('单张照片失败不影响其余内容并释放地址', async () => {
  const mediaUrl = vi.fn().mockResolvedValueOnce('blob:1').mockRejectedValueOnce(new FarmRequestError('MEDIA_ACCESS_EXPIRED', 'x', 403))
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const client = Object.assign(new FarmClient(), { mediaUrl })
  const { unmount } = render(<KbPhotos client={client} company="A" images={[img(1), img(2)]} title="识别照片" />)
  expect(await screen.findByAltText('识别照片 1')).toHaveAttribute('src', 'blob:1'); expect(await screen.findByText('照片暂时无法查看')).toBeVisible()
  unmount(); expect(revoke).toHaveBeenCalledWith('blob:1')
})
it('点开大图并可新窗口打开', async () => { /* 点「查看第 1 张大图」→ dialog「识别照片 1」内 img src=blob:1，链接「在新窗口打开原图」href=blob:1 target=_blank */ })
```

`kbKnowledgeCatalog.test.ts`：

```ts
it('六个品种都有条目且 id 在品种内唯一', () => {
  for (const key of ['fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood']) {
    const rows = kbEntryOptions(key); expect(rows.length).toBeGreaterThan(0)
    expect(new Set(rows.map(r => r.entry_id)).size).toBe(rows.length)
  }
  expect(findKbEntry('fish', 'ich')?.name).toBeTruthy(); expect(findKbEntry('lychee', 'ich')).toBeUndefined()
})
```

- [ ] **Step 2: 跑测试确认失败** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition/KbResultView.test.tsx src/kbRecognition/KbPhotos.test.tsx src/kbRecognition/kbKnowledgeCatalog.test.ts` → FAIL。
- [ ] **Step 3: 实现** 上述四个文件；`kb-recognition.css` 定义 `.kb-photos`、`.kb-photo-thumb`、`.kb-result`、`.kb-candidate`、`.kb-candidate-thumb`、`.kb-disclaimer`（`font-size:var(--fs-12)`、`color:var(--muted)`）、`.kb-preview`，间距只用 `--sp-*`；在 `spacing-tokens.test.ts` 登记。
- [ ] **Step 4: 跑测试通过**，另跑 `VITE_ADMIN_MODE=demo npx vitest run src/spacing-tokens.test.ts`。
- [ ] **Step 5: 提交** `feat(admin-web): AI 识别结果、照片大图与条目预览组件`

---

### Task T3: 发起面板与轮询结果面板

**Files:**
- Create: `admin-web/src/kbRecognition/useKbJobPolling.ts`、`KbStartPanel.tsx`、`KbLivePanel.tsx`
- Test: `admin-web/src/kbRecognition/KbStartPanel.test.tsx`、`KbLivePanel.test.tsx`

**Interfaces:**
- Consumes: T1 `KbApi`、`kbPollDelay`、`isKbTerminal`、`reuseCommandId`、`kbErrorMessage`、`FarmFiles`（`purpose="KB_RECOGNITION"`、`maxFiles`）；T2 `KbResultView`、`KbPhotos`。
- Produces:
  - `useKbJobPolling(api: KbApi, job: KbJob | null): { job: KbJob | null; timedOut: boolean; error: string; refresh: () => void }`——job 非终态时用 `setTimeout` 链按 `kbPollDelay(已过毫秒)` 调 `api.getJob`，起点 = 传入新 `job_id` 的时刻；终态、`kbPollDelay` 返回 null（`timedOut=true`）、卸载、`job_id` 变化时停并 abort；网络类错误继续到截止，401/403/404 停止并给 `error`；`refresh()` 只发一次 GET（不重启自动轮询）。
  - `KbStartPanel({ api, client, company, userId, config, units, onCreated, onPendingChange }: { api: KbApi; client: FarmClient; company: string; userId: string; config: KbConfig; units: Array<{ unit_id: string; name: string }>; onCreated: (job: KbJob) => void; onPendingChange?: (pending: boolean) => void })`
  - `KbLivePanel({ api, client, company, job, disclaimer, retryAllowed, onJobChanged, onOpenEntry }: { …; job: KbJob | null; disclaimer: string; retryAllowed: boolean; onJobChanged: (job: KbJob) => void; onOpenEntry: (c: KbCandidate) => void })`——`job` 为 null 时显示「上传照片并点“开始识别”后，结果会显示在这里。」；否则 `KbPhotos` + `KbResultView` + 按钮。

发起面板（`<section aria-label="发起识别">`）字段与文案：
- 「品种」`Select`，选项 = `config.species`（`name` 原样），默认第一个。
- `FarmFiles`（`purpose="KB_RECOGNITION"`、`maxFiles={config.max_images}`、`onBusyChange`），下方提示「1～3 张，JPEG/PNG，每张不超过 20MB；显微照片请尽量用原图」；按钮「清空照片」（递增 `FarmFiles` 的 `key` 并清空已校验列表）。
- 「关联塘或地块（选填）」`Select`，`units` 为空时不渲染；首项「不关联」。
- 「备注（选填）」`Textarea`，提示「不超过 200 字，不发给 AI」；按 `Array.from(note).length > 200` 判超长，显示「备注最多 200 字。」并禁用发起。
- 「开始识别」主按钮；提交中文字「正在提交…」。禁用原因（以 `role="note"` 一行显示首个命中）：「请上传 1～3 张照片并完成校验。」「照片还在上传，请稍候。」
- 发起体：`{ client_job_id, species_key, asset_ids（按校验完成顺序）, unit_id?（选了才带）, note?（去首尾空白后非空才带） }`；`client_job_id` 用 `reuseCommandId(slot, JSON.stringify(除 client_job_id 外的请求体))`；成功后清 slot、清照片与备注（品种、塘保留），调 `onCreated(job)`；失败显示 `kbErrorMessage`，`role="alert"`。`ref` 锁防双击。
- `onPendingChange(true)` 覆盖：上传中、提交中。

结果面板按钮：非终态且 `timedOut` 时显示「仍在识别，可稍后在识别记录里查看」+ 按钮「刷新结果」；终态且 `retryAllowed && job.caps.retry` 时显示「重新识别」（同样用 `reuseCommandId`，key=`job_id`），成功后 `onJobChanged(新 job)` 开始新一轮轮询；每次拿到新 job 都 `onJobChanged`（让记录表刷新该行）。

- [ ] **Step 1: 写失败测试** `KbLivePanel.test.tsx`（`vi.useFakeTimers()`）

```tsx
it('前 60 秒每秒、之后每 3 秒，满 180 秒停止并提示', async () => {
  const getJob = vi.fn().mockResolvedValue(kbJob({ state: 'RUNNING', state_label: '识别中', result: null }))
  render(<KbLivePanel api={{ ...api, getJob }} … job={kbJob({ state: 'QUEUED', state_label: '排队中', result: null })} retryAllowed onJobChanged={vi.fn()} onOpenEntry={vi.fn()} />)
  await act(() => vi.advanceTimersByTimeAsync(60_000)); expect(getJob).toHaveBeenCalledTimes(60)
  await act(() => vi.advanceTimersByTimeAsync(120_000)); expect(getJob).toHaveBeenCalledTimes(100)
  await act(() => vi.advanceTimersByTimeAsync(30_000)); expect(getJob).toHaveBeenCalledTimes(100)
  expect(screen.getByText('仍在识别，可稍后在识别记录里查看')).toBeVisible()
})
it('终态即停', async () => { /* 第 3 次返回 SUCCEEDED → 再推 10 秒调用次数仍为 3，显示候选 */ })
it('上一次未返回不发下一次', async () => { /* getJob 返回永不 resolve 的 promise → 推 10 秒只调用 1 次 */ })
it('卸载后不再轮询', async () => { /* 推 2 秒 → unmount → 再推 10 秒，调用次数不变，无 act 警告 */ })
it('重新识别沿用同一 client_job_id 直到成功，新任务接着轮询', async () => {
  const retryJob = vi.fn().mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络', 0)).mockResolvedValue(kbJob({ job_id: 'j2', state: 'QUEUED', result: null, retry_of: 'j1' }))
  /* job=kbJob({ state:'UNKNOWN', result:null, caps:{retry:true, review:false} })；点「重新识别」两次 */
  expect(retryJob.mock.calls[0][1]).toBe(retryJob.mock.calls[1][1]); expect(onJobChanged).toHaveBeenLastCalledWith(expect.objectContaining({ job_id: 'j2' }))
})
it('retryAllowed=false 或 caps.retry=false 都不显示重新识别', () => { … })
```

`KbStartPanel.test.tsx`（`vi.mock('../FarmFiles', …)` 照 `FarmPondMaps.test.tsx:6` 写法，用按钮模拟 `onUploaded`）：

```tsx
it('网络失败后重试沿用同一 client_job_id', async () => {
  const createJob = vi.fn().mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络', 0)).mockResolvedValue(kbJob({ state: 'QUEUED', result: null }))
  /* 模拟上传 2 张 → 点「开始识别」→ 出现 alert → 再点 */
  expect(createJob.mock.calls[0][0].client_job_id).toBe(createJob.mock.calls[1][0].client_job_id)
  expect(createJob.mock.calls[1][0]).toEqual({ client_job_id: expect.any(String), species_key: 'fish', asset_ids: ['a1', 'a2'] })
  expect(onCreated).toHaveBeenCalledOnce()
})
it('改了品种后视为新请求，换新编号', async () => { … })
it('没有照片时禁用并说明原因', () => { expect(screen.getByRole('button', { name: '开始识别' })).toBeDisabled(); expect(screen.getByText('请上传 1～3 张照片并完成校验。')).toBeVisible() })
it('备注 201 个字禁用，200 个字可发且原样带上', async () => { /* '虫'.repeat(201) → 「备注最多 200 字。」；'🐟'.repeat(200) 可发 */ })
it('选了塘才带 unit_id', async () => { … })
it('双击只发一次', async () => { /* createJob 挂起时连点两次 → 调用 1 次 */ })
```

- [ ] **Step 2: 跑测试确认失败** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition/KbLivePanel.test.tsx src/kbRecognition/KbStartPanel.test.tsx` → FAIL。
- [ ] **Step 3: 实现** 三个文件（只用 T2 的 CSS 类与 `design/` 组件，不改 CSS 文件）。
- [ ] **Step 4: 跑测试通过**（同 Step 2 命令）。
- [ ] **Step 5: 提交** `feat(admin-web): AI 识别发起与结果轮询`

---

### Task T4: 识别记录、详情抽屉与判对错

**Files:**
- Create: `admin-web/src/kbRecognition/KbRecords.tsx`、`KbJobDrawer.tsx`、`KbReviewForm.tsx`
- Test: `admin-web/src/kbRecognition/KbRecords.test.tsx`、`KbReviewForm.test.tsx`

**Interfaces:**
- Consumes: T1 `KbApi`、`KbJobFilters`、`reuseCommandId`、`kbErrorMessage`；T2 `KbPhotos`、`KbResultView`、`kbEntryOptions`（动态 import）。
- Produces:
  - `KbRecords({ api, client, company, config, units, retryAllowed, refreshKey, updatedJob, onRetried, onOpenEntry }: { api: KbApi; client: FarmClient; company: string; config: KbConfig; units: Array<{ unit_id: string; name: string }>; retryAllowed: boolean; refreshKey: number; updatedJob: KbJob | null; onRetried: (job: KbJob) => void; onOpenEntry: (c: KbCandidate) => void })`——范围选择只看 `config.caps.review`；`refreshKey` 变化时从第一页重读；`updatedJob` 到来时就地替换同 `job_id` 的行，没有则插到最前（仅当当前筛选为默认时）。
  - `KbJobDrawer({ api, client, company, jobId, config, retryAllowed, onClose, onChanged, onRetried, onOpenEntry })`
  - `KbReviewForm({ job, species, onSubmit, busy }: { job: KbJob; species: KbSpecies[]; onSubmit: (body: Omit<KbReviewBody, 'client_command_id'>) => void; busy: boolean })`

记录区（`<section aria-label="识别记录">`，标题「识别记录」）：
- 筛选（`Toolbar`）：「范围」（只在 `config.caps.review` 为 true 时显示：我的记录 `mine` / 全公司 `all`，默认 `all`；否则固定 `mine` 不显示控件）、「品种」（全部 + `config.species`）、「状态」（全部 / 排队中 / 识别中 / 已完成 / 识别失败〔`FAILED_BEFORE_ATTEMPT`〕/ 结果未知 / 识别失败（结果不合格）〔`INVALID_RESULT`〕）、「判断」（全部 / 已判断 `yes` / 待判断 `no`）、「塘或地块」（`units` 非空才显示）、「开始日期」「结束日期」（`type="date"`）、按钮「查询」「重置筛选」。开始晚于结束时提示「开始日期不能晚于结束日期」且不发请求。`limit=20`。
- 表格（`design/Table`，`caption`「识别记录」）列：时间（`created_at` 本地 `YYYY-MM-DD HH:mm`）、品种（`species_name`）、塘或地块（`unit_name` 或「—」）、发起人（`created_by.is_me` 时「我」否则 `name`）、来源（`MINIAPP` 小程序 / `ADMIN_WEB` 电脑后台）、状态（`state_label` Pill）、AI 结果（第一个候选 `name · likelihood_label` / 「库里没有匹配的」/「照片看不清」/「—」）、判断（未判断 / 说对了 / 说错了）；当前页任一行带 `model` 字段（服务端只发给平台超管）时多一列「模型」（`model ?? '—'`）。行可点击且可键盘回车打开（`Table` 的 `onRowClick`）。
- 空：无筛选时「还没有识别记录」，有筛选时「没有符合条件的记录」；错误：`ErrorState` + 「重试」。底部 `next_cursor` 非 null 时按钮「加载更多」（追加）。

详情抽屉（`Drawer` size `lg`，标题「识别详情」）：先 `api.getJob(jobId)`（列表行没有 `reason`），显示 `KbPhotos`（标题「识别照片」）、品种、塘或地块、备注（空则不显示）、发起人与来源、时间、「重新识别自较早的一条记录」（`retry_of` 非空时）、`KbResultView`（`showModel`，有 `model` 字段才会显示）、判断行、按钮：「刷新」（非终态时）、「重新识别」（`retryAllowed && caps.retry`；成功后 `onRetried(job)` 并关闭抽屉）。切换 `jobId` 时 abort 旧请求并丢弃迟到回包。
- 判断行：`review` 为 null →「尚未判断」；否则「{reviewer_name}（{PLATFORM→平台 / COMPANY→公司}）{reviewed_at 本地时间} 判断：{说对了|说错了}」，说错时接「，正确答案：{answer.name}」/「，正确答案：库里没有（{name}）」/「，正确答案：照片看不清」。
- `caps.review` 为 true 时显示 `KbReviewForm`；提交用 `reuseCommandId`（key = 请求体 JSON），成功后替换抽屉内 job 并 `onChanged(job)`，提示「已保存判断」（`role="status"`）；失败 `role="alert"` + `kbErrorMessage`。

判断表单（`<fieldset>`，`legend`「判断 AI 结果」）：
- 两个按钮「说对了」「说错了」（`aria-pressed`）。
- 说对了：`outcome=CANDIDATES` 且候选 >1 时出单选「正确的是哪一个」（默认第一个）；提交体 `{ verdict:'CORRECT', answer:{ type:'ENTRY', species_key, entry_id } }`（选第一个时也带上，取值为候选第一个）；`NO_MATCH`/`UNCLEAR` 时提交体只有 `{ verdict:'CORRECT' }`。
- 说错了：单选三项「是知识库里的另一个条目」「库里没有」「照片看不清，判不了」。条目项：「品种」`Select`（`config.species`，默认本记录品种，可改任意品种）+「条目」`Select`（`kbEntryOptions(品种)`，显示 `name（latin）`）；库里没有项：「名称」输入框（1～60 字，按 `Array.from` 计，超出提示「名称需 1～60 字」）；提交体分别为 `{ verdict:'WRONG', answer:{ type:'ENTRY', species_key, entry_id } }` / `{ …type:'NOT_IN_LIBRARY', name: 去首尾空白 }` / `{ …type:'UNCLEAR' }`。
- 按钮「提交判断」（未选完禁用）、「取消」。

- [ ] **Step 1: 写失败测试** `KbRecords.test.tsx`

```tsx
it('有判断权限默认看全公司，筛选拼进查询', async () => {
  const listJobs = vi.fn().mockResolvedValue({ items: [kbJob()], next_cursor: 'c2' })
  render(<KbRecords … config={kbConfig({ caps: { create: true, review: true } })} … />)
  await screen.findByText('小瓜虫 · 可能性较高'); expect(listJobs).toHaveBeenLastCalledWith({ scope: 'all', limit: 20 }, expect.any(AbortSignal))
  fireEvent.change(screen.getByLabelText('判断'), { target: { value: 'no' } }); fireEvent.click(screen.getByRole('button', { name: '查询' }))
  await waitFor(() => expect(listJobs).toHaveBeenLastCalledWith({ scope: 'all', reviewed: 'no', limit: 20 }, expect.any(AbortSignal)))
})
it('caps.review=false 不显示范围、只查 mine', async () => { /* config.caps={create:true,review:false} → 无「范围」控件；首次调用 { scope: 'mine', limit: 20 } */ })
it('加载更多带 cursor 并追加', async () => { /* 点「加载更多」→ 第二次调用含 cursor:'c2'；两页行都在 */ })
it('开始日期晚于结束日期不发请求', async () => { … expect(screen.getByText('开始日期不能晚于结束日期')).toBeVisible() })
it('行带 model 才多一列模型', async () => { /* 行含 model:'qwen3.8-flash' → columnheader「模型」与单元格可见；行无 model → 无此列 */ })
it('迟到的详情不覆盖当前抽屉', async () => {
  let resolveA!: (job: KbJob) => void
  const getJob = vi.fn((id: string) => id === 'a' ? new Promise<KbJob>(r => { resolveA = r }) : Promise.resolve(kbJob({ job_id: 'b', note: 'B 的备注' })))
  /* 列表两行 a、b：点 a → 关闭 → 点 b → resolveA(kbJob({ job_id:'a', note:'A 的备注' })) */
  expect(await screen.findByText('B 的备注')).toBeVisible(); expect(screen.queryByText('A 的备注')).toBeNull()
})
it('抽屉里没有 caps.review 时不出现判断按钮，判断行显示最新判断', async () => { /* review = 约定 §4 示例 → 「李四（公司）… 判断：说错了，正确答案：车轮虫」 */ })
it('updatedJob 就地替换行', () => { … })
```

`KbReviewForm.test.tsx`：

```tsx
it('说错了可选其他品种的条目', async () => {
  render(<KbReviewForm job={kbJob()} species={kbConfig().species} onSubmit={onSubmit} busy={false} />)
  fireEvent.click(screen.getByRole('button', { name: '说错了' })); fireEvent.click(screen.getByLabelText('是知识库里的另一个条目'))
  fireEvent.change(screen.getByLabelText('品种'), { target: { value: 'tilapia' } })
  const entry = await screen.findByLabelText('条目'); fireEvent.change(entry, { target: { value: (entry as HTMLSelectElement).options[1].value } })
  fireEvent.click(screen.getByRole('button', { name: '提交判断' }))
  expect(onSubmit).toHaveBeenCalledWith({ verdict: 'WRONG', answer: { type: 'ENTRY', species_key: 'tilapia', entry_id: expect.any(String) } })
})
it('库里没有：名称 1～60 字', () => { /* 空名称禁用；61 字提示「名称需 1～60 字」；'烂鳃病' → { verdict:'WRONG', answer:{ type:'NOT_IN_LIBRARY', name:'烂鳃病' } } */ })
it('照片看不清', () => { /* → { verdict:'WRONG', answer:{ type:'UNCLEAR' } } */ })
it('说对了默认第一个候选，可改第二个', () => { /* 两个候选；不改 → answer.entry_id=第一个；选第二个 → 第二个 */ })
it('库里没有匹配的结果判说对了不带 answer', () => { /* outcome NO_MATCH → { verdict:'CORRECT' } */ })
```

另在 `KbRecords.test.tsx` 加：「判断网络失败后再提交沿用同一 client_command_id」（断言 `reviewJob` 两次调用第 2 参的 `client_command_id` 相同）。

- [ ] **Step 2: 跑测试确认失败** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition/KbRecords.test.tsx src/kbRecognition/KbReviewForm.test.tsx` → FAIL。
- [ ] **Step 3: 实现** 三个文件（不改 CSS 文件）。
- [ ] **Step 4: 跑测试通过**（同 Step 2 命令）。
- [ ] **Step 5: 提交** `feat(admin-web): AI 识别记录、详情与判对错`

---

### Task T5: 页面容器与接入农事后台

**Files:**
- Create: `admin-web/src/kbRecognition/KbRecognitionPage.tsx`
- Modify: `admin-web/src/kb-recognition.css`（追加 `.kb-page`、`.kb-top`：两栏 `grid-template-columns:minmax(320px,2fr) minmax(0,3fr)`，≤1100px 单栏）
- Modify: `admin-web/src/FarmWorkspace.tsx:42`（`Tab` 加 `'kbRecognition'`）、`:47`（`tabs` 加 `['kbRecognition','AI 识别']`）、`:618`（组件属性加 `platformAdmin?: boolean`，默认 false）、`:633-636`（新增 `kbPending` 并入 `otherWorkspaceLocked`）、`:908`（`visibleTabs` 条件）、`:910`（`tabGroups` 的「资料与报告」末尾加 `'kbRecognition'`）、`:918` 附近（渲染）
- Modify: `admin-web/src/App.tsx:548`（`<FarmWorkspace platformAdmin={platformAdmin} />`）
- Test: `admin-web/src/kbRecognition/KbRecognitionPage.test.tsx`、`admin-web/src/FarmWorkspace.test.tsx`（新增一组用例）

**Interfaces:**
- Consumes: T1 `kbRecognitionApi`；T3 `KbStartPanel`、`KbLivePanel`；T4 `KbRecords`；T2 `KbEntryPreview`。
- Produces: `KbRecognitionPage({ client, company, userId, platformAdmin, units, onPendingChange }: { client: FarmClient; company: string; userId: string; platformAdmin: boolean; units: Array<{ unit_id: string; name: string }>; onPendingChange?: (pending: boolean) => void })`（默认导出）。

页面行为：
- 挂载读 `api.config()`：加载中 `Loading`「正在读取识别设置…」；403 →`EmptyState`「当前账号没有 AI 识别权限」；其他错误 `ErrorState` + 「重试」。
- `canCreate = config.caps.create`；`retryAllowed = config.caps.create && config.enabled`；范围选择由 `KbRecords` 读 `config.caps.review`。`permissions` 属性删去（页面不再看权限码）；`platformAdmin` 只用来挑提示措辞。
- 上半区左栏：`config.enabled=false` → `EmptyState` 标题「AI 识别暂未开放」、说明「开放后可在这里上传照片识别病虫害；以前的识别记录仍可查看。」；`!caps.create` → `role="note"` 一行：`platformAdmin` 为 true 时「平台账号只能查看和判断识别记录，不能发起或重新识别。」，否则「当前账号只能查看和判断识别记录。」；否则 `KbStartPanel`。右栏 `KbLivePanel`（只在 `canCreate` 时渲染）。
- 下半区 `KbRecords`；`KbStartPanel.onCreated` / `KbLivePanel.onJobChanged` / `KbRecords.onRetried` 统一更新“当前任务”与 `updatedJob`；`onOpenEntry` 打开 `KbEntryPreview`。
- `FarmWorkspace` 渲染：`{tab === 'kbRecognition' && <KbRecognitionPage key={company + ':' + bootstrap.member.user_id + '-kb'} client={client} company={company} userId={bootstrap.member.user_id} platformAdmin={platformAdmin} units={bootstrap.units.map(u => ({ unit_id: str(u.unit_id), name: str(u.name) })).filter(u => u.unit_id)} onPendingChange={setKbPending} />}`；`visibleTabs` 加条件 `(key !== 'kbRecognition' || platformAdmin || can('kb_recognition.create') || can('kb_recognition.review'))`（这是本地权限码唯一的用途）。

- [ ] **Step 1: 写失败测试** `KbRecognitionPage.test.tsx`

```tsx
it('平台超管按 config.caps 只读+判断：没有开始/重新识别', async () => {
  render(<KbRecognitionPage client={client(/* config caps={create:false,review:true}，列表含 UNKNOWN 记录 caps.retry=false,review=true */)} company="A" userId="p" platformAdmin units={[]} />)
  expect(await screen.findByText('平台账号只能查看和判断识别记录，不能发起或重新识别。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '开始识别' })).toBeNull(); expect(screen.queryByRole('region', { name: '发起识别' })).toBeNull()
  /* 打开该行 → 抽屉里有「说对了」，没有「重新识别」 */
})
it('enabled=false 显示暂未开放，记录照常', async () => { /* 「AI 识别暂未开放」可见；无「开始识别」；记录表行可见 */ })
it('caps.create=false、非平台：显示「当前账号只能查看和判断识别记录。」且有范围选择、默认全公司', async () => { … })
it('caps.create=true 才出现发起区', async () => { /* config caps={create:true,review:false} → region「发起识别」可见，无「范围」控件 */ })
it('发起成功后右侧开始轮询、记录表出现新行', async () => { /* fake timers；createJob → QUEUED j9；推 1 秒 getJob('j9') 被调用；表格出现 j9 行 */ })
it('点候选打开条目预览，内容来自打包知识库', async () => { /* 点「查看条目：小瓜虫」→ dialog 标题「小瓜虫」，含「用药与详细资料请在大屏「病虫害知识库」查看」 */ })
```

`FarmWorkspace.test.tsx` 新增（照 `:407-417` 的塘图能力用例写法）：

```tsx
it.each([[['kb_recognition.create'], true], [['kb_recognition.review'], true], [[], false]])('AI 识别分区按权限码 %j 显示', async (codes, visible) => {
  /* bootstrap.member.permissions = [...原权限, ...codes]；kb-recognition/config 返回 kbConfig() */
  await selectCompany()
  if (visible) { fireEvent.click(screen.getByRole('button', { name: 'AI 识别' })); expect(await screen.findByRole('region', { name: '识别记录' })).toBeVisible() }
  else { expect(screen.queryByRole('button', { name: 'AI 识别' })).toBeNull(); expect(calls.some(c => c.path.includes('/kb-recognition'))).toBe(false) }
})
```

- [ ] **Step 2: 跑测试确认失败** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition/KbRecognitionPage.test.tsx src/FarmWorkspace.test.tsx` → 新用例 FAIL。
- [ ] **Step 3: 实现** 页面、样式追加、`FarmWorkspace` 与 `App` 接线。
- [ ] **Step 4: 跑测试通过**：上条命令 + `VITE_ADMIN_MODE=demo npx vitest run src/App.routeChunks.test.tsx src/App.permissions.test.tsx src/spacing-tokens.test.ts`。
- [ ] **Step 5: 提交** `feat(admin-web): 农事后台新增「AI 识别」页面`

---

### Task T6: 全量本地验证

**Files:** 无新增改动（发现问题回到对应任务修）。

- [ ] **Step 1: 识别相关测试** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/kbRecognition src/FarmFilesKb.test.tsx src/FarmFilesLab.test.tsx src/FarmPondMaps.test.tsx src/FarmWorkspace.test.tsx src/spacing-tokens.test.ts` → 全部 PASS。
- [ ] **Step 2: 全量对比** `npm test 2>&1 | tee /tmp/kb-after.txt`；在基线提交（本分支开工点）同样跑一次存 `/tmp/kb-before.txt`；失败用例名单之差必须为空（基线 8 条 `CommandScreen.aeration` / `ScreenDisabledEntries` 失败保持原样，不新增）。
- [ ] **Step 3: 类型检查** `npm run typecheck` → 无输出、退出码 0。
- [ ] **Step 4: 构建** `npm run build:api` → 依次通过 validate-mode、`tsc -b`、`vite build`、`verify-css-order`、`verify-screen-map`（末行 `Existing map asset and lazy application reference verified`）。再确认知识库 JSON 没有进入 `FarmWorkspace` 首包：`ls -S dist/api/assets/*.js | head` 中含 `kbKnowledgeCatalog` 的应为独立 chunk（`grep -l "Ichthyophthirius" dist/api/assets/FarmWorkspace-*.js` 无结果）。
- [ ] **Step 5: 密钥自查** `git diff origin/main --stat -- admin-web` 只含本计划「文件结构」与各任务 Files 列出的文件；`git diff origin/main -- admin-web | grep -inE "secret|api[_-]?key|token=|sk-"` 无命中（夹具里的 `X-Farm-Media-Grant` 假值除外）。
- [x] **Step 6: 本机界面走查（`npm run dev:farm`，连本地后端，后端计划完成后做）**：普通成员发起→看到结果与小字；技术员判对错（三种说错）；只看职责看不到分区；平台超管进入公司只能看/判；关开关显示「暂未开放」；显微照片能点开大图并新窗口看原尺寸。结果记录到交接说明，不替代自动测试。

  **走查记录（2026-12-05，本机）**：实际用 `npm run dev:api` + `VITE_ADMIN_LOCAL_API=http://127.0.0.1:8942`（4192 端口，走真实 IAM 登录；`dev:farm` 不走 IAM 登录，不适用），后端为分支头 4ac7b12 的 IAM＋农事组合接口，独立本地库已按 090→092→091 迁移，识别进程用假模型（不读密钥、不联网）。全部通过：
  - 养殖员：上传 2 张 2400×1800 JPEG → 开始识别 → 「识别中…」→ 候选（缩略图、学名、可能性标签、理由）+ 照片类型 + 免责小字；点候选打开条目预览（图片、症状、确认方法、用药去大屏提示）；点照片弹出大图，「在新窗口打开原图」为 `_blank`/`noreferrer`，原图 2400×1800；对「结果未知」记录点重新识别生成新记录。养殖员无判断按钮。
  - 技术员：范围默认「全公司」；说错了 → 另一个条目（指环虫）/ 库里没有（不明寄生虫）/ 照片看不清，各显示「正确答案：…」；对「照片看不清」结果说对了；列表判断列随之更新。
  - 只看：无「AI 识别」分区，页面未出现 403。
  - 平台超管：只有记录区和「当前账号只能查看和判断识别记录。」，列表多「模型」列，详情无重新识别；说对了需从候选里选一个，保存后显示「（平台）」那条为最新判断。
  - 关开关：显示「AI 识别暂未开放」，旧记录仍可看，详情不显示重新识别。
  - 小问题（不影响使用，未改）：详情抽屉里照片缩略图与下方信息间距偏紧；开关关闭时「结果未知」记录的提示仍写「可以重新识别」（按钮已隐藏）；照片上传后的标签沿用通用文案「已校验，可用于业务记录」。

---

## 计划中的取舍

1. **入口位置**：做成 `FarmWorkspace` 的分区「AI 识别」，放「资料与报告」组（与「照片管理」「基地分布图」并列），不在左侧一级菜单新增页面——农事功能现在都这样挂，权限也由农事 bootstrap 的功能码判断。
2. **平台身份来源**：能否发起/看全部以 `config.caps` 为准；`App` 仍把 `isPlatformAdmin(user.roles)` 作为 `platformAdmin` 传进 `FarmWorkspace`（`PeopleWorkspace`、`CompanySettingsPage` 已是同样做法），只用于两件事：菜单分区可见（防止平台超管的 bootstrap 不带新权限码）、只读提示的措辞。服务端仍会用 403 `KB_RECOGNITION_PLATFORM_READONLY` 兜底。
3. **候选跳转**：农事后台没有知识库详情页（知识库在大屏、且大屏不加识别入口），所以做页面内只读「条目预览」抽屉，数据来自网页已打包的三份知识库 JSON，不显示用药；缩略图用已打包的 `pathogenMedia.ts`，不走 `GET /knowledge/pathogen-media/{文件名}`（同一批文件，省一次鉴权读取）。目录模块动态加载，不增加农事首包体积。
4. **判断历史**：约定的 Job 只带最新一条 `review`，页面只显示“最近判断”一行，不显示完整历史（主代理已裁定按约定，设计 §7.2 已改正）。
5. **详情抽屉不自动轮询**：只有右侧当前任务按约定轮询；抽屉里未完成的记录给「刷新」按钮，避免两处同时轮询同一任务。
6. **轮询中的错误**：网络/5xx 继续按节奏重试到 180 秒；401/403/404 立即停止并提示。超时后给「刷新结果」做单次读取，不重启自动轮询。
7. **照片移除**：`FarmFiles` 没有单张删除；本次只加「清空照片」（重挂上传组件）。已上传未使用的照片留在服务器上，属于设计 §5-5“不做删除”的范围。
8. **记录范围默认值**：`config.caps.review` 为 true 时默认「全公司」，否则固定「我的记录」（约定接口默认 `mine`，网页显式传 `scope`）。
9. **不做 demo 夹具**：`VITE_ADMIN_MODE=demo` 下 `App.tsx:548` 本来就不渲染 `FarmWorkspace`（显示“请使用在线管理模式”），农事页面没有 demo 数据；本功能同样只在 api 模式与 `dev:farm` 本地演练里出现，测试全部用模拟 `FarmClient`。
10. **字数计算**：备注 ≤200、名称 1～60 一律按 `Array.from(text).length`（码点）计，与 Python `len` 一致；与后端口径不一致时以后端 422 为准。
11. **关联选项**：用 bootstrap 的 `units`（需 `structure.unit.read`），文案写「塘或地块」以兼顾作物公司；没有该权限时不显示这个选择和筛选。

## 需要主代理/用户裁定

无（2026-12-05 主代理已裁定：判断历史按约定只显示最新一条；config 增加 `caps`；照片走 `access-url`，后端保证可读记录者可看照片）。
