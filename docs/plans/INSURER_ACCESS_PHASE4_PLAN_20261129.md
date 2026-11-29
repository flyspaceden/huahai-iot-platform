# 保险公司查看授权 第 4 期：给保险公司的人发预警提醒 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 被授权的塘出水质预警、预警升级、恢复正常时，对这口塘开了“预警”的保险公司在用人员收到微信提醒（服务号模板消息和小程序订阅消息），点开进小程序的保险预警详情。保险人员在“我的”页绑定一次服务号、能开关提醒。养殖公司在任何页面都看不到保险公司的人。

**Architecture:** 保险公司的绑定、订阅额度、发送记录各用一张**平台级的新表**，不进养殖公司名下的 `farm.alert_channel_bindings` / `farm.pond_alert_subscriptions` / `farm.alert_deliveries`，也不往 `farm.alert_logs` 写“已通知谁”。运行账号不直接读写这三张表，全部经数据库函数。通知进程在处理一家养殖公司的预警时，顺带调函数给保险接收人排队、取到期的、发送、回写。通道的“发出去”那一步复用现有代码，收件人地址由保险的表给。

**Tech Stack:** PostgreSQL（迁移 076）、Python（通知进程和农事接口）、微信小程序原生、React（后台人员表多显示两项）。

**Spec:** `docs/plans/INSURER_ACCESS_DESIGN_20261128.md` §10、§12.2 六、§3 第 8–10 条。

**与设计稿不同的一处**：§12.2 六写“保险接收人的发送记录照常落在塘所属公司名下，但不能出现在养殖公司能看到的任何发送记录页面里”。查实后做不到：预警详情直接列出这条预警名下的全部发送记录，处理过程里还会写“已通知 某某·微信”（真实姓名），小程序和后台都显示（`alert_cases.py:351-400`、`alert_delivery.py:325-348`）。所以改成单独存。设计稿 §2 的“养殖公司看不到保险公司的人”优先。

## Global Constraints

- 第 2 期计划的 Global Constraints 全部适用（只在本机、两个仓库、白名单、不要过度测试、提交格式）。
- 本期依赖第 2 期的 Task 1（`insurer_api`、`Ctx`、空壳 `insurer_channels.py`）、Task 9 和 Task 13（小程序骨架和保险预警详情页）。迁移用 076，在 075 之后执行；076 不依赖 075 的内容。
- 只发三种：新预警 `OPEN`、升级 `ESCALATE`、恢复 `RECOVER`。不发催办、不发通知主管、不发短信、不发设备类预警。
- 只发给此刻同时满足这几条的人：保险公司在用、人员在用、业务人员在用、`alert_push` 为真、对这口塘有此刻生效且含“预警”的授权。排队时判一次，真正发之前再判一次。
- 恢复提醒发给“这条预警的新预警提醒已经成功发给过的人”（任一通道成功都算），发之前同样再判一次上面的条件。
- 提醒内容不带阈值、不带任何人名。位置写“公司·基地·塘名”。
- 养殖公司一侧零改动可见：`farm.alert_deliveries`、`farm.alert_logs`、`farm.alert_channel_bindings`、`farm.pond_alert_subscriptions`、短信计数、预警详情、预警设置页，都不因保险接收人多出任何一行。
- 新表属主 `huahai_owner`，`REVOKE ALL … FROM PUBLIC` 和 `huahai_farm_runtime`；新函数 `SECURITY DEFINER`、`SET search_path TO 'pg_catalog'`、只授给点名的角色。
- 现有养殖公司的提醒行为不变：`tests/farm/test_alert_delivery_postgres.py`、`test_alert_channels.py`、`test_oa_binding_postgres.py` 全部照旧通过。
- 不需要新申请微信模板：服务号模板和小程序订阅模板沿用现有配置（字段相同）。

## 查实的现状（2026-11-29，`claude/insurer-access` @0420ce5）

