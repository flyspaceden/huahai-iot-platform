# 用户系统简化第三期 本机验收记录（2026-11-24）

状态：**6 条走查全部通过（第 2 条的 28 项“能做 / 不能做”全对；另用同一方法多探了 1 项，发现 1 个缺陷，见“发现”F1，未修，待决）；未部署。**
对应设计：`docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §8 第三期验收；计划：`docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md` Task 7；
部署与回退：`docs/DEPLOYMENT.md` §10.8。
代码：平台 `claude/user-system-simplify` HEAD `708c30e`（第三期 Task 1–6 + 整合）；小程序 `claude/mini-user-system-p1`（第三期提交 1b43605 / 830d806，验收时分支 HEAD 为 550b66e，含之后别期的提交）。

**没有验证的**：真实微信登录与真手机上的小程序（含微信开发者工具官方编译）、真实短信下发与到达、生产库与生产数据（含公司负责人、yongxing、admin 的真实记录）、
生产 Nginx 白名单、多台电脑并发、场长管本基地的人（第四期）、扫码登录（第二期）、admin-web 五宽度版面审计（Task 5 自带，本次没有重跑）。
本记录全部是本机测试库 + 本机进程 + 无头浏览器 / 接口模拟的结果。

---

## 1. 环境（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 本机 Docker 容器 `huahai-user-system-pg16`（127.0.0.1:55811）。`HUAI_TEST_PG_NAME=huahai-user-system-pg16 HUAI_TEST_PG_PORT=55811 scripts/dev/live_test_db.sh reset`（线上结构 + `next/001–016`）。测试库没有 IAM 角色 / 权限目录数据，按第一期同法补目录（`.local/user-system-p3/seed_reference.py`：从历史迁移里取顶层 INSERT 原样执行），再补一条与迁移 013 同样的 `UPDATE iam.function_permission_catalog SET platform_only = true`（目录是 013 之后才补的，013 的 UPDATE 当时没有行可改；生产先有目录再跑 013，不需要这一步）。参考账号 admin、yongxing 同第一期。验收结束后库已再次 `reset`，回到“001–016、无验收数据”的干净状态。没有碰 55801 / 55812 / 55813 / 55814。 |
| 后端 | `.local/user-system-p3/local_api.py`（第一期同一份，不入库）：后台 + 农事（小程序）接口跑在 127.0.0.1:18952；短信发送改写本机文件、微信换码用假码 `local-openid-*`；数据库角色与生产相同（`huahai_admin_login` / `huahai_farm_runtime`）；**本次多开了 `gateway_onboarding_enabled=True`**，让“加盒子”走真实的接入接口（生产里由环境变量 `HUAI_GATEWAY_ONBOARDING_ENABLED` 控制）。 |
| 后台网页 | `VITE_ADMIN_LOCAL_API=http://127.0.0.1:18952 npm run dev:api -- --host 127.0.0.1 --port 14291 --strictPort`。 |
| 浏览器 | playwright-core + 本机 Chrome 无头（同第一期），1440×900 与 390×844 两个宽度，只放行 127.0.0.1 请求。 |
| 小程序 | 与小程序页面相同的请求序列直接调农事接口（`MiniSession`：微信假码登录 → 绑手机号 → 进公司 → Bearer）；页面用例在小程序仓库 worktree 里跑。 |
| 短信额度 | 同一回环地址 1 小时 20 次、同一手机号 60 秒 1 次的限额会被“一次登录很多人”触发；验收脚本在每次登录前清掉 `iam.phone_budgets` / `iam.phone_challenges`（仅本机验收库）。 |
| 造数 | 两家公司都用真实的“开通公司”接口开（验收甲公司 / 张验收 13900001111，验收乙公司 / 李乙 13900002222）；成员走“小程序微信登录 → 绑手机号 → 申请加入 → 超管在小程序接口里按职责通过”（范围全公司）；基地、塘、物种、饲料、仓库用 SQL 补（本机测试库）。甲公司 6 位成员各一个职责，乙公司 1 位养殖员。 |

