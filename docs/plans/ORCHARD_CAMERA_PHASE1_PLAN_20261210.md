# 龙眼果园摄像头 第 1 期（平台收照片）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** 平台这边能接住盒子传来的摄像头照片：登记相机、视角、样本树和拍照计划；盒子用签名领上传单、传照片、取相机清单；照片按“基地 → 地块 → 相机 → 视角 → 时间”入库并生成缩略图；平台按拍照计划生成轮次、显示缺图；电脑后台基地页能看照片墙和登记。

**Architecture:** 新开独立小服务“摄像头收图”（FastAPI，独立系统账号、独立数据库账号、只读一个“上传专用钥匙”目录、只写摄像头照片目录），数据库账号只能调 5 个 SECURITY DEFINER 收图函数。登记和看图走现有农事接口（`huahai_iot_farm/api.py`），按地块判权限。轮次由新例行任务 `camera-routine` 生成；“缺图、相机掉线”都在读取时算出来，不另存状态。盒子程序本期不做（见末尾“后续几期”）。

**Tech Stack:** PostgreSQL（迁移 120–122）、Python 3（FastAPI、psycopg3、Pillow，均已有）、admin-web（React 19 + Vite + Vitest）。不加新依赖。

**Spec:** `docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md`（用户 2026-12-10 批准）。本期实现其 §5.1、§5.3（不含原图到期清理）、§5.9、§5.10 的照片部分、§5.8 的电脑后台“摄像头”分区（不含 AI 结论、物候、预警）、§5.12 里属于平台的部分。执行的人两份都要读。

## Global Constraints

- **用户定的（照做）：** 这片园 10 亩全是龙眼，系统里 1 块地；4 台相机 = 3 台枪机 + 1 台球机，接 1 台 ED2；白天 7:00–17:00 每 2 小时一轮（7、9、11、13、15、17 点）；交给 AI 的是 11:00 和 15:00 两轮（本期只记在拍照计划和轮次上，不调 AI）；夜间时段默认 19:00–06:00；原图按 §5.3 规则保存（本期一张都不删）。
- **盒子里不放任何云端密钥。** 盒子只用“上传专用钥匙” = `HMAC-SHA256(设备钥匙原始 32 字节, b"camera-upload")`。平台这边只有收图服务能读上传专用钥匙；农事接口和下载配置服务都拿不到。
- **相机密码不进平台**：数据库、仓库、日志、接口返回里都不能出现。
- 照片只追加：`farm.camera_photos`、`farm.camera_views`、`farm.camera_rounds`、`farm.camera_round_failures` 挂 `farm.reject_history_mutation()`，产品里没有改和删的入口。
- 单张照片 ≤ 3,000,000 字节；一次领上传单 ≤ 20 张、上报失败 ≤ 20 条；上传通行证 10 分钟有效、只能用一次；签名时间差超过 5 分钟拒绝；缩略图长边 640；相机编号 1–4；同一相机、同一拍摄时间、同一 sha256 重复来领，返回原来那张。
- 轮次“没收到”：预定时间过 3 小时仍 0 张；相机“掉线”：最近 2 个已过 3 小时的轮次里这台相机都没有照片。两者都在读取时算，不写库。
- 不改历史契约登记的对象（`farm.can_read_unit`、`farm.company()`、`farm.reject_history_mutation()`、`farm.collection_*` 等，清单见 `farm.history_projection_contract`）。每条迁移执行前后 `SELECT farm._history_contract_ok(), farm._history_contract_hash()` 结果必须相同。
- 设计稿写“第 0 步（ED2 实物验证）先于一切开发”。本期只做平台，第 0 步的结果（网口和 WiFi 同时用，还是走网线上网）不影响平台收图接口；用户 2026-12-16 已同意先做平台。
- 两个仓库是公开的：提交、测试数据、文档里不能有密码、密钥、令牌、真实手机号、真实人名、真实公司名。测试公司名用“示例果园”，盒子编号用 `test-node-01` 这类。
- 只在本机做：不推送、不部署、不连生产。整件事是 **L2**（迁移、`deploy/`、设备通道、新数据库账号）：推送、合并、执行迁移、建账号、改 nginx、发布各要用户单独同意。
- 分支：开发接着在 `claude/orchard-camera-design-20261210` 上做（2026-12-16 已合入 main `1296a40`），工作区 `../huahai-iot-platform-orchard-camera-20261210`。文中写的旧文件行号以合入后的实际代码为准。“设备管理整理”会话（`claude/device-redesign-20261216`，未合并）同时在改 `FarmFieldRegistry.tsx`、`api.py`、路由表和部署文档：本期对这些文件只做最小改动，摄像头分区做成独立组件，以后挪到它新做的基地页时只换挂载点。
- 迁移编号 120–122（已为摄像头预留；main 已到 132，设备管理整理占 133。生产上会在 132 之后才执行 120–122，所以三条迁移都不能依赖、也不能破坏 130–133）：动手前执行 `git fetch origin && git ls-tree --name-only origin/main sql/baseline/next/ | tail -3`，被占就顺延并全文替换。写法照 101、102、116；回退放 `rollback/NNN_*_down.sql`。改 `media_assets_upload_purpose_check` 时**逐字保留 102 里的九个值**再加三个。
- 本机测试库：专用容器 `HUAI_TEST_PG_NAME=huahai-orchard-cam-pg16 HUAI_TEST_PG_PORT=55960 scripts/dev/live_test_db.sh up`，脚本会停在 `next/024`，之后按 `docs/plans/AI_BILLING_PHASE1_PLAN_20261208.md`“验证记录 · Task 12”的流程以属主身份手工执行 `next/025 … 132`（跳过 120–122）、克隆审计库、手写 `.local/farm-dev/*-dsn`（目录 700、文件 600，不进 git）。**审计库要在执行 121（建新角色）之前克隆**。绝不使用别的会话的容器和端口（55801、55891、55911–55920、55941、55942）。
- **不要过度测试**：每个任务只写证明主流程和权限安全的少量用例，只跑相关文件；`tests/farm` 全量只在 Task 10 跑一次（对照 `scripts/ci/known_failures.txt`）。
- Python 测试命令：`uv run --frozen pytest <文件> -q`。admin-web：`cd admin-web && npx vitest run <目录> && npm run typecheck`。
- 禁止 `git stash`、`git add -A`。提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **盒子时钟没对上**（开机还没对到网络时间，或差了 6 分钟）：领上传单返回 401 `SIGNATURE_EXPIRED`，库里什么都不写；照片留在盒子卡里等下次。（Task 4 用例）
2. **盒子重启后把同一张照片再领一次**：已传完的回 `DONE`，传了一半的发新通行证、同一个上传编号；`camera_photos` 不出现第二行。（Task 2、Task 4 用例）
3. **传到一半断网，或传来的内容和声明的 sha256 对不上**：这次上传作废、临时文件删掉、正式文件不出现；盒子再领时给新的上传编号。（Task 4 用例）
4. **别的公司的人、或看不到这块地的成员，拿着照片编号直接走通用下载接口**：一律 404。（Task 6 用例）
5. **相机已在后台标“已拆”、或盒子被吊销后还在传**：照片被拒（`UNKNOWN_CAMERA` / 403），不悄悄入库。（Task 2 用例）

---

## 约定（各任务共用）

### A. 表

迁移 120（登记）：

| 表 | 列（要点） | 约束 / 授权给 `huahai_farm_runtime` |
|---|---|---|
| `farm.cameras` | `camera_id` uuid PK；`organization_id`；`station_id`；`gateway_id`（→ `iot.gateways`）；`slot_no` smallint 1–4；`kind` `BULLET`/`PTZ`；`model` ≤64 字；`lan_address` inet；`status` `ACTIVE`/`REMOVED`；`activated_at`；`removed_at`；`version` bigint；`created_by`、`updated_by`；`created_at`、`updated_at` | 部分唯一 `(gateway_id, slot_no) WHERE status='ACTIVE'`；触发器核对盒子所在基地 = `station_id`；`(organization_id, station_id)` → `iot.stations`。SELECT、INSERT、UPDATE(`model, lan_address, status, removed_at, version, updated_by, updated_at`) |
| `farm.camera_views`（每行是一个版本） | `view_id` uuid PK；`organization_id`；`camera_id`；`preset_no` smallint（枪机为空，球机 1–300）；`unit_id`；`purpose` `PANORAMA`/`TREE`；`sample_tree_id`；`name` ≤40 字；`active` bool；`created_by`；`created_at` | CHECK `(purpose='TREE') = (sample_tree_id IS NOT NULL)`；触发器核对：单元是 FIELD 且和相机同基地、样本树属于同一单元、`preset_no IS NULL` ⇔ 相机是枪机；只追加。SELECT、INSERT |
| `farm.sample_trees` | `tree_id` uuid PK；`organization_id`；`unit_id`；`code`（`^S[0-9]{2,3}$`）；`name` ≤40；`note` ≤200；`location_asset_id`；`status` `ACTIVE`/`INACTIVE`；`version`；`created_by`、`updated_by`；时间 | 唯一 `(unit_id, code)`；触发器核对单元是 FIELD；`(organization_id, location_asset_id)` → `farm.media_assets`。SELECT、INSERT、UPDATE(`name, note, location_asset_id, status, version, updated_by, updated_at`) |
| `farm.camera_schedules` | `gateway_id` PK；`organization_id`；`capture_hours` smallint[] 默认 `{7,9,11,13,15,17}`；`ai_hours` 默认 `{11,15}`；`night_start` time 默认 `19:00`；`night_end` 默认 `06:00`；`version`；`updated_by`；`updated_at` | CHECK：小时都在 0–23、`capture_hours` 1–12 个、`ai_hours <@ capture_hours`。SELECT、INSERT、UPDATE(除 `gateway_id`、`organization_id` 外各列) |

