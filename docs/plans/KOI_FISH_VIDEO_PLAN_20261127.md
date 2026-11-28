# 锦鲤“鱼的视频” Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 锦鲤公司的人在“我的鱼”里给在养的鱼拍或选一段 30 秒以内的短视频，和照片排在同一条成长记录里，点开下载完就播；没网时也能拍，联网后自动补传。

**Architecture:** 视频不另建表，存在现有的 `farm.koi_fish_photos` 里（加“类型 / 时长 / 封面 / 文件已清除”四列，迁移 046）。文件走现有三步上传（新放行 `video/mp4`，只给锦鲤公司），登记走现有 `POST /koi/fish/{id}/photos`（附件 = [视频, 封面]），离线走现有队列 `kind:'record'`，下载走现有授权。作废的视频和已删除鱼的视频，由现有 koi-routine 定时任务在一小时后删掉文件。小程序在手机上压缩视频，用微信给的封面图。

**Tech Stack:** 后端 Python FastAPI + psycopg3 + PostgreSQL（RLS，SERIALIZABLE 重试）+ Pillow；小程序原生微信（`wx.chooseMedia` / `wx.compressVideo` / `<video>`），测试 node `*.test.cjs`。

**Spec:** `docs/plans/KOI_FISH_VIDEO_DESIGN_20261127.md`（已确认）。规则沿用 `docs/plans/KOI_CHANNEL_PHASE2_PLAN_20261126.md` 的 R1–R11。

**仓库：**
- 后端：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-20261125`，分支 `claude/koi-channel`（线上 = 3c998f8 + 9bcf7cb）。
- 小程序：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126`，分支 `claude/mini-koi`（线上开发版 = 5478e34）。`miniprogram/config.js` 指向生产，不要改；本机联调时临时改、提交前恢复。

## Global Constraints

- 时长上限 **30 秒**（小程序拦；后端收 `duration_s` 0.1–31.0，留 1 秒误差）。
- 单个文件上限 **20MB**（20,000,000 字节，沿用现有上传链路，网关不改）。
- 每条鱼最多 **10 段**有效（未作废）视频；满了 409 `KOI_FISH_VIDEO_LIMIT`“这条鱼已经有 10 段视频了，请先作废旧的再拍”。
- 作废的视频、已删除鱼的视频：**文件真删**（视频、封面、封面小图三个文件），在作废 / 删鱼一小时后由 koi-routine 删；**照片文件仍一律保留**（R4、模型训练用）。
- 只放行 `video/mp4`，且只给锦鲤公司、有 `koi.fish.manage` 的人；水产公司的上传、照片、文档、点数行为一字不变。
- 视频不带体长；视频不参与鱼列表封面和“最近体长”。
- 手机里待上传的视频合计超过 **100MB** 时不让再拍：“手机里待上传的视频已超过 100MB，请先联网上传再拍”。
- 迁移编号 **046**，带 `rollback/046_..._down.sql`；不动历史投影契约（`farm._history_contract_ok()` 前后为 t）。
- 测试口径（用户 2026-11-27）：**只测主流程（拍 → 传 → 看 → 作废 → 清文件）和权限（别的公司、别的鱼池看不到），不补边角测试，Minor 只记录不开修复轮。**
- 代码注释、界面文案用中文；提交信息 `type(scope): 描述`，结尾带 `Co-Authored-By` 行。

## Review Focus

1. **水产公司传视频**：水产员工申请 `video/mp4` 上传票据被拒（422），水产所有页面不变。→ Task 2 测试。
2. **视频素材被挪作他用**：已传的视频素材登记成农事照片、文档整理输入、点数输入、记录附件，一律 422。→ Task 2 测试。
3. **离线重放**：同一段视频补传超时重发，只登记一条、只占一个名额（第 10 段重放不会被当成第 11 段拒掉）。→ Task 3 测试。
4. **清文件时机**：刚作废的视频一小时内不删；删的是视频 + 封面 + 封面小图；照片永远不删；文件已经没了再跑一次不报错。→ Task 4 测试。
5. **手机端压缩失败**（开发者工具里 `compressVideo` 不可用）：原视频不超过 20MB 就用原视频，超过提示换一段。→ Task 6 测试。

