# 用户系统简化第一期 本机验收记录（2026-11-23）

状态：**本机验收 8/8 通过（其中第 3、6 条先发现两处后台界面缺陷，已修复并复验）；未部署。**
对应设计：`docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §8 第一期验收 1–8；实施计划：`docs/plans/USER_SYSTEM_PHASE1_PLAN_20261123.md`；
部署与回退步骤：`docs/DEPLOYMENT.md` §10.7。
代码：平台 `claude/user-system-simplify`（验收时 HEAD 见文末“提交”），小程序 `claude/mini-user-system-p1` 3eb2e59（本次未改）。

**没有验证的（须另行验收）**：真实微信登录（`code` 换 `openid`）、真实短信下发与到达、真手机上的小程序（含微信开发者工具官方编译、
体验版 / 提审）、生产数据（含公司负责人、yongxing、admin 的真实记录）、生产 Nginx 白名单、多台电脑并发。本记录全部是本机测试库 +
本机进程 + 无头浏览器 / 接口模拟的结果。

---

## 1. 环境（全部本机，只用回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 本机 Docker 容器 `huahai-user-system-pg16`（127.0.0.1:55811）。`HUAI_TEST_PG_NAME=huahai-user-system-pg16 HUAI_TEST_PG_PORT=55811 scripts/dev/live_test_db.sh reset`：线上结构 + `user_system_20261115` + `next/001–012`，库 `huahai_farm_local_20261015`。另在同一容器建对照库 `huahai_farm_pre_p1_20261123`（同样的线上结构 + `next/001–009`，**不含 010–012**），用于第 8 条“改动前”对照。没有连接任何服务器。 |
| 后端 | 本机启动脚本 `.local/user-system-p1/local_api.py`（不入库）：仿照 `scripts/farm/run_local.py --admin` 与生产工厂 `create_production_admin_app`，在一个进程里装后台接口 + 农事（小程序）接口；`AdminSettings(require_login_mfa=False)`、`FunctionPermissionService(require_mfa=False)`、`PhoneIamService(require_mfa=False)` 与生产一致；短信发送换成“写入本机文件 `sms-outbox.jsonl`”（后台短信与小程序绑定手机号各一个通道，不发真实短信）；微信换码换成测试里同样的假换码（`code` 形如 `local-openid-*` 时 `openid=code`）。数据库角色与生产相同：后台用 `huahai_admin_login`，农事用 `huahai_farm_runtime`（不绕过行级策略）。新代码跑在 127.0.0.1:18942；改动前代码（`git archive 23f8fd8 src`）跑在 127.0.0.1:18943、连对照库。 |
| 后台网页 | `cd admin-web && VITE_ADMIN_LOCAL_API=http://127.0.0.1:18942 npm run dev:api -- --host 127.0.0.1 --port 14191 --strictPort`（api 模式，同源代理到本机后端）。 |
| 浏览器 | playwright-core（本机 npx 缓存）+ 本机 Chrome 无头，脚本 `.local/user-system-p1/s*.mjs`；每个场景用全新浏览器资料目录；截图在 `.local/user-system-p1/shots/`。 |
| 小程序 | 用与小程序页面相同的请求序列直接调接口（`.local/user-system-p1/mp_item2.py`、`probe_reference.py`），另跑小程序页面用例（见 §4）。 |
| 造数 | `.local/user-system-p1/seed_reference.py`（两个库各跑一次，固定 UUID，结果完全相同），见 §2。 |

证据都在 `.local/user-system-p1/`（已被 `.gitignore` 忽略，只留本机）：`shots/*.png`、`evidence-db.log`（只读查询结果）、
`probe-pre.json` / `probe-new.json` / `probe-diff.txt`、`mp-item2.json` / `mp-item2-claim-console.txt`、`seen-*.json`（每步页面文字）、`api-*.log`、`item5-scan.txt`。

## 2. 参考账号造数（与生产同形，数据是本机造的）

测试库只有表结构、没有任何角色 / 权限目录数据，所以先按历史迁移补目录：把 `sql/postgresql/migrations/004、006、009、011、012`、
`screens/001`、`permissions/001`、`farm/092` 里顶层的 `INSERT INTO iam.roles / iam.permissions / iam.role_permissions /
iam.function_permission_catalog` 原样执行（得到 9 个角色、52 个权限、205 条角色权限、55 条功能权限目录）。然后：

