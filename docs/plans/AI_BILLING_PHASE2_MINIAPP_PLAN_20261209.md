# AI 收费系统第二期 · 小程序部分 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 小程序“我的”页出现“AI 会员”：公司成员能看状态和本周百分比；公司最高权限能勾选塘和地块提交开通、续费、加塘、加量申请；AI 功能被拒绝时给出明确提示和入口。

**Architecture:** 新分包 `membership`（3 个页面）+ 一个纯函数服务文件；所有数据来自平台仓库第二期计划 Task 9 的公司路由；小程序不算价格、不判断能不能用，只显示后台给的结果。

**Tech Stack:** 微信小程序原生（WXML / WXSS / JS）；测试用 `node --test` 和仓库现有的假 `wx` 夹具。**不新增依赖。**

**Spec:** 平台仓库 `docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md` 第 6.4、11 节；样稿 `docs/plans/mockups/ai-billing-phase2-20261209.html` 的“小程序（公司）”“被拦时的提示”两个视图；接口见平台仓库 `docs/plans/AI_BILLING_PHASE2_PLAN_20261209.md` 的“共用约定 E”。

**仓库：** 小程序仓库（本机现有检出 `huahai-iot-miniapp-release-20261208-koi-monthly`，main @ `4940705`）。开工时从它的 `origin/main` 新开工作区和分支 `claude/ai-membership`。**依赖：** 平台计划的 Task 7、Task 9 已合并到本地可联调的后端。

## Global Constraints

- 页面上只显示百分比和“周一 0 点重置”，不显示点数、token、单次消耗。
- 只有 `can_manage` 为真的人能看到办理按钮；普通成员**不发**只限最高权限的请求（小程序会把公司接口的 403 当成授权失效）。
- AI 功能被拒绝是 HTTP 402，原因码 `AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED`，文字用后台回的中文 `message`。
- 说“塘”的地方，地块同样适用；列表里塘和地块并列显示。
- 金额后台给的是分，显示成“1,234.50 元”。
- `services/api.js` 属 L2：改动要单独一个提交并在说明里写明。主包超过 2 MB 就停下报告。
- `git push`、上传微信、设体验版、提审、发布，每一步都先问用户；`miniprogram/config.js` 不进 git。
- 不要过度测试：每个任务 2–4 条用例。
- 提交信息末尾加 `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`。

## Review Focus

1. 普通成员打开“AI 会员”→ 只有总览，没有任何办理按钮，也没有发出办理类请求。Task 1 `test_member_sees_overview_only`。
2. 收费服务暂时不可用（总览回 `unavailable=true`）→ 页面显示“暂时看不到会员状态”，不报错、不踢出登录。Task 1 `test_unavailable_is_not_an_error`。
3. 没核定的塘不能勾选；一个都没勾时不能提交。Task 2 `test_unverified_cannot_be_picked`。
4. 连点两次“提交申请”→ 只发一次请求（同一个 `client_command_id`）。Task 2 `test_submit_once`。
5. 拍照识别被 402 拒绝 → 显示后台的中文提示和“去开通 / 去续费 / 加量”入口，不显示“识别失败”。Task 3 `test_recognition_denied_shows_entry`。

## 查实的现状（小程序 main 4940705）

- 分包在 `miniprogram/app.json` 的 `subPackages`（现有 `people`、`platform`、`insurer`、`koi`、`recognition`、`planting`）；`tests/verify-subpackages.test.cjs` 对分包页面清单有断言。
- “我的”页菜单：`pages/user/index.wxml` 里的 `<button class="ui-row-link account-link" data-url=… bindtap="go">`，显示条件在 `index.js` 里算（例：`people.show`）。
- 发请求：`f.api.get(path)` / `f.api.post(path, data)`，自动加 `/organizations/{公司}`；页面不能自己写公司前缀。
- 出错对象：`{ message, reason_code, status, detail }`；后台回了中文 `message` 就用它。402 不会触发“授权失效”，403 会（豁免名单 `KEEP_AUTHORIZATION_ANY = /^\/ai-reports(?:\?|$)/`，`services/api.js:12`）。
- 是不是最高权限：`bootstrap.member.is_company_permission_owner === true`（`pages/user/index.js:58`）。本计划以后台回的 `can_manage` 为准。
- 拍照识别的报错文字：`services/recognition.js:20-32` 的 `ERROR_TEXT` 和 `:210` 的 `errorText(error)`；提交页 `recognition/create/index.js:169-180`。
- 锦鲤评分：`services/koi-fish.js:30` `requestScore`；`koi/fish/score/index.js:129-148`、`koi/fish/detail/index.js:367-379`；通用报错 `services/labels.js:17-50` `displayError`。
- 页面样式模板：`koi/monthly/index.*`（加载 / 空 / 出错三态）和 `services/koi-monthly.js`（纯函数 `view()`、`fetch()`）；测试模板 `tests/koi-monthly.test.cjs`、夹具 `tests/production-page-harness.js`。
- 命令：`cd miniprogram && npm test`、`npm run check`；全量 `TZ=Asia/Shanghai node scripts/ci-test.js`。

