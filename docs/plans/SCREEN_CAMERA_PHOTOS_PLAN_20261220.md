# 大屏看摄像头照片 开发计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 公司大屏和保险公司大屏都能点“摄像头”按钮看地块的相机照片（照片墙 + 历史）；保险公司由平台管理员用“总开关”或授权里的“摄像头照片”一类放开。

**Architecture:** 照片读取在农事库侧加一个只读投影模块 `camera_reads.py`（不走 `maps.member`），公司大屏经管理端大屏路由（`/screens/{slug}/ponds/{unit}/cameras…`）、保险公司经 `insurer_*` 路由各自开只读事务调用它。前端做一个两边共用、用 `--sc-*` 深色变量的 `ScreenCameraPanel`，图片来源由调用方注入。保险公司开关用迁移 148：授权种类加 `CAMERA`，每家保险公司一张开关表（照 094 的 AI 报告开通），三处“可见单元”函数里按“或者”给地块补上 `CAMERA`。

**Tech Stack:** Python 3.11 / FastAPI / psycopg、PostgreSQL 16 迁移（`sql/baseline/next/`）、React + TypeScript + Vitest（admin-web）。

**Spec:** `docs/plans/SCREEN_CAMERA_PHOTOS_DESIGN_20261220.md`（用户 12-20 批准；总开关“或者”同日补充）。

## Global Constraints

- 仓库公开：不写秘密、真名、真实设备编号、内网地址；示例用 `test-node-01`、`192.168.50.x`。
- 保险公司接口和页面**不给**相机地址（`lan_address`）、型号（`model`）、盒子编号；只给视角名、编号、拍照时间、图片编号。
- 看不了一律 404“没有找到”，不透露地块是否存在（同现有保险读取）。
- 大屏上只能看：不出现登记、修改、拆除、拍照计划。
- 历史照片在同一个窗口里切换，不叠第二层弹窗（大屏窗口是原生 `<dialog>` 顶层）。
- 共用组件的颜色只用 `--sc-*` 变量（`screen-tokens.css`），不用 `--pc-*`、不用后台浅色变量。
- 授权预设（含“全部”）都不带 `CAMERA`；已有授权上线后不带 `CAMERA`。
- 保险公司能看某地块相机照片 = 地块在该保险公司某条有效授权（未收回、有效期内）范围里，且（总开关已开通 **或** 这条授权勾了 `CAMERA`）。`CAMERA` 只对 FIELD 地块有意义。
- 总开关只有平台超级管理员能读写；改动填原因 1–200 字；有版本号（无行 = 版本 0）；`VERSION_CONFLICT` / `SETTING_UNCHANGED`；幂等键；写审计和只追加的事件表（照 `094_ai_report_core.sql:182-366`）。
- 迁移编号 148（调球机计划也想用 148：先合进 main 的用 148，后合的改号）；迁移有对应 `rollback/148_…_down.sql`。
- 测试命令：后端 `uv run --frozen --extra dev pytest …`；Postgres 测试需 `.local/farm-dev/owner-dsn`、`runtime-dsn`（`scripts/dev/live_test_db.sh up`）；前端 `cd admin-web && npx vitest run <文件> && npm run typecheck`。
- 提交：一个逻辑改动一个提交，`feat(camera): 中文描述` 等，末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；不用 `git add -A`、`git stash`；不推送。
- 只测主流程，不过度测试。

## Review Focus

1. 保险公司的授权到期或收回后，即使总开关开着，那块地的相机照片和图片下载都要 404（Task 4、5 测试）。
2. 保险公司 A 的总开关不影响保险公司 B（Task 4 测试）。
3. 照片挂在别的地块（视角改过地块）时，按地块读不能串到另一块地的照片；图片下载也按照片所在地块判断（Task 1、5 测试）。
4. 大屏账号（只看大屏、办公室大屏幕账号）能看本基地的照片，看不到别的基地的（Task 1 测试）。
5. 相机照片图片分页 13 张以上时并发不超过 4、“更早”能翻到底（Task 2 测试）。

