# 锦鲤通道第 1 步 联调验收记录（2026-11-26）

- 后端 + 平台后台：`claude/koi-channel` @ `8fcbb2a`（基线 `b754411`），迁移 040–042。
- 小程序：`claude/mini-koi` @ `2760cb4`（水产基线 `9c317b4`）。
- 测试库：本机容器 `huahai-koi-pg16`（127.0.0.1:55831，库 `huahai_farm_local_20261015`，已到 042；`farm._history_contract_ok()` 本地一开始就是 false）。
- 没有部署、推送、上传小程序，没有调用百炼（koi-routine 运行时三个模型开关都没设，摘要走规则文字）。

## 结论

| 结果 | 数量 |
|---|---|
| PASS | 23 |
| FAIL | 2 |
| NOT RUN | 3 |

两项不通过：**20 口鱼池的鱼池列表要 41–46 秒（小程序请求 20 秒超时）**；**水产公司“首页显示指标”设置里多出硝酸盐 / ORP**。缺陷清单见文末。

## 验收场景（怎么造的数据）

验收脚本放在 `/private/tmp/claude-501/koi14/`（不提交）：

- `scene.py create 20`：用库属主连接新建一家锦鲤公司（`business_type='KOI'`）、一个基地（上海时区）、一个分组、20 口塘（`unit_type='POND'`，1–20 号锦鲤池）、一个场长（MANAGER，全公司，另授 `iot.alerts.configure`）、一个只看成员（OBSERVER）。每口塘一个测点 + 测点绑定、一个盒子（凭据→ACTIVE）、一份已上报的配置（一个多参数探头，水温 41201 / 溶解氧 41206 / pH 41202 / 氨氮 41207 / 亚硝酸盐 41208）。
- 读数直接写进 `iot.channel_ingest`（`state='STORED'`、`source_type='DEVICE'`、`quality='GOOD'`）并维护 `iot.channel_public_latest`：每路每 5 分钟一条，覆盖 48 小时，每口塘 5 路 × 577 条，共 57,700 条。水温 20±1.5℃、pH 7.6±0.15（按上海时间 14 点为峰的日变化）、氨氮 0.05、亚硝酸盐 0.03、溶解氧 7.6±0.6；**1 号池溶解氧两段低于 5**（4.2 mg/L：约 7 小时前持续 1.5 小时，以及最近 45 分钟一直在 4.2）。`scene.py topup` 每次检查前补一条“当前”读数。
- 读数链路全部走真实 SQL：`farm.overview_iot`、`farm.iot_unit_telemetry`，没有任何替身。
- `collect.py`：之后用真实的采集归属流程（`collection_service.deploy` 把盒子部署到塘 + `collection_service.register` 登记探头）把 20 个盒子接到各自的塘；为此给场长补授了 `collection.deploy`、`collection.register`。
- 接口通过 `create_farm_app(运行库连接 huahai_farm_runtime, local_test_mode=True)` + `TestClient` 调用（与现有 postgres 用例同一种起法）；例行任务和评估用真实命令行 `python -m huahai_iot_farm.runtime_tasks --task … --execute --once`（`HUAI_FARM_ENABLED=true`，DSN / 口令文件 0600，私有目录 0700）。
- 验收完把这家公司改回水产养殖并停用（`status='INACTIVE'`），数据留在库里（公司 `755bee81-47e5-4735-bb97-d0efd83dcd54`）。

## 一、锦鲤后端全链路（真实读数）

