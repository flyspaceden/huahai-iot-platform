# 预警系统重做 + 全部前端整体优化 设计文档（2026-11-18）

状态：待用户确认。分支：`claude/farm-redesign`（平台），`claude/mini-pond-board`（小程序）。
前置：塘总览 / 设备中心 / 人员 三个系统已于 2026-11-18 上线（见 `docs/plans/REDESIGN_STATUS_20261118.md`）。

---

## 1. 为什么做

**预警**：现在的预警按“可审计规则平台”搭建——两套规则来源、两个评价引擎、鱼种标准编译、基线、测点画像、天气源、资料导入、试算、演练，后端约 1.14 万行、约 33 张表、约 60 个接口。真正要紧的“塘出事 → 对的人知道 → 有人处理”反而最弱：

- 生产现状（2026-11-18 查询）：公司组合规则 0 条、鱼种标准 0 条，只有 1 口塘配了 2 条提醒（溶氧下限 5、pH 6.5–8.5）。252 条事件全是 11-13 盒子损坏时反复断连产生的“数据中断”，252 次通知全部 `SKIPPED / NO_ELIGIBLE_SUBSCRIBED_RECIPIENT`——**预警通知在生产上从未送达过任何人**。
- 微信小程序订阅消息是“点一次允许 = 一条”，没人攒授权就静默失败，且失败原因没有任何地方给人看。
- 预警只有“查看 / 停止本次提醒”，没有认领、处理、记录。
- 改配置、登记生产记录会把进行中的预警悄悄置为 RETIRED。
- 一台盒子掉线，每条规则各报一条；探头没绑定好就永远报“数据待核验”。
- 入口深（更多农事功能 → 预警 → 11 个子页），设置一个溶氧下限要点 5 层、填 10 个字段。

**前端**：用户反馈不同屏幕下文字换行错位、按钮/下拉/表格不适应。实测原因：后台 47 个样式文件约 450KB，字号 15 种以上（10–22px），断点 20 多种且各页各写，按钮/输入/下拉/表格/长文本处理都没有统一规则。小程序 60 个页面，问题同类。

**目标**：塘出事时可靠地通知到负责人、有人认领处理并留记录；设置只剩“预警列表 + 按塘提醒设置”；所有后台和小程序页面统一为简洁、现代、有科技感的“清透数据”风格（用户 2026-11-18 选定方向 B），在 1366 / 1440 / 1920 宽的电脑和手机上都不错位。

## 2. 目标 / 非目标 / 反目标

目标
1. 预警只剩 4 个概念：**塘提醒项**、**预警**、**接收人**、**处理记录**。
2. 打开一口塘的溶氧提醒 ≤ 3 步；收到提醒后认领、处理 ≤ 3 步。
3. 每条预警能看到“通知了谁、走哪个通道、送达没有”。
4. 有“发送测试提醒”，生产环境可自证通知链路通不通。
5. 三个通知通道：小程序订阅消息（现在就能用）、服务号模板消息（配置后启用）、短信（配置后启用），通道不可用时自动降级且可见。
6. 后台与小程序共用一套“清透数据”设计规则，所有现存页面迁移完成并通过多宽度检查。

非目标
- 不做 AI 诊断、天气预测预警、组合条件（氮磷 + 天气）规则；这些引擎冻结，不删数据。
- 不做语音电话通知。
- 本期不做服务号绑定流程的最终形态（用户“之后再设置”）；只做通道代码与可插拔的绑定接口，配置到位即可启用。

反目标（做到了也算失败）
- 再次出现“配了但其实收不到、也没人知道”。
- 预警在改配置或登记生产记录时无声消失。
- 新界面里任何一处文字被截断却看不到全文、或换行把布局挤乱。
- 为了“统一风格”把塘总览 / 设备中心 / 人员已验证的交互改坏。

## 3. 约束

- 生产库 PostgreSQL 16 强制 RLS；所有新表启用并 FORCE RLS，按 `organization_id` + 塘授权范围隔离，与现有 `tx.scope_sql` / `tx.resource` 模式一致。
- 每个迁移带 `rollback/*_down.sql`；旧预警表全部保留不删（冻结），回退 = 切回旧代码。
- API 进程与后台任务（`huahai-farm-evaluate` / `huahai-farm-notifications`）目前跑在不同 release；本次需同时发布 worker（此前只发布过 API）。
- 凭据（服务号 AppSecret、短信模板）只放服务器私密文件，权限 0600，与现有 `HUAI_FARM_WECHAT_LOGIN_FILE` / `HUAHAI_PHONE_CONFIG_FILE` 同模式；不进代码、不进文档。
- 前端不引入 UI 框架（无 antd/tailwind），沿用 React 19 + 原生 CSS；小程序为原生 WXML/WXSS。
- 测试：后端 pytest（本地 PG16 审计库）、前端 vitest + `tsc -b` + vite build、小程序 node:test（现有 73 个历史失败不计，失败集合不得变大）。

