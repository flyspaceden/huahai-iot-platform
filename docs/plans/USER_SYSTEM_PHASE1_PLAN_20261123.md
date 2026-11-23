# 用户系统简化 第一期：平台开通公司 + 公司超级管理员 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 平台在后台填“公司名称、超级管理员姓名、手机号”一次提交即开通公司；这个人用同一手机号在小程序（微信 + 短信验证）和电脑后台（短信验证码 / 手机号 + 密码）登录都是同一个人、本公司全部权限，全程无身份验证器。

**Architecture:** 人以 `farm.business_users`（手机号）为准；为公司超级管理员自动生成一个“影子”后台账号（`iam.admin_users`，登录名 `sms_<手机号摘要>`，角色 VIEWER），用 `linked_admin_user_id` 关联，并登记为 iam 侧公司最高负责人（`iam.company_permission_owners`）——现有 `farm.business_user_is_company_permission_owner` 对已关联的人本来就走 iam 这一支，所以小程序和后台两端自动一致。身份验证器改为读一个数据库开关 `iam.mfa_required()`（默认不要求），Python 侧对应一个 `require_mfa` 参数。小程序首登验证手机号时由 `farm.claim_person_by_phone` 认领预建记录。

**Tech Stack:** Python 3.11 / FastAPI / psycopg3 / PostgreSQL 16（行级安全 FORCE）；admin-web React 19 + Vite 7 + vitest；微信小程序（node --test）。

**Spec:** `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`（§5.6、§5.7、§5.8、§6、§7.3、§8 第一期）

## Global Constraints

- 只在本工作区和本机测试库（`scripts/dev/live_test_db.sh up`，端口 55801）开发验证；不连任何服务器，不部署。
- 界面中文；用词按设计稿 §7.5（公司超级管理员 / 开通公司 / 添加人员 / 停用 …），界面不出现“后台账号、最高负责人、IAM、编号、验证器”。
- 新迁移放 `sql/baseline/next/`，编号接 009：`010_iam_mfa_policy.sql`、`011_company_opening.sql`、`012_farm_phone_claim.sql`，各带 `rollback/<同名>_down.sql`；只新增或放宽，不删列。
- 新 SQL 函数：`SECURITY DEFINER`、`SET search_path TO 'pg_catalog'`、全限定名、`REVOKE ALL … FROM PUBLIC` 后只授给实际调用的运行角色；属主沿用同 schema 现有函数的属主（`admin_rpc.*` → `huahai_admin_rpc_owner`，`farm.*` → `huahai_owner`）。
- 不授予任何角色 BYPASSRLS；需要跨人写 `farm.*` 表时在 definer 函数内用 `set_config('farm.actor_id', …, true)` 切换。
- 写操作带幂等操作编号（后台 `Idempotency-Key`，小程序 `idempotencyKey`）；结果不确定时用同一编号核对，不重复开通。
- 手机号统一归一化为 `+861XXXXXXXXXX`；手机号摘要只能由 Python 用 `huahai_iot_admin.phone_auth` 现有 `phone_hash` 算法计算（密钥不进数据库）。
- 现有账号 admin、yongxing、曾尉峰（微信侧公司最高负责人，未关联后台账号）的登录与权限不变；旧版小程序（0.3.13 / 0.4.2-rc）在新后端上继续可用。
- 每个任务结束：本任务测试通过 + `ruff check src tests`（后端）/ `npm run typecheck`（admin-web）通过，单独提交，提交信息 `type(scope): 中文描述`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **同一手机号已经是别家公司的人**：开通 / 加超级管理员时复用这个人；如果他在别家公司是“微信侧最高负责人”（未关联），关联影子账号后那家公司的负责人身份不能丢——在那家公司补写 iam 侧负责人行。→ Task 3 `test_open_company_reuses_wechat_owner_of_other_company`。
2. **网络中断后重复点“开通”**：同一操作编号只开通一次，第二次返回第一次的结果。→ Task 3 `test_open_company_is_idempotent`。
3. **微信用户已有历史又验证了被预建的手机号**：不能出现两条同一手机号的人，也不能丢历史；两边都有历史时明确拒绝。→ Task 5 四个情况的用例。
4. **最后一位公司超级管理员被停用或改职责**：拒绝；任何人不能改自己。→ Task 3 `test_last_super_admin_cannot_be_suspended`、`test_super_admin_cannot_change_self`。
5. **开关打开（要求验证器）时旧行为完全不变**：放宽只在 `iam.mfa_required()` 为假时生效。→ Task 1 `test_policy_on_keeps_old_behaviour`。

---

### Task 1: 身份验证器开关（数据库 + Python）

**Files:**
- Create: `sql/baseline/next/010_iam_mfa_policy.sql`, `sql/baseline/next/rollback/010_iam_mfa_policy_down.sql`
- Modify: `src/huahai_iot_admin/function_permissions.py`（约 1007、1063、1121-1126、1349、1373-1378、1394-1400）
- Modify: `src/huahai_iot_admin/production.py:65-90`（`build_farm_runtime` 构造 `FunctionPermissionService` 处）
- Test: `tests/admin/test_mfa_policy_postgres.py`（新）, `tests/admin/test_function_permissions_mfa_policy.py`（新）

