# 保险公司查看授权 第 5 期：保险公司的大屏幕账号、到期提醒、收尾 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 平台超级管理员能给保险公司建“大屏幕账号”（办公室挂墙屏幕用账号密码登录，看到的和这家保险公司的人一样，进不了别的任何页面）；“保险公司”列表直接标出快到期的授权；保险公司能在后台改名、停用和恢复，停用后它的人和大屏幕账号立即退出；补上前几期留下的几处加固。

**Architecture:** 大屏幕账号另建平台级小表 `iam.insurer_display_accounts`（照养殖公司的 `iam.screen_accounts` 做，但不挂任何养殖公司）。它是一个只有 VIEWER 角色、没有公司范围的电脑账号，登录走现有的账号密码登录。第 3 期的入口拦截按 `admin_rpc.insurer_screen_identity` 是否非空来判；本期让这个函数也认出大屏幕账号，拦截就自动覆盖它。农事侧给它单开一条“没有业务人员”的认人路径（不调 `ensure_admin_actor`，不建业务人员），数据库里由 `farm.insurer_can_read_unit` 新增的一支按 `farm.admin_id` 认它。

**Tech Stack:** PostgreSQL（迁移 077）、Python（后台和农事两侧）、React + TypeScript + vitest（admin-web）。

**Spec:** `docs/plans/INSURER_ACCESS_DESIGN_20261128.md` §4（大屏幕账号）、§7（快到期、保险公司停用）、§9.1（“大屏幕账号”标签）、§12.2 二和五。第 2–4 期计划的“接口”继续有效（`INSURER_ACCESS_PHASE2_PLAN_20261129.md`、`_PHASE3_`、`_PHASE4_`）。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。不碰 55801、55859。
- 基线：平台分支 `claude/insurer-access`（第 1–4 期已合并，现在 @393c838）。各任务从它开分支，做完合回它。本期不改小程序。
- 迁移用 077，在 076 之后执行；写法同前几期（中文文件头、`SET LOCAL lock_timeout/statement_timeout`、回退文件、`SECURITY DEFINER` + `search_path=pg_catalog`、`REVOKE ALL … FROM PUBLIC`、只授点名角色）。077 开头检查 076 已执行，回退开头检查没有更晚的迁移。本期不改 `farm.can_read_unit`，不碰历史投影契约。
- **大屏幕账号只能做三件事**：读自己的登录信息、退出登录、调 `/api/iot/farm/v1/insurer/…` 的读接口。和第 3 期的保险电脑账号同一道拦截，其他一律 403 `INSURER_SCREEN_ONLY`。
- **大屏幕账号绝不能有业务人员**：任何路径都不能给它建 `farm.business_users`、写 `linked_admin_user_id`、写公司范围或 `function_permission_sets`。
- **任何情况下都不能退回成普通的无公司范围账号**（那种账号默认带后台只读）：账号停用、保险公司停用、077 回退，都要让它不能登录或什么都看不到。077 回退时先停用全部登记的大屏幕账号、作废会话，再删表（075 回退的教训）。
- **大屏幕账号一直登录**（用户 2026-11-29 定）：它的会话空闲时长和最长时长都是 10 年，Cookie 同样长；只有重设密码、停用账号、停用保险公司、077 回退时才退出。其他账号（含保险人员扫码登录的电脑账号、养殖公司大屏幕账号）的会话规则不变。
- 大屏幕账号看到的内容和这家保险公司的人完全一样（同一份授权、同一套接口、同一份白名单）；“本人设置”类接口（提醒开关、服务号绑定、订阅）对它一律 404；它不收预警提醒。
- 拿不到一律 404；界面全中文，不出现技术词。
- **不要过度测试**：只写证明主流程和权限安全的少量用例；只跑相关测试，全量只在 Task 6 跑一次（平台基线：cea5c7a 上重建的 137–139 条，见 `.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/p4-task-6-report.md`）。
- 禁止 `git stash`（所有工作目录共用一个 stash 列表）。
- 提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。

## 查实的现状（2026-11-29，`claude/insurer-access` @393c838）

