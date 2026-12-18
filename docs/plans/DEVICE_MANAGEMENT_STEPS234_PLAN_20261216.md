# 基地与设备重做 第 2–4 步合并 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**状态：** 用户 2026-12-16 定“后面几步一起做，不需要每一步都单独上线”。2026-12-18 已合并（PR #29，main `8239321e`）并上线，过程见 `DEPLOYMENT.md` 第 26 章开头。

**Goal:** 每台盒子有自己的一页；一台设备一个状态、一句话、一个按钮；装盒子、加探头、取下、换盒、换新盒子、拆回报废、气象站都有一条走得通的路；旧设备页面全部下线。

**Architecture:** 后端先把设备事实改成成批读取，再由一个纯函数算状态，列表、盒子页、基地页共用。写操作新增“取下”这种登记和“按差额保存盒子设置”，跨两个数据库连接的动作分段做、可接着做。网页新增 `devices/` 和 `platformOps/`，最后删旧页面。

**Tech Stack:** FastAPI、psycopg、PostgreSQL 16；React 19、Vite、TypeScript、vitest；设计组件 `admin-web/src/design/`。

**Spec:** `docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md`（第 5–16 节）；样稿 `docs/plans/mockups/device-management-20261216.html`。

**调查记录**（只在本机 `.local/steps234-notes/`，写明了每处代码位置；任务里写作“A §2.2”）：A 设备读取、B 已装设备的写入、C 安装流程和平台三页、D 网页、E 基地级气象盒子。**本计划和调查记录不一致时以本计划为准。**

## Global Constraints

- 档位 **L2**：合并 main、执行迁移、改 nginx、发布，逐次要用户同意。四步只上线一次。
- 不要过度测试：只写任务里列出的测试，不补文案、样式和罕见分支的测试。
- 测试库：`.local/steps234-notes/testdb.sh up <名字> <端口> <工作区目录>`（内存盘；本机 Docker 磁盘已满，不要建卷、不要拉镜像）。
- 迁移从 134 起，编号见各任务；120–129 留给摄像头。每个迁移：`BEGIN/COMMIT`、`lock_timeout 5s`、可重复执行、有 `rollback/NNN_*_down.sql`，并执行 → 回退 → 再执行。
- **130、131 用 `pg_get_functiondef` 改过库里的函数体。改已有函数时取库里当前定义，标记恰好出现 1 次才替换，不得抄 baseline 原文。**
- 登记在 `farm._history_contract_ok()` 里的函数、触发器和 `iot.sensor_configuration_versions` 的授权不许动，连 GRANT 都不行（清单见 B §1.2）。
- 强制行级安全的表，给属主补列授权时必须同时补行策略。
- `data_status`、`data_status_label`、`board_status`、`link_state` 的算法和取值不变（小程序在用），只加字段。`/collection/equipment` 的分页不变。
- 权限由后端判断，网页只决定显不显示按钮。新接口同时检查功能权限、公司、基地或塘的范围；看不到的一律 404；保险公司查看账号访问设备接口一律 404。
- 网页上不出现“管理组”“测点”“生产单元”“启用”“同步配置”“总线”。“一路”写“第 1 路”。不加解释性的小字（“Let the layout do the explaining”）。不写“自动识别探头”。
- 停用探头写设置里探头级的 `enabled=false`，各通道原来的 `enabled` 不动；判断“已停用”时，探头级关了或通道全关都算。
- 结果不明的写操作用原编号、原内容重试（`useCommand`）。
- 仓库是公开的：不写秘密，不写真人姓名、手机号、公司真名。
- 提交信息用 `type(scope): 描述`，末行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. 公司有 51 台以上盒子或探头 → 一台不漏（Task 2）。
2. 正常出数的盒子有一条旧的取消或过期的接入记录 → 仍是“正常”，不是“安装中”（Task 3）。
3. 换盒、取下做到一半断网，再点一次 → 接着做完，不重复登记（Task 12）。
4. 旧盒子断电时换新盒子 → 能做完，旧盒子以后上线自己收到新设置（Task 13）。
5. 收藏里的旧地址只有 `station_id`、没有 `company_id` → 打开的是那个基地所属公司的新页面（Task 15、24）。

## 接口约定（前后端都以这里为准）

农事接口前缀 `/api/iot/farm/v1/organizations/{org}`，后台接口前缀同现有 `/gateways` 等。

**状态代码**

| state | state_label | next_action |
|---|---|---|
| `SCRAPPED` | 已报废 | null |
| `INSTALLING` | 安装中 | `RESUME_INSTALL` |
| `ACCESS_STOPPED` | 接入已停 | `TROUBLESHOOT` |
| `NOT_INSTALLED` | 没装 | `INSTALL` |
| `OFFLINE` | 离线 | `DIAGNOSE` |
| `DELAYED` | 数据晚了 | `DIAGNOSE` |
| `NO_PROBE` | 待加探头 | `ADD_PROBE` |
| `NEEDS_REVIEW` | 记录待核对 | `REVIEW` |
| `PROBE_NO_DATA` | 探头没数据 | `READ_NOW` |
| `NORMAL` | 正常 | null |

探头：`NORMAL` 正常、`NO_DATA` 没数据、`DISABLED` 已停用。`next_action` 只说该做什么，不表示有权限。