---

## 后端

### Task 1: 迁移 046——鱼照片表支持视频

**Files:**
- Create: `sql/baseline/next/046_koi_fish_video.sql`、`sql/baseline/next/rollback/046_koi_fish_video_down.sql`
- Test: `tests/farm/test_koi_fish_video_046_postgres.py`（照 `tests/farm/test_koi_fish_044_postgres.py` 的建库与执行方式）

**Interfaces:**
- Produces（`farm.koi_fish_photos` 新列）：
  - `media_kind text NOT NULL DEFAULT 'PHOTO'`，CHECK `IN ('PHOTO','VIDEO')`
  - `duration_s numeric(4,1)`，CHECK `duration_s BETWEEN 0.1 AND 31.0`
  - `cover_asset_id uuid`，外键 `(organization_id, cover_asset_id)` → `farm.media_assets(organization_id, asset_id)`（照 044 里 `asset_id` 的外键写法）
  - `files_purged_at timestamptz`
  - 表约束 `koi_fish_photos_kind_check`：`(media_kind='PHOTO' AND duration_s IS NULL AND cover_asset_id IS NULL AND files_purged_at IS NULL) OR (media_kind='VIDEO' AND duration_s IS NOT NULL AND cover_asset_id IS NOT NULL AND length_cm IS NULL)`
  - 部分唯一索引 `koi_fish_photos_cover_key ON (organization_id, cover_asset_id) WHERE cover_asset_id IS NOT NULL`
  - 部分索引 `koi_fish_photos_video_active ON (organization_id, fish_id) WHERE media_kind='VIDEO' AND voided_at IS NULL`
  - 运行账号 `huahai_farm_runtime` 加按列 `UPDATE (files_purged_at)`（照 044 第 156 行 `GRANT UPDATE (length_cm, voided_at, voided_by) ON farm.koi_fish_photos` 的写法；仍不给整表 UPDATE、不给 DELETE）
- 文件头注释照 044 写：做什么、不涉及契约、可重复执行、回退脚本。回退：有 `media_kind='VIDEO'` 的行时拒绝（`RAISE EXCEPTION`），否则删索引、约束、列。

- [ ] **Step 1: 写失败的测试**：`test_046_adds_video_columns_and_is_rerunnable`（执行两次不报错，旧照片行 `media_kind='PHOTO'`）；`test_046_kind_check`（插 VIDEO 不带时长 / 不带封面 / 带体长 → 约束报错；PHOTO 带时长 → 报错）；`test_046_contract_unchanged`（执行前后 `farm._history_contract_ok()` 都是 t）；`test_046_rollback_refuses_with_videos`（有视频行时回退报错，无视频时回退后再执行 046 成功）。
- [ ] **Step 2:** 跑测试，确认失败（列不存在）。
- [ ] **Step 3:** 写 046 和回退脚本。
- [ ] **Step 4:** 跑测试通过；`tests/farm/test_koi_fish_044_postgres.py` 仍通过。
- [ ] **Step 5:** 提交 `feat(koi): 迁移 046 鱼照片表支持短视频`。

### Task 2: 上传放行 `video/mp4`（只给锦鲤）

**Files:**
- Modify: `src/huahai_iot_farm/models.py`（`UploadTicket.content_type` 加 `"video/mp4"`）、`src/huahai_iot_farm/media.py`（`ticket`、`complete`、`job_create`）、以及其它接收素材编号的入口（见 Step 3）
- Test: `tests/farm/test_koi_fish_video_upload_postgres.py`

**Interfaces:**
- Consumes：`koi_manual.require_koi(tx)`、权限码 `koi.fish.manage`（`koi_fish.MANAGE`）。
- Produces：`media.VIDEO_TYPES = {"video/mp4"}`；`media.is_mp4(content: bytes) -> bool`（`len(content) >= 12 and content[4:8] == b"ftyp"`）。