**Interfaces:**
- Produces: SQL `iam.mfa_required() RETURNS boolean`（STABLE，读 `iam.security_policy` 唯一一行的 `require_mfa`；表无行时返回 true）；表 `iam.security_policy(singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton), require_mfa boolean NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())`，迁移插入 `require_mfa=false`。
- Produces: Python `FunctionPermissionService(repository, store=None, clock=None, *, require_mfa: bool = True)`；内部 `self._mfa_ok(user) -> bool` = `not self.require_mfa or user.mfa_enabled`，替换文件里全部 5 处 `mfa_enabled` 判断。

- [ ] **Step 1: 写失败的数据库用例** `tests/admin/test_mfa_policy_postgres.py`（用 `.local/farm-dev/owner-dsn`，无文件则 `pytest.skip`；每个用例在事务内造数、最后 ROLLBACK）。造一个未登记验证器的 VIEWER 用户 + `iam.user_organization_scopes`(本地固定公司) + `iam.company_permission_owners`(ACTIVE)，断言：
  - `test_policy_off_owner_active_without_mfa`：`iam.company_permission_owner_active(user, org)` 为 true；`iam.company_full_access_active(user, org)` 为 true。
  - `test_policy_off_allows_viewer_owner_target`：同一用户能被 `admin_rpc.set_company_permission_owner` 任命（不再报 `MFA_ENROLLMENT_REQUIRED`）——按该函数现有调用方式以平台超管 capability 调用；若调用夹具成本过高，改为直接断言函数体内目标检查已被 `iam.mfa_required()` 包裹（`pg_get_functiondef` 含 `iam.mfa_required()`）。
  - `test_policy_off_allows_org_admin_role_insert`：给未登记用户插入 ORG_ADMIN 角色不再被触发器 `iam.enforce_high_role_mfa` 拒绝。
  - `test_policy_on_keeps_old_behaviour`：`UPDATE iam.security_policy SET require_mfa=true` 后，上面三条恢复为原结果（false / 报错 / 报错）。
- [ ] **Step 2: 运行确认失败**：`scripts/dev/live_test_db.sh up`（已起则跳过）后 `PYTHONPATH=src pytest tests/admin/test_mfa_policy_postgres.py -q` → FAIL（函数 `iam.mfa_required` 不存在）。
- [ ] **Step 3: 写迁移 010。** 建表与函数（属主 `huahai_admin_rpc_owner`，授 EXECUTE 给调用这些函数的现有角色——照 `iam.company_permission_owner_active` 现有授权抄）。对以下对象 `CREATE OR REPLACE`，函数体从 `sql/baseline/live_schema_before_20261114.sql` 原样复制，**只把“用户已登记验证器”的条件改写为 `(NOT iam.mfa_required() OR <原条件>)`**，会话等级（`mfa_assurance IN ('TOTP','RECOVERY_CODE')`）条件不动：
  - `iam.enforce_high_role_mfa`（S:28211，触发器函数）
  - `iam.company_permission_owner_active`（S:27951）
  - `iam.company_full_access_active`（S:27890，平台超管分支）
  - `iam.company_member_access_allowed`（S:27910，平台分支）
  - `iam.function_actor_can_manage`（S:28392）
  - `iam.function_action_eligible`（S:28366）
  - `admin_rpc.set_company_permission_owner`（S:16428，目标人检查）
  - `admin_rpc.phone_identity`（S:9978-10051，其中待登记验证器的分支）
  回退脚本：恢复上述对象的原函数体（原样复制），`DROP FUNCTION iam.mfa_required(); DROP TABLE iam.security_policy;`。
- [ ] **Step 4: 运行确认通过**：在测试库执行 `docker exec -i huahai-live-test-pg16 psql -U postgres -d huahai_farm_local_20261015 -v ON_ERROR_STOP=1 < sql/baseline/next/010_iam_mfa_policy.sql`，再跑 Step 2 命令 → PASS。再执行回退脚本 + 重新执行 010，确认可来回。
- [ ] **Step 5: 写失败的 Python 用例** `tests/admin/test_function_permissions_mfa_policy.py`（用文件里现有内存 store，照 `tests/admin` 里已有 `FunctionPermissionService` 用例造数）：
  - `test_owner_without_mfa_gets_full_catalog_when_policy_off`：`require_mfa=False` 时未登记验证器的公司最高负责人在 `effective(...)` 里拿到全部非 `platform_only` 权限，含 `iam:permissions:manage`。
  - `test_owner_without_mfa_can_manage_and_be_appointed_when_policy_off`：`_manager` 不再抛 `ROLE_FORBIDDEN`；`set_company_permission_owner(state="ACTIVE")` 不再抛 `MFA_ENROLLMENT_REQUIRED`。
  - `test_default_still_requires_mfa`：不传 `require_mfa` 时上面两条保持原报错。