```ts
type Notice = { code: 'SETTINGS_PENDING'|'SETTINGS_REJECTED'|'SETTINGS_UNSAVED'|'ORDER_FOLLOW_UP'|'REPLACEMENT_OPEN'
  text: string; action: 'RESEND'|'REMOVE_PROBE'|'REPLACE_BOX'|'RETIRE_BOX'|'CONTINUE_REPLACEMENT'|null
  device_id?: string; order_id?: string; replacement_id?: string }
type Reading = { channel_id: string; metric_code: number; label: string; reference: boolean; value: number|null; unit: string|null; observed_at: string|null }

// GET /device-board：原有字段全部保留，每行另加
{ attached: boolean|null /* 探头：还接在某台盒子上；盒子行为 null */, state, state_label, state_text: string|null, next_action, next_device_id: string|null, attention: boolean, notices: Notice[],
  last_contact_at, station_name: string|null, serial_no: string|null /* 按塘成员为 null */, place: 'UNIT'|'STATION'|null,
  readings: Reading[] /* 列表里盒子行最多 2 条 */, interval_seconds: number|null /* 探头 */, use_kind: 'WATER'|'SOIL'|'WEATHER'|null /* 探头 */,
  onboarding: null | { session_id, step: string|null, mine: boolean, actor_name: string|null, expires_at, restartable: boolean } }

// GET /device-board/{gateway_id}
{ scope: 'COMPANY'|'PONDS',
  box: 列表行 + { gateway_code, gateway_version, desired_revision, expected, replacement_id: string|null },
  unit: { unit_id, station_id, organization_id, code, name, status, unit_type } | null,
  station: { station_id, code, name, status },
  notices: Notice[],
  probes: Array<列表行 + { asset_id /* 技术编号；device_id 是实物编号 */, bus_id, address, model: string, template_id, template_version, expected,
                          channels: Array<{channel_id, metric_code, label, enabled}>, readings: Reading[],
                          calibrations: Array<{channel_id, performed_at, due_at, outcome}> }>,
  orders: WorkOrder[], records: Array<{ at, kind, text, actor_name: string|null }> /* 倒序，最多 100 */,
  settings: { hardware: {code, display_name, network_mode}|null, app: {active_version, status, desired_version}|null },
  technical: null | { serial_no, gateway_code, auth_status, buses, desired_revision, reported_revision } }

// 维修单 GET /device-work-orders?status=&limit= 每条加 device_name、device_state、gateway_id（探头现在接在哪台盒子上，没有就是 null）

// 取下   POST /collection/sensor-assets/{asset}/removals      { client_command_id, reason, expected, reason_code: 'BROKEN'|'UNUSED' }
// 换盒   POST /collection/sensor-assets/{asset}/relocations   { client_command_id, reason, expected, target_gateway_id, target_bus_id?, target_modbus_address? }
// 再发   POST /collection/gateways/{gateway}/configuration-syncs { client_command_id }
//        三个都返回 { change_id: string|null, boxes: [{ gateway_id, saved: boolean, pending_reason: string|null }] }
// 换新   POST /device-replacements { client_command_id, old_gateway_id, new_gateway_id, old_disposition: 'DETACHED'|'SCRAPPED', order_id? }
//        GET /device-replacements/{id}；POST …/{id}/continue；POST …/{id}/cancel
//        都返回 { replacement_id, state: 'OPEN'|'DONE'|'CANCELLED', old_gateway_id, new_gateway_id, steps: [{ code, label, done }], blocked: {code, text}|null, pending_reason: string|null /* 做完了，但有盒子还没收到新设置；能直接显示的中文短句 */, old_disposition: 'DETACHED'|'SCRAPPED' }

// 后台
// PATCH /gateways/{gateway_id}/name[?unit_id=]   { display_name, version }
// GET  /gateway-install-bundles                  每条加 latest: boolean（同型号最新的一条）
// POST /gateway-onboardings/lookup?unit_id=      { uid, model, session_id? } → { state, ...见 Task 6 }
// POST /gateway-onboardings/{session}/restart?initial=true&unit_id=  { display_name, install_position? } → 新会话
// GET|POST /device-platform/sensor-models，PATCH /device-platform/sensor-models/{template_id}/{version}
// GET /device-platform/sensor-model-requests，PATCH …/{id}；公司提：POST /sensor-model-requests
// GET /device-platform/gateway-versions；GET /device-platform/gateways?q=&problem=&cursor=；POST /device-platform/gateways/{id}/actions
```

新错误码：`COLLECTION_OTHER_BASE`、`COLLECTION_FUTURE_TIME`、`COLLECTION_TARGET_UNIT_INACTIVE`、`COLLECTION_TARGET_OFFLINE`、`COLLECTION_BUS_SETTINGS_DIFFER`、`COLLECTION_PROBE_REMOVED`、`REPLACEMENT_OPEN`、`REPLACEMENT_NOT_POSSIBLE`、`TEMPLATE_PLATFORM_CONFLICT`。

## 开发时定的做法（设计稿没写或和代码对不上的）

1. “安装中”只给没有探头、也从没有过读数的盒子；过期看 `expires_at`，不看阶段名。
2. 盒子拒绝了设置（`sync_status=FAILED`）：提示“盒子没有接受最新设置”，按钮“再发一次”。
3. 读数显示沿用 `insurer_monitor.qualified_reading`；氮磷钾标“参考值”。“没数据”只看时间，质量差的显示“—”。
4. “维修单写了报废，还没取下”只看 2026-12-17 以后关的单，以前的不翻旧账。
5. 设备离线预警仍按“30 分钟没有读数”，这次不改口径。气象站离线不推送，只在页面标出来。
6. 取下不能撤销；同一只探头装回来算新探头，曲线另起。取下后关掉它引起的进行中水质预警。
7. 换盒时目标盒子每一路的通信参数都对不上 → 不让换，说明原因。
8. 重新开始装只能在原来那口塘；取消后要等后台收尾。
9. 不做“重新发凭据”（2026-12-17 改：对真实盒子必失败，对测试来源的盒子会当场断线），换成“延长一年”，见 Task 28、29。密码已经对不上的盒子仍要到现场处理，另立一项。
10. 探头型号的草稿和说明书要归一家公司：默认上次选的公司，处理登记时用提出登记的那家。
11. 自动登记气象来源只认型号名单里“用在哪”是气象的探头；以前装的探头不动；人手动去掉的不再加回。
12. 改名另开专用接口；机身编号那条路不动。
13. 只有后台范围、不是公司成员的账号，以后用不了加盒子、加探头（和第 1 步基地页一致）。
14. 设计稿第 9 节漏写的六样：移动记录的更正/撤销/复核和待核对读数 → 盒子页“核对”；控制暂停和重新确认 → 盒子页技术详情；接入申请审批取消、激活、撤销 → 接入排查“更多”；退回上一版程序 → 升级弹窗。

## 任务顺序

| 批次 | 可以同时做 |
|---|---|
| 1 | Task 1、2、5、6、7、14 |
| 2 | Task 3（用 2、7）、8（用 7）、9、10（用 1）、15（用 14） |
| 3 | Task 4（用 3）、11（用 10）、16（用 14、15） |
| 4 | Task 12（用 4、11）、17–23（用 16，数据先按“接口约定”造假数据） |
| 5 | Task 13（用 5、12）、24（用 17–23） |
| 6 | Task 25（用 13、24） |
| 7 | Task 28（用 9，随时可做）→ 29（用 4、22、28） |
| 8 | Task 26 → 27 |

---

### Task 1: 同基地限制、将来时间、设备员能试读和改地址

**Files:** Modify `src/huahai_iot_farm/collection_service.py`（`options:407`、`deploy:835`、`transfer:1223`、`correct:1265`、`void:1435`、`:976` 文字）、`collection_models.py`（`Timed`）、`src/huahai_iot_admin/permission_routes.py:73-75`；Test `tests/farm/test_collection_postgres.py` 的 `collection_scene` 夹具和 B §6 列出的文件、`tests/farm/test_collection_same_base_postgres.py`（新）、`tests/admin/test_permission_routes*.py`

**Interfaces:**
- Produces: `collection_service._require_same_base(tx, gateway_id, target_station_id)`；夹具多一口 a 基地的塘 `ua2`。

- [ ] **Step 1: 写失败的测试**（新文件，全部用 `collection_scene`）：`test_move_to_other_base_rejected`（409 `COLLECTION_OTHER_BASE`）、`test_reinstall_detached_box_only_in_same_base`、`test_transfer_probe_to_box_of_other_base_rejected`、`test_correction_cannot_point_to_other_base`、`test_options_list_only_same_base`、`test_future_time_rejected`（晚于现在 5 分钟 → 422 `COLLECTION_FUTURE_TIME`）、`test_void_back_into_stopped_unit_rejected`（409 `COLLECTION_TARGET_UNIT_INACTIVE`）；路由表：`POST …/diagnostic-reads`、`POST …/address-changes` 和它们的 `/reconcile` 归 `sensor:create`，读取不变。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现。** 盒子所在基地：现在在塘里看那口塘的基地；不在塘里看最后一口塘的基地和 `iot.gateways.station_id`，两个都放行。撤销回到别的基地允许。“请先在网关页停用”改“请联系平台”。
- [ ] **Step 4: 改旧测试。** 现有用例里跨基地换塘的，换到 `ua2`；专门考“跨基地历史怎么读”的，在夹具里绕开 `_require_same_base` 一个函数。跑 B §6 列出的全部文件 → PASS。
- [ ] **Step 5: 提交** `fix(collection): 盒子只能在同一个基地里换地方`