规则：
- `ticket`：`content_type == "video/mp4"` 时，`purpose` 必须是 `PHOTO` / `ATTACHMENT` / `DOCUMENT`（不能是 `TYPED_UPLOAD_PURPOSES`），且必须是锦鲤公司、本人有 `koi.fish.manage`；否则 422 `VALIDATION_FAILED`“只有锦鲤公司的鱼档案可以上传视频”。（水产公司不走 `require_koi` 的 409，统一给 422，避免改变水产的错误口径。）
- `complete`：`video/mp4` 用 `is_mp4` 核对文件头，不符 422“文件内容与类型不一致”（沿用现有文案）。
- 视频素材不能被别的入口使用：`job_create`（文档整理、点数）、`create_photo`（农事照片，已只收图片，补一个测试即可）、记录附件（`record_media_links` 的写入处）、塘图 / 检测资料（已按 purpose 限类型，不用改）。

- [ ] **Step 1: 写失败的测试**：`test_koi_member_can_upload_mp4`（锦鲤养殖员申请票据 → PUT 一个以 `\x00\x00\x00\x18ftypmp42` 开头的小文件 → complete 得 VERIFIED）；`test_fake_mp4_rejected`（内容是 JPEG 头 → complete 422）；`test_aquaculture_cannot_upload_video`（Review Focus 1：水产员工票据 422；水产员工申请 JPEG 票据结果与改动前相同）；`test_video_asset_not_usable_elsewhere`（Review Focus 2：已 VERIFIED 的视频素材用于农事照片登记、文档整理任务、记录附件，均 422）。
- [ ] **Step 2:** 跑测试，确认失败。
- [ ] **Step 3:** 实现。先 `grep -n "asset_id" src/huahai_iot_farm/production*.py src/huahai_iot_farm/records*.py` 找到记录附件写入 `record_media_links` 的位置，在那里和 `job_create` 里加“`content_type` 在 `VIDEO_TYPES` 里 → 422 `VALIDATION_FAILED`‘视频只能用在鱼档案里’”。报告里列出改了哪些入口。
- [ ] **Step 4:** 跑新测试 + `tests/farm` 里现有的媒体 / 照片 / 文档测试（`-k "media or photo or document"`），全部通过。
- [ ] **Step 5:** 提交 `feat(koi): 上传放行 mp4 短视频，只限锦鲤鱼档案使用`。

### Task 3: 登记视频、数量上限、列表与详情、下载授权

**Files:**
- Modify: `src/huahai_iot_farm/models.py`（`KoiFishPhotoIn`）、`src/huahai_iot_farm/koi_fish_photos.py`（`register`、`set_length`、`photos_of`、`authorize_asset`）、`src/huahai_iot_farm/koi_fish.py`（`fish_row`、`detail`）、`src/huahai_iot_farm/media.py`（`_asset_access` 鱼照片分支的查询加 `cover_asset_id`）
- Test: `tests/farm/test_koi_fish_video_postgres.py`（夹具用 `tests/farm/koi_fixtures.py`）

**Interfaces:**
- Consumes：Task 1 的列；Task 2 的 `media.VIDEO_TYPES`。
- Produces：
  - `KoiFishPhotoIn` 加 `media_kind: Literal["PHOTO","VIDEO"] = "PHOTO"`、`duration_s: Decimal | None = None`；校验器：VIDEO 时 `duration_s` 必填且 0.1–31.0、`length_cm` 必须为空；PHOTO 时 `duration_s` 必须为空。
  - `koi_fish_photos.VIDEO_LIMIT = 10`；错误码 `KOI_FISH_VIDEO_LIMIT`（409）。
  - `photos_of` 每项加 `media_kind`、`duration_s`（数字，如 18.0）、`cover_asset_id`；视频项的 `thumb_asset_id` 是**封面**的小图（`thumb_asset_id_for(cover_asset_id)`），`asset_id` 是视频本身。照片项这三个字段为 `"PHOTO"`、`null`、`null`。
  - `FishRow` 加 `video_count`；`photo_count` 只数照片；列表封面（cover）和 `latest_length_cm` 只看照片。
  - `detail` 返回加 `video_count`。

