# 用户系统简化 第四期：场长管本基地的人 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 公司超级管理员和场长在电脑后台与小程序里都能“添加人员”（填手机号即进公司）、处理“选了基地”的加入申请、改职责和塘、停用 / 恢复、解除微信绑定；场长只能管本基地的人，越界由服务端拒绝；每个人能自己换手机号（短信验证，不要验证器）；公司超级管理员有“公司设置”页（公开申请开关、超级管理员名单）。

**Architecture:** 一个服务端闸门 `member_authority`（Python，同一事务、在成员行加锁之后执行）承载 §5.6 全部规则，所有改人的接口（新的和旧的）都必须过它；场长的“本基地” = 他在用的“整个基地”范围行（全公司场长 = 全部基地）。跨人写入（按手机号建人 / 复用人、解除微信、手机号让给新的人、换号同步电脑登录）放进迁移 019 的 SECURITY DEFINER 函数。前端只消费下面“接口”一节，三条线（后端 / 管理后台 / 小程序）在各自 worktree 并行。

**Tech Stack:** Python 3.11 / FastAPI / psycopg3 / PostgreSQL 16（FORCE RLS）；admin-web React 19 + Vite 7 + vitest；微信小程序（node --test）。

**Spec:** `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.2、§5.5、§5.6、§5.7（不是空白时的表、换手机号）、§5.8、§5.9、§6.2 后续各期（加入申请加 `station_id`）、§6.3 后续各期、§7.1、§7.3 人员 / 添加人员 / 通过申请 / 公司设置 / 我的账号、§7.4 首次进入 / 我的 / 人员管理、§7.5、§7.6、§8 第四期、§11（含 13–18）、§12（5、6、7、9、15、20、21、22）。

## 现状（研究结论，行号以 `claude/p2-backend` @472312b 为准）

- 人员接口（`src/huahai_iot_farm/api.py`）：`GET /members` 729、`GET /members/{id}` 742、`POST …/configuration` 758（`member_configuration.replace` → `member_lifecycle.patch` + `join_requests.configure_approved`）、`PATCH /members/{id}` 762（停用 / 恢复，`member_lifecycle.patch` 139）、`POST /members/from-admin` 774（只查 `members.update`）、`GET/PUT …/scopes` 798/812（GET 只调 `tx.admin()`，不查范围）、`…/permissions` 851/855、`…/adjustments` 871/875（`member_adjustments.require_manager` 144 = 只超管）、`/join-requests` 681（列本公司全部）、`…/decision` 700（`member_lifecycle.approve` 167）、`/companies/public-search` 481、`POST /companies/{org}/join-requests` 534（`join_requests.create` 44，无基地）、`/me/join-requests` 553、`…/withdraw` 568、`/directory-settings` 945/960（`company.directory.update`）。
- 管人只给超管：`permissions.py:156-165` `OWNER_ONLY`（`members.update/scope_manage/join_review/permission_manage/…`、`company.directory.update`）；`effective_permissions.py:37` `ROLE_ONLY_CODES` 只给 COMPANY_ADMIN 读码，`:59` 对非超管一律扣掉 `OWNER_ONLY`；路由码在 `permissions.py:318-343`，由 `service.py:185-196` 在进事务前检查。`repository.py:395` `is_company_permission_owner`（平台超管恒真）、`:409` `permissions()`、`:440` `_member_scope_sql`（站 / 组 / 塘 / 仓库）。
- 范围存 `farm.member_scopes`（station/group/unit/warehouse 四选一，`live_schema_before_20261114.sql:38848`），`scope_mode` 在成员行；停用时保留范围行（`member_lifecycle.py:142-156`）；`member_access.resource_key` 145。
- 加入申请表 `farm.company_join_requests`（:37608）无 `station_id`；RLS `join_boundary`（:57762）按公司；`farm.company_directory_settings`（:37591）`public_join_enabled`，开通公司写 true（011:236）。小程序不是成员时看不到基地：`iot.stations` 对农事运行角色只有 `farm_runtime_station`（:59315，限当前公司）。
- 人：`farm.business_users`（phone 唯一）RLS `user_boundary`（:58622）只能写自己；`farm.wechat_identities` `identity_boundary`（:57703）只能看自己；`farm.app_sessions` `session_boundary`（:58508）。→ 给别人建人、解绑、清号都需要 definer 函数。当前没有任何“解除微信绑定”代码。
- 已停用的人：`011:79` 开通 / 加超管遇 `DISABLED` 直接报 `PHONE_BELONGS_TO_DISABLED`；`012:100` 认领判定遇对方非 ACTIVE 一律 CONFLICT；“在所有公司都停用但人仍 ACTIVE”的对方会被判 REBIND（新机主会接管旧人历史——第四期按 §5.9 / §12-15 改为“清掉旧人手机号后按新的人处理”）。
- 换手机号：小程序 `POST /me/phone`（`phone_binding.bind` 163）对已验证的人也能改号，但会覆盖姓名、不同步电脑登录；电脑 `POST /auth/phone/change`（`phone_api.py:288`）对 `requires_mfa` 要求验证器（:296-303），SQL `admin_rpc.phone_identity('change_phone')`（010:187-214）对 ENROLLED / 高角色仍硬要求验证器挑战（未接 `iam.mfa_required()`），且只改 `iam.phone_identities`，不改 `farm.business_users.phone`、不改登录名 `sms_<摘要>`；短信证明里没有明文手机号（`phone_auth.py`），电脑换号需要请求里带明文手机号并按摘要比对（同第三期短信登录做法）。
- 管理后台：`peopleBoard/PeopleWorkspace.tsx` 是卡片列表 + 对话框，范围只有“全公司 / 逐个塘”（:216-226），没有“添加人员”、人员资料、基地范围、解除微信；`canManage = members.update`（:36）；`roles/RolePicker.tsx:27` 不可选公司超级管理员；菜单 `AdminSidebar.tsx:29` “人员与公司”，`people` 属 `farmSidePages`（:59）对所有后台成员可见；`PhoneChange.tsx` 已有换号表单（MFA 栏仅在服务端要求时出现）。
- 小程序（`huahai-iot-miniapp-user-system-20261123`，`claude/mini-user-system-p1`）：`pages/company/people/index.js`（282 行单页，待批准 / 成员两个页签，按塘 / 仓库选范围，草稿与回执重放），入口在 `pages/company/index.js:6`“成员与加入待办”；加入流程在 `pages/login/index.js`（搜公司 199、提交 315、撤回 364，无基地）；`pages/bindPhone` 首登；`platform/people`、`platform/person` 是平台工作台旧页（不改）。

## Global Constraints

- 三条线各用自己的 worktree，不连服务器、不部署、不上传小程序：
  - 后端 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-p4-backend`（分支 `claude/p4-backend`，从第三期合并后的 `claude/user-system-simplify` 拉出），测试库容器 `huahai-user-system-p4`、端口 **55815**（`HUAI_TEST_PG_NAME=huahai-user-system-p4 HUAI_TEST_PG_PORT=55815 scripts/dev/live_test_db.sh up`）；永不碰 55801。
  - 管理后台 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-p4-web`（分支 `claude/p4-web`，同一起点；`admin-web/node_modules` 软链接到主工作目录）。
  - 小程序 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-user-system-p4`（分支 `claude/mini-user-system-p4`，从第二期小程序合并后的 `claude/mini-user-system-p1` 拉出）。
