# 设备中心：盒子“拆回 / 报废”设计（2026-11-24）

状态：用户已确认（2026-11-24，全部默认采纳）；已在 `claude/tile-labels` 实现，未部署。实现与本稿的差异见文末“实现备注”。基线 `claude/tile-labels` HEAD f91f54d（= 线上后端）。
依据：`old-box-tiles-findings.md`（旧盒读数块调查）+ 本次对生产库的只读查询（只 SELECT / `pg_get_functiondef`）。
标“代码推断”的结论没有在生产执行过，实施时在测试库验证。

## 1. 已定（用户）

1. 探头随盒子一起离开塘，历史保留；以后要复用的探头用“加探头”重新加。
2. 两个动作：**拆回**（离开塘，以后还能装到某口塘，如送修）、**报废**（永久不用）。两者都让盒子和探头离开塘，历史保留。
3. 权限与“换塘”相同，不需要第二人审批。

## 2. 结论一览

- 复用采集变更机制（`farm.collection_changes` + 时间线 + 部署期），新增一种变更 `RETIRE`，`payload.disposition = DETACHED（拆回）| SCRAPPED（报废）`。不新建“退役表”。
- “离开塘”= 盒子在拆回时刻之后**没有任何有效部署期**。现有归属函数已经把这种情况解析为“不归任何塘”，所以**不改任何已登记指纹的函数**。
- 迁移 `026` 只做：扩 `change_kind` 约束、新增一个 RETIRE 专用的历史脏区触发器、新增一个“报废→隔离网关”的受限函数。历史投影契约不变，`farm._history_contract_ok()` 部署前后都应为 `t`。
- 报废同时把网关认证改为 `QUARANTINED`（不是 `REVOKED`），防止再上报；界面不提供撤回。
- 拆回 / 报废都会关闭该盒子正在进行的“设备离线”预警。

## 3. 数据层

### 3.1 为什么不用改归属函数（关键依据，生产函数原文）

`farm.collection_pond_assignment(gateway, observed)`（已登记在 `history_projection_contract`）的逻辑：

- 有部署期覆盖 `observed` → 归该部署期的塘（`ACTUAL_DEPLOYMENT`）。
- 没有覆盖、但该盒子**最早部署期起点 `first_move` ≤ observed** → 返回 `NULL`（不归任何塘）。登记计划（`gateway_pond_targets`）分支、点位绑定分支都是这样。
- 只有从来没有部署期的盒子，登记计划才会一直有效（这正是旧盒挂着不走的原因）。

`resolve_collection_source` 拿到 `NULL` 后给出 `COLLECTION_PLAN_TIME_UNPROVEN`（未解析）；拆回前的读数 `effective_until` = 拆回时刻，`is_current` 在拆回之后为 false。
`collection_current_channels`、`collection_initial_binding`、`repo.current` 都依赖同一结论。
所以只要让“拆回时刻之后没有有效部署期、且 `first_move` ≤ 拆回时刻”成立，盒子和它的全部探头通道就离开塘；之前的读数仍归原塘。

### 3.2 RETIRE 在时间线里怎么生成部署期（`collection_timeline.periods` 改动，Python）

`periods()` 对 GATEWAY 同时选取 `DEPLOY` 和 `RETIRE` 两类事件，按实际时间排序：

| 情况 | RETIRE 的效果 |
|---|---|
| 盒子已有一段开放部署期（换过塘） | 前一段的 `valid_until` = RETIRE 时间（现有“下一事件封口”逻辑自然得到）；RETIRE 自己**不生成**部署期 |
| 盒子只有登记计划、从没换过塘（生产所有盒子都是这样） | RETIRE 生成一段“封口部署期”：塘 = 当时登记计划解析出的塘，`valid_from` = 计划生效起点（`collection_initial_binding('GATEWAY',id,t)` 的 `valid_from`），`valid_until` = RETIRE 时间，`basis_change_id` = 这条 RETIRE |
| 已拆回（没有开放部署期）再报废 | 不改部署期，只记一条 SCRAPPED |
| 拆回之后再“装到塘”（DEPLOY） | 从 DEPLOY 时间起新部署期，拆回期间留空 |

