# 果园摄像头 4 处小改（平台和后台）开发计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal：** 按用户 12-21 的要求改 4 处：拍照钟点不再限每天 12 轮；轮次和相机状态显示更及时；大屏“摄像头”按钮挪到第 2 个；盒子页显示盒子现在连的 WiFi 名称。

**Architecture：** 一个迁移 150 改库约束和盒子页读数函数；后端改校验和两条显示规则（`camera_section.py`）；后台改表单、轮次标签、盒子页 WiFi 一行、大屏按钮顺序。盒子程序那边（hello 带 WiFi 名称）在 `ORCHARD_CAMERA_PTZ_BOX_PLAN_20261221.md`，本计划只读它的约定。

**Tech Stack：** PostgreSQL 迁移（`sql/baseline/next/`）、Python（`src/huahai_iot_farm`）、React + TypeScript（`admin-web`），pytest / vitest。

**Spec：** 用户 12-21 对话里的四条决定（无独立设计稿）：
1. “不需要这个限制”——“几点拍”0–23 点随便选，不限 12 个。
2. 盒子报了失败就马上显示“没拍到”，不再等 3 小时显示“等待中”；只要最近有新照片就算“在用”，不再等满 3 小时才撤“掉线”。
3. 大屏把“摄像头”按钮放到第二个，在知识库前面。
4. 盒子页“设置 › WiFi”显示盒子现在连的 WiFi 名称（只名称，不显示密码；平台不存密码）。

## Global Constraints

- 迁移号 **150**：`sql/baseline/next/150_camera_small_fixes.sql`，回退 `sql/baseline/next/rollback/150_camera_small_fixes_down.sql`；写法照 149（`BEGIN; … COMMIT;`、注释写清改了什么、谁能读）。
- 盒子 hello 约定（盒子计划已定）：`capabilities.wifi_ssid_hex` = WiFi 名称 UTF-8 字节的小写 hex，2–64 个字符（偶数）；没升级的盒子没有这个键。平台按 `^([0-9a-f]{2}){1,32}$` 校验，不合格当没有。
- WiFi 名称只从“这台盒子最新一条 hello”读，不另建表、不写日志；不显示、不保存密码。
- 公开仓库：测试数据用 `test-node-01`、`示例果园`、`192.168.50.x`，不写真实 WiFi 名称、地址、人名。
- 不改盒子程序，不改 `camera_routine.py` 的建轮次规则。

## Review Focus

1. **回退迁移时已有超过 12 个钟点的计划**：回退脚本先检查，有就报错停下并写明原因，不悄悄截断用户的计划（Task 1 `test_rollback_refuses_when_more_than_12_hours`）。
2. **WiFi 名称是中文或带怪字符**：后台按 UTF-8 解出来显示，解不开的字节显示成替换符，不报错、不空白（Task 4 `wifi name decodes chinese and tolerates bad bytes`）。
3. **一轮里部分照片到了、其余报了失败**：马上显示“部分 2/5”，不显示“等待中”（Task 2 `test_round_state_partial_with_failures_not_waiting`）。
4. **相机刚登记、只有一轮**：不显示“掉线”（原规则保留：不足 2 轮不算）（Task 2 `test_new_camera_single_round_not_offline`）。
5. **盒子没升级、hello 里没有 WiFi 名称**：盒子页 WiFi 一行照旧只有“改”，不显示“未知”之类的字（Task 4 `wifi row without name shows only edit`）。

---

### Task 1：迁移 150 和后端校验——去掉每天 12 轮上限，盒子页读 WiFi 名称

**Files:**
- Create: `sql/baseline/next/150_camera_small_fixes.sql`、`sql/baseline/next/rollback/150_camera_small_fixes_down.sql`
- Modify: `src/huahai_iot_farm/camera_registry.py:83-89`（`hours_fit`）
- Modify: 迁移清单/契约测试里登记迁移的地方（照 149 怎么登记的照做，`grep -rn "149_camera_ptz_adjust" tests scripts docs/DEPLOYMENT.md`）
- Test: 现有迁移测试文件里加用例（照 149 的测试放）；`tests/` 里 camera_registry 的测试

