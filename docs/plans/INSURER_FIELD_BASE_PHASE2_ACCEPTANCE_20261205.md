# 地块底座第 2 期 本机验收记录（2026-12-06）

状态：**本机贯通测试、全量测试对照、迁移和回退演练、本机眼看已做完。没有部署，没有碰任何服务器或线上库。**

注：本记录里的迁移原编号 078–083，2026-12-07 已改编号为 094–099（下文已用新编号）。执行顺序：**090–093 已在生产 → 094–099**。本机演练当时的库里还没有 090–093。

对应设计与计划：`docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`（验收标准见 §14 第 2 行）、
`docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md`（Task 11）、作物清单补充 `docs/plans/INSURER_FIELD_CROPS_ADDENDUM_20261205.md`。
部署步骤在 `docs/DEPLOYMENT.md` §16.11。

被测代码：分支 `claude/fb-t11`，基于 `1309fd9`（第 2 期 Task 1–10 和第 3 期 Task 1–8 全部合入）；对照基线是第 1 期结束时的 `9f6f8f7`。
小程序是集成分支 `claude/mini-field-base-20261205` 的 `ae1a96e`（只读，只跑测试），对照基线 `c0c2e6b`。
本记录里的公司名、保险公司名、手机号全部是测试自动生成的假值；化验机构名用“示例检测中心”。

---

## 1. 本机测试库

只用本机 Docker 新建的专用容器（PostgreSQL 16.15），同时最多两个；没有用 55801、55461 和其它已有容器，没有连任何远程库。
建库办法照 `.superpowers/sdd/local-db.md`：从本机底子 `farm-at-077.sql` / `farm-at-080.sql`（不进仓库）恢复，密码每次随机，
连接串写进各自工作区的 `.local/farm-dev/`（已 gitignore）。

| 容器 | 端口 | 底子 | 用途 |
|---|---|---|---|
| `huahai-fb-t11-after-pg16` | 127.0.0.1:56411 | farm-at-080 底子（094–096 已执行）+ 本分支执行 097、098、099 | “之后”全量测试、贯通测试、拒绝回退演练 |
| `huahai-fb-t11-before-pg16` | 127.0.0.1:56412 | 只有 farm-at-080 底子（094–096 已执行） | “之前”全量测试（临时工作区 `9f6f8f7`） |
| `huahai-fb-t11-m077-pg16` | 127.0.0.1:56413 | 只有 077 | 094–099 的迁移测试、干净库上的迁移和回退演练；之后执行 094–099 跑后台作物测试、贯通测试 |

farm-at-080 底子（094–096 已执行）恢复时有一条已知报错（`alert_weather_source_versions` 外键，底子本身的问题），“之前”“之后”两个库一样。

## 2. 贯通测试（新增 `tests/farm/test_field_base_end_to_end_postgres.py`，提交 `0e70638`，补丁 `8ec686a`）

一条用例，走真实 HTTP（公司接口、保险接口）+ 后台登记盒子的数据库函数：

1. 只有地块的基地：新建一个“南岭基地”，没有任何塘。
2. 公司接口建地块（`unit_type=FIELD`），读作物下拉（`ORG/crops`），存地块档案（荔枝、壤土、田间持水量 32.5，第 1 版）。
3. 以平台超管身份走后台“给塘口 / 地块登记盒子”的函数（`admin_rpc.pond_options` → `gateway_onboarding_create_for_pond`）：
   这个基地的可选项里只有这块地块，登记成功。
4. 灌土壤四项（温度、含水率、电导率、pH）和一路探头换算的速效氮（41307）；建一个合成气象盒子：六项最新值 + 近 24 小时每 30 分钟一条累计雨量（共 3.0 mm），
   并把这个测点配成基地气象站。
5. 公司成员（只管这块地的养殖员）：首页概览里地块卡片的读数是土壤四项、没有预警这一栏；`weather-observed` 七项都有值
   （气温 23.4、“近 24 小时雨量” 3.0、风向“东南”）。