登记规则（在现有 `register` 的 `apply` 里分支，仍是同一个命令键 `koi-fish-photo:{fish_id}`）：
- VIDEO：`attachments` 正好 2 个，第 1 个是 `video/mp4`、第 2 个是 JPEG / PNG 封面；两个素材都要本公司、本人上传、VERIFIED、`upload_purpose` 为空、没被用过（“用过”的查询同时查 `cover_asset_id`）。
- 在鱼行已加锁（`visible_fish(..., lock=True)`）之后数有效视频，≥ 10 → `KOI_FISH_VIDEO_LIMIT`。数量检查放在 `tx.command` 的 `apply` 里，重放直接返回原回执，不会再数（Review Focus 3）。
- 封面照现有办法生成小图；生成失败 `thumb_asset_id` 为空（列表退回用封面原图）。
- R5 / R11 与照片相同。
- `set_length` 对视频 → 422“视频不能填体长”。
- 下载授权：素材是某条记录的 `asset_id`、`thumb_asset_id` 或 `cover_asset_id` 时走鱼照片分支；`files_purged_at` 非空也算作废（404）。

- [ ] **Step 1: 写失败的测试**：
  - `test_register_video_and_show_in_detail`：传一个 mp4 + 一张 JPEG 封面，登记 `media_kind=VIDEO, duration_s=18`；详情 `photos` 里有 1 条视频（`duration_s==18.0`、`cover_asset_id` 与封面一致、`thumb_asset_id` 不为空）；列表 `photo_count==0`、`video_count==1`、`cover` 为空。
  - `test_video_limit_and_replay`（Review Focus 3）：登记 10 段 → 第 11 段 409 `KOI_FISH_VIDEO_LIMIT`；用第 10 段的 `client_command_id` 重放 → 返回原回执、`replayed is True`；作废一段后第 11 段成功。
  - `test_video_requires_two_attachments`：VIDEO 只给 1 个附件、或第 1 个是 JPEG → 422；VIDEO 带 `length_cm` → 422；`duration_s=31.5` → 422。
  - `test_video_download_scope`：本公司场长能对视频、封面、封面小图申请下载地址；只负责别的鱼池的员工 403/404；另一家公司 404；视频作废后三个都 404。
  - `test_photo_behaviour_unchanged`：不带 `media_kind` 登记一张照片，返回与改动前相同字段；`tests/farm/test_koi_fish_photos_postgres.py` 全部通过。
- [ ] **Step 2:** 跑测试，确认失败。
- [ ] **Step 3:** 实现。
- [ ] **Step 4:** 跑新测试 + `tests/farm -k koi` 全部通过。
- [ ] **Step 5:** 提交 `feat(koi): 鱼档案登记短视频，每条鱼最多 10 段`。

### Task 4: koi-routine 清除作废视频的文件

**Files:**
- Modify: `src/huahai_iot_farm/koi_fish_photos.py`（新函数）、`src/huahai_iot_farm/runtime_tasks.py`（`koi_routine_once` 里调用）、`src/huahai_iot_farm/runtime_tasks.py` 的任务说明文字（第 36 行加“清除作废视频文件”）
- Test: `tests/farm/test_koi_fish_video_purge_postgres.py`

**Interfaces:**
- Produces：`koi_fish_photos.purge_video_files(tx, *, storage_root, now) -> int`（返回本轮清了几段）；`PURGE_DELAY = timedelta(hours=1)`。
- Consumes：`koi_routine_once(service, actor, company_id, *, now=None)` 里已有的 `service.run(...)` 写法；存储目录用 `service.private_storage_root`。

规则：选本公司 `media_kind='VIDEO' AND files_purged_at IS NULL` 且（`voided_at <= now - 1h` 或鱼的 `deleted_at <= now - 1h`）的行，每轮最多 200 行；对每行先删三个文件（视频 `asset_id`、封面 `cover_asset_id`、封面小图 `thumb_asset_id`，`missing_ok=True`），再 `UPDATE files_purged_at = now`。先删文件后记库：事务重试或中途退出时下一轮会再删一次，不出错也不漏删。`media_assets` 行不动。日志只记条数，不记文件名以外的信息。

