# 用户系统简化第五期（收尾）本机验收记录（2026-11-24）

状态：**8 条走查全部通过（共 73 项检查通过、0 项失败：走查 62 项 + 安全旁证 11 项）；另记 6 条发现（均不挡主流程，F1 为旧接口没删净、其余为文案与小瑕疵），未修，待决；未部署。**
后续（2026-11-24，提交 88e9b98）：F2（我的账号手机号去掉 +86）、F3（短信账号的按钮改写“设置新密码”——`/me` 判断不了是否设过密码）、F4（“最高权限负责人”改“公司超级管理员”）、F6（登录记录标“已退出”）已修；F1、F5 仍未改。
对应设计：`docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.7 / §6.6 / §7.2 / §7.3 / §7.4 / §8；计划：`docs/plans/USER_SYSTEM_PHASE5_PLAN_20261124.md` Task 6 本机验收。
代码：平台 `claude/p5-integration` HEAD `a257a3a`（T1–T5 合并 + 联调修复）；小程序 `claude/mini-user-system-p1` `47ff66c`（验收开始时的 HEAD，用 `git archive` 取出快照跑；验收期间该分支又往前走了一个提交 `6120cf1`，不在本次范围）。

**没有验证的**：真实微信登录与真手机上的小程序（含微信开发者工具里点页面；小程序只跑了页面用例 + 用小程序里真实的页面 / 底栏 / `services/people.js` 代码接本机接口；“我的”页本身没有加载运行，只核对了红点的模板条件）、
真实短信下发与到达、生产库与生产数据、生产 Nginx 白名单（`/me/logins`、`/auth/sessions/revoke-others`、农事侧 `/me/logins`、`/me/computers/sign-out`、`/me/password` 的放行，以及被删接口要从白名单去掉）、
安全模式下的 `__Host-huai_dev` 设备 Cookie（本机是非安全模式，名字是 `huai_dev`；`__Host-` 前缀、Secure 属性没有测）、真实公网 IP 的遮掩显示（本机只有 127.0.0.1，显示 `127.0.*.*`；两台“电脑”是同一个 IP，不同的是设备 Cookie）、
真实浏览器的原始浏览器信息解析（浏览器上下文设成了普通 Chrome / macOS 的浏览器信息；Windows / 手机 / 微信内置浏览器等其他写法没测，无头 Chrome 自带的“HeadlessChrome”写法没测）、
迁移 020 的回退脚本（本次只跑了正向；联调做过）、多台电脑并发操作、admin-web 五宽度版面审计（本次只截了 1440 和 390）、
红点在微信开发者工具 / 真机里的实际样子（只验证“`login_alert_count>0` 才渲染”的条件与数值）。
本记录全部是本机测试库 + 本机进程 + 无头浏览器 / 接口调用的结果。

---

## 1. 环境（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 本机 Docker 容器 `huahai-user-system-p3fix`（127.0.0.1:55815）。`HUAI_TEST_PG_NAME=huahai-user-system-p3fix HUAI_TEST_PG_PORT=55815 scripts/dev/live_test_db.sh reset`（线上结构 + `next/001–020`）。测试库没有 IAM 角色 / 权限目录数据，按前几期同法补目录（`seed_reference.py`：从历史迁移里取顶层 INSERT 原样执行）、再补一条与迁移 013 完全相同的 `UPDATE iam.function_permission_catalog SET platform_only = true WHERE permission_code = ANY(['audit:read','audit:export','admin_job:read','admin_job:create'])`；参考账号 admin 同前几期。验收结束后库已再次 `reset`，回到“001–020、无验收数据”的干净状态。没有碰 55801 / 55811（也没有碰 55812–55814、55816）。 |
| 后端 | `.local/user-system-p5/local_api.py`（第四期同一份改了端口，不入库）：后台 + 农事（小程序）接口跑在 127.0.0.1:18975；短信发送改写本机文件、微信换码用假码 `local-openid-*`；数据库角色与生产相同（`huahai_admin_login` / `huahai_farm_runtime`）；手机号摘要密钥农事侧与后台侧**同一把**（第四期发现 F5）；验证器 `require_login_mfa=False`；另给 `create_admin_app` 传了 `qr_code_generator=lambda code: None`（扫码挑战返回文本二维码，让电脑登录页和测试能走扫码）。`PYTHONPATH=src`，Python 用 `huahai-iot-platform-user-system-20261123/.venv`。 |
| 后台网页 | `VITE_ADMIN_LOCAL_API=http://127.0.0.1:18975 npm run dev:api -- --host 127.0.0.1 --port 14305 --strictPort`（`admin-web/node_modules` 是软链接）。 |
| 浏览器 | playwright-core + 本机 Chrome 无头，每台“电脑”一个独立的浏览器上下文（各自 Cookie，含各自的设备 Cookie）；浏览器信息设为普通 Chrome / macOS；只放行 127.0.0.1 请求；1440×900，版面项另测 390×844。短信验证码登录走真实登录页（“短信验证码登录”），密码登录走“账号密码登录”，扫码登录走默认的“微信扫码登录”页。 |
| 小程序 | 取 `47ff66c` 快照（`mini-snap/`），用 Node 加载**小程序里真实的**`pages/account/logins`、`pages/account/password`、`custom-tab-bar`、`services/people.js`，只把 `services/farm` 换成指向本机农事接口的薄壳（Bearer 会话或平台超管的管理员 Cookie + CSRF）；页面里的 `wx.showModal` 用“点确定”的假实现。小程序自带用例 `node --test tests/account-logins-password.test.cjs tests/user-system.test.cjs tests/people-flow.test.cjs tests/platform-people-entry.test.cjs tests/bind-phone-page.test.cjs` → 40 / 40 通过。 |
| 短信额度 | 每次登录前清掉 `iam.phone_budgets` / `iam.phone_challenges`（仅本机验收库）。 |
| 造数 | **验收庚公司**（2 基地：东平 3 口塘 / 西平 2 口塘；用真实“开通公司”接口开，公司超管张庚 13900005500）、**验收辛公司**（给平台超管“选公司”用，只有公司超管李辛）。人员全部由张庚在小程序里用新“添加人员”接口添加，手机号由本人在小程序里验证后认领：东平场长庚 5501、5502、5503、5504、5505（每个验收流程用一个没登录过的新人，避免互相污染登录记录和红点计数）、东平养殖员庚 5511、已停用的养殖员庚 5512（添加后停用）、东平养殖员庚二 5513；另有“手机号已验证但没有任何公司”的 13900005599。 |