---

## 第 1 步：公司大屏

### Task 1: 照片只读投影 + 公司大屏路由

**Files:**
- Create: `src/huahai_iot_farm/camera_reads.py`
- Create: `src/huahai_iot_admin/screen_pond_cameras.py`
- Modify: `src/huahai_iot_admin/screens.py:895-990`（注册 3 条路由，照 `pond_documents` / `pond_document_original`）
- Modify: `src/huahai_iot_admin/screen_ponds.py:228`（`catalog` 的每个 FIELD 项加 `has_cameras`）
- Test: `tests/farm/test_camera_reads_postgres.py`、`tests/admin/test_screen_pond_cameras.py`

**Interfaces:**
- Produces（`camera_reads.py`，参数 `tx` 为已开好的只读事务，调用方负责范围）：
  - `views(tx, unit_id) -> list[dict]`：每项 `{view_id, camera_no:int, preset_no:int|None, name, purpose, active:bool, latest:{photo_id, captured_at, thumb_asset_id, asset_id}|None}`；只含 `active` 或有 `latest` 的视角；按 `camera_no, preset_no` 排。复用 `camera_section._views` 的查询口径（同一 `(camera_id, preset_no)` 取最新版本、最新照片要求 `p.unit_id = v.unit_id`），**不调** `camera_section._field` / `maps.member`。
  - `photos(tx, unit_id, view_id, *, before:str|None, limit:int=12) -> {items:[{photo_id, captured_at, kind, asset_id, thumb_asset_id}], next_before:str|None}`：按 view_id 先查出它的 `camera_id, preset_no`（视角必须挂在这块地，否则 404 `NOT_FOUND`），再复用 `camera_section.photos`。
  - `asset_in_unit(tx, unit_id, asset_id) -> dict|None`：照片的 `asset_id` 或 `thumb_asset_id` 等于它、且 `camera_photos.unit_id = unit_id` 时返回 `{asset_id, content_type:'image/jpeg', byte_size}`，否则 None。
  - `has_cameras(tx, unit_ids:list) -> set[str]`：有 `active` 视角（最新版本）挂着的 FIELD 地块编号。
- Produces（管理端路由，权限同其它大屏塘口路由 `screen:read`）：
  - `GET /api/iot/admin/v1/screens/{slug}/ponds/{unit_id}/cameras` → `{frame…, views:[…views() 项]}`
  - `GET …/ponds/{unit_id}/cameras/{view_id}/photos?before=&limit=12` → `{frame…, items, next_before}`
  - `GET …/ponds/{unit_id}/camera-assets/{asset_id}` → `image/jpeg` 字节，`Cache-Control: private, no-store`；文件经 `camera_section.photo_path(farm_service.camera_storage_root, asset_id)` 读。
  - 屏幕目录项 `ScreenPondOption` 多一个 `has_cameras: bool`（只 FIELD 可能为 true）。

- [ ] **Step 1: 写失败的 Postgres 测试** `tests/farm/test_camera_reads_postgres.py`（相机/照片造数照 `tests/farm/test_camera_section_postgres.py:35-86`）：
  - `test_views_lists_latest_photo_per_view`：两视角各两张照片 → 各回最新一张，字段里没有 `lan_address`、`model`。
  - `test_photos_pages_twelve_and_cursor`：13 张 → 第一页 12 张 + `next_before`，第二页 1 张、`next_before is None`。
  - `test_view_moved_to_other_unit_not_listed_here`：视角新版本改到地块 B → 地块 A 的 `views` 不再有它；`photos(A, view)` 抛 404。
  - `test_asset_in_unit_rejects_other_unit`：B 的照片 asset 用 A 查 → None。
  - `test_has_cameras_only_active`：停用视角的地块不在结果里。