| 账号 | 造法 |
|---|---|
| 公司 | `华海公司`（1 个基地 `华海一号基地`）、`阳江永兴水产`（`永兴一号基地`、`永兴二号基地`），均 ACTIVE。 |
| admin | `iam.admin_users`：登录名 `admin`、ACTIVE、`mfa_status=ENROLLED`，并有已确认的验证器凭据（`iam.admin_mfa_credentials`）；角色 `PLATFORM_SUPER_ADMIN`；无公司范围。另有一条关联的农事人员（`linked_admin_user_id=admin`，后台第一次进农事时系统本来也会建这一条）。 |
| yongxing | `iam.admin_users`：登录名 `yongxing`、ACTIVE、未登记验证器、`station_scope_restricted=true`；角色 `VIEWER`；公司范围 `阳江永兴水产`，基地范围只有 `永兴一号基地`。 |
| 公司负责人 | 只在小程序侧：`farm.business_users`（姓名同生产，业务 ID 用与生产相同的 `5738d56a-…`，`linked_admin_user_id=NULL`，`phone=NULL`）+ 1 个微信身份 + `华海公司` 成员（`MANAGER` / `SCOPED`）+ 农事侧负责人任命 `farm.company_permission_owners`（ACTIVE，版本 1，由 admin 的农事人员任命）；没有后台账号。 |

口令和密钥只在本机 `reference-accounts.json`（0600）。

## 3. 逐条结果

### 1. 平台填三项一次提交，公司即为在用状态，无需其他步骤 — **PASS**

- 做了什么：admin 账号密码登录 → 人员与公司 → 公司管理 → [开通公司]，填“验收甲公司 / 张验收 / 13900001111”→ [开通]。
- 看到：抽屉换成完成卡片“验收甲公司 已开通 · 超级管理员 张验收 139****1111”，有 [进入这家公司] [继续开通下一家]；名单里新行
  “验收甲公司 · 张验收 · 1 人 / 0 个基地 · 接受申请 · 已启用”。数据库：公司 ACTIVE、加入申请已开放；按手机号建了一个农事人员
  （带手机号）、一个影子后台账号（登录名 `sms_<64 位十六进制>`、ACTIVE、未登记验证器）、本公司成员 `COMPANY_ADMIN / ALL_COMPANY / ACTIVE`、
  iam 侧负责人 ACTIVE。没有任何“启用公司 / 建基地 / 邀请确认”之类的后续步骤。
- 证据：`shots/10-companies-before.png`、`11-open-company-filled.png`、`12-open-company-done.png`、`13-companies-after-open.png`；
  `evidence-db.log`“item1”。

### 2. 该手机号在小程序微信登录并验证后，直接进入公司，是公司超级管理员，可审批申请、改别人的职责和塘 — **PASS**

- 做了什么（按小程序 3eb2e59 页面发的同一串请求）：新微信 `POST /auth/wechat` → `GET /me/phone`（未绑）→ `POST /me/phone/codes`
  （13900001111）→ 从本机短信文件取码 → `POST /me/phone` → 用返回的 `data.session` → `GET /me/companies` → 只有一家，
  `POST /auth/company-context` → `GET /organizations/{甲}/bootstrap`。再让另一个新微信（王申请，先绑 13900003333）申请加入；
  张验收 `GET …/join-requests` → 审批通过（养殖员）→ `POST …/members/{王申请}/configuration` 改为场长（MANAGER）、只管“甲1号塘”。
- 看到：认领前是空白记录“新用户”、没有公司；验证后返回 `claimed_user_id` = 开通时建的张验收、带新会话；旧令牌随即 401；
  新令牌 `/me` 为“张验收”；`/me/companies` 只有“验收甲公司 · COMPANY_ADMIN · ALL_COMPANY”；bootstrap 里 `is_company_permission_owner=true`、
  有 `members.join_review`、`members.permission_manage` 等。审批 200，王申请成为 FARMER；改职责和塘 200，读回 MANAGER / SCOPED、1 处范围。
  再次用同一个微信登录直接就是张验收（第二次运行 `mp-item2.json` 开头）。数据库：空白记录已 DISABLED、手机号置空，
  `farm.person_claim_events` 记一行 CLAIM（移动 1 个微信身份）。
- “直接进入”这一步的页面逻辑（只有一家公司时自动选中进入、认领失败回退登录页）由小程序页面用例覆盖：
  `node --test tests/{bind-phone-page,login-auto-enter,platform-companies-open,user-system}.test.cjs` → 43 / 43 通过。
