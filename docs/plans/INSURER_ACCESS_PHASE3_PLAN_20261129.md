# 保险公司查看授权 第 3 期：保险大屏、扫码登录、平台预览 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 保险公司的人在电脑上打开大屏地址，用小程序扫码登录后直接进“保险大屏”，只看到被授权的塘和开放的那几类数据，进不了后台任何其他页面。平台超级管理员能在后台“保险公司”页一键预览某家保险公司的大屏。

**Architecture:** 保险大屏是 admin-web 里新的一页 `/screens/insurer`，数据全部来自第 2 期的 `/api/iot/farm/v1/insurer/…` 接口（电脑会话用 Cookie 调，和小程序是同一套接口、同一份白名单），本期只多加一个“按基地取塘轮廓”的接口。不复用现有塘口大屏的接口和组件：它们都绑着“已发布的基地大屏”和基地级配置。扫码登录给保险人员生成一种专用的电脑账号，登记在新表里，这种账号只能调保险接口。平台预览走同一批接口加参数 `as_insurer`。

**Tech Stack:** PostgreSQL（迁移 075）、Python（农事和后台两侧）、React + TypeScript + vitest（admin-web）、微信小程序原生。

**Spec:** `docs/plans/INSURER_ACCESS_DESIGN_20261128.md` §9.3、§12.2 五、§8（预览）。样稿 `docs/plans/mockups/insurer-access-20261128.html` 的“③ 大屏”视图。第 2 期计划 `INSURER_ACCESS_PHASE2_PLAN_20261129.md` 的“接口”一节是本期前端的数据来源。第 1 期终审第六节第 6 条是 Task 1、2 的依据。

## Global Constraints

- 第 2 期计划的 Global Constraints 全部适用（只在本机、两个仓库、拿不到一律 404、白名单、不要过度测试、提交格式）。
- 本期依赖第 2 期的 Task 1（查看层、`Ctx`、迁移 074）和 Task 9（小程序分包骨架）。迁移用 075，在 074 之后执行。
- **保险电脑账号只能做三件事**：读自己的登录信息、退出登录、调 `/api/iot/farm/v1/insurer/…`。其他任何后台或农事接口一律 403 `INSURER_SCREEN_ONLY`。这条在请求入口统一判，不依赖各页面自己隐藏菜单。
- 一个电脑账号一旦登记为保险电脑账号，即使这个人后来被停用、保险公司被停用，它也**不会**退回成普通的“无公司范围账号”（那种账号默认带后台只读权限）。它只会读不到任何东西。
- 平台预览只有平台超级管理员能用；预览时看到的单元和种类按“这家保险公司此刻的授权”算，不按操作人自己的权限算。
- 保险大屏不显示：基地总览地图、卫星遥感、基地总览数字、天气（设计稿 §9.3、§15 第 9、10 条）。不显示养殖记录和现场照片（设计稿 §9.3 没有列，这两类只在小程序看）。
- 保险人员不能给自己设电脑密码，只能扫码登录（`farm.set_my_computer_password` 不放开）。

## 查实的现状（2026-11-29，`claude/insurer-access` @0420ce5）