- 迁移 `sql/baseline/next/019_member_management.sql` + `rollback/019_member_management_down.sql`（017 归第二期；019 不得依赖 017（第二期）或 018（主线停用撤会话）的任何对象，谁先合并都能执行；主线已占 018，本期改为 019）。只新增或放宽；SECURITY DEFINER：`SET search_path TO 'pg_catalog'`、全限定名、`REVOKE ALL … FROM PUBLIC`、只授实际调用角色；属主沿用同 schema 现有函数（`farm.*` → `huahai_owner`，`admin_rpc.*` → `huahai_admin_rpc_owner`）；不授 BYPASSRLS；跨人写用 `set_config('farm.actor_id'/'farm.organization_id', …, true)` 并切回（同 012）。
- §5.6 全部由服务端强制：所有会改人的接口（含旧接口 `PUT …/scopes`、`POST …/configuration`、`PATCH /members/{id}`、`…/decision`、`POST /members/from-admin`）必须过 `member_authority`；界面隐藏不能代替。检查放在成员行加锁（`member_lifecycle.member_for_update`）之后、同一事务内。
- 手机号统一 `+861XXXXXXXXXX`；手机号摘要只由 Python `huahai_iot_admin.phone_auth.phone_hash` 计算，摘要密钥不进库。
- 写操作幂等：农事接口 body `client_command_id`（`tx.command` 回执），后台接口 `Idempotency-Key`。
- 界面中文，用词按 §7.5（添加人员 / 待批准 / 通过 / 不通过 / 停用 / 恢复 / 职责 / 范围）；不出现编号、权限码、“后台账号、最高负责人、IAM、验证器”。危险操作（停用、解除微信绑定、“是另一个人”）二次确认并写明后果，其他不弹确认（§7.1-7）。
- 不变：admin（平台超管）、旧后台账号、旧版小程序（不带基地的申请照常提交，只到公司超级管理员）、`/me/managed-*` 与“人员高级设置”旧页面、个人调整只给公司超级管理员。
- 审查与测试力度按仓库 `CLAUDE.md`：只测主流程和权限安全；审查 / 测试子代理 Sonnet + high；实现子代理只跑改动相关测试，全量只在合并联调时跑一次。
- 提交 `type(scope): 中文描述`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；`ruff check` 改动文件无新增；admin-web `npm run typecheck`；小程序 `npm test`（相关文件）+ `npm run check`。

## 规则（权威，后端实现、前端照此显示）

**谁能管谁（`member_authority`）**

| 当前人 | 判定 |
|---|---|
| 公司超级管理员（有效任命）或进入公司的平台超级管理员 | `kind=SUPER_ADMIN`：可管本公司所有人；可任命场长；个人调整；公司设置。仍受现有守卫：不能改 / 停自己、最后一位超管不能改 / 停（011 守卫，不动） |
| 在用的场长（`role_code=MANAGER`） | `kind=STATION_MANAGER`；本基地 = 他在用的“整个基地”范围行的基地（`scope_mode=ALL_COMPANY` 的场长 = 本公司全部基地）；只有塘 / 组范围的旧场长本基地为空 → 管不了任何人 |
| 其他 | `kind=NONE`：不能管人 |

场长能管某人，必须同时满足：不是自己；对方职责不是 MANAGER / COMPANY_ADMIN、也没有有效超管任命；对方 `scope_mode=SCOPED`；对方每一条保留的范围行（`valid_until` 为空或未到，停用的人范围行也算）都能落到本基地（站 = 本基地；组 / 塘 = 所在基地属本基地；仓库 = 所在基地属本基地，公司级仓库不算）；对方至少有一条范围行。场长要设的新职责只能是 TECHNICIAN / FARMER / WAREHOUSE / EQUIPMENT / OBSERVER；新范围只能是 `STATIONS`（⊆ 本基地）或 `UNITS`（塘都在本基地），不能是全公司。场长不能做个人调整、不能改公司设置、不能用 `from-admin`。

**范围选法**：`MANAGER` 与 `WAREHOUSE` 只能 `ALL_COMPANY` 或 `STATIONS`；其他职责三种都行；公司超级管理员不选范围。新接口不要求填写“理由”。

**添加人员时手机号已存在**（§5.8，§12-15/21/22）

| 判定 `outcome` | 条件 | 处理 |
|---|---|---|
| `NEW` | 没有这个手机号的人 | 新建这个人 + 成员关系 |
| `SAME_PERSON` | 有这个人，本公司没有成员关系，且他在别家公司在用（或从没加入过任何公司） | 直接把同一个人加入本公司 |
| `ACTIVE_HERE` | 本公司已有在用成员关系 | 拒绝新增，返回“这个手机号已在本公司：姓名、职责”，给 [改职责和塘]（仅 `can_manage`） |
| `STOPPED` | 本公司有停用的成员关系，或这个人在所有公司都已停用 | 由操作的人选：`RESTORE`（恢复这个人：本公司有关系则恢复它，没有则加入）或 `NEW_PERSON`（旧记录清掉手机号、手机号验证状态、微信绑定、电脑登录手机号，历史全留，再新建一个人）。**这个人在别家公司仍在用时 `can_be_new_person=false`，只能恢复**（号码仍被在用的人占着，§12-15） |

