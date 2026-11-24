# 用户系统简化 第六期：只看大屏 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 两种“只看大屏”：
1. 第 8 个职责“只看大屏”，给具体的人。这个人用手机号登录，只能看大屏，进不了后台。
2. 办公室大屏幕用的专门账号，没有手机号，用账号密码登录。

## 用户已决定（2026-11-24）
1. 需要只看大屏：两种都要，即“具体的人”和“办公室大屏幕账号”。
2. 具体的人走职责：在 7 个职责之外加第 8 个“只看大屏”，添加人员时直接选。范围决定能看哪些基地的大屏。
3. 大屏幕账号由公司超管和场长建，场长只能建本基地的。
4. 大屏幕账号用账号密码登录，账号和密码由建的人设。和普通人一样定期重新登录（8 小时）。
5. （2026-11-24，验收后）只看大屏的人和办公室大屏幕账号在大屏上能看大屏显示的全部内容：读数、趋势、设备状态、预警（含大屏总览的塘口预警）；
   只读，只限自己的基地；仍然进不了后台，哪里都不能写。

## 设计者替用户做的选择（请检查）
1. 职责码 `SCREEN_VIEWER`，名称“只看大屏”，排在“只看”之后。
   - 默认权限只有“查看大屏”。
   - 平台在“职责设置”里不能给它加后台权限：这个职责锁定不可改，页面显示“固定：只能看大屏”。
   - 不能做“个人调整”：个人调整入口对它隐藏，服务端也拒绝。
2. 场长可以安排“只看大屏”（在本基地内）。
3. “只看大屏”的人，范围只能是“整个基地”或“全公司”，不能只分几个塘，因为大屏按基地显示。
4. “只看大屏”的人登录小程序：工作台只显示一张卡片“你的职责是只看大屏，请在电脑上打开大屏”，加“扫码登录电脑后台”按钮；不显示“我的塘”。
5. 大屏幕账号放在电脑后台“人员”页的第二个标签“大屏幕”里。不放在人员名单里，因为它不是人。场长只看到并只能改范围全在本基地的大屏幕账号。
6. 大屏幕账号的字段：
   - 名称：如“东平大厅屏”；
   - 登录账号：小写字母、数字、下划线，4–32 位，全平台唯一，不能以 `sms_`、`released_` 开头；
   - 密码：至少 8 位，建的人设；
   - 能看的基地：一个或多个基地，或全公司（场长只能选本基地）。

   能做的操作：改名称、改能看的基地、重设密码、停用 / 恢复。停用和重设密码时，这台屏幕立即退出。
7. 大屏幕账号只在电脑后台管理，小程序不做。
8. 大屏幕账号登录后，直接进大屏目录；只有一个基地时直接打开这个基地的大屏。这一点沿用现有的只看大屏行为。

## 现状（研究结论，行号以 `claude/user-system-simplify` @5910398 为准）
- **只看大屏的现有机制**：
  - 存储：`iam.function_permission_sets.surface_mode='SCREEN_ONLY'`。
  - 拦截：`iam.authorize_request`（live :27414）在只看大屏时只放行 `screen:read` / `surface.screen.access`；Python 侧是 `FunctionPermissionService._project`（`function_permissions.py:1159`）。
  - 前端：admin-web `App.tsx:645`，会话里没有 `surface.backend.access` 时就进入只看大屏。
  - 大屏范围：`screens.py:152-182`。成员走 `iam.linked_member_station_ids`（跟着成员的范围）；非成员账号走 `iam.user_station_scopes` / `user_organization_scopes`。
- **职责体系**：
  - SQL：`013:36-37` CHECK、`013:177-374` 种子、`013:413` 成员职责 CHECK、`019:321` 写死的职责列表；`farm.role_allows_backend` 对任何职责都给 `surface.backend.access`（`013:401`）。
  - Python：`permission_items.py:219-262`、`models.py:505`、`member_authority.py:24-25`。
  - admin-web：`roles/roles.api.ts:14/51/55/111/115/139`、`roles/model.tsx:28`、`peopleBoard/PeopleWorkspace.tsx:32,74`、`people.api.ts:60`。
  - 小程序：`services/roles.js:3-18`（`normalize` 会丢掉 `editable===false` 的职责）、`services/people.js:6-13`。
  - 钉死 7 个职责的测试：`tests/farm/test_permission_items.py:51`、`test_role_system_013_postgres.py:46/195`、`test_member_adjustments_postgres.py:203`、`admin-web roles.test.tsx`、`People.test.tsx`、小程序 `people-flow.test.cjs`。
- **非成员账号**：
  - `/auth/login` 可以用普通登录名登录（`api.py:970`）；VIEWER 不需要验证器；会话空闲 15 分钟，最长 8 小时，大屏轮询会刷新空闲计时。
  - `iam.user_organization_scopes` / `user_station_scopes` 现成可用。
  - `hash_admin_password`（Argon2id）在 Python 里。
  - 目前没有“管理员给别的账号设密码”的路径，需要新建。

