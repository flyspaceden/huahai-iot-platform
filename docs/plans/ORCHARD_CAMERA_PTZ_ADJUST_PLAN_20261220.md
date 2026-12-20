# 果园球机后台调整：平台和后台部分 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码用 Opus medium，每个任务审查用 Opus high，最终审查用 Opus xhigh。任务按顺序做，Task 4 和 Task 5 互不碰文件，可以同时做。步骤用 `- [ ]` 打勾。

**Goal:** 平台和电脑后台这一半做完：后台点“调整”发出调球机指令，经现有 MQTT 控制通道签名送到盒子；收盒子回报和预览图；存预置位后自动给视角加一个版本；照片墙标出“方向调整”。用“盒子模拟器”测试验收。

**Architecture:**
- 指令表放在 `farm` 模式，按公司行级安全。下单、查单走现有农事接口，权限和登记相机一样。
- 下发服务 `config_control_service` 新增一个“调球机”服务，写法照“试读”（DIAGNOSTIC_READ）：每秒领一条，签名后发到 `desired` 主题；盒子的结果从 `diagnostic` 主题回来，按 schema 分流。
- 预览图走摄像头收图服务新增的两个签名接口，存到相机照片目录。用途是新的 `CAMERA_PREVIEW`，7 天后由收图服务自己清掉，因为照片文件只有收图服务能删。
- 盒子程序不在本计划里：等 1B 合入 main 后另写计划，照本计划的“约定 B、C”实现。

**Tech Stack:** PostgreSQL（新迁移 1 条）、Python 3（FastAPI、psycopg3、Pillow，都已有）、admin-web（React 19 + Vite + Vitest）。不加新依赖。

**Spec:** `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md`（用户 2026-12-20 批准）。本计划实现其中 §5.1、§5.2 平台这一半、§5.3、§5.4、§5.5、§5.6 里除“盒子主程序 / 盒子相机模块”以外的各行，以及 §5.7 第 1 步。执行的人两份都要读。

## Global Constraints

- **用户定的（照做）：**
  - 能登记相机、加视角的人都能调，包括各公司负责人；保险公司账号不能调。权限检查和 `camera_registry._field` 一样：`structure.unit.update`，并且对这块地所在的基地有写权限。
  - 照片墙上要标出调过方向的日子：在新视角版本的第一张照片前插一条“方向调整 MM-DD HH:MM”分隔线，点开显示谁调的、调整前后的水平、俯仰、变倍。只挪动没存预置位的，不标。
- 指令有效期 90 秒；一台盒子同时只有 1 条进行中的指令（`PENDING`/`RESERVED`/`SENT`）。
- 同一台球机同一时间只让一个人调：别人在 5 分钟内发过指令、最后一条又不是“结束”，这台球机就算被占用。
- 下发只发给满足两个条件的盒子：90 秒内发过 hello，hello 里有 `"camera_ptz_v1": true`。
- 预览图不进照片表、照片墙、AI、存证，不算轮次；存满 7 天删除（行和文件都删）。单张预览图 ≤ 3,000,000 字节，和照片一样。
- 指令里只有相机编号、预置位号、动作、方向、步子；不带相机地址和密码。**相机密码不进平台**。
- 步子大小在盒子上换算（约定 B），平台只传 `SMALL`/`LARGE`。
- 指令行永远不删，它本身就是审计记录：谁、什么时候、哪台球机、做了什么、结果如何。
- 不改历史契约登记的对象，清单见 `farm.history_projection_contract`。迁移执行前后 `SELECT farm._history_contract_ok(), farm._history_contract_hash()` 结果必须相同。
- 改已有函数时，先取库里的当前定义，147 改过的以 147 为准。
- 两个仓库是公开的：提交、测试数据、文档里不能出现密码、密钥、令牌、真实人名、真实公司名、真实设备编号、内网地址。测试用“示例果园”、`test-node-01`、`192.168.50.x`。
- 只在本机做，不推送、不部署、不连生产。整件事是 **L2**（迁移、设备通道、新增数据库授权）：推送、合并、执行迁移、开下发开关、发布，每一步都要用户单独同意。
- 分支 `claude/camera-ptz-adjust-design-20261220`，工作区 `../huahai-iot-platform-ptz-design`，基线 main `387e38af`。
- 迁移编号：`sql/baseline/next/` 现在排到 148（大屏看照片已占 148），本计划用 **149**。动手前执行 `git fetch origin && git ls-tree --name-only origin/main sql/baseline/next/ | grep -v rollback | tail -3`；149 被占就顺延，并全文替换。回退脚本放 `rollback/149_camera_ptz_adjust_down.sql`。改 `media_assets_upload_purpose_check` 时，先从库里取现行的值清单，逐字保留，再加 `'CAMERA_PREVIEW'`。
- 本机测试库：照 `docs/plans/ORCHARD_CAMERA_PHASE1_PLAN_20261210.md` Global Constraints 里“本机测试库”一条，建本工作区自己的专用容器。名字用 `huahai-ptz-pg16`，端口 `55970`，执行到 147，`.local/farm-dev/*-dsn` 不进 git。不用别的会话的容器和端口。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例，只跑相关文件。全量 `tests/farm` 只在 Task 6 跑一次（对照 `scripts/ci/known_failures.txt`）。
- Python 测试：`uv run --frozen pytest <文件> -q`。admin-web：`cd admin-web && npx vitest run src/fieldCameras && npm run typecheck`。
- 禁止 `git stash`、`git add -A`。提交格式 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **两个人同时点**（同一台球机，或同一台盒子上的两台球机）：后到的人拿到 409，原因码是 `CAMERA_PTZ_OCCUPIED` 或 `CAMERA_PTZ_BUSY`，库里只有一条进行中的指令。（Task 2 用例）
2. **盒子没装新程序，或刚断网**：点“调整”马上给出原因（`CAMERA_PTZ_NOT_SUPPORTED` / `CAMERA_PTZ_BOX_OFFLINE`），不让用户干等 90 秒。（Task 2 用例）
3. **迟到或伪造的回报**：盒子换了启动轮次、序号不对、过了有效期 10 秒以上、预览图挂到别的盒子的指令上，一律拒绝，不入库、不给视角加版本。（Task 1、Task 3 用例）
4. **存预置位的回报重复到达**（MQTT qos1 会重发）：视角只加一个版本。（Task 1 用例）
5. **别的公司的人、或看不到这块地的人，拿预览图编号走通用下载接口**：一律 404。（Task 2 用例）