- [ ] **Step 1: 写失败的测试**（Review Focus 4）：`test_purge_after_one_hour`（作废 59 分钟时不删；61 分钟时三个文件都没了、`files_purged_at` 有值；同一鱼的照片文件仍在）；`test_purge_deleted_fish_videos`（删鱼 1 小时后它的视频文件被删、照片文件仍在）；`test_purge_is_idempotent`（文件已手工删掉时照样记 `files_purged_at`、不报错；再跑一轮返回 0）；`test_purge_other_company_untouched`（另一家公司的作废视频不受本公司这轮影响）。
- [ ] **Step 2:** 跑测试，确认失败。
- [ ] **Step 3:** 实现，并在 `koi_routine_once` 里每轮调用一次（失败只记日志，不影响预警和摘要）。
- [ ] **Step 4:** 跑新测试 + 现有 koi-routine 测试通过。
- [ ] **Step 5:** 提交 `feat(koi): 定时清除作废视频和已删鱼视频的文件`。

### Task 5: 部署文档 10.23（含文件目录迁到数据盘）

**Files:**
- Modify: `docs/DEPLOYMENT.md`（新增 10.23）、`deploy/farm/huahai-farm-koi-routine.service.example` 与 API 服务样例（只在注释里说明：目录迁到 `/data` 后要加 `ReadWritePaths=`）

内容（照 10.21 / 10.22 的写法）：
- 顺序：备份 → 执行 046（前后核对 contract）→ 切后端 → 重启 koi-routine → 小程序后上。无新路由，网关不改。
- **文件目录迁到数据盘（单独一步，执行前要用户再确认）**：现在 `HUAI_FARM_PRIVATE_STORAGE_ROOT=/var/lib/huahai-iot-admin/farm-media` 在系统盘（剩约 23GB），迁到 `/data/huahai-iot-admin/farm-media`（剩约 65GB）。步骤：停 API 与各 worker → `rsync -aHAX` 复制并核对文件数和总大小 → 改各 env 文件里的这个变量（三处）→ 各服务 drop-in 加 `ReadWritePaths=/data/huahai-iot-admin/farm-media`（`ProtectSystem=strict` 下不加写不进去）→ 启动 → 冒烟下载一张旧照片 → 旧目录保留 7 天再删。回退：env 改回原路径、去掉 drop-in、重启。
- 回退 046：先切回旧代码，再执行回退脚本（有视频时回退会拒绝，要先由用户决定是否删视频行）。
- 提审提醒：用户需在小程序后台“用户隐私保护指引”里补“麦克风”（拍视频会录声音）。

- [ ] **Step 1:** 写 10.23。
- [ ] **Step 2:** 提交 `docs(koi): 部署说明 10.23 鱼的视频与文件目录迁移`。

---

## 小程序

### Task 6: 视频选取与压缩服务

**Files:**
- Modify: `miniprogram/services/files.js`（新增 `captureVideo`，导出）、`miniprogram/services/koi-fish.js`（常量与显示函数）
- Test: `tests/koi-fish-video-service.test.cjs`（照 `tests/koi-fish-service.test.cjs` 的写法，用假 `platform`）

**Interfaces:**
- Produces（`services/koi-fish.js`）：`MAX_VIDEO_SECONDS = 30`、`MAX_VIDEO_BYTES = 20000000`、`VIDEO_LIMIT = 10`、`PENDING_VIDEO_LIMIT_BYTES = 100 * 1024 * 1024`；`durationText(seconds) -> string`（`18` → `"0:18"`，`30` → `"0:30"`）；`isVideoItem(queueItem) -> bool`（`kind==='record'`、路径是 `photoPath(...)`、`payload.media_kind==='VIDEO'`）；`pendingVideoBytes(items) -> number`（未 SYNCED 的视频项文件大小合计）。
- Produces（`services/files.js`）：`captureVideo(sourceType) -> Promise<{ video, cover, duration, device_capture_at }>`，`video` / `cover` 是和 `capture` 返回同形的已保存文件（`mime` 分别是 `video/mp4`、`image/jpeg`）。