## Global Constraints
- 只在本机做；不部署、不推送、不上传小程序；不碰 55801。
- 迁移 `021_screen_viewer_role.sql`（Task 1）、`022_screen_accounts.sql`（Task 2）各带精确回退。SECURITY DEFINER 约定同 011–020：`search_path=pg_catalog`、REVOKE PUBLIC、最小授权、不授 BYPASSRLS。操作人从会话推出，不从参数拿。
- 界面全中文，不出现技术词。
- **不要过度测试**：只写证明主流程和安全的少量用例。审查子代理用 Sonnet，思考强度 high。
- 提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## 规则（权威）
1. `SCREEN_VIEWER` 职责：
   - 后台权限只有 `screen:read` 与 `surface.screen.access`，没有 `surface.backend.access`；农事侧（小程序与农事接口）只有基础结构读取，
     不派生检测报告 / 化验资料的共享阅读。
   - 大屏上（后台大屏塘口 / 预警接口的读取事务，`screen_surface`）另加 `iot.telemetry.read`、`iot.alerts.read`、`collection.read`
     （`permission_items.SCREEN_SURFACE_FARM_READS`）：看读数、趋势、设备状态、预警，只读、范围仍是自己的基地（用户决定 5）。
     不放进职责默认和 `farm.role_allows_farm`：否则小程序 bootstrap 与农事接口也跟着放开，`iot.alerts.read` 还连带服务号绑定、
     预警推送收件人等写和通知，`collection.read` 在农事接口里是全公司设备清单。办公室大屏幕账号按同一职责算（只在大屏接口里存在）。
   - 个人调整对它无效，服务端拒绝写，读的时候也忽略已有的调整。
   - 职责设置里锁定，`editable=false`，但仍出现在职责列表和添加人员的职责选项里。
   - 范围只允许 `ALL_COMPANY` 或整基地。
2. 大屏幕账号：
   - 它是一个独立的电脑登录账号：VIEWER 角色、`surface_mode=SCREEN_ONLY`，再加上公司范围和基地范围。
   - 另有一张表 `iam.screen_accounts` 记录它属于哪家公司、名称、是谁建的、状态。
   - 它不是 `farm.business_users` 里的人，不出现在人员名单里。
   - 谁能管：
     - 公司超管和平台超管可以管本公司所有大屏幕账号；
     - 场长只能管范围全在本基地的账号，新建时也只能选本基地。
   - 停用、重设密码、改范围时，退出它的全部会话。
   - 登录名不能与现有任何登录名重复，不能用保留前缀。

## 接口（三端共用，权威）
农事（前缀 `/api/iot/farm/v1`，组织路径同人员接口，经现有 admin 代理给电脑后台用）：
- `GET …/screen-accounts`：返回 `{data:{items:[{screen_account_id, name, login_name, scope:{mode:"ALL_COMPANY"|"STATIONS", station_ids:[…], label}, status:"ACTIVE"|"SUSPENDED", last_login_at, can_manage}]}}`。场长只看到范围全在本基地的账号。
- `POST …/screen-accounts`，请求体 `{name, login_name, password, scope:{mode, station_ids}}`，返回 201 和上面的 item。可能的错误：
  - 409 `LOGIN_NAME_TAKEN`
  - 422 `LOGIN_NAME_INVALID`
  - 422 `PASSWORD_TOO_SHORT`
  - 403 `SCOPE_OUTSIDE_STATION`
- `PATCH …/screen-accounts/{id}`，请求体 `{name?, scope?, status?}`：改名称、改范围、停用 / 恢复。改范围和停用会退出会话。
- `POST …/screen-accounts/{id}/password`，请求体 `{password}`：重设密码并退出会话。
- `GET /role-definitions` 和 `/me/member-authority` 的 `assignable_roles` 里出现 `SCREEN_VIEWER`，`editable:false`。

---

### Task 1：后端——“只看大屏”职责（迁移 021）
**在哪做**：工作目录 `huahai-iot-p6-role`，分支 `claude/p6-role`；测试库容器 `huahai-user-system-p3t3`，端口 55812。

- 扩 CHECK 约束（`013:36` 和 `:413`），补种子行（排序 8、`editable=false`、名称和说明），加默认权限 `view_screen`。
- `farm.role_allows_backend`：`SCREEN_VIEWER` 不给 `surface.backend.access`，也不给任何非大屏的代码。
- `iam.farm_member_permission`：对 `SCREEN_VIEWER` 忽略个人调整。
- 019 里 `add_member_by_phone` 的职责列表加上 `SCREEN_VIEWER`。
- 调整写入：`SCREEN_VIEWER` 返回 403 `ROLE_NOT_ADJUSTABLE`。
- 范围校验：`SCREEN_VIEWER` 只允许全公司或整基地。
- Python 侧同步：`permission_items`、`models.RoleCode`、`member_authority` 两个可安排列表，以及 Python 的权限展开逻辑。
- 改掉钉死 7 个职责的后端测试。