- 证据：`mp-item2-claim-console.txt`（认领那一段）、`mp-item2.json`（续跑全程）、`evidence-db.log`“item2/3”。

### 3. 同一手机号在电脑用短信验证码登录，是同一个人；人员名单里只有一条 — **PASS（修复后）**

- 做了什么：无头浏览器打开后台登录页，输入 13900001111 → [获取短信验证码] → 先故意输错一次 → 再输本机短信文件里的码 → [验证并进入] → 人员。
- **第一次发现缺陷（FAIL）**：短信登录成功后落到“华海AI农业物联网 · 基地大屏目录”，只显示“访问权限已变化或资源不可用，展示内容已清除”，
  进不了后台（当时的截图与页面文字已被复验覆盖，未另存；现象可由 `e02eb16` 的新用例在修复前复现：RED 1 failed）。根因：`PhoneLogin` 登录成功只把 user_id / 姓名 / 角色交给页面，
  丢了服务端返回的 `function_access`；公司超级管理员的影子账号角色是 `VIEWER`，页面按角色兜底判成“只看大屏”。
  修复提交 `e02eb16`（短信登录与账号密码登录用同一转换 `adoptLoginUser`，带上功能权限与农事开关）+ 用例。
- 复验看到：输错码提示“验证码不正确，请重试”；正确后进入后台“公司：验收甲公司 · 张验收”，顶栏有“设置登录密码”；
  人员页“成员（2）”：张验收一条、王申请一条，没有重复的张验收。数据库：带这个手机号的人只有 1 个，影子账号关联的就是这个人，
  微信身份也挂在这个人上。
- 证据：`shots/20-sms-code-requested.png`、`21-sms-wrong-code.png`、`22-sms-login-entered.png`、`23-people-list.png`；`api-B.log`；
  `evidence-db.log`“item2/3”。

### 4. 设密码后可用手机号 + 密码登录 — **PASS**

- 做了什么：接第 3 条，[设置登录密码] → 新密码两次 → [设置密码]；[退出] → [账号密码登录]，账号填 13900001111、填新密码 → 登录。
- 看到：轻提示“登录密码已设置，可以用手机号 + 密码登录；其他电脑上的登录已退出”，本页仍保持登录；退出后用手机号 + 密码直接进入后台
  “公司：验收甲公司 · 张验收”，没有验证码步骤。
- 证据：`shots/24-set-password-dialog.png`、`25-set-password-done.png`、`26-phone-password-form.png`、`27-phone-password-entered.png`。

### 5. 全程没有出现验证器 — **PASS**

- 做了什么：本次所有浏览器步骤（admin 开通、加超管、停用 / 改职责、张验收短信登录 / 设密码 / 手机号密码登录、李第二短信登录、
  打开顶栏“绑定/更换手机号”面板、yongxing 登录）每一步都留了页面文字快照，逐个扫描。
- 看到：27 个快照里“验证器 / 身份验证器 / 二次验证 / 恢复码 / 最高负责人 / 编号”都没有出现；小程序接口模拟的返回里也没有“验证器”。
  admin 已登记验证器，账号密码登录也没有验证码一步。顶栏“绑定/更换手机号”面板已不再显示“身份验证器验证码”一栏
  （本期文字修复 `9bf1d2a`：该栏只在服务端返回 `MFA_CODE_REQUIRED` 后出现，标签“六位动态验证码”；非验证码类原因给中性提示）。
- 证据：`item5-scan.txt`、`seen-*.json`、`shots/51-phone-change-panel.png`。

### 6. 给已有公司再加一位超级管理员成功；移除最后一位被拒绝 — **PASS（修复后）**

- 加一位：公司管理 → 华海公司（已有公司负责人）[超级管理员] → [添加超级管理员]“李第二 / 13900002222”→ [添加]。看到“李第二 已添加为超级管理员”，
  名单变为“公司负责人 · 微信已绑定”“李第二 · 139****2222 · 未登录过”，公司行显示“公司负责人 等 2 位”。公司负责人的记录不变（见第 8 条）。
- 移除最后一位：以平台身份进“人员”，选验收甲公司（只有张验收一位超管），在张验收一行点 [停用]；再点 [改职责和塘] 把职责改成养殖员 → [保存]。
  服务端两次都返回 409 `LAST_SUPER_ADMIN`，数据未变。
