# 保险公司查看授权 第 2 期：九类数据接口与小程序保险界面 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 保险公司的人用小程序登录后直接进保险首页，只看到被授权的塘和地块、被授权的那几类数据。做完这一期，保险公司的人能在手机上看；大屏（第 3 期）和预警提醒（第 4 期）还没有。

**Architecture:** 后端在第 1 期的 `insurer_access.view` / `view_by_company` 上补齐请求上下文和容错，再按九类数据各做一组只读接口 `/insurer/…`。每个接口只返回白名单字段，不转发内部接口的原始结果。现有读取里有四处不能直接借用（见“查实的现状”），各自换成替身事务内的专用查询。小程序新增分包 `insurer/`（首页、塘详情、预警、我的），登录后按 `GET /me` 的 `insurer` 字段分流，不复用主包页面。

**Tech Stack:** PostgreSQL（迁移 074）、Python（现有农事路由）、React + TypeScript（admin-web 一处小改）、微信小程序原生（`node:test` 测试）。

**Spec:** `docs/plans/INSURER_ACCESS_DESIGN_20261128.md`（已定稿，§5、§9.2、§12.2 三、§13 是本期依据）。样稿 `docs/plans/mockups/insurer-access-20261128.html` 的“② 小程序：保险公司看”视图。第 1 期计划 `INSURER_ACCESS_PHASE1_PLAN_20261129.md` 的“接口”一节继续有效。第 1 期终审 `.superpowers/sdd/INSURER_ACCESS_PHASE1_PLAN_20261129/final-review-report.md` 第六节是 Task 1 的依据。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。不碰本机 55801 端口的测试库，不碰 55859 的演练库。
- 两个仓库：
  - 平台：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-insurer-access-20261128`，分支 `claude/insurer-access`（现在 @0420ce5）。各任务从它开分支，做完合回它。
  - 小程序：从 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp` 开新工作目录 `../huahai-iot-miniapp-insurer-20261129`，分支 `claude/mini-insurer`，基于 `claude/mini-release-20261128` @0a99192（标签 v0.6.4-rc.20261129）。不在旧 main 或历史发布目录上开发。
- 保险接口一律在 `/api/iot/farm/v1/insurer/…` 下，身份级会话（不带公司）。除“换取文件凭据”是 POST 外全部是 GET。保险公司的人不能改任何东西。
- **拿不到一律 404**（`RESOURCE_NOT_FOUND`）：不是保险人员、单元没授权、授权没开这一类、已到期、已收回、单元不存在，返回完全一样。不出现 403，不出现“请联系公司超级管理员”。会话失效是 401。不是保险人员的人调任何 `/insurer/…` 都是 404，唯一例外是第 1 期已定的 `GET /insurer/units`（返回空列表）。保险人员没有任何生效授权时，`/insurer/home` 和 `/insurer/alerts` 返回 200 和空内容。
- **白名单**：每个接口只返回本计划“接口”一节列出的字段。不借用任何按整个基地或整家公司出数的读取。任何情况下都不返回：手机号、人员编号、人员名单、认领人和处理人姓名、提醒接收人、规则阈值（`threshold_text`）、采集配置（485 地址、总线、配置版本、盒子编码）、管理组、仓库和库存批次、饲料品牌和供应商、苗种供应商、定位坐标。唯一允许出现的人名是养殖记录的记录人姓名（设计稿 §15 第 6 条）。
- 九类代码和权限包同第 1 期。只有塘口（`unit_type='POND'`）有读数、设备、预警、AI、养殖记录、报告和检测资料；其他类型的单元这六类返回 `available:false` 和空内容，不调用读取函数。档案、照片、天气对所有类型都有。
- 预警只算水质类（`kind='WATER'`）。设备类预警不出现在任何保险接口和计数里。
- 迁移用 074，写法同第 1 期（中文文件头、`SET LOCAL lock_timeout/statement_timeout`、回退文件、`SECURITY DEFINER` + `search_path=pg_catalog`）。本期不改 `farm.can_read_unit`，不碰历史投影契约。
- 界面全中文，不出现技术词。保险界面上没有任何“填写、处理、认领、编辑、保存到手机”的入口。
- **不要过度测试**：只写证明主流程和权限安全的少量用例；只跑和改动相关的测试，全量只在 Task 14 跑一次。平台全量有 136 条基线失败，小程序 `tests/*.test.js` 是旧主线遗留，都不是本期要修的；本期小程序测试写成 `tests/insurer-*.test.cjs`，用 `node --test tests/insurer-*.test.cjs` 跑。
- 提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。
- 本机测试库的搭法同第 1 期计划 Global Constraints 最后一条；本期每个库还要依次执行 070、071、072、073、074。

## 查实的现状（2026-11-29，`claude/insurer-access` @0420ce5）

写接口之前必须知道的事，行号以这个提交为准。

1. `insurer_access.view` 直接调 `service.run`，不经过 `api.py` 的 `run()`（:184-210）。所以替身事务里没有 `tx.pagination`、`tx.alert_cursor_key`，结果也不过 `formulas.filter_response`；路由级的权限码检查（`service.py:187-198`）不会跑，只剩替身自己的权限码。
2. `unit_profiles.detail` 和 `device_board.devices` 借过来会 403：两者都调 `pond_map_service.member(tx)`（`pond_map_service.py:63-65`），它只认成员关系。`device_board` 还是先读全公司设备再过滤。**都不能用。**
3. `FarmIotReader`（`src/huahai_iot_admin/farm_read.py:91`）自己开连接，不写 `farm.insurer_id`，替身下读不到。**不能用。**能用的是在替身事务里直接调 SQL 函数：`farm.iot_unit_telemetry(unit, metric, since_ms, until_ms, latest_only, gateway, channel, buckets)`、`farm.koi_unit_telemetry(…)`（045 的快速版，结果相同，不限锦鲤公司）、`farm.overview_iot(units[], '{}', metrics[])`（批量当前读数，Python 封装 `market_export.read_latest(tx, unit_ids, metric_codes)`，`market_export.py:349`）。它们入口都只靠 `farm.can_read_unit`。
4. 照片列表（`api.py:2423-2510`）和 `Tx.photo`（`repository.py:987`）只查 `photos.read`，**不按塘过滤**，替身下会列出整家公司的照片。**不能用。**照片的归属在 `farm.photo_assignment_revisions.unit_id`，经 `farm.photo_records.current_assignment_id` 取当前归属。
5. 文件凭据的两个路由（`api.py:2588-2680`）都要公司会话，下载时还核 `app_sessions.organization_id`。身份级会话用不了，**要另开一对路由**。凭据格式（JSON 的十六进制 + `.` + HMAC-SHA256，120 秒）可以照搬。
6. 报告列表要求“涉及的塘全部可读”，检测资料列表只要求“任一塘可读”（`quality_reports.py:491-493`、`:773-775`）；两者关联塘都是数组列 `unit_ids`。`read_scope_sql` 对替身返回 FALSE，本期保持不变，报告和资料另写专用查询。
7. 预警：`alert_cases.list_alerts(tx, *, status, unit_id, kind, limit, cursor)`（`:246`）按 `tx.scope_sql("unit")` 过滤，可以借用，但 `_view`（`:161`）带 `threshold_text` 和认领人、处理人姓名，详情 `_detail`（`:351`）带处理过程和接收人名单，都要滤掉。详情里的曲线要求权限码 `iot.telemetry.read`。
8. `water_analysis.read_unit(tx, unit_id)`（`water_analysis.py:77`）可以借用；它的结果里 `inputs` 是当前读数值。增氧建议用 SQL `farm.iot_unit_advice(target uuid)`（入口查 `can_read_unit`）。
9. 天气：`weather.target(tx, station_id)`（`weather.py:64`）在替身下能读到授权单元所在的基地；`weather.current(station, provider, proof)` 要在事务外调腾讯天气（做法见 `api.py:245-256`）；预报 `alert_weather.forecast(tx, station_id, 24)`（`alert_weather.py:211`）只读库表。
10. 养殖记录：`FarmService.daily(tx, unit_id)`（`service.py:488`）是单塘、无敏感字段，可以借用。记录详情 `record_detail` 会核仓库范围，替身下带库存行的记录直接 404，**不能用**；事件列表要另写查询。
11. 第 1 期留下的三处：停用保险人员不作废他的会话（`070_insurers.sql:572-575`）；加保险人员时不处理他在别家公司的待处理加入申请；后台还没有“解除微信绑定”。
12. 小程序（`claude/mini-release-20261128` @0a99192）：`services/api.js` 的 `{company:false}` 直接拼 `apiBaseUrl + path`；启动页 `pages/home/index` 调 `f.requireCompany`，没有公司的人会被送到 `pages/login/index`（“我的公司”页）；`GET /me` 的结果不持久化；`services/files.js:11-41` 的下载强制要公司；平台分包 `platform/` 没有底部导航；查手机号结果 `NOT_ADDABLE` 没有处理（`people/add/index.js:94` 会当成新手机号继续走）。

## Review Focus

