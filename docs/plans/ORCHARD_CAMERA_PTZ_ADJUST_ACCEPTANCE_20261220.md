# 后台调果园球机（平台部分）本机验收记录（2026-12-20）

状态：**平台部分 6 个任务本机完成。用模拟盒子在真数据库上走通一轮调整：转到预置位 → 左移 → 拉近 → 存为预置位 → 结束。后台网页的浏览器走查和截图待补。未推送、未部署、未执行生产迁移。**

设计：`ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md`；计划：`ORCHARD_CAMERA_PTZ_ADJUST_PLAN_20261220.md`（Task 6）。
代码：分支 `claude/camera-ptz-adjust-design-20261220`，基于 main `18688037`（已含大屏看照片的迁移 148，所以本功能用 149）。上线步骤见 `DEPLOYMENT.md` 第 30 章。

一次性脚本和输出在 `.local/acceptance/camera-ptz-20261220/`（不进 git）。按用户要求只测主流程和权限安全。

## 1. 各任务的提交

| 任务 | 内容 | 提交 |
|---|---|---|
| 设计、计划 | 设计稿、两项用户决定、开发计划、迁移改号 149 | `c4e64b48` `bbbfc418` `32b948c7` `fd89ed9b` `32d30ec6` |
| 1 | 迁移 149：指令表、预览图表、下发和收结果的库函数；回退脚本 | `c9e2c9ce`，审查后修 `611d67bf` |
| 2 | 农事接口：下指令、查结果、照片带方向调整记录、预览图权限 | `81afd2df`，审查后修 `4d33fd60` |
| 3 | 下发服务：签名发指令、收盒子回报 | `ff9b8bd8`，审查后修 `01f01d29` |
| 4 | 收图服务接预览图，7 天后自动清理 | `5c0d31e4` |
| 5 | 后台调整面板，照片历史标出方向调整 | `2d026645`，审查后修 `5b6a12fe` |
| 6 | 两层 nginx 放行预览图上传入口，农事路由计数补上调球机两条 | `9ffa26bb` |
| 6 | 本记录、部署步骤、文档登记 | 本次文档提交 |

每个任务都经过独立审查；1、2、3、5 各修了一轮，复审通过。

## 2. 模拟盒子走一轮

本机测试库是本工作区自己的容器（端口 55972，已执行到 149）。脚本 `test_ptz_box_sim.py` 用 pytest 跑，把这几样都用真的：

- 农事接口：真应用（TestClient），真运行账号，公司场景由已有测试夹具建（一家“示例果园”、一块地“龙眼园”、一台测试盒子、1 号球机、预置位 1“全景”）；
- 下发服务：真 `CameraPtzControlService` + 真库函数（下发账号），只把 MQTT 换成记下消息的假发布器；
- 收图服务：真应用（TestClient）+ 真库函数（收图账号），盒子钥匙是测试用假钥匙；
- 盒子：脚本自己扮演，hello 走线上同一个库函数 `sensor_control_register_hello`。

造场景时补的两样（都只在本机库里）：盒子的接入身份（测试盒子的写法，同迁移 149 的用例）；公司的系统任务身份（收图要用，否则回 503 `NOT_READY`，同第 1 期验收）。

结果：**1 passed**（约 5 秒）。每一步：

| 步 | 操作 | 结果 |
|---|---|---|
| 1 | 盒子发 hello，带 `camera_ptz_v1: true` | 库里记下启动轮次，下一个序号 1 |
| 2 | 后台 `POST camera-ptz` 下 `GOTO` 预置位 1 | `PENDING` |
| 3 | 下发服务 `dispatch_one` | 发到 `…/desired`，qos 1、不保留；用 `verify_control_envelope(kind=CAMERA_PTZ)` 验签通过，序号 2；内容只有动作、相机编号、预置位、方向、步子、有效期，没有地址和密码；`GET` 显示 `SENT` |
| 4 | 盒子传预览图（640×360 JPEG）：签名 `POST camera-previews` → `PUT …/content` | `UPLOAD`、204；文件落盘，内容一致 |
| 5 | 盒子回 `OK`（水平 100、俯仰 -5、变倍 1） | 入库；同一条回报再来一次被丢掉（qos1 重发）；`GET` 显示 `OK`、位置、预览图编号 |
| 6 | `STEP LEFT SMALL`（序号 4）+ 预览图 + 回 `OK`（水平 95） | 同上，全部通过 |
| 7 | `STEP ZOOM_IN SMALL`（序号 6）+ 预览图 + 回 `OK`（变倍 2） | 同上 |
| 8 | `SAVE`（序号 8）+ 回 `OK`，再重发一次 | 视角从 1 个版本变 2 个（重发没有多加）；指令行记下新版本编号；照片接口的 `adjustments` 有一条：调整人、调整后 95 / -5 / 2、调整前 100 / -5 / 1（取 30 分钟内同一人最近一次成功的转到预置位）；相机接口里视角的 `adjusted_at` 和它一致 |
| 9 | `END`（序号 10）+ 回 `OK`（不带位置） | `OK`，位置为空 |

序号每次跳 2，是照约定故意空一个。脚本结束时由夹具删掉本公司的指令、预览图和预览资产（视角表只追加，留着）。

## 3. 截图：待补

后台网页的浏览器走查由主会话另做，补这三张：

1. 调整面板显示预览图；
2. 存好后视角列表里显示“方向最后调整”；
3. 照片历史里有“方向调整”分隔线。

## 4. 测试

命令照 CI 的写法（`python -m pytest`，全量另带遥感依赖锁文件），本机库同上。完整输出在 `.local/acceptance/camera-ptz-20261220/`。