证据都在 `.local/user-system-p5/`（`.gitignore` 忽略，只留本机）：`results.json`、`results-routes.json`、`results-security.json`（逐项机器记录）、`evidence.jsonl`、`menus.json`、`corpus-*.json`（走查页面全文，供用词扫描）、`sim-miniapp-platform.json`（第 6 条请求序列）、`api.log`、`vite.log`、`shots/*.png`（22 张）；
脚本 `setup_p5.py`、`setup2.py`、`setup3.py`、`walk_a.mjs`（1–3）、`walk_b.mjs`（4）、`walk_c.mjs`（5 菜单与旧地址）、`walk_routes.py`（5 被删路由）、`walk_d.mjs`（6）、`walk_e.mjs`（7）、`probe_sec.py`（安全旁证）、`mini5.cjs`（小程序模拟壳）。

## 2. 逐条结果

### 1. 两台电脑短信登录同一个人 → 小程序红点与登录记录；扫码不计 — **PASS（8 / 8）**

（东平场长庚三 / 四，`walk_a.mjs`。）

- 两个浏览器上下文各自用“短信验证码登录”登录同一个人；两台各发到一个不同的设备 Cookie `huai_dev`（43 位）。
- 小程序 `GET /me`：`login_alert_count = 2`。真实底栏组件 `refreshAlert` 读到 `loginAlertCount = 2`；“我的”页“登录记录”行与底栏“我的”的模板都只在 `loginAlertCount>0` 时渲染红点。
- 小程序“登录记录”页（真实页面）`onShow` → `GET /me/logins` 列出 **2 条**：方式“短信”、设备 **“Chrome · macOS”**、IP **`127.0.*.*`**（遮掩）、“新电脑”、仍有效。
- 打开登录记录后 `login_alert_count` → **0**。
- 第三台电脑走登录页默认的扫码：电脑建挑战（开发模式 React StrictMode 会建两个挑战，取最后一个），小程序 `scan` + `confirm` 均 200，电脑轮询后进入后台；`login_alert_count` **仍为 0**（扫码不加入提醒）。登录记录里这条显示“扫码”并标“新电脑”。