- [ ] **Step 2: 跑** `uv run --frozen --extra dev pytest tests/farm/test_camera_reads_postgres.py -q`，期望 FAIL（模块不存在）。
- [ ] **Step 3: 实现 `camera_reads.py`** 上面四个函数。
- [ ] **Step 4: 写失败的路由测试** `tests/admin/test_screen_pond_cameras.py`（照 `tests/admin/test_screen_pond_documents_category.py` 的造场景方式）：
  - `test_screen_viewer_reads_own_station_cameras`：SCREEN_ONLY 的人读本基地 FIELD 地块 → 200、视角列表正确。
  - `test_screen_device_account_reads_cameras`：大屏幕账号 → 200。
  - `test_other_station_unit_is_404`：别的基地地块 → 404。
  - `test_asset_bytes_and_other_unit_404`：本地块照片 → 字节相同、`image/jpeg`；别的地块的 asset → 404。
  - `test_catalog_marks_has_cameras`：目录里有在用视角的地块 `has_cameras is True`，别的 False。
- [ ] **Step 5: 实现** `screen_pond_cameras.py`（`_run` 照 `screen_pond_documents._run`；进事务后用 `screen_ponds._context(tx, user, station, revision_id, unit_id, ("FIELD",))` 校验地块，再调 `camera_reads`），在 `screens.py` 注册三条路由（图片路由照 `pond_document_original` 的“读前读后两次 `pond_frame` 比 `scope_fingerprint`”写法），`screen_ponds.catalog` 加 `has_cameras`。
- [ ] **Step 6: 跑** 两个测试文件，期望 PASS；再跑 `tests/admin/test_screen_ponds.py tests/farm/test_screen_pond_reads_postgres.py -q` 不回归。
- [ ] **Step 7: 提交** `feat(camera): 大屏读相机照片的只读接口`。

### Task 2: 共用照片面板 `ScreenCameraPanel`

**Files:**
- Create: `admin-web/src/screenCameras/ScreenCameraPanel.tsx`、`admin-web/src/screenCameras/screenCameras.css`、`admin-web/src/screenCameras/types.ts`
- Test: `admin-web/src/screenCameras/ScreenCameraPanel.test.tsx`

**Interfaces:**
- Produces（`types.ts`）：
  ```ts
  export interface ScreenCameraView { view_id: string; camera_no: number; preset_no: number | null; name: string; active: boolean;
    latest: { photo_id: string; captured_at: string; asset_id: string; thumb_asset_id: string | null } | null }
  export interface ScreenCameraPhoto { photo_id: string; captured_at: string; kind: 'DAY_ROUND' | 'INTRUSION'; asset_id: string; thumb_asset_id: string | null }
  export interface ScreenCameraSource {
    views(unitId: string, signal: AbortSignal): Promise<ScreenCameraView[]>
    photos(unitId: string, viewId: string, before: string | null, signal: AbortSignal): Promise<{ items: ScreenCameraPhoto[]; next_before: string | null }>
    image(unitId: string, assetId: string, signal: AbortSignal): Promise<string> // 返回 blob: URL，面板负责 revoke
  }
  ```
- Produces（组件）：`ScreenCameraPanel({ source, units, initialUnitId }: { source: ScreenCameraSource; units: Array<{ unit_id: string; name: string }>; initialUnitId?: string })`。

- [ ] **Step 1: 写失败的测试**（假 `source`，不碰网络）：
  - `shows latest photo per view with time`：两视角 → 两张缩略图、视角名、`MM-DD HH:mm` 时间；`latest` 为 null 的显示“还没有照片”。
  - `unit picker lists given units and defaults to initialUnitId`：切换地块后重新调 `views(新地块)`。
  - `opening a view shows history in the same panel and 返回 goes back`：点缩略图 → 不出现第二个 `dialog`，出现大图 + 缩略条，“更早”调 `photos(…, next_before)`；点“返回” → 回照片墙。
  - `images load at most four at a time`：13 张缩略图，`image` 同时在途不超过 4（复用 `api/readQueue.ts` 的 `ReadQueue(4)`）。
  - `revokes blob urls on unmount`：卸载后对每个返回的 URL 调过 `URL.revokeObjectURL`。
  - `no edit controls`：没有“登记”“修改”“拆除”“拍照计划”文字。
