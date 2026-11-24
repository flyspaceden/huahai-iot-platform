# 用户系统简化 第五期：收尾 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 收尾。完成后：每个人在“我的账号”里能看到最近的电脑登录记录，能一键退出其他电脑。有人在一台新电脑上登录时，本人小程序“我的”出现红点。旧的人员页面和旧入口全部删除，菜单是最终形态，界面里不再出现技术词。

**Spec:** `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` 中的以下几节：
- §5.7 安全保护
- §6.6 旧数据与旧页面
- §7.2 后台菜单
- §7.3 我的账号
- §7.4 我的
- §8 第五期
- §12-12：新电脑提醒只在小程序内显示
- §13：登录记录用新表还是旧表（本计划定为新表）

## 用户已决定（2026-11-24）
1. 旧页面“人员高级设置”“后台登录账号”直接删除。旧入口“手机号邀请开公司管理员”“任命最高负责人”也一起删除。菜单里不再有“旧版账号管理”。
2. 小程序“平台管理 → 人员与权限”（`platform/people`、`platform/person`，旧的一套后台角色与功能权限）换成第四期的新“人员管理”：平台超管选公司后用新人员页，旧两页删除（Task 5b）。
3. 旧的按人功能权限接口 `GET|PUT /organizations/{org}/users/{uid}/function-permissions` 也删除（2026-11-24），用到它造数据的测试改用新的职责 / 个人调整方式造数据。
4. （2026-11-24）“只看大屏”仍要：(a) 加第 8 个职责“只看大屏”，给具体的人（手机号登录，只能看大屏、进不了后台，范围决定能看哪些基地）；(b) 办公室大屏幕用的专门账号，公司超管和场长（只能本基地）都能建，账号密码登录（管理员设），和普通人一样定期重新登录。另开第六期实施。

## 现状（研究结论，行号以 `claude/user-system-simplify` @ae010de 为准）
- **电脑会话**：存在 `iam.admin_sessions` 表里，这张表没有浏览器、IP、设备信息。
  - 三种登录方式都走 `issue_session()`（`src/huahai_iot_admin/api.py:657`）。
  - 扫码和短信两种登录先经过 `finish_login`（`phone_api.py:151`）。
  - 现有写法可以照抄：`admin_rpc.set_own_password_without_old`（`next/011:639-645`）退出其他会话时会保留当前会话。
  - 从农事侧退出电脑会话的写法见 `next/018`。
- **登录事件**：`iam.login_events` 表虽然存在，但没有任何代码写入。`iam.security_audit_events` 只存浏览器信息的摘要，无法显示成“哪台电脑”。所以这期新建一张表。
- **小程序会话**：存在 `farm.app_sessions` 表，12 小时过期，没有设备字段。
- **电脑端“我的账号”**：现在没有这个页面，只在 `admin-web/src/AdminTopbar.tsx:122-133` 有几个按钮。
- **小程序“我的”**：页面是 `miniprogram/pages/user/index`。“我的账号”一栏只有“手机号 [更换]”，还显示着“业务账号 {{userId}}”和“公司总管理员”。自定义底部标签栏不支持红点。
- **旧页面**：
  - `PermissionWorkspace`（人员高级设置）。里面有 `IamFunctionPermissions`（含“任命最高负责人”）和 `ManagedJoinRequests`，这两个只在这里用到。
  - `UserWorkspace` 和 `UserOnboarding`（后台登录账号、手机号邀请）。
  - `FarmWorkspace` 的“公司与成员”标签（`:953-978`）里有 `CompanyOwnerIdentity`（任命 / 撤销总管理员）和“纳入现有后台员工”。
  - 小程序 `pages/admin/tenant/set-admin` 是静态提示页，没有任何地方链接到它。
- **菜单**：定义在 `admin-web/src/AdminSidebar.tsx:16-36`，过滤逻辑在 `:66 / :144 / :228`。和 §7.2 的差别：
  - 菜单名是“公司管理”，应为“公司”；
  - 平台超管能看到“公司设置”；
  - `organizations` 不在平台专属里；
  - 仍有“旧版账号管理”。