封口部署期的值写进 RETIRE 的 `payload.closed_plan`（塘、基地、起点、原计划依据），重算时间线时原样使用，不依赖之后的库状态。
效果（代码推断，已逐行对过 `resolve_collection_source` / `pre_pond_084`）：封口期内旧读数仍归原塘，只是 `assignment_basis` 从 `LEGACY_CONFIRMED / REGISTERED_PLAN` 变成 `ACTUAL_DEPLOYMENT`；拆回之后的读数不归任何塘。
`gateway_pond_targets`、`sensor_config_pond_targets` 有不可改触发器，**不动**，靠 `first_move` 让它们失效，这就是“给登记计划封口”。

探头：不单独写探头安装期。plan 型探头和已有安装期的探头都经由所在盒子的归属解析，盒子离开即一起离开。`physical_sensor_assets` 与历史通道全部保留。

### 3.3 服务与接口

- `POST {ORG}/collection/gateways/{gateway_id}/retirements`，`collection_api.py` 与 `deployment-moves` 并列。
- 请求体 `GatewayRetirement(Timed)`：`disposition: DETACHED|SCRAPPED`、`occurred_at`（实际时间，必含时区）、`reason`、`expected`（版本，防并发）。
- `collection_service.retire()` 走与 `deploy()` 相同的 `_command → _write`（幂等键 `collection:retire:{id}`、`lock_and_compare`、`control_generation+1` 并暂停控制、写 `collection_resources` 版本），同一事务内追加：
  1. 校验：盒子在 `occurred_at` 有当前塘（有部署期或登记计划），否则只允许“已拆回 → 报废”；已 SCRAPPED 的盒子不能再 RETIRE / DEPLOY（409 `COLLECTION_GATEWAY_SCRAPPED`）；`occurred_at` 不能早于计划起点、不能在未来。
  2. 关闭该盒子 `condition='ACTIVE'` 的 `DEVICE` 预警：`CLOSED`，`closed_reason='DEVICE_RETIRED'`，写 `alert_logs(kind='CLOSED')`。
  3. SCRAPPED 且网关为 `ACTIVE/PENDING`：调用 026 的 `farm.collection_scrap_gateway(gateway_id, change_id)` 改为 `QUARANTINED`；已是 `QUARANTINED` 则跳过（旧盒 365aab14 就是这样）。
- `deploy()` 加一条：最后一条有效 RETIRE 是 SCRAPPED 的盒子拒绝换塘。拆回的盒子沿用现有 DEPLOY（`gateway_scope` 无当前塘时已回落到盒子所属基地，现有代码即支持）。
- `correct / void` 维持只接受 `DEPLOY/REGISTER/TRANSFER`，即 RETIRE 不能更正、不能作废。拆回误操作的补救是重新“装到塘”。
- 复核（`review_requirement`）与 DEPLOY 完全一致：非复核员提交时标“待复核”，但**立即生效**，属于事后复核，不是第二人审批。

### 3.4 迁移 `sql/baseline/next/026_farm_gateway_retire.sql`（+ `rollback/026_..._down.sql`）

1. `farm.collection_changes_change_kind_check` 加 `'RETIRE'`：`DROP` 后 `ADD ... NOT VALID` 再 `VALIDATE`，设 `lock_timeout`。
2. 新函数 `farm._history_collection_retire_dirty()` + 新触发器 `history_collection_retire_dirty`（`AFTER INSERT ... WHEN (NEW.change_kind='RETIRE')`）。
   原因：已登记的 `_history_collection_dirty()` 第一行就跳过非 `REGISTER/DEPLOY/TRANSFER`，RETIRE 不会标记历史脏区；按“只新增不改登记对象”的约束另建。
   内容：对该盒子标记 `[最早变动边界, 末端)`，即封口期起点（只有计划的盒子）或拆回时刻，调用现有 `farm._history_dirty_range(...)`。
   属主沿用 `_history_collection_dirty` 的属主 `huahai_farm_iot_read_owner`，它已能调用 `_history_dirty_range`。
   补登“过去时间”的拆回时，历史索引会把拆回之后误归原塘的读数重算掉。