---

## 约定（各任务共用）

### A. 表和函数（迁移 149）

`farm.camera_ptz_commands`：一条指令一行，只增不删。

| 列 | 说明 |
|---|---|
| `request_id` uuid PK | = 请求体的 `client_command_id` |
| `organization_id`、`gateway_id`（→ `iot.gateways`）、`camera_id`、`unit_id` | `(organization_id, camera_id)` → `farm.cameras`；`unit_id` 是下单时这个视角现行版本的地块 |
| `preset_no` smallint 1–300 NOT NULL | |
| `action` | `GOTO` / `STEP` / `SAVE` / `END` |
| `direction` | `LEFT`/`RIGHT`/`UP`/`DOWN`/`ZOOM_IN`/`ZOOM_OUT`；只有 `STEP` 有，其他为空（CHECK） |
| `step` | `SMALL`/`LARGE`；只有 `STEP` 有（CHECK） |
| `requested_by` → `farm.business_users` | |
| `status` | `PENDING`/`RESERVED`/`SENT`/`OK`/`FAILED`/`EXPIRED` |
| `control_epoch`、`control_nonce`、`boot_id`、`control_seq`、`payload_hash` | 照 `iot.sensor_diagnostic_reads` |
| `error_code` | `^[A-Z0-9_]{1,64}$` |
| `pan_deg`、`tilt_deg`、`zoom` numeric | 盒子回报的执行后位置；`END` 和失败时可空 |
| `before_pan_deg`、`before_tilt_deg`、`before_zoom` | 只有 `SAVE` 用，见约定 D |
| `view_id` | 只有 `SAVE` 成功后有：新加的那个视角版本 |
| `observed_at_ms`、`created_at`、`expires_at`、`completed_at` | CHECK `expires_at <= created_at + 2 minutes` |

- 部分唯一索引：`(gateway_id) WHERE status IN ('PENDING','RESERVED','SENT')`。待发索引照 016。
- 行级安全：`company_boundary`（照 121），`FORCE`，属主 `huahai_owner`。
- `huahai_farm_runtime` 有 SELECT、INSERT、UPDATE(`status`)。UPDATE 只用来把过期的改成 `EXPIRED`。
- `huahai_config_dispatch_owner` 有 farm 模式的 USAGE，对这张表有 SELECT，并能 UPDATE 发送和结果相关的列；另建策略 `ptz_dispatch FOR ALL TO huahai_config_dispatch_owner USING (true)`。照 147 给 `iot.gateway_onboardings` 的写法。

`farm.camera_ptz_previews`：一张预览图一行，同时就是它的上传单。

| 列 | 说明 |
|---|---|
| `preview_id` uuid PK；`organization_id`；`gateway_id`；`request_id`（UNIQUE，→ 指令表） | 一条指令最多一张 |
| `captured_at`、`sha256`、`byte_size`（1–3,000,000）、`asset_id`（UNIQUE，→ `farm.media_assets`） | |
| `grant_hash`、`grant_expires_at`（10 分钟）、`used_at`、`state`（`PENDING`/`DONE`/`FAILED`） | 照 `farm.camera_uploads` |
| `width`、`height`、`created_at` | |

- 行级安全同上。`huahai_farm_runtime` 只有 SELECT。收图角色 `huahai_camera_intake` 没有表权限，只能调下面的函数。

函数（`SECURITY DEFINER`，`search_path pg_catalog`，出错 `RAISE EXCEPTION 'HUAI_REASON:<码>'`）：