## 4. 方案比较

**预警重做**
- A. 在旧引擎上修补（改 mute、加认领字段、修 RETIRED）：改动小，但两套规则、编译、天气依赖、`_reserve` 里 80 行发送前校验都还在，复杂度和隐患不降，界面也简化不下来。
- B. **新建一条简单链路，旧链路冻结（选定）**：新表 + 新评价器 + 新通知分发；旧表、旧引擎代码保留但不再运行、不再暴露界面。旧事件只读归档。复用已证明可靠的部分：读数读取 RPC（`farm.pond_alert_observations` / `farm.overview_iot`）、指标目录、发件箱+会话锁的分发骨架、微信订阅发送器、阿里云短信发送器。
- C. 全部推倒连同读数链路重写：风险高、收益不比 B 多。

选 B：生产上旧引擎实际几乎没用（1 口塘 2 条规则），冻结它没有迁移负担；新链路从一开始按 4 个概念建模，界面才能真正变简单。

**前端整体优化**
- A. 逐页打补丁：工作量看似小，但规则仍散落，下次新页面照样错位。
- B. 换 UI 框架（antd 等）：一致性好，但要改写 157 个组件，打包体积和风格都受框架约束，和用户要的“清透数据”不完全贴合。
- C. **自建一套设计令牌 + 基础组件 + 全局兜底样式，再逐页迁移（选定）**：令牌和组件解决“规则统一”；全局兜底样式让未迁移页面也立刻少错位；逐页迁移时删除页面私有的字号/断点。

## 5. 预警：设计

### 5.1 概念与数据模型（新表，均在 `farm` schema，RLS 强制）

| 表 | 作用 | 关键字段 |
|---|---|---|
| `alert_defaults` | 公司级默认阈值（新塘开启提醒时预填） | organization_id, metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes, version |
| `alert_items` | **塘提醒项**：某塘某指标的提醒 | organization_id, unit_id, metric_code, enabled, warn_low/high, crit_low/high, sustain_minutes, version, updated_by |
| `alert_recipients` | **接收人**（按塘） | organization_id, unit_id, user_id, source(RESPONSIBLE 自动 / MANUAL 手动), created_by |
| `alerts` | **预警**（一件事） | alert_id, organization_id, unit_id, station_id, kind(WATER/DEVICE), metric_code, severity(WARNING/CRITICAL), condition(ACTIVE/RECOVERED/CLOSED), handling(NONE/CLAIMED/HANDLED), claimed_by/at, handled_by/at, peak_value, last_value, threshold_text, opened_at, recovered_at, closed_reason, gateway_id(设备类), revision |
| `alert_logs` | **处理记录 + 时间线**（只增不改） | log_id, alert_id, at, kind(OPENED/ESCALATED/NOTIFIED/NOTIFY_FAILED/CLAIMED/HANDLED/NOTE/RECOVERED/CLOSED/RULE_CHANGED), actor_id, measures text[], note, photo_ids, payload |
| `alert_deliveries` | 每人每通道每次发送 | delivery_id, alert_id, user_id, channel(MINIAPP/WECHAT_OA/SMS), purpose(OPEN/ESCALATE/REMIND/MANAGER/RECOVER/TEST), status(PENDING/SENDING/SENT/FAILED/SKIPPED), reason, attempts, provider_message_id |
| `alert_channel_bindings` | 服务号 openid ↔ 人（本期建表 + 接口，绑定流程后续） | user_id, channel, external_id, bound_at |
| `alert_evaluation_state` | 评价器每塘每指标的计时状态 | unit_id, metric_code, breach_level, breach_since, normal_since, last_observed_at |

小程序订阅授权继续用现有 `farm.pond_alert_subscriptions`（模板不变，只是新增“攒次数”和“剩余次数”展示）。

旧表（`pond_alert_settings / pond_alert_events / pond_alert_outbox / pond_alert_states / company_alert_rules*` 等）冻结：不删、不再写；旧 252 条事件仅在“历史”里作为“旧版记录”只读可查（或不展示，见 §9 待建者决定项）。