- “视角现在是什么”= 同一 `(camera_id, preset_no)` 里 `created_at` 最新的一行（同时间按 `view_id`）；`active=false` 表示这个视角停用。
- 四张表都照 101 的行级安全：`company_boundary`，`FORCE ROW LEVEL SECURITY`，属主 `huahai_owner`，`REVOKE ALL … FROM PUBLIC`。
- `media_assets_upload_purpose_check` 加 `'CAMERA_PHOTO'`、`'CAMERA_THUMB'`、`'SAMPLE_TREE_PHOTO'`。
- 函数 `farm.camera_station_gateways(p_station uuid) RETURNS TABLE(gateway_id uuid, gateway_code text, display_name text, auth_status text)`：SECURITY DEFINER、`search_path pg_catalog`、属主 `huahai_owner`，只返回 `farm.company()` 名下这个基地的盒子；EXECUTE 只给 `huahai_farm_runtime`。

迁移 121（收图）：

| 表 | 列（要点） | 约束 / 授权 |
|---|---|---|
| `farm.camera_rounds` | `round_id`；`organization_id`；`gateway_id`；`scheduled_at`（整点）；`ai_round` bool；`expected_views` jsonb（`[{"camera_id","preset_no","view_id","unit_id"}]`）；`created_at` | 唯一 `(gateway_id, scheduled_at)`；只追加。runtime SELECT |
| `farm.camera_round_failures` | `failure_id`；`organization_id`；`round_id`；`camera_id`（可空）；`preset_no`（可空）；`reason` `UNREACHABLE`/`AUTH_FAILED`/`TIMEOUT`/`CARD_FULL`；`reported_at` | 唯一 `(round_id, coalesce(camera_id,…), coalesce(preset_no,-1), reason)`；只追加。runtime SELECT |
| `farm.camera_uploads` | `upload_id`；`organization_id`；`gateway_id`；`camera_id`；`view_id`；`round_id`（夜间为空）；`kind` `DAY_ROUND`/`INTRUSION`；`captured_at`；`sha256`；`byte_size`；`asset_id`；`thumb_asset_id`；`grant_hash`；`grant_expires_at`；`used_at`；`state` `PENDING`/`DONE`/`FAILED`；`created_at` | 部分唯一 `(camera_id, captured_at, sha256) WHERE state<>'FAILED'`。不授给 runtime |
| `farm.camera_upload_nonces` | `gateway_id`；`nonce`；`seen_at` | PK `(gateway_id, nonce)`。不授给 runtime |
| `farm.camera_photos` | `photo_id`；`organization_id`；`gateway_id`；`camera_id`；`view_id`；`unit_id`；`round_id`；`kind`；`captured_at`（盒子时间）；`received_at`（平台时间）；`asset_id`；`thumb_asset_id`（可空）；`sha256`；`width`；`height` | 唯一 `asset_id`；只追加。runtime SELECT |

- 新角色 `huahai_camera_intake`：NOLOGIN NOINHERIT NOBYPASSRLS（照 `110_billing_core.sql:31-45` 的写法，已存在但属性不对就报错），只得 `farm` 的 USAGE 和下面 5 个函数的 EXECUTE。登录账号 `huahai_camera_intake_login` 由 `scripts/provision_sensor_database_login.py` 建（Task 8）。
- 收图函数（全部 SECURITY DEFINER、`search_path pg_catalog`、属主 `huahai_owner`、出错 `RAISE EXCEPTION 'HUAI_REASON:<码>'`）：

| 函数 | 做什么 |
|---|---|
| `farm.camera_intake_plan(p_node text, p_nonce text) RETURNS jsonb` | 记随机数；核对盒子在用；返回相机清单（约定 C） |
| `farm.camera_intake_begin(p_node text, p_nonce text, p_items jsonb, p_failures jsonb, p_grant_hashes text[]) RETURNS jsonb` | 记随机数；逐张核对、建 `media_assets`（`PENDING`，用途 `CAMERA_PHOTO`，上传人 = 该公司 `farm.runtime_task_actors` 里的系统任务身份，没有就报 `NOT_READY`）和 `camera_uploads`；记失败；返回每张的状态 |
| `farm.camera_intake_target(p_node text, p_upload_id uuid, p_grant_hash text) RETURNS jsonb` | 通行证有效（`PENDING`、哈希相同、未过期、`used_at` 为空）就写 `used_at` 并返回 `{"asset_id","thumb_asset_id","byte_size","sha256"}`，否则 `GRANT_INVALID` |
| `farm.camera_intake_complete(p_node text, p_upload_id uuid, p_width int, p_height int, p_thumb_sha256 text, p_thumb_bytes bigint) RETURNS jsonb` | 原图 `VERIFIED`；有缩略图就建 `CAMERA_THUMB` 资产行；写 `camera_photos`；上传 `DONE`；返回 `{"photo_id"}` |
| `farm.camera_intake_reject(p_node text, p_upload_id uuid, p_grant_hash text, p_reason text) RETURNS void` | 通行证哈希相同才作废；上传和资产都改 `FAILED` |

- 内部函数 `farm.camera_round_ensure(p_gateway uuid, p_scheduled_at timestamptz) RETURNS uuid`：没有就建轮次（`ai_round` = 那个小时在 `ai_hours` 里；`expected_views` = 轮次整点 `scheduled_at` 那一刻在用的相机、那一刻生效且启用的视角），有就返回原来的；那一刻一个视角都没有时不建、返回 NULL（收图函数有照片时仍建）。收图函数内部调用；EXECUTE 另授给 `huahai_farm_runtime`，此时要求 `farm.company()` 等于盒子所属公司。
- `p_node` = `iot.gateways.node_id`（不是 `gateway_code`，两者可以不同）；照片 `view_id` = 拍摄那一刻的视角版本；收到 / 缺少按 (`camera_id`, `preset_no`) 对，不按 `view_id`；121 的函数 search_path 为 `pg_catalog, pg_temp`。
- “盒子在用”：`iot.gateways.auth_status='ACTIVE'`、基地和公司都 `ACTIVE`、这台盒子至少有 1 台 `ACTIVE` 相机。否则 `GATEWAY_NOT_IN_SERVICE`。
- 随机数：`^[A-Za-z0-9_-]{16,64}$`，同一盒子用过就 `NONCE_REPLAYED`；每次写入时顺手删 1 小时前的行。
- 单张核对（不过就在返回里标 `REJECTED` + 原因，其余照常）：相机编号对应这台盒子的 `ACTIVE` 相机（否则 `UNKNOWN_CAMERA`）；球机必须有预置位、枪机必须没有，且拍摄那一刻生效的视角版本启用（那一刻还没有版本就取最早一版；否则 `UNKNOWN_VIEW`）；`captured_at` 早于相机 `activated_at` → `UNKNOWN_CAMERA`；`byte_size` 1–3,000,000（否则 `TOO_LARGE`）；`sha256` 64 位小写十六进制；`captured_at` 在 [现在−7 天, 现在+5 分钟]（否则 `BAD_TIME`）；`DAY_ROUND` 要 `round_at` 是北京时间整点、`captured_at` 在 [`round_at`−5 分钟, `round_at`+1 小时]（否则 `BAD_ROUND`）；`INTRUSION` 的 `round_at` 必须为空。
- 重复：同 `(camera_id, captured_at, sha256)` 已有 `DONE` → 返回 `DONE`；已有 `PENDING` → 换新通行证（更新 `grant_hash`、`grant_expires_at`，清 `used_at`）返回 `UPLOAD`、同一 `upload_id`；只有 `FAILED` → 新建。

### B. 签名（盒子 → 收图服务）

