# 用户系统简化第二期 本机验收记录（2026-11-24）

状态：**6 条走查全部通过（6 / 6）；未部署。** 验收中没有改任何代码；发现 1 项低级别不一致、2 项信息，见“发现”。
对应设计：`docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.7 / §7.3 / §7.4 / §8 第二期 / §11-18 / §12-17；计划：`docs/plans/USER_SYSTEM_PHASE2_PLAN_20261124.md` Task 4；部署与回退：`docs/DEPLOYMENT.md` §10.9。
代码：平台 `claude/user-system-simplify` 在 `4c78727`（第二期后端 f2032c1、admin-web 登录页、扫码终止修复 2bcfd8d 均已合入）；小程序 `claude/mini-user-system-p1` `550b66e`（扫码确认页 9a03980 / c00abc7 / f5b459f、昵称 a969ad7）。
验收进行期间同一分支又进了 `d442ddc`（超管任命衔接旧角色门禁时排除平台专属码）与 `466b6e0`（018 补一条授权），都不碰扫码代码；本次库是用 `4c78727` 当时的 018 建的，没有重跑。

**没有验证的**：
- 真实微信小程序码（`getwxacodeunlimit`）：本机没有小程序 appid / secret 配置，只走了“文本二维码”回落路径；wxacode 分支只有后端 / admin-web 单元用例（假传输层 / 假生成器）覆盖，本次没有重跑。
- 真实手机与真实微信“扫一扫”、`wx.scanCode` 实际识别二维码图案、微信开发者工具里点页面（小程序侧只跑了页面用例，并用与页面相同的请求序列模拟）。
- 真实短信下发与到达；生产库、生产 Nginx / 转发的客户端地址；admin-web 生产构建（本次是 Vite 开发服务器，见“发现”F2）；多台电脑并发扫同一码之外的压力；admin-web 五宽度版面审计。
本记录全部是本机测试库 + 本机进程 + 无头浏览器 / 接口模拟的结果。

---

## 1. 环境（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 本机 Docker 容器 `huahai-user-system-pg16`（127.0.0.1:55811），验收前 `HUAI_TEST_PG_NAME=huahai-user-system-pg16 HUAI_TEST_PG_PORT=55811 scripts/dev/live_test_db.sh reset`（线上结构 + `next/001–018`），再按第三期同法补 IAM 目录（`seed_reference.py`）并把 4 个平台专属码标 `platform_only`。没有碰 55801 / 55812–55816。 |
| 后端 | `.local/user-system-p2/local_api.py`（第三期同一份，不入库）跑在 127.0.0.1:18962：后台 + 农事（小程序）接口；**手机号密钥**：`PhoneAuthService` 用 `reference-accounts.json` 里的 `admin_sms_secret`（生产对应 `HUAHAI_PHONE_CONFIG_FILE`），所以“全新成员首次扫码”能算出手机号摘要建电脑账号；短信发送改写本机文件、微信换码用假码 `local-openid-*`；**没有配置小程序码**（不传 `qr_code_generator`）→ 接口返回文本二维码 `HUAHAI-LOGIN:<8 位短码>`。 |
| 后台网页 | `VITE_ADMIN_LOCAL_API=http://127.0.0.1:18962 npm run dev:api -- --host 127.0.0.1 --port 14301 --strictPort`。 |
| 浏览器 | playwright-core + 本机 Chrome 无头，1440×900；只放行 127.0.0.1 请求（出现外部请求即抛错）。二维码图案由 `qrcode@1.5.4` 画成 SVG，图案内容 = 接口返回的 `qr.text`，手机侧用的短码就取自这条响应。 |
| 小程序 | 用与小程序页面相同的请求序列直接调农事接口：微信假码登录 → Bearer → `POST /me/qr-login/{code}/scan｜confirm｜cancel`。页面用例：`cd miniprogram && node --test ../tests/qr-login-page.test.cjs` 8 / 8 通过；admin-web `VITE_ADMIN_MODE=demo npx vitest run src/QrLogin` 8 / 8 通过。 |
| 造数 | 真实“开通公司”接口开验收甲公司（超管张验收 13900001111，管理员填的姓名“张验收”）；SQL 补 1 个基地、1 个塘；设备员郑设备（13900000105）、只看孙只看（13900000106）、技术员钱新人（13900000107）都走“小程序申请 → 超管通过”（范围全公司）。 |