1. 链路：评价器只写 `farm.alerts` 和 `farm.alert_logs`（`alert_engine.py`）；独立的通知进程（`runtime_tasks.notify_once`，:187-197）每轮对一家公司先 `alert_delivery.plan`（:172-218，把没排过的处理记录交给 `_plan_log`，:142-169）再 `alert_delivery.dispatch`（:493-516）。
2. 哪些公司有活要干由 `farm.runtime_task_scopes` 的 `notifications` 分支定（`042_koi_alert_defaults_and_summary.sql:147-155`）。通知进程处理某家公司时，所有事务都必须是这家公司的（`repository.py:1105-1112`），开身份级事务会 403。
3. 发送前的复核 `alert_delivery._access`（:360-374）要求成员关系；保险人员过不了，会被记成 `NO_ACCESS`。保险查看替身事务是只读的，不能用来写发送记录。
4. 运行账号不能读保险的五张表，也不能调 `farm.insurer_grant_unit_rows`（`070_insurers.sql:126-145`、:166-168）。
5. 消息内容 `alert_delivery.build_message`（:243-281）：数值后面带阈值（:260-263），状态文字带处理人姓名（`_state_text`，:230-240），位置是“基地·塘名”。点开的小程序页面由 `alert_channels.detail_page`（:88-99）拼，固定是 `pages/aiDetection/index` 加 `alert_id`、`organization_id`、`unit_id`。
6. 通道：服务号 `OfficialAccountChannel.send`（`alert_channels.py:317-355`）、小程序订阅 `MiniappChannel.send`（:178-198）→ `WechatAlertProvider.send_message`（`alert_notifications.py:270-318`）。收件人的服务号 openid 存在 `farm.alert_channel_bindings.external_id`（按公司），小程序 openid 在 `farm.wechat_identities`（只有本人能读）。
7. 服务号绑定：令牌是签名串，内含人和**公司**（`oa_binding.py:144-157`）；绑定页 `GET /oa/bind`（`api.py:1575-1603`）和回调 `GET /oa/callback`（:1605-1617）按令牌里的公司开事务，并要求成员关系（`oa_binding.py:364-370`、:400-408）；一次性使用记在 `farm.command_receipts`（:351-358）。
8. 小程序：`pages/aiDetection/index.js:9-12` 收到 `alert_id` 就跳 `/pages/alerts/detail/index`（要公司）；服务号绑定走 `services/oa-binding.js` 和 `pages/webview/index`（只开同域名的地址）；订阅授权 `services/alert-center.js:112-133` 的 `collectGrant`（公司级）。

## Review Focus

1. 养殖公司看预警详情（小程序和后台）：发送记录、处理过程、“无法通知的人”里都没有保险公司的人。→ Task 2 `test_farm_side_sees_nothing_about_insurer_recipients`。
2. 排队之后、发送之前授权被收回（或这个人关了提醒、被停用）：不发，记成跳过。→ Task 2 `test_recheck_before_send`。
3. 一条预警对同一个人同一个通道同一种提醒只发一次，通知进程重跑、重启都不重复。→ Task 1 `test_enqueue_is_idempotent`。
4. 恢复提醒只发给收到过新预警提醒的人；没收到过的（预警开始之后才授权的）不发。→ Task 2 `test_recover_goes_to_those_who_got_open`。
5. 设备类预警、催办、通知主管、短信：对保险公司一条都不产生。→ Task 2 `test_only_three_purposes_and_water_only`。
6. 服务号的 openid 已经绑在别的保险人员名下：拒绝，不能抢绑。→ Task 3 `test_oa_openid_cannot_be_taken`。

---

## 接口

### 数据库（Task 1，迁移 076）

表（都在 `farm` 模式，平台级，不带行级公司边界，运行账号无任何直接权限）：

| 表 | 关键列和约束 |
|---|---|
| `insurer_channel_bindings` | `user_id` → `farm.business_users`；`channel` 只能是 `WECHAT_OA`；`appid`；`external_id`；`subscribed boolean`；`bound_at`；`checked_at`；主键 `(user_id, channel)`；唯一 `(channel, appid, external_id)` |
| `insurer_alert_subscriptions` | `grant_id uuid`；`user_id`；`appid`；`template_id`；`result` ∈ accept / reject / ban / filter；`available int`；`created_at`；主键 `(user_id, grant_id, template_id)` |
| `insurer_alert_deliveries` | `delivery_id uuid` 主键；`alert_id`、`organization_id`（外键 `(organization_id, alert_id)` → `farm.alerts`）；`unit_id`；`insurer_id`；`user_id`；`channel` ∈ MINIAPP / WECHAT_OA；`purpose` ∈ OPEN / ESCALATE / RECOVER；`status` ∈ PENDING / SENDING / SENT / FAILED / SKIPPED；`reason_code`；`attempts int`；`provider_message_id`；`next_attempt_at`；建改时间；唯一 `(alert_id, user_id, channel, purpose)`；索引 `(organization_id, status, next_attempt_at)` |

保险人员自己用的函数（属主 `huahai_owner`，授 `huahai_farm_runtime`；都按 `farm.actor()` 和 `farm.current_insurer()` 认人，不是保险在用人员一律抛 `HUAI_REASON:RESOURCE_NOT_FOUND`）：