### 5.2 默认阈值（我的提议，用户可在“提醒设置”里改）

| 指标 | 预警 | 严重 | 持续 |
|---|---|---|---|
| 溶解氧 41206 | < 4 mg/L | < 3 mg/L | 5 分钟 |
| 水温 41201 | < 15 或 > 32 ℃ | < 12 或 > 34 ℃ | 15 分钟 |
| 水质 pH 41202 | < 6.5 或 > 9.0 | < 6.0 或 > 9.5 | 15 分钟 |
| 氨氮 41207 | > 0.5 mg/L | > 1.0 mg/L | 30 分钟 |
| 亚硝酸盐 41208 | > 0.2 mg/L | > 0.5 mg/L | 30 分钟 |

其他指标（浊度、盐度、TDS、蓝绿藻等）默认不开启，用户可手动添加。恢复判定：回到预警线以内并持续“持续时间”的一半（最少 2 分钟）——不再让用户填“恢复上下限”和三个“秒”。

现有那 1 口塘的 2 条规则迁移为该塘的 `alert_items`（溶氧预警下限 5，pH 6.5–8.5，严重线取默认），保证上线后不丢配置。

### 5.3 评价器（替换 `huahai-farm-evaluate` 中的旧任务）

- 每 30 秒一轮，每公司一个事务；读取已开启提醒项的塘的最新读数（复用现有读数 RPC）。
  - 读数在逐塘评价之前按基地一次取回，塘口和地块分开取（2026-12-23 改，原来逐塘取）；哪一次取数出错，那一次的塘就退回逐塘取，读不了的那口照旧只跳过它自己。
- **可信读数**：`quality=GOOD` 且探头归属已解析到该塘（`resolution_state=RESOLVED`）。校准状态不再作为门槛，未校准时在预警上附注“探头未校准”。归属未解析的探头不产生水质预警，而是在“提醒设置”和设备中心提示“本塘溶氧探头未绑定”。
- **一塘一指标一件事**：同一指标越限只有一条进行中的预警；从预警升到严重时就地升级（写 `ESCALATED` 日志并按严重级重新通知），不另开一条。
- 读数离线：不再按规则报“数据中断”。改为**设备类预警**：一台网关离线 ≥ 30 分钟报一条 `kind=DEVICE`（每网关一条），预警级，只走小程序 + 服务号、不发短信；同时显示在设备中心。网关离线期间，该网关下指标的水质预警保持原状态，附注“数据中断，最后读数 xx:xx”。
- **改配置不再静默关闭**：保存提醒项后，下一轮用新阈值重新判断；仍越限的保持进行中；删除/停用该指标时关闭并写 `RULE_CHANGED` 日志（“因修改提醒设置关闭”）。登记生产记录、转塘不影响预警。
- 恢复：持续回到正常 → `condition=RECOVERED`，写日志，通知认领人（仅小程序/服务号）。恢复即结束；再越限是新的一件事。

### 5.4 生命周期（用户看到的 4 个状态）

```
进行中（无人认领）──我来处理──▶ 处理中（某某）──填措施点“已处理”──▶ 已处理·观察中
      │                              │                                   │
      └──────────── 数值恢复正常 ─────┴───────────────────────────────────┴──▶ 已恢复（结束）
```
- 处理中/已处理期间若升级为严重，重新通知并回到醒目状态。
- 已恢复但从未有人处理的，列表显示“自动恢复·无人处理”。
- 处理措施预置：开增氧机 / 换水 / 停止投喂 / 减少投喂 / 用药 / 设备检修 / 误报 / 其他；可多选 + 备注 + 照片（复用现有照片上传）。

### 5.5 通知

接收人：默认 = 该塘的**塘负责人**（`member_responsibilities`）；塘无负责人时 = 公司负责人（拥有 `iot.alerts.configure` 的成员）。每塘可手动增删接收人（只能选有该塘权限的人）。

| 时机 | 预警级 | 严重级 |
|---|---|---|
| 开始 | 小程序 + 服务号 | 小程序 + 服务号 + **短信** |
| 升级为严重 | — | 小程序 + 服务号 + 短信 |
| 无人认领提醒 | 不重复 | 每 30 分钟一次，最多 3 次 |
| 无人认领升级到管理者 | — | 30 分钟仍无人认领 → 通知公司负责人（同通道） |
| 恢复 | 认领人（小程序 + 服务号） | 同左 |
| 有人认领后 | 停止对其他人的重复提醒 | 同左 |