1. 养殖公司大屏幕账号（`022_screen_accounts.sql`）：表 `iam.screen_accounts`（:35-54，`organization_id NOT NULL`、`created_by` 必须是业务人员）；建账号写 `iam.admin_users`、VIEWER、公司范围、`function_permission_sets(SCREEN_ONLY)`（:309-364）；`iam.screen_account_heal`（:236-264）每次修改都把账号拉回约定状态；改密码和停用都调 `iam.login_record_revoke_sessions`（:392-437），只改名不掉线。密码规则和哈希在 Python（`src/huahai_iot_farm/screen_accounts.py:25,74-81`：8–1024 位、不含空白；`huahai_iot_admin.security.hash_admin_password` argon2id），SQL 只核 `$argon2id$` 前缀。登录名规则 `^[a-z0-9_]{4,32}$`、不以 `sms_` / `released_` 开头，和全部 `iam.admin_users` 不分大小写比较（:23-24、:170-171、022:328-344）。
2. 登录：账号密码走 `POST /api/iot/admin/v1/auth/login` 的普通登录名分支（`src/huahai_iot_admin/api.py:996-1131`）；VIEWER 不要求 MFA（`models.py:221-222`）。会话时长只在 Python 里设：空闲 15 分钟、最长 8 小时（`api.py:86-87`），签发在 :615-616、Cookie `max_age` 在 :582、每次请求顺延空闲时间在 :737、续期在 :1459-1460；数据库只核对有没有过期、要求 absolute ≥ idle（`sql/postgresql/migrations/004_admin_foundation.sql:605`），没有上限。
3. 第 3 期的拦截：`require_session`（`api.py:746-763`）只要 `repo.insurer_screen_identity(user_id)` 不为空就只放行 5 条登录类路由和 `/api/iot/farm/v1/insurer/` 前缀；`effective()`（`function_permissions.py:1096-1105`）对它返回 `INSURER_SCREEN`。`admin_rpc.insurer_screen_identity`（`075:355-372`）现在只认 `iam.insurer_screen_accounts`（人的账号）。
4. 农事侧电脑会话：`service.context`（`service.py:144-148`）找不到关联业务人员时调 `ensure_admin_actor`，对只有 VIEWER 的账号返回 403。`insurer_access.resolve` / `_lookup`（`:58-88`）按 `farm.actor()` 认人；`repository.run` 的保险分支只允许“有业务人员”或“平台预览”（`:1062-1065`）。`farm.insurer_can_read_unit`（`075:256-288`）的认人条件只有在用保险人员和平台预览两支；072:23 的注释写明第 5 期只改这里、不改 `can_read_unit`。
5. 文件凭据（`insurer_media.py:205-256`）记 `actor=str(actor["user_id"])`、电脑会话的 `admin_user_id` / `admin_session_id`，下载时核同一个人、同一个会话。
6. 本人设置类接口（`insurer_channels.py`）先 `ctx.who`，再调 076 的函数，它们开头 `farm.insurer_me()` 在 `farm.actor()` 为空时报 RESOURCE_NOT_FOUND。农事 `/insurer/me`（`api.py:600-624`）按 `tx.actor` 查姓名。
7. admin-web：`InsurersPage.tsx` 只有“授权”“人员”两个标签（:9、:113-119）；列表卡片显示 `最近到期 {next_expiry}`，纯文字（:90-97）；`insurersApi.update` 已定义但没有界面调用（`insurers.api.ts:390-391`）。养殖公司大屏幕账号界面在 `admin-web/src/peopleBoard/ScreenAccounts.tsx`（建账号抽屉、建好后只显示一次密码、重设密码、停用/恢复）可参照。
8. 保险公司停用：`admin_rpc.insurer_update`（070:362-416）只改状态，不作废任何会话；停用后靠各处 `i.status='ACTIVE'` 让人看不到东西。
9. 通知：`insurer_notify.plan_log`（:42-47）`except Exception` 连序列化冲突和死锁也吞掉；服务号返回 `WECHAT_43004`（已取消关注）时照常重试 3 次，也不把保险绑定的 `subscribed` 改成 false（养殖公司那边在 `alert_channels.py:372-380` 有回写）；`insurer_alert_finish`（076:466-503）对非 NOT_CONFIGURED 的失败一律 60 秒后重试。提醒的位置 `公司·基地·塘名`（`insurer_notify.py:62-69`）超过 20 字时被截掉尾部，塘名最先丢。
10. 保险电脑会话的写请求（换文件凭据、`PATCH /insurer/me` 等）不核 CSRF 和 Origin（`insurer_api.py:31-36` 固定 `write=False`；后台中间件的 Origin 检查只管 `/api/iot/admin/v1`）。
11. 每个保险电脑会话请求会查 1–4 次 `insurer_screen_identity`（入口、`effective()`、每次 `service.context`）。
12. 075 正向脚本没有检查 074 已执行（076 有）。

## Review Focus

1. 大屏幕账号登录后调后台其他接口、农事其他接口、`/insurer/me/alert-channels` 这类本人设置：前两类 403 `INSURER_SCREEN_ONLY`，本人设置 404。→ Task 2 `test_display_account_reaches_only_insurer_reads`。
2. 大屏幕账号登录、读数据、换文件凭据的全过程，库里一个新的 `farm.business_users` 都不出现，账号也没有任何公司范围。→ Task 3 `test_display_account_never_gets_a_business_user`。
3. 保险公司停用：它的人的小程序会话和电脑会话、它的大屏幕账号会话全部立即失效；大屏幕账号在停用期间登录失败；恢复后大屏幕账号能重新登录。→ Task 1 `test_suspending_insurer_signs_everyone_out`。
4. 077 回退后，大屏幕账号不能再登录（账号已停用），不会变成带后台只读的普通账号。→ Task 1 `test_migration_077_round_trip`。
5. 大屏幕账号带 `as_insurer` 请求 → 404；看到的单元恰好是这家保险公司此刻的授权。→ Task 3 `test_display_account_sees_exactly_the_insurers_grants`。