3. 新函数 `farm.collection_scrap_gateway(gateway uuid, change uuid)`，`SECURITY DEFINER`，只授予 `huahai_farm_runtime`。
   只在同一公司（`farm.company()`）存在该盒子的 `RETIRE/SCRAPPED` 变更时才执行。
   要求 `iot.sensors` 没有该盒的 ACTIVE 旧版探头（与 `admin_rpc.quarantine_gateway` 同条件），然后执行 `UPDATE iot.gateways SET auth_status='QUARANTINED'`。
   运行时角色无法拿它任意隔离网关。
   属主需要是已对 `iot.gateways` 有 UPDATE 的角色，**不新增表授权**；具体用哪个属主，实施前与权限会话确认（见第 9 节）。
4. 不改表结构，不回填数据，不改任何已登记函数或触发器。
5. 回退：删两个新函数和新触发器。约束只在库里没有 RETIRE 行时才恢复原值，否则拒绝并提示（有 RETIRE 记录后回退必须连业务一起评估）。

**历史契约**：
- 本方案**不修改** `history_projection_contract` 中的任何对象，包括 `collection_pond_assignment`、`resolve_collection_source`、`_history_collection_dirty`、`_history_period_key`、`trigger:farm.collection_changes.history_collection_dirty`。
- 新增触发器不影响已登记触发器的指纹（指纹只取该触发器自身定义）。
- `collection_changes` 的 CHECK 约束不在契约内。
- 因此**不需要** 024 式的重新批准。部署检查：迁移前后 `SELECT farm._history_contract_ok()` 都要返回 `t`。若实施时发现必须改登记函数，回到本文件重审。

## 4. 拆回 / 报废后的状态

| | 拆回 | 报废 |
|---|---|---|
| 网关认证 | 保持 `ACTIVE`（送修时还可能通电上报，数据入库但不归任何塘） | 改为 `QUARANTINED`，盒子无法再上报 |
| 设备中心 | 盒子行“未安装 · 已拆回（时间）”，灰色，仍在列表；按钮“装到塘”（即换塘对话框，标题改名） | 默认隐藏；“显示已报废”开关打开后灰显“已报废（时间）”，无操作按钮 |
| 探头行 | 显示“未安装”（盒子不在塘） | 随盒子一起隐藏 |
| 再次安装 | “装到塘”= 现有 DEPLOY，同一基地内选塘 | 界面不能撤回。平台可走现有“激活网关”变更申请恢复认证（待确认，见第 9 节） |

`device_board.devices` 新增字段 `retirement: {disposition, occurred_at} | null`，取自最后一条未被之后的 DEPLOY 覆盖的 RETIRE。
默认不返回 SCRAPPED 盒子及其探头，`include_scrapped=true` 时返回。
KPI 不计入报废。`can_move` 对 SCRAPPED 为 false。新增 `can_retire`，条件同 `can_move`。

## 5. 对其它端的影响（均由后端自然得到，代码推断）