通道降级：某人某通道不可用（无订阅次数 / 未绑定服务号 / 短信未配置）时记录 `SKIPPED + 原因` 并尝试他的其他通道；全部不可用时预警详情上醒目显示“王师傅：没有可用通知方式”。

通道实现：
- **小程序订阅**：沿用现模板。小程序在“处理 / 记录喂料 / 打开预警”等按钮点击时顺带请求授权攒次数；“我的”和“提醒设置”显示“还能收 N 条提醒”。
- **服务号模板消息**：新 `WechatOfficialAccountSender`，`getStableAccessToken`（不挤掉其他系统的 token），消息点开跳小程序预警详情页。配置文件 `HUAI_FARM_ALERT_OA_FILE`（appid/secret/template_id/字段映射/miniprogram 跳转）。未配置 = 通道不可用。绑定（openid ↔ 人）本期只建表与内部接口，流程后续定。
- **短信**：复用 `AliyunSmsSender`，需要用户另申请“通知类”模板；配置文件 `HUAI_FARM_ALERT_SMS_FILE`（模板号、签名）。未配置 = 通道不可用。同一预警同一人短信至多 1 条（升级除外），每公司每日短信上限 200 条（防失控）。
- 分发进程（替换 `huahai-farm-notifications` 中旧任务）：发件按 `alert_deliveries` 逐条，会话锁防并发，失败可重试 3 次（仅可重试错误），结果写回并在时间线可见。

**发送测试提醒**：提醒设置页按钮，给“我自己”按全部可用通道各发一条【测试】消息，页面实时显示每个通道的结果（已送达 / 失败原因 / 未配置）。

### 5.6 权限
- 看预警：`iot.alerts.read` + 塘授权；认领/处理：同上（处理人必须能看这口塘）。
- 改提醒设置、改公司默认值、管接收人：`iot.alerts.configure`（公司负责人默认有）。
- 测试提醒：任何有 `iot.alerts.read` 的人只能发给自己。

### 5.7 接口（新，`/api/iot/farm/v1/organizations/{org}`）
- `GET /alerts?status=active|handling|ended&unit_id=&kind=` 列表 + 计数
- `GET /alerts/{id}` 详情（含时间线、通知结果、近 2 小时曲线）
- `POST /alerts/{id}/claim`、`POST /alerts/{id}/handle`（措施、备注、照片）、`POST /alerts/{id}/notes`
- `GET/PUT /units/{unit}/alert-items`、`GET/PUT /units/{unit}/alert-recipients`
- `GET/PUT /alert-defaults`
- `POST /alert-test`（发给自己）
- `GET /me/alert-channels`（我的通知通道状态：小程序剩余次数、服务号是否绑定、短信是否可用）
- 写操作全部 `client_command_id` 幂等 + `version` 乐观锁，沿用现有模式。nginx 两层白名单同步加路由。

### 5.8 界面

后台：
- 侧栏新增一级 **“预警”**（带红点计数），下设 **预警列表**、**提醒设置**。
- 预警列表：顶部三个计数（进行中 / 处理中 / 今日已恢复），分段切换；每行严重度色条 + 塘 + 指标 + 当前值/阈值 + 持续时长 + 状态 + 主按钮（我来处理 / 查看）。点开右侧抽屉：数值大字、曲线、时间线、通知结果、处理表单。
- 提醒设置：左侧塘列表（显示每塘已开几项、有无接收人、探头绑定问题），右侧该塘提醒项表格（开关 + 预警线 + 严重线 + 持续），接收人，“发送测试提醒”。顶部“公司默认值”入口。
- 塘总览卡片显示预警红点，塘详情抽屉加“提醒”页签直达该塘设置。
- “安全告警”改名“系统安全事件”（它是 `iot.alerts` 安全审计，与养殖预警无关）。

小程序：只保留 3 个预警页：
- **预警**（进行中 + 历史，同一数据源，替换 `aiDetection` 下的列表和 `history` 的旧接口读数）
- **预警详情**（数值、曲线、时间线、我来处理 / 已处理表单）
- **本塘提醒**（指标开关与阈值、接收人、剩余提醒次数、测试提醒）