---

## 接口

### 数据库（Task 1，迁移 077）

表 `iam.insurer_display_accounts`：

| 列 | 说明 |
|---|---|
| `display_account_id uuid` | 主键 |
| `insurer_id uuid` | → `farm.insurers`，NOT NULL |
| `admin_user_id uuid` | → `iam.admin_users`，NOT NULL UNIQUE |
| `name text` | 去空格后非空、≤32 字 |
| `status text` | `ACTIVE` / `SUSPENDED` |
| `created_by uuid` | → `iam.admin_users`（建账号的平台超管的电脑账号） |
| `created_at`、`updated_at`、`version bigint` | |

属主 `huahai_admin_rpc_owner`，REVOKE PUBLIC，ENABLE + FORCE RLS，只有属主策略（照 022:35-54）。

平台管理函数（属主 `huahai_admin_rpc_owner`，只授 `huahai_admin_login`，开头 `admin_rpc.role_settings_actor()`；写函数的 `command_value` 幂等和审计照第 1 期的 `admin_rpc.insurer_*`）：

| 函数 | 返回 / 行为 |
|---|---|
| `admin_rpc.insurer_display_list(p_insurer uuid) RETURNS jsonb` | `{items:[DisplayAccount]}`，保险公司不存在 → RESOURCE_NOT_FOUND |
| `admin_rpc.insurer_display_create(p_insurer uuid, p_name text, p_login_name text, p_password_hash text, command_value jsonb)` | `DisplayAccount`。写 `iam.admin_users`（登录名、密码哈希、ACTIVE）、`iam.user_roles`（只 VIEWER）、本表；**不写**公司范围、基地范围、`function_permission_sets`、`farm.business_users`。登录名规则和查重照 022:328-344（不分大小写，撞了报 `LOGIN_NAME_TAKEN`）；密码哈希只核 `$argon2id$` 前缀 |
| `admin_rpc.insurer_display_update(p_account uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb)` | `DisplayAccount`。`p_patch` 可含 `name`、`status`。停用：`admin_users.status='DISABLED'` 并 `iam.login_record_revoke_sessions(…, 'SCREEN_ACCOUNT_CHANGED')`；恢复：保险公司在用时 `admin_users.status='ACTIVE'`，保险公司停用中 → `INSURER_SUSPENDED`。只改名不掉线 |
| `admin_rpc.insurer_display_set_password(p_account uuid, p_password_hash text, command_value jsonb)` | `DisplayAccount`。改密码并作废会话（`'PASSWORD_CHANGED'`） |

```
DisplayAccount {display_account_id, insurer_id, name, login_name,
                status:"ACTIVE"|"SUSPENDED", last_login_at:timestamptz|null, version}
```

`last_login_at` 取法照 `iam.screen_account_item`（022:115）。

改写的现有函数（原文逐字保留只加判断；回退恢复原文）：

| 函数 | 现行定义 | 加什么 |
|---|---|---|
| `admin_rpc.insurer_screen_identity(p_admin_user)` | 075:355-372 | 也认 `iam.insurer_display_accounts`：返回 `{kind:"DISPLAY", insurer:{insurer_id,name}\|null, display_name}`；`insurer` 只在账号 ACTIVE、电脑账号 ACTIVE、保险公司 ACTIVE 时有值。原来人的账号那一路的返回加 `kind:"PERSON"`，其余不变 |
| `farm.insurer_can_read_unit(target)` | 075:256-288 | 认人条件再加一支：`farm.actor() IS NULL` 且 `farm.admin_id` 是这家保险公司 ACTIVE 的大屏幕账号、电脑账号 ACTIVE |
| `admin_rpc.insurer_update` | 070:362-416 | 状态从 ACTIVE 改成 SUSPENDED 时：作废这家保险公司全部人员的小程序会话和电脑会话（复用 074 的 `farm.insurer_person_stop_sessions`）、把它全部 ACTIVE 的大屏幕账号的 `admin_users.status` 改成 DISABLED 并作废会话；改回 ACTIVE 时：把 ACTIVE 的大屏幕账号的 `admin_users.status` 改回 ACTIVE（人的会话不恢复，重新登录即可） |
| `admin_rpc.insurer_list()` | 070 | `Insurer` 多一项 `next_expiry_in_days int\|null`：与 `next_expiry` 同一条授权、和 `Grant.expires_in_days`（070:294-295）同一算法 |
| `farm.insurer_alert_finish` | 076:466-503（最终修复后的版本） | ①`p_status` 多接受 `'FAILED_FINAL'`：存成 `FAILED`、`next_attempt_at=NULL`（以后不再取到）；②`p_reason='WECHAT_43004'` 时，把这个人 `farm.insurer_channel_bindings` 的服务号 `subscribed` 改成 false、`checked_at=now()` |