证据在 `.local/user-system-p2/`（`.gitignore` 忽略，只留本机）：`shots/*.png`（16 张）、`evidence-final.jsonl`（逐步结果）、`item5.json`、`state.json`、`api.log`、`vite.log`、`sms-outbox.jsonl`；脚本 `setup.py`、`item5.py`、`qrlib.mjs`、`walk1.mjs`（第 1、2 条，设备员 / 只看各一遍）、`walk3.mjs`、`walk4.mjs`、`walk6.mjs`。

## 2. 逐条结果

### 1. 浏览器打开登录页，默认显示二维码和倒计时 — **PASS**

- 做了什么：新浏览器打开后台首页。
- 看到：标题“微信扫码登录”，二维码（文本类型，内容 `HUAHAI-LOGIN:…`），下方“打开微信小程序扫一扫登录。二维码还剩 1:59”，3.5 秒后“还剩 1:56”；二维码外一圈细线进度；底部两个按钮“短信验证码登录”“账号密码登录”。约每 1.5 秒轮询一次，状态均为 PENDING。
- 证据：`shots/EQUIPMENT-1-login-qr-default.png`、`OBSERVER-1-…png`；`evidence-final.jsonl` 的 `login-page`、`countdown-after-3.5s`、`polls-so-far`。

### 2. 模拟小程序（手机号已验证 + 在用成员）扫码 → 浏览器显示“已扫码”与姓名 → 确认 → 浏览器进入后台，同一个人 — **PASS**

| 成员 | 扫码后浏览器 | 确认后 | 加盒子（`POST /gateway-onboardings`，用浏览器拿到的会话 Cookie + CSRF） | 读基地 |
|---|---|---|---|---|
| 设备员 郑设备 | “已扫码（郑设备），请在手机上确认” | 浏览器自动进入后台，右上角“郑设备”，公司“验收甲公司”，`/me` 200、姓名郑设备 | **201（能）** | 200 |
| 只看 孙只看 | “已扫码（孙只看），请在手机上确认” | 进入后台，右上角“孙只看” | **403 `FUNCTION_FORBIDDEN`（不能）** | 200 |

- 同一挑战第二次取：200 `EXPIRED`（只能取得一次，库里状态 CONSUMED）。
- 证据：`shots/EQUIPMENT-2-scanned.png`、`EQUIPMENT-3-entered.png`、`OBSERVER-2/3-….png`。

### 3. 过期、手机上取消、换浏览器轮询 — **PASS**

- **过期（真实等待 125 秒）**：浏览器显示“二维码已过期”+[刷新]；用过期的短码从手机扫 → 409 `QR_UNAVAILABLE`“二维码已失效，请在电脑上刷新”；点 [刷新] → 重新创建挑战、新码、倒计时回到 1:59。（`3A-expired.png`、`3A-refreshed.png`）
- **取消**：手机扫（浏览器显示“已扫码”）→ 取消 → 浏览器显示“已取消”+[重新扫码]；取消后手机再确认 → 409 `QR_UNAVAILABLE`；点 [重新扫码] → 新二维码。（`3B-scanned.png`、`3B-cancelled.png`、`3B-rescan.png`）
- **换浏览器 / 无 Cookie 轮询拿不到会话**：先把发起浏览器的轮询拦住，手机扫码并确认；之后用另一个浏览器（自己的挑战 Cookie）、无任何 Cookie、随手编的 Cookie 去轮询这条挑战 → 都是 404 `QR_NOT_FOUND`，响应没有 `Set-Cookie` 会话，另一个浏览器仍停在二维码页没有会话；放开拦截后发起浏览器取到 AUTHENTICATED 并进入后台（郑设备）。（`3C-origin-entered.png`）
- 另测创建限流：同一回环地址一分钟内连续创建，到限额后 429 `RATE_LIMITED`“刷新太频繁了，请稍后再试。”（本次同一分钟里页面已有若干次创建，累计到第 13 次起 429；限额数值本身由后端用例覆盖）。

