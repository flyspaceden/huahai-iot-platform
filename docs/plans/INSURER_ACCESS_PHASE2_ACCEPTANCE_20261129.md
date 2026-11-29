# 保险公司查看授权第 2 期 本机验收记录（2026-11-29）

状态：**合并、合并期小修、封闭性测试、全量测试（第 3 节）已完成；本机验收（计划 Task 14 Step 4）已完成（2026-11-29，结果见第 4 节；最终审查修复已合入）。未部署。**

对应设计与计划：`docs/plans/INSURER_ACCESS_DESIGN_20261128.md`、`docs/plans/INSURER_ACCESS_PHASE2_PLAN_20261129.md`。
部署说明：`docs/DEPLOYMENT.md` 第 16.6 节。小程序说明：小程序仓库 `docs/README.md` 的“保险公司查看（分包 insurer）”。

---

## 1. 合并

### 1.1 平台仓库

分支 `claude/insurer-access`（合并前 @ `cea5c7a`），`git merge --no-ff` 依次合入，全部无冲突：

| 顺序 | 分支 @ 提交 | 合并提交 | 内容 |
|---|---|---|---|
| 1 | `claude/insurer-p2-base` @ `16d06e2` | `d3609e8` | Task 1：074、请求上下文与 `Ctx`、八个模块空壳、测试场景 `insurer_scene.py` |
| 2 | `claude/insurer-p2-monitor` @ `543d11c` | `d7ba038` | Task 2：档案（扩充）、读数、曲线、设备 |
| 3 | `claude/insurer-p2-alerts` @ `79f1d41` | `dbec04f` | Task 3：跨公司与单塘预警、详情 |
| 4 | `claude/insurer-p2-insight` @ `2a6b45d` | `1b7f8b6` | Task 4：AI 分析和建议、天气 |
| 5 | `claude/insurer-p2-records` @ `0b54953` | `bd93927` | Task 5：养殖记录 |
| 6 | `claude/insurer-p2-media` @ `88ed3fc` | `901f831` | Task 6：照片、报告和检测资料、文件凭据与下载 |
| 7 | `claude/insurer-p2-home` @ `5ad0403` | `7b168ca` | Task 7：保险首页 |
| 8 | `claude/insurer-p2-admin` @ `b471d73` | `9bc3c59` | Task 8：后台“解除微信绑定” |

没有合入任何 `claude/insurer-p3-*`、`claude/insurer-p4-*`。核对了台账 P2T8 的提醒：074 的 `admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) RETURNS jsonb`，返回 `admin_rpc.insurer_member_json(…)`，与后台 `PostgresInsurerStore.insurer_member_unbind_wechat` 的调用一致。

### 1.2 小程序仓库

分支 `claude/mini-insurer`（合并前 @ `59f9bf7`），依次合入，全部无冲突：

| 顺序 | 分支 @ 提交 | 合并提交 | 内容 |
|---|---|---|---|
| 1 | `claude/mini-insurer-home` @ `f18514e` | `5f74fc9` | Task 10：保险首页 |
| 2 | `claude/mini-insurer-unit` @ `cf32e38` | `e4f6e89` | Task 11 塘详情九块 + Task 12 照片与报告资料 |
| 3 | `claude/mini-insurer-alerts` @ `0ac1094` | `b62c70f` | Task 13：预警列表与详情 |

没有合入 `claude/mini-insurer-qr`、`claude/mini-insurer-push`。

## 2. 合并期小修（台账裁定由本任务做的，每条一个提交）

| 项 | 仓库 | 提交 | 内容 |
|---|---|---|---|
| 1 | 平台 | `261d21e` | 读数合格判断抽成 `insurer_monitor.qualified_reading`，`insurer_home` 改用它（删掉自己那份 `_number`）。行为不变：来源为空或 DEVICE、质量为空或 GOOD、有限数字、有采样时间。 |
| 2 | 平台 | `f395794` | `test_insurer_media_postgres.py` 补报告分支正向用例 `test_report_needs_every_unit_granted`：属主连接直接插 `quality_reports` / `quality_report_versions` / `media_assets`（不走生成任务），只挂本塘的报告能列出、能下载（`content-type: application/pdf`）；挂本塘 + 另一塘、另一塘没开“报告和检测资料”时不出现、换凭据 404；另一塘也开了之后出现。 |
| 3 | 小程序 | `b93dda1` | 预警四种状态的换算统一成一份 `insurer/alert-state.js`（`alertState(alert) → {text, tone}`），`insurer/shared.js` 导出它，`unit/view.js`、`alerts/view.js` 都改用它；已结束的预警按 ok（已恢复）/ muted（已关闭）上色，不再按严重程度。放成单独无依赖文件而不是直接写在 `shared.js` 里：`shared.js` 顶层引 `services/farm`（需要 `wx` 和配置），两个 `view.js` 在测试里是直接加载的。 |
| 4 | 小程序 | `7663bc1` | `insurer/shared.js` 的 `IDENTITY_PATHS` 加 `'/alerts'`：跨公司预警接口 404 也按“已不是保险人员”退回登录页；单塘预警 404 仍只算这一块看不到。 |
| 5 | 小程序 | `eb2246b` | 首页卡片：`readings` 为 `[]` 提示“暂无读数”，为 `null` 才是“未开放读数”（地块仍是“地块的读数暂未接入”）；类型标签 tone 改 `muted`。 |
| 6 | 小程序 | `eb49dc5` | 核对天气块：后端 `/weather` 的 `forecast` 没配置时是 `{state:'CONFIGURATION_REQUIRED', items:[], …}`（不是 null），`forecastView` 得到空列表，天气块照常显示当前天气、不列预报，不报错；当前天气只会是 `NOT_CONFIGURED` / 提供方状态，`weatherView` 都认。无需改页面，补一条页面用例锁住。 |

