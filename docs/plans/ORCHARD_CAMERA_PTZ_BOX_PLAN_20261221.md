# 后台调果园球机——盒子程序（ED2 2.4.0-ed2）开发计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal：** 让 ED2 盒子接收平台已上线的“调球机”指令（`CAMERA_PTZ`），指挥球机转到预置位、挪一步、存预置位、结束，拍预览图上传，回报结果，并在 hello 里声明 `camera_ptz_v1`，使后台“调整”按钮可用。同一版本顺带两件小事（用户 12-21 定）：盒子每 10 分钟取一次拍照计划（原 6 小时）；hello 带上盒子现在连的 WiFi 名称（只名称，不带密码），给后台盒子页显示。

**Architecture：** 主程序（`application.py`）只做验签、防重放、入队和发回报；真正的执行放进新文件 `camera_ptz.py`，由相机模块（`camera_worker.py`）在每圈 300 毫秒的小步里推进，和整点拍照互斥。球机控制复用 1B 的大华 digest 客户端（加读位置、绝对转、存预置位），预览上传复用 1B 的签名上传（换路径）。

**Tech Stack：** MicroPython（ED2-V1，ESP32-S3），主机测试用 CPython + pytest（假果园、假 MQTT、假球机）。

**Spec：** `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md`（§5.2、§5.3、§5.7 第 2–4 步）。平台部分计划 `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_PLAN_20261220.md`，**2026-12-21 已上线**（PR #42，main `bf67c842`，迁移 149，下发开关 `HUAI_CAMERA_PTZ_ENABLED` 关着）。

## 现状（2026-12-21 核对）

- 现场盒子跑 `2.3.0-ed2`（hello 的 `app_version`），也是平台登记过的最大版本。本期版本号 **`2.4.0-ed2`**。
- 盒子已会：转预置位、抓图、签名上传照片（1B）；12-20 用 Thonny 脚本实测过读位置（`getStatus`）、绝对转（`PositionABS`，**只验证了水平，单位是度**）、存预置位（`SetPreset`）。
- 盒子还不会：认 `CAMERA_PTZ` 指令、按“方向+步子”挪、拍预览传 `camera-previews`、回报调球机结果、hello 声明能力。
- 平台约定逐字段见下面“全局约束”；不要改平台代码。

## 我替你定的（可推翻）

1. **序号记录按“试读”记**：盒子的指令序号记录 `/ed1/state/control-sequence` 两个程序槽共用；旧程序 2.3.0-ed2 只认四种 kind，读到 `CAMERA_PTZ` 会开机报 `CONTROL_SEQUENCE_STATE_INVALID`，退回旧槽就起不来。所以调球机指令通过验签后，写序号记录时 kind 用 `"DIAGNOSTIC_READ"`（下限规则同为 seq+1，旧程序能读）。`command_floor` 和 `_validate_sequence_record` 都不改。
2. **预览图放内存，不落 TF 卡**：预览 50–110KB，上限 512KB（超了回 `SNAPSHOT_FAILED`）；不走 `CardStore`，避免被当成轮次照片进 `q/`，卡坏了也能调。
3. **先回报、后传预览**：拍到预览、读到位置就发回报（保证在 `expires_at + 10 秒` 前到平台），再传预览（平台收预览到 `expires_at + 2 分钟`；后台面板收到 OK 后还会再等 30 秒预览）。
4. **能力声明**：相机模块已建立（盒子上有 `/camera_settings.json`）就在 hello 写 `"camera_ptz_v1": true`；清单里没有球机、球机走继电器供电，都由执行时回失败码说明。
5. **忙的规则**：正在整点拍照（`phase != IDLE`）收到指令 → 回 `BUSY_ROUND`；调球机任务进行中到了整点 → 这条任务做完再开始拍照；任务进行中暂停照片上传线，任务完再继续。
6. **转动后等待**：去预置位和挪一步之后都等 `preset_wait_s`（相机设置里已有，2–30 秒），再读位置、抓图。
7. **回报的位置**：水平、俯仰保留 1 位小数，变倍保留 2 位小数。
8. **失败码对照**：连不上/超时 → `CAMERA_UNREACHABLE`；认证失败或已锁 → `CAMERA_AUTH_FAILED`；球机回 400 或位置读不懂 → `PTZ_REJECTED`；转好了没拍成预览 → `SNAPSHOT_FAILED`（带位置）；清单里没有这个编号的球机 → `UNKNOWN_CAMERA`；继电器供电 → `RELAY_POWERED`；正在拍照 → `BUSY_ROUND`。网口打不开也算 `CAMERA_UNREACHABLE`。盒子内部出错（时钟/纪元不对、意外异常）→ `CAMERA_INTERNAL_ERROR`（实现时补上，后台按认不出的码显示）。
9. **排队时已过期**：轮到执行时已过 `expires_at`，不动球机、不回报（平台自己记过期）。