1. 同一家公司里没授权的塘的照片：不出现在列表里；拿它的文件编号去换凭据是 404。→ Task 6 `test_photos_only_from_this_unit`。
2. 一份报告或检测资料同时涉及一口没授权（或没开“报告和检测资料”）的塘：列表里没有，换凭据 404。→ Task 6 `test_document_needs_every_unit_granted`。
3. 文件凭据换一个人用、过期后用、授权收回后用：都拿不到文件。→ Task 6 `test_media_grant_is_bound_and_short_lived`。
4. 种类互不串：只开“预警”没开“读数”时预警详情没有曲线；只开“AI”没开“读数”时没有读数明细；设备类预警在哪都不出现。→ Task 3 `test_alert_series_needs_readings`、Task 4 `test_ai_inputs_need_readings`。
5. 首页列表里有一口塘刚被收回：其余的塘照常显示，不整页 404。→ Task 1 `test_view_by_company_drops_stale_units`。
6. 保险人员冷启动小程序不落到“我的公司”页；被停用或被移出保险公司后回到登录页，不来回跳。→ Task 9 `insurer 身份分流` 两条用例。

---

## 接口（权威，后端和小程序共用）

前缀 `/api/iot/farm/v1`，身份级会话，返回都包在 `{data: …}` 里。时间是带时区的 ISO 字符串，日期是 `YYYY-MM-DD`。

### 路由

| 方法 路径 | 种类 | 返回 |
|---|---|---|
| `GET /insurer/me` | — | 第 1 期已有，不变 |
| `GET /insurer/units` | — | 第 1 期已有，不变 |
| `GET /insurer/home` | — | `Home` |
| `GET /insurer/units/{unit_id}` | PROFILE | `Profile`（在第 1 期字段上加三项） |
| `GET /insurer/units/{unit_id}/readings` | READINGS | `{available, items:[Reading]}` |
| `GET /insurer/units/{unit_id}/readings/series?channel_key=&range=24h\|7d` | READINGS | `{range, points:[{t, v}]}` |
| `GET /insurer/units/{unit_id}/devices` | DEVICES | `{available, items:[Device]}` |
| `GET /insurer/alerts?state=open\|ended` | ALERTS | `{items:[Alert], more}`，跨公司，最多 50 条 |
| `GET /insurer/units/{unit_id}/alerts?state=open\|ended&cursor=` | ALERTS | `{available, items:[Alert], next_cursor}` |
| `GET /insurer/units/{unit_id}/alerts/{alert_id}` | ALERTS | `Alert` + `series:[{t,v}]\|null` |
| `GET /insurer/units/{unit_id}/ai` | AI | `{available, analysis:Analysis\|null, advice:[Advice]}` |
| `GET /insurer/units/{unit_id}/records?cursor=&limit=` | RECORDS | `{available, cycles:[Cycle], daily:[Daily], events:{items:[Event], next_cursor}}` |
| `GET /insurer/units/{unit_id}/photos?cursor=&limit=` | PHOTOS | `{items:[Photo], next_cursor}` |
| `GET /insurer/units/{unit_id}/documents` | DOCUMENTS | `{available, reports:[Report], lab_documents:[LabDocument]}` |
| `GET /insurer/units/{unit_id}/weather` | WEATHER | `Weather` |
| `POST /insurer/units/{unit_id}/media/{asset_id}/access` | PHOTOS 或 DOCUMENTS | `{url, headers:{"X-Farm-Media-Grant": …}, expires_at}` |
| `GET /insurer/media/{asset_id}/download`（带 `X-Farm-Media-Grant` 头） | 同上 | 文件本身 |

### 数据结构

```
Home     {insurer:{insurer_id,name},
          stats:{units:int, alerting:int, offline:int},
          groups:[{organization:{id,name}, station:{station_id,name},
                   units:[{unit_id,name,code,unit_type,categories,valid_until,
                           status:"ALERTING"|"OFFLINE"|null, offline:bool|null,
                           readings:[{metric_code,metric_name,value_text,unit}]|null}]}]}
Profile  第 1 期字段 + {status, species:[text], geometry:{shape,coordinate_system}|null}
Reading  {channel_key, metric_code, metric_name, unit, value_text, observed_at, probe_name}
Device   {name, status, status_label, last_data_at,
          probes:[{name, metric_name, status, status_label, last_data_at}]}
Alert    {alert_id, unit_id, unit_name, station_name, organization_name,
          metric_name, unit, severity, condition, handling, display_state,
          last_value, peak_value, opened_at, recovered_at, duration_minutes}
Analysis {status, level, analyzed_at, conclusion, advice, limitation,
          items:[原样], inputs:[{label,value_text,observed_at}]|null}
Advice   {title, content, severity, generated_at, valid_until}
Cycle    {cycle_id, state, opened_at, closed_at, species:[text]}
Daily    {business_date, event_type, direction, count, weight_kg, feed_kg}
Event    {record_id, event_type, occurred_at, business_date, recorder_name,
          direction:"IN"|"OUT"|null, count, weight_kg, feed_kg, other_units:[text]}
Photo    {photo_id, asset_id, captured_at, capture_date, category_code}
Report   {report_id, title, report_type, date_from, date_to, updated_at, asset_id}
LabDocument {document_id, title, updated_at, asset_id, content_type}
Weather  {station_name,
          current:{state, reason_code, location_basis, provider, current, received_at},
          forecast:{state, issued_at, valid_from, valid_until, items}|null}
```

### 规则

- **首页** `Home`：`stats.units` 是此刻能看的单元数。`status`：这口塘开了“预警”且有未结束的水质预警（`condition='ACTIVE'`）→ `ALERTING`；否则开了“设备状态”且设备离线 → `OFFLINE`；否则 `null`。`offline`：开了“设备状态”的塘口按离线口径给真或假，其余给 `null`（一口塘同时预警和离线时 `status` 是 `ALERTING`、`offline` 仍为真，大屏的“设备在线数”靠它算）。`stats.alerting` / `stats.offline` 分别只统计开了“预警” / “设备状态”的塘（一口塘两个都中时两个数都计入）。`readings` 只在塘开了“读数”时给，固定三项、按这个顺序：溶解氧 41206、水温 41201、pH 41202，没有读数的那项不出现；没开“读数”或不是塘口给 `null`。
- **设备状态的口径**：和养殖公司设备页一致（`device_board.py:31-46` 的 `DELAYED_AFTER` 30 分钟、`OFFLINE_AFTER` 6 小时、`_data_status`、`STATUS_LABELS`），按最近一次收到数据的时间判断。盒子的 `last_data_at` 取它下面探头里最新的一个；盒子的状态按这个时间算。首页的“离线” = 这口塘最新的一条读数超过 6 小时；一条读数都没有的塘不算离线。从未上报过数据的探头不在列表里（本期不读设备登记表）。
- **读数**：`channel_key` 是 `gateway_id + "~" + channel_id`，只用来取曲线，界面上不显示。曲线 `range=24h` 取 48 个点，`7d` 取 84 个点；`channel_key` 必须是这口塘当前读数里的某一路，否则 404；`range` 不是这两个值 422。
- **预警** `state=open` = 还没结束的（包含已认领和已处理但未恢复的）；`ended` = 已恢复或已关闭的。跨公司列表每家公司最多取 50 条，合并后按 `opened_at` 新的在前取 50 条，被截掉时 `more=true`。单塘列表：`open` 一次给全，`ended` 用游标翻页（每页 50）。详情的 `series` 只在这口塘同时开了“读数”时给，否则 `null`。`alert_id` 不属于这口塘、或是设备类 → 404。
- **AI**：`analysis` 取 `water_analysis.read_unit` 的 `water_analysis`；`inputs` 只在这口塘同时开了“读数”时给，否则 `null`。`advice` 取 `farm.iot_unit_advice`，只留此刻有效的（`valid_until` 为空或晚于现在），最多 20 条，新的在前。
- **养殖记录**：`cycles` 新的在前；`daily` 只给最近 30 个有记录的日期；`events` 按 `occurred_at` 新的在前、游标翻页（默认每页 30）、不含已作废的记录。`count` / `weight_kg` 是这条记录里落在本塘的数量；`feed_kg` 只在投喂记录有值。转塘记录的 `direction` 是本塘的方向，`other_units` 是对方塘的名称：对方塘也在这家保险公司此刻能看、且开了“养殖记录”的范围里就给塘名，否则给字符串 `其他塘`。`species` 取这个塘期关联批次的品种名。
- **照片**：只列当前归属是这口塘（归属状态 `UNIT_ONLY` 或 `UNIT_CYCLE`）、没有作废、文件已核验的照片。`captured_at` 新的在前，游标翻页（默认每页 30）。
- **报告和检测资料**：设 S = 这家保险公司此刻在这家养殖公司里开了“报告和检测资料”的全部单元。只列 `unit_ids` 包含这口塘、且 `unit_ids` 全部在 S 里的报告和资料。报告只列已经生成过的（`latest_version` 不为空），`asset_id` 是最新版本的 PDF；检测资料只列 `status='ACTIVE'` 的，`asset_id` 是当前版本的原件。都按 `updated_at` 新的在前，各最多 100 条。
- **天气**：`current` 是 `weather.current` 结果里列出的那六个字段（小程序现有的 `weatherView` 可以直接吃）；`forecast` 取 `alert_weather.forecast` 结果里列出的那五个字段，读不到给 `null`。
- **文件凭据**：`access` 先判定这个文件属于哪一类：是这口塘的照片（按“照片”规则）→ 要求开了“照片”；是“报告和检测资料”规则下可见的报告 PDF 或资料原件 → 要求开了“报告和检测资料”；其余一律 404。凭据内容 `{asset, unit, actor, session, insurer, exp: 现在+120 秒}`，签名方式同现有凭据。`url` 是 `/api/iot/farm/v1/insurer/media/{asset_id}/download`。`download` 依次核：签名、没过期（过期 410）、凭据里的文件、人、会话与当前请求一致、此刻再做一遍 `access` 的归属和授权判定，全部通过才给文件。只有查看用途，没有下载用途。