| 函数 | 属主 / EXECUTE 给谁 | 做什么 |
|---|---|---|
| `farm.camera_ptz_box_state(p_gateway uuid) RETURNS text` | `huahai_farm_iot_read_owner` / `huahai_farm_runtime` | 只认 `farm.company()` 名下的盒子。返回 `READY`（90 秒内有 hello，且当前启动轮次的 hello 里有 `camera_ptz_v1=true`）、`UNSUPPORTED`（在线但没有这项能力）或 `OFFLINE`。缺的列授权在本迁移里补，132 已经给过 `last_hello_at` |
| `service_rpc.camera_ptz_claim() RETURNS jsonb` | `huahai_config_dispatch_owner` / `huahai_config_dispatch` | 照 147 之后的 `sensor_diagnostic_claim`：能力键换成 `camera_ptz_v1`，命令序号也空一个，丢弃时调 `service_rpc.log_control_drop`。返回 `{request_id,node,camera_no,preset_no,action,direction,step,epoch,nonce,boot_id,seq,expires_at_ms}`；`camera_no` = `farm.cameras.slot_no` |
| `service_rpc.camera_ptz_mark(request uuid, expected_seq bigint, digest text, new_status text, failure text) RETURNS boolean` | 同上 | 照 `sensor_diagnostic_mark` |
| `service_rpc.camera_ptz_for_result(request uuid, p_node text) RETURNS jsonb` | 同上 | 照 `sensor_diagnostic_for_result`；字段同 claim，另加 `payload_hash` |
| `service_rpc.camera_ptz_record(request uuid, p_node text, p_epoch bigint, p_nonce text, p_boot text, p_seq bigint, digest text, result_status text, failure text, p_pan numeric, p_tilt numeric, p_zoom numeric, observed_ms bigint) RETURNS boolean` | 同上 | 核对条件照 `sensor_diagnostic_record`。`OK` 时，除 `END` 外三个位置都必须有。`OK` 且动作是 `SAVE` 时，调 `farm._camera_ptz_saved(request)` |
| `farm._camera_ptz_saved(p_request uuid) RETURNS uuid` | `huahai_owner` / 只给 `huahai_config_dispatch_owner` | 见约定 D。已经有 `view_id` 就直接返回它（重复回报只加一次版本） |
| `farm.camera_preview_begin(p_node text, p_nonce text, p_request uuid, p_captured_at text, p_byte_size bigint, p_sha256 text, p_grant_hash text) RETURNS jsonb` | `huahai_owner` / `huahai_camera_intake` | 入口照 `camera_intake_begin`：先 `_camera_intake_enter`，再按约定 C 核对，返回 `{state:'UPLOAD',upload_id}`、`{state:'DONE'}` 或 `{state:'REJECTED',reason}` |
| `farm.camera_preview_target(p_node text, p_upload_id uuid, p_grant_hash text) RETURNS jsonb` | 同上 | 照 `camera_intake_target`，返回 `{asset_id,byte_size,sha256}` |
| `farm.camera_preview_complete(p_node text, p_upload_id uuid, p_width int, p_height int) RETURNS jsonb` | 同上 | 照 `camera_intake_complete`，但不做缩略图，也不写照片表。资产行 `VERIFIED`，用途 `CAMERA_PREVIEW` |
| `farm.camera_preview_reject(p_node text, p_upload_id uuid, p_grant_hash text, p_reason text)` | 同上 | 照 `camera_intake_reject` |
| `farm.camera_preview_purge(p_limit int) RETURNS uuid[]` | 同上 | 删掉 `captured_at` 超过 7 天的预览行，以及它们的 `media_assets` 行（只删用途为 `CAMERA_PREVIEW` 的），最多删 `p_limit` 行，返回被删的 `asset_id` |

- 迁移 149 还要做两件事：`farm.camera_views` 加 5 个可空列 `ptz_pan_deg`、`ptz_tilt_deg`、`ptz_zoom`、`ptz_before`（jsonb）、`ptz_command_id`（uuid）；`media_assets_upload_purpose_check` 加 `'CAMERA_PREVIEW'`。视角表仍然只追加，这几列只在插入新版本时写。

### B. 下发和回报（盒子计划照这个实现）

- 指令类型 `CAMERA_PTZ`，信封 schema `HH-CAMERA-PTZ-DESIRED-v1`，主题 `huahai/control/v1/devices/{node}/desired`，签名用 `sign_control_envelope(kind="CAMERA_PTZ")`。
- payload（ASCII JSON，`sort_keys`，无空格）：

```json
{"action":"STEP","camera_no":3,"direction":"LEFT","expires_at_ms":1797746700000,"preset_no":2,"request_id":"…","step":"SMALL"}
```

  `GOTO`/`SAVE`/`END` 的 `direction`、`step` 为 `null`。

- 回报 schema `HH-CAMERA-PTZ-RESULT-v1`，发到 `.../{node}/diagnostic`。键必须恰好是：
  `schema,node,epoch,nonce,boot_id,seq,request_id,payload_sha256,status,error_code,pan_deg,tilt_deg,zoom,observed_at_ms`。
- `status` 为 `OK` 或 `FAILED`。`FAILED` 时 `error_code` 取下面之一，界面文字由 Task 5 映射：