## Global Constraints

- 下发 schema `HH-CAMERA-PTZ-DESIRED-v1`，kind `CAMERA_PTZ`，主题 `huahai/control/v1/devices/{node}/desired`；信封 7 键 `node, epoch, nonce, seq, kind, payload_sha256, signature`，HMAC-SHA256 签 `"HHCTRL1\n{node}\n{epoch}\n{nonce}\n{seq}\n{kind}\n{payload_sha256}"`，钥匙 = `config.CONTROL_KEY_HEX`。
- payload 恰好 7 键：`action, camera_no, direction, expires_at_ms, preset_no, request_id, step`；`action ∈ GOTO/STEP/SAVE/END`；`direction ∈ LEFT/RIGHT/UP/DOWN/ZOOM_IN/ZOOM_OUT`、`step ∈ SMALL/LARGE`，只在 STEP 时非空，其余必须为 `null`；`camera_no` 1–4（= 相机清单 `slot_no`）；`preset_no` 1–300；`request_id` 小写规范 UUID；`now < expires_at_ms <= now + 120000`。
- 信封 `nonce` 必须等于本次启动的 `boot_nonce`；平台 seq 会跳号，盒子只要求 `seq >= 下限`。
- 回报 schema `HH-CAMERA-PTZ-RESULT-v1`，发 `huahai/control/v1/devices/{node}/diagnostic`，不签名，**恰好** 14 键：`schema, node, epoch, nonce, boot_id, seq, request_id, payload_sha256, status, error_code, pan_deg, tilt_deg, zoom, observed_at_ms`；`status` `"OK"`（`error_code` 为 `null`，除 END 外三个位置都不为 `null`）或 `"FAILED"`（`error_code` 匹配 `[A-Z0-9_]{1,64}`）；`observed_at_ms <= expires_at_ms + 10000`；单条 ≤2048 字节 ASCII。
- 预览：`POST /api/iot/control/v1/devices/{node}/camera-previews`，body 恰好 `{"request_id","captured_at","byte_size","sha256"}`，签名同 camera-uploads（`HH-CAMERA-UPLOAD-v1`，钥匙 `HMAC(控制钥匙, b"camera-upload")`）；回答 `UPLOAD`（`upload_id`、`grant`）/ `DONE` / `REJECTED`（`reason`）；然后 `PUT …/camera-previews/{upload_id}/content`，`Authorization: Bearer <grant>`，`Content-Type: image/jpeg`，成功 204。只对 GOTO/STEP 传预览。
- hello 顶层 `capabilities.camera_ptz_v1 = true`（布尔）；capabilities 和整条 hello 都 ≤4096 字节。
- hello 带 WiFi 名称：`capabilities.wifi_ssid_hex` = `config.WIFI_SSID` 的 UTF-8 字节转小写 hex（WiFi 名称最多 32 字节 → 最多 64 个字符）。**必须 hex**：平台按 ASCII 解析整条 hello（`config_dispatch.py:156`），中文名称原样发会让整条 hello 作废、盒子显示离线。`NETWORK_MODE != "WIFI"`、名称为空或超过 32 字节时不写这个键。平台/后台怎么显示在另一份计划里做。
- 取拍照计划间隔：`camera_worker.PLAN_EVERY_MS = 10 * MINUTE`（原 6 小时）；失败重试 `PLAN_RETRY_MS` 不变。
- 步子（设计 §5.2）：小步 水平 5°、上下 3°、变倍 ×1.25；大步 水平 20°、上下 10°、变倍 ×2；上下和变倍不超出球机范围。俯仰、变倍的单位和范围以 Task 1 实测为准。
- 相机模块每圈 ≤300 毫秒（1B 约定 G）；大华认证失败不重试（防锁号）；相机密码不进日志、回报、hello、错误信息。
- MicroPython 写法（1B 计划 :22）：不调内置错误类的 `__init__`；没有 `os.replace`、`hmac`、`contextlib`；`zip` 不带 `strict`。
- 打包：单文件压缩后 ≤64KB（`application.py` 现在 54,292，只剩约 11KB，主程序改动要省）；ED2 整包 ≤256KB（现在 190,454）。新文件 `camera_ptz.py` 进 `MODEL_FILES["ED2-V1"]`。
- 公开仓库：不写真实地址、设备编号、密码、真人姓名；测试用 `test-node-01`、`192.168.50.x`。