- [ ] **Step 6: 实现** `require_mfa` 参数与 `_mfa_ok`，替换 5 处；`production.py` 构造时传 `require_mfa=settings.require_login_mfa`（生产为 False）。
- [ ] **Step 7: 运行** `PYTHONPATH=src pytest tests/admin/test_function_permissions_mfa_policy.py tests/admin -q -k "function_permission or mfa"` → PASS；`ruff check src tests` → 无错误。
- [ ] **Step 8: 全量对比**：`PYTHONPATH=src pytest tests -q -p no:cacheprovider` 与改动前（`git stash` 前先跑一次存结果）对比，无新增失败；因开关默认关闭而失败的旧 MFA 用例，在用例开头把 `iam.security_policy.require_mfa` 设为 true（或构造时 `require_mfa=True`）恢复原意，不删用例。
- [ ] **Step 9: Commit** `feat(iam): 身份验证器改为开关（默认不要求），开关打开时行为不变（迁移 010）`

### Task 2: 短信登录不再要求验证器、允许多公司

**Files:**
- Modify: `src/huahai_iot_admin/phone_api.py:120-150`（`login_result`）
- Modify: `src/huahai_iot_admin/phone_iam.py:125-140`（`status` 的多公司拒绝与 `mfa_enrollment_required`）
- Test: `tests/admin/test_phone_login_policy.py`（新，用 `phone_iam.py` 现有内存实现）

**Interfaces:**
- Consumes: `AdminSettings.require_login_mfa`（`api.py:85`）。
- Produces: 短信登录在 `require_login_mfa=False` 时直接签发会话且 `mfa_assurance=True`（库里记为 `TOTP`，与密码登录一致）；`status()` 不再因多个公司范围抛 `PHONE_PLATFORM_REVIEW_REQUIRED`；`mfa_enrollment_required` 在开关关闭时恒为 False。

- [ ] **Step 1: 写失败用例**：
  - `test_sms_login_issues_full_assurance_when_mfa_off`：VIEWER 用户短信验证后响应 `status=="AUTHENTICATED"`，签发会话的 `mfa_assurance is True`。
  - `test_sms_login_org_admin_without_mfa_when_off`：ORG_ADMIN 未登记验证器也直接 AUTHENTICATED（不返回 `MFA_REQUIRED` / `AUTH_MFA_NOT_ENROLLED`）。
  - `test_sms_login_multi_company_allowed`：有两个公司范围的非平台用户 `status()` 返回 READY。
  - `test_sms_login_unchanged_when_mfa_on`：`require_login_mfa=True` 时上述三条保持原结果。
- [ ] **Step 2: 运行确认失败**：`PYTHONPATH=src pytest tests/admin/test_phone_login_policy.py -q` → FAIL。
- [ ] **Step 3: 实现**：`login_result` 在 `not settings.require_login_mfa` 时跳过 TOTP 挑战、`mfa_assurance=True`；`phone_iam` 多公司拒绝只在开关打开时生效；`PhoneIamService` 需要拿到开关的话，构造参数加 `require_mfa: bool = True`，由 `install_phone_routes` 按 settings 传入。
- [ ] **Step 4: 运行确认通过** + `PYTHONPATH=src pytest tests/admin -q -k phone` 无新增失败。
- [ ] **Step 5: Commit** `feat(auth): 短信登录不再要求验证器，支持多公司（开关关闭时）`

### Task 3: 一步开通公司与公司超级管理员（数据库）

**Files:**
- Create: `sql/baseline/next/011_company_opening.sql`, `sql/baseline/next/rollback/011_company_opening_down.sql`
- Test: `tests/admin/test_company_opening_postgres.py`（新）

**Interfaces:**
- Consumes: Task 1 `iam.mfa_required()`。
- Produces（均 `admin_rpc` schema，属主 `huahai_admin_rpc_owner`，EXECUTE 授给后台 API 运行角色——照 `admin_rpc.create_organization` 的授权抄）：
  - `admin_rpc.open_company(p_name text, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text, p_command_id uuid) RETURNS jsonb` → `{"organization_id","name","status":"ACTIVE","version","super_admin":{"user_id","display_name","phone_masked","reused":bool}}`
  - `admin_rpc.add_company_super_admin(p_organization_id uuid, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text, p_command_id uuid) RETURNS jsonb` → `{"user_id","display_name","phone_masked","reused":bool}`
  - `admin_rpc.list_company_super_admins(p_organization_id uuid) RETURNS jsonb` → `{"items":[{"user_id","display_name","phone_masked","wechat_bound":bool,"status"}]}`（`user_id` 为 `farm.business_users.user_id`）
  - 内部 `admin_rpc.provision_company_super_admin(org uuid, display_name text, phone text, phone_hash text, password_hash text, actor uuid) RETURNS jsonb`（不授权给运行角色）
  - 触发器 `farm.guard_super_admin_membership`（BEFORE UPDATE ON `farm.company_memberships`）