| 码 | 界面文字 |
|---|---|
| `BUSY_ROUND` | 正在整点拍照，过几分钟再试 |
| `RELAY_POWERED` | 这台球机平时断电，暂不能在后台调整 |
| `CAMERA_UNREACHABLE` | 连不上球机，请检查网线和电源 |
| `CAMERA_AUTH_FAILED` | 球机用户名或密码不对，请在盒子上重新设置 |
| `PTZ_REJECTED` | 球机没有执行这一步 |
| `UNKNOWN_CAMERA` | 盒子上没有这台相机，请刷新 |
| `SNAPSHOT_FAILED` | 球机转好了，但预览图没拍成 |

- 盒子执行顺序：转动 → 等对焦 → 抓图 → 上传预览（约定 C）→ 发回报。平台要能接受预览图和回报以任意顺序到达。

### C. 预览图上传（收图服务新增两个接口）

- `POST {DEVICE_PATH}/camera-previews`：签名方式同 `camera-uploads`，请求体为 `{"request_id","captured_at","byte_size","sha256"}`（多一个字段就 422）。
  - 返回 `{"state":"UPLOAD","upload_id","grant"}`、`{"state":"DONE"}`，或 `{"state":"REJECTED","reason"}`。
  - 拒绝原因：`UNKNOWN_COMMAND`（不是这台盒子的指令，或动作不是 `GOTO`/`STEP`），`LATE`（现在晚于指令 `expires_at + 2 分钟`），`TOO_LARGE`，`BAD_TIME`（拍摄时间不在指令 `created_at - 10 秒` 到 `expires_at + 10 秒` 之间）。
- `PUT {DEVICE_PATH}/camera-previews/{upload_id}/content`：同 `camera-uploads/{id}/content`，用同一个 `receive_jpeg`，不做缩略图。

### D. 存预置位后加视角版本

`farm._camera_ptz_saved(request)` 照抄这台相机、这个预置位的现行视角版本（`unit_id`、`purpose`、`sample_tree_id`、`name`、`active`），插入新版本，并写入：
- `created_by`：指令的 `requested_by`；
- `ptz_pan_deg`、`ptz_tilt_deg`、`ptz_zoom`：这条 `SAVE` 回报的位置；
- `ptz_command_id`：这条指令；
- `ptz_before`：先取这台相机这个预置位上一次存预置位记下的位置（整支审查后改：同一次调整里存第二次，调整前是第一次存的）；从没存过的，取同一台相机、同一预置位、同一个人，在这条 `SAVE` 之前 30 分钟内最近一条成功的 `GOTO` 回报的位置。写成 `{"pan_deg","tilt_deg","zoom"}`；都找不到就是 null。

新版本的编号写回指令行的 `view_id`。

---

### Task 1: 迁移 149（表、授权、下发和收结果的库函数）

**Files:**
- Create: `sql/baseline/next/149_camera_ptz_adjust.sql`
- Create: `sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql`
- Test: `tests/farm/test_camera_ptz_149_postgres.py`

**Interfaces:**
- Produces: 约定 A 的两张表、5 个新列、全部函数。之后各任务都按约定 A 的名字和参数用。

- [ ] **Step 1: 写失败用例**

测试文件开头的写法照 `tests/farm/test_box_reinstall_147_postgres.py`：一个不提交的事务，hello 和回报用它的 `hello`/`send` 辅助函数；造相机、视角照 `test_orchard_camera_120_postgres.py` 的 `_company`/`_camera`/`_view`。

```python
def test_claim_needs_fresh_hello_with_capability(scene):
    # 指令 PENDING；hello 里没有 camera_ptz_v1 → claim 返回 None
    # 补发一次 hello(camera_ptz_v1=True) → claim 返回 action/camera_no/preset_no/seq，行变 RESERVED
def test_one_active_command_per_box(scene):
    # 同一 gateway 插第二条 PENDING → UniqueViolation
def test_record_ok_step_keeps_position(scene):
    # claim→mark SENT→record OK pan=245.5 tilt=-3 zoom=4.2 → status OK，三列等于回报值
def test_record_rejects_stale_boot_or_late(scene):
    # boot_id 不符 → HUAI_REASON:CAMERA_PTZ_RESULT_INVALID；expires_at+11s 后 → 同样拒绝，行仍为 SENT
def test_save_adds_one_view_version_even_if_repeated(scene):
    # 先有 OK 的 GOTO(pan 239)；SAVE 回报 OK(pan 251) 送两次（第二次由 for_result 返回 None，不再记）
    # → camera_views 同 (camera,preset) 多一行，ptz_pan_deg=251，ptz_before->>'pan_deg'='239'，unit/name 照旧
def test_box_state_reads_only_own_company(scene):
    # 本公司盒子 → READY/UNSUPPORTED/OFFLINE 三种各一次；别家盒子 → HUAI_REASON:RESOURCE_NOT_FOUND
def test_preview_begin_upload_complete_and_purge(scene):
    # SET ROLE huahai_camera_intake：begin → UPLOAD；target → asset；complete → DONE
    # 再 begin 同一 request → DONE；别的盒子的 request → REJECTED UNKNOWN_COMMAND
    # 把 captured_at 改成 8 天前（属主身份）→ purge(100) 返回该 asset，预览行和资产行都没了
def test_apply_twice_and_rollback(owner):
    # 迁移连跑两遍不报错；契约值前后相同；有指令行时回退拒绝，清空后回退成功
```