## Review Focus

1. **整点拍照进行中收到指令**：回 `BUSY_ROUND`，这一轮照片一张不少（Task 4 `test_ptz_during_round_replies_busy_and_round_completes`）。
2. **调整进行中到了整点**：任务做完马上开始这一轮，仍在当小时 50 分前拍完（Task 4 `test_round_waits_for_running_ptz_job`）。
3. **退回旧程序**：新程序处理过调球机指令后，旧程序（2.3.0-ed2 的 `_validate_sequence_record` 规则）照样能读序号记录，开机不报错（Task 5 `test_camera_ptz_sequence_record_readable_by_old_slot`）。
4. **预览传得慢或传不上**：回报照样在 `expires_at + 10 秒` 前发出；预览失败不改回报（Task 3 `test_result_sent_before_preview_and_preview_failure_keeps_result`）。
5. **原有指令不受影响**：配置下发、试读、改地址在加了调球机后照常，调球机指令重放被拒（Task 5 `test_existing_kinds_unchanged_after_camera_ptz`、`test_camera_ptz_replay_rejected`）。

---

### Task 1：球机单位实测脚本（Thonny 跑，用户在现场执行）

**Files:**
- Create: `firmware/ed2_checks/camera_ptz_probe.py`
- Test: `tests/test_ed2_camera_ptz_probe.py`

**Interfaces:**
- Consumes: `firmware/ed1_v2/camera_dahua.py` 的 digest 客户端；盒子上的 `/camera_settings.json`（用户名、密码）和 `/ed1/state/camera-plan.json`（按 `kind == "PTZ"` 找球机地址）——脚本里不写地址和密码。
- Produces: 打印一段可以直接抄进 `camera_ptz.py` 的常量：`PAN_SCALE`、`TILT_SCALE`、`TILT_MIN`、`TILT_MAX`、`ZOOM_MODE`（`"RATIO"` 表示 arg3 直接是倍数 / `"SCALED"` 表示 arg3 = 倍数×`ZOOM_SCALE`）、`ZOOM_SCALE`、`ZOOM_MAX`。