### Task 2: 设备事实一次取齐（迁移 134）

**Files:** Create `sql/baseline/next/134_device_read_facts.sql` 和回退、`src/huahai_iot_farm/device_facts.py`；Modify `device_board.py`（`devices`、`_sensor_name`、`_desired_assets`）、`place_boxes.py:23`、`runtime.py:354`；Test `tests/farm/test_device_facts_134_postgres.py`（新）、现有 `test_device_board_*`、`test_place_boxes_postgres.py`

**Interfaces:**
- Produces: SQL `farm.device_probe_readings(uuid[])`、`farm.device_box_facts(uuid[])`（列见 A §3.4、§2.3，列名照抄）。
- Produces: `device_facts.load(tx, gateway_ids: list[UUID] | None = None) -> Facts`；`Facts.boxes: dict[UUID, Box]`、`Facts.probes: dict[UUID, Probe]`（只含本人看得到的）；`Facts.cancelled(gateway_id) -> bool`。

- [ ] **Step 1: 写失败的测试。** 数据库函数：别家公司返回空、没有公司上下文返回空、运行角色能执行、PUBLIC 不能执行、同一通道换过探头后两只的读数不串、取消过的会话能给出取消前的阶段。列表：`test_board_lists_all_51_boxes`；`test_board_query_count_does_not_grow`（2 台和 12 台盒子的 `tx.execute` 次数相同）。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现。** 按 A §1.3 的表把逐台查询改成成批；`_retirement` 算法仍用 `timeline.active_revisions`。`x.*` 逐列写出；`gateway_onboarding_events` 补列授权和行策略。`/collection/*` 仍用原来的 `_equipment_row`，不改。**旧字段一个值都不变**：现有 15 条 `test_device_board_postgres.py` 不改断言就要过。
- [ ] **Step 4: 跑 A §1.3 “会碰坏的测试”列出的文件 → PASS**（`test_device_board_probe_status.py` 的假对象可以重写）。
- [ ] **Step 5: 提交** `perf(device-board): 设备资料一次取齐，超过 50 台不再漏`

### Task 3: 一台设备一个状态

**Files:** Create `src/huahai_iot_farm/device_state.py`；Modify `device_board.py`、`bases.py:92-162`、`permissions.py:282`；Test `tests/farm/test_device_state.py`（新，不连库）、`test_device_board_postgres.py`、`test_bases_postgres.py`

**Interfaces:**
- Consumes: `device_facts.load`；`farm.sensor_platform_models()`（Task 7，用来给探头填 `use_kind`，不在名单里的为 null）；`SETTINGS_UNSAVED` 先用现有 `_pending_changes`，Task 11 换成差额函数。
- Produces: `box_state(box, probes, now) -> {state, state_label, state_text, next_action, next_device_id, attention}`、`probe_state(probe, now)`、`notices(box, probes, now) -> list[Notice]`；列表新字段照“接口约定”。

- [ ] **Step 1: 写表格式单测**，十种状态各一行，加：有探头正在出数 + 旧的过期会话 → `NORMAL`；盒子有联系、探头全没读数 → `PROBE_NO_DATA`，不是 `OFFLINE`；30 分钟读一次的探头 80 分钟没读数 → `NORMAL`（门槛 = max(30 分钟, 3 × 间隔)）；停用的探头不算没数据；设置 10 分钟没确认 → `SETTINGS_PENDING`，盒子离线时不提示；`FAILED` → `SETTINGS_REJECTED`。
- [ ] **Step 2: 实现。** “联系” = 最后读数、`last_seen_at`、`last_hello_at` 取最新；门槛 30 分钟和 6 小时。`state_text` 用设计稿 7.1 的句子，时间写成“3 小时没有联系”。`attention` = 状态属于“要处理”或有提示。取消且从没联系过的盒子不返回。
- [ ] **Step 3: 数据库测试。** 列表、基地列表、基地页三处的状态和要处理数一致；保险公司查看账号 404；按塘成员看不到 `serial_no`、装机人姓名、没装的盒子。基地页文字改取 `state_label`，相应改断言。
- [ ] **Step 4: 提交** `feat(device-board): 盒子和探头统一状态`

### Task 4: 盒子页接口和维修单（迁移 135）

**Files:** Create `sql/baseline/next/135_device_box_records.sql` 和回退、`src/huahai_iot_farm/device_detail.py`；Modify `api.py:1695` 附近、`device_board.py`（维修单部分）、`permissions.py`、`runtime.py`、`deploy/farm/nginx-farm-route-map.conf.example`、`tests/farm/test_alert_nginx_routes.py`；Test `tests/farm/test_device_detail_postgres.py`（新）

**Interfaces:**
- Produces: `farm.device_box_records(uuid) RETURNS jsonb`（内容见 A §4，不给 `content/notes/key_hash/request_hash`）；`device_detail.detail(tx, gateway_id)`；`order_follow_ups(orders, boxes, probes, since) -> list[Notice]`。

- [ ] **Step 1: 写失败的测试：** 公司账号拿到约定的全部字段，探头同时有 `device_id` 和 `asset_id`；按塘成员只能打开自己塘里的盒子，`technical` 为 null，换塘记录另一头看不见时写“别处”；别家公司、保险账号 404；记录按发生时间倒序；维修单从待处理直接完成；报废单关了、探头还装着 → `ORDER_FOLLOW_UP`，取下或以后又关了一张“修好了” → 没有；2026-12-17 以前关的不提示。
- [ ] **Step 2: 实现。** 历史里看不到的塘只显示时间，不整页 404。处理过的单按 `closed_at` 倒序，`limit` 默认 200。
- [ ] **Step 3: 提交** `feat(device-board): 盒子页一次取齐`

### Task 5: 改盒子名称、停用基地只看还装着的盒子（迁移 136、137）

**Files:** Create `136_rename_gateway.sql`、`137_station_stop_installed_boxes.sql` 和回退；Modify `src/huahai_iot_admin/phase2.py`、`postgres_repository.py`、`metadata_repository.py`、`pond_request_context.py`、`deploy/nginx-admin-route-map.conf.example`、`admin-web/src/places/places.api.ts:138`；Test `tests/admin/test_gateway_rename_postgres.py`、`tests/admin/test_station_stop_postgres.py`（新）

**Interfaces:**
- Produces: `admin_rpc.rename_gateway(target uuid, selected_unit uuid, expected bigint, name text, command_value jsonb)`，内部共用 `iot.set_gateway_display_name(uuid, text)`（Task 13 也用）；`PATCH /gateways/{gateway_id}/name`。
- Produces: `farm.station_installed_gateways(uuid) RETURNS integer`。

- [ ] **Step 1: 写失败的测试。** 改名：1–120 字、首尾空格去掉、版本不对 409、没装的盒子不带 `unit_id` 能改、装着的盒子不带 `unit_id` 被拒、没有 `gateway:update` 403、别的塘的盒子 404。停用基地：拆回的盒子不挡；刚登记没上线、已指定塘的盒子挡住；取消且从没联系过的不挡；停用的塘里还装着盒子照样挡。
- [ ] **Step 2: 实现**（A §6、B §7）。旧版 `iot.sensors` 登记只看还装在本基地的盒子上的，错误文字改“请联系平台”。
- [ ] **Step 3: 跑 `tests/admin/test_phase2_metadata_crud.py`、`test_station_create_owner_postgres.py`、`tests/farm/test_pond_gateway_serial_postgres.py` → 没有新失败。**
- [ ] **Step 4: 提交**（两个提交，一个迁移一个）

