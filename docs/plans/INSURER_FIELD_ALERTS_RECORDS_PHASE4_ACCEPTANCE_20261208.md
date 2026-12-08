# 承保基地第 4 期（地块土壤预警、基地天气预警、种植记录）本机验收记录（2026-12-08）

状态：**本机联调 16 步全部通过；全量测试与 main 基线对照，本期新增失败 0（见第 3 节）；未部署。**
对应设计：`docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md` §10、§14 第 4 行；计划：`docs/plans/INSURER_FIELD_ALERTS_RECORDS_PHASE4_PLAN_20261208.md`。

代码：
- 平台：分支 `claude/insurer-phase45-plans-20261208`，本期提交 `24d5eba`、`ecb2286`（迁移 100）、`a6070b1`（迁移 101）、`854e1a9`（种植记录接口）、
  `f070519`（地块土壤预警）、`e79bc5d`（基地天气预警）、`2db80f4` / `4aaf0f0` / `9f0d8e0`（保险侧和提醒文字）、`dbf41dd`（后台网页）、
  `81b21df` / `d879c79`（报告），加本记录所在的白名单与验收提交。
- 小程序：另一仓库分支 `claude/mini-field-alerts-records-20261208`，提交 `37703db`、`909cea4`、`cc92e98`。本次没有改小程序，也没有上传。

**没有验证的**：真盒子、真气象站（读数按现有用例写 `iot.channel_ingest`，盒子用采集夹具的合法激活代替“设备到现场连上平台”）；
真实微信提醒下发（本机通道未配置）；小程序在开发者工具 / 真机里的页面（地块详情 → 记施肥带照片 → 列表 → 作废；保险账号看地块预警和种植记录），
以及小程序主包压缩体积是否仍 < 2 MB；后台网页的点击走查（网页只跑了 `tsc -b` 和 vitest，见第 3 节）；生产库、生产 nginx；迁移 100 / 101 的回退脚本（由 Task 1、Task 2 的用例来回执行过，本次只正向执行）。
本记录全部是本机测试库 + 本机进程的结果，没有连任何服务器。

---

## 1. 上线步骤（顺序不能换；每一步都要用户单独同意）

1. **合并**：平台分支合进 main；小程序分支合进小程序 main。
2. **执行迁移 100、101**（物联网服务器，按 `docs/DEPLOYMENT.md` 的迁移做法，先全库备份）：
   - `sql/baseline/next/100_field_weather_alerts.sql`：预警表加基地天气预警种类、保险提醒和任务评价范围接上地块与气象站；
   - `sql/baseline/next/101_planting_records.sql`：种植记录表。
   - 回退：先回代码，再 `rollback/101_planting_records_down.sql` → `rollback/100_field_weather_alerts_down.sql`。
3. **两层 nginx 白名单各加 3 条**（中继的 farm route map、边缘的 globals 文件，都插在 `$huahai_farm_route_allowed` 的 map 头后，先备份，两层 `nginx -t` 后 reload）。
   要加的 3 行就是 `deploy/farm/nginx-farm-route-map.conf.example` 里“第 4 期地块种植记录（迁移 101）”下面那 3 行：
   - `GET  /api/iot/farm/v1/organizations/{公司}/units/{单元}/planting-records`
   - `POST /api/iot/farm/v1/organizations/{公司}/units/{单元}/planting-records`
   - `POST /api/iot/farm/v1/organizations/{公司}/units/{单元}/planting-records/{记录}/void`
   本期其余改动都走已放行的路由（保险侧种植记录在现有 `/insurer/units/{单元}/records` 里，预警走现有 `/alerts` 系列），**admin 白名单不加**。
   `deploy/farm/nginx-admin-edge-farm-vhost.conf.example` **不用改**：边缘站点只 `include` farm 的 route map 和 locations，逐条路由只写在 route map 一处（两层装的是同一份 map）。
   公网验证：未登录 GET 401、POST 403 / 422，未登记路径仍 404。
4. **发后端**（`scripts/release/deploy.py`，10 个随发布切换的单元 + 可选单元）。评价进程 `huahai-farm-evaluate` 换新代码后才会评地块和天气。
5. **发网页**（admin-web 预警中心、保险大屏）。
6. **上传小程序**：**一定在后端发完之后**。小程序新页面调种植记录接口、读预警的新字段，后端没发时这些页面会 404 / 显示不全。