- [ ] **Step 2: 跑** `cd admin-web && npx vitest run src/screenCameras/ScreenCameraPanel.test.tsx`，期望 FAIL。
- [ ] **Step 3: 实现** 面板：照片墙网格（视角名、时间）、同窗历史（大图 + 横向缩略条 12 张一页 + “更早”）、读取中 / 读不出（“照片暂时无法查看”）/ 空（“这块地还没有摄像头照片”）三态；时间格式复用 `fieldCameras/api.ts` 的 `minuteText`。CSS 只用 `--sc-*`；类名前缀 `sc-cameras-`。
- [ ] **Step 4: 跑** 同上 PASS；`npm run typecheck` 通过。
- [ ] **Step 5: 提交** `feat(camera): 大屏共用的相机照片面板`。

### Task 3: 公司大屏接上“摄像头”按钮

**Files:**
- Create: `admin-web/src/screenCameras/screenCameraSource.ts`
- Modify: `admin-web/src/CommandScreen.tsx:83,112,164-187`、`admin-web/src/screenPondSelection.ts:2`（`ScreenPondOption.has_cameras?: boolean`）、`admin-web/src/screenPondData.ts:39`（解析保留 `has_cameras`）
- Test: `admin-web/src/CommandScreen.cameras.test.tsx`（照 `CommandScreen.fieldSensing.test.tsx` 的 mock 写法）

**Interfaces:**
- Consumes: Task 1 三条路由；Task 2 `ScreenCameraPanel`、`ScreenCameraSource`。
- Produces: `screenCameraSource(slug: string): ScreenCameraSource`——`views`/`photos` 走 `api/http` 的 `request`，`image` 走 `requestScreenDocumentBlob`（`api/http.ts:119`）同类的取 blob 方法再 `URL.createObjectURL`。

- [ ] **Step 1: 写失败的测试**：
  - `dock shows 摄像头 only when a field has cameras`：目录里有 `has_cameras: true` 的 FIELD → 底部有“摄像头”按钮；都没有 → 没有按钮。
  - `opens dialog with camera panel, defaults to selected field`：地块模式下点按钮 → `ScreenDetailDialog` 标题“摄像头”、上下文“当前地块：…”，请求了 `/screens/{slug}/ponds/{该地块}/cameras`。
  - `unit picker lists only fields with cameras`。
- [ ] **Step 2: 跑**，期望 FAIL。
- [ ] **Step 3: 实现**：`Detail` 加 `'cameras'`，`detailTitles.cameras = '摄像头'`；按钮放在“品质与安全检测”后面，条件是目录里有 `has_cameras` 的地块；内容 `<ScreenCameraPanel source={screenCameraSource(slug)} units={有相机的地块} initialUnitId={地块模式 ? 当前地块 : undefined} />`。
- [ ] **Step 4: 跑** 新测试 PASS；`npx vitest run src/CommandScreen*.test.tsx` 只剩 `scripts/ci/known_failures_web.txt` 里已有的失败；`npm run typecheck` 通过。
- [ ] **Step 5: 提交** `feat(camera): 公司大屏加摄像头按钮`。

---

## 第 2 步：保险公司

### Task 4: 迁移 148（种类 CAMERA + 总开关）+ 种类清单

