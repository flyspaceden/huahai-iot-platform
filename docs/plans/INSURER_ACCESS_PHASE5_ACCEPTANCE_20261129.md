# 保险公司查看授权第 5 期 本机验收记录（2026-11-29）

状态：**本机验收已完成（2026-11-29）**（第 1–4 节全部完成，6 条验收 + 附加检查全部通过；未部署）

对应设计与计划：`docs/plans/INSURER_ACCESS_DESIGN_20261128.md`（§4、§7、§9.1、§12.2 二和五、§16）、`docs/plans/INSURER_ACCESS_PHASE5_PLAN_20261129.md`。
部署说明：`docs/DEPLOYMENT.md` 第 16.9 节。

---

## 1. 合并

### 1.1 平台仓库 `claude/insurer-access`（合并前 @cb3a793，工作区干净）

依次 `git merge --no-ff`，全部无冲突：

| 分支 @ SHA | 合并提交 | 内容 |
|---|---|---|
| claude/insurer-p5-db @65ef783 | a56f66d | Task 1：迁移 077（大屏幕账号表与函数、保险公司停用即退出、列表剩余天数、提醒回写加固），074/075 回退守卫 |
| claude/insurer-p5-admin @360cd5c | 75a4ed9 | Task 2：后台大屏幕账号接口、登录与会话 10 年、后台 nginx 4 条 |
| claude/insurer-p5-farm @e0abbef | 9bcad2e | Task 3：农事侧大屏幕账号认人路径（不建业务人员）、保险电脑会话写请求核 CSRF |
| claude/insurer-p5-notify @8b4fefc | 7368259 | Task 4：通知不吞并发冲突、取消关注后停发、位置保留塘名 |
| claude/insurer-p5-web @5296826 | 26a134b | Task 5：admin-web“大屏幕账号”标签、列表“还剩 N 天”、改名停用恢复 |

本期不改小程序。

### 1.2 测试库

55853（容器 huahai-insurer-pg16-c，原执行到 076 最终版）：以属主连接（autocommit）执行 077，无 ERROR，`iam.insurer_display_accounts`、`farm.insurer_display_view()` 都在。077 已常驻。
注：这个共用测试库上 `farm._history_contract_ok()` 为 `f`（第 4 期已查明是本机库原状，与保险迁移无关）；契约核对在生产演练库做（第 5 节）。

## 2. 合并期待办与封闭性测试（每条一个提交）

| # | 提交 | 内容 |
|---|---|---|
| 1 | ab99fd7 | 端到端联通：真实后台 `farm_iam_authenticator` 给的 principal 带 `insurer_display`（按 `kind=="DISPLAY"`）和 `insurer_display_name`，农事侧按它认人。`test_insurer_display_login_postgres.py::test_display_account_reaches_only_insurer_reads` 原来“不是 INSURER_SCREEN_ONLY 就行”的偏弱断言换成：平台超管经真实 HTTP 建账号 → 账号密码登录 → `/insurer/home` 200 且是这家保险公司、`/insurer/me` 为 `{insurer, display_name:"会议室大屏", alert_push:false}`。变异核对：把 principal 的 `insurer_display` 改成恒为 False，用例报 403 `SCOPE_FORBIDDEN` |
| 2 | d8cac11 | 同一用例补断言：登录并读过 home / me / units 后，它的电脑账号在 `iam.user_organization_scopes`、`iam.user_station_scopes`、`iam.function_permission_sets` 都没有行；`farm.business_users` 总数不变、没有 `linked_admin_user_id` 指向它；建账号后这家保险公司的 `farm.insurer_members` 为 0 行 |
| 3 | ea11476 | `alert_delivery._plan_log` 的注释改成实际行为：保险排队在保存点里；序列化冲突、死锁照样抛出，整个事务按现有机制重试；其他错误只回滚保存点、记 warning |
| 4 | cc23ede | `insurer_notify._deliver_one`：通道抛出 `ChannelError` 以外的意外异常（结果不明）改记 `FAILED_FINAL`（`SEND_RESULT_UNKNOWN`，以后不再取到）。新用例 `test_unexpected_send_error_is_not_resent`：RED 时 `next_attempt_at` 不为空，GREEN 后为空、只发过 1 次 |
| Step 2 | b90e49e | 封闭性测试 `test_insurer_routes_closed_postgres.py::test_display_account_reads_like_the_insurers_people`：大屏幕账号调路由表里每个 `/insurer/` 路由（23 个），读接口状态码和内容与这家保险公司的人一致（下载比字节，换凭据只比状态码——凭据记着是谁换的），`GET /insurer/me` 名字是账号名称、`alert_push:false`，`PATCH /insurer/me` 与 `/insurer/me/…` 共 5 条 404；带 `as_insurer` 全部 404（下载不读查询参数、`as_insurer` 记在凭据里，换凭据带 `as_insurer` 已 404，所以下载不列） |
| 0 | d5cd707 | 全量发现的第 5 期引入的失败（见 3.1） |