- 钥匙：`derive_upload_key(control_key) = hmac.new(control_key, b"camera-upload", hashlib.sha256).digest()`；平台存成 64 位小写十六进制文本 `<HUAI_CAMERA_INTAKE_KEY_DIRECTORY>/<node>.key`（格式和权限同 `FileControlKeyVault` 要求）。
- 待签内容（ASCII，`\n` 连接，无结尾换行）：`HH-CAMERA-UPLOAD-v1`、HTTP 方法（大写）、路径（不含域名和查询串）、node、`signed_at_ms`、`nonce`、`body_sha256`（请求体原始字节的 sha256 小写十六进制；GET 用空串的 sha256）。
- 请求头：`X-HH-Signed-At`（毫秒）、`X-HH-Nonce`、`X-HH-Signature`（HMAC-SHA256 小写十六进制）。`|现在−signed_at| > 300000` → `SIGNATURE_EXPIRED`；签名不对 → `BAD_SIGNATURE`；随机数格式不对 → `BAD_NONCE`。比较用 `hmac.compare_digest`。
- 传文件（PUT）不签名，只认 `Authorization: Bearer <通行证>`（`secrets.token_urlsafe(32)`，库里只存 sha256）。

### C. 收图服务接口（路径前缀 `/api/iot/control/v1/devices/{node}`，node 符合 `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$`）

`GET …/camera-plan`（签名）→ 200：

```json
{"plan_version": "<sha256 十六进制>", "timezone": "Asia/Shanghai",
 "schedule": {"capture_hours": [7,9,11,13,15,17], "ai_hours": [11,15], "night_start": "19:00", "night_end": "06:00"},
 "cameras": [{"slot_no": 1, "kind": "BULLET", "lan_address": "192.168.1.101", "presets": []},
             {"slot_no": 4, "kind": "PTZ", "lan_address": "192.168.1.105", "presets": [1,2,3,4,5,6,7,8,9,10]}]}
```

没有启用视角的相机不进清单（都没有时 `cameras` 是空数组）。`presets` = 这台相机现行且启用的视角的预置位，升序。`plan_version` = 上面除它以外内容的规范 JSON（键排序、无空格）的 sha256。

`POST …/camera-uploads`（签名，请求体 ≤ 64KB）：

```json
{"items": [{"camera_no": 1, "preset": null, "kind": "DAY_ROUND", "round_at": "2026-12-11T09:00:00+08:00",
            "captured_at": "2026-12-11T09:00:41+08:00", "byte_size": 512345, "sha256": "…"}],
 "failures": [{"camera_no": 2, "preset": null, "round_at": "2026-12-11T09:00:00+08:00", "reason": "TIMEOUT"}]}
```

→ 200 `{"items": [{"state": "UPLOAD", "upload_id": "…", "grant": "…", "expires_at": "…"} | {"state": "DONE", "upload_id": "…"} | {"state": "REJECTED", "reason": "UNKNOWN_CAMERA"}], "failures_recorded": 1}`，`items` 顺序和请求一致。

`PUT …/camera-uploads/{upload_id}/content`（`Authorization: Bearer`，`Content-Type: image/jpeg`，≤ 3,000,000 字节）→ 204。

| 情况 | HTTP | `reason_code` |
|---|---|---|
| 签名缺失、不对、过期、随机数重复 | 401 | `BAD_SIGNATURE` / `SIGNATURE_EXPIRED` / `BAD_NONCE` / `NONCE_REPLAYED` |
| 没有这台盒子的钥匙文件、盒子不在用 | 403 | `GATEWAY_NOT_IN_SERVICE` |
| 公司还没有系统任务身份 / 数据库连不上、照片盘剩余不到 10 GB、收一张图超过 10 分钟 | 503 | `NOT_READY` / `UNAVAILABLE` |
| 请求体格式不对、超过 20 条 | 422 | `VALIDATION_FAILED` |
| 通行证无效、过期、用过 | 401 | `GRANT_INVALID` |
| 内容超长 / 和声明大小或 sha256 不符 / 不是 JPEG / PIL 打不开 / 超过 4000 万像素 | 413 / 422 | `TOO_LARGE` / `SIZE_MISMATCH` / `SHA256_MISMATCH` / `NOT_JPEG` |

错误体 `{"error": {"reason_code": "…"}}`，不回显请求内容、钥匙、通行证。

盒子的重试规则（`scripts/camera_box_simulator.py` 照做）：
- 每次请求（含重试）都用新的随机数和新的签名时间。
- 领单返回 `REJECTED`：记日志后丢弃这张，不再重试。
- 传图返回内容类 422（`SIZE_MISMATCH` / `SHA256_MISMATCH` / `NOT_JPEG`）或 413：同一张最多重试 3 次，之后丢弃，不能挡住后面的照片。
- 整批 422 `VALIDATION_FAILED`：拆成单条逐条发，仍 422 的那条丢弃。
- 401 `GRANT_INVALID`：重新领单；401 `SIGNATURE_EXPIRED`：对时后重发；401 `BAD_NONCE` / `NONCE_REPLAYED`：换随机数重发。
- 401 `BAD_SIGNATURE`、403、408、429、所有 5xx、网络错误，以及没有 `reason_code` 的其他回答（nginx 自己回的）：照片留着，按退避间隔再来，不能当成拒绝丢掉。
- 清单里 `cameras` 是 `[]`：什么都不拍。
- 盒子没对上网络时间就不拍、不上报（时间错了会写进改不回来的表）。
- 抓图后先核对 JPEG 结尾完整，不完整当场重抓。

### D. 农事接口（前缀 `/api/iot/farm/v1/organizations/{organization_id}`，`unit_id` 必须是本人能看到的 FIELD 单元，否则 404 / 422）

| 方法 路径 | 权限 | 说明 |
|---|---|---|
| `GET /units/{unit_id}/cameras` | `structure.unit.read` | 摄像头分区（下） |
| `GET /units/{unit_id}/camera-photos?camera_id=&preset_no=&before=&limit=` | `structure.unit.read` | 一个视角的历史照片，按 `captured_at` 倒序，`limit` ≤ 60，`before` 是上一页返回的 `next_before`，字符串“拍摄时间\|照片编号”，原样传回 |
| `POST /units/{unit_id}/cameras` | `structure.unit.update` | 登记相机 `{client_command_id, gateway_id, slot_no, kind, model, lan_address}` |
| `PUT /units/{unit_id}/cameras/{camera_id}` | `structure.unit.update` | 改 `{client_command_id, expected_version, model, lan_address, status}`；`status='REMOVED'` = 拆除 |
| `POST /units/{unit_id}/camera-views` | `structure.unit.update` | 加一个版本 `{client_command_id, camera_id, preset_no, purpose, sample_tree_id, name, active}`，`unit_id` 取路径里的 |
| `POST /units/{unit_id}/sample-trees` | `structure.unit.update` | `{client_command_id, code, name, note, location_asset_id}` |
| `PUT /units/{unit_id}/sample-trees/{tree_id}` | `structure.unit.update` | `{client_command_id, expected_version, name, note, location_asset_id, status}` |
| `PUT /units/{unit_id}/camera-boxes/{gateway_id}/schedule` | `structure.unit.update` | `{client_command_id, expected_version, capture_hours, ai_hours, night_start, night_end}`；没有行时 `expected_version` 传 0 |

`gateway_id` 必须在 `farm.camera_station_gateways(这块地的基地)` 里。`GET /units/{unit_id}/cameras` 返回：

```json
{"unit": {"unit_id": "…", "name": "龙眼园", "station_id": "…"},
 "can_edit": true,
 "boxes": [{"gateway_id": "…", "name": "中间杆盒子", "auth_status": "ACTIVE",
            "schedule": {"capture_hours": [7,9,11,13,15,17], "ai_hours": [11,15], "night_start": "19:00", "night_end": "06:00", "version": 1},
            "cameras": [{"camera_id": "…", "slot_no": 1, "kind": "BULLET", "model": "…", "lan_address": "192.168.1.101",
                         "status": "ACTIVE", "version": 1, "last_photo_at": "…", "offline": false}],
            "rounds_today": [{"scheduled_at": "2026-12-11T09:00:00+08:00", "ai_round": false, "expected": 13, "received": 12,
                              "state": "PARTIAL", "missing": [{"camera_no": 2, "preset_no": null, "reason": "TIMEOUT"}]}]}],
 "views": [{"view_id": "…", "camera_id": "…", "camera_no": 4, "preset_no": 3, "purpose": "TREE", "sample_tree_id": "…",
            "name": "S03 特写", "active": true,
            "latest": {"photo_id": "…", "captured_at": "…", "asset_id": "…", "thumb_asset_id": "…"}}],
 "sample_trees": [{"tree_id": "…", "code": "S03", "name": "…", "note": "", "location_asset_id": null, "status": "ACTIVE", "version": 1}]}
```