**Files:**
- Create: `sql/baseline/next/148_insurer_camera_access.sql`、`sql/baseline/next/rollback/148_insurer_camera_access_down.sql`
- Modify: `src/huahai_iot_farm/insurer_catalog.py:11-54`、`src/huahai_iot_farm/insurer_access.py:19-29`、`src/huahai_iot_farm/insurer_api.py:22-28`
- Test: `tests/farm/test_insurer_148_postgres.py`、`tests/farm/test_insurer_catalog.py`

**Interfaces:**
- 迁移内容（每个被替换的函数取它**最新**的完整定义改写，连同 OWNER / REVOKE / GRANT）：
  1. `insurer_grants_categories_check`（070:86-89）加 `'CAMERA'`。
  2. `admin_rpc.insurer_grant_save` 的 `all_codes`（070:621）和 `admin_rpc.insurer_unit_matrix` 的种类列表（070:818）加 `'CAMERA'`（排在 PHOTOS 后）。
  3. 新表 `farm.insurer_camera_access(insurer_id uuid PK REFERENCES farm.insurers, enabled boolean NOT NULL DEFAULT false, version bigint NOT NULL CHECK (version >= 1), updated_by uuid, updated_at timestamptz NOT NULL)`；事件表 `farm.insurer_camera_access_events(event_id bigserial, insurer_id, enabled_from, enabled_to, version, reason CHECK btrim 1..200, actor, created_at)` 只追加（`immutable_history` 触发器）；授权照 094:212-233（不给 `huahai_farm_runtime`）。
  4. `admin_rpc.insurer_camera_access_set(p_insurer_id uuid, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb) RETURNS jsonb`，行为照 `company_ai_report_access_set`（094:302-366）：平台超管、原因 1–200、幂等、无行 = 版本 0、`VERSION_CONFLICT`、`SETTING_UNCHANGED`、事件行、审计动作 `insurer.camera_access.update`；返回 `{insurer_id, enabled, version, updated_at}`。
  5. `admin_rpc.insurer_json`（077:452-473）多带 `camera_enabled`（无行 false）、`camera_version`（无行 0）。
  6. `farm.insurer_visible_units()`（072:57）、`farm.insurer_preview(p_insurer)`（075:388）、`farm.insurer_display_view()`（077:411）：种类列表加 `'CAMERA'`；每个单元的 `categories` 在“该保险公司总开关已开通且单元是 FIELD”时并上 `CAMERA`（“或者”）。这三个函数属主能读开关表；运行时账号不直接读。
- Python：
  - `insurer_catalog.CATEGORIES` 加 `CAMERA`，显示名“摄像头照片”；`PRESETS` 的 `ALL` 显式排除 `CAMERA`。
  - `insurer_access.CATEGORY_PERMISSIONS["CAMERA"] = frozenset()`（PROFILE 已给 `structure.unit.read`，读相机表只要这个）。
  - `insurer_api.UNIT_CATEGORIES["FIELD"]` 加 `"CAMERA"`。

- [ ] **Step 1: 写失败的测试** `tests/farm/test_insurer_148_postgres.py`（用 `tests/farm/insurer_scene.py` 的 `ins`、`grant`、`revoke`，FIELD 用 `field_scene.make_field`）：
  - `test_grant_with_camera_category_shows_camera_on_field`：授权勾 CAMERA → `insurer_visible_units` 里该地块 categories 含 CAMERA。
  - `test_master_switch_adds_camera_to_all_granted_fields`：授权只勾 READINGS，开总开关 → 含 CAMERA；塘（POND）不含。
  - `test_master_switch_does_not_reach_ungranted_or_expired`：开总开关；未授权地块不出现；授权收回后该地块不出现。
  - `test_switch_is_per_insurer`：A 开、B 不开 → B 的地块 categories 不含 CAMERA。
  - `test_switch_set_versions_reason_and_audit`：非平台超管 → `ROLE_FORBIDDEN`；原因空 → `VALIDATION_FAILED`；版本 0 开 → 版本 1、事件 1 行；再用旧版本 → `VERSION_CONFLICT`；同值 → `SETTING_UNCHANGED`；事件表 UPDATE 被拒。
  - `test_display_account_and_preview_follow_switch`：大屏幕账号、平台预览两条路径同样补 CAMERA。