**恢复时没有手机号**（§5.9 最后一行）：成员所属的人手机号已被清（曾选过“是另一个人”）→ 恢复必须同时填新手机号，新号按上表判定，只接受 `NEW`。

**小程序自己验证号码时旧机主已全部停用**（§5.9、§12-15）：`farm.phone_claim_outcome` 新增结果 `RETIRE`——对方在用（人 ACTIVE）、至少有一条成员关系且全部不是 ACTIVE、在任何公司都没有有效超管任命 → 清掉对方手机号 / 微信 / 电脑登录手机号（历史保留），当前人按 `NEW` 处理。换手机号时同样适用。

## 接口（三端共用，权威；前端按此并行开发）

前缀：农事 `/api/iot/farm/v1`（小程序会话或电脑后台 Cookie 均可），`ORG = /organizations/{organization_id}`；后台 `/api/iot/admin/v1`。成功 `{data:…, trace_id}`；失败 `{error:{reason_code, message}}`，`message` 直接给人看。

**共用类型**

```
RoleCode   = "COMPANY_ADMIN"|"MANAGER"|"TECHNICIAN"|"FARMER"|"WAREHOUSE"|"EQUIPMENT"|"OBSERVER"
ScopeInput = {mode:"ALL_COMPANY"}
           | {mode:"STATIONS", station_ids:[uuid] (1..50)}
           | {mode:"UNITS",    unit_ids:[uuid] (1..500)}
ScopeView  = {mode:"ALL_COMPANY"|"STATIONS"|"UNITS"|"CUSTOM"|"NONE", station_ids:[uuid], unit_ids:[uuid],
              label:string}      // label 例：“全公司”“东平基地、西平基地”“东平基地 5 口塘”“3 处范围”（旧的组 / 仓库组合 = CUSTOM）“未设置”
MemberItem = 现有成员字段（membership_id,user_id,display_name,role_code,status,scope_mode,version,
              is_company_permission_owner,adjusted_count,farm_access_summary…）不删，另加：
             { phone_masked: "+86138****0000"|null, phone_verified: bool, wechat_bound: bool,
               scope: ScopeView, can_manage: bool, is_self: bool }
```

**农事接口**

| # | 方法 路径 | 请求 | 返回 / 错误 |
|---|---|---|---|
| F1 | `GET ORG/me/member-authority` | — | `{kind:"SUPER_ADMIN"\|"STATION_MANAGER"\|"NONE", station_ids:[uuid], all_company:bool, can_adjust:bool, assignable_roles:[RoleCode], pending_count:int}`（SUPER_ADMIN 的 assignable 含 COMPANY_ADMIN；`pending_count` = 他能处理的待批准数，菜单 / “我的”角标用） |
| F2 | `GET ORG/members?q&status&role_code&station_id&cursor&limit` | 同现有 | `{items:[MemberItem], has_more, next_cursor}`；场长只看到“至少一条范围行在本基地”的人（含停用的人；本基地的其他场长、跨基地的人 `can_manage=false`）；`q` 额外匹配手机号后四位 |
| F3 | `GET ORG/members/{membership_id}` | — | `MemberItem`；场长看不到的人 → 404 |
| F4 | `POST ORG/members/phone-check` | `{phone}` | `{outcome:"NEW"\|"SAME_PERSON"\|"ACTIVE_HERE"\|"STOPPED", display_name?:string, member?:MemberItem, stopped_here?:bool, can_be_new_person?:bool}`（`display_name` 只在 ACTIVE_HERE / STOPPED 返回；只读，需 `kind≠NONE`） |
| F5 | `POST ORG/members` | `{client_command_id, display_name(1..40), phone, role_code, scope?:ScopeInput, if_stopped?:"RESTORE"\|"NEW_PERSON"}` | 201 `{outcome:"CREATED"\|"ADDED_EXISTING"\|"RESTORED"\|"NEW_PERSON", member:MemberItem}`；`role_code=COMPANY_ADMIN` → 409 `SUPER_ADMIN_ROLE_RESERVED`“公司超级管理员请在‘公司设置’里添加”；409 `PHONE_ACTIVE_HERE`；409 `PHONE_STOPPED_CHOICE_REQUIRED`；409 `NEW_PERSON_NOT_ALLOWED`（对方别家在用）；403 `ROLE_NOT_ASSIGNABLE` / `SCOPE_OUTSIDE_STATION`；422 `SCOPE_MODE_NOT_ALLOWED` / `SCOPE_REQUIRED` |
| F6 | `PUT ORG/members/{membership_id}/assignment` | `{client_command_id, expected_version, role_code, scope:ScopeInput}` | `{member:MemberItem}`；COMPANY_ADMIN → 409 `SUPER_ADMIN_ROLE_RESERVED`；403 `MEMBER_OUTSIDE_STATION`“这个人不只在你管的基地，请由公司超级管理员处理”/ `ROLE_NOT_ASSIGNABLE` / `SCOPE_OUTSIDE_STATION` / `CANNOT_CHANGE_SELF`；409 `VERSION_CONFLICT` / `LAST_SUPER_ADMIN` |
| F7 | `PATCH ORG/members/{membership_id}`（现有） | `{client_command_id, expected_version, status:"ACTIVE"\|"SUSPENDED", phone?}` | 现有返回；恢复时人没有手机号且没带 `phone` → 409 `PHONE_REQUIRED_FOR_RESTORE`“原手机号已给了别人，请填一个新手机号”；带的号不是 NEW → 409 `PHONE_BELONGS_TO_OTHER`；越界同 F6 |
| F8 | `POST ORG/members/{membership_id}/wechat-unbind` | `{client_command_id, expected_version}` | `{member:MemberItem}`（`wechat_bound=false`）；对方所有小程序会话立即作废；不能对自己；越界同 F6；本来没绑 → 幂等成功 |
| F9 | `GET /companies/{organization_id}/join-stations` | — | `{items:[{station_id, name}]}`（公司开放申请且在用时；否则 404） |
| F10 | `POST /companies/{organization_id}/join-requests`（现有） | 现有字段 + `station_id?:uuid` | 现有返回 + `station_id, station_name`；基地不属于该公司或已停用 → 422 `JOIN_STATION_INVALID`；不带 `station_id`（旧版小程序）照常成功，只到公司超级管理员 |
| F11 | `GET /me/join-requests`（现有） | — | 每项另加 `station_id, station_name`（`decision_note` 现有，不通过时即原因） |
| F12 | `GET ORG/join-requests?status=PENDING`（现有） | — | 每项另加 `station_id, station_name, phone_masked`；场长只看到 `station_id` 在本基地的申请；公司超级管理员看全部（含无基地） |
| F13 | `POST ORG/join-requests/{request_id}/decision`（现有） | 现有 + `scope?:ScopeInput`（与 `scope_mode/scopes` 互斥，同时给 → 422） | 现有返回 + `member?:MemberItem`；场长处理非本基地申请 → 404；通过时职责 / 范围同 F6 规则；不通过必须 `reason` |
| F14 | `POST /me/phone/change` | `{phone, challenge_id, code}`（验证码用现有 `POST /me/phone/codes` 发） | `{phone_masked, phone_verified:true}`；新号判定按 §5.7 表（当前人不是空白：对方是无历史的预建空壳 → 合并；对方全部停用 → RETIRE 后改号；其余 → 409 `PHONE_BELONGS_TO_OTHER`）；同时更新电脑登录用的手机号（下次电脑短信 / 密码用新号，旧号不能再登录） |
| F15 | `POST /me/phone`（现有） | — | 已验证过手机号的人再调用 → 409 `PHONE_ALREADY_VERIFIED`“换手机号请到‘我的账号’里更换”（不再静默改号、改名） |