新函数（属主 `huahai_owner`，授 `huahai_farm_runtime`）：

| 函数 | 作用 |
|---|---|
| `farm.insurer_display_view() RETURNS jsonb` | `farm.actor() IS NULL` 且 `farm.admin_id` 是在用保险公司 ACTIVE 的大屏幕账号（电脑账号 ACTIVE）时，返回 `{insurer:{insurer_id, name, insurer_member_id:null, alert_push:false}, units:[…]}`，`units` 的形状和口径与 `farm.insurer_visible_units()` 完全相同；否则 NULL。写法参照 `farm.insurer_preview`（075:375-414） |

另外：075 正向脚本开头加“074 已执行”的检查（照 076 的写法）。

### 后台接口（Task 2）

前缀 `/api/iot/admin/v1`，全部要求平台超级管理员，写操作要 `Idempotency-Key` 和 CSRF，返回包在 `{data: …}` 里，做法同第 1 期 `insurer_admin.py`：

| 方法 路径 | 请求体 | 返回 |
|---|---|---|
| `GET /insurers/{insurer_id}/display-accounts` | — | `{items:[DisplayAccount]}` |
| `POST /insurers/{insurer_id}/display-accounts` | `{name, login_name, password}` | 201 `DisplayAccount` |
| `PATCH /insurers/{insurer_id}/display-accounts/{id}` | `{name?, status?, expected_version}` | `DisplayAccount` |
| `POST /insurers/{insurer_id}/display-accounts/{id}/password` | `{password}` | `DisplayAccount` |

- 密码 8–1024 位、不含空白、不去首尾空格，在 Python 用 `hash_admin_password` 哈希后再传数据库（规则同 `screen_accounts.py:25,74-81`）。登录名先在 Python 核一次规则。
- 改名、改状态、重设密码都先核对这个账号属于路径里的保险公司（同第 2 期 Task 8 的 `require_owned`）。
- 新错误码：`LOGIN_NAME_TAKEN` 409“这个登录账号已经被占用”、`LOGIN_NAME_INVALID` 422“登录账号只能用 4–32 位小写字母、数字或下划线”、`PASSWORD_TOO_SHORT` 422“密码至少 8 位”、`PASSWORD_POLICY` 422“密码不能包含空格”、`INSURER_SUSPENDED` 409“这家保险公司已停用，先恢复保险公司”。

后台 `/me` 和登录成功返回的 `function_access`（大屏幕账号）：

```
{surface_mode:"INSURER_SCREEN", effective_permissions:[], route_permissions:[],
 insurer:{insurer_id,name}|null, insurer_account:"PERSON"|"DISPLAY"}
```

### 农事侧（Task 3）

不新增路由。大屏幕账号的电脑会话进 `/api/iot/farm/v1/insurer/…` 时：

- actor 是 `{user_id: None, admin_user_id, admin_session_id, insurer_display: True, …}`；
- 读接口（home、units、units/{id}/…、alerts、geometries、文件凭据和下载）的结果和这家保险公司的人完全相同；
- `/insurer/me` 返回 `{insurer:{insurer_id,name}, display_name:<大屏幕账号名称>, alert_push:false}`；
- 本人设置类接口（`/insurer/me/alert-channels`、`PATCH /insurer/me`、服务号绑定、订阅）→ 404；
- 带 `as_insurer` → 404。

---

## 后端

### Task 1：迁移 077

**在哪做**：工作目录 `huahai-iot-insurer-p5-db`，分支 `claude/insurer-p5-db`（从 `claude/insurer-access` 分出）；测试库 55856（容器 `huahai-insurer-pg16-f`，已执行到 076 最终修复版）。

**Files:**
- Create: `sql/baseline/next/077_insurer_display_accounts.sql`、`sql/baseline/next/rollback/077_insurer_display_accounts_down.sql`
- Modify: `sql/baseline/next/075_insurer_screen.sql`（开头加“074 已执行”的检查）
- Test: `tests/farm/test_insurer_077_postgres.py`；`tests/farm/test_insurers_070_postgres.py` 等往返用例的 `LATER_DOWNS` 加 077 回退行

**Interfaces:**
- Consumes: 070 的 `insurer_*` 写法和审计、022 的登录名查重和作废会话、074 的 `farm.insurer_person_stop_sessions`、075 的 `insurer_preview`、076 的 `insurer_alert_finish`。
- Produces: “接口 → 数据库”一节的全部对象。