| # | 检查 | 结果 |
|---|---|---|
| A1 | `GET …/bootstrap`：`organization` = `{organization_id, name, business_type:"KOI"}` | PASS |
| A2 | `GET …/koi/pools`：20 口池，`ranges_version=2026-11-25.1`；1 号池 `danger_count=1`（溶解氧），其他池 0/0 | PASS（功能）；耗时见 D1 |
| A3 | `GET …/units/{1号池}/koi/board`：4 组 18 项；水温 21.06 优秀、**溶解氧 4.2 危险**、pH 7.71、氨氮 0.05 正常、亚硝酸盐 0.03；硝酸盐 / ORP / 盐度 / 浊度 / 蓝绿藻 / 电导率 / TDS 显示“未接入”；非离子氨 0.0011（由真实氨氮、pH、水温算出）；水温日变化 3.0、pH 日波动 0.3（由 24 小时真实序列算出）；KH / GH / 余氯“还没测”；`can_submit_manual=true`、`can_configure_alert=true`；摘要 `null`（例行任务前） | PASS |
| A4 | `GET …/koi/indicators/{do,tan,nh3,ph_swing,kh}?range=1d/3d/7d/30d` 共 20 次全部 200。溶解氧 1d：48 个点、`day_stats` 最低 4.2（时间对得上低氧段）、最高 7.9、比上一小时 −3.7；`bands` 含危险档；`texts` 三段（是什么 / 影响 / 怎么做）齐全；`related` 有水温、pH 等。pH 日波动 1d 无曲线（设计如此），3d 2 个点（11-24 只有 6.6 小时数据，按不足 12 小时剔除，正确）。KH 无探头曲线、`manual_allowed=true` | PASS |
| A5 | 手工填数：KH 120（优秀）、KH 40（危险）、**余氯 0.1 → `warning`“检出余氯，对锦鲤有毒：请立即停止进水并除氯。”**、余氯 0 无警告；溶解氧手工填 → 422“这个指标不能手工填写”；只看成员填 → 403；测量时间晚 1 小时 → 422；作废 KH 40 → 200 `voided:true`，列表里该条 `voided:true`，看板 KH 回到 120 | PASS |
| A6 | `koi-routine` 例行任务（真实命令行，rc=0）：第一次运行时探头还是旧式测点绑定（未走采集登记），默认预警开启 0 条（见观察 O1），20 口池各生成 1 条摘要（`source=RULE`，1 号池：“过去 24 小时有 1 项指标需要留意：溶解氧最低到 4.2 mg/L（危险）。”其他池：“过去 24 小时各项指标都在正常范围。”）。接上采集登记后再跑一次：**开启 100 条 = 20 池 × 5 个有探头的指标**，全部 `enabled=true`、只有预警线（水温 4–30、pH 6.5–9.0、溶解氧 ≥5、氨氮 / 亚硝酸盐 ≤0.25）、**严重线全为空**；没有探头的硝酸盐等未开启；`farm.koi_alert_seeded` 100 行；摘要仍为 20 条（同一天不重复生成）。看板出现当天摘要；溶解氧详情 `alert_line={low:5, high:null}` | PASS |
| A7 | `evaluate` 评估（真实命令行，rc=0）：第一轮记下越线开始时间，持续 5 分钟后第二轮 → `farm.alerts` 新增 1 条 `WATER / 41206 / WARNING / ACTIVE`，`threshold_text=低于 5 mg/L`，`critical_since` 为空。`notifications` 通知任务（rc=0）：只规划了 `MINIAPP` 和 `WECHAT_OA` 两条（本地通道未配置，状态 SKIPPED），**没有短信** | PASS |
| A8 | 只看成员：看板 200、`can_submit_manual=false`、`can_configure_alert=false`，详情 `can_submit_manual=false`；`range=2d` → 422；未知指标 → 404 | PASS |

## 二、水产养殖不变

无法在同一个库上跑基线代码（基线不认识 040–042 的结构），改为：在水产公司（本地演练公司）上逐个接口扫描响应里是否出现任何锦鲤新增内容（`koi`、`KOI`、`锦鲤`、`41212`、`41213`、`鱼池`、`硝酸盐`、`ORP`），除 `bootstrap.organization.business_type` 外不允许出现。脚本 `aqua.py`，场长和养殖员各跑一遍。