## 3. 测试

### 3.1 封闭性测试（Step 2）

`tests/farm/test_insurer_routes_closed_postgres.py::test_every_insurer_route_is_closed_without_a_live_grant`（提交 `583d65c`）。
路由从应用的 OpenAPI 路由表自动列出（当前 17 条 `/insurer/…`），以后新加的路由自动进来。情况与预期：

| 情况 | 带 `{unit_id}` 的路由、文件下载 | `/insurer/home`、`/insurer/alerts` | `/insurer/me` | `/insurer/units` |
|---|---|---|---|---|
| 没授权的塘（同基地另一口塘有授权） | 404 | — | — | — |
| 没有任何授权 | 404 | 200 且为空 | 200 | 200，`groups=[]` |
| 只开了“基本档案” | 档案 200，其余 404 | 200（预警为空） | 200 | 200 |
| 授权已到期 / 已收回 / 养殖公司被停用 | 404 | 200 且为空 | 200 | 200，`groups=[]` |
| 保险公司被停用、养殖公司的人（身份级与公司会话） | 404 | 404 | 404 | 200，`groups=[]` |
| 保险人员被停用 | 401 | 401 | 401 | 401 |

任何响应都没有 403。文件下载用的是授权还在时换到的真凭据。变异核对：把“已到期”那一步改成授权仍有效，用例报出 26 处泄漏，确认用例真能发现问题。

### 3.2 全量测试（Step 3，合并并做完第 2 节小修后各跑一次）

| 部分 | 命令 | 结果 | 基线 | 结论 |
|---|---|---|---|---|
| 平台 Python | `uv run python -m pytest tests -q`（排除缺 numpy / rasterio、收集即报错的 4 个遥感模块，同第 1 期） | 7122 通过、1036 跳过、88 失败、50 错误（18 分 05 秒，HEAD `583d65c`） | 第 1 期记录 136 条 | 见 3.2.1：比基线多 1 条，已修 |
| admin-web | `npm test` / `npm run typecheck` / `VITE_ADMIN_MODE=api npm run build` | 2739 条中 2731 通过、8 失败；typecheck 通过；build 通过 | 8 失败 + 2 条并行超时 | 8 条逐条同基线（`ScreenDisabledEntries.test.tsx` 5 条、`CommandScreen.aeration.test.tsx` 3 条）；这次没有出现并行超时 |
| 小程序 | `node --test tests/*.test.cjs` | 370 条全部通过 | — | 通过（含 `tests/login-wechat.test.cjs`） |
| 小程序 | `cd miniprogram && npm run check` | 失败于 `pages/reports/index.wxml missing handler reload` | `pages/reports` 三处 | 同基线。`verify.js` 遇到第一处就退出，所以另用一份只跳过 `pages/reports/` 断言的临时副本跑完全部检查：只有 `pages/reports/index.wxml`（reload、confirmOrdinaryDraft、discardOrdinaryDraft）、`pages/reports/materials/edit/index.wxml`（confirmOrdinaryDraft、discardOrdinaryDraft）、`pages/reports/materials/index.wxml`（reload）这 3 个页面 6 个处理函数，其余（含保险分包）全部通过 |

#### 3.2.1 平台失败清单与基线逐条对比

第 1 期只记了条数（136）和类别，没有逐条清单。做法：把这次失败 / 错误的 36 个文件，在合并前的 `cea5c7a`（第 1 期终版）上用同一个测试库（55853，已执行到 074）重跑，逐条对比。

- `cea5c7a` 上：87 失败、50 错误，共 137 条（比第 1 期记录多 1 条，是 `test_alerts_v2_schema_postgres.py::test_company_managers_exclude_system_task_actor`：写死的公司编号 `10000000-…0001` 在共用测试库里已存在，两边都失败，与本期无关）。
- 合并后多出 **1 条**：`tests/farm/test_alert_nginx_routes.py::test_every_new_alert_route_is_in_the_nginx_conf`。原因：Task 3 的三条 `/insurer/…alerts` 路由含 `alert`，被这条用例当成“新预警路由”，要求写进 `deploy/nginx/farm-alerts-v2-routes.conf`；它们属于农事路由表示例（Task 1 已写进 `deploy/farm/nginx-farm-route-map.conf.example`）。提交 `8244684`：这条用例排除 `/insurer/` 路由，另加 `test_insurer_routes_are_in_the_farm_route_map_example` 核对全部 `/insurer/` 路由都在示例第一个 map 里（删掉一行做变异核对，能报出来）。修后该文件 5 条全过。
- 基线有、合并后没有的：无。其余 137 条逐条相同（写死别的会话的测试库端口、测试替身缺属性、SQLite 替身、部署资产等，与保险无关）。
- 第 1 期计划里提到的旧回退往返用例：`test_insurers_070_postgres.py` 的 `LATER_DOWNS` 已由 Task 1 加了 074 回退（台账 P2T1 裁定）；070 / 071 / 072 / 074 的往返用例在常驻 074 的库上全部通过，没有需要再修的。
- 所有 `test_insurer_*` 文件（含本任务新增的封闭性用例和报告用例）在全量里全部通过。