- [ ] **Step 2: 改** `tests/farm/test_insurer_catalog.py:15`：种类 10 个；`ALL` 不含 `CAMERA`。
- [ ] **Step 3: 跑** 两个文件，期望 FAIL。
- [ ] **Step 4: 写迁移和回滚、改三个 Python 文件。** 回滚：删两张表和 `insurer_camera_access_set`，三个可见函数、`insurer_json`、`insurer_grant_save`、`insurer_unit_matrix` 恢复 147 时的定义，CHECK 去掉 CAMERA（回滚前先把授权里的 CAMERA 去掉）。
- [ ] **Step 5: 跑** 两个文件 PASS；`tests/farm/test_insurers_070_postgres.py tests/farm/test_insurer_077_postgres.py tests/farm/test_insurer_display_postgres.py -q` 不回归；在空库从头跑一遍全部迁移（`scripts/dev/live_test_db.sh`）再跑回滚文件，确认能执行。
- [ ] **Step 6: 提交** `feat(camera): 保险授权加摄像头照片种类和总开关（迁移 148）`。

### Task 5: 保险公司读相机照片接口 + 平台开关路由

**Files:**
- Create: `src/huahai_iot_farm/insurer_cameras.py`
- Modify: `src/huahai_iot_farm/insurer_api.py:101-126`（`install` 里挂新模块）、`src/huahai_iot_farm/insurer_media.py:108-142,263-285`、`src/huahai_iot_farm/insurer_home.py`（FIELD 单元加 `has_cameras`）、`src/huahai_iot_admin/insurer_admin.py`（新路由）
- Test: `tests/farm/test_insurer_cameras_postgres.py`、`tests/admin/test_insurer_camera_access.py`

**Interfaces:**
- Consumes: Task 1 `camera_reads.views / photos / asset_in_unit / has_cameras`；Task 4 的 `CAMERA` 种类与 `insurer_camera_access_set`。
- Produces：
  - `GET /api/iot/farm/v1/insurer/units/{unit_id}/cameras` → `{views:[…]}`（`ctx.unit(request, unit_id, "CAMERA", …)`）
  - `GET /api/iot/farm/v1/insurer/units/{unit_id}/cameras/{view_id}/photos?before=&limit=12` → `{items, next_before}`
  - 图片：`insurer_media._authorize` 的循环加 `("CAMERA", _camera_asset, {})`；下载路由按授权结果的种类，CAMERA 时从 `camera_section.photo_path(ctx.service.camera_storage_root, asset)` 读。
  - `/insurer/home` 的 FIELD 单元多 `has_cameras: bool`（只在 categories 含 CAMERA 时计算，否则 false）。
  - 平台：`PUT /api/iot/admin/v1/insurers/{insurer_id}/camera-access`，body `{enabled: bool(strict), expected_version: int>=0, reason: str 1..200}`，要 `Idempotency-Key`；错误码映射照 `ai_report_admin.py:36-50`。总开关当前值经已有的保险公司列表/详情返回（`camera_enabled`、`camera_version`）。
  - 所有保险接口都按 `?as_insurer=` 平台预览和大屏幕账号走现有 `insurer_access.view` 路径，不另写认人逻辑。

- [ ] **Step 1: 写失败的测试** `tests/farm/test_insurer_cameras_postgres.py`（相机造数照 `test_camera_section_postgres.py:35-86`，保险场景照 `test_insurer_media_postgres.py`）：
  - `test_insurer_reads_views_when_granted_camera`：200，视角项没有 `lan_address`、`model`、盒子编号。
  - `test_insurer_reads_via_master_switch`：授权没勾 CAMERA、总开关开 → 200；关掉 → 404。
  - `test_expired_grant_404_even_with_switch`：授权过期 → views、photos、图片 access 都 404。
  - `test_camera_image_download_bytes`：access → download 字节和文件一致；另一地块的 asset → 404。
  - `test_home_has_cameras_flag`。