`captureVideo` 规则：`chooseMedia({ count:1, mediaType:['video'], sourceType, maxDuration:30, camera:'back' })` → `duration > 30.5` 抛“视频超过 30 秒，请剪短后再选” → `compressVideo({ src, quality:'medium' })`，成功用压缩后的文件，失败（含开发者工具不支持）用原文件 → 文件仍 > 20MB 抛“视频超过 20MB，请换一段” → 没有 `thumbTempFilePath` 抛“没有拿到视频封面，请重选” → 用现有 `save` 分别存视频和封面（账号 / 公司切换的处理与 `capture` 相同）。

- [ ] **Step 1: 写失败的测试**：`durationText` 两例；`captureVideo` 压缩成功时存的是压缩后的文件；压缩失败且原文件 12MB 时用原文件（Review Focus 5）；压缩失败且原文件 25MB 时抛“视频超过 20MB”；时长 45 秒抛“超过 30 秒”；`pendingVideoBytes` 只数未同步的视频项。
- [ ] **Step 2:** 跑 `node --test tests/koi-fish-video-service.test.cjs` 确认失败。
- [ ] **Step 3:** 实现。
- [ ] **Step 4:** 跑新测试 + `tests/koi-fish-service.test.cjs` 通过。
- [ ] **Step 5:** 提交 `feat(miniapp/koi): 选取并压缩鱼的短视频`。

### Task 7: 拍视频页

**Files:**
- Create: `miniprogram/koi/fish/video/index.{js,wxml,wxss,json}`
- Modify: `miniprogram/app.json`（`koi` 分包加 `fish/video/index`、`fish/play/index`）、`miniprogram/pages/sync/index.js`（视频项标题“鱼视频”）
- Test: `tests/koi-fish-video-page.test.cjs`

**Interfaces:**
- Consumes：Task 6 的 `captureVideo`、`koiFish.*`；现有 `f.queue.add`、`f.queue.synchronize`、`record-time`。
- 参数：`fish_id`、`code`。写法照 `koi/fish/photo/index.js`（选取计数、onHide 不作废选取结果、保存同步置位、返回失败改去详情）。

页面：上方提示“横着拍、对准一条鱼、30 秒以内”；两个按钮“拍视频”“从相册选”；选好后显示封面 + 时长，可“重选”；拍摄时间规则同照片（现场拍用手机时间，相册选由用户填，不能晚于现在）；“保存”。
保存：先检查 `pendingVideoBytes(f.queue.list()) + video.size + cover.size > PENDING_VIDEO_LIMIT_BYTES` → 提示 100MB 文案、不入队；否则 `f.queue.add({ path: koiFish.photoPath(fishId), payload: { taken_at, time_source, media_kind:'VIDEO', duration_s }, files: [video, cover], kind:'record', requiredAttachments:true })`，提示与照片页相同（“已保存，正在上传” / “已保存，联网后自动上传”）。

- [ ] **Step 1: 写失败的测试**：保存发出的队列项 `files` 顺序是 [视频, 封面]、payload 带 `media_kind:'VIDEO'` 和 `duration_s`；连点两次只入队一条；待传视频已 95MB 再加 8MB → 提示、不入队；`pages/sync` 视频项标题“鱼视频”，鱼照片项仍是“鱼照片”。
- [ ] **Step 2:** 跑测试确认失败。
- [ ] **Step 3:** 实现。
- [ ] **Step 4:** 跑新测试 + `tests/koi-fish-photo-page.test.cjs` 通过。
- [ ] **Step 5:** 提交 `feat(miniapp/koi): 拍鱼视频页，离线入队补传`。

### Task 8: 成长记录里的视频、播放页、列表文字

**Files:**
- Create: `miniprogram/koi/fish/play/index.{js,wxml,wxss,json}`
- Modify: `miniprogram/koi/fish/detail/index.{js,wxml,wxss}`、`miniprogram/components/koi-fish-list/index.js`
- Test: `tests/koi-fish-detail-page.test.cjs`（追加）、`tests/koi-fish-play-page.test.cjs`、`tests/koi-fish-list.test.cjs`（追加）