- `boxes` = 这块地所在基地的全部盒子（登记要选盒子）；`views` 只列现行版本对着这块地的。
- 轮次 `state`：`WAITING`（没过 3 小时且没收齐）、`COMPLETE`（收齐）、`PARTIAL`（过 3 小时、收到一部分）、`NOT_RECEIVED`（过 3 小时、0 张）。`missing` = 应到视角里没照片的，原因取盒子上报的失败，没有上报就是 `null`。`rounds_today` 只给北京时间今天已到点的，应到 0 的轮次跳过。
- 看图：照片和缩略图走现有 `POST /media/{asset_id}/access-url` + `GET /media/{asset_id}/download`。`CAMERA_PHOTO` / `CAMERA_THUMB` 的看图权限 = 能看照片所属单元（`tx.resource("unit", unit_id)`）；文件从 `HUAI_FARM_CAMERA_STORAGE_ROOT` 读。`SAMPLE_TREE_PHOTO` 上传要 `structure.unit.update`，看图 = 能看样本树所属单元。

### E. 账号、目录、端口、环境变量

| 东西 | 值 |
|---|---|
| 收图服务系统账号 | `huahai-camera-intake`（组 `huahai-camera-intake`；`huahai-iot-admin` 加入这个组以便读照片） |
| 照片目录 | `HUAI_FARM_CAMERA_STORAGE_ROOT`，生产 `/data/huahai-camera/photos`，属主收图账号，目录 0750、文件 0640，原图文件名 `<asset_id>`、缩略图 `<thumb_asset_id>` |
| 上传专用钥匙目录 | `HUAI_CAMERA_INTAKE_KEY_DIRECTORY`，生产 `/var/lib/huahai-camera-intake/keys`，属主收图账号，目录 0700、文件 0600 |
| 数据库 | `HUAI_CAMERA_INTAKE_POSTGRES_DSN`（用户 `huahai_camera_intake_login`）、`HUAI_CAMERA_INTAKE_POSTGRES_PASSWORD_FILE` |
| 收图服务监听 | `127.0.0.1:8097`（中继机上） |
| 例行任务 | `camera-routine`，`--interval-seconds 300 --all-companies` |
| 缩略图 id | `camera_intake_begin` 建上传时用 `gen_random_uuid()` 一起定下，存在 `camera_uploads.thumb_asset_id`，由 `camera_intake_target` 返回给收图服务 |

---

## 文件一览

平台（新建）：
- `sql/baseline/next/120_orchard_camera_registry.sql`、`sql/baseline/next/121_orchard_camera_intake.sql`、`sql/baseline/next/122_camera_routine_scope.sql`，以及三份 `rollback/…_down.sql`
- `src/huahai_iot_farm/camera_signing.py` — 派生钥匙、待签内容、签名、验签
- `src/huahai_iot_farm/camera_images.py` — 流式收 JPEG、核对、缩略图
- `src/huahai_iot_farm/camera_intake_repository.py` — 调 5 个收图函数、原因码换 HTTP
- `src/huahai_iot_farm/camera_intake_app.py` — 收图服务（FastAPI 工厂）
- `src/huahai_iot_farm/camera_registry.py` — 登记写入
- `src/huahai_iot_farm/camera_section.py` — 分区读取、历史照片、轮次和掉线计算
- `src/huahai_iot_farm/camera_routine.py` — 生成轮次
- `scripts/camera_upload_key.py` — 装机时派生并安装上传专用钥匙（root 运行）
- `scripts/camera_box_simulator.py` — 本机模拟盒子（签名、领单、传图、上报失败）
- `deploy/farm/huahai-camera-intake.service.example`、`deploy/farm/camera-intake.env.example`、`deploy/farm/huahai-farm-camera-routine.service.example`、`deploy/farm/farm-camera-routine.env.example`
- `admin-web/src/fieldCameras/`：`api.ts`、`FieldCameras.tsx`、`CameraForms.tsx`、`fieldCameras.css`、`FieldCameras.test.tsx`
- 测试：`tests/farm/test_orchard_camera_120_postgres.py`、`test_orchard_camera_121_postgres.py`、`test_camera_signing.py`、`test_camera_upload_key.py`、`test_camera_intake_app.py`、`test_camera_intake_postgres.py`、`test_camera_registry_postgres.py`、`test_camera_section_postgres.py`、`test_camera_routine_postgres.py`
- `docs/plans/ORCHARD_CAMERA_PHASE1_ACCEPTANCE_20261210.md`

平台（修改）：
- `src/huahai_iot_farm/api.py`（注册 8 条农事路由；下载按用途选目录）、`permissions.py`（三条 POST 判 `structure.unit.update`）、`media.py`（三种用途的上传和看图分支）、`service.py` / `runtime.py`（`camera_storage_root`；`camera-routine` 分支）、`runtime_tasks.py`、`task_scopes.py`
- `scripts/provision_sensor_database_login.py`（加 `camera-intake` 一项）
- `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`、`deploy/farm/nginx-admin-relay-farm-vhost.conf.example`、`deploy/farm/nginx-farm-route-map.conf.example`、`deploy/farm/farm-api.env.example`、`deploy/farm/huahai-iot-admin-farm.conf.example`
- `docs/DEPLOYMENT.md`（新加一节，标“未部署”）
- `admin-web/src/places/BasePage.tsx`（基地页最后一段“摄像头”，用 `fieldCameras/BaseCameras.tsx` 选地块；原定挂在 `FarmFieldRegistry.tsx`，2026-12-16 用户决定改到基地页）、`src/huahai_iot_farm/bases.py`（基地加 `cameras`，地块加 `has_cameras`）

**可同时做的任务：** Task 1、3、9 互不依赖。Task 2 等 1；Task 4 等 2、3；Task 5 等 1；Task 6 等 2、5（同改 `api.py`、路由表）；Task 7 等 2、6（同改 `runtime.py`）；Task 8 等 3（只改部署文件和文档，名字按约定 E）；Task 10 最后。

---

### Task 1: 迁移 120（相机、视角、样本树、拍照计划）

**Files:**
- Create: `sql/baseline/next/120_orchard_camera_registry.sql`、`sql/baseline/next/rollback/120_orchard_camera_registry_down.sql`
- Test: `tests/farm/test_orchard_camera_120_postgres.py`

**Interfaces:**
- Produces: 约定 A 迁移 120 的四张表、触发器、用途值、`farm.camera_station_gateways(uuid)`。

- [ ] **Step 1: 写失败的测试**（照 `tests/farm/test_koi_monthly_102_postgres.py` 连库；属主账号建公司、基地、FIELD 单元、一台 `ACTIVE` 盒子、另一家公司）

```python
def test_runtime_registers_camera_view_and_tree(world):
    # 运行账号在本公司上下文：插 BULLET 相机 slot 1 成功；同盒子再插 ACTIVE slot 1 → UniqueViolation
    # 插样本树 S01；插 TREE 视角（sample_tree_id=S01）成功；TREE 视角不带样本树 → CheckViolation
    # 枪机视角带 preset_no=3 → 触发器报错；视角指向 POND 单元 → 触发器报错

def test_views_append_only_and_other_company_invisible(world):
    # UPDATE / DELETE farm.camera_views → 报错（reject_history_mutation）
    # 运行账号 DELETE FROM farm.cameras → InsufficientPrivilege
    # 另一家公司的相机行：本公司上下文 count 为 0；camera_station_gateways(别家基地) 返回空

def test_schedule_checks_and_purposes(world):
    # ai_hours={8} 而 capture_hours 不含 8 → CheckViolation；默认值 = {7,9,11,13,15,17} / {11,15} / 19:00 / 06:00
    # media_assets 插 'CAMERA_PHOTO'、'SAMPLE_TREE_PHOTO' 成功；'KOI_MONTHLY_REPORT' 仍成功
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_orchard_camera_120_postgres.py -q`
Expected: FAIL（表不存在）

- [ ] **Step 3: 写迁移和回退**

文件头照 101 写说明、依赖、“不在历史投影函数指纹契约内。可重复执行”、回退路径；开头 `SET LOCAL lock_timeout='5s'`、前置检查（`to_regclass('farm.media_assets')` 等）。触发器函数 SECURITY DEFINER、属主 `huahai_owner`、不授给任何人。回退：有任何数据就报错停下；删表和函数；`media_assets_upload_purpose_check` 恢复成 102 的九个值（有三种新用途的行就报错停下）。

- [ ] **Step 4: 套到本机库，跑测试确认通过**