## 3. 全量测试

| 部分 | 命令 | 结果 | 基线 | 结论 |
|---|---|---|---|---|
| 平台 Python | `uv run python -m pytest tests -q`（排除缺 numpy、收集即报错的 4 个遥感模块，同前几期） | 7190 通过、1036 跳过、91 失败、55 错误（146 条，24 分 08 秒，HEAD `b90e49e`） | `cb3a793`（第 4 期终版）上重跑同一批文件 | 第 5 期引入 8 条，已修；1 条偶发；其余 137 条逐条同基线 |
| admin-web | `npm test` / `npm run typecheck` / `VITE_ADMIN_MODE=api npm run build` | 2760 条中 2751 通过、9 失败；typecheck 通过；build 通过 | 8 条 | 8 条同基线（`ScreenDisabledEntries.test.tsx` 5、`CommandScreen.aeration.test.tsx` 3）；多出的 `App.refresh.test.tsx` 1 条单独重跑 3 次都 77/77 通过，偶发（本期没改 `App.tsx`，只改 `src/insurers/`） |

### 3.1 平台逐条对比

做法：把 HEAD 失败的 39 个文件中不含保险的 35 个放到 `cb3a793` 的临时 worktree（主仓库 `.venv` + `PYTHONPATH=<worktree>/src`，DSN 文件拷过去），同一个库 55853（077 常驻）重跑：88 失败 + 50 错误 = 138 条。
保险的 4 个文件不在基线上跑（基线代码的夹具会把 076 写回库里，破坏 077）。

- 非保险：HEAD 137 条与基线**逐条相同**（写死别的会话测试库端口、测试替身缺属性、SQLite 替身、部署资产缺 `admin-web/dist/api` 与 `local-admin.json` 等，与保险无关）。基线多 1 条 `test_alerts_v2_schema_postgres.py::test_rollback_clean_and_reapplies`（基线代码不会先回退 077，第 5 期 Task 1 已修）。
- 保险（9 条，基线没有）：

| 用例 | 原因 | 处理 |
|---|---|---|
| `tests/farm/test_insurer_075_postgres.py` 5 条（ERROR at setup） | 模块夹具提交执行 075，被 077 加的守卫拒绝（“075 被拒绝：077 已执行”） | d5cd707：077 常驻时不再执行 075 正向脚本；身份断言去掉 077 新增的 `kind:"PERSON"` 再比；075 往返先在事务里回退 077 |
| `tests/farm/test_insurer_074_postgres.py::test_migration_074_round_trip` | 往返里要执行 075 正向，同上被拒 | d5cd707：先在事务里回退 077 |
| `tests/farm/test_insurer_notify_postgres.py::test_unsubscribed_oa_marks_binding_and_stops`、`::test_unexpected_send_error_is_not_resent` | 先跑的 `test_insurer_channels_postgres.py` 夹具无条件提交执行 076，把 077 改写的 `insurer_alert_finish` 写回 076 版（不认 `FAILED_FINAL`），发送记录停在 SENDING | d5cd707：077 常驻时 channels 夹具不再执行 076；库里重新执行 077 恢复 |
| `tests/admin/test_insurer_screen_login_postgres.py::test_unbind_wechat_revokes_insurer_screen_sessions` | 解绑后 `/me` 仍 200；单独跑、整个 `tests/admin` 一起跑、全部保险用例一起跑都通过 | 偶发，不改（留给终审留意） |