### Task 6: 接着装、插上来先认盒子、最新安装包（迁移 138）

**Files:** Create `138_gateway_install_restart.sql` 和回退；Modify `src/huahai_iot_admin/gateway_onboarding.py`、对应仓库文件、`deploy/nginx-admin-route-map.conf.example`；Test `tests/farm/test_gateway_restart_138_postgres.py`（新）、`tests/admin/test_gateway_onboarding_retry.py`

**Interfaces:**
- Produces: `POST /gateway-onboardings/{session}/restart?initial=true`、`POST /gateway-onboardings/lookup`、安装包 `latest`；会话列表给别人的会话只返回 `actor_name、display_name、phase、expires_at、restartable`。
- lookup 返回的 `state`：`NEW`、`IN_PROGRESS_MINE{session_id}`、`IN_PROGRESS_OTHER{actor_name, expires_at}`、`RESTARTABLE{session_id, name, unit_id, unit_name}`、`INSTALLED{gateway_id, name, place}`、`DETACHED_SAME_BASE{gateway_id, name}`、`DETACHED_OTHER_BASE{name, station_name}`、`SCRAPPED`、`REGISTERED`（什么都不多给）。

- [ ] **Step 1: 写失败的数据库测试：** 甲装到一半过期 → 乙（同范围、有“加盒子”、没有 `gateway:update`）重开并走到 READY，凭据换新、旧的作废；没过期的乙接不了；取消后收尾没完成时重开被拒；READY 过的谁都不能重开；别的塘范围的人不能重开；lookup 每种结果一条，别家公司和没权限的都是 `REGISTERED` 且不带任何别的字段；拆回判断和 Python `collection_service.retirement()` 逐条一致；`latest` 每个型号恰好一条。
- [ ] **Step 2: 实现**：C §1.2 表里第 4–9 条按“要改成”改；第 1–3 条不动，旧页面照旧。lookup 限频并记审计。
- [ ] **Step 3: 跑 C §7“加盒子”“凭据”两行列出的测试 → PASS。**
- [ ] **Step 4: 提交** `feat(onboarding): 装到一半的盒子别人能接着装`

### Task 7: 探头型号全平台共用（迁移 139）

**Files:** Create `139_sensor_model_platform.sql` 和回退、`src/huahai_iot_admin/sensor_platform_api.py`；Modify `sensor_catalog_api.py`、`sensor_document_api.py`、`permission_routes.py`、`api.py`、`deploy/nginx-admin-route-map.conf.example`；Test `tests/admin/test_sensor_platform_139_postgres.py`（新）

**Interfaces:**
- Produces: 表 `iot.sensor_template_platform`、`iot.sensor_model_requests`（列见 C §4.3）；`admin_rpc.sensor_template_adopt(org uuid, devices jsonb)`；型号列表两条路都多给 `display_name, use_kind, factory_address, address_profile, platform: boolean`。`address_profile` 只能是现有四种改地址型号或空。
- Produces: `farm.sensor_platform_models() RETURNS TABLE(template_id text, version integer, display_name text, use_kind text, address_profile text)`，农事运行角色可执行（Task 3、4、8、23 用；列类型以现有模板表为准）。

- [ ] **Step 1: 写失败的测试：** 没有任何型号的新公司，设备员用平台型号走两条后台路（普通保存、首次配置任务）都能加上探头；公司名下多出的那一行和平台逐字段相同；两人同时第一次用只多一行；编号版本相同、内容不同 → 409 `TEMPLATE_PLATFORM_CONFLICT`，列表里列公司自己的那份；同厂家同型号两边都有 → 只列平台的；设备员和公司负责人不能发布，平台人员能；公司只看到自己提的登记；平台名单不给公司看来源公司和在用数。
- [ ] **Step 2: 实现** C §4.2 标“要”的五处和 §4.3。`sensor:update` 留在“加探头”里不拿掉。迁移不塞数据。
- [ ] **Step 3: 跑 C §7“型号”“加探头”两行的后端测试 → PASS。**
- [ ] **Step 4: 提交** `feat(sensor-models): 探头型号全平台共用一份`

### Task 8: 气象探头自动登记成基地气象来源（迁移 140）

**Files:** Create `140_weather_auto_points.sql` 和回退、`src/huahai_iot_farm/weather_points.py`；Modify `alert_weather.py`（抽出内部写入函数）、`alert_engine.py:611`；Test `tests/farm/test_weather_auto_points_140_postgres.py`（新）

**Interfaces:**
- Consumes: `iot.sensor_template_platform.use_kind`。
- Produces: 表 `farm.alert_weather_auto_points`（`state` PENDING/ADDED/FULL/DISMISSED/ENDING/ENDED）；`weather_points.apply(tx, station_id)`（评价任务每轮调用）；`weather_points.probe_gone(tx, gateway_id, physical_asset_id)`（Task 12 调用，只写 ENDING）。

- [ ] **Step 1: 写失败的测试：** 新加的气象型号探头来了第一条读数 → 测点进来源，`provider`、位置证明、人工选的测点不变；土壤和水质探头、公司自己的不在名单里的型号不加；以前装的不动；已有 30 个 → FULL 且不动来源；人手动去掉后不再加回；取下或换走 → 从来源去掉，换走的新测点另外加上；没有变化时来源版本不变；一个基地出错不影响别的基地。
- [ ] **Step 2: 实现**：触发器挂 `iot.sensor_configuration_versions` AFTER INSERT（先例 131），只记比上一版多出来的探头；不改这张表的授权。
- [ ] **Step 3: 跑 C §5.2 列的测试 → PASS。提交** `feat(weather): 加了气象探头自动算作基地气象`

### Task 9: 平台运维三页的接口（迁移 141）

**Files:** Create `141_device_platform_ops.sql` 和回退、`src/huahai_iot_admin/device_platform_api.py`；Modify `permission_routes.py:27`、`api.py`、`deploy/nginx-admin-route-map.conf.example`；Test `tests/admin/test_device_platform_141_postgres.py`（新）

**Interfaces:**
- Produces: `GET /device-platform/gateway-versions` → `[{hardware, display_name, latest_version, up_to_date, behind:[{gateway_id, organization_id, name, version}], unknown:[…]}]`；`GET /device-platform/gateways` → `{items:[{gateway_id, organization_id, organization_name, station_name, unit_id, name, serial_no, auth_status, stages:{written, online, data}, stopped_at, onboarding, requests:[…], legacy_sensors:[…], actions:[…]}], next_cursor}`；`POST /device-platform/gateways/{id}/actions {action, request_id?, reason?, version}`，`action` ∈ `RESTART_INSTALL|REISSUE|QUARANTINE|RELEASE|REVOKE|APPROVE|CANCEL_REQUEST|RETIRE_LEGACY`。

