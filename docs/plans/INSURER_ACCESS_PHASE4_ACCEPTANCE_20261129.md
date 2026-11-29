# 保险公司查看授权第 4 期 本机验收记录（2026-11-29）

状态：**合并、合并期待办、全量测试（第 1–3 节）已完成；本机验收（计划 Task 6 Step 3）待验收子代理填写。未部署。**

对应设计与计划：`docs/plans/INSURER_ACCESS_DESIGN_20261128.md`（§10、§12.2 六、§16）、`docs/plans/INSURER_ACCESS_PHASE4_PLAN_20261129.md`。
部署说明：`docs/DEPLOYMENT.md` 第 16.8 节。

---

## 1. 合并

### 1.1 平台仓库 `claude/insurer-access`（合并前 @41bb32a，已含第 2、3 期）

| 分支 @ SHA | 合并提交 | 说明 |
|---|---|---|
| claude/insurer-p4-api @80b2fa2 | 9473145 | 内含 p4-db @159d406、p4-notify @e756bd9 和 p2-base。一处冲突：`deploy/farm/nginx-farm-route-map.conf.example`（第 3 期的 geometries 一行与第 4 期的 `PATCH /insurer/me` 一行），两行都保留 |
| claude/insurer-p4-admin @4cb5154 | 130d009 | 无冲突 |

合并后核对：076 与回退文件和 `claude/insurer-p4-api` 的版本逐字一致（即 p4-notify 改过 reserve 的 `NOT_CONFIGURED` 之后的版本）。

### 1.2 小程序仓库 `claude/mini-insurer`（合并前 @2ce3c16）

claude/mini-insurer-push @ab6fae3 → c5444b9，无冲突。

### 1.3 测试库

55853（容器 huahai-insurer-pg16-c，原执行到 075）：执行了 076（无 ERROR），合并期待办第 1 条改了 076 之后又执行一次（可重复执行）。`tests/farm/test_insurer_076_postgres.py` 11 passed。
注：这个共用测试库上 `farm._history_contract_ok()` 在 076 执行前后都是 `f`（在事务里回退 076 后同样是 `f`），是本机库的状态，与 076 无关；生产演练库上的核对见第 5 节。

## 2. 合并期待办（每条一个提交）

| # | 仓库 | 提交 | 内容 |
|---|---|---|---|
| 0 | 平台 | d765988、7b186ab | 全量测试发现的、第 2–4 期引入的旧用例失败（见 3.1） |
| 1 | 平台 | 0936523 | 076 重定义 `admin_rpc.insurer_member_unbind_wechat`：074 原文逐字保留，只在解除微信身份之后删这个人的 `farm.insurer_channel_bindings` 行；补 `huahai_admin_rpc_owner` 的 DELETE 授权；076 回退恢复 074 原文。新用例 `test_admin_unbind_wechat_drops_oa_binding`，往返用例加核对 |
| 2 | 平台 | 43d2a24 | 三条旧回退往返用例在 076 存在时先回退 076：`test_alerts_v2_schema_postgres.py::test_rollback_clean_and_reapplies`、`test_insurers_070_postgres.py::test_migration_070_round_trip`（`LATER_DOWNS` 最前面）、`test_insurer_read_072_postgres.py::test_migrations_072_073_round_trip_locally` |
| 3 | 平台 | 51ac552 | 第 4 期计划同步：`insurer_alert_due` 取行前把超过 30 分钟的 `SENDING` 收尾成 `FAILED` / `UNKNOWN_RESULT`；`reserve` 对没配置的通道记 `SKIPPED` / `NOT_CONFIGURED`（顺带改了 Task 2 里“通道没配置 → finish FAILED”的一句） |
| 4 | 小程序 | 20d1674 | `insurer/me/view.js`：服务号“已绑定但没关注”也给“解除绑定”；提示文字的警示色改用单独的 `warn` 标记 |
| 5 | 小程序 | d3da3b9 | `insurer/me`：订阅授权完成时页面已离开（`ctx.active()` 为假）仍上报结果，只是不更新界面、不弹提示 |
| 6 | 小程序 | 9c882c7 | `insurer/shared.js` 的 `api` 加 `patch`、`remove`（补 `/insurer` 前缀和 `{company:false}`），我的页改用它们 |

## 3. 全量测试（三期合完、做完第 2 节待办后各跑一次）