- [ ] **Step 2: 跑用例，确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_ptz_149_postgres.py -q`
Expected: FAIL（表或函数不存在）

- [ ] **Step 3: 写迁移和回退脚本**

照约定 A 写。头部注释照 120、147 的格式：做什么、依赖（120、121、132、147）、可重复执行、回退方式。前置检查缺 120/121/147 的对象就拒绝。回退脚本在两种情况下拒绝：两张新表里有数据，或还有 `CAMERA_PREVIEW` 资产。

- [ ] **Step 4: 套到本机库，跑用例确认通过**

Run: `psql "$(cat .local/farm-dev/owner-dsn)" -v ON_ERROR_STOP=1 -c "SELECT farm._history_contract_ok(), farm._history_contract_hash()" -f sql/baseline/next/149_camera_ptz_adjust.sql -f sql/baseline/next/149_camera_ptz_adjust.sql -c "SELECT farm._history_contract_ok(), farm._history_contract_hash()" && uv run --frozen pytest tests/farm/test_camera_ptz_149_postgres.py -q`
Expected: PASS；迁移连跑两遍不报错；前后两次契约结果相同。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/149_camera_ptz_adjust.sql sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql tests/farm/test_camera_ptz_149_postgres.py
git commit -m "feat(camera): 调球机指令表、预览图表和下发收结果函数（迁移 149）"
```

### Task 2: 农事接口：下单、查单、预览图权限、视角调整记录

**Files:**
- Create: `src/huahai_iot_farm/camera_ptz.py`
- Modify: `src/huahai_iot_farm/api.py`（摄像头路由旁加 2 条；媒体读取处 `CAMERA_PHOTO/CAMERA_THUMB` 的路径分支加 `CAMERA_PREVIEW`）
- Modify: `src/huahai_iot_farm/media.py:163`（摄像头授权分支加 `CAMERA_PREVIEW`）
- Modify: `src/huahai_iot_farm/camera_section.py`（`authorize_asset` 加预览分支；`_views` 每个视角加 `ptz_adjust`、`adjusted_at`；`photos` 每张加 `view_id`，另返回 `adjustments`）
- Test: `tests/farm/test_camera_ptz_postgres.py`

**Interfaces:**
- Consumes: 约定 A。
- Produces（Task 5 用）：
  - `POST /organizations/{org}/units/{unit_id}/camera-ptz`，请求体 `PtzCreate(m.Command)`：`camera_id: UUID`、`preset_no: int`（严格整数，1–300）、`action: Literal["GOTO","STEP","SAVE","END"]`、`direction: Literal[...] | None`、`step: Literal["SMALL","LARGE"] | None`。只有 `STEP` 时 `direction`、`step` 才能有值，否则 422。返回 `PtzCommand`。
  - `GET /organizations/{org}/units/{unit_id}/camera-ptz/{request_id}`：返回 `PtzCommand` = `{request_id, action, status, error_code, position: {pan_deg,tilt_deg,zoom}|null, preview: {asset_id, captured_at}|null, expires_at}`。`PENDING`/`RESERVED`/`SENT` 过了 `expires_at` 就显示 `EXPIRED`。
  - 区块里每个视角加三个字段：`ptz_adjust`，取值 `READY`/`OFFLINE`/`UNSUPPORTED`/`OCCUPIED`/`null`（枪机或停用的视角为 `null`；`OCCUPIED` 指被别人占用）；`ptz_occupied_by`，占用人的显示名，不是 `OCCUPIED` 时为 `null`；`adjusted_at`，现行版本有 `ptz_command_id` 时为它的 `created_at`，否则为 `null`。
  - `photos` 返回值多一个 `adjustments: [{view_id, adjusted_at, adjusted_by, position:{…}, before:{…}|null}]`，只列这块地、这个视角里带 `ptz_command_id` 的版本，新的在前；`adjusted_by` 是 `farm.business_users` 的显示名。每张照片多一个 `view_id`。

- [ ] **Step 1: 写失败用例**

```python
def test_editor_creates_goto_and_reads_it(api_scene):
    # 有 structure.unit.update 的成员 POST GOTO → 200 status PENDING；GET 同编号 → 同一条
    # 同一 client_command_id 再 POST → 原样返回，不多一行
def test_member_without_edit_or_insurer_is_refused(api_scene):
    # 只读成员 → 403；保险公司账号 → 403/404，库里没有行
def test_refuses_early_when_box_not_ready(api_scene):
    # 没有 hello → 409 CAMERA_PTZ_BOX_OFFLINE；hello 没能力 → 409 CAMERA_PTZ_NOT_SUPPORTED
def test_second_person_is_told_occupied_and_box_busy(api_scene):
    # A 的 GOTO 进行中，B 对同一盒子另一台球机 POST → 409 CAMERA_PTZ_BUSY
    # A 的指令完成（OK），B 3 分钟内对同一球机 POST → 409 CAMERA_PTZ_OCCUPIED；A 发 END 后 B 可以
def test_bullet_or_inactive_view_refused(api_scene):
    # 枪机 → 422 CAMERA_PTZ_NOT_PTZ；预置位没有启用的现行视角 → 422 CAMERA_PTZ_VIEW_INVALID
def test_preview_visible_only_inside_scope(api_scene):
    # 有预览图：本地块成员 VIEW → 200；看不到这块地的成员、别家公司 → 404
def test_photos_carry_adjustments(api_scene):
    # 视角调整过一次 → photos.adjustments 一项，含 adjusted_by、position、before；照片带 view_id
```