## 接口（后台已实现，路径不带公司前缀）

| 调用 | 应答 `data` |
|---|---|
| `GET /ai-membership` | `{status,expires_at,days_left,percent,warn,resets_at,bonus_notice,entitled_count,can_manage,pending_orders,unavailable?}`；`status` ∈ `NONE/TRIAL/GIFT/ACTIVE/EXPIRING/EXPIRED` |
| `GET /ai-membership/objects` | `{items:[{unit_id,name,unit_type,verified,category_name,area_value,area_unit,units,monthly_fen,entitled,entitled_until}]}` |
| `POST /ai-membership/quote` | 请求 `{kind,cycle?,object_ids?,addon_ratio?}` → `{list_fen,discount_fen,promotion,payable_fen,covers_from,covers_until,items}` |
| `GET /ai-membership/orders` · `POST /ai-membership/orders` · `POST /ai-membership/orders/{id}/cancel` | 订单 `{order_id,kind,cycle,status,list_fen,discount_fen,promotion_name,payable_fen,covers_until,hold_until,created_at,items}`；建单请求 = 报价请求 + `client_command_id` |

`kind` ∈ `OPEN/RENEW/ADD_OBJECT/ADDON`；`cycle` ∈ `MONTH/YEAR`；订单 `status` ∈ `PENDING/ACTIVE/CANCELLED/REFUNDED/PARTIALLY_REFUNDED`。

## 任务总览

| 任务 | 内容 | 依赖 | 分档 |
|---|---|---|---|
| 1 | 分包、服务文件、总览页、“我的”页入口、403 豁免 | — | L2（`api.js`） |
| 2 | 开通 / 续费 / 加塘 / 加量 和 “我的申请” | 1 | L1 |
| 3 | 被拒绝时的提示和入口 | 1 | L1 |
| 4 | 验证和发布说明 | 全部 | — |

2 和 3 可并行（文件不重叠）。

---

### Task 1: 分包、总览页、入口

**Files:**
- Create: `miniprogram/services/membership.js`、`miniprogram/membership/index/index.{js,wxml,wxss,json}`、`tests/membership.test.cjs`
- Modify: `miniprogram/app.json`（加分包 `membership`，页面 `index/index`、`open/index`、`orders/index`；后两个页面本任务先放最小可用的空壳，Task 2 填内容）、`miniprogram/pages/user/index.{wxml,js}`、`miniprogram/services/api.js`、`tests/verify-subpackages.test.cjs`

**Interfaces:**
- Produces（`services/membership.js`，都是纯函数，Task 2、3 用）：
  - `fetchOverview(f) -> Promise<object>`（`GET /ai-membership`）
  - `overviewView(data, now) -> { statusText, statusTone, expiresText, percent, percentTone, warnText, resetText, bonusText, canManage, pending: [...], unavailable }`
  - `fenText(fen) -> string`
  - `orderView(order) -> { title, statusText, statusTone, amountText, noteText, canCancel }`
  - `denialEntry(reasonCode, canManage) -> { text, url } | null`：`AI_NOT_ENTITLED` →“去开通”、`AI_EXPIRED` →“去续费”，都指向 `/membership/open/index`；`AI_QUOTA_EXHAUSTED` →“加量”，指向 `/membership/open/index?kind=ADDON`；`canManage` 为假时 `{ text: '请联系公司管理员', url: '' }`；其他原因码回 `null`。