### 错误码

| 码 | HTTP | 什么时候 |
|---|---|---|
| `RESOURCE_NOT_FOUND` | 404 | 见 Global Constraints |
| `VALIDATION_FAILED` | 422 | `range`、`state`、`limit` 取值不对 |
| `CURSOR_INVALID` | 409 | 游标无效（沿用现有） |
| `MEDIA_GRANT_EXPIRED` | 410 | 文件凭据过期 |
| `AUTH_REQUIRED` | 401 | 会话失效 |

### 后端内部接口（Task 1 产出，Task 2–7 使用）

```python
# src/huahai_iot_farm/insurer_access.py
def view(service, actor, unit_id, category, operation, *, also=(), widen=False, page=None)
    # also：这口塘同时开了这些种类时，把它们的权限码也并进替身（没开的不并）
    # widen：替身范围放到“这家公司里此刻开了 category 的全部可见单元”，默认只有这一口
    # page：(signing_key, cursor, limit, filters)，给了就设 tx.pagination
    # 事务里可用：tx.insurer_unit（这口塘那一项）、tx.insurer_visible（此刻全部可见单元）、
    #            tx.alert_cursor_key（= service.alert_cursor_key）
    # operation 里抛出的 403 一律改成 404；返回值过 formulas.filter_response

def view_by_company(service, actor, category, operation) -> list
    # 同第 1 期；某口塘在两次事务之间失效时去掉它继续，一家公司全失效就跳过这家

# src/huahai_iot_farm/insurer_api.py
def install(router, *, service, result, signing_key) -> None
    # 由 api.py 的 install_farm_routes 调用；内部依次调各模块的 install(router, ctx)
@dataclass(frozen=True)
class Ctx: service; result; signing_key
    def who(self, request) -> tuple[dict, dict, list[dict]]       # (actor, 保险身份, 此刻可见单元)；不是保险人员 → 404
    def unit(self, request, unit_id, category, operation, **kw)   # 取身份 → view → result
    def companies(self, request, category, operation) -> list     # 取身份 → view_by_company
    def page(self, request, default_limit)                        # 从查询参数取 (signing_key, cursor, limit, {})
    def pond_only(self, tx) -> bool                               # tx.insurer_unit["unit_type"] == "POND"
```

各模块取身份、开查看事务一律经 `ctx.who` / `ctx.unit` / `ctx.companies`，不直接调 `insurer_access.identity` / `view` / `view_by_company`。第 3 期的平台预览只改这三个方法的内部，各模块不用动。

各类数据的模块（每个模块一个 `install(router, ctx)`，Task 1 先建好空壳；另外两个空壳 `insurer_screen.py`、`insurer_channels.py` 留给第 3、4 期）：

| 模块 | 路由 | 任务 |
|---|---|---|
| `insurer_monitor.py` | `units/{id}`（扩充）、`readings`、`readings/series`、`devices` | Task 2 |
| `insurer_alerts.py` | `alerts`、`units/{id}/alerts`、`units/{id}/alerts/{alert_id}` | Task 3 |
| `insurer_insight.py` | `units/{id}/ai`、`units/{id}/weather` | Task 4 |
| `insurer_records.py` | `units/{id}/records` | Task 5 |
| `insurer_media.py` | `units/{id}/photos`、`units/{id}/documents`、`media` 两个 | Task 6 |
| `insurer_home.py` | `home` | Task 7 |

测试共用 `tests/farm/insurer_scene.py`（Task 1 产出）：

```python
@pytest.fixture
def ins(scene)        # 一家保险公司、一个保险人员（身份级会话的 TestClient：ins.client）
                      # ins.farm（养殖公司管理员的 TestClient）、ins.org、ins.station
                      # ins.pond_a、ins.pond_b（同一家公司同一个基地的两口塘）
def grant(ins, units, categories, *, mode="UNITS", valid_from=None, valid_until=None) -> grant_id
def revoke(ins, grant_id)
def second_insurer_client(ins) -> TestClient      # 另一家保险公司的人，什么授权都没有
```

---

## 后端

### Task 1：查看层补强、迁移 074、路由骨架

**在哪做**：主工作目录，分支 `claude/insurer-p2-base`（从 `claude/insurer-access` 分出）；测试库 55853（已有 070–073）。

**Files:**
- Create: `sql/baseline/next/074_insurer_phase2.sql`、`sql/baseline/next/rollback/074_insurer_phase2_down.sql`
- Create: `src/huahai_iot_farm/insurer_api.py`，以及八个空壳模块 `insurer_monitor.py` `insurer_alerts.py` `insurer_insight.py` `insurer_records.py` `insurer_media.py` `insurer_home.py` `insurer_screen.py` `insurer_channels.py`（各只有 `def install(router, ctx): pass`；后两个是第 3、4 期的）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example:14-17`（现在只放行了 `/insurer/me`、`/insurer/units`、`/insurer/units/{uuid}` 三条具体路径；把“接口”一节的其余十四条逐条加上，写法照同文件已有条目，方法和路径都要对）
- Modify: `src/huahai_iot_farm/insurer_access.py`、`src/huahai_iot_farm/repository.py:1060-1105`（`run` 的保险分支）、`src/huahai_iot_farm/service.py:203-250`、`src/huahai_iot_farm/api.py`（`install_farm_routes` 里调 `insurer_api.install`；`/me` 的保险身份查找 :454）
- Create: `tests/farm/insurer_scene.py`；Modify: `tests/farm/test_insurer_access_postgres.py`（改用它）
- Test: `tests/farm/test_insurer_view_p2_postgres.py`、`tests/farm/test_insurer_074_postgres.py`

**Interfaces:**
- Consumes: 第 1 期的 `InsurerView`、`farm.insurer_grant_unit_rows`、`farm.current_insurer`。
- Produces: “后端内部接口”一节的全部内容；迁移 074。

迁移 074（都是 `CREATE OR REPLACE`，回退文件恢复 070 / 072 的原文、删除新函数）：

| 对象 | 改什么 |
|---|---|
| `farm.insurer_can_read_unit(target uuid)` | 语义不变，改成定点查：先按 `target` 找到单元、基地、公司（都在用，公司是水产养殖类型），再查这家保险公司有没有此刻生效、未收回、覆盖它的授权（`insurer_grant_units` 里有这个单元，或 `insurer_grant_stations` 里有它的基地）。不再调 `insurer_grant_unit_rows`。人员和平台超管那一段原样保留。签名、属主、授权都不变 |
| `admin_rpc.insurer_member_update` | 状态从 ACTIVE 改成 SUSPENDED 时，作废这个人全部未作废的 `farm.app_sessions`（写法照 `019_member_management.sql:467` 那一段：先把 `farm.actor_id` 临时设成目标人，改完设回去）；他有关联的电脑账号时，一并作废电脑会话（照 `018_member_stop_sessions.sql:39-48`） |
| `admin_rpc.insurer_member_add` | 加人成功后，把这个人在各养殖公司 `PENDING` 的 `farm.company_join_requests` 改成 `WITHDRAWN`（字段写法照本人撤回申请的那条 SQL，`api.py:688-703`） |
| `admin_rpc.insurer_member_unbind_wechat(p_member_id uuid, command_value jsonb) RETURNS jsonb` | 新函数，返回 `Member`。开头 `admin_rpc.role_settings_actor()`；删这个人的 `farm.wechat_identities`、作废他的会话（照 `019:432-470`）；幂等和审计照 `insurer_member_update`。属主 `huahai_admin_rpc_owner`，只授 `huahai_admin_login` |

`repository.run` 的保险分支：`InsurerView` 加字段 `drop_stale: bool = False`。为真时把 `insurer_units` 换成其中 `farm.insurer_can_read_unit` 仍为真的那些，一个都不剩才 `fail()`；为假时保持现在“全部通过才行”。`view_by_company` 用 `drop_stale=True`，并把某家公司的 404 当成“这家跳过”。

`insurer_access._lookup` 改成只读事务（`FarmService.run` 没有只读参数就照 `insurer_view` 的透传写法加一个）。

`/me`：保险身份查找用保存点包住，`farm.current_insurer` 不存在时按“不是保险人员”处理（074 之前的库上 `/me` 不能 500）。

- [ ] **Step 1：写失败的测试**

```python
# tests/farm/test_insurer_view_p2_postgres.py
def test_view_by_company_drops_stale_units(ins):
    # 授权 pond_a、pond_b（BASIC）。view_by_company 的 operation 里先收回 pond_b 的授权再读
    # （用 monkeypatch 让第二次事务开始前执行 revoke）→ 结果里只有 pond_a，不抛 404

def test_missing_permission_code_is_404_not_403(ins):
    # view(..., "PROFILE", lambda tx: tx.require("production.read")) → FarmError 404 RESOURCE_NOT_FOUND

def test_also_only_adds_codes_of_open_categories(ins):
    # 授权只有 PROFILE、ALERTS。view(..., "ALERTS", op, also=("READINGS",)) → op 里
    # "iot.telemetry.read" not in tx.permissions()；改成授权含 READINGS 后 → in

def test_widen_covers_same_company_units_with_category(ins):
    # pond_a、pond_b 都开 DOCUMENTS。view(pond_a, "DOCUMENTS", op, widen=True) → sorted(tx.insurer_units) == 两口塘
    # pond_b 没开 DOCUMENTS 时 → 只有 pond_a

def test_page_sets_pagination(ins):
    # view(..., page=(key, None, 2, {})) → op 里 tx.page("SELECT … FROM farm.production_units …") 返回 has_more / next_cursor