### 2. 电脑“我的账号” + 退出其他电脑 — **PASS（9 / 9，含平台超管一项）**

- 顶栏“我的账号”按钮（旁边是姓名、“退出”）→ 弹窗：姓名“东平场长庚四”、手机号（遮掩）+ [更换手机号]、登录密码 + [设置]、“最近登录记录 · 最近 30 天，最多显示 20 条”、红色 [退出其他电脑]、3 条记录（1 扫码 + 2 短信）：当前这台标“本机”，每条都标“新电脑”（`shots/a-02`）。
- 点 [退出其他电脑] 弹出确认框，文字含“**其他电脑会立即退出登录**”，按钮“取消 / 确认退出”（`a-03`）。确认后列表刷新并出现绿字“已退出其他 2 台电脑”（`a-04`）。
- 另一台（短信登录）和扫码登录的那台：下一次请求 `GET /me` 都是 **401**，页面刷新后回到登录页；**当前这台仍在线**（`GET /me` 200）；小程序会话不受影响（`GET /me` 200）。
- 平台超管（admin）“我的账号”（`c-04`）：有姓名、登录密码 [修改]、登录记录与 [退出其他电脑]，**没有手机号行**。

### 3. 小程序退出其他电脑 — **PASS（4 / 4）**

同一个人三台电脑同时在线（`GET /me` 全 200）→ 小程序“登录记录”页（真实页面）点 [退出其他电脑]：确认框 → `POST /me/computers/sign-out` → 刷新，有效会话 3 → 0（页面里全部记录变“已退出”）。三台浏览器全部 **401** 并回到登录页；小程序会话仍可用。

### 4. 小程序设置登录密码 → 电脑手机号 + 密码登录；无在用公司 403 — **PASS（9 / 9）**

（东平养殖员庚二，`walk_b.mjs`；这个人从没登录过电脑，也就是还没有电脑账号。）

- 小程序“设置登录密码”页（真实页面）：7 位 → 不提交、提示“密码至少 8 位”；两次不一致 → 不提交；8 位以上一致 → `POST /me/password` 一次，页面显示“密码已设好”。
- 电脑登录页“账号密码登录”，账号填手机号 11 位 + 刚设的密码 → 进入后台（`b-01`）；登录记录里出现方式“密码”的一条（小程序登录记录页 `密码`、电脑弹窗 `密码 · Chrome · macOS · 127.0.*.*`）。
- 三种“不能设密码”的人，接口都是 **403 `PASSWORD_NOT_ALLOWED`**，真实设密码页提示“请先验证手机号并加入公司”：手机号已验证但没有任何公司（13900005599）、已停用的成员（5512）、手机号没有验证的微信新用户。没有公司的人用该密码登录电脑 → 401。
- 说明：电脑“我的账号”里这个人的“登录密码”按钮设完密码后仍写“设置”（见发现 F3，不是缺陷，是标签含义）。

### 5. 菜单、旧地址、被删路由 — **PASS（13 / 13）**

**菜单**（`menus.json`，`shots/c-01`、`c-02`、`c-05`、`c-07`，1440×900，“人员与公司”展开）：

| 谁 | “人员与公司”分组里的项 | “系统”分组 |
|---|---|---|
| 平台超管（admin） | 公司 · 人员 · 职责设置 | 系统健康 · 系统安全事件 · 系统审计 · 备份恢复与外部对接（**没有“旧版账号管理”**） |
| 公司超管（张庚） | 人员 · 公司设置 | 折叠，里面没有旧项 |
| 场长（东平场长庚） | 人员 | 没有“系统”分组 |

**旧地址**：`/?workspace=permissions`、`/?workspace=identity`（平台超管、公司超管各一次；平台超管另试了 `users`、`onboarding`）全部落到“运营总览”（标题与菜单高亮都是运营总览，没有“人员高级设置 / 后台登录账号”页，截图 `c-03-*`、`c-06-*`；地址栏参数保留但内容是运营总览）。