6. 保险人员：授权前地块、读数、设备、天气全 404；授权（九类全开）后档案里带 `crop {code,name}`、读数四项（**不含**速效氮）、
   设备、天气里的 `observed` 和公司侧完全相同；保险首页这块地块 `offline` 是 `false`（布尔值），状态不是“预警中”。
7. 收回授权：以上全部 404，保险首页里没有这块地块。
8. 同基地塘口不变：测试开头先存下东平基地两口塘在公司侧和保险侧各接口的结果；又在东平基地加一块有土壤读数的地块后，
   再取一次，和开头完全相同。

**补丁 `8ec686a` 的原因**：贯通测试第一次是在跑过别的测试的库上写的，后台登记盒子要的平台超管功能权限目录是那些测试留下的；
在只有表结构的新库（077 底子 + 094–099）上单独跑，`pond_options` 报 `RESOURCE_NOT_FOUND`。改成本事务里补齐权限目录
（照 `test_field_097_postgres`），登记完删掉本事务新加的行。这是测试自身的前提问题，不是产品问题；改后在新库上通过，库里权限表仍是空的。

## 3. 自动测试结果

后端命令：`PYTHONPATH=.:tests/admin uv run --extra dev --extra documents pytest … -q -p no:cacheprovider -rfE`
（只用 `--extra dev` 时报告测试缺 `pypdf`，收集就报错）。

### 3.1 迁移测试（停在 077 的库，56413）

| 文件 | 结果 |
|---|---|
| `test_ai_report_094_postgres.py`（第 1 期） | 5 passed |
| `test_ai_report_095_postgres.py`（第 1 期，含回退往返） | 13 passed |
| `test_ai_report_096_postgres.py`（第 1 期，含“重新生成”） | 14 passed |
| `test_field_097_postgres.py` | 16 passed |
| `test_station_weather_098_postgres.py` | 5 passed |
| `test_ai_report_099_postgres.py` | 2 passed |

共 **55 passed**。这些测试要求库停在 077、在事务里执行迁移再回滚，在已提交 097–099 的库上本来就跑不了（见 3.2 的说明）。

### 3.2 `tests/farm` 全量，之前 / 之后对照

命令加 `--continue-on-collection-errors`（派单说有 4 个收集错误：candidate_runtime_archive_security、channel_calibrations_postgres、
lab_document_category、report_wheelhouse_builder；加上 `PYTHONPATH` 和 `documents` 额外依赖后，两次都**没有**收集错误）。

| | 代码 | 库 | 结果 | 用时 |
|---|---|---|---|---|
| 之前 | `9f6f8f7`（临时 `git worktree`，用完删掉） | 56412，只有 farm-at-080 底子 | 86 failed, 4054 passed, 592 skipped, 50 errors（136 个不同名字） | 16 分 33 秒 |
| 之后 | 本分支（贯通测试提交后） | 56411，farm-at-080 底子 + 097、098、099 | 91 failed, 4122 passed, 592 skipped, 50 errors（141 个不同名字） | 19 分 17 秒 |

之前失败的 136 个名字，之后**全部**仍在失败名单里（没有修好的，也没有消失的）；原因和第 1 期记录第 3 节一样
（用例写死别的端口 55461 / 55811 等做保护断言、假事务缺表、几处 403 等），两边一样，与本期无关。
写死 55461 的只是保护断言失败，本机 55461 上没有任何服务，没有连过去。

**之后新增的 5 个名字，逐个说明：**

1. `test_field_097_postgres.py` 的 4 条（`test_097_refuses_an_old_shape_field_profiles_table`、`test_field_can_pass_the_device_gate_and_pond_is_unchanged`、
   `test_field_profile_only_for_fields_and_rollback`、`test_rollback_refused_while_a_box_sits_on_a_field`）：本期新加的迁移测试，要求库停在 077、
   在事务里执行 097 再回滚；“之后”的库已提交 097，状态不对。同一文件在停在 077 的库上 **16 passed**（3.1）。
   098、099 的迁移测试在已提交的库上也通过，不在名单里。