- [ ] **Step 1: 写失败的测试：** 不是平台人员 403，保险账号 404；按名称、机身编号、盒子代码、整串硬件编号能跨公司查到，拆回的也能查到；三段各断一次，`stopped_at` 指对；默认列表 = 没装完的 + 离线的（离线口径同 Task 3 的门槛）；离线且上线过的盒子 `actions` 里没有 `REISSUE`；隔离、撤销、停用旧登记各成功一次并有审计；版本不对 409。
- [ ] **Step 2: 实现** C §6；写操作内部调用现有函数，不另写凭据逻辑。需要 `farm.request_unit_id` 的现有函数要有平台版入口。
- [ ] **Step 3: 提交** `feat(platform): 程序版本和接入排查接口`

### Task 10: 取下探头的登记（迁移 142）

**Files:** Create `142_collection_probe_removal.sql` 和回退；Modify `collection_models.py`、`collection_timeline.py:28`、`collection_service.py`、`collection_repository.py:130`、`alert_cases.py:67`；Test `tests/farm/test_probe_removal_142_postgres.py`（新）

**Interfaces:**
- Produces: `change_kind='REMOVE'`；`collection_service.remove(tx, asset_id, body: SensorRemoval)`（只登记，不动盒子设置）；`farm.collection_probe_plan_span(uuid)`。

- [ ] **Step 1: 写失败的测试：** 四种探头（有登记的、只有计划的、标定过的、盒子换过塘的）取下前后，**以前的读数归属逐条相同**，之后的读数不归属；取下后盒子页没有它、历史曲线还在；更正或撤销它以前的登记 → 409 `COLLECTION_PROBE_REMOVED`；`UNPROVEN` 的要先核对；没有“探头换盒”权限 403；同一编号重放返回原结果；取下某塘某指标的最后一只 → 进行中的水质预警关闭，原因“探头已取下”；合同里登记的函数和触发器指纹在迁移前后相同；库里有 REMOVE 行时回退脚本拒绝。
- [ ] **Step 2: 实现** B §3.3、§3.4（照 026 的做法）。时间用服务器当前时间。盒子拆回、报废时的水质预警同样关闭。
- [ ] **Step 3: 旧代码验证。** 用 `7d96438a` 的代码对着有 REMOVE 行的库跑 `devices`、`changes`、`options`、`equipment` 四个读取，不报错；过程和结果写进任务报告。
- [ ] **Step 4: 提交** `feat(collection): 取下探头`

### Task 11: 盒子设置按差额保存（迁移 143）

**Files:** Create `143_box_configuration_gap.sql` 和回退、`src/huahai_iot_admin/box_change_repository.py`；Modify `device_board.py:207`（`_pending_changes`）、`collection_api.py`、`collection_configuration.py`、`permission_items.py`、`function_permissions.py`、`permissions.py:321`、`admin-web/src/roles/roles.api.ts`、nginx 示例；Test `tests/farm/test_box_configuration_gap_143_postgres.py`（新）、`tests/farm/test_role_system_013_postgres.py`

**Interfaces:**
- Produces: `farm.collection_box_configuration_gap(uuid) RETURNS jsonb {remove, add, expected_revision, bus_ids}`；`admin_rpc.box_change_save(...)`（B §5.2）；`box_changes.sync(actor, org, gateway_id, change_ids: list[UUID], base: BaseSettings | None) -> {saved, revision, pending_reason}`；后台码 `sensor:move`；`POST …/configuration-syncs`。
- Produces: 后台 `POST /gateways/{gateway_id}/address-changes/{change_id}/apply?unit_id=`，请求体 `{ physical_asset_id, confirmed: boolean }` → `{ revision }`，权限 `sensor:create`：这次改地址已经核实成功、还没存进设置时，只把这一只探头的 `address` 换成新的、`binding_revision + 1`，别的一律不动；重复调用返回同一版。设计稿第 11 节给了设备员改地址，没有它设备员写完探头存不进设置。

- [ ] **Step 1: 写失败的测试：** 差额 = 设置里有但没装的去掉 + 指定换盒的加上；提交内容多一只或少一只都被拒；有人在设置里删过的探头不会被加回来；没有旧设置时能存“没有探头”的设置，ED1 一路、ED2 两路，盒子程序的 `strict_snapshot_validate` 收；一次加 5 只只多一版；一台盒子同时挪走两只能存；盒子不在塘里时差额为空；只有“探头换盒”的设备员能存，不能借它改间隔、停用、换型号；被单独关过或开过“探头换盒”的人，`sensor:move` 跟着一样；“加探头”带上 `gateway:read`；改地址没核实成功、设置里旧地址已经变了、或想顺带改别的，`apply` 都被拒；这只现在设置里的地址必须等于记录的原地址、新地址没有被别的探头用、之后没有别的写成的改址动过这两个地址；记录的 `config_revision` 等于盒子现在的 `desired_revision` 时直接存，不等时（写完以后别人又存过一版）必须 `confirmed: true`，而且改址之后在新地址试读成功过，否则拒，免得把别的探头的改址记录套到这只上。改址记录的读取要多返回 `config_revision`（表里已有这一列），网页靠它等于 `desired_revision` 认“上次没做完的”。
- [ ] **Step 2: 实现** B §5.2、§8.2。保存核心从库里当前的 `sensor_initial_save_core` 生成。旧字段 `pending_changes`、旧接口 `configuration-plan/imports` 保留。
- [ ] **Step 3: 跑 `test_collection_configuration.py`、`test_gateway_multi_bus_131_postgres.py`、`test_sensor_initialization_postgres.py`、`tests/admin/test_sensor_config_*.py` → PASS。提交** `feat(collection): 换过探头的设置能一次发到盒子`

### Task 12: 取下、换盒一步做完

**Files:** Create `src/huahai_iot_farm/device_operations.py`；Modify `collection_api.py`、`collection_service.py`（`authorize_receipt`）、`permissions.py:321`、nginx 示例；Test `tests/farm/test_device_operations_postgres.py`（新）

**Interfaces:**
- Consumes: Task 10 `remove`、Task 11 `box_changes.sync`、Task 8 `weather_points.probe_gone`。
- Produces: 约定里的 `removals`、`relocations` 两个接口；`device_operations.relocate(...)`（Task 13 也用）。

- [ ] **Step 1: 写失败的测试：** 换盒后两台盒子各多一版设置，先目标后源；旧盒子离线也成功；登记后、存目标前、存源前各断一次，再点一次接着做完，登记只有一条；目标离线、不在同基地、容量不够、每一路通信参数都不同 → 在登记之前拒绝，不留下登记；默认保持原地址，自动挑地址没占用且通信参数相同的一路；地址都被占 → 409 并说明；取下后盒子设置里没有它；两个人同时点只成功一个。
- [ ] **Step 2: 实现** B §5.3。每段是独立事务，重新读版本；存设置失败不回滚登记，返回 `pending_reason`。
- [ ] **Step 3: 提交** `feat(collection): 换盒和取下一步做完`

### Task 13: 换一台新盒子（迁移 144）

**Files:** Create `144_device_replacements.sql` 和回退、`src/huahai_iot_farm/device_replacements.py`；Modify `api.py`、`permissions.py`、`device_detail.py`（`REPLACEMENT_OPEN` 提示）、nginx 示例；Test `tests/farm/test_device_replacements_postgres.py`（新）