**被删的后端路由**（`walk_routes.py`，平台超管 Cookie + CSRF + Idempotency-Key，16 条全部 404 或 405，没有一条 401 / 403 / 422 / 2xx）：
`POST /users/onboard` 404、`POST /users/phone-invitations` 404、`POST /users` 405、`GET|PATCH /users/{id}` 404、`POST /users/{id}/roles|access-changes|revoke-sessions` 404、`GET /users/{id}/command-results/x` 404、`GET /function-permissions` 404、`GET /organizations/{id}/function-users` 404、`GET|PUT /organizations/{id}/permission-owners[/…]` 404、农事侧 `POST …/members/from-admin` 405、`GET|PUT …/members/{id}/company-owner` 404。
保留的 `GET /users`、`/me`、`/me/logins`、`/organizations` 仍 200。
（注意：按计划应删的“`organizations/{id}/users/{id}/function-permissions`”这一对读写接口**还在**，见发现 F1。）

### 6. 小程序平台超管：平台管理 → 人员 → 选公司 → 该公司人员名单 — **PASS（12 / 12）**

（请求序列模拟，`walk_d.mjs` → `sim-miniapp-platform.json`；管理员 Cookie + CSRF，页面用的真实 `services/people.js`。）
序列：`GET /admin/me`、`GET /farm/me` → `GET /admin/organizations?limit=30`（列出公司，含验收庚 / 辛公司）→ `POST /farm/auth/company-context`（`token_type=IAM_COOKIE`、无 access_token）→ `GET /bootstrap` → `GET …/me/member-authority`、`…/members?limit=30`、`…/join-requests?status=PENDING`、`…/stations`、`…/units` → `GET …/members/{id}`，全 200。
- `member-authority` = 平台超管进入公司后是公司超管级（`SUPER_ADMIN`、全公司，可分配含“公司超级管理员”在内的 7 种职责）。
- 名单只有验收庚公司的 9 个人（公司超级管理员 / 场长 / 养殖员 / 已停用）；手机号遮掩成 `139****5500`（不带 +86）。基地东平 / 西平；点开一个人能读资料。
- 换进验收辛公司，名单只有李辛，没有庚公司的人。
- 旧“人员与权限”两页（`platform/people`、`platform/person`）目录不存在、`app.json` 没注册；平台首页“人员”入口是 `/platform/companies/index?next=people`，选公司后跳 `/people/list/index`。

### 7. 版面（我的账号弹窗、人员页，1440 与 390）— **PASS（6 / 6，只记明显破损；细节见发现 F5）**

`shots/e-1440-account`、`e-1440-people`、`e-390-account`、`e-390-people`（公司超管）。
- 1440：弹窗居中 640 px 宽，内容完整；人员页表格 6 列完整、顶部四个筛选一行。
- 390：弹窗宽 358（左右各留 16），全部内容可见，登录记录改成两行（时间 + 标签 / 设备 + IP），[退出其他电脑] 在标题下方；人员页能打开，筛选竖排，没有整页横向溢出（`scrollWidth` = 390）。表格被截断，见 F5。

### 8. 用词 — **PASS（1 / 1）**

扫描本次走过的 21 页 / 弹窗的页面全文（二维码登录页、我的账号弹窗各版本、退出确认框、三种人的菜单、旧地址落地页、人员页 1440 / 390、密码登录后首页等，`corpus-*.json`）：**没有“后台账号 / 最高负责人 / 总管理员 / 验证器 / 操作编号 / 身份验证 / IAM / 业务账号”**；小程序走过的页面源码（`pages/account/*`、`pages/user`、`people/*`、`platform/*`）同样没有这些词，“我的”页已无“业务账号”和“复制我的账号”。
（相近但不在清单里的“最高权限负责人”还残留在个别提示里，见发现 F4。）

### 安全旁证（`probe_sec.py`，11 / 11）

- A 的电脑登录记录与 B 的没有交集；小程序里 A 读到的也不含 B 的。
- A 在电脑上 / 小程序里点“退出其他电脑”，B 的电脑会话和小程序会话都不受影响。
- 未登录读 `GET /me/logins` → 401；`POST /auth/sessions/revoke-others` 不带 CSRF → 403 `CSRF_REQUIRED`，没有退出任何会话。
- 电脑会话 Cookie 不能当小程序会话用：农事侧 `GET /me/logins` → 403（`CSRF_REQUIRED`，被拒）、`POST /me/password` → 401。
- 设备 Cookie：登录响应 `Set-Cookie: huai_dev=…; HttpOnly; Max-Age=31536000; Path=/; SameSite=lax`。
- 库里 `iam.admin_login_records` 的列是 `login_id, user_id, session_id, occurred_at, method, device_label, ip, device_hash, is_new_device, alert_unseen`：没有浏览器原文列，原文里的标记串（`SECRETUA-123`）不在表里，`device_hash` 不等于 Cookie 原值；设备说明只有解析结果（`Chrome · macOS`，非浏览器客户端为`未知设备`）。