2. `test_alert_cases_postgres.py::test_list_counts_and_order`：断言“已持续 59–62 分钟”，实际 63。这个文件的 `NOW` 在模块导入时取
   （顶层 `datetime.now`），全量跑时从导入到执行这条过了几分钟（这次全量比基线慢约 3 分钟，同时在跑另一个库的迁移测试）。
   本分支没有改过这个文件；单独连跑 3 次都是 22 passed。属于原有的时间敏感写法，不是本期问题。

**新增失败（排除以上原因后）：0。**

### 3.3 其它后端测试（56413，077 底子 + 094–099 已提交）

| 范围 | 结果 |
|---|---|
| `tests/admin/test_crop_admin_api.py`、`test_crop_admin_postgres.py`（作物管理）、`test_insurer_admin_api.py`、`test_ai_report_admin_api.py` | 36 passed |
| 两条贯通测试（地块底座、氮磷钾），新库单独跑 | 2 passed |
| `tests/test_deploy_assets.py` + `tests/admin/test_phase6_deploy_assets.py`（含 §16.11 改动后的 `docs/DEPLOYMENT.md`） | 1 failed / 33 passed；失败的 `test_nginx_route_map_exactly_matches_current_admin_openapi` 在 `9f6f8f7` 上同样失败、差异完全相同（角色定义 3 条路由的写法，和本期无关）；作物管理 4 条路由一致 |

### 3.4 admin-web（`npm run typecheck`、`npx vitest run`、`npm run build:api`、`npm run build:demo`）

| | typecheck | vitest | build:api | build:demo |
|---|---|---|---|---|
| 之后（本分支） | 通过 | 221 个文件，8 failed / 2831 passed | 通过 | 通过 |
| 之前（`9f6f8f7`） | 通过 | 216 个文件，8 failed / 2798 passed | 通过 | 通过 |

8 条失败两边名字相同（`CommandScreen.aeration` 3 条、`ScreenDisabledEntries` 5 条，已知）。**新增失败 0。**

### 3.5 小程序（`ae1a96e`，对照 `c0c2e6b`）

| 命令 | 之后 | 之前 |
|---|---|---|
| `npm test` | 396 条，335 passed，61 failed | 377 条，316 passed，61 failed |
| `npm run check` | 通过（173 JS / 102 JSON / 52 路由 / 100 WXML / 106 WXSS） | 通过 |
| `node --test tests/*.test.cjs`（**`npm test` 不跑这些，要单独跑**） | 435 / 435 passed | 419 / 419 passed |

`npm test` 的 61 条失败两边名字完全相同（已知）。**新增失败 0。**

## 4. 迁移和回退演练

命令照部署写法：`psql -X -v ON_ERROR_STOP=1`，`PGOPTIONS='-c lock_timeout=5s'`，超级用户执行。

**干净库（56413，077 底子）**

| 步骤 | 结果 |
|---|---|
| 094 → 095 → 096 → 097 → 098 → 099 | 每步退出码 0；作物、地块档案、修改记录三张表和 `station_weather_rows` 出现 |
| 099 还在时回退 097 | 按设计拒绝：“097 回退被拒绝：099（或更晚的迁移）仍在，这些函数还依赖地块档案或作物清单（farm.ai_report_context(uuid,uuid)），先回退它们” |
| 099 回退 → 098 回退 → 097 回退 | 退出码 0；三张表、`station_weather_rows` 没了；`ai_report_context` / `ai_report_scope_units` 还原为 095 的版本（仍在） |
| 097 → 098 → 099 重新执行，099 再执行一次 | 退出码 0，可重复执行 |
| 建一块地块 + 后台新加一种作物 + 一行地块档案（**没有**登记盒子），然后 099 → 098 → 097 回退 | **097 回退成功**，没有因为有地块档案和作物而拒绝；地块本身（`production_units` 的 FIELD 行）留着 |
| 再执行 097 → 098 → 099 | 作物只剩内置 4 种，地块档案 0 行（新加的作物和档案都丢了） |

**跑完全量测试的库（56411，有 57 块地块、13 行地块档案、5 个登记在地块上的盒子）**

| 步骤 | 结果 |
|---|---|
| 回退 097 | 拒绝：099 还在 |
| 回退 099 | 退出码 0 |
| 再回退 097 | 拒绝：“这些盒子当前登记在地块上（HH-GW-…，共 5 个），先把盒子移到塘口或作废登记” |
| 重新执行 099 | 退出码 0，状态恢复 |