上线后要平台管理员做的（不做就没有东西可看）：
- 地块上的土壤盒子要完成**设备部署登记**和**探头登记**（探头绑到这块地），否则没有读数，土壤预警不会触发。
- 给地块档案补**土壤质地**和**田间持水量**，否则土壤干旱默认线不生效（pH 线照常生效）。
- 天气预警要气象站在线：线上那台气象站从 11-13 20:00 起就没再上报，要先到现场查。
- 地块的自设线由公司里能设提醒的人设（计划“建造者替用户定的”第 5 条，用户已在 12-08“可以开始”时同意）。

## 2. 本机联调（设计稿 §14 第 4 行）

### 2.1 环境

| 部分 | 做法 |
|---|---|
| 数据库 | 新起的干净容器 `huahai-p45b-pg16`（127.0.0.1:55942）：`HUAI_TEST_PG_NAME=huahai-p45b-pg16 HUAI_TEST_PG_PORT=55942 scripts/dev/live_test_db.sh up`。脚本停在 `next/024`（“024 requires contract90”，已知），之后按顺序手动执行 `next/025` → `101`，再建审计库 `huahai_farm_audit_live`、写 `.local/farm-dev/` 的四个连接文件。没有用 55801 / 55461，也没有用之前多次写脏的 55941。 |
| 后端 | 本机 uvicorn 起 `create_farm_app`（127.0.0.1 随机端口，真实 HTTP，`huahai_farm_runtime` 角色连库），所有公司侧、保险侧接口都走这个端口。 |
| 评价、报告 | 和后台进程同一做法：`farm.runtime_task_scopes('evaluate')` 选到公司 → `farm.ensure_runtime_task_actor` 取任务账号 → `runtime_tasks.evaluate_once`；报告走 `runtime_tasks.run_once('ai-reports')`（AI 开关关）。 |
| 造数 | 一家新养殖公司（随机假名），东平基地两口塘 + 一块“荔枝一区”地块；一家保险公司和一个查看人员。盒子走正式的设备部署登记（`collection_service.deploy` 部署到地块 / 塘口 + `register` 登记探头），读数写 `iot.channel_ingest`；气象站照 `tests/farm/weather_scene.py`。 |
| 网页 | 没有起。网页只跑 `tsc -b` 和 vitest（第 3 节）。 |

脚本与证据（`.gitignore` 忽略，只留本机）：`.local/p4-acceptance/test_liantiao_p4.py`、`result.json`（逐步结果）、`result.pdf` / `result.txt`（报告 PDF 与全文）。

### 2.2 逐条结果

时间点：保险期 2026-11-08 起，第 1 期 11-08 至 12-07（已到期）；事件放在 12-07 10:00 前后。