# tests/farm/test_insurer_074_postgres.py
def test_can_read_unit_same_answers_as_before():
    # 整个基地授权、指定塘授权、未开始、已到期、已收回、塘停用、保险公司停用：结果与 072 版逐项相同
def test_suspending_member_revokes_sessions():
    # 停用后这个人的 app_sessions.revoked_at 都不为空；用旧令牌请求 /insurer/me → 401
def test_adding_member_withdraws_pending_join_requests():
def test_unbind_wechat_removes_identity_and_sessions():
def test_migration_074_round_trip():
    # 执行 → 回退 → 再执行，不报错；回退后 insurer_member_unbind_wechat 不存在
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_view_p2_postgres.py tests/farm/test_insurer_074_postgres.py -q`。
- [ ] **Step 3：写 074 和回退文件；改 `repository.py`、`insurer_access.py`、`service.py`；建 `insurer_api.py` 和六个空壳；`api.py` 接线；抽出 `tests/farm/insurer_scene.py`。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_insurer_access_postgres.py tests/farm/test_insurer_read_072_postgres.py tests/farm/test_insurers_070_postgres.py tests/farm/test_screen_accounts_postgres.py tests/admin/test_farm_deployment_assets.py -q`（最后一个核对 nginx 示例，它有 2–4 条基线失败，只看有没有新增的）。
- [ ] **Step 5：提交** `feat(insurer): 查看层补强、路由骨架与迁移 074`。

### Task 2：档案、读数和曲线、设备状态

**在哪做**：工作目录 `huahai-iot-insurer-p2-monitor`，分支 `claude/insurer-p2-monitor`（从 Task 1 的提交分出）；测试库 55851（补执行 071–074）。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_monitor.py`；`src/huahai_iot_farm/api.py:611-635`（把第 1 期的 `GET /insurer/units/{unit_id}` 搬进 `insurer_monitor.py`，原处删掉）
- Test: `tests/farm/test_insurer_monitor_postgres.py`

**Interfaces:**
- Consumes: `ctx.unit`、`ctx.pond_only`；SQL `farm.iot_unit_telemetry`、`farm.koi_unit_telemetry`；`device_board` 的 `_data_status`、`STATUS_LABELS`；`alert_settings._metric_lookup()`（指标名称和单位）。
- Produces（Task 7 和小程序使用）：`insurer_monitor.reading_rows(tx, unit_id) -> list[dict]`（这口塘每一路的最新一条，已是 `Reading` 的形状外加内部用的 `gateway_id`、`gateway_name`）、`insurer_monitor.device_items(rows, now) -> list[Device]`（纯函数）。

要点：

- 档案不调 `unit_profiles.detail`。在第 1 期的基础上加：`status`（单元状态）、`species`（当前未结束塘期关联批次的品种名，去重；没有就 `[]`）、`geometry`（`farm.unit_geometry_versions` 里版本号最大的一条的 `shape` 和 `coordinate_system`；没有就 `null`）。
- 当前读数：替身事务里 `SELECT farm.iot_unit_telemetry(%s,NULL,NULL,NULL,true,NULL,NULL,200)`，逐条转成 `Reading`。把结果行转成数值和时间的做法参照 `alert_cases._series`（`:321-348`）。`probe_name` 取 `point_name`。
- 曲线：先取当前读数确认 `channel_key` 属于这口塘，再调 `farm.koi_unit_telemetry(unit, metric_code, since_ms, until_ms, gateway_id, channel_id, buckets)`（做法照 `market_export.read_chunk`，`:364`）。
- 设备：把当前读数按盒子分组得到 `Device`；盒子名取 `gateway_name`。
- 不是塘口：`readings`、`devices` 返回 `{available:false, items:[]}`；`series` 404。

- [ ] **Step 1：写失败的测试**（造读数的做法照 `tests/farm/test_koi_fast_series_045_postgres.py`）

```python
def test_profile_adds_species_and_geometry(ins):
    # 有塘期和地理范围的塘 → species == ["南美白对虾"]，geometry.coordinate_system 有值
    # 返回的键集合恰好是 Profile 列出的那些（没有 group_id、created_by）

def test_readings_are_whitelisted(ins):
    # 授权 BASIC。GET readings → items 每项的键集合 == Reading 的七个键
    # 响应文本里不出现 "modbus"、"config_revision"、"gateway_code"

def test_series_needs_channel_of_this_unit(ins):
    # 用 pond_a 的 channel_key 取 pond_a 曲线 200，points 非空且每项只有 t、v
    # 把 pond_b 的 channel_key 拿到 pond_a 下取 → 404；range=30d → 422

def test_devices_status_follows_last_data(ins):
    # device_items：最新数据 10 分钟前 → NORMAL “正常”；2 小时前 → DELAYED；7 小时前 → OFFLINE “离线”

def test_category_gate_and_non_pond(ins):
    # 只授权 PROFILE：readings、devices、series 都是 404
    # 地块授权 BASIC：readings == {available:false, items:[]}
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_monitor_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_insurer_access_postgres.py -q`（`GET /insurer/units/{id}` 搬家后第 1 期的用例仍通过）。
- [ ] **Step 5：提交** `feat(insurer): 保险查看的档案、读数曲线与设备状态接口`。

### Task 3：预警

**在哪做**：工作目录 `huahai-iot-insurer-p2-alerts`，分支 `claude/insurer-p2-alerts`（从 Task 1 分出）；测试库 55852（补执行 072–074）。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_alerts.py`
- Test: `tests/farm/test_insurer_alerts_postgres.py`

**Interfaces:**
- Consumes: `alert_cases.list_alerts`、`alert_cases._load`、`alert_cases._series`、`view(..., also=("READINGS",))`、`view_by_company`。
- Produces: `insurer_alerts.alert_view(row: dict, organization_name: str) -> Alert`（从 `list_alerts` 的一项挑出白名单字段；Task 14 的封闭性测试也用它）。

要点：

- 一律带 `kind="WATER"` 调 `list_alerts`。`state=open` 调两次（`status="active"`、`status="handling"`，各 `limit=200`）合并；`state=ended` 调一次 `status="ended"`。
- 跨公司列表先 `ctx.who(request)`（不是保险人员 404），再 `ctx.companies(request, "ALERTS", …)`，每家公司里不传 `unit_id`（替身范围就是开了“预警”的塘）。
- 详情：`view(unit, "ALERTS", op, also=("READINGS",))`；`op` 里 `_load` 后核对 `row["unit_id"] == unit_id` 且 `row["kind"] == "WATER"`，否则 `fail()`；`"READINGS" in tx.insurer_unit["categories"]` 时 `series = alert_cases._series(tx, row, now)`，否则 `None`。不返回处理过程、接收人、建议措施。
- 不是塘口：单塘列表返回 `{available:false, items:[], next_cursor:null}`。

- [ ] **Step 1：写失败的测试**（造预警的做法照 `tests/farm/test_alert_drills.py` 或现有预警用例里直接插 `farm.alerts` 的写法）

```python
def test_alert_rows_are_whitelisted_and_water_only(ins):
    # pond_a 有一条水质预警（已被养殖公司的人认领）和一条设备类预警。授权 RISK。
    # GET /insurer/alerts?state=open → 只有水质那条；键集合 == Alert 的键
    # 响应文本里不出现认领人姓名、"threshold"、"claimed"

def test_alert_list_spans_companies_and_respects_category(ins):
    # 两家公司各一口塘有预警，一口授权含 ALERTS、一口不含 → 列表只有含的那口

def test_alert_series_needs_readings(ins):
    # 授权 PROFILE+ALERTS：详情 series is None；再加 READINGS：series 是列表

def test_alert_detail_of_other_unit_is_404(ins):
    # pond_b 的预警编号放在 /insurer/units/{pond_a}/alerts/{id} 下 → 404；设备类预警编号 → 404

def test_ended_alerts_paginate_with_cursor(ins):
    # 造 51 条已恢复的预警 → 第一页 50 条且 next_cursor 非空，第二页 1 条
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_alerts_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过。**
- [ ] **Step 5：提交** `feat(insurer): 保险查看的预警接口`。

### Task 4：AI 分析和建议、天气

**在哪做**：接 Task 3 的工作目录，另开分支 `claude/insurer-p2-insight`（从 Task 1 分出）；测试库 55852，在 Task 3 之后做。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_insight.py`
- Test: `tests/farm/test_insurer_insight_postgres.py`

**Interfaces:**
- Consumes: `water_analysis.read_unit`、SQL `farm.iot_unit_advice`、`weather.target`、`weather.current`、`service.weather_provider`、`service.weather_coordinate_proof`、`alert_weather.forecast`。
- Produces: 两个路由。

要点：

- AI：`view(unit, "AI", op, also=("READINGS",))`。`Analysis` 只取列出的字段；`inputs` 按“规则”一节。
- 天气：第一次 `view(unit, "WEATHER", …)` 里取 `weather.target(tx, tx.insurer_unit["station_id"])` 和预报；事务外调 `weather.current(station, service.weather_provider, service.weather_coordinate_proof(station))`；再 `view` 一次确认授权还在（不在就 404，不返回已经取到的天气）。不做现有路由里的版本比对。

- [ ] **Step 1：写失败的测试**（天气服务用现有测试里的假 provider，做法照 `tests/farm` 里现有的天气用例）