证据都在 `.local/user-system-p3/`（`.gitignore` 忽略，只留本机）：`shots/*.png`、`step1.json`、`step1-ui.json`、`step2.json`、`step2-matrix.json`、
`step3.json`、`step3-ui.json`、`step4.json`、`step5-miniapp-picker.txt`、`step-legacy.txt`、`live-role-definitions.json`、`api.log`、`vite.log`；脚本 `setup.py`、`walk1–4.py`、`s1_roles.mjs`、`s3_adjust.mjs`、`s6_mobile.mjs`。
走查顺序按“默认权限先验，再改默认”排成 2 → 1 → 3 → 4 → 5 → 6（便于第 2 条验的是出厂默认）。证据来自库重置后完整重跑的一轮。

## 2. 逐条结果

### 1. 平台改养殖员默认（加“补苗”），保存后摘要显示影响，另一家公司的养殖员不重新登录就能补苗 — **PASS**

- 做了什么：平台超管 admin 账号密码登录 → 人员与公司 → 职责设置；先看“按职责看”（7 个职责、养殖员已开 14 / 77）与“按类别看”（13 类，点类别出现 7 个职责的矩阵）；切到养殖员，在“生产决定”里打开“补苗”，保存。
- 看到：底部摘要“养殖员将 增加：补苗 · 影响 2 家公司 2 人”；保存后提示“已保存，立即生效：养殖员（2 家公司 2 人）”，摘要回到“没有改动”，修改记录出现一行（时间 · 平台管理员 · 增加）。
- 接口（用**改默认之前就拿到的同一令牌**，没有重新登录）：乙公司养殖员、甲公司养殖员补苗 改前 403，改后都 201；同时技术员、只看补苗仍 403。`bootstrap` 里农事权限从没有变成有 `production.supplement`。
- 证据：`shots/01-roles-by-role-1440.png`、`02-roles-farmer-before-1440.png`、`03-roles-by-category-1440.png`、`04-roles-farmer-supplement-added-1440.png`、`05-roles-farmer-saved-1440.png`、`06-roles-farmer-390.png`、`20/21-roles-*-390.png`；`step1.json`、`step1-ui.json`。
- 小发现见 F2（修改记录比摘要多一项）。

### 2. 7 个职责各 2 项“能做”+ 2 项“不能做”，农事接口（小程序同一套）与电脑后台接口各测 — **PASS（28 / 28；另 1 项补充探测 FAIL，见 F1）**

电脑后台项都是该成员**第一次**用手机号短信登录电脑后调真实接口（没有任何管理员操作）；农事项用该成员的小程序会话调真实接口。能做 = 2xx，不能做 = 403。

| 职责 | 能做（接口 → 结果） | 不能做（接口 → 结果） |
|---|---|---|
| 公司超级管理员（张验收） | 放苗 201；采购入库 201（农事） | 改职责默认 403 `ROLE_FORBIDDEN`；开通公司 403 `FUNCTION_FORBIDDEN`（后台，平台专属） |
| 场长（马场长） | 放苗 201；记死鱼 201（农事） | 采购入库 403；加盒子 403 `FUNCTION_FORBIDDEN`（后台） |
| 技术员（吴技术） | 记观察 201；记死鱼 201（农事） | 放苗 403；喂料 403（农事） |
| 养殖员（周养殖） | 喂料 201；记死鱼 201（农事） | 放苗 403；采购入库 403（农事） |
| 仓管员（钱仓管） | 采购入库 201；调拨 201（农事） | 喂料 403；放苗 403（农事） |
| 设备员（郑设备） | 加盒子 201（后台，真实接入接口建出草稿）；看设备状态 200（农事） | 喂料 403；采购入库 403（农事） |
| 只看（孙只看） | 看养殖记录 200；看预警 200（农事） | 喂料 403；加盒子 403 `FUNCTION_FORBIDDEN`（后台） |

补充（后台加盒子对每个职责都探一次）：技术员、养殖员、仓管员、场长、只看都 403（与表一致）；设备员 201；**公司超级管理员 403 `ROLE_FORBIDDEN`——与设计“超管全部功能”不一致 → F1**。

全矩阵对比：6 个非超管职责，各用成员的 `bootstrap` 农事权限与 `permission_items.expand(ROLE_DEFAULT_ITEMS[职责])` 逐码比较——场长 57、技术员 31、养殖员 27、仓管员 28、设备员 29、只看 21 个码，**缺 0 个、多 0 个**；公司超管 101 个（全部）。
证据：`step2.json`、`step2-matrix.json`。