规则（写进函数）：
- 调用者：`open_company` 只允许平台超级管理员；`add_company_super_admin`、`list_company_super_admins` 允许平台超级管理员或该公司在任的公司超级管理员（`iam.company_permission_owner_active(actor, org)`）。调用者判定沿用 `admin_rpc.create_organization`（S:3733）的 `iam.require_capability` 前导写法；幂等沿用其 `iam.idempotency_requests` 写法（同一 `p_command_id` 重放返回第一次结果，参数不同报 `IDEMPOTENCY_KEY_REUSED`）。
- `open_company`：插入 `iot.organizations`（status 直接 `ACTIVE`，其余列同 `create_organization`）→ 插入 `farm.company_directory_settings`（`public_join_enabled=true`，其余列默认）→ 调 provision → `admin_rpc.write_success_audit`（动作名 `organization.open`）。
- provision（一个事务内）：
  1. 按 `p_phone` 找 `farm.business_users`：存在且 `status='DISABLED'` → 报 `PHONE_BELONGS_TO_DISABLED`（第四期再做恢复 / 另一个人）；存在且 ACTIVE → 复用（`reused=true`）；不存在 → 新建（`display_name`、`phone`，`phone_verified_at` 为空）。
  2. 影子后台账号：这个人已有 `linked_admin_user_id` → 复用；否则按 `p_phone_hash` 找 `iam.phone_identities` → 复用其 user；都没有 → 新建 `iam.admin_users`（`login_name='sms_'||p_phone_hash`、`display_name`、`password_hash=p_password_hash`、`status='ACTIVE'`）+ `iam.user_roles`（VIEWER，`granted_by=actor`）+ `iam.phone_identities`（`password_disabled=false`）。写 `farm.business_users.linked_admin_user_id`。
  3. 关联前若这个人在别的公司有 ACTIVE 的 `farm.company_permission_owners` 行（微信侧负责人），为每个这样的公司补 `iam.user_organization_scopes` + `iam.company_permission_owners`(ACTIVE)，保证那些公司的负责人身份不丢。
  4. 本公司：`iam.user_organization_scopes`（不存在才插）、`iam.company_permission_owners`(ACTIVE，`appointed_by=actor`，已 REVOKED 则改回 ACTIVE)，追加 `iam.company_permission_owner_events`；`farm.company_memberships`（`role_code='COMPANY_ADMIN'`、`scope_mode='ALL_COMPANY'`、`status='ACTIVE'`；已有则更新为这三个值）。
- 触发器：被更新的成员属于已关联的人、且其在本公司是 iam 侧在任负责人时——
  - `NEW.user_id` 的人就是当前操作者（`farm.actor()`）→ 报 `CANNOT_CHANGE_SELF`；
  - 改为非 `COMPANY_ADMIN` 或 `status<>'ACTIVE'`：若本公司在任负责人只剩他一位 → 报 `LAST_SUPER_ADMIN`；否则把 iam 负责人行置 `REVOKED` 并追加事件（不再是公司超级管理员，成员按新职责 / 状态继续）。

- [ ] **Step 1: 写失败用例**（owner DSN 造平台超管会话 capability 的方式，照 Task 1 和 `tests/admin/test_phone_postgres.py:49` 的造数；每用例随机手机号）：
  - `test_open_company_creates_active_company_and_super_admin`：返回 ACTIVE；`farm.business_user_is_company_permission_owner(user, org)` 为 true；`farm.company_memberships` 有一行 COMPANY_ADMIN/ALL_COMPANY/ACTIVE；`iam.admin_users.login_name='sms_'||hash`；`iam.phone_identities.password_disabled=false`。
  - `test_open_company_is_idempotent`：同一 command 调两次，公司只一家、返回相同 `organization_id`。
  - `test_open_company_reuses_person_of_other_company`：手机号已是别家公司普通成员 → `reused=true`，人员表该手机号只有一行。
  - `test_open_company_reuses_wechat_owner_of_other_company`：手机号是公司 A 的微信侧负责人（未关联）→ 开通公司 B 后，A、B 两家 `farm.business_user_is_company_permission_owner` 都为 true。
  - `test_open_company_rejects_disabled_phone`：→ `PHONE_BELONGS_TO_DISABLED`。
  - `test_add_super_admin_by_owner_and_platform`：平台和本公司超级管理员都能加；别家公司的超级管理员加 → 拒绝。
  - `test_last_super_admin_cannot_be_suspended`：唯一超级管理员 `UPDATE … SET status='SUSPENDED'` → `LAST_SUPER_ADMIN`。
  - `test_demote_super_admin_when_two`：两位时把其中一位改为 `MANAGER` → 成功，他不再是负责人，成员行保留。
  - `test_super_admin_cannot_change_self`：以本人为 `farm.actor_id` 改自己 → `CANNOT_CHANGE_SELF`。
- [ ] **Step 2: 运行确认失败**：执行 010 后 `PYTHONPATH=src pytest tests/admin/test_company_opening_postgres.py -q` → FAIL。
- [ ] **Step 3: 写迁移 011 与回退脚本**（回退：删触发器、删 4 个函数；不删已开通的数据）。
- [ ] **Step 4: 执行迁移 → 用例 PASS；回退 → 重做 → PASS。**
- [ ] **Step 5: Commit** `feat(company): 一步开通公司与公司超级管理员（迁移 011）`

### Task 4: 后台接口——开通公司、超级管理员、手机号密码登录