Run: `psql "$(cat .local/farm-dev/owner-dsn)" -v ON_ERROR_STOP=1 -c "SELECT farm._history_contract_ok(), farm._history_contract_hash()" -f sql/baseline/next/120_orchard_camera_registry.sql -f sql/baseline/next/120_orchard_camera_registry.sql -c "SELECT farm._history_contract_ok(), farm._history_contract_hash()" && uv run --frozen pytest tests/farm/test_orchard_camera_120_postgres.py -q`
Expected: PASS；迁移连跑两遍不报错；前后两次契约结果相同。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/120_orchard_camera_registry.sql sql/baseline/next/rollback/120_orchard_camera_registry_down.sql tests/farm/test_orchard_camera_120_postgres.py
git commit -m "feat(camera): 相机、视角、样本树、拍照计划表（迁移 120）"
```

---

### Task 2: 迁移 121（收图表、收图账号、收图函数）

**Files:**
- Create: `sql/baseline/next/121_orchard_camera_intake.sql`、`sql/baseline/next/rollback/121_orchard_camera_intake_down.sql`
- Test: `tests/farm/test_orchard_camera_121_postgres.py`

**Interfaces:**
- Consumes: Task 1 的表。
- Produces: 约定 A 迁移 121 的表、`huahai_camera_intake` 角色、5 个收图函数、`farm.camera_round_ensure(uuid, timestamptz)`。

- [ ] **Step 1: 写失败的测试**（连库；测试里 `SET ROLE huahai_camera_intake` 调函数；场景：示例果园、盒子 `test-node-01`、枪机 slot 1、球机 slot 4 带 2 个预置位视角、系统任务身份已建）

```python
def test_begin_upload_complete_once(world):
    # begin 1 张枪机 DAY_ROUND（round_at=今天 09:00）→ state UPLOAD；轮次自动建，expected_views 3 个
    # target(错哈希) → GRANT_INVALID；target(对) 返回 asset_id；再 target 一次 → GRANT_INVALID（只能用一次）
    # complete → camera_photos 1 行、media_assets VERIFIED；同一 (相机, 拍摄时间, sha256) 再 begin → DONE、同一 upload_id

def test_rejections(world):
    # 同一随机数用两次 → NONCE_REPLAYED
    # 相机改成 REMOVED 后 begin → 该张 REJECTED/UNKNOWN_CAMERA；盒子 auth_status='REVOKED' → GATEWAY_NOT_IN_SERVICE
    # 球机不带 preset → UNKNOWN_VIEW；byte_size=3_000_001 → TOO_LARGE；round_at=09:30 → BAD_ROUND；21 张 → VALIDATION_FAILED

def test_failures_and_reject_and_privileges(world):
    # failures 里 slot 1 TIMEOUT、同一条再报一次 → 只 1 行
    # reject 后再 begin 同一张 → 新 upload_id
    # huahai_camera_intake 直接 SELECT farm.camera_photos → InsufficientPrivilege；huahai_farm_runtime 调 camera_intake_begin → 无权限
    # runtime 在本公司上下文调 camera_round_ensure(本公司盒子, 整点) 成功；对别家盒子 → 报错
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_orchard_camera_121_postgres.py -q`
Expected: FAIL（函数不存在）

- [ ] **Step 3: 写迁移和回退**

照约定 A。函数里所有表名写全（`farm.`、`iot.`）。`camera_intake_begin` 的 `p_grant_hashes` 长度必须等于 `p_items` 长度，否则 `VALIDATION_FAILED`；只给返回 `UPLOAD` 的那几张存哈希。角色照 110 的写法“没有就建、有但属性不对就报错”。回退：有任何照片或上传就报错停下；删函数、表；`DROP ROLE huahai_camera_intake`（先 `REVOKE`；登录账号存在就报错让人先删）。

- [ ] **Step 4: 克隆审计库后套到本机库，跑测试确认通过**

Run: 同 Task 1 Step 4，文件换成 121。
Expected: PASS；连跑两遍不报错；契约前后相同。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/121_orchard_camera_intake.sql sql/baseline/next/rollback/121_orchard_camera_intake_down.sql tests/farm/test_orchard_camera_121_postgres.py
git commit -m "feat(camera): 收图表、收图账号和收图函数（迁移 121）"
```

---

### Task 3: 签名、派生钥匙、装钥匙脚本

**Files:**
- Create: `src/huahai_iot_farm/camera_signing.py`、`scripts/camera_upload_key.py`
- Test: `tests/farm/test_camera_signing.py`、`tests/farm/test_camera_upload_key.py`

**Interfaces:**
- Produces（`camera_signing.py`）：
  - `UPLOAD_KEY_PURPOSE = b"camera-upload"`、`SIGNATURE_VERSION = "HH-CAMERA-UPLOAD-v1"`、`WINDOW_MS = 300_000`
  - `class SignatureError(Exception)`，属性 `code`：`BAD_SIGNATURE` / `SIGNATURE_EXPIRED` / `BAD_NONCE`
  - `derive_upload_key(control_key: bytes) -> bytes`（要求 32 字节）
  - `canonical(method: str, path: str, node: str, signed_at_ms: int, nonce: str, body_sha256: str) -> bytes`
  - `sign(key: bytes, method: str, path: str, node: str, signed_at_ms: int, nonce: str, body: bytes) -> str`
  - `verify(key: bytes, signature: str, method: str, path: str, node: str, signed_at_ms: int, nonce: str, body: bytes, *, now_ms: int) -> None`
- Produces（`scripts/camera_upload_key.py`）：`install_upload_key(control_dir: Path, camera_dir: Path, node: str, *, owner_uid: int | None = None) -> Path`；命令行 `python scripts/camera_upload_key.py --control-dir … --camera-dir … --owner huahai-camera-intake <node>`。读设备钥匙照 `gateway_onboarding_service.control_key` 的格式；写新文件照它的 `mkstemp` + `os.link`（不覆盖）+ `fchown` + 目录 fsync；文件已存在且内容相同算成功，不同就报错退出。

- [ ] **Step 1: 写失败的测试**

```python
def test_sign_and_verify_round_trip():
    key = derive_upload_key(bytes(range(32)))
    assert key == hmac.new(bytes(range(32)), b"camera-upload", hashlib.sha256).digest()
    s = sign(key, "POST", "/api/iot/control/v1/devices/test-node-01/camera-uploads", "test-node-01", 1_000_000, "n" * 16, b"{}")
    verify(key, s, "POST", "/api/iot/control/v1/devices/test-node-01/camera-uploads", "test-node-01", 1_000_000, "n" * 16, b"{}", now_ms=1_000_000 + 299_000)
    # 改 body / 路径 / 方法任一项 → SignatureError("BAD_SIGNATURE")；now_ms 差 300_001 → "SIGNATURE_EXPIRED"；nonce "短" → "BAD_NONCE"

def test_install_upload_key_derives_and_never_overwrites(tmp_path):
    # control/<node>.key 写 64 位十六进制；install 后 camera/<node>.key = derive 结果的十六进制、权限 0600
    # 再装一次 → 成功；把 camera 文件改成别的内容后再装 → 报错，文件内容不变
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_signing.py tests/farm/test_camera_upload_key.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现两个文件**（照上面的签名和约定 B）

- [ ] **Step 4: 跑测试确认通过**

Run: 同 Step 2
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_signing.py scripts/camera_upload_key.py tests/farm/test_camera_signing.py tests/farm/test_camera_upload_key.py
git commit -m "feat(camera): 上传签名和装机派生上传专用钥匙"
```

---

### Task 4: 摄像头收图服务

**Files:**
- Create: `src/huahai_iot_farm/camera_images.py`、`src/huahai_iot_farm/camera_intake_repository.py`、`src/huahai_iot_farm/camera_intake_app.py`
- Test: `tests/farm/test_camera_intake_app.py`（假仓库，不连库）、`tests/farm/test_camera_intake_postgres.py`（连库走通一张）

**Interfaces:**
- Consumes: Task 2 的 5 个函数；Task 3 的 `verify`、`SignatureError`；`huahai_iot.config_control_service.FileControlKeyVault`（读钥匙目录，格式相同）；`huahai_iot.runtime.postgres_connection_factory`；`koi_fish_photos.make_thumbnail`（只导入，不改）。
- Produces:
  - `camera_images.py`：`MAX_PHOTO_BYTES = 3_000_000`、`MAX_PIXELS = 40_000_000`；`class ImageRejected(Exception)`（`code`、`status`）；`async def receive_jpeg(chunks: AsyncIterator[bytes], root: Path, asset_id: UUID, *, byte_size: int, sha256: str) -> tuple[int, int]` 返回宽高；`def make_camera_thumb(root: Path, asset_id: UUID, thumb_id: UUID) -> dict | None`（调 `make_thumbnail` 后把文件改成 0640）。
  - `camera_intake_repository.py`：`class IntakeError(Exception)`（`status`、`code`）；`class CameraIntakeRepository(connect: Callable[[], psycopg.Connection])`（每次调用开一个连接、一个事务；测试传入“属主 DSN 连上后 `SET ROLE huahai_camera_intake`”的工厂），方法 `plan(node, nonce) -> dict`、`begin(node, nonce, items, failures, grant_hashes) -> dict`、`target(node, upload_id, grant_hash) -> dict`、`complete(node, upload_id, width, height, thumb_sha256, thumb_bytes) -> dict`、`reject(node, upload_id, grant_hash, reason) -> None`；`@classmethod from_environment(cls)`。`HUAI_REASON:<码>` 按约定 C 的表换成 `IntakeError`；连不上库 → 503 `UNAVAILABLE`。
  - `camera_intake_app.py`：`create_camera_intake_app(repository=None, *, key_vault=None, storage_root: Path | None = None, clock=time.time) -> FastAPI`，三条路由见约定 C；`FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`；启动时核对照片目录属主是本进程、权限不含其他人的位；uvicorn 工厂入口 `huahai_iot_farm.camera_intake_app:create_camera_intake_app`。