- **下一个迁移编号**：020。

## Global Constraints
- 只在本机工作，不部署、不推送、不上传小程序。
- 每个任务用自己的工作目录和端口，不碰 55801 和 55811（55811 留给验收）。
- 迁移文件为 `sql/baseline/next/020_login_records.sql` 和 `rollback/020_login_records_down.sql`。SECURITY DEFINER 函数沿用 011–019 的约定：`SET search_path TO 'pg_catalog'`、REVOKE PUBLIC、最小授权，不授 BYPASSRLS。
- 界面全部中文，用词按 §7.5，不出现“后台账号、最高负责人、总管理员、IAM、编号（指人或账号的编号）、验证器、身份验证、操作编号”。业务单据的编号（报告编号、样本编号、设备编号等）不在此列。
- **不要过度测试**（仓库 CLAUDE.md）：只写、只跑证明主流程和安全的少量用例。审查子代理用 Sonnet，思考强度 high。
- 提交信息格式为 `type(scope): 中文描述`，结尾写 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## 规则（权威）
1. **登录记录**：电脑每次登录成功（扫码、短信、密码三种）写一条记录，内容包括：
   - 时间、方式；
   - 设备说明，例如“Chrome · Windows”（由服务端从浏览器信息解析，只存解析结果，不存原文）；
   - IP，显示时遮掩成 `112.96.*.*`；
   - 设备标记的摘要；
   - 对应的会话；
   - 是否新电脑。

   记录保留 90 天，写入时顺手删掉过期的。只记成功的登录，失败的照旧进安全审计表。
2. **怎么认“同一台电脑”**：用一个长期 Cookie 当设备标记。
   - 名字：安全模式下是 `__Host-huai_dev`，否则是 `huai_dev`，同 `huai_qr` 的写法。
   - 随机 32 字节，HttpOnly，SameSite=Lax，有效期 1 年；库里只存摘要。
   - 登录时没有这个 Cookie 就新发一个。
   - 这个人以前没有带同一摘要的记录，就算新电脑。
3. **新电脑提醒**：
   - 新电脑、并且不是扫码登录时，记为“未看过”。扫码时本人刚在手机上点过确认，不需要再提醒。
   - 小程序“我的”标签和“登录记录”一行显示红点。本人打开登录记录后清零。
   - 电脑上不弹提醒；不发微信推送，也不发短信（§12-12）。
4. **退出其他电脑**：
   - 在电脑上点：退出这个人的其他电脑会话，保留当前这台。
   - 在小程序上点：退出这个人的全部电脑会话。
   - 两处都不影响小程序自己的会话。
5. **小程序设置登录密码**（§7.4）：
   - 设置之前，如果这个人还没有电脑账号，先确保有（复用 `ensure_member_shadow_account`）。
   - 只对“手机号已验证、并且至少在一家公司在用”的人开放；密码至少 8 位。
   - 设好后退出这个人的全部电脑会话，与电脑上改密码时的做法一致。
6. **平台超管 admin**：电脑上也有“我的账号”页（登录记录、退出其他电脑、修改密码），因为没有手机号，不显示手机号一行。

## 接口（三端共用，权威；前端按此并行开发，demo 模式给假数据）
后台（前缀 `/api/iot/admin/v1`，需要登录）：
- `GET /me/logins` → `{data:{items:[{login_id, occurred_at, method:"QR"|"SMS"|"PASSWORD", device_label, ip_masked, is_new_device, is_current, active}]}}`，返回最近 30 天、最多 20 条，新的在前。`active` 表示这条记录对应的会话还没退出。
- `POST /auth/sessions/revoke-others`（带 CSRF）→ `{data:{revoked:<n>}}`。