用例（少量）：
- 只看大屏的成员用短信登录电脑：`/me` 里没有 `surface.backend.access`，`GET /stations` 等后台接口返回 403，大屏接口只返回范围内的基地。
- 场长可以安排它，但只能在本基地。
- 个人调整返回 403。
- 迁移 021 来回执行一次（执行、回退、再执行）。

提交 `feat(roles): 新增“只看大屏”职责（迁移 021）`。

### Task 2：后端——大屏幕账号（迁移 022）
**在哪做**：工作目录 `huahai-iot-p6-screen`，分支 `claude/p6-screen`；测试库容器 `huahai-user-system-p3t4`，端口 55813。

- 新表 `iam.screen_accounts`，FORCE RLS。
- 新函数（SECURITY DEFINER，只授给农事运行角色），用于建、改、重设密码、停用：
  - 操作人从 `farm.actor()` 推出，用现有的成员管人判断和场长闸门。
  - 密码摘要由 Python 用 `hash_admin_password` 算好传入，库里校验格式为 `$argon2id$`。
  - 写 `iam.admin_users`（VIEWER）、`function_permission_sets`（`SCREEN_ONLY`）、公司 / 基地范围，并写审计事件。
- 新增 `src/huahai_iot_farm/screen_accounts.py`，放四个接口。
- `/auth/login` 能用这个登录名登录。登录记录照第五期方式记下。
- 同步 nginx 示例和 `permission_routes`。

用例（少量）：
- 超管建账号，用账号密码登录电脑后，只能进大屏、只看到所选基地；后台接口返回 403。
- 场长建西平的账号返回 403；场长看不到全公司的账号。
- 重设密码或停用后，旧会话返回 401。
- 重复登录名返回 409。
- 迁移 022 来回执行一次。

提交 `feat(screens): 办公室大屏幕账号（迁移 022）`。

### Task 3：管理后台
**在哪做**：工作目录 `huahai-iot-p6-web`，分支 `claude/p6-web`。

- 职责：
  - 8 个职责的标签、排序、图标（大屏图标）；
  - 职责设置里“只看大屏”卡片显示锁定，文字“固定：只能看大屏”；
  - 人员页对这个职责隐藏“个人调整”；
  - 选这个职责时，范围选择只给“整个基地 / 全公司”。
- 人员页加第二个标签“大屏幕”：
  - 列表：名称、登录账号、能看的基地、状态、最近登录；
  - [新建大屏幕账号] 抽屉，填 4 项；
  - 每行有：改基地、重设密码（二次确认，写明“这台屏幕会退出登录”）、停用 / 恢复；
  - 场长只能选本基地。
- 风格沿用 A 浅色，宽 390 时可用。
- http 和 demo 实现都要写。

用例（少量）：
- 新建抽屉提交的字段对；
- 场长的基地选项只有本基地；
- 只看大屏的人没有“个人调整”。

提交 `feat(admin-web): 只看大屏职责与大屏幕账号管理`。

### Task 4：小程序
**在哪做**：小程序工作目录，分支 `claude/mini-user-system-p1`。

- 职责列表和标签加“只看大屏”。`services/roles.js` 的 `normalize` 只过滤 `COMPANY_ADMIN`，不再按 `editable` 过滤。
- 添加 / 改职责时，选“只看大屏”只给“整个基地 / 全公司”两种范围。
- 只看大屏的人：工作台只显示说明卡片和“扫码登录电脑后台”；不显示“我的塘”标签。

用例（少量）：
- 职责选项包含“只看大屏”；
- 只看大屏的人看到说明卡、看不到我的塘。

提交 `feat(miniapp): 只看大屏职责`。

### Task 5：合并、联调、验收与文档
- 四条分支合入 `claude/user-system-simplify`，相关测试跑一次。
- 本机验收（Sonnet，思考强度 high），四条：
  1. 只看大屏的人用短信登录 → 只进大屏、范围对、后台被拒；
  2. 超管建大屏幕账号 → 账号密码登录 → 只看所选基地；
  3. 场长越界被拒；
  4. 重设密码或停用后屏幕退出。
- 写 `USER_SYSTEM_PHASE6_ACCEPTANCE_20261124.md`；`DEPLOYMENT.md` 加 §10.12（021 / 022、路由、回退）；设计稿 §11 补上本期决定。

## 并行安排
T1、T2、T3、T4 同时开工。前端按“接口”做，用假数据。T1 和 T2 用不同的迁移文件、不同的端口。两者都要改 `permission_items.py` 时，只由 T1 改；T2 不碰职责相关的文件。