**Interfaces:**
- Consumes: Task 5 `iot.set_gateway_display_name`、Task 12 `relocate`、`remove`。
- Produces: 表 `farm.device_replacements`；约定里的四个接口。步骤代码：`CLEAR_OLD_PROBES, PLACE, BASE_SETTINGS, MOVE_PROBES, SAVE_NEW, SAVE_OLD, RENAME, RETIRE_OLD`。

- [ ] **Step 1: 写失败的测试：** ED1 换 ED1、ED1 换 ED2（探头都在第 1 路）做完后：探头和间隔照搬、新盒子叫原名、旧盒子加“（旧）”且不超过 120 字、旧盒子已拆回或报废、换之前的读数归属不变；旧盒子离线能做完；每两步之间断一次都能接着做；用拆回的旧盒子顶替时它名下原来的探头先取下；ED2 换 ED1 地址重复或参数不同 → 开始前拒绝并列出是哪几只；新盒子没上线过 → 拒绝；探头开始搬之前能取消，之后不能；同一台盒子同时只有一张进行中的；三样权限缺一样 403。
- [ ] **Step 2: 实现** B §5.4，步骤做没做完都由实际状态算，不存“做到第几步”。
- [ ] **Step 3: 提交** `feat(device): 换一台新盒子`

### Task 14: 网页：搬出公用件

**Files:** Create `admin-web/src/{AssetDialog.tsx,collectionConfig.ts,collectionTime.ts,useCommand.ts,MoreMenu.tsx}`；Modify D §2.3 表里列的旧文件和引用处；Test 对应旧测试搬过来，`collectionConfig.test.ts`（新）

**Interfaces:**
- Produces: D §2.3 列的全部名字；`buildProbeDevice(input): PhysicalSensor`、`editProbeDevice(config, assetId, change: {interval_seconds?, enabled?, bus_id?, address?}): Configuration`；`isUncertain` 合并进 `useCommand.ts`，只留一套。

- [ ] **Step 1: 写 `collectionConfig` 测试**：改地址、改一路、改型号时 `binding_revision + 1`，通道编号沿用；只改间隔时 `binding_revision` 不变，原来没采的指标仍不采；停用再恢复后通道选择不变。
- [ ] **Step 2: 搬，不改行为；`places.api.ts` 保留转出口。`tsc -b` 和受影响的 vitest → PASS。**
- [ ] **Step 3: 提交** `refactor(admin-web): 搬出设备页公用的函数和组件`

### Task 15: 网页：外壳第一遍和旧地址表

**Files:** Create `admin-web/src/legacyRoutes.ts`；Modify `App.tsx`、`AdminSidebar.tsx`、`companyContext.ts`、`companySelection.ts`、`stationScope.tsx`；Test `legacyRoutes.test.ts`（新）、`AdminSidebar.test`、`App.routeChunks.test`

**Interfaces:**
- Produces: 页面 `device`、`probe-models`、`app-versions`、`access-check`（先挂占位组件，占位文件由 Task 16、22 换掉）；`legacyTarget(pathname, search, {platform}): {search: string} | {stationId: string, search: string} | null`。

- [ ] **Step 1: 写 `legacyTarget` 测试**，D §1.4 表里每一行一条；带 `gateway_id` → 盒子页；只有 `station_id` 没有 `company_id` → 返回 `stationId` 让外壳查公司。
- [ ] **Step 2: 实现。** 平台三页进 `platformPages`；`device` 进公司页；换公司时清 `device_id` 并回到设备列表；`add-box` 只认 `POST /gateway-onboardings`，`add-probe` 认 `POST /sensors` 或 `POST /sensor-initializations`。**旧菜单和旧跳转这一步不动**，`legacyTarget` 先不接上。
- [ ] **Step 3: 提交** `feat(admin-web): 盒子页和平台运维的入口`

### Task 16: 网页：类型、盒子上下文、公用壳

**Files:** Create `admin-web/src/devices/{devices.api.ts,stateTone.ts,DevicesWorkspace.tsx,BoxPondProvider.tsx,devices.css,install.css}`、`devices/install/InstallShell.tsx`、`test/devicesMock.ts`；Test `devices/devices.api.test.ts`、`devices/BoxPondProvider.test.tsx`

**Interfaces:**
- Produces: “接口约定”的全部类型和请求函数（`devicesApi.*`）；`openDevice(id, replace?)`、`useOpenDeviceId()`；`stateTone(state)`；`actionLabel`（`RESUME_INSTALL` 接着装、`INSTALL` 装到塘或地块、`DIAGNOSE` 查原因、`ADD_PROBE` 加探头、`REVIEW` 核对、`READ_NOW` 当场读一次、`TROUBLESHOOT` 去接入排查）；`canDo(access, org, action): boolean`（设计稿第 11 节）。
- Produces: 弹窗统一入参 `{ client, org, detail: BoxDetail, probe?: ProbeDetail, onClose(): void, onDone(message: string): void }`；`InstallShell {title, place, steps, current, children}`；`BoxPondProvider {detail, children}`（D §3.3，不画界面，盒子没装时给 null）。
- Produces: `devicesMock.ts`：十种状态各一台盒子、一台两路盒子、一份完整盒子详情，供后面的任务测试用。

- [ ] **Step 1: 测试** `BoxPondProvider` 下 `usePondApi` 带对 `unit_id`、换盒子后迟到的回应被丢掉；`openDevice` 前进后退。
- [ ] **Step 2: 实现并提交** `feat(admin-web): 设备页的类型和公用壳`

### Task 17: 网页：设备列表、维修单、运营总览

**Files:** Create `devices/DeviceList.tsx`、`devices/WorkOrders.tsx`；Modify `overview/OverviewPage.tsx`；Test 各一个

- [ ] **Step 1: 测试：** 三段（要处理、正常、没装）；搜盒子名、机身编号、探头名、塘名；已报废只在搜索时出现；没有权限的按钮不显示；按塘成员没有“没装”一段；维修单四种结果选完后打开对应的下一步，没有后续权限的只关单；总览的设备数 = 各基地 `boxes` 求和。
- [ ] **Step 2: 按设计稿 8.4 和样稿实现**，没有筛选卡片；手机宽度一行能看全。提交 `feat(admin-web): 设备列表和维修单`

### Task 18: 网页：盒子页

**Files:** Create `devices/BoxPage.tsx`、`devices/box/*`（D §9.1）；Modify `ProbeDiagnosis.tsx`；Test `devices/BoxPage.test.tsx`、`devices/box/CheckInstall.test.tsx`

- [ ] **Step 1: 测试：** 抬头一句话和按钮跟状态走；提示条各种按钮；探头展开后的读数、间隔、地址、校准；改间隔、停用、恢复走 `editProbeDevice`；没装的盒子没有当场读、改地址、校准、升级；已报废的只能看；没有这台设备的页面；“核对”抽屉能登记、更正、撤销、复核，并列出待核对读数；按塘成员没有技术详情。
- [ ] **Step 2: 按设计稿 8.5 实现。** 查原因三步按型号说 WiFi 或天线、SIM 卡；没读到列四条，能拿到通信参数时加第五条。技术详情里放控制暂停和重新确认、更正机身编号（平台人员）、通信参数。提交 `feat(admin-web): 盒子页`

### Task 19: 网页：盒子页的弹窗