| # | 检查 | 结果 |
|---|---|---|
| B1 | `bootstrap.organization` 只比基线多 `business_type`，值为 `AQUACULTURE` | PASS |
| B2 | `/me`、`/me/companies`、`/role-definitions`、`…/members`、`…/alert-settings`、`…/units/{id}/alert-items`（选项与默认值里没有 41212/41213；扫描命中的“亚硝酸盐”和一个含 41212 的 UUID 是误报）、`…/overview`：都没有锦鲤内容。`/permissions`、`/members/{id}/permissions`、`/me/managed-members` 对这两个职责是 403，与基线职责一致 | PASS |
| B3 | `GET …/overview-settings`（平台后台“首页显示指标”设置）的 `metric_options` **多了 41212 硝酸盐、41213 氧化还原电位（ORP）** | **FAIL → D2** |
| B4 | 水产公司调 6 个锦鲤接口（列表、看板、详情、手工列表、手工提交、作废）全部 409 `KOI_ONLY`（场长、养殖员都试） | PASS |
| B5 | 把验收锦鲤公司改回水产养殖（库属主直接改列，与测试夹具同法）：bootstrap 变 `AQUACULTURE`；6 个锦鲤接口全部 409 `KOI_ONLY`；`koi-routine` 拒绝运行（rc=1）；已自动开启的 5 条预警线保留（设计如此） | PASS（附观察 D5） |
| B6 | 小程序同一个人切到水产公司，菜单 / 工作台 / 我的塘 / 照片 / 我的 逐页与基线 9c317b4 对照 | NOT RUN（需要人在开发者工具或真机上看，见第六节） |

## 三、回退演练（只在临时副本上）

| # | 检查 | 结果 |
|---|---|---|
| C1 | `CREATE DATABASE koi_rollback_scratch_20261126 TEMPLATE huahai_farm_local_20261015`；依次执行 `rollback/042_…_down.sql`、`041_…_down.sql`、`040_…_down.sql`（`psql -v ON_ERROR_STOP=1`），每步后检查对应表 / 列确已消失；再依次执行 040、041、042，对象全部回来。`pg_dump -s` 与原测试库对比：**除 `\restrict` 随机串外完全一致**（79,579 行）。再把 040–042 重放一遍、每个回退脚本连跑两遍，全部成功（可重复执行）。`farm._history_contract_ok()` 前后都是 false，没有变化。临时库已删除 | PASS |
| C2 | 带数据回退：在有锦鲤公司、222 条手工读数、20 条摘要、100 条自动开启预警线的副本上回退 042→041→040 全部成功；已开启的 `farm.alert_items` 保留（与 042 回退说明一致）；重放后该公司回到 `AQUACULTURE`（040 回退说明已写明）。`_history_contract_ok()` 不变。临时库已删除 | PASS |

## 四、性能（20 口鱼池，同一基地，每池 5 路 × 48 小时、5 分钟一条）

| # | 接口 | 耗时 | 结果 |
|---|---|---|---|
| D1 | `GET …/koi/pools` | 41.0 / 41.0 秒（旧式测点绑定时），45.3 / 46.6 秒（接入采集登记后） | **FAIL → D1** |
| D2 | `GET …/units/{id}/koi/board` | 2.34 / 2.36 / 2.39 / 2.47 秒 | PASS |
| D3 | `GET …/koi/indicators/…` | 溶解氧 4.3–5.4 秒；氨氮 4.4–5.5 秒；非离子氨 8.3–12.4 秒；pH 日波动 2.2–4.6 秒；KH 2.1–2.3 秒 | PASS（偏慢，见 D3） |

分解：`koi_board._probe_readings`（一次 `farm.overview_iot`）20 口池只要 0.43 秒；慢在每口池各调 2 次 `farm.iot_unit_telemetry`（水温、pH 的 24 小时序列，算日变化），本库数据量下每次约 1.1 秒（24 小时窗口：1.09–1.14 秒；3–30 天窗口：1.9–2.1 秒），一口池约 2.1 秒，20 口池线性累加到 41 秒以上。

## 五、自动化测试