- [ ] **Step 2: 写失败的测试** `tests/admin/test_insurer_camera_access.py`：平台超管 PUT 开 → 200 版本 1，列表里 `camera_enabled: true`；非平台 → 403；缺 `Idempotency-Key` → 现有同类错误。
- [ ] **Step 3: 跑**，期望 FAIL。
- [ ] **Step 4: 实现** 上述接口。
- [ ] **Step 5: 跑** 两个文件 PASS；`tests/farm/test_insurer_media_postgres.py tests/farm/test_insurer_field_postgres.py -q` 不回归。
- [ ] **Step 6: 提交** `feat(camera): 保险公司读相机照片接口和平台总开关路由`。

### Task 6: 平台后台：总开关 + 授权抽屉

**Files:**
- Create: `admin-web/src/insurers/InsurerCameraSwitch.tsx`
- Modify: `admin-web/src/insurers/insurers.api.ts:27,31,139-160`、`admin-web/src/insurers/InsurersPage.tsx:172-182`、`admin-web/src/insurers/GrantDrawer.tsx:77-79,150-155`
- Test: `admin-web/src/insurers/InsurerCameraSwitch.test.tsx`、`admin-web/src/insurers/GrantDrawer.test.tsx`（已有则加用例）

**Interfaces:**
- Consumes: Task 5 的 PUT 路由；`Insurer.camera_enabled: boolean`、`Insurer.camera_version: number`。
- Produces: `InsurerCameraSwitch({ insurer, onSaved }: { insurer: Insurer; onSaved: (next: Insurer) => void })`；`CategoryCode` 加 `'CAMERA'`；`BUILTIN_CATALOG` 加“摄像头照片”，预设不带。

- [ ] **Step 1: 写失败的测试**：
  - 详情头部显示“摄像头照片：未开通”和“开通”按钮；点开通 → 要填原因（空不能提交）→ PUT body `{enabled:true, expected_version:0, reason}` 带 `Idempotency-Key` → 显示“已开通”。
  - 收到 `VERSION_CONFLICT` → 提示“刚被别人改过”，重新读取（照 `organizations/aiReportAccess.api.ts` 的 `accessStale` / `accessUncertain`）。
  - 授权抽屉：保险公司 `camera_enabled: true` 时“摄像头照片”勾选框已勾、不可改，旁边“已由总开关开通”；`false` 时可正常勾选，保存的 categories 按勾选。
- [ ] **Step 2: 跑**，期望 FAIL。
- [ ] **Step 3: 实现**（按钮放在“修改”“停用/恢复”后面；复用 `createCommandKeys`）。总开关开着时抽屉保存仍按这条授权自己的勾选提交（不把显示用的“已勾”写进授权）。
- [ ] **Step 4: 跑** `npx vitest run src/insurers` PASS；`npm run typecheck`。
- [ ] **Step 5: 提交** `feat(camera): 平台后台保险公司摄像头总开关和授权勾选`。

### Task 7: 保险公司大屏“摄像头”按钮

**Files:**
- Modify: `admin-web/src/insurerScreen/insurerScreen.api.ts:22,26,159-200`、`admin-web/src/insurerScreen/InsurerPondPanel.tsx:210-241`、`admin-web/src/insurerScreen/insurerScreen.css`（或共用样式里让 `.command-detail-dialog` 在 `.isc` 下也有样式）
- Test: `admin-web/src/insurerScreen/insurerScreen.test.tsx`

**Interfaces:**
- Consumes: Task 2 `ScreenCameraPanel` / `ScreenCameraSource`；Task 5 保险接口和 `HomeUnit.has_cameras`。
- Produces: `insurerCameraSource(api: ReturnType<typeof insurerScreenApi>): ScreenCameraSource`（图片：`mediaAccess` → 下载 blob → `createObjectURL`，同 `openDocument`）；`Category` 加 `'CAMERA'`。