**Interfaces:**
- Produces:
  - 约束 `farm.camera_schedules_capture_hours_check` 改为 `cardinality(capture_hours) BETWEEN 1 AND 24` 且值仍在 0–23。
  - `farm.device_box_records(uuid)` 返回的 jsonb 多一个顶层键 `"wifi_ssid_hex"`：这台盒子最新一条 `iot.sensor_control_hello_events` 的 `capabilities->>'wifi_ssid_hex'`，符合 `^([0-9a-f]{2}){1,32}$` 时原样返回，否则 `null`。其余键不变。需要的列读权限照 149:238 的写法补给 `huahai_farm_iot_read_owner`（只补 `gateway_id, received_at, capabilities`）。查最新一条用 149 建的索引 `sensor_control_hello_events_gateway_received_idx`。
  - `hours_fit` 去掉 `len(self.capture_hours) > 12` 这条；`ai_hours ⊆ capture_hours` 保留。`capture_hours` 的 `max_length=24` 保留。
  - 回退：先 `SELECT … WHERE cardinality(capture_hours) > 12`，有行就 `RAISE EXCEPTION 'CAMERA_SCHEDULE_TOO_MANY_HOURS'`；没有再恢复 1–12 约束和 135 版函数。

- [ ] **Step 1：写失败的测试**：
  - `test_schedule_accepts_24_hours`：PUT 拍照计划 `capture_hours = 0..23` 成功，库里存 24 个。
  - `test_schedule_still_rejects_empty_and_out_of_range`：`[]`、`[24]` 仍被拒。
  - `test_device_box_records_wifi_ssid_hex`：插两条 hello（旧的带 `"aa"`，新的带 `"e69e9ce59bad"`），返回 `"e69e9ce59bad"`；最新一条是 `"xyz"` 或没有这个键时返回 `null`。
  - `test_rollback_refuses_when_more_than_12_hours`（Review Focus 1）：有一行 13 个钟点时回退报 `CAMERA_SCHEDULE_TOO_MANY_HOURS`，库没变。
  - 迁移来回：150 → 回退 → 150 都成功（照 149 的来回测试）。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --all-extras pytest <上面加用例的文件> -q`（要真 Postgres，照 149 测试的跑法；不许用 skip 顶替）。
- [ ] **Step 3：写迁移、回退和校验改动。**
- [ ] **Step 4：跑测试确认通过**，再跑 `uv run --frozen --all-extras pytest tests -q -k "camera or device_detail or migration"`。
- [ ] **Step 5：提交**：`git commit -m "feat(camera): 拍照钟点不再限每天 12 轮，盒子页可读 WiFi 名称（迁移 150）"`。

### Task 2：轮次和相机状态显示更及时（后端规则）

**Files:**
- Modify: `src/huahai_iot_farm/camera_section.py:24-40`（`round_state`、`camera_offline`）和调用处 :98、:198
- Test: camera_section 现有测试文件

**Interfaces:**
- Produces:
  - `round_state(expected, received, scheduled_at, now, unexplained)`：新增参数 `unexplained` = 缺的视角里**没有**失败原因的个数（`r["missing"]` 里 reason 为 `None` 的个数）。规则：`received >= expected` → `COMPLETE`；`unexplained == 0` → 不等，直接 `PARTIAL`（有收到）或 `NOT_RECEIVED`；否则照旧（3 小时内 `WAITING`）。
  - `camera_offline(rounds, camera_id, now)`：原规则之外加一条——这台相机在任何一轮（不管过没过 3 小时）有照片，且那一轮比参与判断的“最近 2 个已过 3 小时的轮次”都新，就不算掉线。
  - API 返回的字段和枚举不变（前端不用改类型）。

- [ ] **Step 1：写失败的测试**：
  - `test_round_state_all_failed_not_waiting`：5 个视角全报失败、整点后 1 分钟 → `NOT_RECEIVED`。
  - `test_round_state_partial_with_failures_not_waiting`（Review Focus 3）：到 2 张、3 个报失败 → `PARTIAL`。
  - `test_round_state_unreported_still_waits`：到 2 张、3 个没原因、整点后 1 小时 → `WAITING`。
  - `test_camera_back_online_with_fresh_photo`：7 点、9 点（都过 3 小时）没照片，12 点（刚过 10 分钟）有它的照片 → 不掉线。
  - `test_camera_still_offline_without_fresh_photo`：同上但 12 点也没它的照片 → 掉线。
  - `test_new_camera_single_round_not_offline`（Review Focus 4）。
- [ ] **Step 2：跑测试确认失败。**
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再跑 camera 相关全部测试（含保险公司大屏读照片的测试，`camera_reads.py` 共用这些规则）。
- [ ] **Step 5：提交**：`git commit -m "fix(camera): 盒子报了失败马上显示，有新照片就不算掉线"`。

### Task 3：后台——拍照计划不限 12 个、轮次标签、大屏按钮顺序

**Files:**
- Modify: `admin-web/src/fieldCameras/CameraForms.tsx:158`（去掉“每天拍 1–12 次”这条，空选时提示“至少选一个钟点”）
- Modify: `admin-web/src/fieldCameras/FieldCameras.tsx:11,30`（轮次标签）
- Modify: `admin-web/src/CommandScreen.tsx:175-182`（`command-module-dock` 按钮顺序）
- Test: `admin-web/src/fieldCameras/FieldCameras.test.tsx`、`CameraForms` 的测试、`CommandScreen` 的测试

**Interfaces:**
- Consumes: Task 2 的状态（`NOT_RECEIVED`/`PARTIAL` 可能在整点后马上出现，`missing[].reason` 有值）。
- Produces:
  - 轮次标签：`NOT_RECEIVED` 且 `missing` 每项都有 `reason` → “没拍到”；`NOT_RECEIVED` 有没原因的 → “没收到”（原样）；其余不变。
  - 大屏按钮顺序：基地感知能力 → 摄像头（仍只在 `cameraSource && cameraUnits.length > 0` 时出现）→ 农事知识库 → 病害预警 → 增氧／投喂建议（养殖） → 品质与安全检测。

- [ ] **Step 1：写失败的测试**：
  - `schedule form accepts more than 12 hours`：选 19 个钟点能保存，请求体 `capture_hours` 有 19 个；一个不选时提示“至少选一个钟点”。
  - `round label shows 没拍到 when every missing view has a reason`；有没原因的仍是“没收到”。
  - `screen dock puts cameras second`：有相机时按钮文字顺序为 `["基地感知能力","摄像头","农事知识库",…]`；没相机时没有“摄像头”，其余顺序不变。
- [ ] **Step 2：跑测试确认失败**：`cd admin-web && npx vitest run src/fieldCameras src/CommandScreen`（按实际测试文件名）。
- [ ] **Step 3：实现。**
- [ ] **Step 4：跑测试确认通过**，再 `npx tsc -b`。
- [ ] **Step 5：提交**：`git commit -m "feat(admin-web): 拍照钟点不限 12 个、没拍到标签、大屏摄像头按钮前移"`。

### Task 4：后台盒子页显示 WiFi 名称；文档

**Files:**
- Modify: `src/huahai_iot_farm/device_detail.py:42` 附近（把 `wifi_ssid_hex` 放进盒子详情的 `settings`，照 `hardware`/`app` 的放法）
- Modify: `admin-web/src/devices/devices.api.ts:102`（`settings` 类型加 `wifi_ssid_hex: string | null`）
- Modify: `admin-web/src/devices/box/BoxCards.tsx:69`（WiFi 一行显示解出来的名称）
- Modify: `docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md:224,457`（改成“平台不存 WiFi 密码；WiFi 名称取自盒子上报，2.4.0-ed2 起有”）、`docs/DEPLOYMENT.md`（新增第 32 章：迁移 150 的演练、执行、回退，网页和后端发布；照第 30 章写法）、`docs/README.md`、`plan.md`
- Test: `device_detail` 的 pytest、`BoxCards` 的 vitest

**Interfaces:**
- Consumes: Task 1 的 `device_box_records → wifi_ssid_hex`。
- Produces: `wifiName(hex: string | null): string`（放 `admin-web/src/boxWifi.ts`）：`TextDecoder("utf-8")`（非 fatal）解 hex；`null` 或空 → `""`。

- [ ] **Step 1：写失败的测试**：
  - pytest `test_box_detail_settings_has_wifi_ssid_hex`。
  - vitest `wifi name decodes chinese and tolerates bad bytes`（Review Focus 2）：`"e69e9ce59bad2d322e3447"` → `"果园-2.4G"`；`"ff41"` → `"\uFFFDA"`。
  - vitest `wifi row shows the name with edit`；`wifi row without name shows only edit`（Review Focus 5）。
- [ ] **Step 2：跑测试确认失败。**
- [ ] **Step 3：实现和文档。**
- [ ] **Step 4：跑测试确认通过**：相关 pytest、`npx vitest run src/devices`、`npx tsc -b`。
- [ ] **Step 5：提交**：`git commit -m "feat(devices): 盒子页显示 WiFi 名称；迁移 150 部署说明"`。

---

## 上线顺序

1. 四个任务逐个审查，整支审查；推送、开 PR、CI 通过后合并进 main（用户已授权到合并）。
2. 上线（**问用户**）：备份 → 演练迁移 150 → 执行 → 后端 → 网页。迁移只改一条约束、替换一个函数、补几列读权限。
3. WiFi 名称要等盒子装上 2.4.0-ed2 才有；之前这一行照旧只有“改”。