| # | 走查 | 结果 |
|---|---|---|
| 1a | 地块土壤 pH 4.4 持续 61 分钟（国标线，不用自设线）→ 公司预警列表出一条 | ✅ 标题“土壤预警”，指标“土壤pH”，说明“低于 4.5（中度及以上酸化，参照 HJ 964-2018）”，单元类型地块 |
| 1b | 认领 | ✅ 处理状态 CLAIMED |
| 1c | 处理：选塘口措施“开增氧机”被拒，选“调节酸碱度”通过 | ✅ 422 VALIDATION_FAILED / HANDLED |
| 2a | 气象站近 24 小时雨量 52 mm → 基地一条暴雨预警；连评两轮仍一条 | ✅ 标题“暴雨预警”，不挂单元，说明“近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）” |
| 2b | 天气预警详情里不出现“设备” | ✅ |
| 2c | 认领、处理（措施“排水”） | ✅ HANDLED |
| 2d | 荔枝地 12 月气温 2.8 ℃ → 低温预警 | ✅ 说明“气温 ≤ 5.0 ℃，达到荔枝寒害临界温度（参照 QX/T 258-2015）” |
| 2e | **CROP_LINE_ENDED 顺带验**：地块改种沉香（没有低温线）后再评一轮 | ✅ 低温预警关闭，原因“作物低温线已不适用” |
| 3a | 小程序接口记施肥（用了什么“复合肥”、用量“20 kg”）、记巡园再作废、列表只剩施肥 | ✅ |
| 3b | 保险公司没授权时看这块地的记录 | ✅ 404 |
| 3c | 授权后保险公司看到种植记录，作废的巡园不出现 | ✅ 类型“施肥”、复合肥 20 kg、记录人、照片数 |
| 3d | 保险公司看到这块地的土壤预警和所在基地的暴雨预警 | ✅ |
| 4a | **塘口现有流程**：溶解氧 3.5 持续 6 分钟 → 水质预警 | ✅ 标题“水质预警”，说明“低于 4 mg/L”，单元类型塘口（与改动前一致） |
| 4b | 塘口预警认领、处理（“开增氧机”） | ✅ HANDLED |
| 4c | 溶解氧回到 5.0 → 恢复 | ✅ RECOVERED |
| 5 | 报告第 1 期（任务账号生成，出 PDF） | ✅ 报告 READY、版本 1；第五节“预警与处置记录（共 4 次，已处理 3 次）”有荔枝一区“土壤pH 偏低 4.4 / 调节酸碱度”、全基地“暴雨：近 24 小时雨量 ≥ 50 mm / 排水”、全基地“低温：气温 ≤ 5.0 ℃，达到荔枝寒害临界温度 / 未处理”、1号塘“溶解氧偏低 3.5 mg/L / 开增氧机”；第七节标题“现场照片与养殖和种植记录”，“种植记录 施肥 1 次”，表里“12-07 荔枝一区 施肥 复合肥 20 kg 追施复合肥”；小结有“本期基地出现暴雨预警 1 次，已处理”“本期基地出现低温预警 1 次，未处理” |

用户 12-08 决定：有地块时第七节标题改为“现场照片与农事记录”（只有塘口时“现场照片与养殖记录”逐字不变）；第八节预警依据句保持按实际种类拼的写法；本期有基地天气预警时，第一页“灾害性天气 N 天”卡片下由程序加一句“注：灾害性天气天数按每日实测统计，天气预警按近 24 小时滚动雨量等实时窗口判断，两者口径不同。”（没有天气预警时卡片逐字不变）。上面第 5 条是改前联调，标题写的是改前的“现场照片与养殖和种植记录”。

注：Task 10 记录里“本机库 end_to_end 因 `media_assets_upload_purpose_check` 失败、没有在真库完整生成过带地块的报告”——这次在干净库上完整生成到 READY，说明那是旧库被写脏所致。

### 2.3 补证的两条真实路径（已写成用例 `tests/farm/test_field_alerts_live_path_postgres.py`）

1. **地块盒子 + 真实读数函数出土壤预警**：Task 3 的评价器用例用 Feed 替换读数函数。这次盒子走正式的设备部署登记（部署到地块 + 登记探头），
   评价器用真实的 `farm.overview_iot` 取数，读数带 `source_type='DEVICE'`、`collection_provenance.resolution_state='RESOLVED'`，61 分钟后开出土壤 pH 预警。
   过程中查实：只用后台“给地块登记盒子”（`gateway_onboarding_create_for_pond`）而没有完成设备部署登记 / 探头登记的盒子，读数归属是 `COLLECTION_CONFIG_UNPROVEN`，
   评价器不认（塘口同样如此，是现有采集规则，不是本期引入）；旧式“测点直接绑单元”的盒子读数没有 `collection_provenance`，评价器也不认。所以地块要出预警，盒子必须像塘口一样走完部署登记。
2. **任务账号调得到 `farm.station_weather_rows`**：用后台评价进程的任务账号（不是公司负责人）跑一轮，开出基地暴雨预警。
   查实：任务范围只挑开通过农事的公司（`farm.site_settings.farm_enabled_at`），这是现有规则；测试场景里补上了。

## 3. 全量测试对照

### 3.1 `tests/farm`（`PYTHONPATH=.:src uv run --frozen --all-extras pytest tests/farm -q -p no:cacheprovider --continue-on-collection-errors`）

计划里写的 main 基线 56 failed / 18 errors 是在旧共享库上数的；为了逐条对照，这次**各起一个干净库，同时跑 main（@8300e3b，库执行到 099）和本分支（库执行到 101）**：