```python
def test_ai_inputs_need_readings(ins):
    # pond_a 有一份 AI 水质分析结果。授权 PROFILE+AI：analysis.conclusion 有值、analysis.inputs is None
    # 授权再加 READINGS：inputs 是列表

def test_ai_is_gated_and_pond_only(ins):
    # 没开 AI → 404；地块开了 AI → {available:false, analysis:null, advice:[]}

def test_weather_for_unit_station(ins):
    # 授权 BASIC → 200，station_name 正确，current 的键集合是列出的六个；没开 WEATHER → 404
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_insight_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_water_analysis.py -q`。
- [ ] **Step 5：提交** `feat(insurer): 保险查看的 AI 分析与天气接口`。

### Task 5：养殖记录

**在哪做**：主工作目录，分支 `claude/insurer-p2-records`（从 Task 1 分出）；测试库 55853，在 Task 1 之后做。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_records.py`
- Test: `tests/farm/test_insurer_records_postgres.py`

**Interfaces:**
- Consumes: `service.daily(tx, unit_id)`、`ctx.page`、`view(..., widen=True, page=…)`、`tx.insurer_visible`。
- Produces: 一个路由。

要点：

- `view(unit, "RECORDS", op, widen=True, page=ctx.page(request, 30))`。`widen` 只为了能读到对方塘的名字；所有查询都显式带 `unit_id = 这口塘`。
- `cycles`：`farm.unit_cycles` 这口塘的全部塘期；`species` 经 `farm.cycle_batch_links` → `farm.batch_profiles`。
- `daily`：`service.daily` 的结果只留列出的六个字段，取最近 30 个日期。
- `events`：专用查询。记录范围和排序同现有事件列表（`api.py:1653-1672`），但只取在本塘有落位行的记录、排除已作废的；数量取当前修订里属于本塘的落位行（和 `record_detail` 的 `production_lines` 同一来源，`service.py:569-574`）；`feed_kg` 用 `service.daily` 里投喂量的同一口径（`service.py:488-514`）；`recorder_name` 取 `farm.business_users.display_name`；`other_units` 取同一条记录里不属于本塘的落位行的塘，按“规则”一节换成塘名或 `其他塘`。
- 不调 `record_detail`、`workspace`、`formulas.load_sources`。

- [ ] **Step 1：写失败的测试**（造生产记录用 `ins.farm` 走现有接口，做法照 `tests/farm` 里现有的生产记录用例）

```python
def test_records_timeline_for_one_pond(ins):
    # pond_a：放苗 30 万尾、投喂 42 kg、记死亡。授权 UNDERWRITING。
    # events.items 三条，event_type 和数量正确，recorder_name 是记录人姓名
    # cycles[0].species == ["南美白对虾"]；daily 有对应日期的行
    # 响应文本里不出现记录人的手机号、"lot_id"、"supplier"、"warehouse"

def test_transfer_hides_ungranted_counterpart(ins):
    # pond_a 转塘到 pond_b。只授权 pond_a → other_units == ["其他塘"]
    # pond_b 也授权且开了 RECORDS → other_units == [pond_b 的名字]
    # pond_b 授权了但没开 RECORDS → 仍是 ["其他塘"]

def test_records_gate_and_pagination(ins):
    # 没开 RECORDS → 404；limit=1 → next_cursor 非空，带它取下一页是另一条
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_records_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过。**
- [ ] **Step 5：提交** `feat(insurer): 保险查看的养殖记录接口`。

### Task 6：照片、报告和检测资料、文件凭据

**在哪做**：工作目录 `huahai-iot-insurer-p2-media`，分支 `claude/insurer-p2-media`（从 Task 1 分出）；新测试库容器 `huahai-insurer-pg16-d`，端口 55854。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_media.py`
- Test: `tests/farm/test_insurer_media_postgres.py`

**Interfaces:**
- Consumes: `ctx.signing_key`、`ctx.page`、`view(..., widen=True)`、`service.private_storage_root`、`service.context(request)`（身份级）。凭据的编码和核验照 `api.py:2588-2680`，不改那两个现有路由，也不改 `media.asset_access`、`quality_reports.read_scope_sql`。
- Produces:
  - `insurer_media.photo_rows(tx, unit_id)`、`insurer_media.document_rows(tx, unit_id) -> {"reports":[…], "lab_documents":[…]}`（都是专用查询，按“规则”一节）
  - `insurer_media.authorize(service, actor, unit_id, asset_id) -> str`（返回 `"PHOTOS"` 或 `"DOCUMENTS"`，否则 `fail()`；`access` 和 `download` 都调它）

要点：

- 报告和资料的查询在 `view(unit, "DOCUMENTS", op, widen=True)` 里做，S 就是 `tx.insurer_units`：条件是 `%s = ANY(unit_ids) AND unit_ids <@ %s::uuid[]`。
- `download` 用 `FileResponse`，`Cache-Control: private, no-store`。凭据里的会话：小程序登录的记 `actor["session_id"]`，电脑登录的记 `admin_user_id` 和 `admin_session_id`（第 3 期保险大屏用），两种的写入和核对都照现有凭据的写法（`api.py:2588-2680`）。
- 文档分类会话（`claude/doc-category`，迁移 062）给检测资料加了分类，还没发布。本期不依赖它；`LabDocument` 先不带分类。Task 14 合并时如果它已经在线，再补一个 `category` 字段。

- [ ] **Step 1：写失败的测试**（传照片、生成报告、传检测资料都用 `ins.farm` 走现有接口；`private_storage_root` 用 `tmp_path`）

```python
def test_photos_only_from_this_unit(ins):
    # pond_a、pond_b 各一张照片，另有一张没归属的。授权 pond_a（含 PHOTOS）。
    # GET photos → 只有 pond_a 那张；键集合 == Photo 的五个键（没有 latitude、note、original_author_id）
    # 用 pond_b 那张的 asset_id 调 access → 404

def test_document_needs_every_unit_granted(ins):
    # 资料甲只挂 pond_a；资料乙挂 pond_a + pond_b。只授权 pond_a（含 DOCUMENTS）→ 列表只有甲；乙的 access 404
    # pond_b 也授权但没开 DOCUMENTS → 仍只有甲；pond_b 开了 DOCUMENTS → 甲乙都有

def test_media_grant_is_bound_and_short_lived(ins):
    # access → 用返回的 url 和头下载 200，内容与上传的一致
    # 另一个保险人员（second_insurer_client）拿这份凭据 → 404
    # 时钟拨到 121 秒后 → 410；收回授权后用还没过期的凭据 → 404

def test_photos_and_documents_are_gated(ins):
    # 只授权 BASIC：photos、documents、access 都是 404
    # 养殖公司的人拿自己的公司会话调 /insurer/media/{id}/download → 404
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_media_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑现有的文件凭据用例（`grep -l "X-Farm-Media-Grant" tests/farm/*.py` 找到的那几个）确认没动到现有路由。
- [ ] **Step 5：提交** `feat(insurer): 保险查看的照片、报告资料与文件凭据接口`。

### Task 7：首页汇总

**在哪做**：主工作目录，分支 `claude/insurer-p2-home`（从 Task 1 分出）；测试库 55853，在 Task 5 之后做。不依赖 Task 2、3 的代码（只用现有模块），可以和它们同时进行。

**Files:**
- Modify: `src/huahai_iot_farm/insurer_home.py`
- Test: `tests/farm/test_insurer_home_postgres.py`

**Interfaces:**
- Consumes: `ctx.who`、`ctx.companies`、`market_export.read_latest`、`device_board.OFFLINE_AFTER`、`alert_settings._metric_lookup()`。
- Produces: `GET /insurer/home`。

要点：

- `ctx.who(request)` 取身份和可见单元（没有可见单元时直接返回空的 `groups` 和全 0 的 `stats`，不是 404；不是保险人员 404）。
- 三次 `ctx.companies`：`"READINGS"` 取三项主要读数（`read_latest(tx, 单元, [41206, 41201, 41202])`）；`"DEVICES"` 取每口塘最新一条读数的时间（`read_latest(tx, 单元, 全部水质指标代码)`，指标代码从 `_metric_lookup()` 取）；`"ALERTS"` 一条 SQL 数每口塘未结束的水质预警（`farm.alerts`，`organization_id = tx.org AND kind='WATER' AND condition='ACTIVE' AND unit_id = ANY(tx.insurer_units)`）。只对塘口做这三件事。
- 分组和排序沿用 `insurer_visible_units` 的顺序（公司、基地、塘名）。

- [ ] **Step 1：写失败的测试**

```python
def test_home_groups_units_with_status_and_readings(ins):
    # pond_a：RISK，有未结束的水质预警，有读数；pond_b：只 PROFILE。
    # stats == {units:2, alerting:1, offline:0}
    # pond_a：status == "ALERTING"，readings 三项按 溶解氧、水温、pH 的顺序
    # pond_b：status is None，readings is None

def test_home_counts_only_open_categories(ins):
    # pond_b 也有未结束的预警但授权没开 ALERTS → alerting 仍是 1，pond_b.status is None
    # pond_a 最新读数 7 小时前且开了 DEVICES、没有预警 → status == "OFFLINE"，stats.offline == 1

def test_home_without_grants_is_empty_not_404(ins):
    # 没有任何生效授权的保险人员 → 200，groups == []，stats 全 0；养殖公司的人 → 404
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_home_postgres.py -q`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过。**
- [ ] **Step 5：提交** `feat(insurer): 保险首页汇总接口`。

### Task 8：平台后台——解除微信绑定，改人员和收回授权时核对保险公司

**在哪做**：工作目录 `huahai-iot-insurer-p2-admin`，分支 `claude/insurer-p2-admin`（从 `claude/insurer-access` 分出，用假仓库测，不依赖 Task 1 的代码）。