| 函数 | 作用 |
|---|---|
| `farm.insurer_my_channels(p_miniapp_appid text, p_template_ids text[]) RETURNS jsonb` | `{alert_push, oa:{bound, subscribed, bound_at}, miniapp_remaining}`；`miniapp_remaining` 是这些模板里 `accept` 且 `available > 0` 的额度总数 |
| `farm.insurer_set_alert_push(p_on boolean) RETURNS jsonb` | 改自己的 `insurer_members.alert_push`，返回同上 |
| `farm.insurer_oa_bind(p_appid text, p_openid text, p_subscribed boolean) RETURNS jsonb` | 绑定或换绑自己的；这个 openid 已在别人名下 → `{error:"TAKEN"}`，不改任何东西 |
| `farm.insurer_oa_unbind() RETURNS jsonb` | 删自己的绑定 |
| `farm.insurer_save_subscription(p_grant uuid, p_appid text, p_results jsonb) RETURNS jsonb` | 记一次订阅授权结果，`p_results` 是 `{模板编号: 结果}`；同一个 `p_grant` 重复提交不重复记 |

通知进程用的函数（属主 `huahai_owner`，授 `huahai_farm_runtime`；每个都先核对传入的预警或发送记录属于 `farm.company()`，不属于就什么都不做 / 返回 NULL）：

| 函数 | 作用 |
|---|---|
| `farm.insurer_alert_enqueue(p_alert uuid, p_purpose text) RETURNS int` | 只处理水质预警和三种提醒，其余返回 0。`OPEN`、`ESCALATE`：接收人按 Global Constraints 里“只发给此刻同时满足这几条的人”那一条算；`RECOVER`：这条预警 `purpose='OPEN'` 且 `status='SENT'` 的那些人。每人两行（MINIAPP、WECHAT_OA），`ON CONFLICT DO NOTHING`。返回新插入的行数 |
| `farm.insurer_alert_due(p_limit int) RETURNS jsonb` | 本公司到期该发的行（`PENDING`，或 `FAILED` 且 `attempts < 3` 且到了 `next_attempt_at`），严重的在前，数组，每项只有 `delivery_id`。取行前先收尾：超过 30 分钟仍是 `SENDING` 的行（reserve 之后进程崩溃）改成 `FAILED` / `UNKNOWN_RESULT`、`next_attempt_at` 置空，不再重试、小程序额度不还 |
| `farm.insurer_alert_reserve(p_delivery uuid, p_miniapp_appid text, p_oa_appid text, p_template_id text) RETURNS jsonb` | 再判一次资格和预警状态；不该发就置 `SKIPPED` 并返回 `{skipped: 原因}`；该发就置 `SENDING`、`attempts+1`，返回 `{channel, purpose, to, alert:{…}}`。原因代码：`NO_ACCESS`（授权没了或没开预警）、`PUSH_OFF`、`INACTIVE`、`ALERT_ENDED`（`OPEN` / `ESCALATE` 时预警已不在进行中）、`NOT_BOUND`（服务号没绑或已取消关注）、`NO_CREDIT`（小程序订阅没有额度）、`NOT_CONFIGURED`（这个通道平台没配置，通知进程传 NULL 的 appid 或模板；记 `SKIPPED`、不扣额度、以后不再取到）。小程序通道在这里扣掉一个额度 |
| `farm.insurer_alert_finish(p_delivery uuid, p_status text, p_reason text, p_message_id text) RETURNS void` | 回写 `SENT` / `FAILED`（失败时 `next_attempt_at = now() + 60 秒`；`p_reason = 'NOT_CONFIGURED'` 时不设 `next_attempt_at`，以后不再取到）；小程序通道失败时把额度还回去 |

`reserve` 返回的 `alert`：`{alert_id, unit_id, organization_name, station_name, unit_name, metric_code, severity, last_value, opened_at, critical_since, recovered_at}`。

另外两处改动：

- `farm.runtime_task_scopes`：`notifications` 分支多一个条件——这家公司有到期的 `insurer_alert_deliveries`（否则失败重试的行等不到下一轮）。原文逐字保留只加这一支；文件头写明已核对它不在历史投影契约清单里。
- `admin_rpc.insurer_member_list`：每个 `Member` 多两项 `alert_push`、`oa_bound`。

回退文件恢复 042 和 070 的原文，删新表和新函数。

### 农事接口（Task 3，身份级会话，前缀 `/api/iot/farm/v1`）