| | failed | errors | passed | skipped |
|---|---|---|---|---|
| main @8300e3b（容器 `huahai-p45m-pg16`，127.0.0.1:55943） | 98 | 79 | 4246 | 590 |
| 本分支 @d879c79（容器 `huahai-p45b-pg16`，127.0.0.1:55942） | 101 | 79 | 4291 | 590 |

按用例名逐条比：main 的失败 / 报错本分支全有，本分支只多 3 条，**都不是代码问题**：
1. `test_field_alerts_100_postgres::test_evaluate_scope_picks_field_only_and_weather_only_companies`、
   `::test_round_trip_and_refuse_rollback_with_weather_rows`：迁移用例，要求库停在 099（在事务里正向执行 100 再回退）。在已执行到 101、又被其他用例写进过天气预警的库上必然失败
   （迁移前就已挑中；回退前删天气预警撞 `alert_logs` 外键）。**换到停在 099 的 main 干净库上跑：`test_field_alerts_100` + `test_planting_101` 全部通过**（23 passed）。
   台账里“共享库残留天气预警所致”的判断得到确认；以后跑这两个文件要用停在 099 的库（同 094–096 迁移用例的做法）。
2. `test_weather_alerts_postgres::test_rain_alert_opens_escalates_recovers_once_per_base`：本期用例的偶发失败——两轮评价落在同一秒，`now` 相同，
   OPENED 和 ESCALATED 两条日志时间相同、排序不定。已修用例（第二、三轮评价时间各错开一秒），单独提交 `fix(tests)`，连跑 3 次通过。代码行为没有问题。

`test_alerts_v2_schema_postgres` 在两个干净库上都通过（台账“失败数 +1”确认是旧库被写过一次所致：这个文件在同一个库上只能跑一次，第二次撞 `runtime_task_actors_pkey`）。
新加的 `tests/farm/test_field_alerts_live_path_postgres.py`（2 条）在全量之后才写，单独跑通过。
结论：**本期新增失败 0。**

### 3.2 admin-web（`npx tsc -b && VITE_ADMIN_MODE=demo npx vitest run`）

- `tsc -b` 通过。
- vitest：231 个文件、2915 条，8 条失败，全在已知的两个文件：`CommandScreen.aeration.test.tsx` 3 条、`ScreenDisabledEntries.test.tsx` 5 条（本期之前就失败）。`FarmPondMaps` 这次没有失败。
- `node_modules` 临时软链到同版本依赖的工作区，跑完已删。

### 3.3 `tests/admin/test_farm_deployment_assets.py`（不在 `tests/farm` 里）

- 第 43 行写死的路由数 271 → 374（= 本分支农事接口实际的 method×path 数；main 上是 371，本期 +3 条种植记录）。
- 第 66 行“路径参数 `day` 不在白名单”：`day` 是 `POST …/pond-board/units/{单元}/days/{day}/confirm`（按塘×天确认，2026-11-18 起）的日期参数，
  是测试的参数规则表漏了，不是路由该改。按表里现有写法补了 `day`（`format: date` → `[0-9]{4}-[0-9]{2}-[0-9]{2}`），
  顺带补了同样漏掉的 `code`（扫码登录电脑后台的 8 位短码，与 map 里已有的 `[A-Za-z0-9]{8}` 一致）。
- 补完之后这个用例**仍然失败，但已经不是本期的问题**：它要求 map 示例和接口逐条相等，而 main 上就条数差 37（缺 73、多 36）（本分支同样差这些，本期的 3 条已对上）——
  ① 2026-11-19 起的新预警和服务号绑定路由按约定单独写在 `deploy/nginx/farm-alerts-v2-routes.conf`、`farm-oa-binding-routes.conf`（有专门的 `tests/farm/test_alert_nginx_routes.py` 管），没并进 map 示例；
  ② 塘总览（pond-board）、换手机号、场长管人等 11-18 ～ 11-24 上线的路由，线上已放行、示例没补；
  ③ 35 条已退役的旧预警路由在接口文档里不声明路径参数，测试生成的是 `{alert_id}` 原样，和 map 里的 UUID 写法对不上；
  ④ 品种知识的 key 正则（示例 `[a-z_]`，测试 `[a-z0-9_]`）。
  要让它变绿，得先拿到线上两层 map 的实际内容逐条对齐示例，属于单独一件事，**建议另开任务、由用户决定**；本次不动。