1. 谁能扫码由 `iam.qr_login_person_allowed`（`017_qr_login.sql:49-57`）定，要求有在用的养殖公司成员关系。`farm.qr_login_scan`（:202）、`farm.qr_login_confirm`（:230）、`admin_rpc.qr_login_poll`（:95）都调它。小程序收到的 403“请先在小程序里加入公司”就是它不通过（`src/huahai_iot_farm/qr_login.py:17`）。
2. 电脑端换会话：`src/huahai_iot_admin/qr_login.py:278-304` 的 `account_for` 先 `phone_service.ensure_member_account(phone)`（`phone_iam.py:39-47` → SQL `admin_rpc.ensure_member_shadow_account`，`015_role_backend.sql:170-233`，没有在用成员关系就返回空），拿到账号后还拒绝“没有任何公司范围”的账号。
3. `FunctionPermissionService.effective`（`function_permissions.py:1078-1119`）对没有任何公司范围的账号返回 `BACKEND_AND_SCREEN` 和角色基线里的全部只读权限。所以不能简单地给保险人员建一个“不挂公司的普通账号”。
4. 电脑会话调农事接口：`farm_iam_authenticator`（`src/huahai_iot_admin/api.py:2087-2117`）把电脑身份转成农事 actor（`user_id` 是关联的业务人员，可能为空；带 `platform_super_admin`、`admin_user_id`、`admin_session_id`）。`permission_routes.py:17-20` 规定 `/api/iot/farm/v1/*` 一律要 `surface.backend.access`。
5. `repository.run` 的保险分支要求必须有 `actor`（`repository.py:1061-1064`）；`tx.iam_stations` 取自 actor（:1131-1134），电脑账号有基地范围限制时会再收窄。
6. `farm.insurer_can_read_unit` 已留了平台预览分支（`current_setting('farm.platform_super_admin')='true'`），第 2 期的 074 重写它时原样保留。`repository.run(platform_super_admin=True)` 写这个设置（:1092-1095）。
7. admin-web 没有路由库，按 `window.location.pathname` 判断：`App.tsx:653` 定 `screenRoute`，:836 渲染 `ScreenWorkspace`；`ScreenWorkspace.tsx:34-52` 分发 `/screens/…` 子路径；登录后去哪由 `loginDestination`（`App.tsx:132-160`）定。扫码登录组件 `QrLogin.tsx`，接口封装 `api/qrLogin.ts`。
8. 没有“按生产单元的地理范围画塘轮廓”的现成组件。`admin-web/src/ponds.ts:12` 的 `boundaryPath(boundary, bbox, size)` 画的是遥感塘边界，投影的写法可以参考。
9. `InsurersPage.tsx` 的详情头（:105-109）没有“预览”按钮。
10. 小程序扫码页 `pages/qrLogin/index.js` 三个接口都是身份级的（`{company:false}`），:38 把 403 显示成“请先在小程序里加入公司”，文案是“扫码登录电脑后台”。

## Review Focus

1. 保险人员扫码登录后，直接在浏览器里请求后台别的接口（公司列表、人员、大屏目录）：全部 403。→ Task 3 `test_insurer_account_reaches_only_insurer_routes`。
2. 保险人员被停用后，他已经登录的电脑会话读不到任何东西，也不会变成能进后台的普通账号。→ Task 3 `test_insurer_account_never_falls_back_to_backend`。
3. 公司管理员（不是平台超管）带 `as_insurer` 调保险接口：404，不能借预览看别家公司的塘。→ Task 2 `test_preview_is_platform_only`。
4. 平台超管预览时，看到的范围是那家保险公司的授权，不是全公司。→ Task 2 `test_preview_sees_exactly_the_insurers_grants`。
5. 养殖公司的人扫码登录不受影响，仍进原来的后台或大屏。→ Task 3 `test_farm_member_qr_login_unchanged`。

---

## 接口

### 新增的农事接口（Task 2）

| 方法 路径 | 种类 | 返回 |
|---|---|---|
| `GET /api/iot/farm/v1/insurer/stations/{station_id}/geometries` | PROFILE | `{items:[{unit_id, name, unit_type, geometry:{shape,coordinate_system}\|null}]}` |

只含这个基地里此刻可见的单元；这个基地里一个可见单元都没有 → 404。

### 预览参数（Task 2）

第 2 期和本期的全部 `/insurer/…` 接口都认查询参数 `as_insurer=<保险公司编号>`：

- 调用人是平台超级管理员（电脑会话）→ 按这家保险公司的身份和此刻的授权返回；保险公司不存在 404。
- 其他任何人带这个参数 → 404。
- 文件凭据接口同样支持；凭据里记下 `as_insurer`，下载时再核一次。

### 登录后的用户信息（Task 3）

后台 `GET /api/iot/admin/v1/me` 和扫码登录成功返回的 `user.function_access`，保险电脑账号是：

```
{surface_mode: "INSURER_SCREEN", effective_permissions: [], route_permissions: [],
 insurer: {insurer_id, name} | null}
```

`insurer` 为空表示这个人现在不是保险在用人员（前端显示“已不能查看，请联系平台”并提供退出）。

### 数据库（Task 1，迁移 075）