| 方法 路径 | 请求体 | 返回 |
|---|---|---|
| `GET /insurer/me/alert-channels` | — | `Channels` |
| `PATCH /insurer/me` | `{alert_push: bool}` | `Channels` |
| `POST /insurer/me/alert-channels/wechat-oa/bind-token` | — | `{url}`；服务号没配置 409 `OA_UNAVAILABLE` |
| `DELETE /insurer/me/alert-channels/wechat-oa` | — | `Channels` |
| `POST /insurer/me/alert-subscriptions` | `{client_command_id, template_results:{模板编号: 结果}}` | `Channels` |

```
Channels {alert_push,
          oa:{available, bound, subscribed, bound_at},
          miniapp:{available, template_ids:[…], remaining}}
```

`available` 表示这个通道平台有没有配置好（没配置时小程序不显示对应的入口）。

绑定页 `GET /oa/bind` 和回调 `GET /oa/callback` 沿用现有地址，按令牌的种类分两路。

### 提醒内容（Task 2）

| 字段 | 内容 |
|---|---|
| 标题 | 新预警：`{指标}预警`，严重的写 `{指标}严重预警`；升级：`{指标}升级为严重`；恢复：`{指标}已恢复正常`（和现有写法一致，`alert_delivery.py:249-255`） |
| 位置 | `{公司}·{基地}·{塘名}` |
| 状态 | 新预警 / 升级：`进行中`；恢复：`已恢复` |
| 数值 | `{数值}{单位}`，没有读数写 `暂无读数`；不带括号里的阈值 |
| 时间 | 恢复用恢复时间，升级用升级为严重的时间，其余用开始时间 |
| 点开的页面 | `pages/aiDetection/index?insurer=1&unit_id=…&alert_id=…` |

---

### Task 1：迁移 076

**在哪做**：工作目录 `huahai-iot-insurer-p4-db`，分支 `claude/insurer-p4-db`（从 `claude/insurer-access` 分出，只依赖 070–072）；新测试库容器 `huahai-insurer-pg16-f`，端口 55856（执行到 073；等第 2、3 期的 074、075 合入后在 Task 6 补执行并重跑）。

**Files:**
- Create: `sql/baseline/next/076_insurer_alert_push.sql`、`sql/baseline/next/rollback/076_insurer_alert_push_down.sql`
- Test: `tests/farm/test_insurer_076_postgres.py`

**Interfaces:**
- Consumes: `farm.current_insurer`、`farm.insurer_grant_unit_rows`（函数内部调用）、`farm.alerts`。
- Produces: “数据库”一节的全部对象。

- [ ] **Step 1：写失败的测试**（建保险公司、人、授权照 `tests/farm/test_insurers_070_postgres.py` 的辅助函数；造预警照 `tests/farm/test_alert_cases_postgres.py:25-74` 的 `make_alert`）

```python
def test_enqueue_picks_eligible_people_only():
    # 保险公司甲：两个人（一个 alert_push 关了），授权 pond_a 含 ALERTS；保险公司乙授权 pond_a 但不含 ALERTS
    # pond_a 的水质预警 enqueue('OPEN') → 只给甲里开着提醒的那个人排两行（MINIAPP、WECHAT_OA）
    # 授权没开始 / 已到期 / 已收回 / 保险公司停用 → 0 行

def test_enqueue_is_idempotent():
    # 同一条预警 enqueue('OPEN') 两次 → 第二次返回 0，表里行数不变

def test_enqueue_ignores_device_alerts_and_other_purposes():
    # 设备类预警 → 0；purpose 'REMIND'、'MANAGER' → 0

def test_enqueue_refuses_other_company_alert():
    # farm.company() 设成公司乙，传公司甲的预警 → 0 行

def test_reserve_rechecks_and_reports_reason():
    # 排队后收回授权 → reserve 返回 {skipped:'NO_ACCESS'}，行变 SKIPPED
    # 关提醒 → PUSH_OFF；预警已恢复时的 OPEN → ALERT_ENDED；没绑服务号 → NOT_BOUND；小程序没额度 → NO_CREDIT
    # 正常：返回 to（openid）、alert.organization_name / station_name / unit_name，行变 SENDING；小程序额度减 1

def test_recover_targets_those_with_sent_open():
    # 人 A 的 OPEN 已 SENT，人 B 的 OPEN 是 SKIPPED → enqueue('RECOVER') 只给 A 排

def test_binding_and_subscription_are_own_only():
    # 保险人员甲 insurer_oa_bind(openid X) 成功；乙再绑 X → {error:'TAKEN'}，甲的绑定还在
    # 养殖公司的人调 insurer_my_channels → RESOURCE_NOT_FOUND
    # huahai_farm_runtime 直接 SELECT 三张新表 → 权限不足

def test_task_scope_sees_due_insurer_deliveries():
    # 只有一条到期的保险发送记录、没有别的活 → farm.runtime_task_scopes('notifications', …) 里有这家公司

def test_migration_076_round_trip():
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_076_postgres.py -q`。
- [ ] **Step 3：写 076 和回退文件。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_alerts_v2_schema_postgres.py tests/farm/test_alerts_backlog_006_postgres.py tests/farm/test_insurers_070_postgres.py -q`（任务范围函数和人员列表函数被改过）。
- [ ] **Step 5：提交** `feat(insurer): 保险预警提醒的绑定、订阅与发送记录（迁移 076）`。

### Task 2：通知进程——给保险接收人排队和发送

**在哪做**：接 Task 1 的工作目录，分支 `claude/insurer-p4-notify`；测试库 55856。

**Files:**
- Create: `src/huahai_iot_farm/insurer_notify.py`
- Modify: `src/huahai_iot_farm/alert_delivery.py:142-169`（`_plan_log` 末尾调 `insurer_notify.plan_log`）
- Modify: `src/huahai_iot_farm/runtime_tasks.py:187-197`（`notify_once` 在 `alert_delivery.dispatch` 之后调 `insurer_notify.dispatch`）
- Modify: `src/huahai_iot_farm/alert_channels.py`（:178-198、:317-355：把“往一个 openid 发出去”的那一段抽成可以单独调用的方法，原方法改成调用它，行为不变）
- Test: `tests/farm/test_insurer_notify_postgres.py`

**Interfaces:**
- Consumes: Task 1 的四个通知函数；现有通道对象和 `alert_settings._metric_lookup()`。
- Produces:

```python
# src/huahai_iot_farm/insurer_notify.py
PURPOSE_BY_LOG = {"OPENED": "OPEN", "ESCALATED": "ESCALATE", "RECOVERED": "RECOVER"}
def plan_log(tx, alert: dict, log_kind: str) -> int
    # alert["kind"] != "WATER" 或 log_kind 不在表里 → 0；否则 SELECT farm.insurer_alert_enqueue(…)