- [ ] **Step 1：写失败的测试**：用 1B 测试里的假球机写法（`tests/test_ed2_camera_dahua.py` 的假 socket）做一个能按给定比例解释 `PositionABS` 三个参数的假球机。
  - `test_probe_finds_tilt_scale_and_zoom_mode`：假球机按俯仰 ×10、变倍直接倍数解释，脚本打印 `TILT_SCALE = 10`、`ZOOM_MODE = "RATIO"`。
  - `test_probe_restores_start_position`：脚本结束时最后一条 `PositionABS` 等于开头 `getStatus` 读到的位置。
  - `test_probe_never_prints_password`：输出里不含设置文件里的密码。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --extra dev pytest tests/test_ed2_camera_ptz_probe.py -q`，预期 FAIL（文件不存在）。
- [ ] **Step 3：写 `camera_ptz_probe.py`**：读位置 → 俯仰依次按比例 1、10、100 发“当前俯仰 + 3 度”，读回差值最接近 3 的定比例 → 试俯仰上下限（向下 −90、向上 +90 各一次，读回实际停住的值）→ 变倍发 `当前×1.25`（直接倍数）和 `当前×1.25×10`、`×100`，看读回哪个对 → 试最大变倍（发一个很大的值读回）→ 转回开头位置。每次转后等 8 秒。认证失败一次就停（防锁号）。最后打印常量块和一张对照表。
- [ ] **Step 4：跑测试确认通过**：同上命令，预期 PASS。
- [ ] **Step 5：提交**：`git add firmware/ed2_checks/camera_ptz_probe.py tests/test_ed2_camera_ptz_probe.py`，`git commit -m "feat(camera): 球机俯仰和变倍单位实测脚本"`（末行带 Co-Authored-By）。
- [ ] **Step 6（现场，用户）**：把脚本发给用户，在 Thonny 里停主程序后运行，把打印的常量贴回对话。拿到之前，Task 3 用默认值（`PAN_SCALE = 1`、`TILT_SCALE = 1`、`TILT_MIN = -15`、`TILT_MAX = 90`、`ZOOM_MODE = "RATIO"`、`ZOOM_SCALE = 1`、`ZOOM_MAX = 25`）先开发，实测后单独一个提交改常量。**常量没改成实测值之前不打正式包。**

### Task 2：球机读位置、绝对转、存预置位；预览上传通道

**Files:**
- Modify: `firmware/ed1_v2/camera_dahua.py`
- Modify: `firmware/ed1_v2/camera_uplink.py`
- Test: `tests/test_ed2_camera_dahua.py`、`tests/test_ed2_camera_uplink.py`

**Interfaces:**
- Produces（`camera_dahua.py`）:
  - `STATUS_PATH = "/cgi-bin/ptz.cgi?action=getStatus&channel=1"`
  - `position_path(pan, tilt, zoom) -> str`：`"/cgi-bin/ptz.cgi?action=start&channel=1&code=PositionABS&arg1={}&arg2={}&arg3={}"`，三个参数是已按单位换算好的整数。
  - `set_preset_path(n) -> str`：`"/cgi-bin/ptz.cgi?action=start&channel=1&code=SetPreset&arg1=0&arg2={n}&arg3=0"`
  - `parse_status(text) -> (pan, tilt, zoom)`：认 `Postion[i]=` 和 `Position[i]=` 两种拼法，缺任何一个抛 `CameraError("PTZ_STATUS_UNREADABLE")`。
  - `Status(address, user, password, clock, socket_module=None)`：分小步的 digest GET，读 ≤2048 字节文本体；`step(budget_ms)` 回 `None` 或 `("OK", text)` / `("FAIL", 原因)`。
  - `Command` 和 `Status` 遇到 HTTP 400 回原因 `"REJECTED"`（原来一律算 `TIMEOUT`）；1B 照片线遇到 `"REJECTED"` 的处理和原来的 `TIMEOUT` 一样（照片线行为不变）。
- Produces（`camera_uplink.py`）:
  - `Uplink.preview_begin(request_id, captured_at, byte_size, sha256) -> dict`：`self._signed("POST", "camera-previews", body)`，body 只有这 4 键；返回平台 JSON（`state` 为 `UPLOAD`/`DONE`/`REJECTED`）。
  - `Uplink.start_put(upload_id, grant, size, kind="camera-uploads") -> PutJob`：`kind="camera-previews"` 时路径为 `camera-previews/{upload_id}/content`；默认值保持 1B 行为。

- [ ] **Step 1：写失败的测试**：
  - `test_parse_status_accepts_both_spellings`：`"status.Postion[0]=239.5\r\nstatus.Postion[1]=-3.0\r\nstatus.Postion[2]=5.1\r\n"` → `(239.5, -3.0, 5.1)`；`Position` 拼法同样。
  - `test_parse_status_missing_field_raises`：缺 `[1]` 抛 `PTZ_STATUS_UNREADABLE`。
  - `test_status_reads_text_body_with_digest`：假球机先回 401 challenge，再回 200 + 文本体，`Status` 得到 `("OK", text)`。
  - `test_command_400_is_rejected`：假球机带认证后回 400 `Error`，`Command` 得到 `"REJECTED"`。
  - `test_position_and_preset_paths`：`position_path(244, -3, 5)`、`set_preset_path(2)` 的精确字符串。
  - `test_preview_begin_signs_four_keys`：假平台核对签名、路径 `/api/iot/control/v1/devices/test-node-01/camera-previews`、body 恰好 4 键。
  - `test_start_put_preview_path`：`start_put(…, kind="camera-previews")` 发出的请求行路径以 `camera-previews/<id>/content` 结尾；不带 kind 时仍是 `camera-uploads`。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --extra dev pytest tests/test_ed2_camera_dahua.py tests/test_ed2_camera_uplink.py -q`，预期新用例 FAIL。
- [ ] **Step 3：实现上面的接口**。`Status` 复用 `_Exchange` 的连接、认证和分步逻辑，只加“收文本体”的分支；认证失败仍不重试。
- [ ] **Step 4：跑测试确认通过**：同上，再跑 `tests/test_ed2_camera_worker.py` 确认 1B 照片线不变。
- [ ] **Step 5：提交**：`git commit -m "feat(camera): 球机读位置、绝对转、存预置位，预览图上传通道"`。

### Task 3：调球机任务（新文件 `camera_ptz.py`）