**Files:**
- Modify: `src/huahai_iot_admin/insurer_admin.py`（:351-359、:389-397 两个处理函数；新增一个路由和 `PostgresInsurerStore.insurer_member_unbind_wechat`）
- Modify: `deploy/nginx-admin-route-map.conf.example:144-156`（加解除绑定这一条）
- Modify: `admin-web/src/insurers/insurers.api.ts`（:27、:54 的 `note` 改成 `string | null`；新增 `unbindWechat`）、`admin-web/src/insurers/InsurerPeople.tsx`
- Test: `tests/admin/test_insurer_admin_api.py`、`admin-web/src/insurers/insurers.test.tsx`

**Interfaces:**
- Consumes: `admin_rpc.insurer_member_unbind_wechat(p_member_id, command_value)`（Task 1 的 074）。
- Produces: `POST /api/iot/admin/v1/insurers/{insurer_id}/members/{member_id}/unbind-wechat` → `Member`（平台超管、`Idempotency-Key`、CSRF，同其他写接口）。

要点：

- 改人员、解除绑定、收回授权三个处理函数：先用 `insurer_member_list(insurer_id)` / `insurer_grant_list(insurer_id)` 确认这个编号属于路径里的保险公司，不属于就 404，不调写函数。
- 人员表“已登录”的那些行多一个“解除微信绑定”，点第二次确认才发请求；成功后这一行变成“还没登录过”。演示数据传输同步支持。

- [ ] **Step 1：写失败的测试**

```python
# tests/admin/test_insurer_admin_api.py
def test_unbind_wechat_calls_rpc_with_command_value():
    # POST …/members/m1/unbind-wechat + Idempotency-Key → 200，FakeRepo 收到 insurer_member_unbind_wechat("m1", command_value)
def test_member_and_grant_must_belong_to_insurer_in_path():
    # m1 属于保险公司 i1。PATCH /insurers/i2/members/m1 → 404，没有调用写函数；revoke、unbind 同理
```

```tsx
// admin-web/src/insurers/insurers.test.tsx
it('解除微信绑定要第二次确认', async () => { /* 点“解除微信绑定”不发请求；点“确认解除”才调 …/unbind-wechat */ })
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/admin/test_insurer_admin_api.py -q` 和 `cd admin-web && npx vitest run src/insurers`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `cd admin-web && npm run typecheck && npm run build`。
- [ ] **Step 5：提交** `feat(insurer): 后台解除保险人员微信绑定，并核对所属保险公司`。

---

## 小程序

路径都相对小程序工作目录 `huahai-iot-miniapp-insurer-20261129`。页面逻辑的测试用 `vm.runInNewContext` 加载页面并注入假的 `f`、`wx`（做法照 `tests/people-flow.test.cjs:14` 和 `tests/login-wechat.test.cjs:6-34`）；纯函数直接 `require` 来测。

界面以样稿“② 小程序：保险公司看”为准；颜色、间距、卡片用现有的 `app.wxss` 和 `styles/tokens.js`，组件用全局已有的 `hh-pill`、`hh-empty`、`hh-sparkline`。每一块都要有读取中、读取失败（可重试）、没有内容三种状态。

### Task 9：身份分流、分包骨架、“我的”、加人提示

**在哪做**：新建工作目录和分支（见 Global Constraints）。

**Files:**
- Modify: `miniprogram/app.json`（`subPackages` 加 `insurer`：`home/index`、`unit/index`、`alerts/index`、`alerts/detail/index`、`me/index`）
- Modify: `miniprogram/services/session.js`（会话里多存一项 `insurer`）、`miniprogram/services/farm.js:38-43`（`loginRoot`）、`miniprogram/pages/login/index.js:48-99`（`reload`）
- Create: `miniprogram/insurer/shared.js`、`miniprogram/insurer/common.wxml`、`miniprogram/insurer/common.wxss`
- Create: `miniprogram/insurer/components/tabs/index.{js,json,wxml,wxss}`
- Create: `miniprogram/insurer/me/index.{js,json,wxml,wxss}`
- Create: `miniprogram/insurer/home/index.*`、`unit/index.*`、`alerts/index.*`、`alerts/detail/index.*` 的占位页（只有标题和“读取中”，Task 10–13 填）
- Modify: `miniprogram/people/add/index.js:78-94`
- Test: `tests/insurer-routing.test.cjs`、`tests/insurer-shared.test.cjs`；`tests/people-flow.test.cjs` 补一条

**Interfaces:**
- Consumes: `GET /me` 的 `insurer` 字段、`GET /insurer/me`。
- Produces（Task 10–13 使用）：

```js
// miniprogram/services/session.js
session.setInsurer(value)        // value = {insurer_id, name} 或 null；随会话一起存；logout 时清掉
session.snapshot().insurer       // 同上

// miniprogram/insurer/shared.js
const HOME = '/insurer/home/index'
function api(f)                  // {get(path), post(path, data)}：一律 f.api.xxx('/insurer' + path, …, {company:false})
function define(initial, loader) // 页面工厂，做法照 platform/shared.js:13-21：
                                 //   onShow → 没有 userId 或 session.insurer → f.loginRoot(this)
                                 //   调 loader(ctx)；loader 抛 404 且 path 是 /me 或 /home 时 → leave(f)
                                 //   ctx = {active(), set(data), api, f}；页面 data 统一有 loading、error
function leave(f)                // session.setInsurer(null) 后 wx.reLaunch('/pages/login/index')
function has(unit, code)         // unit.categories 里有没有这一类
const POND_ONLY = ['READINGS','DEVICES','ALERTS','AI','RECORDS','DOCUMENTS']
function untilText(unit)         // "可查看到 2027-11-16"
```

分流规则：

- `pages/login/index.js` 的 `reload()` 一开始（已登录时）先 `GET /me`（`{company:false}`）：`me.insurer` 有值 → `session.setInsurer(me.insurer)`，`wx.reLaunch(HOME)`，不再读公司列表；没有值而会话里还存着 → `session.setInsurer(null)`。`/me` 读取失败时按原流程继续，不卡住养殖公司的人。
- `farm.js` 的 `loginRoot(page)`：会话里有 `userId` 和 `insurer` → `wx.reLaunch(HOME)`；否则照旧去登录页。这样冷启动（启动页 `pages/home/index` → `requireCompany` → `loginRoot`）一步到保险首页。
- 401 沿用现有处理（`session.logout()` 清掉 `insurer`，回登录页）。

底部切换 `insurer/components/tabs`：属性 `active`（`home` / `alerts` / `me`），三项“首页、预警、我的”，点别的项 `wx.redirectTo` 到对应页；三个页面在页面底部放它，`onShow` 里 `wx.hideHomeButton()`。塘详情和预警详情是 `navigateTo` 进去的，不放它。

“我的”页：姓名、所属保险公司、身份“保险公司人员（只读）”、退出登录（调现有 `f.logout()`，先确认）。本期没有“接收预警提醒”“绑定微信服务号”“扫码登录大屏”三项（分别在第 4、4、3 期加）。

`people/add/index.js`：`outcome === 'NOT_ADDABLE'` 时停在第一步，提示“这个手机号不能添加，请联系平台”。

- [ ] **Step 1：写失败的测试**

```js
// tests/insurer-routing.test.cjs
test('登录后是保险人员就直接进保险首页', async () => {
  // 假 f.api.get('/me') 返回 {insurer:{insurer_id:'i1',name:'保险公司甲'}}
  // 调登录页 reload() → wx.reLaunch 被调用，url === '/insurer/home/index'；没有请求 /me/companies
  // session.snapshot().insurer.name === '保险公司甲'
})
test('不再是保险人员时清掉标记并留在登录页', async () => {
  // 会话里 insurer 有值，/me 返回 {insurer:null} → session.snapshot().insurer === null，没有 reLaunch 到保险首页
})
test('冷启动时保险人员不落到我的公司页', () => {
  // 会话 {userId:'u1', insurer:{…}, organizationId:''}，调 f.loginRoot(page) → reLaunch 到 '/insurer/home/index'
})
test('保险分包的页面文件齐全', () => {
  // app.json 里 insurer 分包的每个页面都有 .js .json .wxml
})

// tests/insurer-shared.test.cjs
test('保险首页读到 404 就退回登录页，不来回跳', async () => {
  // define 出的页面 onShow，loader 抛 {statusCode:404}（path /home）→ session.insurer 被清掉，reLaunch 到 '/pages/login/index' 恰好一次
})
test('api 一律走身份级', () => { /* api(f).get('/home') → f.api.get 收到 ('/insurer/home', {company:false}) */ })
test('has 和 untilText', () => { /* has({categories:['PROFILE']}, 'ALERTS') === false；untilText({valid_until:'2027-11-16'}) === '可查看到 2027-11-16' */ })
```