- [ ] **Step 2: 跑用例，确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_ptz_postgres.py -q`
Expected: FAIL

- [ ] **Step 3: 实现 `camera_ptz.create(tx, unit_id, body) -> dict` 和 `camera_ptz.get(tx, unit_id, request_id) -> dict`**

`create` 依次做下面几步，全部放在 `tx.command(f"camera-ptz:{unit_id}", body, apply)` 里，所以重放时原样返回：
1. 用 `camera_registry._field` 的同一套检查，直接复用，不复制。
2. 相机必须是本基地、`ACTIVE`、`PTZ`。
3. 这个预置位的现行视角要启用，并且对着这块地。
4. `pg_advisory_xact_lock(hashtextextended('camera-ptz:'||gateway_id, 0))`，把过期的改成 `EXPIRED`。
5. `farm.camera_ptz_box_state` 不是 `READY` 就 409。
6. 判断占用：同一台相机最近 5 分钟内别人发过指令、他最后一条不是 `END`，就 409 `CAMERA_PTZ_OCCUPIED`。
7. 已有进行中的指令就 409 `CAMERA_PTZ_BUSY`。
8. 插入指令行，`expires_at = now + 90 秒`。

原因码和中文提示放一张表，照 `camera_registry.REJECTED`。`get` 先过 `camera_section._field` 那一层可见性检查，再读行、读预览。

- [ ] **Step 4: 跑用例，确认通过**

Run: `uv run --frozen pytest tests/farm/test_camera_ptz_postgres.py tests/farm/test_camera_section_postgres.py tests/farm/test_camera_registry_postgres.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_ptz.py src/huahai_iot_farm/api.py src/huahai_iot_farm/media.py src/huahai_iot_farm/camera_section.py tests/farm/test_camera_ptz_postgres.py
git commit -m "feat(camera): 农事接口下调球机指令、查结果，照片带方向调整记录"
```

### Task 3: 下发服务：签名发指令、收回报

**Files:**
- Create: `src/huahai_iot/camera_ptz_control.py`（信封、签名、解析回报，照 `sensor_diagnostic.py`）
- Create: `src/huahai_iot/camera_ptz_service.py`（`CameraPtzControlService`，照 `sensor_diagnostic_service.py`）
- Create: `src/huahai_iot_admin/camera_ptz_repository.py`（`ControlCameraPtzRepository`，照 `ControlDiagnosticRepository`）
- Modify: `src/huahai_iot/config_control_service.py`（`ControlHandler`、`ControlRunner` 加 `camera_ptz_service`；`/diagnostic` 主题按 `schema == "HH-CAMERA-PTZ-RESULT-v1"` 分流；`flush_receipts` 每秒多调一次 `dispatch_one`；`_main` 读开关 `HUAI_CAMERA_PTZ_ENABLED`，默认关）
- Test: `tests/test_camera_ptz_control.py`；`tests/farm/test_camera_ptz_149_postgres.py` 加一个端到端用例

**Interfaces:**
- Consumes: 约定 A 的 `service_rpc.camera_ptz_*`；约定 B。
- Produces: `PtzRequest`（frozen dataclass，字段同约定 B 的 payload，`payload() -> bytes`）、`signed_message(*, request, node, epoch, nonce, seq, key) -> bytes`、`parse_result(raw, *, node, request, epoch, nonce, seq, digest) -> dict`、`CameraPtzControlService.dispatch_one() -> bool`、`.handle_result(topic, raw) -> bool`。

- [ ] **Step 1: 写失败用例**

```python
def test_payload_is_canonical_and_signed():
    # STEP/LEFT/SMALL 的 payload 等于约定 B 的字节串（sort_keys、无空格）；信封 kind == "CAMERA_PTZ"
def test_request_rejects_bad_shapes():
    # GOTO 带 direction、STEP 缺 step、camera_no=5、preset_no=0 → CameraPtzError 对应原因码
def test_result_parse_strict():
    # 多一个键、少一个键、seq 不符、OK 却缺 pan_deg、FAILED 的 error_code 不合格式 → 拒绝
    # END 的 OK 回报三个位置为 null → 接受
def test_handler_routes_ptz_results_apart_from_diagnostic():
    # schema HH-CAMERA-PTZ-RESULT-v1 → camera_ptz_service.handle_result；HH-ADDRESS-RESULT-v1 照旧走地址服务
def test_publish_failure_marks_failed():
    # 假 publisher 返回失败 → mark(..., "FAILED", "CAMERA_PTZ_DISPATCH_FAILED")