| 部分 | 命令 | 结果 | 基线 | 结论 |
|---|---|---|---|---|
| 平台 Python | `uv run python -m pytest tests -q`（排除缺 numpy / rasterio、收集即报错的 4 个遥感模块，同第 1、2 期） | 7166 通过、1036 跳过、91 失败、50 错误（141 条，32 分 42 秒，HEAD `51ac552`） | `cea5c7a` 上重建（见 3.1） | 第 2–4 期引入 3 条，已修；另 1 条偶发 |
| admin-web | `npm test` / `npm run typecheck` / `VITE_ADMIN_MODE=api npm run build` | 2749 条中 2741 通过、8 失败；typecheck 通过；build 通过 | 8 条 | 逐条同基线（`ScreenDisabledEntries.test.tsx` 5 条、`CommandScreen.aeration.test.tsx` 3 条） |
| 小程序 | `node --test tests/*.test.cjs` | 380 条全部通过（保险分包 43 条） | — | 通过 |
| 小程序 | `cd miniprogram && npm run check` | 失败于 `pages/reports/index.wxml missing handler reload` | `pages/reports` 三处 | 同基线。另用只把缺处理函数改成打印的临时副本跑完全部检查：缺的只有 `pages/reports/index.wxml`（reload、confirmOrdinaryDraft、discardOrdinaryDraft）、`pages/reports/materials/edit/index.wxml`（confirmOrdinaryDraft、discardOrdinaryDraft）、`pages/reports/materials/index.wxml`（reload）3 个页面 6 个处理函数；其余 `PASS: 161 JavaScript syntax, 98 JSON, 51 routes, event handlers, 96 WXML / 102 WXSS native compiles`（含保险分包） |

### 3.1 平台失败清单与基线逐条对比

做法同第 2 期：第 2 期没有留下逐条清单，把这次失败 / 错误的 38 个文件放到 `cea5c7a`（第 1 期终版）的临时 worktree 上，
用同一个测试库（55853，此时已常驻 074–076）重跑：基线 89 失败、50 错误，共 139 条；HEAD 141 条。

只有 HEAD 有的 4 条：

| 用例 | 原因 | 处理 |
|---|---|---|
| `tests/farm/test_insurer_routes_closed_postgres.py::test_every_insurer_route_is_closed_without_a_live_grant`、`::test_as_insurer_is_404_for_everyone_but_platform`（第 2、3 期的封闭性用例，基线没有这个文件） | 第 4 期的 5 条本人提醒设置路由（`/insurer/me…`）被自动列进来：不带请求体时 PATCH / POST 先 422；它们不看授权，在用保险人员本来就能调到 | `d765988`：给 PATCH、POST 合法请求体；`/insurer/me/…` 对在用保险人员接受 200 / 409 / 503（本机没配置服务号和小程序模板），不再是保险人员仍要 404、停用 401、带 `as_insurer` 404。修后 2 passed |
| `tests/farm/test_alert_nginx_routes.py::test_insurer_routes_are_in_the_farm_route_map_example`（第 2 期加的） | 第 4 期按台账把 4 条含 alert / DELETE 的保险路由写进 `deploy/nginx/farm-alerts-v2-routes.conf`、`farm-oa-binding-routes.conf`，不在主表 | `7b186ab`：在主表或两份增量文件里都算，并核对增量文件里的保险路由恰好是那 4 条。删掉主表的 PATCH 一行做变异核对，能报出来。修后该文件 5 passed |
| `tests/farm/test_alert_cases_postgres.py::test_list_counts_and_order` | 单独重跑两次都通过；共用库上和别的用例的数据先后有关 | 偶发，不改 |

只有基线有的 2 条：`test_alerts_v2_schema_postgres.py::test_rollback_clean_and_reapplies`（基线代码不会先回退 076，库里 076 常驻时 005 回退被外键挡住，正是第 2 节第 2 条修的）、`test_farm_postgres.py::test_photo_metadata_revision_enables_auto_archive_without_overwriting_original`（HEAD 单独重跑通过，偶发）。
其余 137 条逐条相同（写死别的会话的测试库端口、测试替身缺属性、SQLite 替身、部署资产等，与保险无关；与第 2 期报告的 137 条同类）。
修完后没有再跑一次全量，只重跑了相关测试（见 3.2）。临时 worktree 已删除。

### 3.2 修完后的相关测试

`uv run python -m pytest tests/farm/test_insurer_*.py tests/farm/test_alert_*.py tests/farm/test_oa_binding_postgres.py tests/farm/test_runtime_tasks*.py tests/farm/test_insurers_070_postgres.py tests/farm/test_alerts_v2_schema_postgres.py tests/admin/test_insurer_*.py -q` → 684 通过、41 跳过、2 失败（8 分 28 秒，HEAD `7b186ab`）。两条失败 `test_alert_rule_prepared_day_range.py::test_ambiguous_midnight_remains_on_the_full_path`、`test_alerts_v2_schema_postgres.py::test_company_managers_exclude_system_task_actor` 都在基线清单里，与保险无关。所有 `test_insurer_*` 全部通过。

## 4. 本机验收结果

待验收子代理填写。

## 5. 上线前闸门与遗留

- 076 在生产备份演练库（55859）上执行、回退、再执行各一遍，前后核对 `farm._history_contract_ok()` 为真，并核对 `farm.runtime_task_scopes('notifications', …)` 对现有公司的结果不变。要用户授权。
- 上线顺序：数据库 070–075 → 076 → 后端（API 与全部 farm worker，通知进程一定要一起重启）和后台 → 小程序上传（各步都要用户单独授权）。076 必须先于代码。
- 上线后先用平台自己的测试手机号建保险人员、授权一口演练塘，真发一次提醒确认能收到、能点开，再给真实的保险公司开（`docs/DEPLOYMENT.md` §16.8）。
- 各任务审查留下的 Minor 见 `.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/progress.md`，留给终审。