| 对象 | 内容 |
|---|---|
| 表 `iam.insurer_screen_accounts` | `admin_user_id uuid` 主键 → `iam.admin_users`；`user_id uuid` 唯一 → `farm.business_users`；`created_at`。属主和授权照 `iam.screen_accounts`（022:36-47），只有属主策略 |
| `iam.qr_login_scanner_allowed(person uuid) RETURNS boolean` | `iam.qr_login_person_allowed(person)`，或者：这个人在用、手机号已验证、且 `farm.person_is_active_insurer(person)` |
| `farm.qr_login_scan`、`farm.qr_login_confirm`、`admin_rpc.qr_login_poll` | 原文逐字保留，只把调用 `iam.qr_login_person_allowed` 的地方换成 `iam.qr_login_scanner_allowed` |
| `admin_rpc.ensure_insurer_shadow_account(…) RETURNS uuid` | 参数和 `admin_rpc.ensure_member_shadow_account` 相同。这个手机号对应的人是保险在用人员时：没有电脑账号就照 015:170-233 新建（`sms_` 登录名、VIEWER、`iam.phone_identities`、回写 `linked_admin_user_id`、记审计），**不写任何公司范围**；然后登记进 `iam.insurer_screen_accounts`。不是保险在用人员返回空。只授 `huahai_admin_login` |
| `admin_rpc.ensure_member_shadow_account` | 原文保留，末尾加：这个人现在有在用成员关系且不是保险在用人员时，删掉他在 `iam.insurer_screen_accounts` 的行（保险人员被停用后又加入养殖公司的情况） |
| `admin_rpc.insurer_screen_identity(p_admin_user uuid) RETURNS jsonb` | 不在 `iam.insurer_screen_accounts` 里 → NULL；在 → `{insurer: {insurer_id, name} \| null}`（保险公司在用、人员在用、业务人员在用才有值）。只授 `huahai_admin_login` |
| `farm.insurer_preview(p_insurer uuid) RETURNS jsonb` | 只有 `current_setting('farm.platform_super_admin', true) = 'true'` 且 `farm.admin_id` 不为空时可用，否则返回 NULL。返回 `{insurer: {insurer_id, name, insurer_member_id: null, alert_push: false}, units: […]}`，`units` 的形状和口径与 `farm.insurer_visible_units()` 完全相同（保险公司要在用）。属主 `huahai_owner`，授 `huahai_farm_runtime` |
| `farm.insurer_can_read_unit` | 在 074 的版本上只改一处：平台预览那一支再加上 `farm.admin_id` 不为空 |

回退文件恢复 017、015、074 的原文，删新表和新函数。075 不碰 `farm.can_read_unit`，不碰历史投影契约；文件头写明已核对改到的函数都不在契约清单里。

---

### Task 1：迁移 075

**在哪做**：工作目录 `huahai-iot-insurer-p3-db`，分支 `claude/insurer-p3-db`（从第 2 期 Task 1 的提交分出）；新测试库容器 `huahai-insurer-pg16-e`，端口 55855（执行到 074）。

**Files:**
- Create: `sql/baseline/next/075_insurer_screen.sql`、`sql/baseline/next/rollback/075_insurer_screen_down.sql`
- Test: `tests/farm/test_insurer_075_postgres.py`

**Interfaces:**
- Consumes: `farm.person_is_active_insurer`、074 的 `farm.insurer_can_read_unit`。
- Produces: “数据库”一节的全部对象。

- [ ] **Step 1：写失败的测试**（建保险公司和人用 `tests/farm/insurer_scene.py`；扫码流程的造法照 `tests/admin/test_qr_login_postgres.py`）