### 3. 公司超级管理员“个人调整”：多给 / 收回、停止、平台改默认后个人调整保留 — **PASS**

- 做了什么：张验收（公司超管）电脑短信登录 → 人员 → 周养殖的 [个人调整]；抽屉里搜“捕捞”打开、搜“喂料”关掉 → 底部“将多给 1 项：捕捞；收回 1 项：喂料”→ 保存。
- 看到：人员名单里周养殖变为“养殖员 · 另加 2 项”；提示“已保存：周养殖 的个人调整”。接口（同一令牌）：调整前 捕捞 403 / 喂料 201；调整后 捕捞 **201** / 喂料 **403**。
- 平台再改默认（养殖员加“转塘”，保存）：周养殖获得转塘，**捕捞仍可、喂料仍不可**（个人调整保留，不重新登录）。
- 再开抽屉点 [全部恢复按职责]（摘要“和养殖员的默认权限一样”）保存：名单回到“养殖员”（无“另加”）；捕捞 403、喂料 201。最后平台把养殖员默认改回去。
- 证据：`shots/10-people-before-adjust-1440.png`、`11-adjust-drawer-open-1440.png`、`12-adjust-drawer-grant-harvest-revoke-feed-1440.png`、`13-people-list-extra-items-1440.png`、`14-adjust-drawer-reopen-1440.png`、`15-people-after-revoke-1440.png`、`16-people-list-extra-items-390.png`、`17-adjust-drawer-390.png`；`step3.json`、`step3-ui.json`。

### 4. 全新成员（没有电脑账号）手机号登录电脑，无需管理员操作；停用后不能 — **PASS（有说明）**

- 做了什么：新微信 → 绑手机号 → 申请加入甲公司 → 超管通过（技术员）。此时关联了电脑账号的人数为 0。该手机号在电脑登录页走短信验证码登录。
- 看到：登录成功（200，姓名为本人，可进农事），关联的电脑账号数变 1；能读基地（1 个）；技术员没有加盒子权限（403）。陌生手机号（不是任何公司成员）短信登录被拒 403 `PHONE_NOT_AUTHORIZED`。
- 停用：超管把他停用后，已登录的会话仍然有效，但读基地变为 0 个、进公司农事 403 `SCOPE_FORBIDDEN`；重新短信登录得到的是 `ONBOARDING_REQUIRED`（没有会话），再读基地 401。（已登录会话没有被主动踢出，但已看不到任何数据——F5。）
- 证据：`step4.json`。

### 5. 小程序职责选择 7 / 6 个 — **PASS**

- 用真实农事接口 `GET /role-definitions`（公司超管令牌）的返回喂给小程序 `services/roles.js` 的 `normalize`：服务端返回 7 个职责（公司超级管理员为只读），小程序成员职责选择器出现 6 个（养殖员、场长、技术员、仓管员、设备员、只看；公司超级管理员不可选）。
- 小程序页面用例：`cd miniprogram && node --test ../tests/people-flow.test.cjs ../tests/platform-companies-open.test.cjs` → 22 / 22 通过（计划里写的 `people-draft.test.cjs` 在之后的提交里改名为 `people-flow.test.cjs`）；把第三期提交 830d806 的快照单独解出来跑 `people-draft.test.cjs` + `platform-companies-open.test.cjs` 也是 22 / 22 通过。
- 没做：真机 / 开发者工具里点页面（见“没有验证的”）。
- 证据：`step5-miniapp-picker.txt`、`live-role-definitions.json`。

### 6. 截图（职责设置两种看法、个人调整抽屉、人员名单“另加 N 项”，1440 与 390）— **PASS**

| 内容 | 1440 | 390 |
|---|---|---|
| 职责设置·按职责看 | `01`、`02`、`04`、`05` | `06`、`20` |
| 职责设置·按类别看 | `03` | `21` |
| 个人调整抽屉 | `11`、`12`、`14` | `17` |
| 人员名单“养殖员 · 另加 2 项” | `13` | `16` |

（均在 `.local/user-system-p3/shots/`。）

### 回归（旧账号）

admin 密码登录与 `/stations`、`/users`、`/organizations`、`/audit-logs`、`/role-definitions`、`/permission-items` 都 200；yongxing 密码登录，`/stations` 200（1 个基地）、`/users` 403、`/role-definitions` 403、`/audit-logs` 403——行为与第一期记录一致。证据 `step-legacy.txt`。