**做法要点：**
- 先读原始请求体（POST ≤ 64KB，超了 413），再验签；没有钥匙文件 → 403 `GATEWAY_NOT_IN_SERVICE`。
- `begin` 前为每张生成通行证 `secrets.token_urlsafe(32)`，只把 sha256 传给数据库；返回 `UPLOAD` 的那几张把明文通行证填进响应。
- PUT：`target` → `receive_jpeg`（临时文件 `xb` 打开、0640、边收边算 sha256、超过 `byte_size` 立刻停；收完核对大小、sha256、`\xff\xd8\xff` 开头、`PIL.Image.open().verify()` 和像素上限；`os.replace` 成 `<root>/<asset_id>`）→ `make_camera_thumb` → `complete`。收图或核对失败：删临时文件、带本次通行证的哈希调 `reject`、按 `ImageRejected` 回码。`complete` 失败不调 `reject`：盒子再领单得到 `DONE` 或同一编号，重传用回同一个文件。最多同时处理 2 张图，收一张总时长上限 600 秒。
- 日志只记 node、原因码、upload_id，不记通行证、签名、请求体。

- [ ] **Step 1: 写失败的测试**

```python
# test_camera_intake_app.py：假仓库记录调用；钥匙目录用 tmp_path（0700）放 test-node-01.key；照片目录 tmp_path/photos（0750）
def test_signed_begin_then_put_stores_photo_and_thumb(app, signer, jpeg_bytes):
    # 签名 POST 1 张 → 200，items[0].state=='UPLOAD'，仓库收到的 grant_hashes[0] == sha256(返回的 grant)
    # PUT 正确内容 → 204；photos/<asset_id> 和 photos/<thumb_id> 存在、权限 0640；仓库 complete 收到宽高

def test_clock_skew_and_replay_rejected(app, signer):
    # signed_at 早 6 分钟 → 401 SIGNATURE_EXPIRED，仓库 begin 没被调用
    # 没有钥匙文件的 node → 403 GATEWAY_NOT_IN_SERVICE

def test_bad_content_leaves_no_file(app, signer, jpeg_bytes):
    # PUT 的内容 sha256 不符 → 422 SHA256_MISMATCH；photos 目录里没有 <asset_id>、没有临时文件；仓库 reject 被调用
    # PUT 4_000_000 字节 → 413；错的 Bearer → 401 GRANT_INVALID

# test_camera_intake_postgres.py：真库 + TestClient + 真仓库（连接工厂 = 属主 DSN + SET ROLE huahai_camera_intake）
def test_end_to_end_one_photo_and_duplicate(scene):
    # begin → PUT → camera_photos 1 行；同一张再 begin → DONE；camera-plan 返回 slot 1 与 slot 4 的预置位 [1, 2]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_intake_app.py tests/farm/test_camera_intake_postgres.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现三个文件**（照上面的接口和做法要点）

- [ ] **Step 4: 跑测试确认通过**

Run: 同 Step 2
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_images.py src/huahai_iot_farm/camera_intake_repository.py src/huahai_iot_farm/camera_intake_app.py tests/farm/test_camera_intake_app.py tests/farm/test_camera_intake_postgres.py
git commit -m "feat(camera): 摄像头收图服务（领上传单、传照片、取相机清单）"
```

---

### Task 5: 农事接口——登记写入

**Files:**
- Create: `src/huahai_iot_farm/camera_registry.py`
- Modify: `src/huahai_iot_farm/api.py`（注册 6 条写路由，照 `api.py:789-797` 的 `run(...)` 写法）、`src/huahai_iot_farm/permissions.py`（`route_permission` 约 393–432 行：`POST …/units/{id}/(cameras|camera-views|sample-trees)` → `structure.unit.update`）、`src/huahai_iot_farm/media.py`（`TYPED_UPLOAD_PURPOSES` 加 `SAMPLE_TREE_PHOTO`；`require_upload` 对它要 `structure.unit.update`）、`deploy/farm/nginx-farm-route-map.conf.example`（第一张表加 6 行，照 173–176 行 field-profile 的写法）
- Test: `tests/farm/test_camera_registry_postgres.py`

**Interfaces:**
- Consumes: Task 1 的表和 `farm.camera_station_gateways`。
- Produces（都先 `tx.require("structure.unit.update")`、`tx.resource("unit", unit_id, lock=True)`、确认是 FIELD，写入用 `tx.command(...)`，有 `expected_version` 的版本不对回 `VERSION_CONFLICT`）：
  - `create_camera(tx, unit_id: UUID, body: dict) -> dict`、`update_camera(tx, unit_id: UUID, camera_id: UUID, body: dict) -> dict`
  - `add_view(tx, unit_id: UUID, body: dict) -> dict`
  - `create_tree(tx, unit_id: UUID, body: dict) -> dict`、`update_tree(tx, unit_id: UUID, tree_id: UUID, body: dict) -> dict`
  - `save_schedule(tx, unit_id: UUID, gateway_id: UUID, body: dict) -> dict`
  - 返回值都是写完后的那一行（字段名同约定 D 的分区里对应部分）。

**口径：**
- `gateway_id` 不在 `camera_station_gateways(这块地的基地)` 里 → 404。相机属于别的基地 → 404。
- `update_camera` 改成 `REMOVED` 时写 `removed_at`，之后不能改回 `ACTIVE`（422）。
- `add_view` 里的 `camera_id` 必须是本基地 `ACTIVE` 相机；`sample_tree_id` 必须是这块地的 `ACTIVE` 样本树。
- `save_schedule`：小时去重升序后存；`ai_hours` 不是 `capture_hours` 的子集 → 422。
- `location_asset_id` 必须是本公司、`VERIFIED`、用途 `SAMPLE_TREE_PHOTO`。

- [ ] **Step 1: 写失败的测试**（照 `tests/farm/test_field_profiles_postgres.py` 的 `people_scene` / `field_scene` 写法，走真 HTTP）

```python
def test_manager_registers_camera_view_tree_and_schedule(s):
    # 场长 POST cameras（slot 1 BULLET）→ 200；POST sample-trees S01 → 200；POST camera-views TREE→S01 → 200
    # PUT schedule capture_hours=[9,7,11] ai_hours=[11] expected_version=0 → 存成 [7,9,11]；再用 version 0 → 409 VERSION_CONFLICT

def test_permissions_and_scope(s):
    # 养殖员（无 structure.unit.update）POST cameras → 403；别家公司的盒子 id → 404
    # 对 POND 单元 POST cameras → 422；ai_hours 不在 capture_hours 里 → 422
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_registry_postgres.py tests/farm/test_alert_nginx_routes.py -q`
Expected: FAIL（路由不存在）

- [ ] **Step 3: 实现并注册路由、补权限分支和 nginx 路由表**

- [ ] **Step 4: 跑测试确认通过**

Run: 同 Step 2（`test_alert_nginx_routes.py` 会核对每条农事路由都在 nginx 路由表里）
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_registry.py src/huahai_iot_farm/api.py src/huahai_iot_farm/permissions.py src/huahai_iot_farm/media.py deploy/farm/nginx-farm-route-map.conf.example tests/farm/test_camera_registry_postgres.py
git commit -m "feat(camera): 后台登记相机、视角、样本树和拍照计划"
```

---

### Task 6: 农事接口——摄像头分区、历史照片、看图

**Files:**
- Create: `src/huahai_iot_farm/camera_section.py`
- Modify: `src/huahai_iot_farm/api.py`（2 条读路由；`GET …/media/{asset_id}/download` 约 2750 行：用途是 `CAMERA_PHOTO`/`CAMERA_THUMB` 时从 `service.camera_storage_root` 读）、`src/huahai_iot_farm/media.py`（`_asset_access` 在通用分支之前加：`CAMERA_PHOTO`/`CAMERA_THUMB` 按 `camera_photos` 的 `unit_id` 做 `tx.resource("unit", …)`；`SAMPLE_TREE_PHOTO` 按样本树的 `unit_id`）、`src/huahai_iot_farm/service.py`（`FarmService(…, camera_storage_root: Path | None = None)`）、`src/huahai_iot_farm/runtime.py`（读 `HUAI_FARM_CAMERA_STORAGE_ROOT`：可不设；设了就要绝对路径、真实目录、不是链接、其他人没有任何权限位、本进程可读；不合格不拦后台启动，只是看照片时回 503）、`deploy/farm/nginx-farm-route-map.conf.example`（加 2 行）、`deploy/farm/farm-api.env.example`（加变量和说明）
- Test: `tests/farm/test_camera_section_postgres.py`

**Interfaces:**
- Consumes: Task 1、2 的表；Task 5 的路由注册位置。
- Produces:
  - `section(tx, unit_id: UUID, *, now: datetime) -> dict`（约定 D 的形状）
  - `photos(tx, unit_id: UUID, camera_id: UUID, preset_no: int | None, *, before: str | None, limit: int) -> dict`，返回 `{"items": [{photo_id, captured_at, received_at, kind, asset_id, thumb_asset_id, width, height}], "next_before": … | None}`
  - `round_state(expected: int, received: int, scheduled_at: datetime, now: datetime) -> str`、`camera_offline(rounds: list[dict], camera_id: UUID, now: datetime) -> bool`（纯函数，口径见 Global Constraints）

- [ ] **Step 1: 写失败的测试**（真库 + 真 HTTP；照片行用属主账号直接插，带文件放 `tmp_path` 当照片目录）

```python
def test_section_shows_views_rounds_and_offline(s):
    # 今天 07:00 轮次应到 3、到 2 张，09:00 应到 3、0 张；now=12:30
    # → 07:00 PARTIAL、missing 里 1 条（原因 TIMEOUT 来自上报），09:00 NOT_RECEIVED；那台两轮都没照片的相机 offline=True
    # views 只列对着这块地的现行版本；latest 是最新那张