- [ ] **Step 1：写失败的测试**（建保险公司和人照 `tests/farm/insurer_scene.py` 或 `tests/farm/test_insurers_070_postgres.py` 的辅助函数；平台超管照 `iam.request_capabilities` + `SET LOCAL ROLE huahai_admin_login` 的做法）

```python
def test_create_display_account_has_no_company_or_person():
    # insurer_display_create → admin_users 有这一行、user_roles 只有 VIEWER；
    # user_organization_scopes / user_station_scopes / function_permission_sets 没有它的行；
    # farm.business_users 里没有 linked_admin_user_id = 它的行
    # 同名登录账号（大小写不同）再建 → LOGIN_NAME_TAKEN

def test_identity_recognizes_display_account():
    # insurer_screen_identity(账号) → {kind:"DISPLAY", insurer:{…}, display_name}；人的账号 → kind "PERSON"；普通账号 → NULL
    # 停用账号 → insurer null；保险公司停用 → insurer null

def test_display_account_reads_only_its_insurers_units():
    # 以 farm.actor 为空、farm.admin_id=该账号、farm.insurer_id=该保险公司开事务：
    #   insurer_can_read_unit(授权的塘) 真、未授权的塘假；另一家保险公司的编号 → 假
    #   insurer_display_view() 的 units 与这家保险公司的人自己调 insurer_visible_units() 相同
    # 账号停用后 → 假 / NULL

def test_suspending_insurer_signs_everyone_out():
    # 保险公司有一个人（有小程序会话和电脑会话）和一个大屏幕账号（有会话）
    # insurer_update(status SUSPENDED) → 三种会话都已作废；大屏幕账号 admin_users.status = DISABLED
    # 停用期间 insurer_display_update(status ACTIVE) → INSURER_SUSPENDED
    # insurer_update(status ACTIVE) → 大屏幕账号 admin_users.status = ACTIVE

def test_password_reset_and_suspend_revoke_sessions():
    # 改密码、停用账号 → 会话作废；只改名 → 会话还在

def test_finish_final_and_unsubscribed():
    # finish(…, 'FAILED_FINAL', 'WECHAT_40001', NULL) → FAILED 且 next_attempt_at 为空，insurer_alert_due 不再取到
    # finish(…, 'FAILED', 'WECHAT_43004', NULL) → 这个人的服务号绑定 subscribed = false

def test_list_has_next_expiry_in_days():
    # 一条 10 天后结束的授权 → next_expiry_in_days 与这条 Grant 的 expires_in_days 相同

def test_migration_077_round_trip():
    # 执行 → 回退 → 再执行；回退前建的大屏幕账号在回退后 admin_users.status = DISABLED、会话作废
    # 076 回退时 077 还在 → 拒绝；077 在 076 缺失时执行 → 报错
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_077_postgres.py -q`。
- [ ] **Step 3：写 077 和回退文件，改 075 开头。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_insurer_074_postgres.py tests/farm/test_insurer_075_postgres.py tests/farm/test_insurer_076_postgres.py tests/farm/test_insurers_070_postgres.py tests/farm/test_screen_accounts_postgres.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险公司大屏幕账号与停用即退出（迁移 077）`。

### Task 2：后台侧——大屏幕账号管理接口、身份标记、少查几次库

**在哪做**：工作目录 `huahai-iot-insurer-p5-admin`，分支 `claude/insurer-p5-admin`（从 Task 1 的提交分出）；测试库 55851（补执行到 077）。

**Files:**
- Modify: `src/huahai_iot_admin/insurer_admin.py`（四条路由、`PostgresInsurerStore` 四个方法、错误码）
- Modify: `src/huahai_iot_admin/api.py`（`require_session` 把 `insurer_screen_identity` 的结果存进 `request.state`，同一请求内 `effective()`、`farm_iam_authenticator` 复用；`farm_iam_authenticator` 返回的 principal 加 `insurer_display: bool`）
- Modify: `src/huahai_iot_admin/function_permissions.py`（`effective()` 的 INSURER_SCREEN 分支加 `insurer_account`，读 `request.state` 里已有的结果时不再查库——如果 `effective()` 拿不到 request，就在 `api.py` 层把结果传进去，二选一，在报告写明）
- Modify: `src/huahai_iot_admin/api.py`（会话时长：大屏幕账号登录时签发、每次请求顺延、续期都按 10 年算，Cookie `max_age` 同样；判断依据是登录时 `insurer_screen_identity` 的 `kind == "DISPLAY"`；`AdminSettings` 加一项 `insurer_display_session_seconds`，默认 10 年）
- Modify: `deploy/nginx-admin-route-map.conf.example`（加四条）
- Test: `tests/admin/test_insurer_admin_api.py`（假仓库）、`tests/admin/test_insurer_display_login_postgres.py`（真库）

**Interfaces:**
- Consumes: Task 1 的四个 `admin_rpc.insurer_display_*` 和改过的 `insurer_screen_identity`。
- Produces: “接口 → 后台接口”一节；principal 的 `insurer_display`。

- [ ] **Step 1：写失败的测试**

```python
# tests/admin/test_insurer_admin_api.py（假仓库）
def test_display_account_routes_are_platform_only():  # 公司管理员调四条路由 → 403，repo 没被调用
def test_create_display_account_hashes_password():    # 仓库收到的是 $argon2id$ 开头的哈希，不是明文；密码 7 位 → 422 PASSWORD_TOO_SHORT
def test_display_account_must_belong_to_insurer_in_path():  # 属于 i1 的账号用 /insurers/i2/... 改 → 404，写函数没被调用