**Files:**
- Create: `firmware/ed1_v2/camera_ptz.py`
- Modify: `scripts/build_ed1_v2_bundle.py`（`MODEL_FILES["ED2-V1"]` 加 `"camera_ptz.py"`）
- Test: `tests/test_ed2_camera_ptz.py`、`tests/test_ed1_v2_bundle.py`（文件清单断言）

**Interfaces:**
- Consumes: Task 2 的 `Status`、`Command`、`position_path`、`set_preset_path`、`preset_path`、`parse_status`、`Snapshot`、`Uplink.preview_begin`、`Uplink.start_put(kind="camera-previews")`。
- Produces:
  - 常量：`PAN_SCALE, TILT_SCALE, TILT_MIN, TILT_MAX, ZOOM_MODE, ZOOM_SCALE, ZOOM_MAX`（Task 1 实测值），`PAN_SIGN = 1`，`STEPS = {"SMALL": (5, 3, 1.25), "LARGE": (20, 10, 2.0)}`，`MAX_PREVIEW_BYTES = 512 * 1024`。
  - `parse_request(payload: bytes) -> dict`：校验全局约束里的 7 键和取值（不查有效期，有效期由主程序查），不合格抛 `CameraError("CAMERA_PTZ_PAYLOAD_INVALID")`。
  - `next_position(pan, tilt, zoom, direction, step) -> (pan, tilt, zoom)`：LEFT/RIGHT 改水平（`% 360`），UP/DOWN 改俯仰（夹在 `TILT_MIN..TILT_MAX`），ZOOM_IN/ZOOM_OUT 乘/除倍数（夹在 `1..ZOOM_MAX`）。LEFT 为水平减小，现场验收（Task 6 第 3 步）若画面方向相反，改常量 `PAN_SIGN`（默认 `1`）。
  - `to_device(pan, tilt, zoom) -> (int, int, int)` / `from_device(pan, tilt, zoom) -> (float, float, float)`：按单位常量换算。
  - `PtzJob(request, camera, parts, now_ms, report)`：`camera` = `{"address", "user", "password", "wait_ms"}`；`report(status, error_code, pan, tilt, zoom)` 由主程序给（Task 5 组回报）；`step(budget_ms) -> bool`，返回 `True` 表示任务结束（含预览传完或放弃）。
  - 执行顺序：GOTO = `preset_path` → 等 `wait_ms` → 读位置 → 抓预览 → `report("OK", …)` → 传预览；STEP = 读位置 → `next_position` → `position_path` → 等 → 读位置 → 抓预览 → 回报 → 传预览；SAVE = `set_preset_path` → 读位置 → 回报；END = 直接 `report("OK", None, None, None, None)`。
  - 失败码按“我替你定的”第 8 条；转好了没拍成预览回 `report("FAILED", "SNAPSHOT_FAILED", 位置…)`。
  - 回报必须在 `expires_at_ms + 10000` 之前调用：到 `expires_at_ms + 5000` 还没走到回报，就用手上有的位置回 `FAILED`（转动或等待中 → `CAMERA_UNREACHABLE`）。预览传到 `expires_at_ms + 110000` 还没完成就放弃。
  - 预览：`Snapshot` 收进内存（`bytearray`，超过 `MAX_PREVIEW_BYTES` 算失败），`preview_begin` 的 `captured_at` 用 `camera_worker._iso()` 格式；`REJECTED`/`DONE` 都结束；`GRANT_INVALID` 重新 begin 一次。