**和派单说明不一致的地方**：派单说“097 回退在有地块用了作物 / 有地块档案时拒绝”。实际代码（`rollback/097_field_device_context_down.sql`）
只在三种情形拒绝：执行角色不能绕过行级安全、099 还在、有盒子登记在地块上；**有地块档案时不拒绝，直接删表**。
演练证实了这一点。`docs/DEPLOYMENT.md` §16.11.4 按代码实际行为写，并给了回退前备份地块档案和作物清单的命令。要不要给 097 回退加一道“有地块档案就拒绝”，留给用户定。

**没有演练的**：第 1 期旧报告引擎（v2）配 099 的组合（§16.11.4 写了“099 要紧跟代码回退”，这一组合本机没验证）。

## 5. 用眼睛看

截图和 PDF 都在主工作区 `.superpowers/sdd/INSURER_FIELD_BASE_PHASE2_PLAN_20261205/task-11-shots/`（和第 1 期一样不进仓库）：

- `p2-admin-crops.png`：后台“作物管理”（内置四种）。
- `p2-admin-field-form.png`：后台新建地块表单（作物下拉、土壤质地、田间持水量）。
- `p2-admin-station-weather.png`：后台“基地气象站”勾测点。
- `p2p3-insurer-screen-field.png`：保险大屏的地块面板（演示数据“荔枝一区”：土壤读数、设备、氮磷钾卡片、气象站实测）。
- `report-fields-npk.pdf` 和逐页图 `report-fields-npk-p-1…5.png`：用贯通测试同样的造数走一遍报告任务生成的真实 PDF（保险公司版，5 页）。
  “承保塘口和地块一览”里有“荔枝一区 / 荔枝 / 土壤探头 1、气象站（共用）/ 100.0% / 预警：未开通”；图 1 有地块那一行；
  “四（乙）、土壤监测”有土壤温度 / 含水率 / 电导率 / pH 和干旱天数（未填土壤质地时写明只列实测）；图 6 地块土壤湿度逐日平均；
  “地块预警尚未开通”。

admin-web 用本机 vite 演示模式，平台管理员演示账号；地块页面用 `VITE_ADMIN_MODE=api VITE_FARM_LOCAL_TEST=true` 的本机假数据。

**看到的小问题（不影响验收，记下来供定夺）**：图 7（氮磷钾，见第 3 期记录）点旁写“地块A 荔枝一区”，表格里只写“荔枝一区”。

## 6. 联调核对（之前几轮审查留下的）

| 核对项 | 结果 |
|---|---|
| 保险首页：地块不会出现预警状态；有设备的地块 `offline` 是真正的布尔值 | 贯通测试断言：`offline is False`、状态不是 `ALERTING`；真实返回里地块 `status` 是 `null` |
| 气象实测 `observed` 的形状和 admin-web 大屏、小程序读的一致 | 真实返回每项有 `code/label/value_text/unit/observed_at/state`，出错时 `{configured: true, items: [], error: true}`；admin-web `WeatherObserved` 和小程序地块页读 `state`、`value_text`、`error`，一致 |
| 保险侧档案带 `crop: {code, name}` | 贯通测试断言 `{"code": "lychee", "name": "荔枝"}` |
| 小程序保险侧夹具和真实返回 | 见下 |

**小程序夹具与真实返回的差异**（拿贯通测试同样造数的真实保险侧返回逐个比对；都不影响页面显示，未改小程序）：

1. `tests/insurer-unit.test.cjs` 的 `fieldUnit` 档案夹具带 `offline: false`、没有 `crop`；真实档案没有 `offline`（`offline` 在保险首页的单元上），
   有 `crop {code,name}`。小程序地块页用 `species`（真实返回也有 `["荔枝"]`），不读 `crop`，所以显示不受影响。
2. 同一文件的塘口氮磷钾“不可用”夹具多了 `sampled_on / institution / document_id / asset_id / stale / basis` 几个空值键；
   真实返回只有 `{"available": false, "items": []}`。页面只看 `available` 和 `items`。