```

端到端用例放在 149 的测试文件里，用 147 测试的同一套假 MQTT：hello 带能力 → `dispatch_one` 发出的消息验签通过 → 模拟盒子回 OK → 行变 `OK`、位置入库。

- [ ] **Step 2: 跑用例，确认失败**

Run: `uv run --frozen pytest tests/test_camera_ptz_control.py -q`
Expected: FAIL

- [ ] **Step 3: 实现**

照 `sensor_diagnostic.py`、`sensor_diagnostic_service.py`、`sensor_diagnostic_repository.py` 的结构写。原因码前缀统一用 `CAMERA_PTZ_`。回报大小上限 2048 字节。`node` 从主题解析，并用 `control_topic` 校验。

- [ ] **Step 4: 跑用例，确认通过**

Run: `uv run --frozen pytest tests/test_camera_ptz_control.py tests/test_sensor_diagnostic.py tests/farm/test_camera_ptz_149_postgres.py -q`
Expected: PASS（试读原有用例不受影响）

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot/camera_ptz_control.py src/huahai_iot/camera_ptz_service.py src/huahai_iot_admin/camera_ptz_repository.py src/huahai_iot/config_control_service.py tests/test_camera_ptz_control.py tests/farm/test_camera_ptz_149_postgres.py
git commit -m "feat(control): 下发服务签名发调球机指令、收盒子回报"
```

### Task 4: 收图服务：预览图上传和 7 天清理

**Files:**
- Modify: `src/huahai_iot_farm/camera_intake_app.py`（加 `POST camera-previews`、`PUT camera-previews/{id}/content`；`lifespan` 里加每小时一次的清理）
- Modify: `src/huahai_iot_farm/camera_intake_repository.py`（加 `preview_begin`、`preview_target`、`preview_complete`、`preview_reject`、`preview_purge`）
- Test: `tests/farm/test_camera_intake_app.py`（加用例）

**Interfaces:**
- Consumes: 约定 A 的 `farm.camera_preview_*`；约定 C。
- Produces: `CameraIntakeRepository.preview_purge(limit: int) -> list[UUID]`；后台任务 `purge_previews_once(repository, root) -> int`，返回删掉的文件数。

- [ ] **Step 1: 写失败用例**（用这个文件现有的假仓库和签名辅助）

```python
def test_preview_begin_returns_grant_and_put_stores_file():
    # 签名 POST → UPLOAD + grant；PUT 正确 JPEG → 204，文件以 asset_id 命名、权限 0640，complete 被调一次
def test_preview_begin_rejects_unsigned_or_extra_field():
    # 无签名 → 401；多一个字段 → 422
def test_preview_sha_mismatch_voids():
    # 内容和 sha256 对不上 → 422，reject 被调，正式文件不存在
def test_purge_deletes_files_returned_by_db():
    # 假仓库 preview_purge 返回两个 asset_id → 两个文件被删（不存在的不报错），返回 2
```

- [ ] **Step 2: 跑用例，确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_intake_app.py -q`
Expected: FAIL（新用例）

- [ ] **Step 3: 实现**

路由照 `begin`/`content` 写，共用 `authenticate`、`receive_jpeg`、`require_free_space`，不调 `run_image_job`。

清理用 `asyncio` 后台任务：启动后先跑一次，以后每 3600 秒一次。每次调 `preview_purge(200)` 并删除返回的文件，删到返回空为止。出错只记一行警告（不写编号以外的内容），等下一轮再试。

- [ ] **Step 4: 跑用例，确认通过**

Run: `uv run --frozen pytest tests/farm/test_camera_intake_app.py tests/farm/test_camera_ptz_149_postgres.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_intake_app.py src/huahai_iot_farm/camera_intake_repository.py tests/farm/test_camera_intake_app.py
git commit -m "feat(camera): 收图服务接预览图，7 天后自动清理"
```

### Task 5: 后台：调整面板和照片墙“方向调整”分隔

**Files:**
- Create: `admin-web/src/fieldCameras/PtzPanel.tsx`
- Modify: `admin-web/src/fieldCameras/api.ts`（类型和请求：`ptz(body, commandId)`、`ptzGet(requestId)`；`CameraView` 加 `ptz_adjust`、`adjusted_at`；`photos` 返回 `adjustments`；`ERROR_TEXT` 加 Task 2 的原因码和约定 B 的盒子错误码）
- Modify: `admin-web/src/fieldCameras/FieldCameras.tsx`（照片墙每个球机视角卡片下加“调整”按钮，只在 `canEdit && section.can_edit && view.ptz_adjust` 时显示；`ViewHistory` 插分隔线）
- Modify: `admin-web/src/fieldCameras/CameraForms.tsx`（“视角”列表里有 `adjusted_at` 的显示“方向最后调整：MM-DD HH:MM”）
- Modify: `admin-web/src/fieldCameras/fieldCameras.css`
- Test: `admin-web/src/fieldCameras/PtzPanel.test.tsx`；`FieldCameras.test.tsx` 加用例

**Interfaces:**
- Consumes: Task 2 的两个接口和字段。

- [ ] **Step 1: 写失败用例**

```tsx
it('打开面板先发 GOTO，回来后显示预览和“12:31 拍”', ...)
it('等结果时方向键都是灰的，显示“球机转动中…”', ...)
it('点“左”发 STEP LEFT SMALL；切到“大”后发 LARGE', ...)
it('“存为预置位 2”成功后提示已保存并刷新区块', ...)
it('关闭面板发 END', ...)
it('ptz_adjust=OFFLINE 时按钮灰掉并写“盒子离线”；UNSUPPORTED 写“盒子程序还不支持调整”；OCCUPIED 写“<ptz_occupied_by>正在调整”', ...)
it('这台盒子的拍照钟点 10 分钟内就到时，面板写“HH:00 要整点拍照，没存的挪动会被冲掉”', ...)
it('视角列表里调整过的视角显示“方向最后调整：12-20 14:05”', ...)
it('回报 BUSY_ROUND 显示“正在整点拍照，过几分钟再试”', ...)
it('照片历史里在调整后的第一张照片前插“方向调整 12-20 14:05”，点开看到调整人和前后位置', ...)
```

- [ ] **Step 2: 跑用例，确认失败**

Run: `cd admin-web && npx vitest run src/fieldCameras`
Expected: FAIL

- [ ] **Step 3: 实现**

面板布局照设计稿 §5.1 的草图，用项目现有的 `Dialog`、`Button` 组件。

指令编号的处理：每条指令一个新编号；网络失败时，用同一个编号重试。

轮询：每 2 秒查一次，最多 45 次（90 秒）。状态 `OK` 后再等预览图，最多 15 次。超时后显示“没等到球机回话，请再试一次”。

预览图用现有的 `useMedia` 取。

分隔线：历史照片是新的在前。当相邻两张照片的 `view_id` 不同、且较新那张属于 `adjustments` 里的版本时，在两张之间插分隔线。如果最新版本调整过但还没有照片，就把分隔线放在最上面。

整点提醒：用区块里这台盒子的 `schedule.capture_hours`，按北京时间算出下一个拍照钟点，10 分钟内就显示提醒。

界面上不放说明文字，只放按钮和状态。

- [ ] **Step 4: 跑用例和类型检查，确认通过**

Run: `cd admin-web && npx vitest run src/fieldCameras && npm run typecheck`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add admin-web/src/fieldCameras/PtzPanel.tsx admin-web/src/fieldCameras/PtzPanel.test.tsx admin-web/src/fieldCameras/api.ts admin-web/src/fieldCameras/FieldCameras.tsx admin-web/src/fieldCameras/FieldCameras.test.tsx admin-web/src/fieldCameras/CameraForms.tsx admin-web/src/fieldCameras/fieldCameras.css
git commit -m "feat(admin): 球机视角调整面板，照片历史标出方向调整"
```