- **第一次发现缺陷（FAIL）**：行内 [停用] 被拒绝后页面上什么都不显示（错误只写进抽屉里的提示位，抽屉没打开），看起来像点了没反应。
  修复提交 `a084dbc`（抽屉未打开时在名单上方显示同一条说明）+ 用例。
- 复验看到：停用后名单上方显示“公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作”；改职责在抽屉里显示同一句。
- 证据：`shots/30-huahai-super-admins-before.png`、`31-add-super-admin-filled.png`、`32-add-super-admin-done.png`、`33-huahai-super-admins-after.png`、
  `40-jia-people-as-platform.png`、`42-stop-last-super-admin-rejected.png`、`43-demote-last-super-admin-form.png`、`44-demote-last-super-admin-rejected.png`；
  `api-C.log`、`api-D.log`；`evidence-db.log`“item6/7”。

### 7. 手机号已属于别家公司的人时，复用同一个人 — **PASS**

- 做了什么：用李第二的手机号（已是华海公司超管）开通“验收乙公司 / 李第二 / 13900002222”。随后李第二在电脑短信登录。
- 看到：开通成功；数据库里带 13900002222 的人只有 1 个、影子账号只有 1 个；这个人在华海公司和验收乙公司各有一条 `COMPANY_ADMIN` 成员、
  两家 iam 负责人都 ACTIVE。短信登录直接进入后台（落在“公司：华海公司”；切换到验收乙公司本次未在界面上操作）。
- 证据：`shots/34-open-second-company-same-phone.png`、`35-companies-after-second.png`、`50-li-two-companies-sms-login.png`；`evidence-db.log`“item6/7”。

### 8. admin、公司负责人、yongxing 的登录和权限与改动前一致；旧版小程序可继续使用 — **PASS**

- 做了什么：两个库造完全相同的参考账号后，用同一个脚本 `probe_reference.py` 分别对“改动前代码 + 改动前库（18943）”和
  “改动后代码 + 改动后库（18942）”走同一串接口，共 41 步：
  - admin / yongxing：账号密码登录、`/me`、`/organizations`、`/stations`、`/users`、`/roles`、`/function-permissions`、`/resource-options/stations`、
    三个基地详情、农事 `/me`、`/me/companies`、`/auth/company-context`、公司 bootstrap（yongxing 另试华海公司）。
  - 公司负责人按小程序 0.4.2-rc 的调用方式（Bearer）：`POST /auth/wechat` → `/me` → `/me/phone` → `/me/companies` → `/me/join-requests` →
    `POST /auth/company-context` → `/organizations/{华海}/bootstrap` → 别家公司 bootstrap → `/me/managed-members` → `/me/managed-join-requests`。
  比较时去掉令牌 / 时间等易变字段，路由权限表按集合比。
- 看到（`probe-diff.txt`）：37 步完全一致（状态码与内容），公司负责人 10 步全部一致（只有随机生成的成员行 ID 不同）——仍是“华海公司 · MANAGER · SCOPED”、
  bootstrap `is_company_permission_owner=true`、权限清单相同、别家公司 403、`/me/phone` 仍提示待绑定。yongxing 仍是 VIEWER、只能看永兴一号基地
  （其他基地 404、人员 / 角色 / 功能权限 403、农事接口 403）。admin 仍是平台超管、全部 200。不同的 4 步都是**只加不改**：
  `/auth/login` 与 `/me` 的路由权限表多了本期 3 条新路由（`POST /organizations/open`、`GET/POST /organizations/{id}/super-admins`），
  `/me` 多了 `password_settable:false`（两人都是普通登录名账号，不能走“设置登录密码”）。浏览器里 admin 账号密码登录无验证码一步
  （`shots/02-admin-after-login.png`），yongxing 登录直接到永兴一号基地（`shots/52-yongxing-login.png`）。
  数据库：公司负责人在整个验收过程中（包括华海公司加了李第二之后）未关联后台账号、无手机号、1 个微信身份、负责人任命 ACTIVE 版本 1、成员 MANAGER / SCOPED 不变。
- 旧版小程序：上面公司负责人一段就是 0.4.2-rc 的调用方式；另外第 2 条里认领后旧令牌 401、同一微信重新登录即落到被认领的人，
  旧版小程序不认 `data.session` 也能按“重新登录”继续用。
- 证据：`probe-pre.json`、`probe-new.json`、`probe-diff.txt`、`diff_probe.py`；`evidence-db.log`“item6 公司负责人”。