# tests/admin/test_insurer_display_login_postgres.py（真库）
def test_display_account_reaches_only_insurer_reads():
    # 平台超管建账号 → 用登录名和密码 POST /auth/login 成功
    # /me 的 function_access.surface_mode == "INSURER_SCREEN"、insurer_account == "DISPLAY"、insurer.name 正确
    # /organizations、/users、/insurers、/screens、/auth/password/set → 403 INSURER_SCREEN_ONLY
def test_suspended_display_account_cannot_log_in():
    # 停用账号后旧会话 401、重新登录失败；保险公司停用期间登录失败
def test_display_account_session_stays_logged_in():
    # 大屏幕账号登录后 admin_sessions 的 idle/absolute 到期时间都约 10 年后；把时钟拨到 9 小时、20 天后请求 /me 仍 200
    # 保险人员扫码登录的电脑账号、普通后台账号仍是 15 分钟 / 8 小时
    # 重设密码后旧会话 401
def test_identity_is_looked_up_once_per_request():
    # 计数假仓库：一个保险账号请求 GET /me 只查一次 insurer_screen_identity
```

- [ ] **Step 2：跑测试确认失败。**
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/admin/test_insurer_screen_login_postgres.py tests/admin/test_qr_login_postgres.py tests/admin/test_farm_deployment_assets.py -q`（后者 2 条基线失败照旧）。
- [ ] **Step 5：提交** `feat(insurer): 后台管理保险公司大屏幕账号`。

### Task 3：农事侧——大屏幕账号的认人路径、写请求核 CSRF

**在哪做**：工作目录 `huahai-iot-insurer-p5-farm`，分支 `claude/insurer-p5-farm`（从 Task 1 的提交分出）；测试库 55852（补执行到 077）。和 Task 2 同时做，不改对方的文件。

**Files:**
- Modify: `src/huahai_iot_farm/service.py:144-148`（principal 带 `insurer_display` 且找不到关联业务人员时，直接返回 `user_id=None` 的 actor，不调 `ensure_admin_actor`；只在不带 `organization_id` 的请求上允许）
- Modify: `src/huahai_iot_farm/insurer_access.py`（`resolve`：actor 是大屏幕账号时在身份级只读事务里调 `farm.insurer_display_view()`；`view` / `view_by_company` 的替身事务用 `user_id=None`、`admin_id`）
- Modify: `src/huahai_iot_farm/repository.py:1062-1065`（保险分支多允许一种“没有业务人员”的情况：`InsurerView` 加 `display: bool`，为真且有 `admin_id` 时放行；真正的认人由 `insurer_can_read_unit` 在库里做）
- Modify: `src/huahai_iot_farm/insurer_api.py`（`Ctx._actor` 加 `write` 参数：POST / PATCH / DELETE 路由用 `write=True`，让电脑会话的写请求核 Origin 和 CSRF；小程序会话不受影响）
- Modify: `src/huahai_iot_farm/insurer_media.py`（凭据和下载认大屏幕账号：`actor` 记 null，按 `admin_user_id` / `admin_session_id` 核会话）、`src/huahai_iot_farm/insurer_channels.py`（大屏幕账号一律 404）、`src/huahai_iot_farm/api.py:600-624`（`/insurer/me` 对大屏幕账号返回账号名称）
- Test: `tests/farm/test_insurer_display_postgres.py`

**Interfaces:**
- Consumes: Task 1 的 `farm.insurer_display_view()`、改过的 `farm.insurer_can_read_unit`；principal 的 `insurer_display`（Task 2 产出；本任务测试里直接构造这个 principal）。
- Produces: “接口 → 农事侧”一节。

- [ ] **Step 1：写失败的测试**（大屏幕账号的电脑会话：用 Task 1 的函数建账号，再照 `tests/farm/test_screen_accounts_postgres.py` 的 `admin_app` 做法登录；或直接构造带 `insurer_display: True` 的 IAM principal，二选一，在报告写明）