下线页面：`alertResources, alertSettings, alertRules, alertRuleEdit, alertPlan, alertExplanation, alertSimulation, alertSources, alertBaselineEdit, alertWeatherEdit, alertImports, alertImportDetail, alertImportCandidate, sourceStages, alertPoints, pondStandards`（从 app.json 移除，代码移入 `legacy/` 不打包或直接删除见 §9）。后台下线：“更多农事功能”里的预警/规则/鱼种标准/基线/测点/气象/导入/试算子页，“旧版功能（待下线）”4 页（生产批次、投喂计划、水体观测与历史、补充配置草稿）。下线 = 不出现在导航与路由；后端接口保留不删。

## 6. 前端整体优化：设计

### 6.1 视觉方向：清透数据（方向 B）
浅色底、细线条、单一青绿强调色；大号等宽对齐数字承担重点；红/橙/绿只用于状态。参考稿：<https://claude.ai/artifact/EBn5NdZ3JZpohhwmZb2b1h> 方向 B。

### 6.2 设计令牌（后台 `admin-web/src/design/tokens.css`，小程序 `app.wxss` 同名变量）
- 颜色：`--bg #F5F7F8`、`--surface #FFFFFF`、`--line #E2E7EA`、`--ink #0F1B23`、`--muted #5A6A75`、`--accent #0E8586`、`--accent-weak #EAF4F4`、`--crit #D3261C`、`--warn #B86E00`、`--ok #13805B`（文本对比度 ≥ 4.5:1）。
- 字号 6 级：12 / 13 / 14（正文）/ 16 / 20 / 28（数字大字另有 40）；字重 400/500/600/700。
- 间距 4 的倍数：4 8 12 16 20 24 32 40；圆角 6 / 10 / 14；阴影 2 级。
- 断点 3 个：`sm ≤ 640`、`md ≤ 1100`、`lg ≥ 1440`；禁止页面私有断点。
- 字体：Inter + 系统中文（PingFang SC / Microsoft YaHei），数字 `tabular-nums`。不依赖外网字体（生产内网与小程序都不加载 Google Fonts，Inter 若不可用回落系统字体）。

### 6.3 基础组件（后台 `admin-web/src/design/`）
Button（主/次/文字/危险，sm/md，loading 禁用）、IconButton、TextField、Select、NumberField（带单位）、Switch、Checkbox、Tabs/Segmented、Table（固定表头、列最小宽度、超宽横向滚动容器、单元格省略 + 悬停全文、空/加载/错误三态）、Tag/StatusPill、Card、KPI、PageHeader（标题 + 说明 + 右侧操作，窄屏自动换行到下方）、Toolbar（筛选区自动换行）、Drawer、Dialog、EmptyState、Toast、FormRow（标签在窄屏时上置）。

文字规则写进组件：
- 标签、按钮、表头、状态 pill：不换行，超长省略并有 `title` 全文。
- 正文、说明、备注：允许换行，`overflow-wrap:anywhere`。
- flex/grid 子项默认 `min-width:0`，杜绝撑破。
- 数字列右对齐、等宽。

### 6.4 全局兜底
`base.css` 在所有页面样式之后加载，统一 `button / input / select / textarea / table / th / td` 的字号、行高、内边距、换行策略，让尚未迁移的页面也立即减少错位。

### 6.5 迁移
- 顺序：外壳（侧栏、登录、页面框架）→ 预警新页 → 塘总览 / 设备中心 / 人员 → 其余在用页面（运营总览、公司管理、人员高级设置、后台登录账号、基地、新增网关接入、设备技术设置 6 页、更多农事功能剩余子页、检测档案、待审批、建议审核、数据治理 4 页、系统 4 页）。
- 每页：换用基础组件，删除页面私有字号/断点/颜色，长文本按 §6.3 规则处理。
- 小程序：`app.wxss` 令牌 + 通用类（按钮、卡片、单元格列表、标签、空状态、底部操作栏），60 页中保留的约 44 页逐页迁移；底部 tab 保持 工作台 / 我的塘 / 照片 / 我的。

### 6.6 验收方法
- 自动检查脚本（本地 vite + mock 数据 与 生产只读浏览）：每页在 1280、1366、1440、1920 和 390（手机）宽度下遍历，检测 `scrollWidth > clientWidth` 的文本节点、被裁剪且无 `title` 的元素、元素重叠、页面横向滚动；结果为 0 才算通过。
- 人工：部署后用浏览器在生产页面逐个点按钮（用户已授权的实测）。
- 小程序：开发者工具编译 + 截图检查主要页面。

