# 用户系统简化 第二期：电脑后台微信扫码登录 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 电脑后台登录页默认显示二维码；用微信“扫一扫”扫码打开小程序“确认登录电脑后台”，点确认后电脑自动进入后台，是同一个人、同样的权限。另外：小程序首次登录姓名用微信昵称一键填入（设计稿 §11-18）。

**Architecture:** 一次性扫码挑战存 `iam.qr_login_challenges`，与发起的浏览器用一次性 Cookie 绑定；小程序用自己的会话扫到 → 确认；电脑轮询拿到“已确认”后，服务端按这个人的手机号（复用第三期 `ensure_member_shadow_account`）签发电脑会话。二维码：配置了小程序码能力时用微信 `getwxacodeunlimit` 生成真小程序码（page=`pages/qrLogin/index`，scene=短码）；没配置（本机开发）时返回文本 `HUAHAI-LOGIN:<短码>`，前端画普通二维码，小程序“我的 → 扫码登录电脑后台”用 `wx.scanCode` 识别。

**Spec:** `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.7（电脑后台三种登录方式）、§7.3 登录页、§7.4 确认登录电脑后台、§8 第二期、§11-18、§12-17（2 分钟过期）。

## Global Constraints
- 只在本机；每个任务用自己的工作目录和端口（见各任务）；不部署、不上传小程序。
- 迁移 `sql/baseline/next/017_qr_login.sql` + `rollback/017_qr_login_down.sql`；SECURITY DEFINER 约定同 011–016；不授 BYPASSRLS。
- 二维码 2 分钟过期、只能用一次、只对发起的浏览器有效；被拒 / 过期 / 已用后再查一律不发会话。
- 只有手机号已验证且至少有一家在用公司的人能确认；平台超管 admin 不走扫码（照旧密码登录）。
- 界面中文，用词按 §7.5；不出现“后台账号、最高负责人、IAM、编号、验证器”。
- 审查与测试按仓库 CLAUDE.md：只测主流程与安全；审查子代理 Sonnet + high。
- 提交 `type(scope): 中文描述`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## 接口（三端共用，权威）

后台（前缀 `/api/iot/admin/v1`，匿名可调，按 IP 限流：每 IP 每分钟 ≤ 20 次创建）：
- `POST /auth/qr/challenges` → 设置 `__Host-huai_qr` Cookie（随机值，库里只存摘要）；返回 `{data:{challenge_id, expires_at, poll_after_ms:1500, qr:{kind:"wxacode", image_base64:"…png…"} | {kind:"text", text:"HUAHAI-LOGIN:<8 位短码>"}}}`。
- `GET /auth/qr/challenges/{challenge_id}`（必须带同一 Cookie，否则 404）→ `{data:{status:"PENDING"|"SCANNED"|"CANCELLED"|"EXPIRED", display_name?}}`；状态为已确认时服务端当场签发电脑会话（Cookie 与密码 / 短信登录相同）、把挑战标为 CONSUMED，返回 `{data:{status:"AUTHENTICATED", user:{…与 /auth/login 成功时相同…}}}`。同一挑战第二次取到 AUTHENTICATED → 返回 `EXPIRED`。

小程序（前缀 `/api/iot/farm/v1`，小程序会话）：
- `POST /me/qr-login/{code}/scan` → `{data:{status:"SCANNED", display_name, expires_at}}`；挑战已被别人扫 / 过期 / 已用 → 409 `QR_UNAVAILABLE`（“二维码已失效，请在电脑上刷新”）；本人没验证手机号或没有在用公司 → 403 `QR_NOT_ALLOWED`（“请先在小程序里加入公司”）。
- `POST /me/qr-login/{code}/confirm` → `{data:{status:"CONFIRMED"}}`（只能由扫到它的人确认；确认时为这个人确保电脑账号——手机号摘要由 Python 用 `huahai_iot_admin.phone_auth` 算）。
- `POST /me/qr-login/{code}/cancel` → `{data:{status:"CANCELLED"}}`。

小程序首登昵称：`POST /me/phone` 的 `display_name` 为本人一键填入的微信昵称；认领 / 换绑 / 合并后人员姓名改为这个值（不再保留开通时填的姓名）。

---

### Task 1: 后端——扫码挑战与接口（+ 首登昵称）

**Where:** worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-p2-backend`（分支 `claude/p2-backend`），测试库容器 `huahai-user-system-p2`、端口 **55814**（`HUAI_TEST_PG_NAME=huahai-user-system-p2 HUAI_TEST_PG_PORT=55814 scripts/dev/live_test_db.sh up`）。