```python
def test_display_account_sees_exactly_the_insurers_grants(ins):
    # 授权 pond_a（ALL）。大屏幕账号 GET /insurer/home → 只有 pond_a，和保险人员自己调的结果相同
    # GET /insurer/units/{pond_b} → 404；带 as_insurer → 404
def test_display_account_never_gets_a_business_user(ins):
    # 登录、读首页、读档案、换文件凭据、下载 → farm.business_users 行数不变，没有 linked_admin_user_id 指向它
def test_display_account_personal_routes_are_404(ins):
    # /insurer/me 200 且 display_name 是账号名称、alert_push false；/insurer/me/alert-channels、PATCH /insurer/me、订阅 → 404
def test_display_account_media_grant_is_bound_to_its_session(ins):
    # 换凭据 → 下载 200；同一家保险公司的人拿这份凭据 → 404
def test_cookie_writes_need_csrf(ins):
    # 保险人员的电脑会话不带 X-CSRF-Token POST 换文件凭据 → 403；带上 → 200；小程序会话照旧 200
def test_suspended_display_account_reads_nothing(ins):
    # 账号停用后（会话已作废）→ 401
```

- [ ] **Step 2：跑测试确认失败。**
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_insurer_preview_postgres.py tests/farm/test_insurer_media_postgres.py tests/farm/test_insurer_access_postgres.py tests/farm/test_insurer_routes_closed_postgres.py tests/farm/test_screen_accounts_postgres.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险大屏幕账号读取保险接口，电脑会话写请求核 CSRF`。

### Task 4：通知加固

**在哪做**：工作目录 `huahai-iot-insurer-p5-notify`，分支 `claude/insurer-p5-notify`（从 Task 1 的提交分出）；测试库 55854（补执行到 077）。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_notify.py`
- Test: `tests/farm/test_insurer_notify_postgres.py` 补用例

**Interfaces:**
- Consumes: Task 1 改过的 `farm.insurer_alert_finish`（`FAILED_FINAL`、`WECHAT_43004`）。

要点：

- `plan_log`：保存点里遇到 `psycopg.errors.SerializationFailure`、`DeadlockDetected` 重新抛出（让整个事务按现有机制重试），其他错误照旧只记日志。
- `_deliver_one`：`ChannelError.retryable` 为假时用 `FAILED_FINAL` 回写，不再重试；`WECHAT_43004` 的回写由数据库函数处理绑定。
- `build_message` 的位置：拼成“公司·基地·塘名”后超过 20 字时，先截公司名、再截基地名（各自末尾加“…”），塘名始终完整；只有塘名自己超过 20 字才截塘名。

- [ ] **Step 1：写失败的测试**

```python
def test_serialization_failure_is_not_swallowed():   # monkeypatch 让排队抛 SerializationFailure → plan_log 抛出
def test_unsubscribed_oa_marks_binding_and_stops():  # 假服务号通道抛 ChannelError("WECHAT_43004", retryable=False) → 行 FAILED、不再被取到、绑定 subscribed false
def test_location_keeps_pond_name():                 # 公司名 18 字、基地 6 字、塘名“3 号塘” → 结果 ≤20 字且以“3 号塘”结尾
```

- [ ] **Step 2：跑测试确认失败。**
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_alert_delivery_postgres.py tests/farm/test_alert_channels.py -q`。
- [ ] **Step 5：提交** `fix(insurer): 保险提醒不吞并发冲突、取消关注后停发、位置保留塘名`。

## 管理后台

### Task 5：admin-web——“大屏幕账号”标签、列表到期提醒、保险公司改名和停用

**在哪做**：工作目录 `huahai-iot-insurer-p5-web`，分支 `claude/insurer-p5-web`（从 `claude/insurer-access` 分出，按“接口”一节用演示数据做，不依赖后端任务）。

**Files:**
- Create: `admin-web/src/insurers/InsurerDisplays.tsx`
- Modify: `admin-web/src/insurers/insurers.api.ts`（`DisplayAccount` 类型、四个接口函数、演示数据、`Insurer.next_expiry_in_days`、错误码文字）、`admin-web/src/insurers/InsurersPage.tsx`、`admin-web/src/insurers/model.ts`、`admin-web/src/insurers/insurers.css`
- Test: `admin-web/src/insurers/insurers.test.tsx`

规则：

- **第三个标签“大屏幕账号”**（`Tab` 加 `'displays'`），写法参照 `peopleBoard/ScreenAccounts.tsx`：
  - 表格：名称、登录账号、状态（正常 / 已停用）、最近登录（没有写“还没登录过”）；窄屏用卡片。
  - “新建大屏幕账号”抽屉：名称、登录账号（提示规则）、密码（至少 8 位）；成功后显示一次“登录账号 + 密码，请记下来，之后看不到密码”，关掉后不再显示。
  - 行内操作：改名、重设密码（确认框写“这台屏幕会退出登录，要用新密码重新登录”）、停用 / 恢复（停用要第二次确认）。
  - 说明一行小字：“大屏幕账号用于办公室长期挂着的屏幕，用账号密码登录，看到的和这家保险公司的人一样。”
- **列表到期提醒**：卡片原来的“最近到期 {date}”改成 `最近到期 {date} · 还剩 N 天`，N ≤ 30 用警示色（和授权卡片同一规则，复用 `model.ts`）；没有生效中的授权照旧。
- **保险公司改名和停用**：详情头加“修改”（名称、备注，同新建的表单）和“停用 / 恢复”（停用要第二次确认，确认框写“停用后，这家保险公司的人和大屏幕账号会立即退出，恢复后授权照旧”）；调已有的 `insurersApi.update`，带 `expected_version`。
- 出错就地显示 `role="alert"` 的一行文字；演示传输层支持全部新操作。

- [ ] **Step 1：写失败的测试**

```tsx
it('新建大屏幕账号后只显示一次密码', async () => {})
it('重设密码要确认，并提示屏幕会退出', async () => {})
it('停用大屏幕账号要第二次确认', async () => {})
it('列表卡片显示剩余天数，30 天内警示', () => {})   // next_expiry_in_days 31 → 不警示；30 → 警示
it('停用保险公司要第二次确认，带 expected_version', async () => {})
```

- [ ] **Step 2：跑测试确认失败** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/insurers`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试、类型检查和构建** `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/insurers src/insurerScreen && npm run typecheck && VITE_ADMIN_MODE=api npm run build`。
- [ ] **Step 5：提交** `feat(admin-web/insurers): 保险公司大屏幕账号、列表到期提醒、改名与停用`。