- [ ] **Step 1：写失败的测试**（假球机 + 假平台 + 可快进时钟，照 `tests/test_ed2_camera_worker.py`）：
  - `test_parse_request_exact_keys`：多一键、少一键、STEP 缺 direction、GOTO 带 direction、`camera_no=5` 都抛 `CAMERA_PTZ_PAYLOAD_INVALID`；合法 STEP 返回 dict。
  - `test_next_position_small_and_large`：`(355, 0, 5)` + RIGHT SMALL → `(0, 0, 5)`；UP LARGE 夹到 `TILT_MAX`；ZOOM_IN SMALL → `6.25`；ZOOM_OUT 从 1 夹在 1。
  - `test_goto_reports_ok_with_position_then_uploads_preview`：报回 `("OK", None, 239.0, 0.0, 5.1)`，然后平台收到 begin 和 PUT。
  - `test_step_moves_from_current_position`：读到 `(239,0,5)`，LEFT SMALL 发出 `position_path(234,0,5)`（按默认单位）。
  - `test_save_sets_preset_and_reports_position_without_preview`：发出 `set_preset_path(2)`，回报带位置，平台没收到 begin。
  - `test_end_reports_ok_without_touching_camera`：假球机没收到任何请求。
  - `test_camera_rejects_move_reports_ptz_rejected`、`test_unreachable_reports_camera_unreachable`、`test_auth_failure_reports_once_no_retry`（假球机只收到一次带认证请求）。
  - `test_result_sent_before_preview_and_preview_failure_keeps_result`（Review Focus 4）：PUT 一直失败，回报仍只调用一次且是 OK，且调用时刻 ≤ `expires_at_ms + 10000`。
  - `test_slow_move_reports_before_deadline`：假球机一直不回，到 `expires_at_ms + 5000` 回 `FAILED`。
  - `test_each_step_under_budget`：每次 `step(300)` 实际耗时 ≤300 毫秒（快进时钟下记录）。
  - `test_bundle_includes_camera_ptz`（bundle 测试）：ED2 包文件清单含 `camera_ptz.py`。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --extra dev pytest tests/test_ed2_camera_ptz.py tests/test_ed1_v2_bundle.py -q`。
- [ ] **Step 3：实现 `camera_ptz.py`** 和打包清单。状态机用阶段名 `MOVE, WAIT, READ, SNAP, REPORT, BEGIN, PUT, DONE`；计时用 `time.ticks_ms`/`ticks_diff`（主机测试注入时钟）。
- [ ] **Step 4：跑测试确认通过**：同上。
- [ ] **Step 5：提交**：`git commit -m "feat(camera): 盒子端调球机任务——转动、读位置、抓预览、回报、传预览"`。

### Task 4：相机模块接上调球机（互斥、找相机、网口、继电器）

**Files:**
- Modify: `firmware/ed1_v2/camera_worker.py`
- Modify: `firmware/ed1_v2/multi_bus.py`
- Test: `tests/test_ed2_camera_worker.py`、`tests/test_ed2_multi_bus.py`

**Interfaces:**
- Consumes: Task 3 的 `parse_request`、`PtzJob`。
- Produces:
  - `CameraWorker.ptz_submit(request: dict, report) -> str | None`：立即判断，返回 `None` 表示已排队；返回失败码时调用方直接回报 `FAILED`：`phase != IDLE` → `"BUSY_ROUND"`；已有任务 → `"BUSY_ROUND"`；`settings.get("dome_relay")` 为真 → `"RELAY_POWERED"`；清单 `self.plan["cameras"]` 里没有 `slot_no == request["camera_no"]` 且 `kind == "PTZ"` → `"UNKNOWN_CAMERA"`（同时把取清单时间提前到 `PLAN_SOON_MS`）；该相机已认证锁定 → `"CAMERA_AUTH_FAILED"`。
  - `CameraWorker.step`：有任务时，先确认网口（`self.lan_open`，没开就走现有 `_open_lan` 的打开流程；打不开回 `CAMERA_UNREACHABLE` 并结束任务），然后只推进任务、不开始新一轮、不推进照片上传线；任务结束后恢复。任务排队时若已过 `expires_at_ms`，丢弃，不回报。
  - `CameraWorker.status()` 多一个键 `"ptz"`：`None` 或当前任务的 `action`。
  - `PLAN_EVERY_MS = 10 * MINUTE`（全局约束）。
  - `SerialGroup.camera_ptz(request, report)`：有 `self.camera` 时转给 `ptz_submit`，没有回 `"UNKNOWN_CAMERA"`。

- [ ] **Step 1：写失败的测试**（假果园）：
  - `test_ptz_during_round_replies_busy_and_round_completes`（Review Focus 1）。
  - `test_round_waits_for_running_ptz_job`（Review Focus 2）：任务在 10:59:55 开始，10:00 轮推迟到任务结束才开始，仍在 10:50 前拍完所有预置位。
  - `test_relay_powered_dome_rejected`、`test_unknown_camera_rejected_and_plan_refetch_soon`、`test_auth_locked_camera_rejected`。
  - `test_photo_upload_paused_during_ptz_and_resumes`：任务进行中照片 PUT 不推进，结束后继续传完。
  - `test_expired_queued_job_dropped_without_report`。
  - `test_multi_bus_forwards_camera_ptz`：有相机时转发，无相机回 `UNKNOWN_CAMERA`。
  - `test_plan_refetched_every_ten_minutes`：取到清单后快进 10 分钟再取一次；期间平台改了 `capture_hours` 加上当前小时（分钟 < 50），下一次取到后这一轮马上开始。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --extra dev pytest tests/test_ed2_camera_worker.py tests/test_ed2_multi_bus.py -q`。