## 4. 本机验收结果

验收子代理（只验不修），2026-11-29，平台 `b668948`、小程序 `9c882c7`、测试库 55853。后端用真实接口（FastAPI TestClient 起真实农事和后台应用，`huahai_farm_runtime` / `huahai_admin_login` 真连库）；保险大屏在本机 vite（API 模式）+ Claude 内置浏览器里走查；小程序在 node 里加载真实页面和真实 `services/*.js`，只换 `wx`，接口打本机农事服务。脚本和逐条证据（`evidence/*.json`）在会话临时目录，没进仓库；完整报告：`.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/acceptance-p2-4-report.md`。
造数据的替代：微信换码（code→openid）用本机替身；预警用“插入预警行 + 写处理记录”造（与评价器写法相同）；增氧建议造数据时临时关了建议审核触发器。

**结果：6 / 6 通过；另加两条也通过。**

| # | 条目 | 结果 | 要点 |
|---|---|---|---|
| 1 | 全部可看：十七个接口、键集合、敏感串 | 通过 | 17 个接口全 200，照片 / 报告 PDF / 检测资料各下载一次 200；全部返回（含嵌套对象）键集合与“数据结构”逐一比对 0 处不符；搜 `threshold`、`modbus`、`config_revision`、`claimed_by`、`supplier`、`lot_`、`group_id`，另加 `gateway_code`、`latitude`、`phone`、全部手机号、认领人姓名和备注、苗种供应商、饲料名、阈值文字、盒子编码、照片坐标：0 命中 |
| 2 | 两口塘不同种类互不串 | 通过 | 承保核验塘 ALERTS/AI 404、其余 200；风险预警塘 RECORDS/PHOTOS/DOCUMENTS 404、其余 200；首页 status、跨公司预警、凭据换取都只按本塘开的种类 |
| 3 | 报告涉及没授权的塘；凭据换人、过期 | 通过 | 跨两塘的报告和资料不列出、换凭据 404；凭据换别家保险的人 404、养殖公司的人 404、121 秒后 410 `MEDIA_GRANT_EXPIRED`、收回授权后 404、改签名 404 |
| 4 | 地块 | 通过 | 档案、照片（含下载）、天气 200 有内容；读数、设备、预警、AI、养殖记录、资料 200 且 `available:false` |
| 5 | 小程序走查 | 通过 | 微信登录 → `/me` 认出保险人员 → 保险首页（不经“我的公司”页）→ 塘详情九块全部读好 → 预警列表和详情 → 我的 → 退出（旧令牌 401）；保险分包 WXML 无任何输入、表单、认领、处理、编辑入口；养殖公司超管登录照旧进公司首页；`node --test tests/login-wechat.test.cjs tests/insurer-*.test.cjs` 46/46 |
| 6 | 解除微信绑定 / 停用 | 通过 | 解除后 `wechat_bound=false`（显示“还没登录过”）、微信身份 0 行；停用后小程序会话和扫码电脑会话 `/me`、`/insurer/home` 都 401，列表显示“已停用” |
| 加 | 跨入口一致（小程序 / 扫码电脑 / 平台超管预览） | 通过 | `/home`、`/units`、塘档案、读数、预警、跨公司预警三入口返回完全相同；`/insurer/me` 预览时 `display_name=null`、`alert_push=false`（预览没有具体的人，设计如此） |

需要决定（不算不通过）：后台解除微信绑定会让小程序会话立即 401，但这个人此前扫码登录的电脑会话仍有效（`/me` 200），设计稿没写电脑会话要不要一并作废。

## 5. 上线前闸门与遗留

- 074 先在生产备份演练库（55859）上执行、回退、再执行各一遍，前后核对 `farm._history_contract_ok()` 为真；要用户授权。
- 上线顺序：数据库 070–074 → 后端和后台 → 小程序上传（上传、体验版、提审、发布都要用户单独授权；上传前提交并打 `v<版本号>` 标签；先在微信开发者工具或真机走查一遍）。
- 上线前核对线上后端的提交号并合并（第 1 期终审时线上是 `a667005`）。
- 小程序 `npm run check` 在基线就失败于 `pages/reports` 三个页面（6 个事件处理函数），属于报表页会话，上传前要有人修。
- 各任务审查留下的 Minor 见 `.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/progress.md`，留给终审。