**Files:** Create `sql/baseline/next/017_qr_login.sql` + rollback、`src/huahai_iot_admin/qr_login.py`（后台路由 + 小程序码生成器，读 `HUAI_FARM_WECHAT_LOGIN_FILE` 里的 appid/secret；未配置或调用失败 → text 二维码）、`src/huahai_iot_farm/qr_login.py`（小程序三个接口）；Modify 路由登记 / `permission_routes.py` / nginx 示例、`src/huahai_iot_farm/phone_binding.py`（昵称替换姓名）。Test: `tests/admin/test_qr_login_postgres.py`、`tests/farm/test_phone_binding_postgres.py`（加一条）。

- [ ] **Step 1 失败用例（主流程 + 安全）**：创建 → 小程序扫 → 确认 → 电脑轮询拿到 AUTHENTICATED 且会话是这个人（设备员能加盒子、只看不能）；不带 Cookie / 换 Cookie 轮询 → 404；过期（时钟推进 121 秒）→ EXPIRED 且扫码 409；别人已扫 → 第二人扫 409；扫码人以外的人确认 → 409；取消后轮询 CANCELLED；AUTHENTICATED 只取得一次；没有在用公司的人扫 → 403；认领时提交的昵称成为人员姓名。
- [ ] **Step 2–4**：失败 → 实现 → 通过；迁移在 55814 来回执行；`tests/admin -k "qr or phone or login"` 无新增失败。
- [ ] **Step 5 Commit** `feat(auth): 电脑后台微信扫码登录（迁移 017）`、`fix(farm): 首次登录姓名用微信昵称`。

### Task 2: 管理后台——登录页默认扫码

**Where:** worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-p2-web`（分支 `claude/p2-web`，admin-web/node_modules 是指向主工作目录的软链接）。按上面“接口”实现（后端在另一分支同时开发），demo 模式给假数据。

**Files:** Create `admin-web/src/QrLogin.tsx`（+ test）；Modify `admin-web/src/App.tsx` 的 `Login`（默认显示扫码，下方两个按钮切到“短信验证码登录”“账号密码登录”）、`src/api` 的 http 与 demo 实现。二维码绘制：text 类型用 `qrcode@1.5.4`（加进 package.json；在主工作目录 `admin-web` 下 `npm install qrcode@1.5.4 --save-exact` 一次，软链接共用）；wxacode 类型直接显示 PNG。

界面（§7.3）：二维码外一圈细线进度表示剩余时间（2 分钟）；状态：待扫 → “已扫码，请在手机上确认”（显示姓名）→ 进入；过期“二维码已过期”+[刷新]；手机上取消“已取消”+[重新扫码]；网络错误显示原因 + [重试]。每 1.5 秒轮询，页面隐藏时暂停。

- [ ] 失败用例 → 实现 → 通过：默认显示二维码与倒计时；轮询到 SCANNED 显示姓名；到 AUTHENTICATED 调 onDone；EXPIRED 显示刷新且点了重新创建；两个切换按钮仍能进入短信 / 密码登录。`npm run typecheck`、`npm test` 无新增失败。Commit `feat(admin-web): 登录页默认微信扫码`。

### Task 3: 小程序——确认登录电脑后台 + 昵称一键填入

**Where:** 小程序 worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-user-system-20261123`（分支 `claude/mini-user-system-p1`）。

**Files:** Create `miniprogram/pages/qrLogin/index.{js,wxml,wxss,json}`（读 `scene`（小程序码）或 `code` 参数；未登录先走登录再回来；进入即调 scan，显示“登录电脑后台 · 姓名 · 刚刚有一台电脑请求登录”、[确认登录]（主按钮）与“取消”；结果页“已登录，可以回到电脑上”）；Modify `app.json`（注册页面）、“我的”页加“扫码登录电脑后台”（`wx.scanCode`，识别 `HUAHAI-LOGIN:<code>` 或小程序码路径后跳到确认页）、`pages/bindPhone`（姓名输入框 `type="nickname"`，提示“点输入框可一键填入微信昵称”）。Tests: 对应 `.cjs`。

- [ ] 失败用例 → 实现 → 通过：带 scene 进入调 scan 并显示姓名；确认调 confirm 并显示成功；取消调 cancel；409 显示“二维码已失效，请在电脑上刷新”；“我的”扫到 `HUAHAI-LOGIN:AB12CD34` 跳到确认页；bindPhone 姓名框为 nickname 类型。`npm test` 无新增失败。Commit `feat(miniapp): 扫码确认登录电脑后台；首登姓名一键填入微信昵称`。

### Task 4: 合并与本机验收
三条分支合入 `claude/user-system-simplify` 后：本机起后端（无小程序码配置 → text 二维码）与 admin-web，浏览器打开登录页看到二维码；用接口模拟小程序扫 → 确认，浏览器自动进入后台；过期 / 取消 / 换浏览器各走一次。记录到 `docs/plans/USER_SYSTEM_PHASE2_ACCEPTANCE_20261124.md`，`docs/DEPLOYMENT.md` 加 §10.9（017 迁移、小程序码需要的配置与微信后台“扫普通链接二维码打开小程序”可选项、nginx 路由）。