```python
def test_insurer_person_may_scan_and_confirm():
    # 保险在用人员（手机号已验证、没有任何成员关系）：qr_login_scan / qr_login_confirm 不再返回 QR_NOT_ALLOWED
    # 既不是成员也不是保险人员的人：仍然 QR_NOT_ALLOWED

def test_ensure_insurer_shadow_account_has_no_company_scope():
    # 返回账号编号；iam.user_organization_scopes 里没有它的行；iam.insurer_screen_accounts 里有
    # 再调一次返回同一个账号；不是保险人员的手机号返回 NULL

def test_insurer_screen_identity_follows_status():
    # 在用 → {insurer:{…}}；停用这个人 → {insurer:null}（不是 NULL）；普通账号 → NULL

def test_preview_function_is_platform_only():
    # 设 farm.platform_super_admin='true' 且 farm.admin_id 有值 → insurer_preview 的 units 与
    #   该保险人员自己调 insurer_visible_units() 的结果相同
    # 没设平台标记、或 admin_id 为空 → NULL；insurer_can_read_unit 在 admin_id 为空时走不了预览分支

def test_migration_075_round_trip():
    # 执行 → 回退 → 再执行；回退后 iam.insurer_screen_accounts 不存在，qr_login_scan 恢复原判断
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_075_postgres.py -q`。
- [ ] **Step 3：写 075 和回退文件。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/admin/test_qr_login_postgres.py tests/farm/test_insurer_074_postgres.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险人员扫码登录与平台预览的数据库支持（迁移 075）`。

### Task 2：农事侧——电脑会话、平台预览、基地塘轮廓

**在哪做**：接 Task 1 的工作目录，分支 `claude/insurer-p3-farm`；测试库 55855。在第 2 期 Task 1 合入、本期 Task 1 完成之后做。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_access.py`、`src/huahai_iot_farm/insurer_api.py`（`Ctx.who` / `unit` / `companies`）、`src/huahai_iot_farm/repository.py:1060-1064`、`:1131-1134`
- Modify: `src/huahai_iot_farm/insurer_screen.py`（第 2 期建的空壳）
- Modify: `src/huahai_iot_farm/insurer_media.py`（第 2 期 Task 6 合入之后：凭据里记 `as_insurer`）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（加 geometries 这一条）
- Test: `tests/farm/test_insurer_preview_postgres.py`

**Interfaces:**
- Consumes: `farm.insurer_preview`（Task 1）；第 2 期的 `Ctx`、`view`、`view_by_company`。
- Produces:

```python
# src/huahai_iot_farm/insurer_access.py
def resolve(service, actor, as_insurer=None) -> tuple[dict | None, list[dict]]
    # as_insurer 为空：同原来的 _lookup（按当前人）
    # as_insurer 有值：actor 不是平台超管 → (None, [])；是 → 身份级只读事务里
    #   SELECT farm.insurer_preview(%s)，事务用 platform_super_admin=True 和 admin_id 开
def view(…, as_insurer=None)
def view_by_company(…, as_insurer=None)
    # 预览时替身事务同样带 platform_super_admin=True、admin_id；InsurerView.insurer_id 用 as_insurer
```

要点：

- `Ctx.who` / `unit` / `companies` 从查询参数取 `as_insurer`（必须是合法编号，否则 404），传给上面三个函数。各数据模块不改。
- `repository.run` 的保险分支：`actor` 可以为空，前提是 `platform_super_admin` 为真且 `admin_id` 有值；其余情况仍然必须有 `actor`。保险查看事务里一律 `tx.iam_stations = None`（保险范围只由授权定，不受电脑账号的基地范围影响）。
- 文件凭据（第 2 期 `insurer_media.py`）：`access` 把 `as_insurer` 记进凭据，`download` 用它重做判定。这一处由本任务改。
- `geometries`：`ctx.companies(request, "PROFILE", …)` 的做法只取这个基地的单元，每个单元取 `farm.unit_geometry_versions` 版本号最大的一条。

- [ ] **Step 1：写失败的测试**（平台超管的电脑会话用现有测试里构造 IAM 身份的办法，做法照 `tests/farm/test_screen_accounts_postgres.py`）

```python
def test_preview_sees_exactly_the_insurers_grants(ins):
    # 授权只有 pond_a（BASIC）。平台超管 GET /insurer/home?as_insurer={保险公司} → 只有 pond_a
    # GET /insurer/units/{pond_b}?as_insurer=… → 404（平台超管自己能看全公司，预览时不能）
    # GET /insurer/units/{pond_a}/alerts?as_insurer=… → 404（没开预警）

def test_preview_is_platform_only(ins):
    # 养殖公司管理员、保险人员本人、另一家保险公司的人带 as_insurer → 一律 404
    # as_insurer 是不存在的编号 → 404

def test_cookie_session_of_insurer_person_reads_like_miniapp(ins):
    # 保险人员的电脑会话（关联到他的业务人员）调 /insurer/home → 与他的小程序会话返回相同

def test_iam_station_limit_does_not_narrow_insurer_view(ins):
    # actor 带 iam_stations=[别的基地] 时，保险查看仍能读到授权的塘

def test_station_geometries(ins):
    # 两口授权的塘，一口有地理范围 → items 两项，一项 geometry 有值一项为 null
    # 这个基地没有任何可见单元 → 404
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_preview_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_insurer_view_p2_postgres.py tests/farm/test_insurer_access_postgres.py tests/farm/test_screen_accounts_postgres.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险查看支持电脑会话与平台预览，新增基地塘轮廓接口`。