**改动**
- 状态文字：`NONE` 未开通、`TRIAL` 试用中、`GIFT` 赠送中、`ACTIVE` 已开通、`EXPIRING` 已开通、`EXPIRED` 已到期；`days_left ≤ 7` 时（不管哪种状态）加一句“还有 N 天到期”。`percent` 为 `null` 时不显示百分比条；`warn` 时“本周额度即将用完”；`bonus_notice` 时“本周额度已用完，已免费为你加量一次。以后用完可以购买加量包。”；`resets_at` 一律显示成“周一 0 点重置”。
- 总览页照 `koi/monthly/index` 的三态写法。`canManage` 为真时显示按钮：续费 / 加塘 / 加量 / 我的申请（`NONE`、`EXPIRED` 时显示“去开通”）；为假时显示“开通、续费、加量由公司管理员办理”。
- “我的”页：有公司的用户都显示“AI 会员”入口（`data-url="/membership/index/index"`），平台管理员身份下不显示。
- `services/api.js`：`KEEP_AUTHORIZATION_ANY` 改成同时匹配 `/ai-membership` 开头的路径（单独一个提交，L2）。

- [ ] **Step 1: 写失败测试** `tests/membership.test.cjs`：
  - `overviewView` 对 `{status:'EXPIRING',days_left:5,percent:86,warn:true}` → `expiresText` 含“5 天”、`percentTone === 'warn'`；对 `percent:null` → `percent === null`。
  - `test_member_sees_overview_only`：用夹具加载总览页，后台回 `can_manage:false` → 页面数据 `canManage === false`，`requests` 里只有 `GET /ai-membership`。
  - `test_unavailable_is_not_an_error`：后台回 `{unavailable:true}` → `unavailable === true`、没有错误态。
  - `denialEntry('AI_QUOTA_EXHAUSTED', true).url` 含 `kind=ADDON`；`denialEntry('AI_NOT_ENTITLED', false).url === ''`。
  - 夹具对 `/ai-membership/orders` 回 403 → `stored` 里没有 `authorization-blocked`。
- [ ] **Step 2: 跑测试确认失败** — `cd miniprogram && node --test ../tests/membership.test.cjs`
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试和检查** — 同上，再 `npm run check`、`node --test ../tests/verify-subpackages.test.cjs`
- [ ] **Step 5: Commit**（两个）— `fix(api): AI 会员接口的 403 不算授权失效`、`feat(membership): AI 会员总览页和入口`

### Task 2: 开通、续费、加塘、加量、我的申请

**Files:**
- Modify: `miniprogram/membership/open/index.{js,wxml,wxss,json}`、`miniprogram/membership/orders/index.{js,wxml,wxss,json}`、`miniprogram/services/membership.js`、`tests/membership.test.cjs`

**Interfaces:**
- Consumes: Task 1 的 `fenText`、`orderView`。
- Produces: `fetchObjects(f)`、`quote(f, payload)`、`submitOrder(f, payload, commandId)`、`fetchOrders(f)`、`cancelOrder(f, orderId)`；`pickView(items, picked, kind) -> { rows: [{ id, name, sub, priceText, checked, disabled, hint }], count }`。

**改动**（样稿 ②③④）
- `open/index` 接收 `kind`（缺省时：总览状态 `NONE` / `EXPIRED` → `OPEN`；否则由入口按钮带上 `RENEW` / `ADD_OBJECT` / `ADDON`）。
  - `OPEN` / `RENEW`：列出公司的塘和地块，每行“名称 · 类别 · 核定面积 · N 单元 · X 元/月”；没核定的置灰，写“待平台核定，暂时不能开通”；`RENEW` 默认勾上已开通的。选月付 / 年付。勾选或周期一变就重新要报价（防抖 300 毫秒）；底部显示原价、优惠名称和减多少、应付。
  - `ADD_OBJECT`：只列已核定、还没开通的；不选周期。
  - `ADDON`：两个档位按钮（+50%、+100%），各自显示报价。
  - “提交申请”：进页面时生成一个 `client_command_id`，提交期间按钮禁用；成功后跳到 `orders/index`。409（已有待确认的申请）时显示后台的中文提示并给“查看我的申请”。
- `orders/index`：待确认到账 / 已生效 / 已取消；待确认的显示“保留到某天”和“撤回申请”（确认弹窗）；顶部固定一句“已提交。平台确认到账后立即生效。”加联系方式（文案先写“请联系平台”，放在 `services/membership.js` 的一个常量里，方便以后改）。
- 这两个页面开头都先看 `can_manage`（从总览接口取），为假就回到总览页，不发其他请求。