def build_message(row: dict) -> dict
    # row 是 insurer_alert_reserve 的返回；产出 title/location/state_text/value_text/time_text
    # 以及 page（“提醒内容”一节）。纯函数
def dispatch(service, actor: dict, organization_id: str, channels: dict, *, limit: int = 50) -> int
    # 取到期的 → 逐条：事务里 reserve → 事务外发送 → 事务里 finish。返回处理的条数
    # actor 是通知进程在这家公司的任务身份（和 alert_delivery.plan 用的同一个）

# src/huahai_iot_farm/alert_channels.py（抽出来的两个方法）
OfficialAccountChannel.send_to(openid: str, message: dict, *, page: str, client_msg_id: str) -> str   # 返回微信的消息编号
MiniappChannel.send_to(openid: str, message: dict, *, page: str) -> str
```

要点：

- `plan_log` 和 `_plan_log` 在同一个事务里，这样“处理记录标成已排”和“保险接收人排队”一起成功或一起失败。`alert_delivery.plan` 里另外扫出来的催办和通知主管不经过 `_plan_log` 的这三种记录，天然不会触发。
- `dispatch` 的三步都用 `service.run(actor, organization_id, …)`（公司级事务、任务身份），不开身份级事务，不用保险查看替身。发送那一步在事务外，做法照 `alert_delivery._deliver_one`（:519-553）；发送抛错 → `finish(…, "FAILED", …)`；通道没配置 → 给 `reserve` 传 NULL，由它记 `SKIPPED` / `NOT_CONFIGURED`（不扣额度、不再重试）。
- 不往 `farm.alert_logs` 写任何东西。

- [ ] **Step 1：写失败的测试**（假通道照 `tests/farm/test_alert_delivery_postgres.py:27-61` 的 `Fake`，给它加上 `send_to`；直接调 `alert_delivery.plan` 和两个 `dispatch`）

```python
def test_open_alert_reaches_insurer_recipient():
    # 授权 pond_a 含 ALERTS，保险人员已绑服务号。造水质预警 + OPENED 记录 → plan → 两个 dispatch
    # 假服务号通道收到一条：location == "华海公司·永兴基地·3 号塘"，value_text 里没有括号，
    #   state_text == "进行中"，page 以 "pages/aiDetection/index?insurer=1" 开头
    # insurer_alert_deliveries 里这行是 SENT

def test_farm_side_sees_nothing_about_insurer_recipients():
    # 同上场景跑完后：farm.alert_deliveries 里没有保险人员的行；farm.alert_logs 里没有新增 NOTIFIED 提到他
    # 养殖公司管理员 GET /alerts/{id} 的 deliveries、logs、no_channel_users 都不含保险人员的编号和姓名