| # | 命令 | 结果 |
|---|---|---|
| E1 | `.venv/bin/python -m pytest tests/farm -q -k koi --continue-on-collection-errors` | 172 passed、1 failed、1 collection error。失败的 `test_koi_business_type_040_postgres.py::test_column_default_and_check` 是因为库里此时有验收用的锦鲤公司（见 D6）；把它改回水产后整个文件 8 passed。收集错误是 `tests/farm/test_channel_calibrations_postgres.py` 单独收集 `tests/farm` 时 import 不到 `tests/admin` 下的模块，本分支没改过这两个文件，与锦鲤无关。PASS |
| E2 | `.venv/bin/python -m pytest tests/admin/test_farm_deployment_assets.py tests/farm/test_alert_settings_postgres.py tests/farm/test_role_system_013_postgres.py -q` | 50 passed、2 failed（`test_farm_map_covers_only_current_formal_method_paths`、`test_farm_admin_proxy_adds_only_integrated_routes_and_preserves_legacy_map`，day / version 参数，已知旧失败）。PASS |
| E3 | 平台后台 `npm test`（node_modules 用同 lock 的 koi-t2 工作树，临时软链，跑完已删） | 整套运行有 8–10 个失败，且每次不同（2717 / 1997 个用例两次运行数都不一样，负载下超时抖动）。逐个核对：`ScreenDisabledEntries.test.tsx` 5 个失败在基线 `b754411` 上同样失败；`PeopleFlow.test.tsx`、`DeviceBoardWorkspace.test.tsx` 单独跑全部通过。基线整套也有 12 个失败（另一些文件）。没有锦鲤引入的失败。PASS |
| E4 | 平台后台 `npm run typecheck` / `npm run build:api` / `npm run build:demo` | 全部通过。`npm run build`（不带模式）按设计要求先设 `VITE_ADMIN_MODE`，直接退出 2，与基线一致。PASS |
| E5 | 小程序 `npm test`（TAP） | 336 个，275 通过、61 失败；与基线 `9c317b4`（同样 336/275/61）**按名字逐条比对完全相同**，没有新增失败。PASS |
| E6 | 小程序 `node --test --test-reporter=tap ../tests/koi-*.test.cjs`（7 个文件） | 47/47 通过；全部 `*.test.cjs` 199/199（基线 152/152）。PASS |
| E7 | 小程序 `npm run check` | 现有脚本在 `pages/reports/index.wxml missing handler reload` 处直接中止（基线一样）。另用不提交的改写版（失败不中止、把分包页面也算进路由和事件检查）跑了两边：新旧都是同样 12 条旧失败（报告页 6 条、平台分包 6 条），锦鲤首页 / `koi/metric` / `koi/manual` 的事件处理全部对上；本机装了开发者工具，原生 `wcc` / `wcsc` 编译 77 个 WXML / 83 个 WXSS 全部通过（基线 73 / 79）。PASS |

## 六、没有跑的（需要人看）

| # | 项目 | 原因 |
|---|---|---|
| F1 | 小程序界面走查 | 开发者工具已登录、CLI 能启动 IDE 服务，但截图要 `cli auto` + `miniprogram-automator`（本机没有，要另外下载），且小程序登录要微信 code 换会话，本机后端没有真实小程序密钥，做不了非交互登录。按要求不做图形界面自动化。 |
| F2 | 平台后台浏览器检查（Task 2 第 4 步：开锦鲤公司、改类型、改回水产的文案） | 需要平台管理员登录真实后台；接口层由 `tests/admin` 覆盖，本次用库属主直接改列代替。 |
| F3 | 同一个人在水产公司逐页对照基线（B6） | 同 F1。 |

留给人工的清单（开发者工具指向本机或测试服后端，用锦鲤公司管理员登录）：

1. 锦鲤首页：底部菜单只有“鱼池 / 我的”；多口池时的切换；18 项分四组，“未接入”“还没测”“缺少××数据”的占位样式；溶解氧危险的颜色；当天摘要卡片（规则文字，不显示“· AI”）；余氯 / KH 提示条。**多池时首页加载是否超时（见 D1）**。
2. 指标详情：1d / 3d / 7d / 30d 四个范围的曲线、危险区和预警线、pH 日波动 1d 无曲线时的空状态、当天分析 7 格、说明文字三段、关联指标、“去填数”只对能手工填的指标出现。
3. 手工填数页：KH、GH、余氯填写；余氯大于 0 的警告弹窗；最近 10 条与作废；只看成员看不到保存。
4. “我的”：鱼池管理、设备与报修入口；职责名称显示。
5. 切到水产公司：菜单、工作台、我的塘、照片、我的，与基线 9c317b4 逐页对照无变化；把锦鲤公司改回水产后重新进入，回到水产界面。

## 七、缺陷（按严重程度）