### Task 3：后台侧——扫码登录给保险人员、保险电脑账号只进保险接口

**在哪做**：工作目录 `huahai-iot-insurer-p3-admin`，分支 `claude/insurer-p3-admin`（从本期 Task 1 的提交分出）；测试库 55855，和 Task 2 错开用（或各跑各的测试文件，互不清库）。

**Files:**
- Modify: `src/huahai_iot_admin/phone_iam.py:39-47`、`:254-260`（加 `ensure_insurer_account` 和对应的存储方法）
- Modify: `src/huahai_iot_admin/qr_login.py:278-304`（`account_for`）
- Modify: `src/huahai_iot_admin/function_permissions.py`（`effective` :1078 起、`require` :1192 附近；存储层加 `insurer_screen_identity`）
- Modify: `src/huahai_iot_admin/api.py:731-790`（`require_session`）
- Test: `tests/admin/test_insurer_screen_login_postgres.py`

**Interfaces:**
- Consumes: `admin_rpc.ensure_insurer_shadow_account`、`admin_rpc.insurer_screen_identity`（Task 1）。
- Produces: “登录后的用户信息”一节；错误码 `INSURER_SCREEN_ONLY`（403，“该账号只能查看保险大屏”）。

要点：

- `account_for`：`ensure_member_account` 拿不到账号时再试 `ensure_insurer_account(phone)`；拿到的是保险电脑账号时，不做“必须有公司范围”那条检查（其余检查照旧：账号在用、`sms_` 登录名、不是平台超管）。
- `effective(user)`：最先查 `insurer_screen_identity(user.user_id)`，不为 NULL 就返回“登录后的用户信息”一节的形状，不再往下算角色基线。
- 请求入口：保险电脑账号只放行 `permission_routes.py:25-26` 里不检查的那几条（登录、退出、`/me`、`/me/logins`）和路径以 `/api/iot/farm/v1/insurer/` 开头的请求；其余一律 403 `INSURER_SCREEN_ONLY`。在 `require_session` 里统一判（`farm_iam_authenticator` 也经过它，就不用另判）。
- 不是保险电脑账号的人不受影响：`/api/iot/farm/v1/insurer/…` 对他们仍按原规则要 `surface.backend.access`（平台超管有，用于预览）。

- [ ] **Step 1：写失败的测试**（扫码全流程的造法照 `tests/admin/test_qr_login_postgres.py`）

```python
def test_insurer_person_qr_login_lands_on_insurer_surface():
    # 建挑战 → 保险人员扫、确认 → 轮询得到 AUTHENTICATED
    # user.function_access.surface_mode == "INSURER_SCREEN"，insurer.name 正确，effective_permissions == []

def test_insurer_account_reaches_only_insurer_routes():
    # 用这个会话：GET /me 200；GET /api/iot/farm/v1/insurer/home 不是 403
    # GET /organizations、/users、/screens、/insurers、/api/iot/farm/v1/me/companies → 全部 403 INSURER_SCREEN_ONLY

def test_insurer_account_never_falls_back_to_backend():
    # 平台停用这个保险人员 → 旧电脑会话已失效（401）
    # 即使手工保留会话：effective() 仍是 INSURER_SCREEN 且 insurer 为空，后台接口仍 403

def test_farm_member_qr_login_unchanged():
    # 养殖公司成员扫码 → surface_mode 仍是原来的值，iam.insurer_screen_accounts 里没有他
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/admin/test_insurer_screen_login_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/admin/test_qr_login_postgres.py tests/admin/test_screen_iam_isolation.py tests/admin/test_login_records_postgres.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险人员扫码登录电脑，账号只能进保险接口`。