小程序（前缀 `/api/iot/farm/v1`，小程序会话）：
- `GET /me` 的结果里加一个字段 `login_alert_count`，值为没看过的新电脑登录条数。
- `GET /me/logins` → `{data:{items:[…同上，但没有 is_current…]}}`，同时把未看过的条数清零。
- `POST /me/computers/sign-out` → `{data:{revoked:<n>}}`。
- `POST /me/password` `{password}` → `{data:{ok:true}}`。可能的错误：
  - 少于 8 位 → 422 `PASSWORD_TOO_SHORT`；
  - 没有验证手机号，或没有在用的公司 → 403 `PASSWORD_NOT_ALLOWED`。

---

### Task 1：后端——登录记录、退出其他电脑、小程序设密码（迁移 020）
**在哪做**：工作目录 `huahai-iot-p5-backend`，分支 `claude/p5-backend`，从 `claude/user-system-simplify` 分出。测试库复用容器 `huahai-user-system-p2`，端口 **55814**，先 reset，加载 001–020。

**改哪些文件**：
- 新建迁移 020：表 `iam.admin_login_records`，FORCE RLS；还有写入、查询、标记已看、退出会话的函数，以及给农事侧用的 SECURITY DEFINER 函数（经由 `business_users.linked_admin_user_id` 加 `iam.is_member_shadow_account`）。
- 改 `issue_session()` 及登录路由，让它们发设备 Cookie 并写记录。
- 新增 `src/huahai_iot_admin/login_records.py`，放后台两个接口。
- 新增 `src/huahai_iot_farm/login_records.py`，放小程序三个接口，外加 `/me` 里的 `login_alert_count`。
- 同步 `permission_routes.py` 和 nginx 示例。

**测试**：`tests/admin/test_login_records_postgres.py`，加上 farm 侧一个文件。

- [ ] 先写会失败的用例，只写下面这些：
  - 短信登录两次，用的设备 Cookie 不同：两条记录，都是新电脑，`login_alert_count=2`。
  - 用同一个 Cookie 再登录：不算新电脑。
  - 扫码登录：不计入提醒。
  - 小程序读一次登录记录后，提醒数清零。
  - 电脑上点“退出其他电脑”：其他会话失效，当前会话仍可用。
  - 小程序上点“退出其他电脑”：这个人的电脑会话全部失效。
  - A 读不到 B 的记录，也退不掉 B 的会话。
  - 小程序设密码后，可以用“手机号 + 密码”在电脑登录；没有在用公司的人设密码返回 403。
- [ ] 让这些用例失败、实现、通过；迁移在 55814 上往返执行一次（执行、回退、再执行）；只跑相关的测试。
- [ ] 提交：`feat(auth): 电脑登录记录与新电脑提醒、退出其他电脑（迁移 020）`。

### Task 2：后端——删除旧接口 + 后端文案
**在哪做**：工作目录 `huahai-iot-p5-legacy`，分支 `claude/p5-legacy`。测试库复用容器 `huahai-user-system-p3t4`，端口 **55813**。

**删除**：只被旧页面使用的接口：
- `function_permissions_api.py` 中的 `function-permissions`、`users/{id}/function-permissions`、`function-users`、`permission-owners[/{id}]`；
- `/users/phone-invitations`、`/users/onboard`；
- `/users/{id}/…` 下只被 UserWorkspace 调用的那些；
- 农事侧的 `PUT /members/{id}/company-owner`、`/members/from-admin`。

**要保留的**：`GET /users`（总览在用）；新人员页、公司设置、职责设置用到的全部接口。删之前先 grep 前端和小程序，确认没有别处调用。SQL 函数先留着，不写迁移。

**文案**：研究报告列出的后端提示语，例如 `function_permissions.py` 剩下的部分、`join_requests.py:114`、`managed_directory.py:11`、`member_preview.py:24/36`、`structure.py:70`、`alert_settings.py:309`、`company_owners.py`、`member_lifecycle.py:83`、`access_maintenance.py:20`、`farm/repository.py:1105`、`farm/api.py:400/914/2408`、`models.py:876`、`phone_api.py:310/334`，以及各处的“操作编号”。按 §7.5 改成人话：
- “最高负责人 / 总管理员”改为“公司超级管理员”；
- “后台账号”改为“电脑登录”；
- “操作编号无效”改为“请求已失效，请刷新后重试”；
- “请填写真实姓名”改为“请填写姓名”。