## 3. 发现

| 编号 | 级别 | 内容 | 处理 |
|---|---|---|---|
| F1 | 中低（旧接口没删净） | 计划 Task 2 要删的“`users/{id}/function-permissions`”这一对接口还在：`GET|PUT /api/iot/admin/v1/organizations/{organization_id}/users/{user_id}/function-permissions`（`src/huahai_iot_admin/function_permissions_api.py:92` 读、`:98` 写，`permission_routes.py:32` 仍有对应的路径判断），部署用 Nginx 示例也仍放行（`deploy/farm/nginx-farm-route-map.conf.example:274`、`:296`）。`admin-web/src`、小程序里没有任何调用（只有测试替身 `src/test/accessMock.ts:84`）。按设计这是旧“人员高级设置”专用的个人功能授权写接口，留着等于旧入口的后门仍在服务端；本次没有用有权限的账号实际调用，只是读代码与路由列表确认存在。 | 未改。建议确认是否确属应删，若是随下一次提交删掉并同步 Nginx 示例；否则在计划里写明保留原因 |
| F2 | 低 | 电脑“我的账号”弹窗手机号显示成 `+86139****5504`，而电脑人员页、小程序（`47ff66c` 已去掉 +86）都是 `139****5504`。来源：`admin-web/src/account/MyAccount.tsx:54` 把 `GET /me` 的 `phone_masked`（`admin_rpc.my_phone_masked`，`src/huahai_iot_admin/api.py:1582`）原样显示。与第四期 F3 同类。 | 未改，建议前端去掉 `+86` |
| F3 | 低 | 电脑“登录密码”按钮的写法由 `passwordSettable`（账号是短信账号）决定（`MyAccount.tsx:77`，`api.py:1580` 的 `password_settable`），所以手机号成员即使已设过密码也一直写“设置”，只有平台超管写“修改”；计划写的是 [设置 / 修改]，按“有没有设过密码”理解的话这里对不上。功能上点进去都能设新密码。 | 未改，属体验；若要按有没有设过显示，需要后端多回一个字段 |
| F4 | 低（用词） | “最高权限负责人”仍在个别提示里，不在计划列的禁词原文里所以扫描通过，但就是同一个旧概念，计划要改成“公司超级管理员”：`admin-web/src/App.tsx:827`（账号没有后台 / 大屏权限时整页只有一句“……请联系公司最高权限负责人”；我在把测试库目录配错时撞到过这页，正常造数下没有出现）、`src/huahai_iot_farm/member_access.py:102` 与 `src/huahai_iot_farm/api.py:964`（“仅本公司最高权限负责人可管理成员功能权限”，403 提示）、`member_access.py:118`。 | 未改 |
| F5 | 低 | 390 宽时电脑人员页表格比屏幕宽：“职责”列被截成“公司超级…”，“范围 / 微信 / 状态”要在表格里横向滚动才看得到（整页没有横向溢出）。能用，但手机宽度下首屏看不到完整一行。 | 未改，计划本身只要求不明显破损 |
| F6 | 低 | 电脑“我的账号”登录记录退出其他电脑后，被退出的那些行没有任何标记（接口有 `active:false`，`MyAccount.tsx` 没用；小程序登录记录页有“已退出”标签）。只有列表上方一句“已退出其他 N 台电脑”。 | 未改 |

另：农事侧用电脑会话 Cookie 读 `GET /me/logins` 时返回的是 403 `CSRF_REQUIRED`（而不是 401）——都是拒绝，不构成问题，只是原因码不直观。

## 4. 回归与自动化

- 小程序页面用例：5 个文件 40 / 40 通过（上面“小程序”行）。
- 本次没有跑平台 / admin-web 全量（联调已跑过）；没有改任何代码，只写文档；没有 `fix(...)` 提交（发现均未修）。

## 5. 本次提交

只有本文。