**Files:**
- Create: `src/huahai_iot_admin/company_opening.py`
- Modify: `src/huahai_iot_admin/api.py`（安装路由处；`login` 约 994-1114 的登录名处理）
- Modify: `src/huahai_iot_admin/postgres_repository.py`（新增 3 个 RPC 调用方法，照 `create_organization` 约 1205 的写法）
- Modify: `src/huahai_iot_admin/permission_routes.py`（新路由的权限登记）
- Modify: 代理路由白名单（如有：搜 `/organizations/` 在 `deploy/` 下的 nginx map，照现有写法加新路径）
- Test: `tests/admin/test_company_opening_api.py`（新，内存/假仓库）、扩展 `tests/admin/test_company_opening_postgres.py`（一条端到端）

**Interfaces:**
- Consumes: Task 3 的三个 RPC；`phone_auth.normalize_phone`、`phone_hash`（密钥来自已加载的短信配置；未配置时开通接口返回 503 `SMS_UNAVAILABLE`，文案“短信服务未配置，暂时不能开通”）。
- Produces（前缀 `/api/iot/admin/v1`，写接口要求 CSRF + `Idempotency-Key`）：
  - `POST /organizations/open` body `{name, super_admin_name, super_admin_phone}` → 200 `{data: <open_company 结果> + {"handoff_text": str}}`
  - `GET /organizations/{id}/super-admins` → `{data:{items:[…]}}`
  - `POST /organizations/{id}/super-admins` body `{name, phone}` → `{data:{…, "handoff_text": str}}`
  - `POST /auth/password/set` body `{new_password}`：仅限登录名以 `sms_` 开头的账号，不要旧密码；长度 8–1024、不含空白（设计稿 §12-8）；用 `hash_admin_password`；写库走新的 `admin_rpc.set_own_password_without_old(p_hash text)`（加到 011，只允许 `sms_` 账号本人）。
  - 登录 `POST /auth/login`：`login_name` 若匹配手机号（`1[3-9]\d{9}` 或 `+86` 形式），先算摘要换成 `sms_<hash>` 再查；`api.py:1014-1015` 对 `sms_` 账号的拒绝改为只拒绝“直接用 sms_ 登录名输入”的情况。
- `handoff_text` 模板（`{name}`、`{company}`、`{admin_url}` 由服务端填；`admin_url` 取 `WECHAT_OA_PUBLIC_ORIGIN` 同类的已配置对外地址，未配置用请求的 Origin）：
  ```
  {name}你好，{company}已在华海农业物联网开通，你是公司超级管理员。
  手机：微信搜索小程序“华海农业物联网”，用本手机号登录。
  电脑：打开 {admin_url} ，选“短信验证码登录”，输入本手机号。
  ```
- 新路由权限：`open` 只给 `PLATFORM_SUPER_ADMIN`（`require_roles`）；`super-admins` 读写交给 RPC 判定（平台或本公司超级管理员），路由层要求已登录。

- [ ] **Step 1: 写失败用例**（`test_company_opening_api.py`，照 `tests/admin` 里已有 TestClient + 假仓库用例的写法）：
  - `test_open_requires_platform_super_admin`（非平台 → 403）
  - `test_open_normalizes_phone_and_passes_hash`（`13800001111` 与 `+8613800001111` 得到同一 hash；仓库收到的 phone 为 `+86…`）
  - `test_open_returns_handoff_text`（含姓名、公司名、`华海农业物联网`）
  - `test_open_without_sms_config_returns_503`
  - `test_password_login_accepts_phone`（手机号登录名 → 查 `sms_<hash>` 账号，密码正确 → 登录成功）
  - `test_password_login_rejects_raw_sms_login_name`
  - `test_set_password_only_for_sms_accounts`（admin 账号调用 → 403；sms 账号 7 位密码 → 422；8 位 → 200）
- [ ] **Step 2: 运行确认失败**：`PYTHONPATH=src pytest tests/admin/test_company_opening_api.py -q` → FAIL。
- [ ] **Step 3: 实现** `install_company_opening_routes(app, *, repository, settings, phone_secret: bytes | None)` 于 `company_opening.py`，在 `api.py` 现有安装路由处调用；仓库 3 个方法 `open_company(...)`, `add_company_super_admin(...)`, `list_company_super_admins(org)`；开通时为影子账号生成随机密码（`secrets.token_urlsafe(32)`）并用 `hash_admin_password` 得到 `p_password_hash`。
- [ ] **Step 4: 运行通过**；再加端到端 `test_open_company_then_sms_and_password_login`（真库：开通 → 短信登录 READY 且是本公司负责人 → 设密码 → 手机号 + 密码登录成功），PASS。
- [ ] **Step 5: Commit** `feat(admin): 开通公司与公司超级管理员接口，手机号可作账号密码登录`

### Task 5: 小程序首登认领与换绑（数据库 + 农事后端）

**Files:**
- Create: `sql/baseline/next/012_farm_phone_claim.sql`, `sql/baseline/next/rollback/012_farm_phone_claim_down.sql`
- Modify: `src/huahai_iot_farm/phone_binding.py`（`request_code`、`bind`）
- Modify: `src/huahai_iot_farm/api.py`（`POST /me/phone` 路由：认领后签发新会话）
- Modify: `tests/farm/test_phone_binding_postgres.py`（加用例；原 `PHONE_IN_USE` 用例按新规则改期望）