### Task 4：admin-web——保险大屏页面、登录落地、预览入口

**在哪做**：工作目录 `huahai-iot-insurer-p3-web`，分支 `claude/insurer-p3-web`（从 `claude/insurer-access` 分出，按第 2 期“接口”一节用演示数据做，不依赖后端任务）。第 2 期 Task 8 和第 4 期 Task 5 改的是 `insurers.api.ts` 和 `InsurerPeople.tsx`，本任务只动 `InsurersPage.tsx`，互不冲突。

**Files:**
- Create: `admin-web/src/insurerScreen/insurerScreen.api.ts`、`model.ts`、`InsurerScreen.tsx`、`InsurerScope.tsx`、`InsurerPondPanel.tsx`、`insurerScreen.css`、`insurerScreen.test.tsx`
- Modify: `admin-web/src/ScreenWorkspace.tsx:34-52`（加 `/screens/insurer` 分支）、`admin-web/src/App.tsx:132-160`（`loginDestination`）、`:653`（`screenRoute`）
- Modify: `admin-web/src/insurers/InsurersPage.tsx:105-109`（详情头加“预览大屏”）
- Modify: `admin-web/src/functionPermissions.ts:18`（`INSURER_SCREEN` 下没有任何后台操作）

**Interfaces:**
- Consumes: 第 2 期的 `GET /insurer/home`、`units/{id}`、`readings`、`readings/series`、`devices`、`alerts`、`units/{id}/alerts/{alert_id}`、`ai`、`documents`、`media` 两个；本期的 `stations/{id}/geometries`；登录用户的 `function_access`。
- Produces: 默认导出 `InsurerScreen`（props `{user, onLogout}`，和 `ScreenWorkspace` 传给其他大屏的一样）。

各文件的职责：

| 文件 | 职责 |
|---|---|
| `insurerScreen.api.ts` | 类型（字段名与第 2 期“数据结构”一致）；`insurerScreenApi(asInsurer?)`：每个接口一个函数，请求发到 `/api/iot/farm/v1/insurer/…`，有 `asInsurer` 时每个请求都带 `as_insurer`；可替换的传输层和演示数据（做法照 `insurers/insurers.api.ts:131-163`）；`openDocument(unitId, assetId)`：换凭据 → 带凭据头取文件 → 新标签页打开 |
| `model.ts` | `bases(home) -> [{key, label:"公司 · 基地", stationId, units}]`（只列有可见单元的基地）；`overview(base) -> {units, online, alerting}`；`project(items, size) -> [{unitId, path \| null, box}]`（把各塘的地理范围按整个基地的外包矩形等比缩放成 SVG 路径，没有地理范围的排成方块网格）；`panelSections(unit) -> [code…]` |
| `InsurerScreen.tsx` | 整页：顶栏（保险公司名称、基地切换、预览时一条醒目的“预览：按 某保险公司 的授权显示”、退出）、左栏、中栏、右栏；每 60 秒重新取一次首页和当前塘的数据；页面不可见时暂停 |
| `InsurerScope.tsx` | 中栏“承保范围示意”：只画可见单元；有轮廓画轮廓、没有画方块；预警中的塘用警示色、设备离线的用灰色；点一口塘选中它 |
| `InsurerPondPanel.tsx` | 右栏：选中塘的读数、趋势（选一路，近 24 小时 / 近 7 天）、设备状态、预警、AI 分析、报告和检测资料；每一块只在这口塘开放了对应种类时出现 |

规则：