def test_photo_download_only_for_people_who_can_see_the_unit(s):
    # 场长：access-url + download 拿到原图字节；缩略图同样能拿
    # 只管别的塘的成员、别家公司的人：access-url → 404
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_section_postgres.py tests/farm/test_alert_nginx_routes.py -q`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑测试确认通过**

Run: 同 Step 2；再跑 `uv run --frozen pytest tests/farm/test_koi_fish_photos_postgres.py tests/farm/test_kb_recognition_api_postgres.py -q` 确认通用下载没被改坏。
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/camera_section.py src/huahai_iot_farm/api.py src/huahai_iot_farm/media.py src/huahai_iot_farm/service.py src/huahai_iot_farm/runtime.py deploy/farm/nginx-farm-route-map.conf.example deploy/farm/farm-api.env.example tests/farm/test_camera_section_postgres.py
git commit -m "feat(camera): 地块摄像头分区读取、历史照片和看图权限"
```

---

### Task 7: 例行任务 `camera-routine`（迁移 122）

**Files:**
- Create: `sql/baseline/next/122_camera_routine_scope.sql`、`sql/baseline/next/rollback/122_camera_routine_scope_down.sql`、`src/huahai_iot_farm/camera_routine.py`
- Modify: `src/huahai_iot_farm/runtime_tasks.py`（`TASKS` 加 `"camera-routine": "果园摄像头例行任务（生成拍照轮次）"`、`check_task_scope`、`run_once` 分发）、`src/huahai_iot_farm/task_scopes.py`（`TASKS` 加）、`src/huahai_iot_farm/runtime.py`（`provider_options` 给 `camera-routine` 一个分支）
- Test: `tests/farm/test_camera_routine_postgres.py`

**Interfaces:**
- Consumes: Task 2 的 `farm.camera_round_ensure`。
- Produces: `camera_routine_once(service, actor: dict, company_id: UUID, *, now: datetime | None = None) -> dict`，返回 `{"rounds_created": int}`，从不抛异常（出错记日志、返回 `{"state": "failed"}`）。

**口径：**
- 迁移 122：照 `100_field_weather_alerts.sql:258-328` 逐字复制 `farm.runtime_task_scopes` 现行定义，允许的任务列表加 `'camera-routine'`，选“有 `ACTIVE` 相机的公司（基地）”。回退恢复成 100 的定义。执行前后核对历史契约。
- 每轮：对本公司每台有 `ACTIVE` 相机的盒子，按它的拍照计划（没有行就用默认值），把北京时间昨天和今天、已到点的每个整点都 `camera_round_ensure` 一次（重复调用无害；返回 NULL 的不计数）。有拍照计划行时只建它 `updated_at` 之后的整点：盒子当时没按新计划拍，补出来会误报“没收到”，而轮次删不掉。

- [ ] **Step 1: 写失败的测试**（照 `tests/farm/test_koi_monthly_worker_postgres.py` 的 `task_actor` / `task_service` 写法）

```python
def test_creates_due_rounds_once(scene):
    # now = 今天 10:05（北京）：建出昨天 6 轮 + 今天 07:00、09:00；再跑一次 rounds_created == 0
    # 09:00 那轮 expected_views 3 个；11:00 那轮还没建

def test_scope_only_companies_with_cameras(scene):
    # runtime_task_scopes('camera-routine', …) 只返回有在用相机的公司；锦鲤公司不出现
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/farm/test_camera_routine_postgres.py tests/farm/test_task_scopes.py tests/farm/test_runtime_tasks.py -q`
Expected: FAIL

- [ ] **Step 3: 写迁移和代码**

- [ ] **Step 4: 套迁移，跑测试确认通过**

Run: 同 Task 1 Step 4（文件换成 122），再跑 Step 2 的命令。
Expected: PASS；`test_task_scopes.py` 里按 `task_scopes.TASKS` 参数化的用例也覆盖到新任务。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/122_camera_routine_scope.sql sql/baseline/next/rollback/122_camera_routine_scope_down.sql src/huahai_iot_farm/camera_routine.py src/huahai_iot_farm/runtime_tasks.py src/huahai_iot_farm/task_scopes.py src/huahai_iot_farm/runtime.py tests/farm/test_camera_routine_postgres.py
git commit -m "feat(camera): 例行任务按拍照计划生成轮次（迁移 122）"
```

---

### Task 8: 部署文件和部署文档

**Files:**
- Create: `deploy/farm/huahai-camera-intake.service.example`、`deploy/farm/camera-intake.env.example`、`deploy/farm/huahai-farm-camera-routine.service.example`、`deploy/farm/farm-camera-routine.env.example`
- Modify: `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（在 113–136 行的设备 location 之后、138 行兜底 404 之前加）、`deploy/farm/nginx-admin-relay-farm-vhost.conf.example`（82–104 行之后、106 行之前加）、`deploy/farm/huahai-iot-admin-farm.conf.example`（`RequiresMountsFor=/data`、说明加入收图组）、`scripts/provision_sensor_database_login.py`（加 `"camera-intake": ("huahai_camera_intake_login", "huahai_camera_intake")`）、`docs/DEPLOYMENT.md`（新加一节“果园摄像头收图（第 1 期，未部署）”）
- Test: `tests/admin/test_farm_deployment_assets.py`（207–245 行附近加用例）

**Interfaces:**
- Consumes: 约定 E 的名字；Task 4 的工厂入口；Task 7 的任务名。

**要求：**
- 收图服务单元：`User=`/`Group=huahai-camera-intake`；`ExecStart=… uvicorn huahai_iot_farm.camera_intake_app:create_camera_intake_app --factory --host 127.0.0.1 --port 8097 --no-access-log`；加固项照 `huahai-farm-koi-routine.service.example`；`ReadWritePaths=` 只有照片目录；`RequiresMountsFor=/data`。
- 例行任务单元照 `huahai-farm-koi-routine.service.example`，`--task camera-routine --interval-seconds ${HUAI_FARM_TASK_INTERVAL_SECONDS} --all-companies --execute`；env 示例里间隔留空、注释写建议 300。
- 两层 nginx 各加三个 location：`GET …/camera-plan`（请求体 1k）、`POST …/camera-uploads`（64k）、`PUT …/camera-uploads/<uuid>/content`（4m，`proxy_request_buffering off`，读写超时 120s）；node 正则同现有设备路由；限流区沿用现有的；边缘转中继 `:18081`，中继转 `127.0.0.1:8097`；其他设备路由不变，兜底 404 不变。
- 部署文档写清顺序：建系统账号和组 → 建两个目录（权限照约定 E）→ 执行迁移 120、121、122（前后核对历史契约、先备份）→ 建数据库登录 → 装每台装相机盒子的上传专用钥匙（`scripts/camera_upload_key.py`，root）→ 装两个单元 → 农事接口 env 加 `HUAI_FARM_CAMERA_STORAGE_ROOT` 并把 `huahai-iot-admin` 加入收图组 → 两层 nginx（`nginx -t` 后 reload）→ 回退步骤（停单元、撤 nginx、按 122→121→120 执行回退脚本）。全节标“未部署”，不写任何真实地址、密码。

- [ ] **Step 1: 写失败的测试**

```python
def test_camera_intake_routes_in_both_layers():
    # 边缘和中继示例各有 camera-plan / camera-uploads / content 三个 location，且都在兜底 404 之前
    # content 那条 client_max_body_size 4m、limit_except PUT；中继 proxy_pass 127.0.0.1:8097
def test_camera_units_are_hardened():
    # 两个单元都有 NoNewPrivileges=yes、ProtectSystem=strict；收图单元 User=huahai-camera-intake
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run --frozen pytest tests/admin/test_farm_deployment_assets.py tests/test_patch_sensor_nginx_routes.py -q`
Expected: 新用例 FAIL，其余照旧