**Interfaces:**
- Consumes：Task 3 的 `photos[].media_kind / duration_s / cover_asset_id`、`video_count`；Task 6 的 `durationText`、`VIDEO_LIMIT`、`isVideoItem`。
- 播放页参数：`asset_id`（视频）、`thumb`（封面小图编号，可空）、`duration`；本机待传视频用 `local`（本机路径）。

详情页：
- 操作区“拍新照片”旁加次按钮“拍视频”（同样只在 `canManage && keeping` 时显示）；`video_count >= VIDEO_LIMIT` 时点了提示“这条鱼已经有 10 段视频了，请先作废旧的再拍”，不进页面。
- 成长记录格子：视频项显示封面小图（下载方式与照片小图相同）+ 居中播放标记 + 右下角 `durationText`；点了进播放页；“…”菜单对视频只有“作废这段”（有 `can_void` 时），没有体长项。
- 待上传项里的视频：用 `files[1].local_path`（封面）显示，角标同照片；点了在播放页直接播 `files[0].local_path`。
- 资料卡封面仍只用照片。

播放页：先显示封面和“正在下载…”；`f.files.download(asset_id)` 拿到临时文件后用 `<video src autoplay show-fullscreen-btn>` 播放；下载失败显示错误和“重试”。同一次打开小程序期间按 `asset_id` 缓存临时路径（模块级 Map），再看不重复下载。离开页面后晚到的下载结果丢弃（沿用会话快照写法）。

鱼列表卡片：`photoText` 改为“N 张照片”，`video_count > 0` 时后面加“ · M 段视频”。

- [ ] **Step 1: 写失败的测试**：详情——视频格子有时长“0:18”、点了跳播放页且参数正确；视频的菜单没有体长项；满 10 段时点“拍视频”只提示不跳转；待传视频格子用封面本机路径；列表“3 张照片 · 1 段视频”和“3 张照片”两例；播放页——下载成功后 `src` 是临时路径，第二次打开同一 `asset_id` 不再调下载；页面卸载后晚到的结果不 setData。
- [ ] **Step 2:** 跑测试确认失败。
- [ ] **Step 3:** 实现。
- [ ] **Step 4:** 跑全部 `tests/koi-*.test.cjs` 通过。
- [ ] **Step 5:** 提交 `feat(miniapp/koi): 成长记录显示和播放鱼视频`。

---

### Task 9: 验收

- [ ] **Step 1:** 后端全链路（本地测试库 + 真实文件，按 Global Constraints 的测试口径）：建 1 条鱼 → 传 1 段真实 mp4（用 `/Users/jamesheden/Desktop/锦鲤/演示视频/` 里任一段，先用本机 ffmpeg 转 720p、取一帧做封面）→ 详情和列表核对 → 别的鱼池员工下载被拒 → 作废 → 把时间往后拨 61 分钟跑一轮 `koi_routine_once` → 三个文件没了、照片文件还在。
- [ ] **Step 2:** 写验收记录 `docs/plans/KOI_FISH_VIDEO_ACCEPTANCE_20261127.md`：上面的结果；以及**需要真机看的清单**（开发者工具里压缩接口不可用）：现场拍 30 秒自动停、相册选 45 秒被拦、压缩后大小、断网拍视频再联网补传、播放与全屏、水产公司“照片”页不变。
- [ ] **Step 3:** 提交 `docs(koi): 鱼的视频验收记录`。

## 上线后（不在本计划的代码范围内，届时逐项和用户确认）

1. 按 DEPLOYMENT 10.23 上线后端与 046；文件目录迁到数据盘（单独确认）。
2. 小程序上传开发版（Claude 做）；隐私指引补“麦克风”、体验版、提审、发布（用户做）。
3. 演示数据：把用户提供的 3 段视频剪到 30 秒以内、转 720p、取封面，登记到“华海锦鲤”：`c337d2…`（紅白，剪到 30 秒）→ K-001，`3ebc5f…`（三色量体长）→ K-002，`2a3267…`（池边三色）→ K-003。其余 5 段是整池鱼，暂不用。