- [ ] **Step 1: 写失败测试**：`test_unverified_cannot_be_picked`（`pickView` 对 `verified:false` 的行 `disabled === true`；一个都没勾时页面的 `canSubmit === false`）；勾两个对象 → `POST /ai-membership/quote` 的 `object_ids` 是这两个；`test_submit_once`（连调两次提交 → `requests` 里 `POST /ai-membership/orders` 只有 1 条）；撤回 → `POST /ai-membership/orders/{id}/cancel`。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试和 `npm run check`**
- [ ] **Step 5: Commit** — `feat(membership): 开通、续费、加塘、加量申请和我的申请`

### Task 3: 被拒绝时的提示和入口

**Files:**
- Modify: `miniprogram/recognition/create/index.{js,wxml}`、`miniprogram/koi/fish/score/index.{js,wxml}`、`miniprogram/koi/fish/detail/index.js`、`miniprogram/services/labels.js`，以及显示质量报告“AI 解读”状态的那个页面（实施时用 `AI 解读` 搜出来）、`tests/membership.test.cjs`

**Interfaces:**
- Consumes: Task 1 的 `denialEntry`、`fetchOverview`（取 `can_manage`）。

**改动**（样稿“被拦时的提示”视图）
- 拍照识别提交：`catch` 里先看 `error.reason_code` 是不是三个 `AI_*` 之一；是就显示后台的中文 `message` 和一个入口按钮（`denialEntry` 的结果；需要 `can_manage` 时调一次 `fetchOverview`，失败就当普通成员），不走原来的“识别失败”文案，也不清空已选照片。
- 锦鲤评分两处同理：评分页显示提示和入口；详情页的 `startScore` 在 `fail` 里处理这三个原因码（弹窗两个按钮：入口文字 / 取消），返回 `true` 以免再弹通用提示。
- `labels.js` 的 `known` 加这三个原因码的兜底中文（后台没回 `message` 时用）：“还没开通 AI 会员”“AI 会员已到期”“本周 AI 额度已用完，周一 0 点重置”。
- 质量报告的 AI 解读位置：解读状态的原因是这三个之一时，显示对应的一句话（不是“AI 解读失败”），最高权限加一个入口。
- 任务结果页（拍照识别记录里因被拒而结束的任务）：原因是这三个之一时显示同样的话。

- [ ] **Step 1: 写失败测试**：`test_recognition_denied_shows_entry`（提交回 402 `AI_NOT_ENTITLED` + 中文 message，总览回 `can_manage:true` → 页面数据里有该 message 和指向 `/membership/open/index` 的入口，照片列表没被清空）；评分页回 402 `AI_QUOTA_EXHAUSTED`、`can_manage:false` → 入口文字是“请联系公司管理员”。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试和 `npm run check`**
- [ ] **Step 5: Commit** — `feat(membership): AI 功能被拒绝时的提示和入口`

### Task 4: 验证和发布说明

- [ ] **Step 1: 全量** — `TZ=Asia/Shanghai node scripts/ci-test.js`、`cd miniprogram && npm run check`；和 main 上已知的失败（`legacy-known-failures.txt`）对比，只报新增的。
- [ ] **Step 2: 看包大小**：主包不超过 2 MB（本计划只在主包里改了“我的”页和几个服务文件）；超了就停下报告。
- [ ] **Step 3: 本机联调**（开发者工具 + 本地后端，后端按平台计划 Task 15 的本机环境）：普通成员只看到总览；最高权限勾一口塘和一个地块提交年付申请 → “我的申请”出现待确认；平台确认后总览变“已开通”；换“真拦截”后在没开通的塘提交拍照识别 → 出现提示和“去开通”。
- [ ] **Step 4: 写发布说明** `docs/releases/` 下新增一篇（改了什么、依赖后端哪个版本、`api.js` 的 L2 改动、怎么回退到上一个版本号）；更新 `docs/README.md` 里的路由数。
- [ ] **Step 5: Commit** — `docs: AI 会员（第二期）发布说明`。**不上传、不推送**，等用户同意。

---

## 计划中的取舍

- 页面上的名字暂用“AI 会员”，联系方式暂写“请联系平台”（设计第 14 节待定 7、8）；都集中在一个常量里，定了以后改一处。
- 办理按钮显示与否只看后台回的 `can_manage`，不在小程序里另算权限。
- 第三期的“微信支付”按钮会加在 `orders/index` 和提交成功之后，本期不留空按钮。

## 需要用户裁定 / 同意

- 推送、上传微信、设体验版、提审，每一步当次同意。
- `services/api.js` 的改动（L2）。

## 验证记录

（Task 4 填写）