- **小程序工作台 / 监测页**：读数来自 `collection_current_channels`，盒子离开后其读数块消失（测试1塘只剩新盒）。小程序不用改。
- **小程序设备页**（`claude/mini-user-system-p1` f922bbc）：按塘成员只看自己塘里的设备（`_pond_equipment`），盒子离开塘后自动不显示。全公司视角时报废默认不返回。**不需要改小程序**；若要在小程序显示“已拆回”字样，另行协调。
- **大屏**：当前读数同上消失。历史趋势走 `latest_only=false`，不受影响。
- **报表 / 历史曲线**：拆回前的数据仍归原塘。历史索引对变动区间重算一次（新触发器），结果仍归原塘。
- **预警**：
  - 离线预警只针对“当前在塘里有读数”的盒子，离开后不会再开。
  - 已在进行的设备离线预警在拆回 / 报废时关闭（生产旧盒现有 1 条 ACTIVE 的 DEVICE 预警，2026-11-19 开出，会被关闭）。
  - 水质预警按塘 + 指标，不按盒子；若某指标在塘里只有这台盒子在测，之后会按现有规则出现“数据中断”，这是正确提示，不额外处理。
- **控制**：RETIRE 与换塘一样会让控制代次 +1 并暂停控制。

## 6. 权限

- 后端：`repo.authorize(tx, "deploy", write=True)`，即权限名 **`collection.deploy`** + 写成员。再加 `repo.gateway_scope(..., write=True)` 在当前时刻和 `occurred_at` 两次校验基地写权限，与 `deploy()` 逐行一致。
- 前端按钮：与“换塘”相同，需要全公司设备视角（`collection.read`）且允许动作含 `DEPLOY`。
- `collection_service.ACTIONS` 按 `"collection."+动作名` 推导权限，RETIRE **不新增权限名**：在 `_equipment_row.allowed_actions` 里，有 `collection.deploy` 时同时给出 `RETIRE`。
- **与权限会话的重叠点**：本功能只依赖现有权限名 `collection.deploy` / `collection.read`，不动 `iam.*`、`farm.can_read_unit`、角色与权限表。若对方改名或重新划分 `collection.deploy`，此功能跟着走。026 新函数的属主 / 授权需与对方核对。

## 7. 设备中心 UI（admin-web `deviceBoard/`）

- 盒子行在“报修”“换塘”之后加“更多 ▾”菜单，含“拆回”“报废”，只对 `can_retire` 的盒子显示。已拆回盒子菜单只剩“报废”。
- 新对话框 `BoxRetireDialog.tsx`（两种模式共用）：实际时间（默认现在）、原因（必填）。
  - 拆回确认文案：“拆回后，这个盒子和它上面的 N 只探头会离开「{塘名}」，工作台和预警不再显示它们；之前的数据和报表都保留。以后可以用“装到塘”重新安装。”
  - 报废确认文案：“报废后，这个盒子和它上面的 N 只探头会永久离开「{塘名}」，盒子将被停用、不能再上报数据；之前的数据和报表都保留。**报废后不能在这里恢复**。如需复用探头，请在别的盒子上用“加探头”重新添加。” 报废按钮为危险色，要求勾选“我确认这个盒子不再使用”。
- `api.ts` 新增 `retire(client, org, gatewayId, body)`。列表加“显示已报废”开关。换塘对话框在盒子未安装时标题改为“装到塘”。

## 8. 旧盒 365aab14 的纳入

现状（生产只读查询）：
- `QUARANTINED`。
- 只有登记计划：`LEGACY_CONFIRMED`，2026-11-08 03:40，测试1塘。
- 0 条采集变更。
- 最后一条数据 2026-11-13 20:00:15（+08）。
- 1 条 ACTIVE 设备离线预警。

上线后在设备中心打开“显示已报废”。现阶段它仍以“已安装”显示，因为计划仍有效、只是认证被隔离。对它执行一次“报废”，实际时间建议填换新盒的时间 2026-11-21 14:13（+08）。效果：
- 生成封口部署期 [11-08 03:40, 11-21 14:13) 归测试1塘。
- 认证已隔离，跳过隔离这一步。
- 关闭那条离线预警。

之后记录与正常报废完全一致。用应用接口操作，不直接改库。

## 9. 需用户确认（设计里已按保守默认写入）