**Interfaces:**
- Produces SQL（属主 `huahai_owner`，EXECUTE 给 `huahai_farm_runtime`）：
  - `farm.phone_claim_outcome(target text) RETURNS text`：以 `farm.actor()` 为当前人，返回
    - `'NEW'`：没有别人用这个号；
    - `'CLAIM'`：别人是 ACTIVE、没有微信身份（预建未认领），当前人是空白；
    - `'MERGE'`：别人是 ACTIVE、没有微信身份、没有历史，当前人有历史；
    - `'REBIND'`：别人是 ACTIVE、有微信身份，当前人是空白；
    - `'CONFLICT'`：其余（双方都有历史，或别人是 DISABLED）。
    “空白”= 没有 `farm.company_memberships`、没有 `farm.company_join_requests`、`phone_verified_at` 为空。“没有历史”= 除成员关系、成员范围、影子后台账号关联外，没有任何业务记录引用他——实现时用 `farm.company_memberships`/`company_join_requests`/养殖记录主表做判定，判定清单写进函数注释。
  - `farm.claim_person_by_phone(target text) RETURNS uuid`：按上面结果执行，返回之后的 user_id：
    - NEW → 返回当前人（不改数据，由 `bind` 继续原来的更新）；
    - CLAIM / REBIND → 当前人的 `farm.wechat_identities` 改挂到对方（REBIND 时先删对方原有的微信身份，并把对方全部 `farm.app_sessions` 置 `revoked_at`）；对方 `phone_verified_at=now()`；当前人（空白）`status='DISABLED'`、`phone` 置空；返回对方；
    - MERGE → 对方的 `company_memberships.user_id` 改到当前人，对方 `linked_admin_user_id` 移到当前人（先置空对方再写当前人），当前人 `phone=target, phone_verified_at=now()`，对方 `status='DISABLED'`、`phone` 置空；返回当前人；
    - CONFLICT → 报 `PHONE_BELONGS_TO_OTHER`。
    跨人写在函数内用 `set_config('farm.actor_id', <要写的人>, true)` 切换，结束前切回当前人。
  - 改 `farm.phone_in_use_by_other(target)`：只在 `farm.phone_claim_outcome(target)='CONFLICT'` 时为 true（向后兼容旧调用方）。
- Produces Python：`bind(...)` 在验证码通过后调用 `farm.claim_person_by_phone`；返回值增加 `"claimed_user_id"`（与当前人不同时）；`POST /me/phone` 在事务提交后若 `claimed_user_id` 存在：以旧 user 作废其 `app_sessions`、`repository.session(claimed_user_id)` 签发新会话，响应 `data.session = {access_token, refresh_token?, expires_at, ...}`（字段与 `POST /auth/wechat` 返回一致）。

- [ ] **Step 1: 写失败用例**（复用现有 `phone_app`、`new_wechat_user`、`client_for`；预建人用 owner 连接直接插 `farm.business_users(display_name, phone, linked_admin_user_id NULL)` + 成员行）：
  - `test_claim_prebuilt_person`：预建人（某公司 COMPANY_ADMIN 成员）+ 新微信用户验证同号 → 响应含 `session`；用新 token 调 `/me/companies` 看到这家公司；旧 token 401；人员表该号只一行 ACTIVE。
  - `test_rebind_moves_wechat_and_logs_out_old`：已认领的人换一个新微信验证同号 → 新微信得到他的会话；他原来那个微信的旧 token 401。
  - `test_merge_member_with_history_into_prebuilt`：当前人已是公司 A 成员（未验证手机号），预建人是公司 B 成员且无历史 → 验证后当前人同时是 A、B 成员，`session` 不变（不返回新会话）。
  - `test_conflict_when_both_have_history` → 409 `PHONE_BELONGS_TO_OTHER`，文案“这个手机号已属于另一位用户，请联系管理员”。
  - `test_request_code_allowed_for_claimable_phone`：预建号发验证码不再返回 `PHONE_IN_USE`。
- [ ] **Step 2: 运行确认失败**：`PYTHONPATH=src pytest tests/farm/test_phone_binding_postgres.py -q` → 新用例 FAIL。
- [ ] **Step 3: 写迁移 012 + 回退**（回退恢复 004 版 `phone_in_use_by_other`，删两个新函数）。
- [ ] **Step 4: 改 `phone_binding.py` 与 `api.py`。**
- [ ] **Step 5: 运行确认通过**；`PYTHONPATH=src pytest tests/farm -q -k "phone or join or member"` 无新增失败。
- [ ] **Step 6: Commit** `feat(farm): 小程序首登按手机号认领预建人员、换绑与合并（迁移 012）`

### Task 6: 管理后台——开通公司、超级管理员、登录与设密码