修完后没有再跑全量，跑了相关集合：`tests/admin/test_insurer_*.py tests/farm/test_insurer_*.py tests/farm/test_insurers_070_postgres.py tests/farm/test_alerts_v2_schema_postgres.py tests/farm/test_alert_nginx_routes.py` → 175 通过、1 失败（`test_alerts_v2_schema_postgres.py::test_company_managers_exclude_system_task_actor`，在基线清单里）。跑完核对库里 `insurer_alert_finish` 仍是 077 版、`iam.insurer_display_accounts` 仍在。临时 worktree 已删除。

另在 55853 上用一个事务验证了 DEPLOYMENT §16.9 的“回退 077 后再执行 077 恢复大屏幕账号”步骤（回退 → 再执行 → 按名单恢复 → 整体回滚）：42 个在用大屏幕账号全部恢复、身份 `kind=DISPLAY`。

## 4. 本机验收结果

验收子代理（Opus high），2026-11-29，HEAD `3dff650`，测试库 55853（077 常驻）。不改产品代码；验收脚本放在会话临时目录，不进仓库。

**做法**

- 接口：一个 pytest 脚本串起全过程。后台用真实 `create_admin_app`（真实 `farm_iam_authenticator` + 真实农事服务，连接角色 `huahai_admin_login` / `huahai_farm_runtime`），平台超管用账号密码登录，经 HTTP 建大屏幕账号、改状态、重设密码、停用/恢复保险公司；保险人员用小程序会话，并用扫码真实登录电脑。场景用 `insurer_scene`：保险公司授权东平 1 号塘全部种类（30 天后到期）、东平 2 号塘档案+读数（200 天后到期），1 号塘有一张照片。
- 浏览器：本机起后台接口（回环 18990，连 55853）+ admin-web `vite`（api 模式，回环 14390），内置浏览器真实点击。夹具注：小程序应用和后台应用在测试里各有一个私有文件目录，脚本把照片文件拷到后台应用的目录（生产是同一个目录，不涉及产品代码）。