### 4. 全新成员第一次扫码登录电脑，没有任何管理员操作，自动有电脑账号 — **PASS**

- 前：钱新人（技术员）通过申请后，`farm.business_users.linked_admin_user_id` 为空，`iam.admin_users` 共 5 条。
- 做了什么：浏览器打开登录页，手机（钱新人的微信）扫 → 确认。
- 看到：浏览器进入后台，右上角“钱新人”；后：`linked_admin_user_id` 非空，`iam.admin_users` 6 条，新账号 `sms_<手机号摘要>`、状态 ACTIVE、底角色 VIEWER（权限来自职责）；技术员加盒子 403 `FUNCTION_FORBIDDEN`，读基地 200。（`4-new-member-entered.png`）
- 这一步依赖后端配置了手机号密钥（`HUAHAI_PHONE_CONFIG_FILE`）：没有它算不出手机号摘要，确认后会 403 `QR_ACCOUNT_UNAVAILABLE`。

### 5. 小程序首次登录用微信昵称：认领预建人员，姓名由开通时管理员填的名字换成昵称 — **PASS（有说明）**

- 做了什么：新微信 → 绑定开通时登记的手机号 13900001111，`display_name` 提交“小张同学”（小程序里“点输入框一键填入微信昵称”提交的值）。
- 看到：返回认领成功；`farm.business_users` 同一条记录（同一个 `user_id`）的姓名由“张验收”变为“小张同学”，`GET /me` 的姓名也是“小张同学”。
- 说明：这个人已经有电脑账号（开通公司时建的），电脑账号 `iam.admin_users.display_name` 仍是“张验收”，电脑右上角显示“张验收”——见 F1。
- 证据：`item5.json`。

### 6. 短信登录、账号密码登录按钮仍可用 — **PASS**

- 短信：点“短信验证码登录”，输入 13900001111、获取验证码（读本机 outbox）、验证并进入 → 进入后台（右上角张验收，含“系统”菜单）。（`6a-sms-form.png`、`6a-sms-entered.png`）
- 密码：点“账号密码登录”，admin + 参考密码 → 进入后台（平台管理员，含华海 / 永兴基地）。（`6b-password-entered.png`）
- 短信页上有“微信扫码登录”按钮可回到二维码。

## 3. 发现

| 编号 | 级别 | 内容 | 处理 |
|---|---|---|---|
| F1 | 低（不一致） | 已有电脑账号的人用微信昵称认领后，农事 / 小程序侧姓名变成昵称，电脑账号的显示名仍是开通时管理员填的姓名（电脑右上角“张验收”，小程序“小张同学”）。设计稿 §11-18 写的是“人员姓名改为这个值”，本期实现的是农事侧人员；电脑账号显示名的同步没有要求，也没有实现。若要同名，需在认领 / 登录时把关联账号的 `display_name` 一并更新（涉及迁移里的函数），不是小改动。 | 未改，待决 |
| F2 | 信息 | 开发服务器（Vite + React StrictMode）下打开登录页会创建 2 个挑战，只有后一个有效（Cookie 被覆盖），前一个闲置到过期；多占一次创建限额。生产构建不会双挂载（未用生产构建验证）。 | 记录 |
| F3 | 信息 | 创建限额是每个客户端地址每分钟 20 次，客户端地址取 uvicorn 解析后的 `request.client.host`；若 Nginx 不把真实地址放进 `X-Forwarded-For`，全站共用同一地址，一个办公室刷新几次就会让所有人 429。部署要点见 `docs/DEPLOYMENT.md` §10.9.3。 | 记录 |

## 4. 本次提交

只有文档：本文、`docs/DEPLOYMENT.md` §10.9、设计稿状态行。没有 `fix(...)` 提交。