### Task 6: 联调验收、部署说明、文档登记

**Files:**
- Modify: `docs/DEPLOYMENT.md`（摄像头一章后面加一节：执行 149 和回退、下发服务开关 `HUAI_CAMERA_PTZ_ENABLED`、收图服务新接口在 nginx 里的放行。只写步骤，不执行）
- Modify: `docs/README.md`（登记设计稿、本计划、验收记录）
- Create: `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_ACCEPTANCE_20261220.md`
- Modify: `plan.md`（摄像头一节加一行进度）

- [ ] **Step 1: 本机联调**

在本机测试库上起农事接口、收图服务和 admin-web 开发服务，用一个模拟盒子脚本完成一轮（放在 scratchpad，不提交）：
1. 发 hello，带 `camera_ptz_v1`；
2. 收指令并验签；
3. 上传一张测试 JPEG 作为预览；
4. 回 OK。

在后台走完一遍：打开面板 → 左移 → 拉近 → 存为预置位 → 关闭。截图三张：面板有预览图、存好后视角列表显示“方向最后调整”、照片历史里有分隔线。

- [ ] **Step 2: 跑相关测试和全量**

Run: `uv run --frozen pytest tests/farm -q` 和 `uv run --frozen --all-extras pytest -q`（失败项对照 `scripts/ci/known_failures.txt`），再跑 `cd admin-web && npx vitest run && npm run typecheck`。
Expected: 除 known_failures 外全部通过。

- [ ] **Step 3: 写验收记录和部署说明、登记文档**

验收记录写这几样：
- 每个任务的提交；
- 测试输出摘要和截图位置；
- “盒子模拟器”覆盖了哪些情况，没覆盖什么（真盒子、真球机、俯仰和变倍的单位，都留给盒子计划）；
- 上线顺序：迁移 149 → 发布农事接口和收图服务 → 开下发开关 → 盒子程序到位后才能真正用。

- [ ] **Step 4: 提交**

```bash
git add docs/DEPLOYMENT.md docs/README.md docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_ACCEPTANCE_20261220.md plan.md
git commit -m "docs(camera): 调球机平台部分验收记录、部署步骤和文档登记"
```

---

## 后续（不在本计划）

- 盒子程序计划（1B 合入 main 后写）：
  - 先用 Thonny 脚本实测俯仰、变倍的单位、正负方向和上下限，定下步子换算（设计稿 §5.7 第 2 步）；
  - 主程序白名单加 `CAMERA_PTZ`，hello 声明 `camera_ptz_v1`；
  - 相机模块加“调整”状态，按约定 B、C 实现，整点拍照时回 `BUSY_ROUND`，继电器供电的回 `RELAY_POWERED`；
  - 经平台远程给盒子装新程序（要用户批准）。
- 给相机对时（相机自带水印上的日期是 2000-01-01），单独做。