---

### Task 6：合并、验收与文档

**在哪做**：主工作目录（`claude/insurer-access`），测试库 55853（执行 077）。

- [ ] **Step 1：合并** `p5-db → p5-admin → p5-farm → p5-notify → p5-web`。
- [ ] **Step 2：封闭性测试扩一条**（`tests/farm/test_insurer_routes_closed_postgres.py`）：大屏幕账号调每个 `/insurer/` 路由，读接口和保险人员结果一致、本人设置 404、带 `as_insurer` 404。
- [ ] **Step 3：全量测试各跑一次**（平台、admin-web），和基线逐条对比。
- [ ] **Step 4：本机验收**（验收子代理 Opus high；真实接口；能开浏览器就开 admin-web 看一眼）：
  1. 平台超管在“保险公司 › 大屏幕账号”建账号 → 用账号密码在后台登录页登录 → 落在保险大屏，内容和这家保险公司的人扫码登录看到的一致。
  2. 地址栏改成 `/organizations`、`/insurers`；直接请求后台和农事其他接口 → 回到保险大屏 / 403。
  3. 登录后的会话到期时间约 10 年后（一直登录）；重设密码 → 屏幕退出，新密码能登录；停用 → 退出且登录失败；恢复 → 能登录。
  4. 停用保险公司 → 它的人（小程序和电脑）和大屏幕账号全部退出；恢复后大屏幕账号能登录、授权照旧。
  5. 列表卡片显示“还剩 N 天”，30 天内警示色。
  6. 库里 `farm.business_users` 在整个过程中没有为大屏幕账号新增任何一行。
- [ ] **Step 5：写文档**：`docs/plans/INSURER_ACCESS_PHASE5_ACCEPTANCE_20261129.md`；`docs/DEPLOYMENT.md` §16 补 077 的顺序（076 之后）与回退（回退会停用全部保险大屏幕账号；回退后再执行 077 怎么恢复）、后台 nginx 新增四条；设计稿 §16 补本期结论。
- [ ] **Step 6：提交** `docs(insurer): 第 5 期验收记录与部署说明`。

**上线前闸门（要用户授权）**：077 和第 2–4 期的 074–076 一起，在生产备份演练库上执行、回退、再执行，核对 `farm._history_contract_ok()` 前后为真。

## 并行安排

| 波次 | 同时做 | 测试库 |
|---|---|---|
| 1 | Task 1、Task 5 | 55856；—（演示数据） |
| 2 | Task 2、Task 3、Task 4 | 55851、55852、55854 |
| 3 | Task 6 | 55853 |

Task 2 改后台的 `api.py` / `function_permissions.py` / `insurer_admin.py`，Task 3 改农事的 `service.py` / `insurer_access.py` / `repository.py` / `insurer_api.py` / `insurer_media.py` / `insurer_channels.py` / `api.py`（农事那个），Task 4 只改 `insurer_notify.py`，三者不重叠。

## 本期不做

- 大屏幕账号只看部分塘（看到的和这家保险公司的人一样，设计稿 §4）。
- 地块补全（设计稿的第二步）、存证凭证（第三步）。
- 小程序 `npm run check` 在 pages/reports 的三处原有失败（上传小程序前另行处理）。