def test_recheck_before_send():
    # plan 之后、dispatch 之前收回授权 → 假通道没收到；行是 SKIPPED / NO_ACCESS

def test_recover_goes_to_those_who_got_open():
    # A 收到过 OPEN；之后才给保险公司乙授权（乙的人没收到过）→ RECOVERED 记录 plan + dispatch 后只有 A 收到

def test_only_three_purposes_and_water_only():
    # 严重预警挂 30 分钟触发催办和通知主管 → 保险表没有新行；假短信通道对保险人员 0 次
    # 设备类预警 OPENED → 保险表 0 行

def test_failed_send_retries_then_stops():
    # 假通道连续抛错 → 每次 attempts+1、next_attempt_at 往后；第 3 次之后不再被 insurer_alert_due 取到

def test_farm_delivery_behaviour_unchanged():
    # 没有任何保险授权时，plan / dispatch 的结果和改动前逐项相同（养殖公司接收人照常收到）
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_notify_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_alert_delivery_postgres.py tests/farm/test_alert_channels.py tests/farm/test_alert_channels_runtime.py tests/farm/test_runtime_tasks_alerts_v2.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 通知进程给保险接收人发预警提醒`。

### Task 3：农事接口——提醒开关、绑定服务号、订阅额度

**在哪做**：工作目录 `huahai-iot-insurer-p4-api`，分支 `claude/insurer-p4-api`（从第 2 期 Task 1 的提交分出，再合入本期 Task 1）；测试库 55856，和 Task 2 各跑各的测试文件。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_channels.py`（第 2 期建的空壳）
- Modify: `src/huahai_iot_farm/oa_binding.py`（:144-157 发令牌、:423-482 绑定页和回调）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（加“农事接口”一节的五条）
- Test: `tests/farm/test_insurer_channels_postgres.py`

**Interfaces:**
- Consumes: Task 1 的五个“保险人员自己用的函数”；`ctx.who`；`oa_binding` 现有的签名、换取 openid、查关注状态的函数；`alert_notifications.read_config` 里取小程序模板配置的办法（`alert_notifications.py:51-67`）。
- Produces: “农事接口”一节的五条路由；`oa_binding.issue_insurer(user_id, insurer_id) -> str`。

要点：

- 五条路由都先 `ctx.who(request)`（不是保险人员 404）。带 `as_insurer` 的预览请求：`GET` 返回 404（预览不看个人设置），写请求一律 404。
- 保险令牌和养殖公司令牌长度、结构相同，原来放公司的 16 字节放保险公司编号，签名时用不同的前缀（例如 `b"oa-bind-insurer-v1:"`）。`/oa/bind` 和 `/oa/callback` 先按原前缀验，验不过再按保险前缀验；两个都不过按原来的错误处理。
- 保险这一路：用令牌里的人开身份级事务（`service.run({"user_id": …}, None, …)`），先确认他此刻是令牌里那家保险公司的在用人员，再调 `farm.insurer_oa_bind`。一次性使用沿用 `farm.command_receipts`（`oa_binding.py:351-358`）。确认页和结果页的文字用现有模板，把公司名换成保险公司名。`TAKEN` → 现有的“这个微信已绑定其他账号”页面。
- 服务号没配置（`oa_binding.reconcile` 判定不可用）→ `oa.available = false`，`bind-token` 409。

- [ ] **Step 1：写失败的测试**（假微信照 `tests/farm/test_oa_binding_postgres.py`）

```python
def test_channels_and_push_switch(ins):
    # GET alert-channels → alert_push True、oa.bound False；PATCH /insurer/me {alert_push:false} → False
    # 养殖公司的人调这两个 → 404

def test_bind_oa_round_trip(ins):
    # bind-token → url；打开 /oa/bind?… → 确认页有保险公司名称；/oa/callback → 成功页
    # GET alert-channels → oa.bound True；farm.alert_channel_bindings 里没有新行
    # 同一个令牌再用一次 → 失败页；DELETE → oa.bound False

def test_oa_openid_cannot_be_taken(ins):
    # 保险人员甲已绑 openid X；乙走绑定流程拿到同一个 X → “已绑定其他账号”，甲的绑定不变

def test_farm_token_still_works(ins):
    # 养殖公司成员的绑定流程和改动前一样成功（原前缀的令牌不会被当成保险令牌）

def test_subscription_records_credit(ins):
    # POST alert-subscriptions {模板: 'accept'} → miniapp.remaining 加 1；同一个 client_command_id 再发一次 → 不变
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_channels_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_oa_binding_postgres.py tests/admin/test_farm_deployment_assets.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险人员的提醒开关、服务号绑定与订阅额度接口`。