## 4. 回归

| 范围 | 改动前（ea62d52） | 改动后（本期 HEAD） |
|---|---|---|
| 后端全量 `PYTHONPATH=src:. .venv/bin/pytest tests -q -p no:cacheprovider -rfE --continue-on-collection-errors`（每次先 reset 库） | 66 failed, 6509 passed, 1033 skipped, 54 errors | 66 failed, 6510 passed（+1 新用例）, 1033 skipped, 54 errors；120 条失败 / 错误逐条相同（库状态 / 部署资产 / 缺依赖等既有问题） |
| admin-web `npm test` | 12 failed（CommandScreen.aeration 3、FarmManagementDisplay 1、FarmOperationFlows 2、FarmWorkspace.owner-label 1、ScreenDisabledEntries 5；在 ea62d52 上以 demo 模式单跑这 5 个文件得到同样 12 条） | 12 failed / 2865 passed（220 文件），失败用例逐条相同；新增与改动的用例（PhoneLogin、PhoneChange、phoneErrors、peopleBoard）全部通过 |
| admin-web `npm run typecheck` | — | 通过 |
| admin-web `VITE_ADMIN_MODE=api npm run build` | — | 通过（含 CSS 顺序检查；不带模式变量时脚本按设计拒绝构建） |
| 旧代码 + 已执行 010–012 的库（迁移先于切代码的窗口） | — | 第 8 条同一串 41 步与改动前逐条一致（`probe-diff-old-on-new.txt`）；012 窗口内旧代码绑定“已属于别人”的手机号返回 409 `VERSION_CONFLICT`、数据不变（`evidence-db.log` 末条），部署文档已要求 012 紧挨切代码 |
| 小程序 `npm test`（miniprogram/） | f3bb08f：334 tests，270 pass，64 fail | 3eb2e59：334 / 270 / 64，失败用例逐条相同 |
| 小程序本期用例 `node --test tests/{bind-phone-page,login-auto-enter,platform-companies-open,user-system}.test.cjs` | — | 43 / 43 通过 |
| 小程序 `npm run check` | `pages/reports/index.wxml missing handler reload`（基线已有） | 同一条，未新增 |
| 微信开发者工具官方编译 | — | **未运行**：命令行工具可用且已登录，但它能做的“编译”只有 `preview` / `upload` / `auto-preview`，都会把代码包传到微信服务器，按要求不做；`islogin` 之后已 `quit` 关掉工具。 |

## 5. 本次修复

| 提交 | 内容 |
|---|---|
| `9bf1d2a` | fix(ui)：去掉剩余“验证器 / 最高负责人”文字，非验证码错误给中性提示（控制方裁定的三处文字修复：PhoneChange、phoneErrors、reset_access 说明） |
| `e02eb16` | fix(admin-web)：短信登录带上功能权限，公司超级管理员进后台而不是大屏目录（第 3 条发现） |
| `a084dbc` | fix(admin-web)：人员页停用被拒绝时在页面上说明原因（第 6 条发现） |

## 6. 观察到但不属于第一期验收的问题（记录，未改）

1. 人员页对张验收显示“未留手机号 · 电脑后台账号登录”，实际此人有手机号也绑了微信；职责标签仍是旧叫法（“公司负责人 / 公司管理员 / 基地主管”）。
   属第三 / 四期（职责体系、人员页）范围。
2. 人员页对“本人停用自己”服务端返回 403 `CANNOT_CHANGE_SELF`，但页面公共错误转换把所有 403 说成“你没有这项操作的权限”，没有显示服务端的说明。
3. 人员页 [停用] 是一步完成、无二次确认（现有用例如此约定）；设计 §7.1 第 7 条要求危险操作二次确认，属后续期。
4. 所有后台账号的 `last_login_at` 在本机都不更新（含 admin 账号密码登录），超级管理员名单的“未登录过”不以它为准；既有行为。
5. `GET/POST /me/phone`、`POST /me/phone/codes` 不在仓库的农事 Nginx 白名单样例里（现网应已有），见 `DEPLOYMENT.md` §10.7.3。

## 7. 提交

平台 `claude/user-system-simplify`（ea62d52 之后）：`9bf1d2a`、`e02eb16`、`a084dbc`（见 §5），以及本文档与 `DEPLOYMENT.md` §10.7 的文档提交。
小程序 `claude/mini-user-system-p1` 3eb2e59，本次无改动。