**后台接口**

| # | 方法 路径 | 请求 | 返回 / 错误 |
|---|---|---|---|
| A1 | `POST /auth/sms/challenges`（现有） | `{phone, purpose:"CHANGE_PHONE"}` | 现有 |
| A2 | `POST /auth/phone/change`（现有） | `{challenge_id, code, phone, mfa_code?}`（**新增 `phone` 明文，按摘要与验证码记录比对**） | 现有 `{status:"SIGN_IN_REQUIRED"}`；`iam.mfa_required()` 为假时不再要求验证器（Python 与 SQL 两层）；关联了人的账号同时改 `farm.business_users.phone` 与登录名 `sms_<新摘要>`；新号属于别人 → 409 `PHONE_BELONGS_TO_OTHER` |
| A3 | `GET/POST /organizations/{organization_id}/super-admins`（现有，第一期） | — | 公司设置页的名单与 [添加] 直接用 |
| — | `GET/PATCH ORG/directory-settings`（农事，现有） | `{client_command_id, expected_version, public_join_enabled, public_summary}` | 公司设置页的开关；只超管 |

## Review Focus

1. **场长越界一律被服务端拒绝**，包括绕开新界面直接调旧接口（`PUT …/scopes`、`POST …/configuration`、`PATCH /members/{id}`、`…/decision`、`from-admin`、`…/adjustments`、`directory-settings`）→ Task 2 §5.6 矩阵用例。
2. **“是另一个人”不能抢走在用的人的号码**；旧记录历史全留、微信与手机号清掉、电脑上旧号也登录不了；新的人用这个号能登录 → Task 1 / Task 2 用例。
3. **解除微信绑定后**：对方小程序立刻退出；用同一手机号重新验证后回到原来的人（CLAIM），不新建人 → Task 1 用例。
4. **换手机号两端一致、无验证器**：小程序换号后电脑能用新号短信登录、旧号不能；电脑换号后人员名单显示新号；新号属于别人被拒 → Task 3 用例。
5. **申请选基地只到该基地场长和超管**；旧版不带基地的申请只到超管 → Task 2 用例。

### §5.6 实测矩阵（Task 2 用例与 Task 8 验收共用）

| 操作 | 平台超管（进入公司） | 公司超管 | 场长（东平） | 预期 |
|---|---|---|---|---|
| 添加养殖员到东平 | ✓ | ✓ | ✓ | 201 |
| 添加养殖员到西平 / 全公司 | ✓ | ✓ | ✗ | 403 `SCOPE_OUTSIDE_STATION` |
| 添加 / 改成场长 | ✓ | ✓ | ✗ | 403 `ROLE_NOT_ASSIGNABLE` |
| 改东平养殖员的职责和塘（塘都在东平） | ✓ | ✓ | ✓ | 200 |
| 改东平+西平都有塘的人 | ✓ | ✓ | ✗ | 403 `MEMBER_OUTSIDE_STATION` |
| 改另一位东平场长 / 公司超管 | ✓ | ✓（守卫照旧） | ✗ | 403 |
| 改自己 / 停用自己 | ✗ | ✗ | ✗ | 403 `CANNOT_CHANGE_SELF` |
| 停用 / 恢复东平养殖员 | ✓ | ✓ | ✓ | 200 |
| 个人调整 | ✓ | ✓ | ✗ | 403 |
| 通过东平的申请 / 西平的申请 / 无基地申请 | ✓/✓/✓ | ✓/✓/✓ | ✓/✗/✗ | 场长看不到后两种（404） |
| 解除东平养殖员微信 | ✓ | ✓ | ✓ | 200 |
| 公开申请开关 | ✓ | ✓ | ✗ | 403 |

---

### Task 1: 迁移 019（基地申请、按手机号添加、解绑、号码让给新的人、换号同步）

**Where:** 后端 worktree，端口 55815。

**Files:**
- Create: `sql/baseline/next/019_member_management.sql`、`sql/baseline/next/rollback/019_member_management_down.sql`
- Test: `tests/farm/test_member_management_019_postgres.py`