### Task 4：小程序——“我的”页的提醒设置，提醒点开进保险预警详情

**在哪做**：小程序工作目录，分支 `claude/mini-insurer-push`（从第 3 期 Task 5 的提交分出；两个任务都改“我的”页，本任务在后）。

**Files:**
- Modify: `miniprogram/insurer/me/index.{js,wxml,wxss}`
- Create: `miniprogram/insurer/me/view.js`
- Modify: `miniprogram/pages/aiDetection/index.js:9-12`
- Modify: `miniprogram/pages/login/index.js`（第 2 期加的保险分流处）、`miniprogram/insurer/shared.js`（`define` 没登录时的去向）
- Test: `tests/insurer-push.test.cjs`

**Interfaces:**
- Consumes: “农事接口”一节的五条；`services/oa-binding.js` 的 `safeUrl`；`pages/webview/index`；第 2 期的 `/insurer/alerts/detail/index`。
- Produces: `view.channelsView(raw) -> {pushOn, oa:{show, text, action}, miniapp:{show, text}}`。

规则：

- “我的”页在“扫码登录大屏”上面加一块“预警提醒”：
  - 开关“接收预警提醒”，小字“塘出预警时，微信通知我”。切换调 `PATCH /insurer/me`，失败时开关弹回并提示。
  - “微信服务号”一行（`oa.available` 为真才显示）：没绑 →“未绑定”和按钮“去绑定”；绑了但取消了关注 →“已绑定，但没有关注服务号，收不到提醒”；正常 →“已绑定”和按钮“解除绑定”（先确认）。“去绑定”：取 `bind-token` → `safeUrl` 校验 → `wx.navigateTo('/pages/webview/index?url=…')`；从绑定页回来（`onShow`）重新读状态。
  - “小程序提醒”一行（`miniapp.available` 为真才显示）：“还可以提醒 N 次”和按钮“增加提醒次数”：`wx.requestSubscribeMessage({tmplIds: template_ids})` → 把结果 `POST /insurer/me/alert-subscriptions`（`client_command_id` 每次点击新生成）。
  - 提醒开关关着时，下面两行变灰但仍可操作。
- `pages/aiDetection/index.js`：参数里有 `insurer=1`，或会话里有 `insurer` → `wx.redirectTo('/insurer/alerts/detail/index?unit_id=…&alert_id=…')`（缺 `unit_id` 或 `alert_id` 时去 `/insurer/alerts/index`）；其余保持原来的跳转。
- 没登录时点开提醒：保险预警详情页的 `define` 发现没登录 → `wx.reLaunch('/pages/login/index?insurer_next=' + encodeURIComponent(当前页面路径和参数))`；登录页认出是保险人员后，`insurer_next` 以 `/insurer/` 开头就 `reLaunch` 到它，否则去保险首页。养殖公司的人带着 `insurer=1` 的链接登录 → 按原流程进自己的公司，不进保险页面。

- [ ] **Step 1：写失败的测试**

```js
test('channelsView 的三种服务号状态', () => {
  // {oa:{available:true,bound:false}} → text '未绑定'，action 'bind'
  // {bound:true, subscribed:false} → text 含 '没有关注'；{bound:true, subscribed:true} → '已绑定'，action 'unbind'
  // {oa:{available:false}} → show === false
})
test('关提醒失败时开关弹回', async () => { /* PATCH 抛错 → data.view.pushOn 仍是 true，有提示 */ })
test('去绑定只打开同域名的地址', async () => {
  // bind-token 返回别的域名 → 不 navigateTo，提示“绑定地址无效”
})
test('增加提醒次数把授权结果报给后端', async () => {
  // wx.requestSubscribeMessage 返回 {t1:'accept'} → f.api.post 收到 '/insurer/me/alert-subscriptions'，body.template_results.t1 === 'accept'
})
test('提醒点开进保险预警详情', () => {
  // aiDetection onLoad({insurer:'1', unit_id:'u1', alert_id:'a1'}) → redirectTo '/insurer/alerts/detail/index?unit_id=u1&alert_id=a1'
  // 没有 insurer 参数且会话不是保险人员 → 走原来的 '/pages/alerts/detail/index'
})
test('没登录时点开提醒，登录后回到那条预警', async () => {
  // 详情页 onShow（无会话）→ reLaunch 到 '/pages/login/index?insurer_next=…'
  // 登录页 options.insurer_next 以 '/insurer/' 开头且 /me 是保险人员 → reLaunch 到它；不是这个开头 → 去保险首页
})
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-push.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `node --test tests/insurer-*.test.cjs tests/oa-binding.test.cjs tests/login-wechat.test.cjs` 和 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 预警提醒设置，提醒点开进保险预警详情`。