- [ ] **Step 3：实现**。
- [ ] **Step 4：跑测试确认通过**：同上，再加 `tests/test_box_*.py` 确认长时运行、断网、存储故障用例不变。
- [ ] **Step 5：提交**：`git commit -m "feat(camera): 相机模块接上调球机，和整点拍照互斥"`。

### Task 5：主程序收调球机指令、发回报、声明能力

**Files:**
- Modify: `firmware/ed1_v2/control_runtime.py`
- Modify: `firmware/ed1_v2/application.py`
- Test: `tests/test_ed1_v2_control_runtime.py`、`tests/test_ed1_v2_application.py`、`tests/test_ed2_application.py`

**Interfaces:**
- Consumes: Task 4 的 `SerialGroup.camera_ptz`；平台的 `huahai_iot.camera_ptz_control.PtzRequest`、`signed_message`、`parse_result`（只在测试里用，造真信封、核对回报）。
- Produces:
  - `control_runtime.ALLOWED_KINDS` 加 `"CAMERA_PTZ"`；`parse_desired_message` 的 kinds 加 `"HH-CAMERA-PTZ-DESIRED-v1": "CAMERA_PTZ"`，返回键 `"camera_ptz"`。
  - `Application._handle_desired` 加分支 → `Application._handle_camera_ptz(envelope, payload)`：验证照 `_handle_diagnostic`（时钟可信、`seq >= floor`、`verify_control_envelope(..., "CAMERA_PTZ", payload)`、`camera_ptz.parse_request`、有效期），任何一步失败只设 `last_error`、不回报；通过后 `self._sequence_accept(envelope, "DIAGNOSTIC_READ", envelope.payload_sha256)`（“我替你定的”第 1 条，代码里写注释说明原因）；然后调 `self.scheduler.camera_ptz(request, report)`，返回失败码时立即回报 `FAILED`。ED1（没有 `camera_ptz`）一律不声明能力、收到也只设 `last_error`。
  - `report(status, error_code, pan, tilt, zoom)`：组 14 键回报（`epoch/nonce/seq/payload_sha256` 取自信封，`boot_id` 取 `self.boot_id`，`observed_at_ms = utc_ms(self.clock)`），`_json_bytes` 后追加到 `self._diagnostic_results`，沿用现有 flush。
  - `_publish_hello`：`getattr(self.scheduler, "camera", None)` 非空时 `self.capabilities["camera_ptz_v1"] = True`，否则不写这个键。
  - 启动时（和 `diagnostic_read_v1` 同处）按全局约束写 `self.capabilities["wifi_ssid_hex"]`。
  - `application.py` 压缩后增量 ≤3KB；能放进 `camera_ptz.py` 的逻辑都放那边。

- [ ] **Step 1：写失败的测试**：
  - `test_camera_ptz_desired_parsed`（control_runtime）：真信封解析出 `"camera_ptz"`；kind 和 schema 对不上被拒。
  - `test_camera_ptz_goto_end_to_end`：用 `signed_message` 造 GOTO，假 MQTT 送进 `make_app`，假相机模块记录收到的请求并调用 `report("OK", None, 239.0, 0.0, 5.1)`；`client.published` 里有一条发到 `…/diagnostic` 的回报，`parse_result(...)` 通过，14 键齐全。
  - `test_camera_ptz_busy_reported_immediately`：相机模块返回 `"BUSY_ROUND"`，立即发出 `FAILED/BUSY_ROUND` 回报。
  - `test_camera_ptz_replay_rejected`（Review Focus 5）：同一条再送一次，相机模块没收到第二次，没有第二条回报。
  - `test_camera_ptz_bad_signature_or_expired_no_result`。
  - `test_camera_ptz_sequence_record_readable_by_old_slot`（Review Focus 3）：处理一条调球机指令后，`control-sequence` 里的记录用 2.3.0-ed2 版 `_validate_sequence_record` 的规则（kind 白名单只有四种）校验通过，`command_floor` 为 `seq + 1`。
  - `test_existing_kinds_unchanged_after_camera_ptz`（Review Focus 5）：之后再来配置下发、试读、改地址各一条，结果和现有用例一致。
  - `test_hello_declares_camera_ptz_only_with_camera`：有相机模块时 hello 带 `"camera_ptz_v1": true`，没有时不带；整条 hello ≤4096 字节。
  - `test_ed2_board_camera_ptz_wiring`（`test_ed2_application.py`）：板级 ED2 应用里 `scheduler.camera_ptz` 存在。
  - `test_hello_wifi_ssid_hex_accepted_by_platform`：`WIFI_SSID = "果园-2.4G"` 时 hello 里 `wifi_ssid_hex == "果园-2.4G".encode().hex()`；把盒子发出的 hello 原样交给平台 `huahai_iot.config_dispatch` 的 hello 解析，通过且 capabilities 里有这个键；33 字节名称、LTE 盒子不带这个键。