**Files:**
- Create: `admin-web/src/organizations/OpenCompanyDrawer.tsx`, `admin-web/src/organizations/SuperAdminsDrawer.tsx`, `admin-web/src/organizations/HandoffCard.tsx`, `admin-web/src/account/SetPasswordDialog.tsx`
- Create: `admin-web/src/organizations/companyOpening.api.ts`
- Modify: `admin-web/src/organizations/OrganizationPage.tsx`（主按钮与行操作）, `admin-web/src/organizations/organizations.css`
- Modify: `admin-web/src/PhoneLogin.tsx`（去掉验证器绑定 / 输入分支与恢复码入口）, `admin-web/src/App.tsx:273-320`（`Login`：登录名标签、去掉 mfa/recovery 步骤的入口文案）、顶栏账号菜单处（加“设置登录密码”）
- Modify: `admin-web/src/api/demo*`（demo 模式假数据，保证 `npm test` 与 demo 构建可用）
- Test: `admin-web/src/organizations/OpenCompanyDrawer.test.tsx`, `SuperAdminsDrawer.test.tsx`, `admin-web/src/account/SetPasswordDialog.test.tsx`, 更新 `admin-web/src/PhoneLogin.test.tsx`

**Interfaces:**
- Consumes: Task 4 接口；`adminApi.mutate(path, 'POST', payload, { idempotencyKey })`、`request<T>()`（`api/http.ts`）；设计组件 `Drawer`、`TextField`、`Button`、`Pill`、`Table`、`useToast`、`EmptyState`（`src/design`）。
- Produces: `openCompany(input: {name: string; superAdminName: string; superAdminPhone: string}, key: string): Promise<OpenCompanyResult>`；`listSuperAdmins(orgId: string): Promise<SuperAdmin[]>`；`addSuperAdmin(orgId: string, input: {name: string; phone: string}, key: string): Promise<SuperAdminResult>`；`setOwnPassword(newPassword: string): Promise<void>`。

界面（设计稿 §7.1、§7.3、§7.6、§7.7）：
- 公司页主按钮改为 **[开通公司]**（仅平台超管）；原“新建公司”表单与“启用公司”引导从主流程移除（旧的启用 / 停用仍在“更多”里）。
- 开通抽屉三项：公司名称、超级管理员姓名、超级管理员手机号（11 位，失焦即校验）；按钮 [开通]，提交中 loading 并禁用；同一次打开内重试沿用同一操作编号；结果不确定显示“正在核对结果”并用同一编号重放。
- 成功后抽屉内容换为完成卡片（对勾 + “{公司} 已开通” + 超级管理员姓名与脱敏手机号 + “发给对方的说明”只读框 + [复制]（复制成功 toast “已复制”）+ [进入这家公司] + [继续开通下一家]）；名单里新行高亮 2 秒。
- 公司行操作：[超级管理员] 打开 `SuperAdminsDrawer`：名单（姓名、手机号脱敏、微信 已绑定 / 未登录过 Pill）+ [添加超级管理员]（两项表单，成功后同样显示完成卡片）。公司超级管理员登录时，在“公司设置”或公司页（只有本公司一行）同样可打开。
- 错误人话化：`PHONE_BELONGS_TO_DISABLED` → “这个手机号属于已停用的人员，暂时不能直接添加”；`SMS_UNAVAILABLE` → “短信服务未配置，暂时不能开通”；其他 → 服务端 message。
- 登录页：短信页签去掉“绑定身份验证器 / 六位代码 / 恢复码”所有分支；密码页签标签“账号或手机号”。
- 顶栏账号菜单加“设置登录密码”（仅 `sms_` 账号显示，`/me` 返回里按登录名前缀判断）：两次输入、至少 8 位，成功 toast“登录密码已设置，可以用手机号 + 密码登录”。
- 新组件全部用 `src/design` 令牌与组件；亮暗两种外观成立；动效 ≤200ms。

- [ ] **Step 1: 写失败用例**：
  - `OpenCompanyDrawer.test.tsx`：`submits three fields with one idempotency key and shows handoff card`；`retry after network error reuses the same key`；`invalid phone shows inline error and blocks submit`；`copy button writes handoff text`（mock `navigator.clipboard.writeText`）。
  - `SuperAdminsDrawer.test.tsx`：`lists super admins with wechat state`；`adds a super admin and shows handoff card`。
  - `SetPasswordDialog.test.tsx`：`rejects short or mismatched password`；`calls setOwnPassword`。
  - `PhoneLogin.test.tsx`：删除依赖验证器的期望，新增 `sms verify AUTHENTICATED calls onDone without mfa step`。
- [ ] **Step 2: 运行确认失败**：`cd admin-web && npx vitest run src/organizations src/account src/PhoneLogin.test.tsx` → FAIL。
- [ ] **Step 3: 实现组件与 API。**
- [ ] **Step 4: 运行通过**：同上命令 PASS；`npm run typecheck` 通过；`npm test` 全量与改动前对比无新增失败（基线既有失败保持原样）。
- [ ] **Step 5: 版面审计**：`node scripts/dev/layout_audit_matrix.mjs`（按 `scripts/dev/layout_audit_states.js` 加“开通公司抽屉 / 完成卡片 / 超级管理员抽屉”三个状态），1280/1366/1440/1920/390 五宽度 0 项问题。
- [ ] **Step 6: Commit** `feat(admin-web): 开通公司与超级管理员管理，登录去掉验证器，可设登录密码`