**Interfaces（Produces，供 Task 2 / 3）:**
- `farm.company_join_requests.station_id uuid NULL`（引用 `iot.stations`；与 `organization_id` 同公司由触发器或检查函数保证，写法参照现有 `member_scopes`）；索引 `(organization_id, station_id, status)`。
- `farm.public_join_stations(p_org uuid) RETURNS TABLE(station_id uuid, name text)`：公司 ACTIVE 且 `public_join_enabled` 才返回 ACTIVE 基地；EXECUTE 给 `huahai_farm_runtime`。
- `farm.member_phone_check(p_phone text) RETURNS jsonb`：以 `farm.company()` 为当前公司、`farm.actor()` 为操作人，返回 `{outcome, user_id?, display_name?, membership_id?, stopped_here, can_be_new_person}`（规则见上）；函数内先确认操作人是本公司有效超管（含平台进入公司，沿用 `farm.current_actor_is_company_permission_owner` 的判定）或在用场长，否则报 `HUAI_REASON:SCOPE_FORBIDDEN`（防止任意会话探号）。
- `farm.add_member_by_phone(p_display_name text, p_phone text, p_role text, p_scope_mode text, p_if_stopped text) RETURNS jsonb {membership_id, user_id, outcome}`：与开通公司同一把手机号咨询锁（`company-super-admin-phone:<phone>`，011）；NEW 建人（`display_name`、`phone`，未验证、无微信）；SAME_PERSON / RESTORE 复用人、插入或恢复成员关系（恢复时按 `p_role/p_scope_mode` 写，范围行由调用方随后整体替换）；NEW_PERSON 先退役旧人的号码（见下）再建人；ACTIVE_HERE / 未选择 / 不允许 NEW_PERSON 分别报 `HUAI_REASON:PHONE_ACTIVE_HERE` / `PHONE_STOPPED_CHOICE_REQUIRED` / `NEW_PERSON_NOT_ALLOWED`；拒绝 `p_role='COMPANY_ADMIN'`。职责 / 越界不在这里查（Task 2 闸门先查）。
- `farm.release_person_phone(p_user uuid, p_reason text)`（内部，不授运行角色）：清 `phone`、`phone_verified_at`，删该人全部 `farm.wechat_identities`，作废全部 `farm.app_sessions`，并调 `admin_rpc.release_shadow_phone(linked_admin_user_id)`（删 `iam.phone_identities` 行、作废该账号电脑会话）；写一行 `farm.person_claim_events`（放宽 outcome 检查加 `RETIRE`、`UNBIND`）。被 `add_member_by_phone`（NEW_PERSON）、`claim_person_by_phone`（RETIRE）、换号（RETIRE）共用。
- `farm.unbind_member_wechat(p_membership uuid) RETURNS jsonb {user_id, removed:int}`：目标须是 `farm.company()` 的成员；删该人全部微信身份、作废其全部小程序会话；不动手机号与电脑登录；写 `person_claim_events`（UNBIND）。
- `farm.company_member_identity_flags() RETURNS TABLE(user_id uuid, wechat_bound boolean)`：当前公司全部成员。
- 改 `farm.phone_claim_outcome` / `farm.claim_person_by_phone`：加 `RETIRE`（规则见上）；`RETIRE` 执行 = `release_person_phone(对方)` 后按 NEW 返回当前人。其余分支不变。
- `admin_rpc.sync_shadow_phone(p_admin uuid, p_phone_hash text) RETURNS jsonb`：改 `iam.phone_identities.phone_hash`（新号已被别的账号占 → `PHONE_IDENTITY_CONFLICT`），登录名改 `sms_<新摘要>`，作废该账号其他电脑会话；只授给 `huahai_owner`（由 farm definer 调用）。
- `farm.change_own_phone(p_phone text, p_phone_hash text) RETURNS jsonb {outcome}`：操作人 = `farm.actor()`；短信证明同 `claim_person_by_phone`（2 分钟内用过 `p_phone` 的验证码）；按 §5.7 表处理（NEW / MERGE / RETIRE；CLAIM、REBIND、CONFLICT → `PHONE_BELONGS_TO_OTHER`）；改 `phone`、`phone_verified_at`；有关联电脑账号时调 `admin_rpc.sync_shadow_phone`。
- 改 `admin_rpc.phone_identity` 的 `change_phone`：验证器挑战只在 `iam.mfa_required()` 为真时要求；新增入参 `phone`（明文，函数内用已核对的摘要匹配）；账号关联了人时同一事务改 `farm.business_users.phone/phone_verified_at` 与登录名（新号已属别的人 → `PHONE_BELONGS_TO_OTHER`，不在电脑端做合并）。

- [ ] **Step 1: 写失败用例**（真库，主流程 + 安全）：迁移后申请可带 `station_id`、带别家公司的基地被拒；`public_join_stations` 对关闭申请的公司返回空；场长会话能 `member_phone_check`、普通养殖员会话报 SCOPE_FORBIDDEN；`add_member_by_phone` 四种结果各一例（NEW 建人；别家在用 → SAME_PERSON 同一 user_id；本公司停用 + RESTORE → 同一成员关系恢复；全部停用 + NEW_PERSON → 旧人 phone 为空、微信删、历史行仍在、新人拿到号；别家在用 + NEW_PERSON → `NEW_PERSON_NOT_ALLOWED`）；`unbind_member_wechat` 后该人会话全部失效，再用空白微信验证同号 → CLAIM 回到原人；全部停用的旧机主 + 新微信验证同号 → RETIRE，新建人且旧人历史保留；`change_own_phone` 改号后 `iam.phone_identities` 与登录名同步、旧摘要查不到；电脑 `change_phone` 在 `mfa_required()=false` 时不需挑战、同步农事手机号；迁移回退 → 再执行成功。
- [ ] **Step 2: 运行确认失败**。 **Step 3: 实现迁移与回退**。 **Step 4: 通过**（55815 上来回执行；`tests/farm -k "phone or claim or join"` 无新增失败）。
- [ ] **Step 5: Commit** `feat(people): 迁移 019——申请选基地、按手机号添加、解除微信、号码让给新的人、换号同步`

### Task 2: 场长闸门 + 人员接口（F1–F13）

**Where:** 后端 worktree（Task 1 之后）。可与 Task 3 并行（另开 worktree `huahai-iot-p4-backend-phone`，端口 55816；两者只在 `api.py` 路由登记处可能冲突，合并时手工合）。