`tests/people-flow.test.cjs` 补：查手机号返回 `{outcome:'NOT_ADDABLE'}` → 页面停在第一步，提示文字是“这个手机号不能添加，请联系平台”。

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-*.test.cjs tests/people-flow.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `node --test tests/login-wechat.test.cjs` 和 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 保险身份分流、分包骨架与“我的”页`。

### Task 10：保险首页

**在哪做**：工作目录 `huahai-iot-mini-insurer-home`，分支 `claude/mini-insurer-home`（从 Task 9 的提交分出）。

**Files:**
- Modify: `miniprogram/insurer/home/index.{js,json,wxml,wxss}`
- Create: `miniprogram/insurer/home/view.js`
- Test: `tests/insurer-home.test.cjs`

**Interfaces:**
- Consumes: `GET /insurer/home`；`shared.define`、`tabs`。
- Produces: `view.homeView(raw, filter) -> {title, stats:[{value,label,alert}], filters:[{id,label,active}], groups:[{title, units:[{unitId,name,typeText,statusText,statusTone,readings,hint}]}], empty}`。

规则（对照样稿）：

- 页头是保险公司名称。三个数字：“塘 / 地块”“预警中”“设备离线”；预警中大于 0 时用警示色。
- 筛选四项，`filter` 的取值依次是 `all` / `alert` / `pond` / `field`：全部 / 有预警 / 塘口 / 地块。“有预警” = `status === 'ALERTING'`；“塘口” = `unit_type === 'POND'`；“地块” = 其余类型。
- 分组标题“公司 › 基地”。卡片：名称；类型标签（POND “塘口”，FIELD “地块”，COOP “禽舍”，其他“其他”）；状态标签（ALERTING “预警中”警示色，OFFLINE “设备离线”灰色）；有 `readings` 时显示三项读数（名称 + 数值 + 单位）；没有时显示一行小字：不是塘口 →“地块的读数暂未接入”，是塘口但没开读数 →“未开放读数”。
- 没有任何单元：“暂时没有可以查看的塘。授权生效后会出现在这里。”筛选后为空：“没有符合的塘。”
- 点卡片 `wx.navigateTo('/insurer/unit/index?unit_id=…')`。支持下拉刷新。

- [ ] **Step 1：写失败的测试**

```js
test('homeView 出三个数字、分组和状态', () => {
  // raw：两组，共三口塘（一口 ALERTING 带读数，一口 OFFLINE，一块地 status null）
  // stats 的 value === [3,1,1]；第一口塘 statusText === '预警中'，readings 长度 3
  // 地块 typeText === '地块'，hint === '地块的读数暂未接入'
})
test('筛选', () => {
  // filter 'alert' → 只剩预警那口；'field' → 只剩地块；筛到一条都没有时 empty === '没有符合的塘。'
})
test('没有授权时的空状态', () => { /* groups:[] → empty === '暂时没有可以查看的塘。授权生效后会出现在这里。' */ })
test('点卡片进塘详情', async () => { /* 页面 open 事件 → wx.navigateTo url === '/insurer/unit/index?unit_id=u1' */ })
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-home.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 保险首页`。

### Task 11：塘 / 地块详情（档案、读数和曲线、设备、预警、AI、养殖记录、天气）

**在哪做**：工作目录 `huahai-iot-mini-insurer-unit`，分支 `claude/mini-insurer-unit`（从 Task 9 分出）。

**Files:**
- Modify: `miniprogram/insurer/unit/index.{js,json,wxml,wxss}`
- Create: `miniprogram/insurer/unit/view.js`
- Test: `tests/insurer-unit.test.cjs`

**Interfaces:**
- Consumes: `GET /insurer/units/{id}`、`readings`、`readings/series`、`devices`、`units/{id}/alerts?state=open`、`ai`、`records`、`weather`；`services/weather.js` 的 `weatherView`、`services/alerts.js` 的 `stateText` / `clock`、`services/labels.js` 的 `eventNames`。
- Produces（Task 12 在这上面加两块）：页面 data 里每一块一个键 `sections.<code>`，形状 `{state:'loading'|'ready'|'error'|'none', …}`；`view.js` 导出 `sectionOrder(unit) -> [code…]`、`profileView`、`readingsView`、`devicesView`、`alertsView`、`aiView`、`recordsView`。

规则：

- 先读档案；读到后按 `sectionOrder(unit)` 决定出现哪几块：固定顺序 档案、读数和曲线、设备状态、预警、AI 分析和建议、养殖记录、现场照片、报告和检测资料、天气，只留 `categories` 里有的。没开的种类整块不出现，不显示“无权限”。
- 每一块各自发请求、各自显示读取中 / 失败可重试，互不影响。不是塘口的单元，`POND_ONLY` 里的那几块不发请求，直接显示“暂无数据”。
- 页头：名称、“公司 › 基地 · 可查看到 某日”。档案：类型、面积、品种（没有显示“—”）、位置（有 `geometry` →“已标定地理范围”，没有 →“未标定”）。
- 读数：每一路一格（名称、数值、单位、时间）。点一路在下面展开它的曲线（`hh-sparkline`），可切“近 24 小时 / 近 7 天”。没有读数 →“还没有收到读数”。
- 设备：每个盒子一行（名称、状态、最后上报时间），下面列它的探头。空 →“还没有收到设备数据”。
- 预警：未结束的列出来（标题用指标名称，数值，状态，开始时间），点进 `/insurer/alerts/detail/index?unit_id=&alert_id=`；没有 →“现在没有预警”；底部一行“查看已结束的预警”进 `/insurer/alerts/index?unit_id=`。
- AI：结论、建议、每一项的等级；有 `inputs` 时列出依据的读数；建议列表；底部固定一行“AI 输出仅作参考”。没有结果 →“暂时没有分析结果”。
- 养殖记录：当前塘期（品种、开始日期）；时间线每条一行“日期 事件名 数量”（投喂写 kg，放苗和补苗写尾数，有重量写重量）、记录人；转塘写“转出到 3 号塘”或“从 其他塘 转入”；“加载更多”用 `next_cursor`。
- 天气：现在的天气用 `weatherView`；有预报时列出。读不到 → `weatherView` 的状态文字。
- 页面上没有任何填写、处理、编辑入口。

- [ ] **Step 1：写失败的测试**

```js
test('sectionOrder 只留开放的种类，顺序固定', () => {
  // categories ['PROFILE','WEATHER','ALERTS','READINGS'] → ['PROFILE','READINGS','ALERTS','WEATHER']
})
test('地块的塘口类种类不发请求', async () => {
  // unit_type 'FIELD'，categories 全部九类 → 发出的请求只有 档案、weather（照片、资料那两块归 Task 12）
  // sections.READINGS.state === 'none'
})
test('一块读取失败不影响别的块', async () => {
  // readings 抛错、devices 正常 → sections.READINGS.state === 'error'，sections.DEVICES.state === 'ready'
})
test('recordsView 的转塘文字', () => {
  // {event_type:'TRANSFER', direction:'OUT', other_units:['3 号塘']} → '转出到 3 号塘'
  // {direction:'IN', other_units:['其他塘']} → '从 其他塘 转入'
})
test('aiView 没有 inputs 时不出依据', () => { /* inputs:null → view.inputs.length === 0；disclaimer === 'AI 输出仅作参考' */ })
test('点一路读数取它的曲线', async () => {
  // tap 第一路 → 请求 '/units/u1/readings/series?channel_key=…&range=24h'；切到 7 天 → range=7d
})
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-unit.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 塘和地块详情`。

### Task 12：详情里的现场照片、报告和检测资料

**在哪做**：接 Task 11 的工作目录和分支（改同一个页面，在 Task 11 审查通过后做）。

**Files:**
- Create: `miniprogram/insurer/files.js`
- Modify: `miniprogram/insurer/unit/index.{js,wxml,wxss}`、`miniprogram/insurer/unit/view.js`
- Test: `tests/insurer-files.test.cjs`；`tests/insurer-unit.test.cjs` 补两条

**Interfaces:**
- Consumes: `photos`、`documents`、`media/{asset_id}/access`、下载地址；`f.session.authHeaders`、`f.config.apiBaseUrl`。
- Produces: `files.download(f, unitId, assetId, {active}) -> Promise<tempFilePath>`。

规则：

- `files.download` 照 `services/files.js:11-41` 的做法：`POST /insurer/units/{unitId}/media/{assetId}/access` → 核对返回的地址补上域名后**恰好等于** `apiBaseUrl + '/insurer/media/' + assetId + '/download'`、凭据头格式正确，不对就抛 `MEDIA_ACCESS_INVALID` → `wx.downloadFile`，头里带登录头和 `X-Farm-Media-Grant` → 返回临时文件路径。页面已经离开（`active()` 为假）就不再继续。
- 照片：三列缩略图，按拍摄日期显示；缩略图用同一个下载函数，同时最多 4 张（做法照 `services/farm.js:67-98`）；点一张 `wx.previewImage`；“加载更多”用 `next_cursor`。没有 →“还没有照片”。
- 报告和检测资料：两个小标题“养殖报告”“检测资料”，每行标题和日期；点一行下载后打开：PDF 用 `wx.openDocument({fileType:'pdf', showMenu:false})`，图片用 `wx.previewImage`。两类都没有 →“还没有报告和检测资料”。不做“保存”按钮。

- [ ] **Step 1：写失败的测试**

```js
// tests/insurer-files.test.cjs
test('下载地址不是约定的那个就拒绝', async () => {
  // access 返回 url '/api/iot/farm/v1/organizations/x/media/a1/download' → 抛 MEDIA_ACCESS_INVALID，没有调用 wx.downloadFile
})
test('带登录头和凭据头下载', async () => {
  // 正常返回 → wx.downloadFile 的 url 是 apiBaseUrl + '/insurer/media/a1/download'，header 里两个头都在；resolve 临时路径
})
// tests/insurer-unit.test.cjs
test('打开报告不带保存菜单', async () => { /* 点报告 → wx.openDocument 的 showMenu === false */ })
test('没开照片时不请求照片', async () => { /* categories 不含 PHOTOS → 没有 /photos 请求，页面没有这一块 */ })
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-files.test.cjs tests/insurer-unit.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 详情里的现场照片与报告资料`。

### Task 13：预警列表和预警详情

**在哪做**：工作目录 `huahai-iot-mini-insurer-alerts`，分支 `claude/mini-insurer-alerts`（从 Task 9 分出）。

**Files:**
- Modify: `miniprogram/insurer/alerts/index.*`、`miniprogram/insurer/alerts/detail/index.*`
- Create: `miniprogram/insurer/alerts/view.js`
- Test: `tests/insurer-alerts.test.cjs`

**Interfaces:**
- Consumes: `GET /insurer/alerts?state=`、`GET /insurer/units/{id}/alerts?state=&cursor=`、`GET /insurer/units/{id}/alerts/{alert_id}`；`services/alerts.js` 的 `clock`、`duration`；`shared.define`、`tabs`。
- Produces: `view.rowView(alert) -> {alertId, unitId, title, where, valueText, stateText, tone, whenText}`、`view.detailView(alert)`。

规则：

- 列表页两种用法：不带参数是底部“预警”页（放 `tabs`，读跨公司接口，`more` 为真时底部一行“只显示最近 50 条，更早的请到对应的塘里看”）；带 `unit_id` 是某口塘的预警（不放 `tabs`，读单塘接口，“已结束”可以“加载更多”）。页头小字“只包含开放了‘预警’的塘”。
- 顶部切换“进行中 / 已结束”。行：标题（指标名称 + “预警”，严重的写“严重预警”）、“公司 › 基地 › 塘名”、当前数值和单位、状态、时间。状态文字只有四种，不带人名：进行中且没人处理 →“进行中”；进行中且已有人认领或处理 →“养殖方处理中”；已恢复 →“已恢复”；其他已结束 →“已结束”。
- 详情：标题、所在塘、状态、开始和恢复时间、持续时长、当前值和最高值；有 `series` 时画曲线（`hh-sparkline`，不画阈值线）。没有认领、处理、备注按钮，不显示处理过程和接收人。
- 空：“没有预警。”

- [ ] **Step 1：写失败的测试**

```js
test('rowView 的状态文字不带人名', () => {
  // {condition:'ACTIVE', handling:'NONE'} → '进行中'；{condition:'ACTIVE', handling:'CLAIMED'} → '养殖方处理中'
  // {condition:'RECOVERED'} → '已恢复'；where === '华海公司 › 示例基地 › 3 号塘'
})
test('底部预警页读跨公司接口并提示只显示 50 条', async () => {
  // 无参数 onShow → 请求 '/alerts?state=open'；返回 more:true → data.moreHint 有值
})
test('某口塘的已结束预警可以加载更多', async () => {
  // options {unit_id:'u1'}，切到已结束 → 请求 '/units/u1/alerts?state=ended'；再点加载更多 → 带上 cursor
})
test('详情没有曲线时不画', async () => { /* series:null → data.points.length === 0，页面没有操作按钮的处理函数 */ })
```

- [ ] **Step 2：跑测试确认失败** `node --test tests/insurer-alerts.test.cjs`。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `cd miniprogram && npm run check`。
- [ ] **Step 5：提交** `feat(miniapp/insurer): 预警列表与详情`。

---

### Task 14：合并、联调、验收与文档

**在哪做**：平台主工作目录（`claude/insurer-access`，测试库 55853）和小程序工作目录（`claude/mini-insurer`）。

- [ ] **Step 1：合并。** 平台：`p2-base → p2-monitor → p2-alerts → p2-insight → p2-records → p2-media → p2-home → p2-admin` 依次进 `claude/insurer-access`。小程序：`mini-insurer-home`、`mini-insurer-unit`（含 Task 12）、`mini-insurer-alerts` 进 `claude/mini-insurer`。
- [ ] **Step 2：写封闭性测试** `tests/farm/test_insurer_routes_closed_postgres.py`，一条用例把路由表里所有以 `/insurer/` 开头的路由自动列出来（以后新加的路由自动进来），对每一种“应该拿不到”的情况逐个请求：

```python
def test_every_insurer_route_is_closed_without_a_live_grant(ins):
    # 情况：没授权的塘 / 只开了 PROFILE（除档案外）/ 授权已到期 / 授权已收回 /
    #       保险公司被停用 / 养殖公司的人 / 养殖公司被停用
    # 每个带 {unit_id} 的路由 → 404；/insurer/home、/insurer/alerts → 200 且内容为空
    # 养殖公司的人：除 /insurer/units（空列表）外全部 404
    # 保险人员被停用 → 所有路由 401
    # 任何响应里都没有 403