**D1（高）鱼池列表随池数线性变慢，20 口池 41–46 秒，超过小程序 20 秒请求超时。**
- 位置：`src/huahai_iot_farm/koi_board.py:346-367` `pools()` 对每口池调 `unit_items()`（`:336-341`），后者每次跑 `_day_series()`（`:324-333`），每口池 2 次 `farm.iot_unit_telemetry`（各约 1.1 秒），只为算列表上的注意 / 危险数。小程序超时：`miniprogram/services/api.js:40`（`timeout: 20000`）。
- 复现：同一基地 20 口池、每池 5 路 48 小时 5 分钟一条（共 57,700 条读数），`GET /organizations/{org}/koi/pools` → 41.0 秒（两次），接入采集登记后 45.3 / 46.6 秒。按约 2 秒一口池，约 10 口池就会超时；真实探头 30 秒上报一次，同一窗口内读数是本次的 10 倍，会更慢。

**D2（重要）水产公司“首页显示指标”设置里多了硝酸盐（41212）和 ORP（41213），违反“现有水产养殖公司界面不变”。**
- 位置：`src/huahai_iot_farm/overview.py:57-64`（`metric_options()` 直接取指标目录，没有按公司类型过滤；第 4 步只给提醒设置过滤了，`alert_settings.py:31,61`）。平台后台 `admin-web/src/FarmOverviewSettings.tsx` 在用这个接口。
- 复现：水产公司场长 `GET /organizations/{org}/overview-settings` → `metric_options[25]={code:41212,label:"硝酸盐"}`、`metric_options[26]={code:41213,label:"氧化还原电位（ORP）"}`。本地是静态指标目录，生产要等 `register_koi_metric_catalog.py` 把两项登记成 READY 后出现。
- 同样直接用全目录、未做 HTTP 验证（代码阅读）：`pond_alerts.py:142-143,188,277`（塘预警规则的指标选项）、`alert_rule_center.py:351,1362,1616`、`alert_rule_imports.py:133`、`quality_reports.py:165`（`species_alerts.metric_options`）。这些若仍有页面在用，也会给水产公司多出两项。

**D3（中）指标详情偏慢。** 非离子氨 8.3–12.4 秒（氨氮、pH、水温三条序列 + 当天分析，约 9–12 次读数查询）、溶解氧 / 氨氮 4–5.5 秒，同一基地数据更密时会逼近 20 秒超时。位置：`src/huahai_iot_farm/koi_detail.py`（`_series`、`_day_stats`，与 D1 同一个读数函数成本）。

**D4（小）鱼池列表按名称字符串排序，“10号锦鲤池”排在“1号锦鲤池”前面。** 位置：`src/huahai_iot_farm/koi_board.py:355`。复现：池名 1–20 号，`GET …/koi/pools` 返回顺序 10、11、…、19、1、20、2、…。

**D5（小）锦鲤公司改回水产后，提醒设置的条目里仍有 41212 / 41213 两行（未开启，来自锦鲤默认值），但指标选项里已经没有这两项。** 位置：`src/huahai_iot_farm/alert_settings.py:93-95`（`_default_rows` 不按公司类型过滤）。复现：B5 之后 `GET …/units/{1号池}/alert-items` → `items` 含 `(41212, enabled=false, ≤80)`、`(41213, enabled=false, 200–500)`，`metric_options` 不含。

**D6（小，测试）`tests/farm/test_koi_business_type_040_postgres.py:225-227` 断言整个库里没有任何非水产公司。** 库里只要有一家真实的锦鲤公司（比如测试服验收之后，或本次验收场景）就失败。复现：本次 E1。

### 观察（不算缺陷，供决定）

- **O1**：看板、鱼池列表、每日摘要会显示“旧式测点绑定”（只有 `farm.unit_point_bindings`、没走采集登记）的探头读数，而默认预警自动开启和预警评估只认采集登记过的探头（`alert_settings._probe` 要求 `resolution_state=RESOLVED`）。这样的鱼池会显示“危险”，但不会自动开预警线、也不会出预警。与现有水产的提醒设置口径一致（设置页显示“未绑定”）；如果锦鲤公司的探头都走采集登记则不受影响。
- **O2**：本次锦鲤读数质量合格、`source_type=DEVICE`；看板对非 GOOD 读数显示“读数异常”的路径没有用真实数据测。

## 八、可复现命令摘要