1. **报废的网关认证**：默认 `QUARANTINED`（平台以后可走现有“激活网关”变更申请恢复），而不是不可逆的 `REVOKED`（撤销要走双人审批，与“无需第二人”冲突）。界面上报废不可撤回。
2. **拆回的网关认证**：默认保持 `ACTIVE`（送修回来装上即可用）；它上报的数据入库但不归任何塘、不报警。
3. **拆回后再装回时探头怎么办**：默认盒子按它当前采集配置里的探头一起回来，不需要逐只“加探头”。“加探头”只用于把探头换到别的盒子上复用。若要求装回时探头也必须重新加，需要额外写探头安装期，工作量更大。
4. **拆回能否撤销**：默认不提供“撤销拆回”，误操作就“装到塘”重新装；拆回到重装之间的读数不归塘。
5. **报废时未完成的报修单**：默认不自动关闭，对话框提示“还有 N 张未完成报修单”。也可选择报废时自动把它们完成为“报废”。另外，“报修→完成选报废”是否联动触发真正的报废，默认**不联动**。
6. **报废盒子在设备中心**：默认隐藏，可用开关查看。也可选择一直灰显。
7. **旧盒 365aab14 的报废实际时间**：建议 2026-11-21 14:13（换新盒时间），备选 2026-11-13 20:00（最后一条数据）。两者对历史结果相同，因为之间没有数据。
8. **复核**：RETIRE 与换塘一样，非复核员提交时标“待复核”，但立即生效（事后复核，非审批）。若希望拆回 / 报废一律免复核，需要另改。
9. **026 新函数的属主**：用哪个已有 `iot.gateways` UPDATE 权限的属主（不新增表授权），需与权限会话确认。

## 10. 测试范围（只主流程 + 权限安全）

- `tests/farm/test_collection_timeline.py`：
  - 只有计划的盒子 RETIRE 生成封口期。
  - 有开放部署期的盒子被 RETIRE 封口。
  - RETIRE 后再 DEPLOY 产生新期，中间留空。
- `tests/farm/test_collection_postgres.py`（或 `test_collection_relocation_integration.py`），真库：
  - 拆回后 `collection_current_channels` 不含该盒子通道，拆回前读数仍归原塘。
  - 报废后网关为 `QUARANTINED`，DEVICE 预警被关闭。
  - 已报废盒子不能 DEPLOY / RETIRE。
  - `_history_contract_ok()` 仍为 t。
- 权限安全（同文件）：
  - 无 `collection.deploy`、只有按塘权限、跨公司盒子都返回 403 / 404。
  - `farm.collection_scrap_gateway` 在没有对应 SCRAPPED 变更时拒绝执行。
- admin-web `DeviceBoardWorkspace.test.tsx`：“更多 → 拆回 / 报废”按权限显示；报废需勾选确认；提交调用正确路径。
- 不做全量回归、压力测试或小程序测试。

## 11. 不在本次范围

- 不新增权限名，不改角色。
- 不改小程序。
- 不做“撤销报废”界面。
- 不改读数块标签（另一个任务）。

## 12. 实现备注（2026-11-24）

- 接口拆成两个：`POST …/collection/gateways/{id}/detachments`（拆回）与 `…/scraps`（报废），请求体相同（实际时间、原因、版本），路由权限都映射到 `collection.deploy`。
- 报废隔离按属主拆成两段：`iot.quarantine_scrapped_gateway`（属主 `huahai_admin_rpc_owner`，只做 ACTIVE→QUARANTINED）与
  `farm.collection_scrap_gateway`（属主 `huahai_farm_iot_read_owner`，核对本事务刚写入的本公司报废变更后才调用前者），两个属主都是 NOLOGIN、无成员，不新增表授权。
- 设备中心行另给 `station_id`（不在塘里的盒子取其所属基地），“装到塘”只列该基地的塘。
- 第 9 节待确认项已由用户全部按默认确认；旧盒 365aab14 上线后经应用报废，时间 2026-11-21 14:13。