## 7. 上线与回退
1. 迁移 SQL（新表 + 旧 1 塘规则迁移 + 默认值）；回退脚本删除新表。
2. 发布 API 与 worker 同一 release；`evaluate`、`notifications` 两个 runtime 任务切到新实现；回退 = drop-in 指回旧 release。
3. nginx 两层白名单加新路由；前端资源增量上传后切 index.html；小程序上传开发版。
4. 旧引擎停止运行后，旧表冻结只读。

## 8. 已由用户决定
- 预警按 4 概念重做（逻辑、操作、体验全部）；旧预警子页和“旧版功能”4 页直接下线。
- 紧急通知：服务号与短信都可以，配置“之后再设置”；先把通道做好、配置到位即启用。
- 视觉方向 B（清透数据），且覆盖所有后台与小程序页面，不只预警。
- 异常只提醒、不拦截保存（沿用此前生产记录的决定）。

## 9. 留给建造者决定（我的判断，已在文中标注）
- 默认阈值数值（§5.2），上线后用户可改。
- 恢复判定 = 持续时间的一半（最少 2 分钟）。
- 严重级无人认领：30 分钟间隔、最多 3 次，30 分钟后升级到公司负责人。
- 短信每公司每日上限 200 条。
- 校准状态不作为告警门槛，只做附注。
- 旧 252 条离线事件：不迁移、不展示（都是盒子损坏期间的测试噪声）；表保留可查。
- 下线的小程序页面代码直接删除（git 历史可找回），后台下线页的组件同样删除，后端接口保留。

## 10. 审查后补充（builder check 2026-11-18）

1. **旧预警表的其他读取方全部改读新表 `alerts`**（建造者决定）：工作台总览 `overview._current_alerts`、大屏 `screen_ponds`（列表 / 详情 / 严重预警）、质量与追溯报告 `quality_report_facts`（报告依据改为“期间预警清单：指标、阈值、峰值、持续、处理措施与处理人”，不再引用 rule_id/rule_version）、小程序 `platform/alerts` 分包（改读新接口或随旧预警页一起下线）。
2. **分两批上线**（建造者决定）：第一批 = 预警重做 + 设计底子 + 外壳（侧栏/登录/框架）+ 塘总览/设备中心/人员；第二批 = 其余所有页面。手机 390 宽度：所有页面不得出现整页横向滚动和文字重叠（宽表在自身容器内横向滚动）；细致的手机排版只要求常用页（预警、塘总览、设备中心、人员、运营总览）。
3. **大屏纳入改造**（用户 2026-11-18：大屏本身支持亮/暗切换）：保留现有亮暗切换（默认暗色）；亮色用“清透数据”令牌，暗色做一套同结构的暗色令牌（状态红/橙/绿与后台一致）；两种模式都修文字溢出与错位，并在 1920 与 3840 宽下检查。`base.css` 的全局兜底按作用域生效，不改坏大屏的专用样式。
4. **老版本小程序过渡**（建造者决定）：旧预警写接口（species-alerts、units/{id}/alert-rules、alert-rules、alert-baselines、alert-points、alert-imports 等 PUT/POST）上线后返回 410 `UPGRADE_REQUIRED`“预警已升级，请更新小程序”；旧读接口返回空列表 + 同样提示。避免“配了却不会提醒”。
5. **设备类预警范围**（建造者决定）：只对“下面有已开启提醒项的塘”的网关报；连续无数据 ≥ 30 分钟报一条预警级设备预警，恢复数据即结束。设备中心状态命名不变（30 分钟“数据延迟”、6 小时“离线”），设备卡片上额外显示“已触发离线预警”。处理设备预警时选“设备检修”，表单提供“同时生成报修工单”勾选（默认勾选），复用 `device_work_orders`。
6. **可信读数路径**：生产核查（2026-11-18）唯一配置规则的“阳江永兴水产 · 测试1塘”读数为 `resolution_state=RESOLVED`，全库 `unit_point_bindings` 为 0 条。新评价器只认 RESOLVED；不支持旧手工绑定。
7. **生产基线更正**：塘总览 / 设备中心 / 人员已于 2026-11-18 部署（备份 `/data/backups/huahai-redesign-release-20261118`，迁移 next/001–004 已执行，API release `farm-20261118-redesign-api`）；`REDESIGN_STATUS_20261118.md` 中“未部署”的描述已过期，随本次计划一起更新。新迁移从 `next/005` 起编号。回退：API 指回 `farm-20261118-redesign-api`（drop-in），worker 指回当前 `farm-20261107` release 下的旧任务，迁移跑 `rollback/005+_down.sql`。worker 此次为首次随新代码发布。

## 11. 待用户决定
- 无（全部已定）。