**Files:** Create `devices/dialogs/{MoveBox,RetireBox,BoxWifi,RemoveProbe,MoveProbe,ReplaceBox,Upgrade,BusParams,ChangeAddress,Calibrate,Rename,Report}.tsx`；Modify `SensorAddressMaintenance.tsx`（可选 `preset`）、`BoxMoveDialog`、`BoxRetireDialog`、`BoxWifiDialog` 的文字和时间；Test `devices/dialogs/*.test.tsx`

- [ ] **Step 1: 测试：** 换地方只列同基地，带“有探头留在原处”；拆回报废写明几只探头会停止读数，报废再确认一次；取下二选一原因，不问时间；换盒默认原地址、地址被占时给空地址；结果 `pending_reason` 时说“已经换好，盒子上线后会收到新设置”；换新盒子列同基地没装的和“接一台全新的”，显示步骤和“接着做”；升级显示 `ROLLED_BACK`、`RECOVERY_REQUIRED` 原样，另有“退回上一版”；改地址按型号的 `address_profile` 锁定，没有的写“这种探头不能在这里改地址”；结果不确定时必须先核对。
- [ ] **Step 2: 实现并提交** `feat(admin-web): 盒子页的换地方、换盒、换新和拆回`

### Task 20: 网页：加盒子

**Files:** Create `devices/install/{AddBox,PickPlace}.tsx`；Modify `GatewayOnboardingWorkspace.tsx`（`useGatewayOnboarding` 拆成 `detect()` 和 `start()`）、`gatewayOnboardingRecovery.ts`；Test `devices/install/AddBox.test.tsx`，D §4.4 后三层全部保留

**Interfaces:** Consumes: Task 6 的 lookup、restart、`latest`。Produces: 完成后打开 `add-probe` 并带 `device_id`；从换新盒子进来时带 `replace=<旧盒子>`，完成后建换新单。

- [ ] **Step 1: 测试：** 从塘那一行进来直接到第 2 步；从设备页进来按基地选地方，只有一个基地时展开，多个时点开再读；lookup 每种结果对应设计稿 8.6 的表；没有安装包、不认识的盒子两种说法分开；点安装时依次登记、检测、写入、等上线；USB 中途断开后名称还在、密码清空、从原来那一步继续；等太久给“重新连接”；已取消或过期给“重新开始”，收尾中写“正在收尾”；手机上写要在电脑的 Chrome 或 Edge 里做；别人在装写“{姓名}正在装”。
- [ ] **Step 2: 实现设计稿 8.6。** 建了会话后不能换地方。拆回的盒子装回走换地方接口（要“盒子换塘与处理报修单”权限），没有这个权限的人看到“这台盒子要由能换地方的人装回”。旧页面仍能用旧的 hook 形状，直到 Task 26。提交 `feat(admin-web): 加盒子三步`

### Task 21: 网页：加探头、加气象站

**Files:** Create `devices/install/{AddProbe,AddWeather,WiringDiagram}.tsx`、`devices/install/probeInstall.ts`；Test `devices/install/AddProbe.test.tsx`、`probeInstall.test.ts`

**Interfaces:** Produces: `probeInstaller(access, detail): { options(), submit(draft, key), progress() }`，两条后台路各一个实现。

- [ ] **Step 1: 测试：** 按水质、土壤、气象分，先列适合当前位置的；找不到时平台人员看到“新增探头型号”，别人看到“请平台加上这个型号”并能提交；只有一路不问第几路；出厂地址预填；地址被占说清被谁占，给另一路或改成空地址（型号支持且条件满足才给）；测点名重了加“ 2”；点“接好了”先存再看数；等上一只的设置时写“等盒子收到上一只的设置”；没读到列四条，“先这样，以后再查”能离开；两类账号看到的页面一样；结果不明时原样重发；加气象站先问接在哪台盒子，选“新装一台盒子”时先选塘或地块（Task 25 再放开）。
- [ ] **Step 2: 实现设计稿 8.7、8.3。** 先把 `SensorInitialOnboarding.test` 里“原样重发、迟到回应、换盒子”的规则抄进新测试。提交 `feat(admin-web): 加探头和加气象站`

### Task 22: 网页：平台运维三页

**Files:** Create `admin-web/src/platformOps/{ProbeModels,AppVersions,AccessCheck}.tsx`、`ops.api.ts`、`ops.css`；Modify `SensorTemplateWorkspace.tsx`（外壳换新，`TemplateEditor` 留用）；Test 各一个

- [ ] **Step 1: 测试：** 登记在最上面，处理后公司能选到；“加到平台名单”补显示名、用在哪、出厂地址、改地址型号；新增型号沿用上传 → 识别 → 核对 → 发布，试读时先选一台盒子；程序版本只看，没升级的点进盒子页并带对公司；接入排查三段标出断在哪，按钮跟 `actions` 走，离线的写“要到现场插电脑处理”，隔离、撤销要再确认一次。
- [ ] **Step 2: 实现设计稿 8.8 并提交** `feat(admin-web): 平台运维三页`

### Task 23: 网页：基地页接上新设备页，补重试按钮

**Files:** Modify `places/{BasePage,BaseList,BaseSettings,places.api}.tsx`、`pondBoard/useFarmCompany.ts` 和 D §7.2 列的页面；后端 `src/huahai_iot_farm/bases.py`（气象站一段）；Test `places/BasePage.test.tsx`、`tests/farm/test_bases_postgres.py`

**Interfaces:** Produces: `GET /bases/{id}` 加 `weather_stations: [{device_id, name, gateway_id, gateway_name, unit_id, unit_name, state, state_label, attention, readings}] | null`（探头 `use_kind='WEATHER'` 的）。

- [ ] **Step 1: 测试：** 每台盒子点开是自己的盒子页；有状态按钮的直接打开那件事；更多里有“加气象站”，没有塘和地块时也有；气象站一段列出探头和在哪台盒子；来源满 30 个时写明；资料没读到时七个页面都有“重试”。
- [ ] **Step 2: 实现并提交** `feat(places): 基地页直达盒子页，加气象站`

### Task 24: 网页：菜单、旧地址跳转

**Files:** Modify Task 15 那 5 个文件、`src/huahai_iot_farm/permission_items.py:167-168`、`roles/roles.api.ts` 的说明文字、D §1.5 列的链接；Test `AdminSidebar.test`、`App.refresh.test`、`App.topbar.test`、`App.companyAccess.test`

- [ ] **Step 1: 测试：** 菜单“基地与设备”只有基地、设备，“平台运维”只给平台人员；公司负责人、场长、设备员、养殖员、平台人员五种账号的菜单；旧地址逐条跳到新页；只有“加盒子”权限的账号登录后落到加盒子。
- [ ] **Step 2: 实现并提交** `feat(admin-web): 新菜单，旧地址跳到新页面`

### Task 25: 气象站单独一台盒子装在基地上（迁移 145）

单独一个任务，出问题可以整个拿掉，不影响前面的。

**Files:** Create `145_station_level_box.sql` 和回退；Modify `src/huahai_iot_farm/{repository,device_facts,device_board,device_detail,bases,collection_service,collection_models,collection_api}.py`、`src/huahai_iot_admin/{gateway_onboarding,pond_request_context}.py`、`devices/install/{AddBox,AddWeather}.tsx`、`devices/dialogs/MoveBox.tsx`、`places/BasePage.tsx`、`places/BaseSettings.tsx`；Test `tests/farm/test_station_level_box_145_postgres.py`（新）