- [ ] **Step 1: 写失败的测试**（`serve(answers)` 写法）：
  - 地块 `categories` 含 CAMERA 且 `has_cameras: true` → 面板有“摄像头”按钮；点开 → 原生对话框里有照片墙，请求 `/insurer/units/{u}/cameras`。
  - categories 不含 CAMERA 或 `has_cameras: false` → 没有按钮。
  - `?as_insurer=` 预览时请求带上同样参数。
- [ ] **Step 2: 跑**，期望 FAIL。
- [ ] **Step 3: 实现**：按钮放在地块面板标题区；窗口用 `ScreenDetailDialog`（标题“摄像头”、上下文“当前地块：…”），内容 `<ScreenCameraPanel source={insurerCameraSource(api)} units={[当前地块]} initialUnitId={…} />`；补上 `.isc` 下的对话框样式（`--sc-*`）。
- [ ] **Step 4: 跑** `npx vitest run src/insurerScreen` PASS；`npm run typecheck`。
- [ ] **Step 5: 提交** `feat(camera): 保险公司大屏加摄像头按钮`。

### Task 8: 本机联调、部署说明

**Files:**
- Create: `docs/plans/SCREEN_CAMERA_PHOTOS_ACCEPTANCE_20261220.md`
- Modify: `docs/DEPLOYMENT.md`（迁移 148、开关说明、CSP 检查）、`docs/README.md`（登记设计、计划、验收记录）

- [ ] **Step 1: 本机起服务**（照 `ORCHARD_CAMERA_PHASE1_ACCEPTANCE_20261210.md` 第 1 节：本机库、农事接口、`npm run dev:farm`），用 `scripts/camera_box_simulator.py` 传几张照片，然后在无头浏览器里逐项点：公司大屏按钮 → 照片墙 → 历史 → 返回；平台后台开总开关 → 保险公司大屏出现按钮 → 看照片；关总开关、只勾授权 → 仍能看；收回授权 → 看不到。截图放 `.local/acceptance/`（不进 git）。
- [ ] **Step 2: 全量**：`uv run --frozen --extra dev pytest tests --ignore=tests/farm -q`（对照 `scripts/ci/known_failures.txt`）、`tests/farm` 里本计划新增和改动的文件、`cd admin-web && npx vitest run && npm run typecheck`（对照 `known_failures_web.txt`）。
- [ ] **Step 3: CSP**：写进部署说明——正式管理端 nginx 的 `img-src` 必须含 `blob:`（`deploy/farm/nginx-admin-edge-farm-vhost.conf.example:29` 已有；`deploy/nginx-admin-edge-vhost.conf.example:24` 没有），上线前在服务器上核对实际使用的那份。
- [ ] **Step 4: 写验收记录**（做了什么、结果、没做的），提交 `docs(camera): 大屏看相机照片本机验收和部署说明`。

---

## 我替你定的（可以推翻）

1. 设计稿原说第 1 步“后端不用改”，查代码后改正：只看大屏的人和大屏幕账号不能调农事接口（`permission_routes.py:17-20`），所以第 1 步要加三条大屏路由（Task 1），照现有“塘口资料”大屏路由的做法。
2. 保险公司读相机照片不新加权限码（`CAMERA` 对应空集合，PROFILE 已带 `structure.unit.read`），免得动权限目录和角色表。
3. “总开关或授权勾选”在库函数里算（三处可见单元函数里给 FIELD 地块并上 CAMERA），保险接口和大屏按钮都只看单元的 categories，不另写判断。
4. 公司大屏按钮只看“有在用视角”的地块（停用视角的旧照片不在大屏上翻）；保险公司按钮再要求 `has_cameras`。