- 同文件第二个用例（admin 整合路由，`version` 参数）在 main 上也失败，本期没有动 admin 路由。

## 4. 写给用户的说明（本期行为，上线前请知悉）

1. **保险提醒预约只复核投递记录上的那一个单元**（`farm.insurer_alert_reserve`）：天气预警入队时按保险人员在这个基地能看的单元里 `unit_id` 最小的那个记下，发送前只复核这一个单元的授权；
   如果正好这个单元的授权失效、而同基地其他单元仍有效，这条提醒会被跳过（NO_ACCESS），不会改用别的单元。
2. **上线后保险侧“已结束”预警列表的旧翻页位置会失效一次**：本期改了这个列表的翻页游标，上线前拿到的旧游标再用时接口返回 409，前端重新读一次就好（只发生一次）。
3. **同一条天气预警，列表里点进去的单元和提醒消息里带的单元可能不同**：列表跳转按单元名字排第一个，提醒按最小的单元编号挑，都是这个基地里保险公司看得到的单元，只是挑法不同。
4. **低温预警的说明会带出作物名**（如“达到荔枝寒害临界温度”）：保险公司只授权了塘口、没授权地块时，也会从这句话知道这个基地种了荔枝 / 龙眼。
5. **CROP_LINE_ENDED 没有专门的自动用例**：本次联调顺带验过（2e），行为正确。
6. **评价心跳的边界**：一轮里如果没有任何单元要评、只有天气评价且天气评价失败，这轮**不记心跳**（大屏随后显示监测中断）；有单元评价成功时照常记。
7. **地块上从没上报过读数的盒子不出“设备离线”**（与塘口不同）：设备离线只看本轮读数里出现过的盒子，地块只认设备上报的读数，盒子从没上报就不会被评，也不会提醒；上报过后断线照常提醒“设备离线”。
8. 公司侧预警列表 / 详情里，天气预警目前不带基地编号（`alert_cases._view` 还没加 `station_id`，台账记在收尾修复轮）；网页和小程序“处理天气预警附照片”按基地选单元要等这一项。联调里天气预警的认领、处理（不附照片）正常。
9. 用户 12-08 决定：基地停用、或基地里在用的单元全部停用后，这个基地进行中的天气预警由评价进程自动关闭，关闭原因中文“基地已停用”（代码 `STATION_INACTIVE`；`farm.alerts.closed_reason` 是无约束的 text 列，不加迁移）。塘口、地块自己的预警照旧保持原样。只要基地里还有任何一个在用单元（含棚舍等），天气预警照常评价、不关闭。

## 5. 台账里留到验收的项

| 来源 | 项 | 处理 |
|---|---|---|
| T5 Carry → T11 | `test_farm_deployment_assets.py:43` 写死 271、第 66 行 `day` | 已改，见 3.3 |
| T3 Ruling → T11 | 用正式盒子走真实读数验一次土壤预警 | 已做，见 2.3 第 1 条（盒子走正式部署登记） |
| T4 Carry → T11 | 任务账号调 `station_weather_rows` | 已做，见 2.3 第 2 条 |
| T4 Carry → T11 | CROP_LINE_ENDED 无用例；心跳边界 | 联调 2e 验过；心跳边界写在第 4 节 |
| T6 记录 | 旧游标 409 一次；跳转单元与提醒单元可能不同 | 第 4 节 |
| T1 记录 | 预约只复核记录上的单元 | 第 4 节 |
| T10 记录 M-3 | 低温说明带作物名 | 第 4 节 |
| 终验新库 | `test_alerts_v2_schema_postgres` 失败数 +1、`test_field_alerts_100` 两个失败是否库污染 | 见 3.1 |
| T3/T7 Carry | 经 `row_view` / `center()` 断言“土壤预警”标题 | 联调 1a 公司列表标题“土壤预警”；网页由 Task 7 用例覆盖 |
| T8 / T9 Carry → 用户 | 开发者工具走查、保险账号真机看一次、主包 < 2 MB | **未做**（本次不改小程序），留给用户 |
| 发布顺序 | 先后端再小程序 | 第 1 节第 6 步 |