```
# 场景（库属主连接，只新建 UUID 数据）
.venv/bin/python /private/tmp/claude-501/koi14/scene.py create 20
.venv/bin/python /private/tmp/claude-501/koi14/collect.py 20
.venv/bin/python /private/tmp/claude-501/koi14/scene.py topup
# 例行任务 / 评估 / 通知（各跑一轮）
HUAI_FARM_ENABLED=true HUAI_FARM_POSTGRES_DSN_FILE=… HUAI_FARM_POSTGRES_PASSWORD_FILE=… HUAI_FARM_PRIVATE_STORAGE_ROOT=… \
  .venv/bin/python -m huahai_iot_farm.runtime_tasks --task koi-routine --company-id <org> --actor-id <user> --interval-seconds 600 --execute --once
  （evaluate 用 --interval-seconds 30，notifications 用 60）
# 回退演练
CREATE DATABASE koi_rollback_scratch_20261126 TEMPLATE huahai_farm_local_20261015;
psql -X -v ON_ERROR_STOP=1 -d koi_rollback_scratch_20261126 -f sql/baseline/next/rollback/04{2,1,0}_…_down.sql；再 -f sql/baseline/next/04{0,1,2}_….sql
pg_dump -s 两库后 diff；DROP DATABASE
```

## 九、最终修复后复测（2026-11-26）

最终审查修复（后端 `fc9a6d2`…`9c6bd37`）之后，用同一个验收场景复测 D1 / D2 / D3：同一家公司 `755bee81-…`
（复测时临时改回锦鲤并启用，测完照旧改回水产养殖并停用）、同样的 20 口池与 57,700 条读数，
先 `scene.py topup` 补一条当前读数，再用同一套 `client.py`（`create_farm_app` + `TestClient`，运行账号连接）每个接口连调 3 次。
另把 `koi_board._telemetry_rows` 包一层计数，记下每次请求调了几次 `farm.iot_unit_telemetry`。

| # | 接口 | 修复前 | 修复后（3 次） | `farm.iot_unit_telemetry` 次数 | 结果 |
|---|---|---|---|---|---|
| D1 | `GET …/koi/pools`（20 口池） | 41.0–46.6 秒 | 1.08 / 1.09 / 1.10 秒 | 0（原 40） | **PASS** |
| D2 | `GET …/units/{id}/koi/board` | 2.34–2.47 秒 | 2.24–2.40 秒（1 号池）、2.27–2.31 秒（6 号池） | 2（水温、pH 日变化） | PASS（未改） |
| D3 | 溶解氧详情 1d | 4.3–5.4 秒 | 1.24 / 1.28 / 1.29 秒 | 2（原 5） | PASS |
| D3 | 非离子氨详情 1d | 8.3–12.4 秒 | 3.18 / 3.58 / 3.84 秒 | 6（原 11） | PASS |
| D3 | 氨氮详情 1d | 4.4–5.5 秒 | 1.29 秒（三次相同） | 2 | PASS |
| D3 | 溶解氧详情 7d | — | 3.37–3.40 秒 | 3 | PASS |
| D3 | 非离子氨详情 7d | — | 9.55–9.62 秒 | 9 | PASS（偏慢，三路 × 曲线 / 当天 / 上周） |
| D3 | pH 日波动详情 7d | 2.2–4.6 秒 | 4.28–4.50 秒 | 3 | PASS |
| D3 | KH 详情 1d | 2.1–2.3 秒 | 0.22–0.24 秒 | 0 | PASS |

- 鱼池列表：20 口池按名字数字排序（1号 … 9号、10号 … 20号，原来是 1、10、11…）；1 号池 `danger_count=1`（溶解氧）与验收时一致。
  列表不再取 24 小时序列，注意 / 危险项数不含“水温日变化”“pH 日波动”两项（看板照常有）。
- 1 天曲线的正确性：在真实读数上对 3 口池的溶解氧、水温、非离子氨逐一比对“当天分析的 294 段原始行重新分成 48 段”与
  “直接按 48 段查询”，结果全部相同（各 47 个点）。
- 水产公司首页指标设置（B3 / 原缺陷 D2）：各处给公司看的指标目录已去掉 41212 / 41213，保存时选它们 422；
  见 `tests/farm/test_koi_metric_visibility_postgres.py`（本地静态目录里这两项可用，相当于生产登记后的情形）。
- 剩余偏慢的是非离子氨 3 / 7 / 30 天详情（约 10 秒，9 次读数查询），每次读数查询的成本随整个基地的数据量增长，
  结构性优化留待真实上报频率下的性能测试（最终审查 I1 的结构部分，未在本轮做）。