- 布局和文字以样稿“③ 大屏”为准；深色大屏的配色和面板样式沿用现有大屏的样式类（`CommandScreen` 用的那套 CSS 变量），不引入新的配色。不复用 `CommandScreen`、`useScreenPond`、`ScreenTrend`、`ScreenPondDocuments`、`PondAlertCenter`。AI 分析的展示如果第 2 期的 `Analysis` 能通过 `validWaterAnalysis`（`WaterAnalysisPanel.tsx:37`）就复用 `WaterAnalysisPanel`，不能就在 `InsurerPondPanel` 里按“结论、建议、各项等级”简单排，底部固定“AI 输出仅作参考”。
- 左栏：承保概况三个数（塘 / 地块数、设备在线数、预警中）和这个基地的塘清单（名称、类型、状态）。设备在线数 = 开了“设备状态”的塘口数减去离线的；这个基地没有一口塘开“设备状态”时不显示这个数。
- 右栏的预警栏：这个基地至少有一口塘开了“预警”才出现，列这个基地未结束的预警（从 `/insurer/alerts?state=open` 按基地筛），点一条选中对应的塘。
- 基地切换只列有可见单元的基地；只有一个基地时不显示切换。没有任何可见单元：整页显示“暂时没有可以查看的塘。授权生效后会出现在这里。”
- 登录落地：`function_access.surface_mode === 'INSURER_SCREEN'` 的人，`loginDestination` 一律返回 `/screens/insurer`；他访问任何别的路径都改到 `/screens/insurer`。`insurer` 为空时页面显示“已不能查看，请联系平台”和退出按钮。
- 预览：`/screens/insurer?as_insurer=<编号>`。只有平台超管的界面上有入口：`InsurersPage` 详情头的“预览大屏”按钮，新标签页打开。不是保险电脑账号、又没带 `as_insurer` 的人打开 `/screens/insurer` → 回到 `/screens`。
- 宽度小于 1100 时三栏改成上下排，不要求手机可用。
- 页面上没有任何填写、处理入口；不显示阈值、人员姓名。

- [ ] **Step 1：写失败的测试** `admin-web/src/insurerScreen/insurerScreen.test.tsx`

```tsx
it('bases 只列有可见单元的基地，标签是“公司 · 基地”', () => {})
it('project 把轮廓缩放进画布，没有轮廓的排成方块', () => {
  // 两口有 Polygon 的塘 + 一口 geometry:null → 前两项 path 以 "M" 开头且坐标都在 0..size 内，第三项 path === null、box 有值
})
it('overview 的在线数只算开了设备状态的塘口', () => {})
it('只出现开放了的种类', async () => {
  // 选中的塘 categories 只有 PROFILE、READINGS → 右栏有“读数”，没有“预警”“AI 分析”“报告和检测资料”；没有发 /alerts、/ai、/documents 请求
})
it('预览时每个请求都带 as_insurer，并显示预览提示', async () => {
  // 路径 /screens/insurer?as_insurer=i1 → 传输层收到的每个路径都含 as_insurer=i1；页面有“预览：”字样
})
it('保险电脑账号登录后落到保险大屏', () => {
  // loginDestination({function_access:{surface_mode:'INSURER_SCREEN'}}, '/organizations') === '/screens/insurer'
})
it('已不是保险人员时显示提示和退出', () => { /* insurer:null → “已不能查看，请联系平台” */ })
```

- [ ] **Step 2：跑测试确认失败** `cd admin-web && npx vitest run src/insurerScreen`。
- [ ] **Step 3：实现页面和接线。**
- [ ] **Step 4：跑测试、类型检查和构建** `cd admin-web && npx vitest run src/insurerScreen src/insurers src/App.qrLogin.test.tsx src/App.permissions.test.tsx src/App.routeChunks.test.tsx && npm run typecheck && npm run build`。
- [ ] **Step 5：提交** `feat(admin-web): 保险大屏页面、登录落地与平台预览入口`。

### Task 5：小程序——“我的”页加扫码登录大屏

**在哪做**：小程序工作目录 `huahai-iot-miniapp-insurer-20261129`，分支 `claude/mini-insurer-qr`（从第 2 期 Task 9 的提交分出）。第 4 期的小程序任务也改“我的”页，排在本任务之后。

**Files:**
- Modify: `miniprogram/insurer/me/index.{js,wxml,wxss}`
- Modify: `miniprogram/pages/qrLogin/index.js`（:38 附近的提示、确认之后去哪）、`miniprogram/pages/qrLogin/index.wxml`（标题文字）
- Test: `tests/insurer-qr.test.cjs`

**Interfaces:**
- Consumes: 现有 `services/qr-login.js` 的 `parseScanned`、`POST /me/qr-login/{code}/scan|confirm|cancel`。
- Produces: “我的”页的“扫码登录大屏”按钮。

规则：