### Task 7: 小程序——认领后直接进入、平台开通公司

**Files:**（仓库 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp`，从 `claude/mini-pond-board` 新建分支 `claude/mini-user-system-p1`，用 `git worktree add` 到 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-user-system-20261123`）
- Modify: `miniprogram/pages/bindPhone/index.js`（保存成功后处理 `data.session`）
- Modify: `miniprogram/pages/login/index.js`（`reload()` 后：从绑定页回来且只有一家公司时自动进入）
- Modify: `miniprogram/pages/platform/companies/index.js` 与 `.wxml`（新增公司改为三项，调 `POST /organizations/open`，成功显示说明并可复制）
- Test: `tests/bind-phone-page.test.cjs`（扩展）, `tests/platform-companies-open.test.cjs`（新）

**Interfaces:**
- Consumes: Task 5 `POST /me/phone` 响应 `data.session`；Task 4 `POST /organizations/open`。
- Produces: `bindPhone.save()` 成功且有 `data.session` → `f.session.login(data.session)` 后 `wx.reLaunch('/pages/login/index?from=bind')`；`login.onLoad({from})` 记住来源，`reload()` 拿到公司列表恰好一家时调用现有“点公司”逻辑（`login/index.js:397-421`）进入。

- [ ] **Step 1: 写失败用例**：
  - `bind-phone-page.test.cjs`：`save with session replaces token and relaunches with from=bind`；`save without session keeps token`。
  - `tests/login-auto-enter.test.cjs`（新）：`from=bind with exactly one company enters it`；`from=bind with two companies stays on list`。
  - `tests/platform-companies-open.test.cjs`：`open company posts three fields with idempotency key`；`shows handoff text and copies it`（stub `wx.setClipboardData`）。
- [ ] **Step 2: 运行确认失败**：`cd miniprogram && node --test ../tests/bind-phone-page.test.cjs ../tests/login-auto-enter.test.cjs ../tests/platform-companies-open.test.cjs` → FAIL。
- [ ] **Step 3: 实现。** 文案：完成提示“{公司}已开通”；说明框与后台同一段 `handoff_text`（服务端返回，不在小程序拼）。
- [ ] **Step 4: 运行通过**；`npm test` 与 `npm run check` 无新增失败；官方编译（`miniprogram-ci` 或开发者工具 CLI，按 `docs/releases/0.3.13-rc.20261115.md` 记录的方式）通过。
- [ ] **Step 5: Commit**（小程序仓库）`feat(miniapp): 验证手机号后认领并直接进入公司；平台开通公司三项表单`

### Task 8: 本机联调验收与文档

**Files:**
- Modify: `docs/DEPLOYMENT.md`（新增 §10.7：迁移 010 → 011 → 012 → 切代码；回退 012 → 011 → 010；新路由 nginx 登记；短信配置是开通的前提）
- Modify: `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`（文首状态行：第一期本地完成情况）
- Create: `docs/plans/USER_SYSTEM_PHASE1_ACCEPTANCE_20261123.md`

- [ ] **Step 1: 起本机环境**：`scripts/dev/live_test_db.sh reset`（会顺序执行 next/001–012）；后端本地模式启动（照 `docs/FARM_RUNTIME_READINESS_20261027.md` 或现有本地启动说明，短信用 `LocalTestSender`）；`cd admin-web && npm run dev`。
- [ ] **Step 2: 按设计稿 §8 第一期验收 1–8 条逐条走**（浏览器实走后台；小程序用页面用例 + 接口调用模拟微信登录），每条记录：做了什么、看到什么、截图路径（`.local/user-system-p1/`）。第 8 条：admin 密码登录、yongxing 登录、曾尉峰（本地造同形数据）微信侧负责人身份与改动前一致；用 0.4.2-rc 的接口调用方式调一遍 `/auth/wechat`、`/me/phone`、`/me/companies`、`/bootstrap` 确认兼容。
- [ ] **Step 3: 全量回归**：后端 `PYTHONPATH=src pytest tests -q`、admin-web `npm test && npm run typecheck && npm run build`、小程序 `npm test && npm run check`，与改动前对比无新增失败。
- [ ] **Step 4: 写验收记录与部署文档，Commit** `docs(user-system): 第一期本地验收记录与部署步骤`

---

## 自查记录

- 设计稿第一期范围：开通（T3/T4/T6/T7）、加超级管理员含升级已有成员（T3 provision 复用已有成员行并改为 COMPANY_ADMIN）、改职责或停用超级管理员（T3 触发器）、认领与换绑含非空白规则（T5）、影子账号（T3）、短信与密码登录对公司超级管理员开放（T2/T4；其他职责的人没有影子账号，自然不能用新方式登录电脑，符合 §6.1 分期）、验证器放开（T1/T2）、后台公司页与开通抽屉（T6）、登录页去验证器（T6）、小程序认领后进入与平台三项表单（T7）。
- 未纳入（属后续期）：扫码登录、职责体系与职责设置页、场长管人、添加人员、登录记录与新电脑提醒、旧页面下线。