- [ ] **Step 3: 写部署文件、改脚本和文档**

- [ ] **Step 4: 跑测试确认通过**

Run: 同 Step 2
Expected: PASS（`test_patch_sensor_nginx_routes.py` 若因示例里多了设备 location 而失败，只改它的断言让它认得新的三条，不改补丁脚本的行为）

- [ ] **Step 5: 提交**

```bash
git add deploy/farm/huahai-camera-intake.service.example deploy/farm/camera-intake.env.example deploy/farm/huahai-farm-camera-routine.service.example deploy/farm/farm-camera-routine.env.example deploy/farm/nginx-admin-edge-farm-vhost.conf.example deploy/farm/nginx-admin-relay-farm-vhost.conf.example deploy/farm/huahai-iot-admin-farm.conf.example scripts/provision_sensor_database_login.py docs/DEPLOYMENT.md tests/admin/test_farm_deployment_assets.py
git commit -m "chore(deploy): 摄像头收图服务、例行任务和两层 nginx 设备路由示例"
```

---

### Task 9: 电脑后台地块“摄像头”分区

**Files:**
- Create: `admin-web/src/fieldCameras/api.ts`、`FieldCameras.tsx`、`CameraForms.tsx`、`fieldCameras.css`、`FieldCameras.test.tsx`
- Modify: `admin-web/src/places/BasePage.tsx`（气象站之后懒加载 `<BaseCameras client company units canEdit focus/>`；原定挂在 `FarmFieldRegistry.tsx`，2026-12-16 改到基地页）

**Interfaces:**
- Consumes: 约定 D 的接口和返回形状；`FarmClient.request` / `organizationPath` / `mediaUrl` / `releaseFarmMediaUrl`（`admin-web/src/api/farm.ts`）。
- Produces: `FieldCameras.tsx` 的 `export function FieldCameras(props: {client: FarmClient; company: string; unitId: string; canEdit: boolean; picker?: ReactNode; focus?: number})`；`BaseCameras.tsx` 默认导出，选地块后显示它。

**界面（中文，沿用现有农业科技主题和 `KbPhotos.tsx` 的缩略图 + 点开大图写法）：**
- 上方：每台盒子一行，相机列表（编号、类型、地址、状态、最近照片时间、“掉线”标记），今天各轮次一排小格（收齐 / 部分 / 没收到 / 等待中，悬停看缺哪几张和原因）。
- 中间：照片墙，每个视角一张最新缩略图（名称、拍摄时间），点开看原图和这个视角的历史（`camera-photos`，“更早”翻页）。
- 下方（只有 `permissions` 含 `structure.unit.update` 才显示）：登记相机、改相机 / 拆除、加视角版本、样本树（含位置照片上传，走 `upload-tickets` 用途 `SAMPLE_TREE_PHOTO`）、拍照计划（几点拍、哪几轮交给 AI、夜间时段）。写入带 `client_command_id: crypto.randomUUID()` 和 `expected_version`，`VERSION_CONFLICT` 提示“已被别人改过，请刷新”。
- 三态：加载中、没有相机（“这块地还没有登记摄像头”）、出错（显示原因并可重试）。

- [ ] **Step 1: 写失败的测试**（照 `FarmFieldRegistry.test.tsx` 的 `mockClient(routes)`）

```tsx
it('显示轮次状态和照片墙，没有编辑权限时不显示登记', async () => {
  // GET /units/u1/cameras 返回约定 D 的样例 → 出现“09:00 没收到”、相机 2“掉线”、视角“S03 特写”
  // permissions=['structure.unit.read'] → 没有“登记相机”按钮
});
it('改拍照计划带上版本号', async () => {
  // permissions 含 structure.unit.update；保存 → PUT /units/u1/camera-boxes/g1/schedule，body.expected_version===1、capture_hours 升序
});
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd admin-web && npx vitest run src/fieldCameras`
Expected: FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 跑测试和类型检查确认通过**

Run: `cd admin-web && npx vitest run src/fieldCameras src/FarmFieldRegistry.test.tsx && npm run typecheck`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add admin-web/src/fieldCameras admin-web/src/places
git commit -m "feat(admin-web): 地块摄像头分区（照片墙、轮次、登记）"
```

---

### Task 10: 本机联调、全量测试、验收记录

**Files:**
- Create: `scripts/camera_box_simulator.py`、`docs/plans/ORCHARD_CAMERA_PHASE1_ACCEPTANCE_20261210.md`

**Interfaces:**
- Consumes: 全部前面任务。
- Produces: `scripts/camera_box_simulator.py --base-url http://127.0.0.1:8097 --node test-node-01 --key-file … --round-at 2026-12-11T09:00:00+08:00 [--skip-camera 2 --reason TIMEOUT] [--offline-backlog N]`：先取相机清单，再按清单为每个视角生成一张测试 JPEG（Pillow 画纯色 + 文字，不用真照片），签名领单、传图、上报失败；`--offline-backlog N` 把前 N 轮一次补传。

- [ ] **Step 1: 本机起服务走通**

在测试库上：登记示例果园的盒子、3 台枪机 + 1 台球机 10 个预置位视角；本机起收图服务（`uvicorn … --port 8097`，照片目录和钥匙目录用 `.local/` 下的临时目录）和农事接口；跑一次 `camera-routine --once`；跑模拟器：一轮 13 张全到、一轮缺 1 台（TIMEOUT）、一次补传 3 轮。

Expected: 后台基地页能看到 13 张最新照片、缺的那轮显示“部分”和原因、补传的几轮按拍摄时间归到各自轮次；同一轮再跑一次模拟器不多出照片。截图存 `.local/acceptance/`（不进 git）。

- [ ] **Step 2: 全量测试**

Run: `uv run --frozen pytest tests/farm -q` 和 `cd admin-web && npx vitest run && npm run typecheck && npm run build:api`
Expected: 除 `scripts/ci/known_failures.txt` 里已有的以外没有新失败（新失败要在基线 `1296a40` 的临时工作区上复现过才能算原有）。

- [ ] **Step 3: 写验收记录**

照 `KOI_MONTHLY_REPORT_ACCEPTANCE_20261208.md` 的格式：每一步的命令、结果、截图位置；单列“没做的”：真盒子连续 3 天、断 WiFi 一小时补传（等盒子相机模块和第 0 步）、生产部署。

- [ ] **Step 4: 提交**

```bash
git add scripts/camera_box_simulator.py docs/plans/ORCHARD_CAMERA_PHASE1_ACCEPTANCE_20261210.md
git commit -m "test(camera): 盒子模拟器和第 1 期本机验收记录"
```

---

## 后续几期（各自另写计划，按顺序）

| 期 | 内容 | 前提 |
|---|---|---|
| 1B 盒子相机模块 | ED2 包里的相机模块（取清单、抓图、存卡、签名上传、球机预置位、继电器、和读探头交替）、装机网页填相机密码、ED2 设计稿补网口 / DO / TF 卡和包上限 | ED2 接入设计稿定稿并实现；ED2 到货做完第 0 步 |
| 2 AI 看图和存证 | 两步看图后台进程、结论表、物候日记和物候线、每日串联摘要和核对工具、`ORCHARD_CAMERA` 计费接入、小程序地块摄像头卡片 | 第 1 期 |
| 3 摄像头预警和巡查 | 两种新预警种类、开预警规则、推送和催办、小程序“去巡查”、从已上传照片识别、处理和种植记录联动、地块页拍照 AI 开关 | 第 2 期 |
| 4 夜间闯入 | 闯入照片入库后开预警、10 分钟合并、19:00–06:00 只推小程序和服务号；盒子轮询报警（并入 1B 或单做） | 第 3 期 |
| 5 保险、大屏和原图清理 | 保险第十类“摄像头存证”、保险页面和保险大屏、公司大屏巡检模块、原图满 1 年清理（**必须在第一批照片满 1 年前上线**） | 第 4 期 |

## 需要用户裁定 / 同意

- 开工：用户 2026-12-16 已同意先做平台。
- 实际买到的设备（2026-12-16 照片）：枪机 DH-IPC-HFW1433M-A-IL2（6mm）、球机 DH-SD4425-ADP-i（不是计划里的 SD4423）、网桥 DH-WBD2-100C、交换机 DH-PS2100C-8GT2GT-120（只接 220V 交流，供电方案待用户定）。对本期平台没有影响。
- 上线前每一步单独同意：合并到 main、执行迁移 120–122、建系统账号和数据库登录、装两个新单元、改两层 nginx、给盒子装上传专用钥匙、发布。

## 验证记录

（实施时填写：每个任务跑过的命令、结果。）