3. 同一文件气象实测夹具里光照强度单位写 `—`，真实返回是 `lux`。
4. 一致的：氮磷钾“可用”夹具、气象实测各项和出错形状、保险首页的地块单元（`status: null`、`offline` 布尔、读数带 `metric_code/metric_name/value_text/unit`）。

## 7. 设计稿 §14 第 2 行逐条对应

| 验收条目 | 证据 |
|---|---|
| 给地块登记盒子和土壤探头后，地块详情出现四项土壤读数 | 贯通测试第 3–5 步（公司概览）和第 6 步（保险读数四项、不含速效氮）；`test_field_097_postgres`（登记函数放开到地块）；`test_insurer_field_postgres`；小程序 `unit-field-page.test.js`。**小程序页面没有截图**（见第 8 节） |
| 基地配了气象站后出现七项实测 | 贯通测试（七项有值、雨量 3.0、风向东南，公司侧与保险侧相同）；`test_weather_observed.py`、`test_weather_observed_postgres.py`、`test_station_weather_098_postgres.py`；截图 `p2p3-insurer-screen-field.png` |
| 保险公司的人只在开了对应种类时看得到 | `test_insurer_field_postgres`（按种类开关）；贯通测试授权前 404 |
| 没授权的地块拿不到任何读数 | 贯通测试：授权前、收回后，档案 / 读数 / 设备 / 天气全 404，首页没有这块地 |
| 报告里出现地块 | `test_ai_report_099_postgres`、`test_ai_report_field_rows_postgres`、`test_ai_report_facts` / `test_ai_report_pdf` 的地块部分；PDF `report-fields-npk.pdf` 一览表、图 1、四（乙）、图 6 |
| 塘口的全部现有功能不变 | 贯通测试第 8 步（两口塘公司侧和保险侧各接口结果前后完全相同）；`tests/farm` 全量对照新增失败的说明（3.2）；admin-web 和小程序新增失败 0 |

## 8. 没有做的

- **小程序截图未做（需要开发者工具登录）**：两处页面（地块详情、保险侧地块）只有单元测试，没有在微信开发者工具里看过。
- **真机**：没有在手机上看过小程序。
- **真实设备和探头**：读数全是合成的；没有真实盒子、真实土壤探头、真实气象站上报过。
- **线上雨量回算**（设计稿 §15 第 5 条）：没有做，上线前要用线上已有的雨量读数人工核对（§16.11.3 第 5 条写了做法）。
- **上线前要核对**：线上平台指标目录里有气象七项（41101 / 41102 / 41103 / 41104 / 41105 / 41115 / 41117，单位 ℃ / % / hPa / m/s / lux / ° / mm）。
  本机库的目录是空的，贯通测试临时登记；第 1 期的测试只登记了 5 项，大气压力和光照在那种库上会一直是“无数据”。§16.11.1 给了只读核对命令。
- 旧报告引擎（v2）配 099 的组合没有验证。
- 没有部署，没有合并，没有推送。

## 9. 留给用户的事（上线前后）

1. **每一步都要你单独同意**：合并、推送、发布（后端、网页）；在服务器上执行 097–099（第 1 期的 094–096 要先上，099 才能执行）；
   改 nginx（边缘和中继两层都要改，见 `docs/DEPLOYMENT.md` §16.11.2）；上传小程序。
2. 地块要等真的装了盒子和土壤探头才有读数；种植基地要装了气象站才有实测。
3. 平台管理员在后台：
   - 建地块、选作物（要判干旱的再填土壤质地和田间持水量）；作物清单不够用时，先在“作物管理”里新增；
   - 装好设备后登记盒子和探头；
   - 到“基地气象站”里勾测点；
   - 在保险授权里勾上地块和对应的数据种类。
4. 上线前用线上已有的雨量读数回算几次降雨，人工核对“近 24 小时雨量”（§16.11.3 第 5 条），并核对平台指标目录里有气象七项（§16.11.1）。
5. **回退 097 会删掉地块档案、修改记录和后台新加的作物**：回退前先按 §16.11.4 的命令备份这些数据，并先把登记在地块上的盒子移走。