- [ ] **Step 2：跑测试确认失败**：`uv run --frozen --extra dev pytest tests/test_ed1_v2_control_runtime.py tests/test_ed1_v2_application.py tests/test_ed2_application.py -q`。
- [ ] **Step 3：实现**。
- [ ] **Step 4：跑测试确认通过**：同上，再跑 `uv run --frozen --extra dev pytest tests/test_ed2_*.py tests/test_ed1_v2_*.py tests/test_box_*.py -q`。
- [ ] **Step 5：提交**：`git commit -m "feat(firmware): 盒子收调球机指令、回报结果、hello 声明 camera_ptz_v1"`。

### Task 6：打包 2.4.0-ed2、文档、验收记录

**Files:**
- Modify: `tests/test_ed1_v2_bundle.py`（体积断言：`application.py` 压缩后 ≤64KB，整包 ≤256KB）
- Modify: `docs/DEPLOYMENT.md`（新增第 31 章：盒子 2.4.0-ed2 发布与打开下发开关；第 30 章标题和正文改为“2026-12-21 已上线”）
- Modify: `docs/README.md`、`plan.md`（登记本计划和验收记录；把平台计划那条改成已上线）
- Create: `docs/plans/ORCHARD_CAMERA_PTZ_BOX_ACCEPTANCE_20261221.md`

- [ ] **Step 1：打候选包量体积**：`uv run python scripts/build_ed1_v2_bundle.py <新的空目录> --version 2.4.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py`，记下整包和各文件压缩后大小；超限就停，回报。
- [ ] **Step 2：全量测试**：`uv run --frozen --all-extras python -m pytest -q`，失败和 `scripts/ci/known_failures.txt` 对照，多出来的逐条在 main 上复跑确认。
- [ ] **Step 3：写第 31 章**，顺序：
  1. Task 1 实测常量已写进 `camera_ptz.py`（提交号）；
  2. 照 22.4 先在真 ED2 上跑过这一版（现场盒子即可，用户在场）；
  3. `prepare_sensor_app_artifact.py` → `register_sensor_app_release.py register`（预检后 `--apply --confirm`）→ `register_gateway_install_bundle.py`；
  4. 经平台给现场盒子装 2.4.0-ed2（APP_RELEASE，**要用户当次批准**），看 hello 的 `app_version` 和 `capabilities.camera_ptz_v1`；
  5. 打开下发开关：照 30.2 第 5 步改 `control.env` 为 `HUAI_CAMERA_PTZ_ENABLED=true`（**要用户当次批准**），重启 `huahai-config-dispatch`，看日志；
  6. 现场验收：三个预置位各调一次（打开面板 → 左/右/上/下/拉近/拉远 → 存为预置位），量“按一次到看见预览”的秒数，看左右方向对不对（不对改 `PAN_SIGN` 重新发版），看探头读数间隔有没有拉长，看下一轮整点照片是新方向；
  7. 回退：关开关；经平台把盒子装回 2.3.0-ed2（序号记录兼容，见“我替你定的”第 1 条）。
- [ ] **Step 4：写验收记录**：主机测试结果、包体积、Task 1 实测常量、现场项（先写“待现场”）。
- [ ] **Step 5：提交**：`git commit -m "docs(camera): 盒子 2.4.0-ed2 调球机发布步骤和验收记录"`。

---

## 上线顺序（每步要用户批准的已标出）

1. Task 1 脚本发给用户，现场 Thonny 实测，常量贴回（用户操作）。
2. Task 2–6 开发、逐任务审查、整支审查；推送、开 PR、CI 通过后合并进 main（计划批准即授权到合并；合并不会改动现场盒子）。
3. 登记 2.4.0-ed2，给现场盒子远程装（**问用户**）。
4. 打开 `HUAI_CAMERA_PTZ_ENABLED`（**问用户**）。
5. 现场验收（用户在后台点，我看日志和数据库）。