```

- [ ] **Step 3：全量测试各跑一次。** 平台 `uv run python -m pytest tests -q`、`cd admin-web && npm test && npm run typecheck && npm run build`，和开工前的基线失败清单逐条对比。小程序 `node --test tests/*.test.cjs` 和 `cd miniprogram && npm run check`，同样对比基线。
- [ ] **Step 4：本机验收**（验收子代理 Opus high；后端用真实接口和 55853 的库）：
  1. 一口开了“全部可看”的塘：十七个接口逐个调一遍，每个返回的键集合与“数据结构”一节一致；全部响应文本里搜不到：任何手机号、`threshold`、`modbus`、`config_revision`、`claimed_by`、`supplier`、`lot_`、`group_id`。
  2. 同一家公司两口塘开不同的种类（一口“承保核验”、一口“风险预警”）：各自只有自己开的那几类能读，互不串。
  3. 报告同时涉及没授权的塘 → 看不到；照片换凭据后换人、过期都下载不了。
  4. 地块：档案、照片、天气有内容，其余返回 `available:false`。
  5. 小程序：用页面测试走“登录 → 保险首页 → 塘详情九块 → 预警 → 我的 → 退出”，页面上没有任何填写、处理入口；养殖公司的人登录不受影响（`tests/login-wechat.test.cjs` 通过）。
  6. 后台：解除微信绑定后这个人显示“还没登录过”；停用保险人员后他的旧会话 401。
- [ ] **Step 5：写文档。**
  - `docs/plans/INSURER_ACCESS_PHASE2_ACCEPTANCE_20261129.md`（验收记录）。
  - `docs/DEPLOYMENT.md` §16 补：074 在 073 之后、换代码之前执行，回退顺序相应加上；后台新增的解除绑定路由要在 `deploy/nginx-admin-route-map.conf.example:144-156` 加一条（Task 8 做）；农事新增的十四条路由已在 Task 1 加进示例，上线时 edge 和 relay 两层都要加；小程序上传在后端上线之后。
  - 设计稿 §16 补上本期已定的两项（小程序底部切换用分包内组件 + `redirectTo`；首页用 `farm.overview_iot` 批量取读数、不做缓存）。
  - 小程序 `docs/README.md` 加一段保险分包的说明（入口、分流规则、不复用主包页面）。
- [ ] **Step 6：提交** 平台 `docs(insurer): 第 2 期验收记录与部署说明`；小程序 `docs(miniapp/insurer): 保险分包说明`。

**上线前闸门（不属于本期本机范围，要用户授权）**：

- 074 先在生产备份演练库（55859）上执行、回退、再执行各一遍；它不碰历史投影契约，但仍核对执行前后 `farm._history_contract_ok()` 为真。
- 上线顺序：数据库 070–074 → 后端和后台 → 小程序上传。旧版小程序遇到保险人员会停在“我的公司”页，不会出错，所以后端可以先上。
- 小程序要在微信开发者工具或真机上走查一遍（页面测试看不到排版和真实下载），再上传、设体验版。上传、设体验版、提审、发布都要用户单独授权；上传前提交并打 `v<版本号>` 标签。
- 上线前核对线上后端的提交号并合并（第 1 期终审时线上是 a667005）。

## 并行安排

第 2、3、4 期一起做时，以 `INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129.md` 的总排期为准；下表是只做本期时的顺序。

| 波次 | 同时做 | 说明 |
|---|---|---|
| 1 | Task 1、Task 8、Task 9 | Task 8 用假仓库；Task 9 在小程序仓库，按“接口”一节用假数据 |
| 2 | Task 2、Task 3、Task 5、Task 6；Task 10、Task 11、Task 13 | 后端四个各改自己的模块和测试文件，各用一个测试库（55851、55852、55853、55854）；小程序三个各改自己的页面目录 |
| 3 | Task 4（接 55852）、Task 7（接 55853）；Task 12（接 Task 11） | |
| 4 | Task 14 | 合并和验收 |

后端各任务只改自己的 `insurer_*.py` 和自己的测试文件；唯一例外是 Task 2 删掉 `api.py` 里第 1 期的 `GET /insurer/units/{unit_id}`，其他任务不碰 `api.py`。小程序 Task 10、11、13 都不改 `insurer/shared.js`、`app.json` 和主包文件；需要新的共用函数就放在自己页面目录的 `view.js` 里。

## 本期不做（后面几期）

- 保险大屏、小程序扫码登录大屏、平台预览、按保险公司编号进入查看层（第 3 期）。
- 预警提醒、“接收预警提醒”开关、绑定微信服务号（第 4 期）。
- 保险公司的大屏幕账号、到期提醒标记（第 5 期）。
- 地块的读数、设备、预警、种植记录（设计稿的“第 2 步：地块补全”，另立项）。
- 养殖记录的单条详情页、照片的备注和拍摄位置、报告的网页版详情（只给原件）、数据导出。
- 资质证照的单独分类（等文档分类会话发布后接）。
- 从未上报过数据的探头的展示（要读设备登记表，等第 3 期大屏一起定）。