**Files:**
- Create: `src/huahai_iot_farm/member_authority.py`（`authority(tx) -> Authority`、`check_target(tx, member)`、`check_assignment(tx, role, scope)`、`stations_of_scopes(tx, rows)`）、`src/huahai_iot_farm/member_people.py`（phone-check、add、assignment、unbind、ScopeView 组装）
- Modify: `effective_permissions.py:36-37`（MANAGER 的只跟职责走的码：`members.read/update/scope_manage/join_review`，在扣 `OWNER_ONLY` 之后再加回）、`permissions.py:318-343`（`members/phone-check`、`…/assignment`、`…/wechat-unbind` → `members.update`；`me/member-authority` → 无）、`api.py`（F1–F13 路由；`from-admin` 774 加“只公司超管”；`…/scopes` 798/812 过闸门；`permission-resources` 对场长只返回本基地）、`models.py`（`ScopeInput`、`MemberAdd`、`Assignment`、`JoinRequest.station_id`、`JoinDecision.scope`、`MemberPatch.phone`、`WechatUnbind`）、`member_directory.py`（F2/F3 字段、场长过滤、`can_manage`/`is_self`）、`member_lifecycle.py`（`patch`/`approve` 过闸门；恢复无号时要号；`refuse_super_admin_role` 文案改“请在‘公司设置’里添加”）、`member_access.replace_scopes`（过闸门）、`member_configuration.replace`（过闸门）、`join_requests.py`（create 写 `station_id`；F12 列表按基地过滤；decision 过闸门、`scope` 转范围行）、`api.py:534`（F10）、F9 新路由
- Test: `tests/farm/test_station_manager_postgres.py`（§5.6 矩阵）、`tests/farm/test_member_add_postgres.py`

**Interfaces:**
- Consumes: Task 1 全部 SQL。
- Produces: 上面“接口”F1–F13（权威）。`Authority = (kind, station_ids: frozenset, all_company: bool, membership_id)`；闸门失败用上表的 reason_code。ScopeInput → 范围行：`ALL_COMPANY` → `scope_mode=ALL_COMPANY` + 结束全部范围行；`STATIONS` → SCOPED + 站行；`UNITS` → SCOPED + 塘行（复用 `member_access.replace_scopes` 的写法与审计）。

- [ ] **Step 1: 失败用例**（真库，只测主流程与越界）：§5.6 矩阵逐格（东平 / 西平两个基地、场长东平、养殖员东平、跨基地的技术员、另一位东平场长、公司超管、平台超管进入公司）；场长直接调旧接口 `PUT …/scopes` 把东平养殖员改到西平 → 403；场长调 `from-admin`、`adjustments`、`directory-settings` → 403；F2 场长名单不含只在西平的人、东平场长看到另一位东平场长但 `can_manage=false`；F5 四种 outcome 走通并返回 `MemberItem`（`phone_masked`、`wechat_bound=false`）；F7 恢复无号的人不带 phone → 409、带新号 → 200；F10 带东平基地提交、F12 东平场长看得到西平场长看不到、无基地申请只超管看到；F13 场长通过东平申请设东平 2 口塘 → 新成员 `scope.mode=UNITS`。
- [ ] **Step 2: 运行确认失败**。 **Step 3: 实现**。 **Step 4: 通过**；`tests/farm -k "member or join or permission"` 无新增失败。
- [ ] **Step 5: Commit** `feat(people): 场长管本基地的人——添加人员、改职责和塘、停用、解除微信、申请选基地（服务端强制 §5.6）`

### Task 3: 换手机号（F14、F15、A2）

**Where:** 后端（Task 1 之后，可与 Task 2 并行，见上）。

**Files:**
- Modify: `src/huahai_iot_farm/phone_binding.py`（新增 `change(tx, binding, body, phone_hash)`；`bind` 对已验证的人报 `PHONE_ALREADY_VERIFIED`）、`src/huahai_iot_farm/api.py`（`POST /me/phone/change`；手机号摘要用 `huahai_iot_admin.phone_auth.phone_hash`，密钥来源同第二 / 三期农事侧取法）、`models.py`（`PhoneChange`）、`src/huahai_iot_admin/phone_api.py:288-345`（`PhoneChangeRequest` 加 `phone`；验证器只在策略要求时检查；比对明文号摘要与验证码记录）、`src/huahai_iot_admin/phone_iam.py:179`（把 `phone` 传给 SQL）
- Test: `tests/farm/test_phone_change_postgres.py`、`tests/admin/test_phone_change_postgres.py`（或扩展现有 phone 用例）

- [ ] **Step 1: 失败用例**：小程序已验证的人发码 → `POST /me/phone/change` → 名单 `phone_masked` 变新号、电脑用新号短信登录是同一人、旧号短信登录不到；新号属于另一位有历史的人 → 409；已验证的人再调 `POST /me/phone` → 409；电脑端（公司超管影子账号、验证器策略关）换号无需验证器 → 农事人员手机号同步；请求里 `phone` 与验证码记录不符 → 拒绝。
- [ ] **Step 2–4**：失败 → 实现 → 通过；`tests/admin -k "phone or login"`、`tests/farm -k phone` 无新增失败。
- [ ] **Step 5: Commit** `feat(auth): 本人换手机号——小程序与电脑两端一致，不要验证器`

### Task 4: 管理后台——人员页（添加人员、通过申请、人员资料、改职责和塘）

**Where:** 管理后台 worktree，从开工起与后端并行；接口按上面“接口”一节，用例里用假 `FarmClient`。