| # | 验收项 | 实际结果 | 结论 |
|---|---|---|---|
| 1 | 建账号 → 账号密码登录 → 保险大屏，内容和这家保险公司的人一致 | 接口：建账号 201、列表有它、电脑账号只有 VIEWER；登录 200，`function_access`=`INSURER_SCREEN` / `insurer_account:"DISPLAY"` / 这家保险公司，`/me` 相同。23 个 `/insurer/` 路由中的读接口，大屏与“保险人员扫码登录的电脑”“保险人员小程序”逐个比对 32 次，状态码和内容全部一致（下载比字节）；看到的塘恰好是授权的两口；`/insurer/me` = 账号名、`alert_push:false`。浏览器：平台超管在“保险公司 › 大屏幕账号”点“新建大屏幕账号”，建好后只显示一次密码，列表出现“正常 / 还没登录过”；退出后用这组账号密码在登录页登录，直接落到 `/screens/insurer`（“××保险 · 承保监测”，2 口塘“已授权”） | 通过 |
| 2 | 地址栏改 `/organizations`、`/insurers`；直接请求后台和农事其他接口 | 浏览器：地址栏输入 `/organizations`、`/insurers`、`/?workspace=insurers`，都回到 `/screens/insurer`；整页只发出 `/insurer/…` 读请求，全部 200。接口：后台 `/organizations`、`/insurers`、`/users`、`/screens`、`/insurers/{id}/display-accounts`，农事 `/me/companies`、`/organizations/{id}/bootstrap`、`/organizations/{id}/units`，以及 POST `/auth/password/set`、`/auth/sessions/revoke-others`、`/insurers`，全部 403 `INSURER_SCREEN_ONLY`；`/me`、`/me/logins` 200 | 通过 |
| 3 | 一直登录；重设密码；停用；恢复 | 接口登录的会话 `idle_expires_at` = `absolute_expires_at` = 签发后 3650 天（2026-11-29 → 2036-11-26），浏览器登录那条同样；时钟拨后 9 小时 / 20 天 / 400 天 `/me` 仍 200；续期 Cookie `Max-Age=315360000`。重设密码 → 屏幕 `/me` 401、旧密码 401、新密码 200；停用 → `/me` 401、登录 401；恢复 → 登录 200 | 通过 |
| 4 | 停用保险公司 → 人（小程序、电脑）和大屏全部退出；恢复后大屏能登录、授权照旧 | 停用前三处都 200；停用后小程序 `/insurer/home`、`/me`，扫码电脑 `/me`、`/insurer/home`，大屏 `/me`、`/insurer/home` 全部 401；两个电脑账号没有未作废的会话，大屏电脑账号 `DISABLED`；停用期间大屏登录 401。恢复后大屏登录 200，授权列表与停用前完全相同，`/insurer/home` 与停用前完全相同（人的旧小程序会话仍 401，按设计重新登录即可） | 通过 |
| 5 | 列表卡片“还剩 N 天”，30 天内警示色 | 接口：`next_expiry_in_days` 与最近到期那条授权的 `expires_in_days` 相同（29，按北京日期算），`next_expiry` 就是它的到期日；没有生效授权的保险公司两项都为空。浏览器：甲卡片“最近到期 2026-12-19 · 还剩 19 天”带 `is-warn`（颜色 `#8F5600`、加粗），乙卡片“最近到期 2027-06-17 · 还剩 199 天”为普通灰色 | 通过 |
| 6 | 整个过程 `farm.business_users` 没有为大屏幕账号新增任何一行 | 从建大屏幕账号前到全部流程结束：`farm.business_users` 4128 → 4128，没有新行；全库 47 个大屏幕账号，没有任何业务人员关联到它们，它们在 `iam.user_organization_scopes` / `iam.user_station_scopes` / `iam.function_permission_sets` 都是 0 行（浏览器建的那个之后再查仍为 0） | 通过 |

**附加检查**

| 检查 | 结果 | 结论 |
|---|---|---|
| 一直登录只对大屏幕账号：平台超管账号密码登录的会话、保险人员扫码登录的电脑会话 | 都是空闲 15 分钟、最长 8 小时 | 通过 |
| 大屏幕账号调本人设置类接口 | `GET /insurer/me/alert-channels`、`PATCH /insurer/me`、`POST …/wechat-oa/bind-token`、`DELETE …/wechat-oa`、`POST /insurer/me/alert-subscriptions` 全部 404 `RESOURCE_NOT_FOUND` | 通过 |
| 大屏幕账号带 `as_insurer`（自己这家保险公司） | 除下载外每个 `/insurer/` 路由都 404 | 通过 |
| 大屏幕账号的文件凭据给保险人员用 | 大屏自己用 200 且字节就是那张照片；给保险人员扫码电脑用 404、给小程序用 404；反过来保险人员电脑的凭据给大屏用也 404 | 通过 |

结论：6 条验收全部通过，附加检查全部通过，没有发现问题。

## 5. 上线前闸门与遗留

- 077 和 074–076 一起，在生产备份演练库（55859）上执行、回退、再执行，前后核对 `farm._history_contract_ok()` 为真、哈希不变。要用户授权。
- 上线顺序：数据库 070–076 → 077 → 后端（API 与全部 farm worker）和 admin-web；后台 nginx 新增 4 条（`docs/DEPLOYMENT.md` §16.9）。本期不改小程序。
- 回退 077 会停用全部保险大屏幕账号；回退前要存下登记名单才能恢复（§16.9）。
- 各任务审查留下的 Minor 见 `.superpowers/sdd/INSURER_ACCESS_PHASE5_PLAN_20261129/progress.md`，留给终审。