- [ ] 删除旧接口和它们的用例；如果有测试断言了旧文案，同步改掉；跑 `tests/admin -k "phone or login or member or owner"` 和 `tests/farm -k "member or join or owner"`，不能新增失败。
- [ ] 提交两次：`refactor(admin): 删除旧版账号管理接口`、`fix(copy): 后端提示语去掉技术词`。

### Task 3：管理后台——我的账号页
**在哪做**：工作目录 `huahai-iot-p5-web`，分支 `claude/p5-web`；`admin-web/node_modules` 软链接到主工作目录。

**做什么**：新建 `admin-web/src/account/MyAccount.tsx`，从顶栏头像菜单进入，替换 `AdminTopbar.tsx:122-133` 里分散的按钮。按 A 浅色风格，一页卡片，包括：
- 姓名；
- 手机号 [更换]：复用 PhoneChange；
- 登录密码 [设置 / 修改]：复用 SetPasswordDialog 或修改密码；
- 最近登录记录：列表，每行“时间 · 方式 · 设备 · IP”，当前这台标“本机”，新电脑标“新电脑”；
- [退出其他电脑]：这是危险操作，需要确认，确认框写明“其他电脑会立即退出登录”，完成后列表刷新。

平台超管不显示手机号一行。另外在 `src/api` 的 http 和 demo 两个实现里补上两个接口。

- [ ] 用例：
  - 列表能显示，当前这台标“本机”；
  - 点“退出其他电脑”、确认后调用接口并刷新列表；
  - 平台超管看不到手机号一行。

  `npm run typecheck`、相关的 `vitest` 通过。
- [ ] 提交：`feat(admin-web): 我的账号页（登录记录、退出其他电脑）`。

### Task 4：管理后台——删除旧页面、最终菜单、前端文案
**在哪做**：工作目录 `huahai-iot-p5-webclean`，分支 `claude/p5-webclean`。

**删除**：
- `PermissionWorkspace`、`IamFunctionPermissions`、`ManagedJoinRequests`、`UserWorkspace`、`UserOnboarding`；
- 只有这些页面才用的组件；
- 它们在 `App.tsx`、`access-local.tsx`、`test/accessMock.ts` 里的路由和预览；
- `FarmWorkspace` 中的“公司与成员”标签（`CompanyOwnerIdentity`、纳入现有后台员工）。

`MfaEnrollment` 和 ActionPermissions 里出现“验证器”的地方：确认界面上已经没有入口的，一并删掉。

**菜单**：按 §7.2 改：
- 菜单名“公司管理”改为“公司”；
- `organizations` 加入平台专属；
- 平台超管的“人员与公司”分组只有“公司 · 人员 · 职责设置”；
- 删掉“系统 → 旧版账号管理”。

**文案**：
- `FarmWorkspace` 的 terms map（`PERMISSION_OWNER`、公司总管理员）改为“公司超级管理员”；
- `CompanyMemberDirectory:53` 去掉“未关联/已关联后台账号”；
- `QualityReportWorkspace:168` 的“操作编号”改为“请求已失效，请刷新后重试”。

- [ ] 用例：只改 `AdminSidebar.test.tsx`，测平台超管、公司超管、场长三种人看到的菜单；删掉被删页面的测试。`npm run typecheck`、`npm test` 不能新增失败。
- [ ] 提交两次：`refactor(admin-web): 删除旧版账号管理页面与旧入口`、`feat(admin-web): 菜单按最终形态整理、去掉技术词`。

### Task 5：小程序——我的账号（登录记录、红点、退出其他电脑、设密码）+ 文案
**在哪做**：小程序工作目录 `huahai-iot-miniapp-user-system-20261123`，分支 `claude/mini-user-system-p1`。