| 范围 | 命令 | 结果 |
|---|---|---|
| 部署示例 | `pytest tests/admin/test_farm_deployment_assets.py` | 36 passed |
| 农事全量 | `pytest tests/farm --continue-on-collection-errors` | 4559 passed，119 failed，109 errors，875 skipped（26 分 42 秒） |
| 全量 | `pytest`（全部目录） | 8633 passed，137 failed，108 errors，1378 skipped（36 分 31 秒） |
| 网页单测 | `VITE_ADMIN_MODE=demo npx vitest run --retry 1` | 3042 passed，8 failed |
| 网页类型检查 | `npm run typecheck`（`tsc -b`） | 通过 |

**调球机和摄像头相关的用例全部通过**，失败和报错里没有一条带 camera 或 ptz。

失败怎么核对的：

- 全量的 245 条失败/报错里，12 条在 `scripts/ci/known_failures.txt`。其余 233 条几乎都在 `tests/farm`（CI 不跑这个目录，清单也不收它），另有 5 条是要数据库的 `tests/farm_integration`、`tests/billing`、`tests/admin` 用例。
- 把这 233 条拿到 `origin/main`（`2dc4a1ad`）的临时工作区、连同一个库再跑：230 条同样失败。剩下 3 条（`test_alert_cases_postgres::test_list_counts_and_order`、`test_koi_fish_044_postgres` 两条）在本分支单独跑都通过，是全量时受前面用例留在共用库里的数据影响。
- 农事全量单独跑多出 3 条：`test_channel_calibrations_postgres.py` 单独跑 `tests/farm` 时导不进 `tests/admin` 的模块（只在单跑这个目录时出现）；`test_koi_fish_044_postgres::test_tables_have_forced_rls_and_narrow_grants` 单独跑通过；`test_alerts_v2_schema_postgres::test_company_managers_exclude_system_task_actor` 是全量期间别的用例给固定的测试公司留了一个系统任务身份（创建时间在全量运行中，不是本次模拟脚本建的）。这三个文件本分支都没改。
- 主要原因是共用测试库：不少老用例写死别的容器端口（55461、55811），老迁移的演练会重放旧的文件用途清单（库里已有摄像头照片，CHECK 不过），090 等回退因为库里有数据被拒。和本功能无关。
- 网页 8 条失败正好是 `scripts/ci/known_failures_web.txt` 里的两个文件（`CommandScreen.aeration` 3 条、`ScreenDisabledEntries` 5 条）。

Task 6 顺带发现：农事路由计数的用例断言 401 条，Task 2 加了 2 条调球机路由后没改，单跑 `test_farm_deployment_assets.py` 会失败（路由集合本身和接口一致）。已改为 403，和 nginx 两段一起在 `9ffa26bb` 提交。

## 5. 模拟盒子覆盖了什么，没覆盖什么

覆盖了：hello 声明能力 → 下发验签 → 预览图上传 → 回报入库 → 查结果，四种动作各一次；回报重发只入一次、存预置位只加一个视角版本；调整记录的“调整前”取法。

两个人同时调、盒子没装新程序或离线、迟到或伪造的回报、别家公司拿预览图编号下载，这些由 Task 1–4 的自动测试覆盖，这次没有在模拟里重复。

没覆盖（留给盒子计划）：

- 真盒子、真球机：盒子程序还不认 `CAMERA_PTZ`，hello 也不报 `camera_ptz_v1`；
- 俯仰、变倍的单位、正负方向和上下限，`SMALL`/`LARGE` 在盒子上换算成多少；
- 整点拍照时回 `BUSY_ROUND`、继电器供电回 `RELAY_POWERED` 等失败码的真实触发；
- 真 MQTT（broker、ACL）、两层 nginx、真浏览器（截图待补）。

## 6. 审查时暂缓的小问题

都是审查评为“小问题”的，记下不改：

- 迁移 149：改 `created_at` 的保护没有单独的用例。
- 农事接口：照片里的调整记录不分页；同一个 `client_command_id` 两个请求同时到会回 409（沿用现有写法）；“盒子离线”用例每跑一次在共用测试库多留一个基地；公司为空时也回“盒子离线”（实际走不到）。
- 下发服务：领指令和清过期之间有毫秒级的先后（和 147 的试采一样）；开关关着时收到的调球机回报只在进程日志里记。
- 收图服务：清理失败的警告里带原因码或异常类名（固定的几个值，不含内容）。
- 后台面板：按钮灰掉时焦点会丢；提示文字没挂 `aria-describedby`；转到预置位结果不明时不会自动发“结束”；分隔线的几种边界情况。
- 裁定 6：`camera_ptz_for_result` 查相机时不加盒子条件。它只用来重算摘要；加了条件，相机换盒后真正执行过的回报会被丢掉。最坏情况是摘要对不上、回报被丢，不会错写。

## 7. 上线顺序

1. 备份，人工执行迁移 149（先在临时库演练：149 → 回退 → 149）；
2. 两层 nginx 加农事 2 条路由和预览图 2 个设备入口；
3. 发布后端（农事接口、收图服务）和网页；
4. 下发服务 `huahai-config-dispatch` 换到新代码（发布脚本不换它），开 `HUAI_CAMERA_PTZ_ENABLED`；
5. 盒子程序到位（白名单加 `CAMERA_PTZ`，hello 声明 `camera_ptz_v1`，远程装新程序）后才能真正用。

每一步都要用户当次同意（L2）。迁移撤不掉：只要有人调过一次，149 的回退就会拒绝（指令行是审计记录）。