## 3. 发现

| 编号 | 级别 | 内容 | 处理 |
|---|---|---|---|
| F1 | **缺陷（FAIL，待决）** | **公司超级管理员在电脑后台“加盒子”被拒：`POST /api/iot/admin/v1/gateway-onboardings` → 403 `ROLE_FORBIDDEN`**（设备员 201）。功能权限层放行了（`gateway:create` 在超管的有效权限里），是接入路由自己的二次门禁 `gateway_onboarding.py:189` 拦的：它只认旧角色（平台超管 / 公司管理 / 基地操作员）或 `request.state.function_permission_granted`，而该标记（`api.py:793`）要求权限来自显式授权行，超管的权限来自任命、`grants` 为空，所以为假；超管的影子账号底角色是 VIEWER。同类二次门禁还有 `screens.py:135`（大屏）。设计要求“公司超级管理员恒为全部功能”。第三期没改这几处；第一期起超管影子账号就是 VIEWER，推断这是第一期遗留（未在旧代码上复现）。**没有修**：要动认证中间件的语义（该处还有“公司最高授权衔接旧角色门禁，不扩大审计范围”的既有用例），应由负责人定方案。建议方案：把标记改为“显式授权，或来自有效公司超管任命且该码在其有效权限里”，并补用例（超管加盒子、超管仍不能读审计）。上线前要定。 | 未改，记录 |
| F2 | 低 | 首次保存职责默认时，“跟随项”会被一并对齐：养殖员本来有“看读数和曲线”却没有“查看接入消息与拒绝”（013 初值没带），保存“补苗”时系统把它也加上，修改记录写“增加：查看接入消息与拒绝、补苗”，职责卡片从 14 / 77 变 16 / 77，而底部摘要只显示“补苗”。实际权限没变（该项背后的 `telemetry:read` 本来就由“看读数和曲线”带上）。建议初值补齐这一项，或摘要也把对齐的项列出来。 | 未改 |
| F3 | 低 | 公司超管打开人员页时，前端先读平台专属的 `/admin/v1/role-definitions`（403，控制台出现几次红色错误），再退回农事侧同形的 `/role-definitions`，页面正常。 | 未改 |
| F4 | 低（沿用第一期记录） | 人员名单里的“电脑后台账号登录”含计划规定界面不出现的词“后台账号”；公司超管张验收有手机号却显示“未留手机号”。 | 未改，属第四期人员页 |
| F5 | 信息 | 停用成员后，其已登录的电脑会话不会被主动踢出（数据看不到、农事进不了，重新登录拿不到会话）。 | 如需立即踢出，另加撤销会话 |
| F6 | 信息 | 第三期聚焦用例（`tests/farm/test_permission_items.py test_effective_permissions.py test_member_adjustments_postgres.py test_role_system_013_postgres.py`、`tests/admin/test_role_backend_postgres.py test_role_settings_api.py`）：刚重置库后第一次整组运行有 10 个失败，第二次起稳定为 1 失败 41 通过（失败的一个是整合报告已记的既有项 `test_role_definitions_items_and_role_checks`：新库 iam 目录缺那几行）；原因未深究（疑为本地测试夹具由第一次运行补种）。验收过程中库里有验收数据时同一组会有 12 个失败（用例按干净库写）。 | 记录 |

## 4. 回归与自动化

- 第三期聚焦用例（上面 F6）：干净库第二次起 41 通过 / 1 个既有失败。
- admin-web：`VITE_ADMIN_MODE=demo npx vitest run src/roles src/peopleBoard` → 18 / 18 通过。
- 整合报告（`.superpowers/sdd/USER_SYSTEM_PHASE3_PLAN_20261124/integration-report.md`）记的全量对比结论仍适用：合并没有引起新失败，tests/admin 13 failed、tests/farm 43 failed / 51 errors、admin-web 14 failed 都是既有。本次没有重跑全量。
- 本次没有改任何代码，只写文档。

## 5. 本次提交

只有文档：本文、`docs/DEPLOYMENT.md` §10.8、设计稿状态行。没有 `fix(...)` 提交（F1 未修，原因见上）。