**Files:**
- Create: `admin-web/src/peopleBoard/ScopePicker.tsx`（三个单选：全公司 / 整个基地 / 指定的塘；基地多选；塘按基地分组勾选；场长时只列本基地且没有“全公司”；职责为场长 / 仓管员时没有“指定的塘”）、`AddPersonDrawer.tsx`（姓名、手机号、职责、范围 → 提交前调 F4：ACTIVE_HERE 显示“这个手机号已在本公司：姓名，职责”+[改职责和塘]；STOPPED 显示“这个手机号是已停用的 姓名”+[恢复姓名]/[是另一个人]（后者二次确认写明“原来的人保留全部记录，但不能再用这个手机号登录”；`can_be_new_person=false` 时不出现）→ F5；成功换成完成卡片“✓ 已添加 示例成员甲”+[继续添加]，名单高亮新行）、`PersonDrawer.tsx`（姓名、手机号、微信状态、职责、范围、能做 / 不能做摘要；主按钮 [改职责和塘]；更多：停用 / 恢复（恢复无号时弹出填新手机号）、解除微信绑定（确认“对方手机上的小程序会立即退出，之后要重新验证手机号才能登录”）；个人调整区块只 `can_adjust` 时显示，沿用 `PermissionAdjustDrawer`）、`peopleBoard/people.api.ts`（F1–F13 封装与类型）
- Modify: `peopleBoard/PeopleWorkspace.tsx`（按 §7.3：顶部 [添加人员]（主）；待批准块（姓名、手机号、“申请加入东平基地”、说明、[通过][不通过]），没有时不显示；筛选：搜索姓名或手机号、职责、基地、状态；表格列：姓名、手机号、职责（“养殖员 · 另加 1 项”）、范围、微信（已绑定 / 未登录过）、状态（在用绿 / 已停用灰）；点行开人员资料；按 F1 决定能看到的操作；加载骨架、失败 [重试]、空状态“还没有人员。点‘添加人员’把第一个人加进来。”）、`peopleBoard/api.ts`（改职责和塘改走 F6，通过申请带 `scope`）、`roles/RolePicker.tsx`（新增 `allowed?: RoleCode[]` 与 `allowSuperAdmin?: boolean`：场长看不到“场长”卡；添加人员时超管多一张可选的“公司超级管理员”卡，选它时范围收起，提交走 A3 `POST /organizations/{org}/super-admins`）
- Test: `admin-web/src/peopleBoard/People.test.tsx`

- [ ] **Step 1: 失败用例**（主流程）：超管点 [添加人员] 填 4 项 → 调 F4 再调 F5（带 `client_command_id`、`scope`）→ 完成卡片并高亮；F4 返回 ACTIVE_HERE → 显示“已在本公司”与 [改职责和塘]；STOPPED → 两个选择，点“是另一个人”先确认再提交 `if_stopped=NEW_PERSON`；F1 为场长 → 职责卡片没有“场长”、范围只有本基地、没有“全公司”；待批准通过 → 同一职责 / 范围选择、按钮“通过并加入”、提交 F13 带 `scope`；人员资料“解除微信绑定”确认后调 F8；服务端 403 `MEMBER_OUTSIDE_STATION` 时原样显示中文原因。
- [ ] **Step 2–4**：失败 → 实现 → 通过；`npm run typecheck`；`npm test` 无新增失败；版面审计 1280 / 1440 / 390 三宽度（人员页、添加人员抽屉、人员资料抽屉）0 项问题。
- [ ] **Step 5: Commit** `feat(admin-web): 人员页——添加人员、选基地的申请、人员资料、按本基地管人`

### Task 5: 管理后台——公司设置页 + 菜单 + 我的账号换号

**Where:** 管理后台 worktree（Task 4 之后）。

**Files:**
- Create: `admin-web/src/company/CompanySettingsPage.tsx`（公司名称只读；“允许在小程序里搜索到本公司并申请加入”开关 → `PATCH directory-settings`（带 `expected_version`，冲突时提示“刚被 xxx 改过”并显示最新值）；超级管理员名单（A3 GET）+ [添加]（抽屉：姓名、手机号 → A3 POST，`Idempotency-Key`））
- Modify: `AdminSidebar.tsx`（`AdminPage` 加 `company-settings`；“人员与公司”组加“公司设置”；按 F1：`kind=NONE` 的公司成员不显示“人员”，非超管不显示“公司设置”，平台超管照旧都显示；“人员”旁显示 `pending_count` 角标）、`App.tsx`（路由）、`companyContext.ts:88`（`companyPages` 加 `company-settings`）、`PhoneChange.tsx`（标题“更换手机号”；请求带 `phone`；去掉验证器栏的默认文案，只在服务端仍返回 `MFA_CODE_REQUIRED` 时出现）
- Test: `admin-web/src/company/CompanySettingsPage.test.tsx`、`PhoneChange.test.tsx` 补一条

- [ ] **Step 1: 失败用例**：超管打开公司设置，关开关 → PATCH 带版本；添加超管 → A3 POST；场长菜单里没有“公司设置”、有“人员”；养殖员菜单里两者都没有；换手机号提交带 `phone` 且不出现验证器栏。
- [ ] **Step 2–4**；`npm run typecheck`、`npm test`、版面审计（公司设置页三宽度）。
- [ ] **Step 5: Commit** `feat(admin-web): 公司设置页与人员菜单按职责显示；更换手机号不再要验证器`

### Task 6: 小程序——人员管理（名单、分步添加 / 通过、人员资料）

**Where:** 小程序 worktree，从开工起与后端并行；页面用例用假 `f.api`。

**Files:**
- Create（新分包 `people`，`app.json` 登记）：`miniprogram/people/list/index.{js,wxml,wxss,json}`（顶部待批准卡片（姓名、“申请加入东平基地”、说明、[通过][不通过]）；名单（姓名、职责、范围、状态）；搜索；右下 [添加人员]；空状态与重试）、`miniprogram/people/add/index.*`（分步：① 姓名手机号（下一步时调 F4，结果处理同后台）→ ② 职责（卡片，按 F1 `assignable_roles`，不含公司超级管理员）→ ③ 范围（全公司 / 整个基地 / 指定的塘，规则同后台）→ 提交 F5；带 `request=<id>` 时为“通过申请”：①只读显示姓名手机号与申请的基地，③默认选申请的基地，按钮“通过并加入”，提交 F13；带 `member=<id>` 时为“改职责和塘”，从②开始，提交 F6）、`miniprogram/people/person/index.*`（资料：姓名、手机号、微信、职责、范围、状态；[改职责和塘]、停用 / 恢复（恢复无号时先填新号）、解除微信绑定（`wx.showModal` 写明后果））、`miniprogram/services/people.js`（F1–F13 封装、`client_command_id` 生成与回执重放沿用 `f.uuid` / `sync/receipts` 做法、ScopeInput 组装）
- Modify: `pages/user/index.{js,wxml}`（“人员管理”入口：F1 `kind≠NONE` 才显示，带 `pending_count` 角标）、`pages/company/index.js:6`（按钮跳新名单）、`pages/company/people/index.js`（改为跳转到 `/people/list/index`，旧逻辑删除）
- Test: `tests/people-flow.test.cjs`（新）；`tests/people-draft.test.cjs` 中针对旧单页的用例删除或改写为主流程