- “我的”页在退出登录上面加主按钮“扫码登录大屏”，做法照 `pages/user/index.js:175-187`：`wx.scanCode` → `parseScanned` → `wx.navigateTo('/pages/qrLogin/index?code=…')`；扫到的不是登录码时提示“这不是大屏的登录码”。
- `pages/qrLogin/index`：会话里有 `insurer` 时，标题和按钮写“登录保险大屏”（否则保持“登录电脑后台”）；确认或取消之后保险人员回 `/insurer/me/index`（`wx.navigateBack()`，没有上一页就 `wx.reLaunch`），养殖公司的人保持原来的去向。403 的提示保持原文（保险人员在 075 之后不会再遇到）。

- [ ] **Step 1：写失败的测试**

```js
test('我的页扫码后进确认页', async () => {
  // wx.scanCode 返回登录码 → wx.navigateTo url 以 '/pages/qrLogin/index?code=' 开头
})
test('扫到别的码时提示', async () => { /* parseScanned 返回空 → data.notice === '这不是大屏的登录码' */ })
test('保险人员确认后回我的页', async () => {
  // 会话有 insurer，确认成功 → 调用 wx.navigateBack，没有 reLaunch 到 '/pages/home/index'
})
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-qr.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑现有的扫码页用例（`grep -l qrLogin tests/*.test.cjs`）和 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 我的页扫码登录保险大屏`。

### Task 6：合并、联调、验收与文档

**在哪做**：平台主工作目录（`claude/insurer-access`）和小程序工作目录（`claude/mini-insurer`），在第 2 期 Task 14 的合并之后。

- [ ] **Step 1：合并** `p3-db → p3-farm → p3-admin → p3-web` 进 `claude/insurer-access`；`mini-insurer-qr` 进 `claude/mini-insurer`。
- [ ] **Step 2：把第 2 期的封闭性测试扩一条**（`tests/farm/test_insurer_routes_closed_postgres.py`）：每个 `/insurer/` 路由带 `as_insurer`、由非平台超管调用 → 404。
- [ ] **Step 3：相关测试各跑一次**（全量在总排期的最后统一跑）：`tests/farm/test_insurer_*.py tests/admin/test_insurer_*.py tests/admin/test_qr_login_postgres.py`、`cd admin-web && npx vitest run src/insurerScreen src/insurers && npm run typecheck && npm run build`、`node --test tests/insurer-*.test.cjs`。
- [ ] **Step 4：本机验收**（验收子代理 Opus high；后端真实接口，浏览器打开本机 admin-web）：
  1. 保险人员扫码登录（本机用接口直接完成“扫到、确认”两步）→ 浏览器落在 `/screens/insurer`，顶栏是保险公司名称，只列有授权塘的基地。
  2. 两口塘开不同种类：右栏各自只出现开放的那几块；没有任何阈值、人员姓名。
  3. 在地址栏改成 `/organizations`、`/screens`、`/insurers` → 都回到保险大屏；直接请求这些接口 → 403。
  4. 平台超管在“保险公司”页点“预览大屏”→ 新标签页显示的范围和这家保险公司的人看到的一致，有“预览”提示。
  5. 收回授权 → 一分钟内大屏上那口塘消失。停用这个人 → 大屏提示重新登录。
  6. 养殖公司的人扫码登录，照旧进原来的页面。
- [ ] **Step 5：写文档**：`docs/plans/INSURER_ACCESS_PHASE3_ACCEPTANCE_20261129.md`；`docs/DEPLOYMENT.md` §16 补 075 的顺序和回退、农事 nginx 新增一条 geometries；设计稿 §16 补“保险大屏复用哪些组件”的结论。
- [ ] **Step 6：提交** `docs(insurer): 第 3 期验收记录与部署说明`。

**上线前闸门（要用户授权）**：075 在生产备份演练库上执行、回退、再执行各一遍，核对 `farm._history_contract_ok()` 前后为真；演练库上实测一次“现有养殖公司成员扫码登录”仍然成功（075 改了扫码的三个函数）。

## 本期不做

- 保险公司的大屏幕账号（账号密码登录的挂墙屏幕）、后台的“大屏幕账号”标签（第 5 期）。
- 大屏上的天气、养殖记录、现场照片。
- 保险大屏的布局配置、发布版本（它没有“已发布大屏”这一层）。