**新建**：`pages/account/logins/index.*`，即登录记录页。列表样式同电脑端，不显示“本机”；底部按钮 [退出其他电脑]，点了要二次确认。

**新建**：`pages/account/password/index.*`，即设置登录密码页。输入密码两遍，至少 8 位；成功后提示“可以在电脑上用手机号 + 密码登录了”。

**改动**：
- `pages/user/index` 的“我的账号”一栏加两行：“登录记录”（有红点）和“登录密码 [设置]”。删掉“业务账号 {{userId}}”和“复制我的账号”。“公司总管理员”改为“公司超级管理员”。
- 自定义底部标签栏支持红点：`login_alert_count>0` 时“我的”显示红点。
- 删除 `pages/admin/tenant/set-admin` 页面，并从 app.json 去掉。
- 文案：`services/admin-auth.js:135/140`；bindPhone 和 people/add 的“真实姓名”改为“姓名”；`platform/companies` 的“公司名称或编号”改为“公司名称”；`platform/common.wxml` 的“原请求编号”；`platform/system/index.js:3` 的“后台账号”。

- [ ] 用例，各一条：
  - 红点在 `login_alert_count>0` 时出现；
  - 登录记录页调用 `GET /me/logins`；
  - “退出其他电脑”确认后调用 sign-out；
  - 设密码少于 8 位时不提交，8 位以上调用接口。

  `npm test` 不能新增失败。
- [ ] 提交两次：`feat(miniapp): 登录记录、新电脑红点、退出其他电脑、设置登录密码`、`fix(miniapp): 去掉技术词与旧提示页`。

### Task 6：合并、联调、本机验收与文档
- [ ] 把 p5-backend、p5-legacy、p5-web、p5-webclean 合入 `claude/user-system-simplify`。冲突主要会在 `api.py`、`App.tsx`、`AdminTopbar.tsx`，手工合并。
- [ ] 联调：55811 重置并加载 001–020，全量 `tests/farm`、`tests/admin`、admin-web 各跑一次，和第四期联调的基线比，不能新增失败。另外跑全仓 grep，确认界面字符串里没有上面那些技术词。
- [ ] 本机验收（Sonnet，思考强度 high），走 5 条：
  1. 两个浏览器分别用短信登录，小程序“我的”出现红点和 2 条记录；
  2. 电脑上点“退出其他电脑”后，另一个浏览器被退出；
  3. 小程序上点“退出其他电脑”后，所有浏览器都被退出；
  4. 在小程序设密码，然后在电脑用密码登录；
  5. 三种人看到的菜单各截一张图，旧页面的地址打不开；1440 和 390 两种宽度下各看一遍我的账号页和人员页。
- [ ] 写 `docs/plans/USER_SYSTEM_PHASE5_ACCEPTANCE_20261124.md`。在 `docs/DEPLOYMENT.md` 加 §10.11：020 迁移、设备 Cookie、被删接口清单，以及 nginx 要去掉 / 新增的路由。设计稿状态行写“五期全部本地完成”。
- [ ] 提交：`docs(user-system): 第五期本地验收与部署步骤`。

## 并行安排
```
后端     T1 ─────────┐
         T2 ─────────┤
管理后台 T3 ─────────┼── T6
         T4 ─────────┤
小程序   T5 ─────────┘
```
T1 到 T5 同时开工：前端按“接口”开发，用假数据，不等后端。T2 和 T4 只做删除和改字，跟 T1、T3 改的是不同的地方。合并时可能有少量冲突，到 T6 统一处理。

## 自查
- 设计稿第五期的范围都有对应任务：
  - 登录记录与新电脑提醒：T1 / T3 / T5；
  - 退出其他电脑：T1 / T3 / T5；
  - 旧页面下线：T2 / T4 / T5；
  - 菜单最终形态：T4；
  - 全量版面审计：T6（两种宽度，只看主要页面）。
- 不在本期做：生产环境删人和部署（等用户说上线时再做，删人名单必须先给用户确认）。