- [ ] **Step 1: 失败用例**：名单页有待批准卡片与 [添加人员]；添加三步走完调 F4 → F5，`scope` 为 `{mode:"UNITS",unit_ids:[…]}`；F4 返回 ACTIVE_HERE 时停在第①步并显示“这个手机号已在本公司：示例成员甲，养殖员”；场长身份第②步没有“场长”、第③步没有“全公司”；通过申请从待批准卡片进入、第③步默认选中申请的基地、提交 F13；人员资料“解除微信绑定”确认后调 F8；“我的”里普通养殖员看不到“人员管理”。
- [ ] **Step 2–4**：失败 → 实现 → 通过；`npm test`（相关文件）与 `npm run check` 通过。
- [ ] **Step 5: Commit**（小程序仓库）`feat(miniapp): 人员管理——分步添加人员、通过申请、人员资料`

### Task 7: 小程序——申请时选基地 + 我的账号换手机号

**Where:** 小程序 worktree（Task 6 之后）。

**Files:**
- Modify: `pages/login/index.{js,wxml}`（选公司后调 F9：0 个基地 → 不选；1 个 → 自动选中并显示；多个 → 单选；提交 F10 带 `station_id`；已提交显示“已提交，等待东平基地场长批准”+[撤回申请]；不通过显示 `decision_note` + [重新申请]）、`pages/user/index.{js,wxml}`（“我的账号”：姓名、手机号 + [更换]）、`pages/bindPhone/index.{js,wxml}`（`mode=change`：只填新手机号与验证码，调 `POST /me/phone/codes` → F14；成功提示“已更换为 138****0000”并返回；409 原样显示）
- Test: 扩展 `tests/user-system.test.cjs`、`tests/bind-phone-page.test.cjs`

- [ ] **Step 1: 失败用例**：选了有两个基地的公司 → 必须选基地才能提交，请求带 `station_id`；单基地自动带上；提交后文案含基地名；“我的”点 [更换] 进入换号模式，提交调 F14 而不是 `/me/phone`。
- [ ] **Step 2–4**；`npm test`（相关）、`npm run check`。
- [ ] **Step 5: Commit**（小程序仓库）`feat(miniapp): 申请加入时选基地；我的账号更换手机号`

### Task 8: 合并、本机验收与文档

- [ ] `claude/p4-backend`（含 Task 3 分支）、`claude/p4-web` 合入 `claude/user-system-simplify`；小程序 `claude/mini-user-system-p4` 合入小程序集成分支。全量 `tests/farm`、`tests/admin` 跑一次，与合并前同库对比无新增失败。
- [ ] 55815 重置库，本地起后端、admin-web、小程序开发者工具（或接口模拟）：按上面 §5.6 矩阵逐格实测（后台与小程序各走一遍添加 / 通过 / 改职责和塘 / 停用 / 解除微信）；场长越界请求用 curl 直接打旧接口确认被拒；“是另一个人”与“恢复”各一次；小程序换号后电脑用新号登录。截图存 `.local/user-system-p4/`。
- [ ] 写 `docs/plans/USER_SYSTEM_PHASE4_ACCEPTANCE_20261124.md`；`docs/DEPLOYMENT.md` 加 §10.10（019 迁移与回退顺序、nginx 新路由 `members/phone-check|assignment|wechat-unbind`、`me/member-authority`、`me/phone/change`、`companies/*/join-stations`）；设计稿状态行更新。
- [ ] Commit `docs(user-system): 第四期本地验收与部署步骤`

## 并行安排

```
后端   T1 ──┬── T2 ──┐
            └── T3 ──┤
管理后台 T4 ── T5 ────┼── T8
小程序  T6 ── T7 ────┘
```
T4 / T6 从第一天按“接口”开发（假数据），不等后端；T2 / T3 在 T1 合入 `claude/p4-backend` 后开始。

## 自查

- 设计稿第四期范围：添加人员（T1/T2/T4/T6）、申请选基地（T1/T2/T6 通过、T7 提交）、场长范围校验（T2 闸门 + 矩阵）、小程序人员管理（T6）、解除微信绑定（T1/T2/T4/T6）、换手机号（T1/T3/T5/T7）、公司设置页（T5）。
- 不在本期：登录记录、新电脑提醒、退出其他电脑、旧页面下线、菜单最终形态（第五期）；扫码（第二期）；小程序设登录密码（电脑端已有）。

## 用户已决定（2026-11-24）
1. 添加人员时手机号属于已停用的人、选“恢复”：用这次刚填的职责和塘。
2. 小程序“添加人员”不能添加公司超级管理员；超级管理员只在电脑后台“公司设置”里添加。
3. 首次登录姓名用微信昵称：认领管理员预建的人时，也用本人一键填入的微信昵称替换管理员填的姓名（第二期已按此实现，不要改回）。
4. 有人申请加入某基地：不发微信 / 短信，只在电脑菜单和小程序“我的”里显示“待批准 N”。
5. （2026-11-24，整期审查后）解除微信绑定：这个人还在别的公司在用时不让解绑，提示“这个人还在其他公司，请联系平台处理”；只有平台超管能解绑这种人。只在本公司的人照旧可以解绑。
6. （2026-11-24，整期审查后）添加人员时手机号属于“从没在本公司待过、在其他公司都已停用”的人：只有公司超管能选“是另一个人”拿回号码，场长提示“请联系公司超级管理员添加”。系统里只有“停用”（SUSPENDED），没有单独的“暂停”；用户再次确认：在所有公司都已停用的人不再占用手机号（按设计稿 §12-15）。