**Interfaces:** Produces: `unit_type='STATION'`（每个基地最多一个，默认对农事角色隐藏）；`farm.ensure_station_unit(uuid)`；`Tx.with_base_units(callback)`；`POST /gateway-onboardings` 的 `place: 'UNIT'|'STATION'`；换地方目标 `target_unit_id` 和 `target_station_id` 二选一。对外一律 `unit_id: null, unit_name: '基地气象站', place: 'STATION'`。

- [ ] **Step 1: 写失败的测试**，造一个带气象盒子的基地，按 E §8“要加的”六条：所有列塘和地块的接口、人员范围、负责人、库存和投喂选项、预警、AI 会员、面积核定、保险公司三种视图和授权选项里都没有它；设备列表、盒子页、基地页、维修单里有；分组组长、单塘成员、保险账号看不到；没有塘的基地也能读到基地气象；同时建只有一个；没权限的人建不出来；换到塘、换回基地、跨基地被拒、拆回、报废、停用基地被拦；库里有这种单元时回退脚本拒绝。
- [ ] **Step 2: 实现** E §3、§5、§6、§10。先验证三件事：外键检查不受策略影响、`huahai_farm_api` 同样受管、开关打开时能读不能建。
- [ ] **Step 3: 提交** `feat(device): 气象站盒子直接装在基地上`

### Task 26: 删旧页面

**Files:** 删 D §2.1 标“删”的文件和 §8.1 的测试；Modify `FarmWorkspace.tsx`（去掉设备换塘）、`spacing-tokens.test.ts`、预览和脚本（D §8.4）、`useGatewayOnboarding`（去掉旧形状）

- [ ] **Step 1: 删之前核对** 第 14 条做法里的六样、D §2.2 的规则在新页面里都有，缺的补上。
- [ ] **Step 2: 删。** `npm run build:api`、`tsc -b`、全量 vitest：失败只能是 main 上原有的 8 个（`CommandScreen.aeration` 3、`ScreenDisabledEntries` 5）。后端 `tests/admin`、`tests/farm` 全量和 main 比对，没有新失败。
- [ ] **Step 3: 提交** `refactor(admin-web): 去掉旧的设备页面`

### Task 27: 文档、上线步骤、整套验收

**Files:** Modify `docs/DEPLOYMENT.md`（第 26 章，第 25 章已给摄像头；第 24 章改“已上线”）、`docs/README.md`、设计稿状态和第 13 节所列旧文档；Create `docs/plans/DEVICE_MANAGEMENT_STEPS234_ACCEPTANCE_20261216.md`

- [ ] **Step 1: 第 26 章写清**：上线前的生产只读检查（跨过基地的盒子；拆回但探头还开着的；设置里有但没装的；换盒后一直没同步的；单独调过“探头换盒”的人；近期关的报废单）；134–146 的顺序和每个的前后核对；到期服务 `huahai-mqtt-expiry`、换密码服务 `huahai-mqtt-provision` 要一起换成新版；nginx 两层的新增行；后端、网页；上线后平台人员在“探头型号”补名单，**没补之前新公司加不了探头**；逐项回退和哪些不能退（有 REMOVE 行、有基地级盒子）；退代码期间不要更正或撤销登记。
- [ ] **Step 2: 本机按设计稿第 16 节 13 条走一遍**，五种账号各登录一次，手机宽度看一遍，记录写进验收文件。真盒子的部分列成清单：ED1、ED2 各装一台、各加一只探头、中间拔一次 USB；各发一次没有探头的设置；换一次新盒子；当场读、改地址；ED2 第 2 路。**没有真盒子的结果就写“没验”。**
- [ ] **Step 3: 提交** `docs(device): 第 2–4 步上线步骤和验收记录`

### Task 28: 接入凭据一年有效、自动续（迁移 146）

依据：设计稿 8.9；查证和实测见工作目录 `cred-expiry-report.md`，已在线上用过的一次性脚本见 `cred-extend/extend.sql`（核对条件、锁的顺序、三处同改都照它）。

**Files:** Create `sql/baseline/next/146_mqtt_credential_renewal.sql` + down、`tests/admin/test_mqtt_credential_renewal_146_postgres.py`；Modify `sql/baseline/next/141_device_platform_ops.sql`（未上线，直接改：去掉 REISSUE、加 EXTEND）+ down、`src/huahai_iot/mqtt_identity.py`、`src/huahai_iot/mqtt_provision_worker.py`（密码文件核对）、`src/huahai_iot_admin/device_platform_api.py`、启动核对；`tests/admin/test_device_platform_141_postgres.py`

**Interfaces:**
- Produces: 数据库函数 `iot.mqtt_extend_identity`（到期服务和平台接口共用；参数自定）；`POST` 平台动作 `EXTEND`（权限 `gateway.update`，平台人员），接入排查每台多给 `credential_expires_at`、`credential_state`（`OK` / `EXPIRING` 剩不到 30 天 / `EXPIRED` 自然到期 / `REVOKED` / `NONE` 还没有凭据），`actions` 里在 `EXPIRING`、`EXPIRED` 时给 `EXTEND`；去掉 `REISSUE` 和 `reissue_blocked`。农事侧读到期时间的函数 `farm.gateway_credential_expiry()`（每台盒子：到期时间、状态），给 Task 29 的盒子页用。

- [ ] **Step 1: 写失败的测试：** 新审批的三条路（首次安装、单人直接批、双人批）都给一年；自动续的条件逐条（剩 31 天不动、剩 29 天且 24 小时内联系过就续一年、离线不续、隔离/停用/撤销/有未完成申请/测试来源不续）；三处时间同时变、有审计和续期记录；不走这个函数直接改这三列仍被触发器拒绝；到期后 EXTEND 恢复并重新启用 MQTT 账号，撤销过的拒绝；审批人账号停用后盒子照收数据，但未处理的申请仍不能由停用的账号生效；续期后密码文件核对不再报不一致；两个人同时点、到期服务同时在跑不出错；REISSUE 被拒。
- [ ] **Step 2: 实现。** 到期服务每轮先续、再处理到期；已恢复但 MQTT 账号还停着的，由到期服务补启用，顺序是先提交数据库再启用。
- [ ] **Step 3: 146 执行、重复、回退、再执行；`farm._history_contract_ok()` 登记的对象不动。到期服务接真 MQTT 服务器走一遍续期和恢复。**
- [ ] **Step 4: 提交** `feat(mqtt): 接入凭据一年有效，在线盒子自动续`

### Task 29: 网页：凭据到期提醒和延长

**Files:** Modify `admin-web/src/platformOps/AccessCheck.tsx`、`admin-web/src/devices/devices.api.ts`、盒子页提醒和技术详情、`src/huahai_iot_farm/device_board.py`（盒子页给到期时间和提醒）及测试

- [ ] **Step 1: 写失败的测试：** 剩不到 30 天时盒子页顶上提醒“接入凭据 X 月 X 日到期”，已到期写“接入凭据已到期，平台不收数据”；只看塘的人看不到；技术详情写到期日；接入排查有“延长一年”，点后显示新到期日；没有“重新发接入凭据”。
- [ ] **Step 2: 实现；删掉 REISSUE 的按钮、文字和类型。**
- [ ] **Step 3: 相关测试和 `npx tsc -b` → PASS；提交** `feat(admin-web): 接入凭据到期提醒和延长`