### Task 5：后台人员表显示提醒状态

**在哪做**：工作目录 `huahai-iot-insurer-p2-admin`（第 2 期 Task 8 用的那个，在它合入之后），分支 `claude/insurer-p4-admin`。

**Files:**
- Modify: `admin-web/src/insurers/insurers.api.ts`（`Member` 加 `alert_push: boolean`、`oa_bound: boolean`；演示数据同步）、`admin-web/src/insurers/InsurerPeople.tsx`
- Test: `admin-web/src/insurers/insurers.test.tsx` 补一条

规则：人员表加一列“预警提醒”，显示“开 · 已绑服务号”“开 · 未绑服务号”“已关闭”三种之一。只显示，不能在后台替人开关。后端 `insurer_admin.py` 原样透传数据库返回的字段，不用改。

- [ ] **Step 1：写失败的测试** `it('人员表显示提醒状态', …)`：三个人对应三种文字。
- [ ] **Step 2：跑测试确认失败** `cd admin-web && npx vitest run src/insurers`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `npm run typecheck && npm run build`。
- [ ] **Step 5：提交** `feat(admin-web): 保险人员表显示预警提醒状态`。

### Task 6：合并、联调、验收与文档

**在哪做**：平台主工作目录和小程序工作目录，在第 2、3 期的合并之后。

- [ ] **Step 1：合并** `p4-db → p4-notify → p4-api → p4-admin` 进 `claude/insurer-access`；`mini-insurer-push` 进 `claude/mini-insurer`。在 55853 上按 074、075、076 的顺序补执行，重跑 `tests/farm/test_insurer_076_postgres.py`。
- [ ] **Step 2：相关测试各跑一次**：`tests/farm/test_insurer_*.py tests/farm/test_alert_*.py tests/farm/test_oa_binding_postgres.py tests/farm/test_runtime_tasks*.py`、`cd admin-web && npx vitest run src/insurers`、`node --test tests/insurer-*.test.cjs`。
- [ ] **Step 3：本机验收**（验收子代理 Opus high；真实数据库、假微信通道，通知进程用 `runtime_tasks.notify_once` 直接跑一轮）：
  1. 保险人员绑服务号 → 被授权的塘出水质预警 → 跑一轮通知 → 假通道收到一条，内容没有阈值和人名，位置带公司名；升级和恢复各再收到一条。
  2. 同一条预警，养殖公司管理员在小程序接口和后台接口看详情：通知名单、处理过程里没有保险人员；预警设置页的接收人里没有。
  3. 关掉提醒 / 收回授权 / 停用这个人 → 下一条预警不发。
  4. 设备离线预警、严重预警的催办 → 保险人员不收到；短信通道对保险人员 0 次。
  5. 小程序页面测试：从提醒进入保险预警详情；没登录时登录后回到那条预警。
  6. 后台人员表的“预警提醒”一列和实际状态一致。
- [ ] **Step 4：写文档**：`docs/plans/INSURER_ACCESS_PHASE4_ACCEPTANCE_20261129.md`；`docs/DEPLOYMENT.md` §16 补 076 的顺序和回退、农事 nginx 新增五条、通知进程要随后端一起重启；设计稿 §12.2 六改成本期实际的存法并注明原因，§16 补“服务号绑定和订阅不挂养殖公司的具体存法”的结论。
- [ ] **Step 5：提交** `docs(insurer): 第 4 期验收记录与部署说明`。

**上线前闸门（要用户授权）**：

- 076 在生产备份演练库上执行、回退、再执行各一遍，核对 `farm._history_contract_ok()` 前后为真，并核对 `farm.runtime_task_scopes('notifications', …)` 对现有公司的结果不变。
- 上线后先用一个平台自己的测试手机号建保险人员、授权一口演练塘，真发一次提醒确认能收到、能点开，再给真实的保险公司开。
- 服务号绑定页是在小程序里用网页打开的，域名已经是小程序的业务域名（现有绑定在用），不用新配。

## 本期不做

- 保险公司的大屏幕账号、到期提醒标记（第 5 期）。
- 后台查看保险接收人的发送记录明细（表里有，先不做页面；排查时由平台直接查库）。
- 按人、按塘单独设置要不要收（设计稿 §2：不按人细分，只有一个总开关）。
- 提醒合并和每日上限（现有养殖公司提醒也没有，沿用“一条预警一种提醒一个通道只发一次”）。
