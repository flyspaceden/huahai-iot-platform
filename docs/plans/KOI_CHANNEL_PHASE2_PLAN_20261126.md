# 锦鲤通道 第 2 步（我的鱼：鱼档案和拍照）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 锦鲤公司的人在小程序“我的鱼”里给每条鱼建档、反复拍照形成成长记录，能换池、改状态、加参赛记录；没网时拍的照片联网后自动补传；别的公司看不到。

**Architecture:** 后端新增四张按公司隔离的表和一组 `/koi/fish…` 接口。鱼照片不进现有“农事照片”库：文件走现有三步上传（票据 → 上传 → 完成），再登记到新表 `farm.koi_fish_photos`，登记时由后端生成一张小图。小程序把“鱼照片”当作现有离线队列里的一条普通“业务记录（带附件）”提交，队列代码不用改。

**Tech Stack:** Python 3 + FastAPI + psycopg3 + PostgreSQL + Pillow（后端）；原生微信小程序（小程序）。

**Spec:** `docs/plans/KOI_CHANNEL_DESIGN_20261125.md` 第 9 节、第 11 节“步骤 2”。品相评分（第 10 节）另写计划。

## 仓库与基线

| 部分 | 目录 | 分支 | 基线 |
|---|---|---|---|
| 后端 | `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-20261125` | `claude/koi-channel`（接着第 1 步往下提交） | b77a88f + 本计划的文档提交 |
| 小程序 | `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126` | `claude/mini-koi`（接着往下提交） | e7d6230 |

本机测试库：容器 `huahai-koi-pg16`（127.0.0.1:55831，库 `huahai_farm_local_20261015`，已到 043），连接串在后端仓库 `.local/farm-dev/owner-dsn`、`runtime-dsn`。迁移手工执行：`psql "$(cat .local/farm-dev/owner-dsn)" -X -v ON_ERROR_STOP=1 -f sql/baseline/next/044_….sql`。

小程序工作目录里 `miniprogram/config.js`、`project.private.config.json`、`project.config.json` 有本机预览用的未提交改动：不要提交、不要还原。一律 `git add <具体文件>`。

## 我替用户定的（计划交付时请用户过目，可推翻）

| # | 决定 | 理由 | 定错的代价 |
|---|---|---|---|
| R1 | 看鱼档案用现有的“看记录”权限（`photos.read`），所有职责默认都有 | 不必再加一个“看”的权限项；和看农事照片同一口径 | 想单独控制“谁能看鱼”时要补一个权限项 |
| R2 | 建档、改资料、换池、改状态、加参赛记录、拍照，共用一个新权限“管理鱼档案（锦鲤）”`koi.fish.manage`；公司管理员、场长、技术员、员工默认有，只看成员没有 | 设计稿 13 节留给实现定；锦鲤场人少，拆细了反而难用 | 想把“拍照”和“改档案”分给不同人时要拆权限 |
| R3 | 一条鱼跟着它所在的鱼池算可见范围：只负责部分鱼池的成员，只看到那些鱼池里的鱼 | 和现有“按负责范围看塘”的规矩一致 | 想让所有人看到全公司的鱼时要放开 |
| R4 | **【用户定 2026-11-26：要能删除】** 鱼档案可以删除。删除后所有人在小程序里都看不到这条鱼、它的照片和参赛记录，编号可以重新用；**数据在库里保留（软删除），照片文件不删**，因为设计稿 9.4 定了鱼照片可用于训练模型。删除要有“撤销照片”权限（`photos.void`，场长、公司管理员默认有），并且要二次确认。删除后不能在小程序里恢复 | 误删照片无法恢复；照片又是训练数据 | 如果用户期望“删除就是真的从服务器删掉、腾出空间”，要改成连文件一起删 |
| R5 | 只有“在养”的鱼能拍新照片、能换池；已出售 / 已淘汰 / 已死亡的不能。状态可以改回“在养” | 离场的鱼不该再有新照片；改回是为了纠正点错 | 无 |
| R6 | 列表和成长记录显示后端生成的小图（最长边 640 像素），点开才取原图 | 现有照片链路没有缩略图，原图一张几 MB，列表会很慢 | 多占约 3% 磁盘 |
| R7 | 磁盘容量提醒：平台后台“系统健康”页的“磁盘”一项变成真实检查，用到八成显示警告、九成显示严重。**不主动发消息** | 现在没有给平台管理员发消息的通道，新建一条通道超出本步范围 | 没人打开健康页就不知道快满了；要主动提醒需另加通道 |
| R8 | **【2026-11-26 用户确认鱼多时四项改进】** 列表分批返回，每批默认 50、最多 100，没有总数上限（原“一次最多 500 条、超出提示用搜索”作废） | 鱼多时一次全取太慢；小程序划到底再取下一批 | 两批之间有人增删、改状态、换池或改编号时可能漏一条或重复一条（小程序按 fish_id 去重；重进页面即恢复） |
| R9 | 照片的拍摄时间：现场拍的用手机当时的时间；从相册选的由用户选日期时间（默认现在） | 相册里的老照片是补录成长记录的主要来源 | 无 |
| R10 | 作废照片 / 参赛记录：本人录的可以作废；别人录的要有“撤销照片”权限（`photos.void`，场长和公司管理员默认有） | 沿用现有照片撤销的口径 | 无 |
| R11 | **【用户定 2026-11-26】** 离场前拍的照片离场后仍可补传登记；已删除的鱼不行 | 没网时拍的照片，补传前鱼被改成已出售等，不该卡在离线队列里；按鱼当前鱼池所在基地业务时区，拍摄日期不晚于离场日期（`status_date`）就放行，之后的 409 `KOI_FISH_NOT_KEEPING`“拍照时这条鱼已经不在养了”；小程序仍不给不在养的鱼拍照入口（R5） | 离场状态之间互改或多次离场时只看最后一次离场日；相册照片的拍摄时间由用户填写 |
| R12 | **【用户定 2026-11-27】** 锦鲤公司的盒子与探头一律走采集登记接入（`collection_service` 部署 + 登记探头），不要先做显式测点绑定再补登记。曲线因探头来源切换（读数函数报 `SCREEN_SOURCE_IDENTITY_REQUIRED`）取不到时：指标详情返回 `series_notice`“探头来源切换中，这段时间的曲线暂不可用”，看板 notices 追加 `source_switching`（INFO）“探头来源切换中，部分曲线暂不可用”，每日摘要按数据不足处理，三处都记日志（原因、塘、指标、时间范围） | 显式绑定和采集登记的读数来源身份不同，不能拼成一条曲线；按规则接入就不会遇到 | 先绑后登记的盒子，切换时间点前后一段时间（最长 30 天范围）曲线为空并显示提示 |

## Global Constraints

- 水产公司（`business_type='AQUACULTURE'`）的界面、接口返回、权限页面、离线队列行为不得有任何变化。改到共用代码（`media.py`、`permissions.py`、`permission_items.py`、小程序 `permissions.js`、`pages/gallery`、`pages/sync`、`custom-tab-bar`）的任务都要带一条“水产不变”的测试。
- 所有 `/koi/fish…` 接口第一步调 `koi_manual.require_koi(tx)`：非锦鲤公司返回 409 `KOI_ONLY`，先于 403 / 404。
- 迁移编号从 `044` 起，配 `rollback/044_*_down.sql`，写法照 `041_koi_manual_readings.sql`：中文头注释、可重复执行、`BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'`、头部写明“不涉及历史投影函数指纹契约（150*/159*/160*）”。不得重定义契约清单里的函数（`sql/postgresql/farm/150_history_projection.sql:82-118`）。
- 新表一律：`organization_id` 外键、`ENABLE + FORCE ROW LEVEL SECURITY`、策略 `company_boundary USING (organization_id = farm.company()) WITH CHECK (同)`、`REVOKE ALL FROM PUBLIC`、对 `huahai_farm_runtime` 只授 `SELECT, INSERT` 和**按列**的 `UPDATE`（照 043 的做法，不授整表 UPDATE、不授 DELETE）。
- 新增农事路由必须同步：`deploy/farm/nginx-farm-route-map.conf.example`、`docs/DEPLOYMENT.md` 新增 10.21 节、`tests/admin/test_farm_deployment_assets.py:67` 的路由总数（现为 251；该用例在 :63 处本来就失败，属已知旧失败，数字照改）。不允许 DELETE 路由。
- 写接口全部用 `tx.command(<路由键>, body, apply)` 做幂等；请求体模型继承 `models.KoiCommand`（同时接受 `command_id` 和 `client_command_id`）。
- 界面和接口文字不出现“夺冠”“概率”“评分”（评分是第 3 步）。
- 不改小程序 `services/queue.js`、`services/files.js`、`components/large-selector`。确实绕不开时只做加法，并补一条水产路径不变的测试。
- 小程序样式只用 `app.wxss` 现有变量；分包页根节点用 `class="page koi-…"`（不用 `screen`，避开全局按钮定宽）；主包组件里并排的小按钮用 `<view aria-role="button">`。
- 小程序每个异步读取都照 `koi/manual/index.js` 的写法：`sequence` + `f.session.matches(scope)` 丢弃过期结果，`AUTH_REQUIRED` 交给 `f.error`。
- 测试只测主要功能。后端：`.venv/bin/python -m pytest <文件> -q`。小程序（在 `miniprogram/` 下）：`node --test --test-reporter=tap ../tests/koi-*.test.cjs` 全过；`node --test --test-concurrency=1 ../tests/*.test.js` 的失败清单与基线相同（61 条旧失败，按名字比）。
- 每个任务一个提交，`feat(koi): …` / `feat(miniapp/koi): …`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`（按实际执行的模型写）。不推送、不部署、不上传小程序。

## Review Focus

设计稿没逐条写、但真实使用里最容易出问题的五种情况。每条的测试已放进对应任务。

1. **没网时拍照，联网后补传；补传到一半超时再重试**：同一张照片只登记一次，不出现两张。（任务 4、10）
2. **鱼在别人负责的鱼池里**：只负责 1 号池的成员，列表里看不到 2 号池的鱼，直接拿照片编号去下载也被拒。（任务 2、4）
3. **鱼池被停用时里面还有鱼**：鱼仍在列表里，能换到别的在用鱼池；不能把鱼换进已停用的鱼池。（任务 3）
4. **传上来的照片是坏文件或超大图**：小图生成失败不影响登记，列表退回用原图；超过 20MB 在小程序端先拦住。（任务 4、10）
5. **公司类型对不上**：水产公司的人调鱼档案接口返回 409；水产公司底部菜单没有“我的鱼”，权限页面看不到“管理鱼档案”。（任务 1、2、7）

---

## 数据与接口总表（各任务共用，名字以此为准）

### 表（迁移 044）

```
farm.koi_fish
  fish_id uuid PK DEFAULT gen_random_uuid()
  organization_id uuid NOT NULL → iot.organizations
  code text NOT NULL            -- 去首尾空格后 1–32 字；部分唯一索引 (organization_id, lower(code)) WHERE deleted_at IS NULL：大小写不同也算重复，已删除的鱼不占编号
  variety text NOT NULL         -- 品种代码，见下
  birth_year smallint NULL      -- CHECK 1980..2100
  sex text NULL                 -- CHECK IN ('MALE','FEMALE')
  origin text NULL              -- CHECK IN ('SELF_BRED','PURCHASED')
  breeder text NULL             -- ≤ 60 字
  note text NULL                -- ≤ 200 字
  unit_id uuid NOT NULL         -- 当前鱼池；FK (organization_id, unit_id) → farm.production_units
  status text NOT NULL DEFAULT 'KEEPING'  -- CHECK IN ('KEEPING','SOLD','CULLED','DEAD')
  status_date date NULL         -- CHECK ((status='KEEPING') = (status_date IS NULL))
  version integer NOT NULL DEFAULT 1
  deleted_at timestamptz NULL, deleted_by uuid NULL   -- 软删除；CHECK ((deleted_at IS NULL) = (deleted_by IS NULL))
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
  UNIQUE (organization_id, fish_id)
  INDEX (organization_id, unit_id), INDEX (organization_id, status)
  runtime: SELECT, INSERT, UPDATE(code, variety, birth_year, sex, origin, breeder, note, unit_id, status, status_date, version, deleted_at, deleted_by)

farm.koi_fish_events              -- 换池和状态变化的流水，只增不改
  event_id uuid PK, organization_id, fish_id（FK (organization_id, fish_id) → koi_fish）
  kind text CHECK IN ('MOVE','STATUS')
  from_value text NULL, to_value text NOT NULL   -- MOVE 存 unit_id 文本，STATUS 存状态代码
  effective_date date NOT NULL
  recorded_by uuid NOT NULL, recorded_at timestamptz DEFAULT clock_timestamp()
  INDEX (organization_id, fish_id, recorded_at)
  runtime: SELECT, INSERT

farm.koi_fish_shows               -- 参赛记录
  show_id uuid PK, organization_id, fish_id（同上复合外键）
  show_name text NOT NULL（1–60 字）, show_year smallint NOT NULL（CHECK 1980..2100）
  class_name text NULL（≤ 40 字，组别）, placing text NOT NULL（1–40 字，名次）
  recorded_by, recorded_at, voided_at NULL, voided_by NULL
  CHECK ((voided_at IS NULL) = (voided_by IS NULL))
  runtime: SELECT, INSERT, UPDATE(voided_at, voided_by)

farm.koi_fish_photos
  photo_id uuid PK, organization_id, fish_id（同上复合外键）
  asset_id uuid NOT NULL        -- FK (organization_id, asset_id) → farm.media_assets；UNIQUE (organization_id, asset_id)
  thumb_asset_id uuid NULL      -- 同上外键；小图，可能没有
  unit_id uuid NOT NULL         -- 拍照时鱼所在的鱼池（快照）
  taken_at timestamptz NOT NULL
  time_source text NOT NULL CHECK IN ('DEVICE','USER_REPORTED')
  length_cm numeric(4,1) NULL   -- CHECK 1.0..150.0
  recorded_by, recorded_at, voided_at NULL, voided_by NULL（同上一致性 CHECK）
  INDEX (organization_id, fish_id, taken_at)
  runtime: SELECT, INSERT, UPDATE(length_cm, voided_at, voided_by)
```

迁移 044 同时登记权限项（写法整段照 041 对 `koi_water` 的处理）：权限项 `koi_fish`、权限码 `koi.fish.manage`、类 2、d 层、标签“管理鱼档案（锦鲤）”；`role_default_items` 给 COMPANY_ADMIN / MANAGER / TECHNICIAN / FARMER；系统任务账号显式拒绝（`farm.ensure_runtime_task_actor` 从 041 整段复制、拒绝清单末尾加 `koi.fish.manage`，并给已有系统任务账号补一行拒绝）。

### 品种代码（后端 `koi_fish.VARIETIES`，顺序即显示顺序）

`KOHAKU 紅白` `SANKE 大正三色` `SHOWA 昭和三色` `SHIRO_UTSURI 白写` `SHUSUI 秋翠` `ASAGI 浅黄` `BEKKO 别甲` `KOROMO 衣` `GOSHIKI 五色` `HIKARI_MUJI 光无地` `HIKARI_UTSURI 光写` `HIKARI_MOYO 光模样` `TANCHO 丹顶` `KINGINRIN 金银鳞` `DOITSU 德国鲤` `KAWARIGOI 变种鲤` `OTHER 其他`

状态标签：`KEEPING 在养` `SOLD 已出售` `CULLED 已淘汰` `DEAD 已死亡`。性别：`MALE 雄` `FEMALE 雌`。来源：`SELF_BRED 自繁` `PURCHASED 购入`。

### 接口（都在 `/api/iot/farm/v1/organizations/{org}` 下，共 13 条，路由总数 251 → 264）

| # | 方法 路径 | 请求 | 返回 `data` | 任务 |
|---|---|---|---|---|
| 1 | GET `/koi/fish-options` | — | `{varieties:[{code,label}], sexes, origins, statuses, pools:[{unit_id,name}], can_manage}`；`pools` = 我看得到的在用鱼池（POND） | 2 |
| 2 | GET `/koi/fish` | `?status=KEEPING\|GONE\|ALL`（缺省 KEEPING；GONE = 三种离场状态）`&unit_id=&q=`（编号包含，忽略大小写）`&variety=`（`VARIETIES` 里的代码，未知 → 422）`&offset=`（缺省 0，< 0 → 422）`&limit=`（缺省 50，1–100，超出 → 422）（variety/offset/limit 为 2026-11-26 用户确认鱼多时四项改进新增） | `{items:[FishRow], total, next_offset, counts:{keeping,total}, can_manage}`，按编号自然排序（复用 `koi_board` 的池名数字排序函数）后取 `[offset, offset+limit)`；`total` = 筛选后总数；还有下一批时 `next_offset` = offset + 本批条数，否则 `null`；`counts` 不受筛选影响；去掉 `truncated` 和 500 条上限（2026-11-26 用户确认鱼多时四项改进） | 2 |
| 3 | POST `/koi/fish` | `{command_id, code, variety, unit_id, birth_year?, sex?, origin?, breeder?, note?}` | `{fish_id, version}` | 2 |
| 4 | GET `/koi/fish/{fish_id}` | — | `{fish:FishRow+{origin,breeder,note,version}, photos:[PhotoRow], shows:[ShowRow], events:[EventRow], can_manage, can_delete}`（`can_delete` = 有 `photos.void`） | 2（photos/shows/events 先返回空数组，任务 3、4 填） |
| 5 | POST `/koi/fish/{fish_id}/profile` | `{command_id, expected_version, code, variety, birth_year, sex, origin, breeder, note}`（整体替换，空值传 null） | `{fish_id, version}` | 2 |
| 6 | POST `/koi/fish/{fish_id}/moves` | `{command_id, unit_id, moved_on}` | `{fish_id, unit_id, version}` | 3 |
| 7 | POST `/koi/fish/{fish_id}/status` | `{command_id, status, status_date?}`（KEEPING 时不带日期，其余必带） | `{fish_id, status, version}` | 3 |
| 8 | POST `/koi/fish/{fish_id}/shows` | `{command_id, show_name, show_year, class_name?, placing}` | `{show_id}` | 3 |
| 9 | POST `/koi/fish-shows/{show_id}/voids` | `{command_id}` | `{show_id, voided:true}` | 3 |
| 10 | POST `/koi/fish/{fish_id}/photos` | `{client_command_id, attachments:[asset_id], taken_at, time_source, length_cm?}`（`attachments` 必须正好 1 个） | `{photo_id, fish_id, asset_id, thumb_asset_id}` | 4 |
| 11 | POST `/koi/fish-photos/{photo_id}/voids` | `{command_id}` | `{photo_id, voided:true}` | 4 |
| 12 | POST `/koi/fish-photos/{photo_id}/length` | `{command_id, length_cm}`（null = 清空） | `{photo_id, length_cm}` | 4 |
| 13 | POST `/koi/fish/{fish_id}/deletion` | `{command_id, confirm_code}`（`confirm_code` 必须等于这条鱼的编号，忽略首尾空格和大小写） | `{fish_id, deleted:true}` | 3 |

```
FishRow  = {fish_id, code, variety, variety_label, birth_year, sex, unit_id, unit_name, unit_active,
            status, status_label, status_date, photo_count, latest_length_cm,
            cover: {photo_id, asset_id, thumb_asset_id, taken_at} | null}   // cover = 未作废里 taken_at 最新的一张
PhotoRow = {photo_id, asset_id, thumb_asset_id, taken_at, length_cm, unit_name, can_void}   // 只列未作废的，按 taken_at 升序
ShowRow  = {show_id, show_name, show_year, class_name, placing, can_void}                   // 只列未作废的，年份倒序
EventRow = {kind, from_label, to_label, effective_date, recorded_at}                        // 标签已翻成池名 / 状态中文
```

已删除的鱼：所有接口都当作不存在（404），列表、计数、选项里都不出现；它的照片和小图下载授权返回 404。

错误码：`KOI_ONLY`(409)；`KOI_FISH_CODE_TAKEN`(409，“这个编号已经用过了”)；`KOI_FISH_NOT_KEEPING`(409，“这条鱼已经不在养了”；照片登记的文案是“拍照时这条鱼已经不在养了”)；`VERSION_CONFLICT`(409，沿用现有)；`VALIDATION_FAILED`(422)；看不到的鱼 / 照片 / 记录一律 404。

权限：GET 要 `photos.read`；所有 POST 要 `koi.fish.manage`，并且鱼当前所在鱼池在本人范围内（`tx.resource("unit", fish.unit_id)`，不在范围 → 404）。可见范围用 `tx.scope_sql("unit", "u")` 对鱼的 `unit_id` 过滤，**不看鱼池是否停用**。

---

### Task 1: 迁移 044 和“管理鱼档案”权限

**Files:**
- Create: `sql/baseline/next/044_koi_fish.sql`、`sql/baseline/next/rollback/044_koi_fish_down.sql`
- Modify: `src/huahai_iot_farm/permissions.py`（权限码、标签）、`src/huahai_iot_farm/permission_items.py`（权限项 `koi_fish`、`KOI_ONLY_ITEMS`、`KOI_ONLY_FARM_CODES`、职责默认）、`src/huahai_iot_farm/local_fixture.py:160`（补码集合）、`src/huahai_iot_farm/runtime.py:272`（启动必需表清单加四张新表）
- Modify tests: `tests/farm/test_task_scopes.py:201-216`（拒绝清单读的迁移路径从 041 改到 044）、`tests/farm/test_permission_items.py:10`（类 2 数量 7 → 8）、`tests/farm/test_role_system_013_postgres.py:67`（镜像）
- Create test: `tests/farm/test_koi_fish_044_postgres.py`

**Interfaces:**
- Produces: 上面“表”一节的四张表；权限码 `koi.fish.manage`；常量 `permission_items.KOI_ONLY_FARM_CODES` 含 `koi.fish.manage`。

- [ ] **Step 1: 写失败的测试** `tests/farm/test_koi_fish_044_postgres.py`（夹具用 `tests/farm/koi_fixtures.py`）：
  - `test_tables_have_forced_rls_and_narrow_grants`：四张表 `relrowsecurity` 和 `relforcerowsecurity` 都为真；`huahai_farm_runtime` 对 `koi_fish_events` 没有 UPDATE，对 `koi_fish_photos` 的 UPDATE 只在 `length_cm, voided_at, voided_by` 三列，四张表都没有 DELETE。
  - `test_fish_code_unique_per_company`：同公司同编号（含只差大小写）第二次插入报唯一冲突；另一家公司同编号可以。
  - `test_status_date_consistency`：`status='SOLD'` 且 `status_date IS NULL` 被 CHECK 拒绝。
  - `test_koi_fish_manage_hidden_for_aquaculture`：水产公司场长的有效权限里没有 `koi.fish.manage`；锦鲤公司的场长、员工有，只看成员没有。
  - `test_rerun_is_noop`：迁移再执行一遍不报错，`role_definitions.version` 不再加一。
- [ ] **Step 2:** 跑测试，确认因表不存在而失败。
- [ ] **Step 3:** 写迁移 044 和回退脚本（回退：删四张表、删权限项和默认、把 `ensure_runtime_task_actor` 恢复成 041 的版本；库里已有鱼档案数据时回退脚本拒绝执行并说明原因）。改 Python 侧权限登记。本机测试库执行迁移。
- [ ] **Step 4:** 跑本文件和 `tests/farm/test_task_scopes.py tests/farm/test_permission_items.py tests/farm/test_role_system_013_postgres.py tests/farm/test_koi_manual_postgres.py`，全过。在迁移执行前后各查一次 `SELECT farm._history_contract_ok()`，结果不变（本机本来就是 false），写进报告。
- [ ] **Step 5:** 提交 `feat(koi): 鱼档案四张表和“管理鱼档案”权限（迁移 044）`。

### Task 2: 鱼档案：选项、列表、建档、详情、改资料

**Files:**
- Create: `src/huahai_iot_farm/koi_fish.py`、`tests/farm/test_koi_fish_postgres.py`
- Modify: `src/huahai_iot_farm/models.py`（请求体）、`src/huahai_iot_farm/api.py`（路由 1–5）、`src/huahai_iot_farm/permissions.py:284-286,373-376`（`route_permission`）、`deploy/farm/nginx-farm-route-map.conf.example`、`tests/admin/test_farm_deployment_assets.py:67`

**Interfaces:**
- Consumes: 任务 1 的表和权限码；`koi_manual.require_koi(tx)`；`tx.scope_sql("unit", alias) -> (sql, params)`；`tx.resource("unit", unit_id)`；`tx.command(key, body, apply)`。
- Produces（`koi_fish.py`）：
  - `VARIETIES: tuple[tuple[str, str], ...]`、`STATUSES`、`SEXES`、`ORIGINS`、`READ = "photos.read"`、`MANAGE = "koi.fish.manage"`
  - `options(tx) -> dict`、`listing(tx, *, status="KEEPING", unit_id=None, q=None) -> dict`、`create(tx, body) -> dict`、`detail(tx, fish_id) -> dict`、`update_profile(tx, fish_id, body) -> dict`
  - `visible_fish(tx, fish_id, *, lock=False) -> dict`：按公司和本人鱼池范围取一条鱼，取不到 `fail("NOT_FOUND", "没有找到这条鱼", 404)`。任务 3、4 都用它。
  - `fish_row(tx, rows) -> list[FishRow]`：把库行整理成 `FishRow`（含池名、封面、照片数、最近体长）。
- `route_permission`：`koi/fish-options`、`koi/fish`、`koi/fish/{id}` 的 GET 返回 `"photos.read"`（不再是 `iot.telemetry.read`）；`koi/fish…`、`koi/fish-photos/…`、`koi/fish-shows/…` 的 POST 返回 `None`（权限在业务里查）。原有 `koi/pools`、`units/{id}/koi/*` 不变。

- [ ] **Step 1: 写失败的测试** `tests/farm/test_koi_fish_postgres.py`：
  - `test_aquaculture_gets_koi_only`：水产公司对路由 1–5 全部 409 `KOI_ONLY`（包括 fish_id 不存在的情况，仍是 409 而不是 404）。
  - `test_create_then_list_and_detail`：建 `K-012`（紅白、1 号池、2025、雌），列表返回 1 条，`variety_label=="紅白"`、`unit_name`、`status_label=="在养"`、`photo_count==0`、`cover is None`；`counts=={"keeping":1,"total":1}`；详情 `version==1`。
  - `test_create_is_idempotent`：同一 `command_id` 重放返回同一个 `fish_id`、`replayed is True`，库里只有一条。
  - `test_duplicate_code_rejected`：已有 `K-012` 时，再建 `" K-012 "`（首尾带空格）和 `"k-012"`（小写）都返回 409 `KOI_FISH_CODE_TAKEN`；存下来的编号是去掉首尾空格后的原样写法。
  - `test_validation`：未知品种、`birth_year=1979`、明年的 `birth_year`、编号 33 个字、`unit_id` 不是 POND 或已停用 → 422 / 404。
  - `test_update_profile_version_conflict`：用旧 `expected_version` 改资料 → 409 `VERSION_CONFLICT`；正确版本成功且 `version` 加一。
  - `test_scope_hides_other_pond_fish`（Review Focus 2）：只负责 1 号池所在分组的员工，列表里没有 2 号池的鱼，`GET /koi/fish/{2 号池的鱼}` 返回 404，`fish-options.pools` 里没有 2 号池。
  - `test_observer_reads_but_cannot_write`：只看成员能列表和看详情，`can_manage is False`，建档 403。
  - `test_other_company_isolated`：另一家锦鲤公司的场长拿这条 `fish_id` 得 404。
  - `test_list_natural_order_and_search`：`K-2, K-10, K-1` 返回顺序 `K-1, K-2, K-10`；`q=k-1` 返回 `K-1, K-10`。
  - `test_route_permission_fish_reads_use_photos_read`（纯函数）：`route_permission("GET", ".../koi/fish")=="photos.read"`，`route_permission("GET", ".../koi/pools")=="iot.telemetry.read"`（不变）。
- [ ] **Step 2:** 跑测试确认失败。
- [ ] **Step 3:** 实现。每个函数第一行 `require_koi(tx)`，再查权限。列表上限 500（多取 1 条判断 `truncated`）（已被鱼多时四项改进取代：改为分批返回，见接口表第 2 条与 R8）。`birth_year` 上限是服务器当前年份（`Asia/Shanghai`）。建档和改编号捕获唯一冲突转成 `KOI_FISH_CODE_TAKEN`。nginx 路由清单加 5 行，路由总数改为 256。
- [ ] **Step 4:** 跑本文件 + `tests/farm -k koi`，全过。
- [ ] **Step 5:** 提交 `feat(koi): 鱼档案的选项、列表、建档、详情和改资料接口`。

### Task 3: 换池、改状态、参赛记录

**Files:**
- Create: `src/huahai_iot_farm/koi_fish_records.py`、`tests/farm/test_koi_fish_records_postgres.py`
- Modify: `src/huahai_iot_farm/koi_fish.py`（`detail` 填 `shows`、`events`）、`models.py`、`api.py`（路由 6–9 和 13）、nginx 路由清单、路由总数 → 261

**Interfaces:**
- Consumes: `koi_fish.visible_fish(tx, fish_id, lock=True)`、`koi_fish.MANAGE`。
- Produces: `move(tx, fish_id, body)`、`set_status(tx, fish_id, body)`、`add_show(tx, fish_id, body)`、`void_show(tx, show_id, body)`、`delete_fish(tx, fish_id, body)`、`shows_of(tx, fish_id) -> list[ShowRow]`、`events_of(tx, fish_id) -> list[EventRow]`。

- [ ] **Step 1: 写失败的测试**：
  - `test_move_updates_pond_and_logs_event`：换到 2 号池后详情 `unit_name=="2号锦鲤池"`，`events[0]=={kind:"MOVE", from_label:"1号锦鲤池", to_label:"2号锦鲤池", effective_date:…}`，`version` 加一。
  - `test_move_rules`：换到同一个池 → 422；换到已停用的池 → 422“这个鱼池已停用”（Review Focus 3）；换到不在本人范围的池 → 404；`moved_on` 是明天 → 422；鱼已出售 → 409 `KOI_FISH_NOT_KEEPING`。
  - `test_fish_in_deactivated_pond_still_listed_and_movable`（Review Focus 3）：把 1 号池停用后，鱼仍在列表里且 `unit_active is False`，可以换到 2 号池。
  - `test_status_change_and_back`：改成 SOLD（带日期）→ 列表 `status=KEEPING` 里没有它、`status=GONE` 里有，`counts.keeping` 减一；改回 KEEPING → `status_date is None`；事件流水两条。SOLD 不带日期、KEEPING 带日期、未来日期 → 422。
  - `test_show_add_and_void`：加一条（全日本总合锦鲤品评会、2026、55 部、部门优胜）→ 详情 `shows` 有它；本人作废后消失；重复作废返回同样结果；别人（没有 `photos.void` 的员工）作废 → 403；场长可以。已出售的鱼也能加参赛记录。
  - `test_commands_idempotent`：换池同一 `command_id` 重放只有一条事件。
  - `test_delete_fish`：场长删除（`confirm_code` 填 `" k-012 "` 也算对）后，列表、`counts`、详情（404）、`fish-options` 里都没有它；再建一条同编号 `K-012` 成功；库里原行还在、`deleted_at` 有值；同一 `command_id` 重放结果相同；`confirm_code` 不对 → 422“编号不对，没有删除”；员工（有 `koi.fish.manage`、没有 `photos.void`）删除 → 403；对已删除的鱼换池 / 改状态 / 加参赛记录 → 404。
- [ ] **Step 2–4:** 确认失败 → 实现（`koi_fish.visible_fish` 和列表一律加 `deleted_at IS NULL`；改鱼时 `SELECT … FOR UPDATE`，`version` 加一；日期上限按鱼池所在基地的业务时区，取法照 `koi_manual` 里对 `measured_at` 的处理）→ 测试全过。
- [ ] **Step 5:** 提交 `feat(koi): 鱼的换池、改状态和参赛记录`。

### Task 4: 鱼照片：登记、小图、作废、补体长、下载授权

**Files:**
- Create: `src/huahai_iot_farm/koi_fish_photos.py`、`tests/farm/test_koi_fish_photos_postgres.py`
- Modify: `src/huahai_iot_farm/media.py`（`UPLOAD_ACTIONS` 加 `koi.fish.manage`；`_asset_access` 加鱼照片分支）、`koi_fish.py`（`detail` 填 `photos`）、`models.py`、`api.py`（路由 10–12）、nginx 路由清单、路由总数 → 264

**Interfaces:**
- Consumes: `koi_fish.visible_fish`；现有上传三步（测试里用 `tests/farm/test_farm_postgres.py:413` 的 `upload()` 工具，`purpose` 用小程序实际会发的 `"DOCUMENT"`）；`service.private_storage_root`。
- Produces:
  - `register(tx, fish_id, body, *, storage_root) -> dict`、`void(tx, photo_id, body)`、`set_length(tx, photo_id, body)`、`photos_of(tx, fish_id) -> list[PhotoRow]`
  - `thumb_asset_id_for(asset_id: UUID) -> UUID`：`uuid5(固定命名空间, "koi-thumb:" + str(asset_id))`，同一张原图永远得到同一个小图编号。
  - `make_thumbnail(source: Path, target: Path) -> dict | None`：Pillow 打开、按 EXIF 摆正、最长边缩到 640、存 JPEG（质量 80、0600 权限、先写临时文件再 `os.link`，目标已存在就直接用）；返回 `{sha256, byte_size}`；Pillow 不可用、解码失败、像素数超过 Pillow 默认上限时返回 `None` 并记日志，不抛错。
  - `media._asset_access` 新分支：素材出现在 `farm.koi_fish_photos` 的 `asset_id` 或 `thumb_asset_id` 里时——照片已作废或鱼已删除 → 404；否则要求 `photos.read` 且该鱼当前鱼池在本人范围内，不满足 → 403 / 404。分支放在“仅上传者可见”的兜底之前。

登记规则：`attachments` 正好 1 个；素材属于本公司、是本人上传的、状态 `VERIFIED`、`content_type` 是 `image/jpeg` 或 `image/png`、没被别的鱼照片用过（否则 422 / 409）；鱼必须在养（否则 `KOI_FISH_NOT_KEEPING`）（离场前拍的除外，见 R11）；`taken_at` 不晚于现在 + 5 分钟；`length_cm` 1.0–150.0、最多一位小数。小图的 `farm.media_assets` 行：`uploaded_by` = 当前用户、`client_asset_id` = 小图编号、`upload_state='VERIFIED'`、`object_key` = 小图编号、`upload_purpose` NULL，用 `ON CONFLICT DO NOTHING`。`unit_id` 快照取登记时鱼的当前鱼池。

- [ ] **Step 1: 写失败的测试**：
  - `test_register_makes_thumbnail_and_shows_in_detail`：上传一张 1200×1800 的测试 JPEG 并登记（带 `length_cm=48`）；返回里 `thumb_asset_id` 不为空；详情 `photos` 有 1 条；列表里 `photo_count==1`、`latest_length_cm==48.0`、`cover.thumb_asset_id` 等于它；小图文件存在且最长边 ≤ 640。
  - `test_register_replay_does_not_duplicate`（Review Focus 1）：同一个 `client_command_id` 再提交一次 → 返回同一个 `photo_id`、`replayed is True`，库里一条照片、一行小图素材；`GET /sync/receipts/{client_command_id}` 能取回这条回执。
  - `test_broken_image_registers_without_thumbnail`（Review Focus 4）：文件头是 JPEG 魔数但内容损坏（能通过现有“完成”步骤的魔数校验）→ 登记成功，`thumb_asset_id is None`。
  - `test_other_member_can_download_within_scope`（Review Focus 2）：员工 A 传的照片，场长能对原图和小图调 `POST /media/{id}/access-url` 成功；只负责别的鱼池的员工得 403 或 404；另一家公司的人得 404。
  - `test_deleted_fish_photos_not_downloadable`：鱼被删除后，它的原图和小图申请下载地址都是 404；鱼照片不能再登记到已删除的鱼（404）。
  - `test_void_hides_photo_and_blocks_download`：作废后详情里没有它、`photo_count` 归零、封面换成上一张；再要下载地址 → 404。别人作废需要 `photos.void`。
  - `test_set_length`：补填 `52.5` 成功；`0`、`151`、`48.25` → 422；作废的照片不能改。
  - `test_register_rules`：`attachments` 两个 / 零个 → 422；用别人上传的素材 → 403 / 404；用 PDF 素材 → 422；同一素材登记到第二条鱼 → 409；鱼已出售 → 409 `KOI_FISH_NOT_KEEPING`（离场前拍的除外，见 R11）；`taken_at` 是明天 → 422。
  - `test_upload_gate_allows_koi_fish_manage`：只有 `koi.fish.manage`（没有 `photos.submit`）的成员能申请上传票据。
  - `test_aquaculture_photo_library_unchanged`（水产不变）：水产公司 `GET /photos` 的返回里不出现任何鱼照片；水产员工的上传票据权限判断与基线相同。
- [ ] **Step 2–4:** 确认失败 → 实现 → 本文件 + `tests/farm/test_farm_postgres.py -k photo` + `tests/farm/test_media_header_access.py` 全过。
- [ ] **Step 5:** 提交 `feat(koi): 鱼照片登记、小图、作废和补体长，照片按鱼池范围授权下载`。

### Task 5: 磁盘容量检查接到平台后台“系统健康”

**Files:**
- Modify: `src/huahai_iot_admin/postgres_operations.py:300-315`（`disk` 组件）以及它拿到存储目录所需的最小接线（先读 `operations.py:206-240` 和该类的构造处，目录从已有的农事服务 `private_storage_root` 传入，不新增环境变量）
- Create/Modify test: `tests/admin/` 下现有健康接口的测试文件里加用例（先 `grep -rn "DISK_PROBE_NOT_CONFIGURED" tests/` 找到位置）

**Interfaces:**
- Produces: 纯函数 `disk_component(path: Path | None, now) -> dict`，返回 `{"component":"disk","status":…,"reason_code":…,"checked_at":…,"evidence":{"used_percent":int,"free_bytes":int,"total_bytes":int}}`。
  - 没配置目录 → 保持现状 `UNVERIFIED / DISK_PROBE_NOT_CONFIGURED`。
  - 用量 < 80% → 该文件里其它组件表示“正常”的那个状态值，`reason_code` 用其它组件正常时的写法。
  - 80% ≤ 用量 < 90% → 表示“警告 / 降级”的状态值，`reason_code="DISK_USAGE_HIGH"`。
  - ≥ 90% → 表示“故障 / 严重”的状态值，`reason_code="DISK_USAGE_CRITICAL"`。
  - `os.statvfs` 抛错 → `UNVERIFIED / DISK_PROBE_FAILED`。
  - 状态值必须用该接口已有的词，不发明新词（admin-web 健康页按现有词显示）。`evidence` 不带目录路径。

- [ ] **Step 1: 写失败的测试**（用假的 `statvfs` 结果）：79% → 正常；80% → 警告 + `DISK_USAGE_HIGH`；90% → 严重 + `DISK_USAGE_CRITICAL`；抛 `OSError` → `DISK_PROBE_FAILED`；`path=None` → 与现在完全相同的返回。
- [ ] **Step 2–4:** 确认失败 → 实现 → 该测试文件全过。
- [ ] **Step 5:** 提交 `feat(admin): 系统健康页的磁盘一项改为真实检查，八成警告九成严重`。

### Task 6: 部署文档

**Files:**
- Modify: `docs/DEPLOYMENT.md`（在第 11 节“备份”之前新增 10.21）

- [ ] **Step 1:** 写 10.21“锦鲤鱼档案（迁移 044）”，照 10.16–10.20 的写法，包含：执行命令和前后核对 `farm._history_contract_ok()`；**顺序：先执行 044，紧接着切后端代码**（新代码启动时检查四张新表，缺表会启动失败；旧代码不认识新权限项）；13 条新路由要同步到网关路由清单；小图存在同一个私有目录、文件名是小图编号；磁盘检查在“系统健康”页；回退顺序（先切回旧代码，再执行 `044_koi_fish_down.sql`，有鱼档案数据时回退脚本会拒绝）；小程序后上。
- [ ] **Step 2:** 提交 `docs(koi): 部署手册补鱼档案一节`。

---

### Task 7: 底部菜单“我的鱼”、鱼列表、分包页占位

**Files（小程序仓库）:**
- Create: `miniprogram/services/koi-fish.js`、`miniprogram/components/koi-fish-list/{index.js,index.json,index.wxml,index.wxss}`、`tests/koi-fish-service.test.cjs`、`tests/koi-fish-list.test.cjs`
- Create（占位，任务 8–10 填内容；每个页面四个文件，wxml 先只有一行“正在建设”）：`miniprogram/koi/fish/detail/`、`koi/fish/edit/`、`koi/fish/status/`、`koi/fish/show/`、`koi/fish/photo/`
- Modify: `miniprogram/app.json`（`subPackages` 里 koi 的 `pages` 加上面五个）、`miniprogram/services/permissions.js:10-12`（`KOI_TABS` 加 id 2）、`miniprogram/custom-tab-bar/index.wxss`（`.nav-koi-fish` 图标）、`miniprogram/pages/gallery/{index.js,index.json,index.wxml}`（锦鲤分流）、`tests/koi-tabs.test.cjs:16-19`

**Interfaces:**
- Consumes: 后端接口 1、2。
- 本计划里写的 `f.files`、`f.queue`、`f.api` 是指 `services/farm.js` 导出的文件、离线队列、接口三个对象；实际属性名以 `services/farm.js` 为准（先读它的导出）。
- Produces（`services/koi-fish.js`，主包，路径不带公司前缀，由 `f.api` 自动加）：
  - `api.options(f)`、`api.list(f, {status, unitId, q})`、`api.create(f, body)`、`api.detail(f, id)`、`api.updateProfile(f, id, body)`、`api.move(f, id, body)`、`api.setStatus(f, id, body)`、`api.addShow(f, id, body)`、`api.voidShow(f, showId, commandId)`、`api.voidPhoto(f, photoId, commandId)`、`api.setLength(f, photoId, body)`
  - `photoPath(fishId) -> '/koi/fish/' + enc(fishId) + '/photos'`（离线队列提交用的路径）
  - `fishLine(row) -> string`：`"2025 年生 · 雌 · 1号锦鲤池 · 体长 48 cm"`，缺哪项省哪项；鱼池已停用时池名后加“（已停用）”。
  - `fishTitle(row) -> string`：`"K-012 · 紅白"`。
  - `photoCaption(photo) -> {date:"2026/11", note:"48 cm"}`。
  - `thumbOf(photoOrCover) -> asset_id`：有 `thumb_asset_id` 用它，否则用 `asset_id`。
  - `MAX_PHOTO_BYTES = 20000000`。
- `KOI_TABS` 变成 `[{id:0,…'鱼池',icon:'koi-pool'},{id:2,pagePath:'/pages/gallery/index',text:'我的鱼',icon:'koi-fish'},{id:3,…'我的',icon:'3'}]`；水产分支的返回值与改动前逐项相同。
- `pages/gallery`：`reload` 一开始 `if (f.isKoi()) return this.reloadKoi()`（写法照 `pages/home/index.js:80,110-122`）：`f.tab(this,2)`、标题“我的鱼”、`setData({isKoi:true}, () => this.selectComponent('#fish').reload())`；从锦鲤切回水产时 `isKoi:false`、标题改回“农事照片”。wxml 里 `<koi-fish-list wx:if="{{isKoi}}" id="fish"/>`，原内容包进 `<block wx:else>`。

鱼列表组件（`styleIsolation: apply-shared`）：
- 顶部一行：`在养 N 条 · 已建档 M 条`；有 `can_manage` 时右侧“新建鱼档案”（进 `/koi/fish/edit/index`）。
- 筛选：三个可点的标签“在养 / 已离场 / 全部”（默认在养）；一个搜索框“按编号找”（输入停 300 毫秒后查）。
- 每条鱼一张卡片：左侧小图（96rpx × 144rpx，`f.files.download(thumbOf(cover))` 取到临时文件再显示，同时最多 4 个下载，下载失败显示占位底色；没有照片显示“还没拍照”）、`fishTitle`、`fishLine`、`N 张照片`；不在养的在标题旁加状态标签。点卡片进 `/koi/fish/detail/index?fish_id=…`。
- 三种状态：读取中“正在读取鱼档案…”；空“还没有鱼档案” + 有权限时“新建第一条”；出错用 `.ui-feedback.is-error` + 重试。`truncated` 时底部提示“只显示前 500 条，请用编号搜索”（已被鱼多时四项改进取代：改为划到底分批加载，见 R8）。
- 每次页面显示都重新读取（照片数、封面会变）；用 `sequence` + 会话快照丢弃过期结果。

- [ ] **Step 1: 写失败的测试**：
  - `koi-tabs.test.cjs`：锦鲤 `[[0,'鱼池'],[2,'我的鱼'],[3,'我的']]`、图标 `['koi-pool','koi-fish','3']`；水产四项与基线相同（水产不变）。
  - `koi-fish-service.test.cjs`：每个 `api.*` 发出的方法和路径；`fishLine` 的四种缺项组合和“（已停用）”；`thumbOf` 两种情况；`photoCaption`。
  - `koi-fish-list.test.cjs`：读取成功渲染出条数和卡片数据；切到“已离场”带 `status=GONE` 重新请求；搜索带 `q`；`can_manage=false` 时没有新建入口（数据层断言）；读取失败显示错误并可重试；旧请求晚到被丢弃；水产公司进 `pages/gallery` 仍请求 `/photos`、不请求 `/koi/fish`（水产不变）。
- [ ] **Step 2–4:** 确认失败 → 实现 → `node --test --test-reporter=tap ../tests/koi-*.test.cjs` 全过；`.js` 全量失败清单与基线相同（`tests/tab-bar-tokens.test.js` 必须仍通过）。
- [ ] **Step 5:** 提交 `feat(miniapp/koi): 底部菜单加“我的鱼”，鱼列表`。

### Task 8: 鱼档案详情页（含换池、成长记录）

**Files:** `miniprogram/koi/fish/detail/*`（填内容）、`tests/koi-fish-detail-page.test.cjs`

**Interfaces:**
- Consumes: `koiFish.api.detail / options / move / voidPhoto / setLength / voidShow`、`koiFish.photoPath`、`f.queue.list() / subscribe()`、`f.files.download`、`components/large-selector`、`components/date-only-picker`。

页面内容（从上到下）：
1. 资料卡：封面小图、`fishTitle`、`fishLine`、状态标签；来源 / 生产者 / 备注有值才显示。
2. 操作（`can_manage` 才显示；不在养时“拍新照片”“换池”不显示）：主按钮“拍新照片”（进 `/koi/fish/photo/index?fish_id=&code=`）；次按钮“加参赛记录”（`/koi/fish/show/index?fish_id=`）、“换池”（large-selector 选鱼池，选项来自 `options.pools`、去掉当前池；选完弹确认“把 K-012 从 1号锦鲤池 换到 2号锦鲤池？”，日期用今天）、“改状态”（`/koi/fish/status/index?fish_id=&status=`）、“编辑资料”（`/koi/fish/edit/index?fish_id=`）。
3. 成长记录：四列网格，每格小图 + `photoCaption` 的日期和体长；按拍摄时间从早到晚。点小图 → 下载原图后 `wx.previewImage`。长按（或点格子右上角“…”）出菜单：“补填体长 / 改体长”（`wx.showModal` 的 `editable`，校验 1–150、最多一位小数）、`can_void` 时“作废这张”（二次确认）。没有照片时显示“还没有照片，拍第一张”。
4. **待上传的照片**：`f.queue.list()` 里 `path === koiFish.photoPath(fishId)` 且 `state !== 'SYNCED'` 的项，排在成长记录最后，用本机文件 `files[0].local_path` 显示，角标“待上传”（`NEEDS_ATTENTION` 时角标“上传失败”，点了进 `/pages/sync/index`）。页面 `onShow` 订阅队列变化、`onHide` 退订；某项变成 `SYNCED` 时重新读详情。
5. 参赛记录：每条“2026 全日本总合锦鲤品评会 · 55 部 · 部门优胜”，`can_void` 时可作废。没有时不显示这一块的列表，只留“加参赛记录”按钮。
6. 变动记录：`events` 逐条“2026-11-20 从 1号锦鲤池 换到 2号锦鲤池”“2026-11-26 状态改为 已出售”。
7. 页面最底部，`can_delete`（详情接口返回，= 有 `photos.void`）时显示文字按钮“删除这条鱼的档案”（危险色）：弹窗写明“删除后所有人都看不到这条鱼、它的照片和参赛记录，不能恢复。请输入编号 K-012 确认”，用 `wx.showModal` 的 `editable` 输入编号；输入对了才发 `POST /koi/fish/{id}/deletion`，成功后提示“已删除”并返回鱼列表。输错提示“编号不对，没有删除”，不发请求。

- [ ] **Step 1: 写失败的测试**：删除：输错编号不发请求；输对发出带 `command_id`、`confirm_code` 的请求并返回列表；`can_delete=false` 时没有删除按钮。读取成功后的视图数据（标题、成长记录条数和顺序、参赛记录文字）；不在养时没有“拍新照片”“换池”；`can_manage=false` 时没有任何操作；换池发出 `POST /koi/fish/{id}/moves`（`unit_id`、`moved_on` 是今天、带 `command_id`）且同一次确认重试用同一个 `command_id`；队列里有这条鱼的待传照片时出现在成长记录末尾并带“待上传”，别的鱼的不出现；队列项变 `SYNCED` 触发重新读取；补体长输入 `48.25` 被拦、`48.5` 发出请求；页面离开后晚到的结果被丢弃。
- [ ] **Step 2–5:** 确认失败 → 实现 → koi 测试全过 → 提交 `feat(miniapp/koi): 鱼档案详情页，成长记录和换池`。

### Task 9: 建档 / 编辑页、改状态页、参赛记录页

**Files:** `miniprogram/koi/fish/edit/*`、`koi/fish/status/*`、`koi/fish/show/*`、`tests/koi-fish-forms.test.cjs`

**Interfaces:**
- Consumes: `koiFish.api.options / create / detail / updateProfile / setStatus / addShow`。表单写法照 `koi/manual/index.js`（指纹不变复用同一个 `command_id`，成功后清空）和 `pages/reports/materials/edit/index.wxml:9-40`。

- **edit**（有 `fish_id` 是编辑，没有是新建）：编号（必填，文本，≤ 32 字）、品种（必选，large-selector，选项来自 `options.varieties`）、所在鱼池（新建时必选，来自 `options.pools`；只有一个鱼池时自动选中；**编辑时不显示**，换池在详情页做）、出生年份（选填，large-selector：今年往前 30 年）、性别（选填，芯片：雄 / 雌 / 不清楚 → null）、来源（选填，芯片：自繁 / 购入 / 不填）、生产者（选填，来源选了“购入”才显示）、备注（选填）。保存：新建成功 `wx.redirectTo` 到详情页；编辑成功 `wx.navigateBack`。`KOI_FISH_CODE_TAKEN` 时在编号下面显示“这个编号已经用过了”；`VERSION_CONFLICT` 时提示“资料已被别人改过，已为你刷新”并重新读取。
- **status**：四个芯片（在养 / 已出售 / 已淘汰 / 已死亡，当前状态预选）；选了非“在养”时出现日期（date-only-picker，默认今天，不能选未来；`timeZone` 取法照 `koi/manual/index.js:28`）；选“已死亡”“已淘汰”时保存前二次确认。成功后返回详情。
- **show**：比赛名（必填）、年份（必选，今年往前 30 年，默认今年）、组别（选填）、名次（必填）。成功后返回详情。

- [ ] **Step 1: 写失败的测试**：新建发出的请求体字段齐全且空项为 null；缺编号 / 品种 / 鱼池时不发请求并提示；编辑带 `expected_version`；编号重复的错误显示在编号下；保存失败后原样重试用同一个 `command_id`，改了内容换新的；改状态选“已出售”带 `status_date`、选“在养”不带；参赛记录请求体；只有一个鱼池时自动选中。
- [ ] **Step 2–5:** 确认失败 → 实现 → koi 测试全过 → 提交 `feat(miniapp/koi): 鱼的建档、编辑、改状态和参赛记录页面`。

### Task 10: 拍照页（拍摄指引 + 离线补传）

**Files:** `miniprogram/koi/fish/photo/*`、`miniprogram/koi/fish/photo/guide.png`（示意图）、`scripts/generate-koi-guide.py`（用 Pillow 画示意图，可重复生成）、`miniprogram/pages/sync/index.js` 和 `index.wxml`（只加“鱼照片”的叫法）、`tests/koi-fish-photo-page.test.cjs`

**Interfaces:**
- Consumes: `f.files.capture(sourceType, ['image'], 1)`（返回的文件对象带 `local_path`、`size`、`device_capture_at`）、`f.queue.add({path, payload, files, kind:'record', requiredAttachments:true})`、`f.queue.synchronize()`、`koiFish.photoPath`、`koiFish.MAX_PHOTO_BYTES`、`components/record-time`。
- 离线队列的行为（**已核对 `services/queue.js:109-190`，不用改队列**）：`kind:'record'` 的项会把 `client_command_id` 写进请求体；补传时先逐个上传文件，再把素材编号放进 `payload.attachments`，然后 `POST path`；发送过又没拿到回执的，重试前先查 `GET /sync/receipts/{id}`。这正好对上后端接口 10。

页面流程（进页面要 `fish_id`、`code` 两个参数，**全程不依赖网络**）：
1. 拍摄指引（每次进来都显示在页面上半部分）：示意图 + 五条：蓝盆、正上方俯拍、只拍一条鱼、整条鱼入镜、头朝上。
2. 两个按钮：“拍照”（`['camera']`）、“从相册选”（`['album']`）。
3. 选好后显示预览（本机文件）、体长输入（选填，“体长（厘米），现在不量也可以，以后能补”）、拍摄时间：现场拍的显示“刚刚拍的”且不可改，`time_source='DEVICE'`、`taken_at` = `device_capture_at`；相册选的显示 record-time 选择器（默认现在、不能选未来），`time_source='USER_REPORTED'`。“重新选”可以换一张。
4. “保存”：文件超过 `MAX_PHOTO_BYTES` → 提示“照片超过 20MB，请换一张”，不入队；体长不合规 → 提示；否则 `queue.add(...)`（`payload = {taken_at, time_source, length_cm}`，`length_cm` 没填传 null），随后调 `queue.synchronize()`（不等结果、吞掉它的异常），提示“已保存，联网后自动上传”或“已保存，正在上传”，返回详情页。
5. 保存按钮在入队期间禁用，防止连点入队两次。

示意图：`scripts/generate-koi-guide.py` 画一张 600×400 的 PNG（蓝色圆盆、盆里一条头朝上的鱼的剪影、正上方一个相机图标和向下的箭头），输出到 `miniprogram/koi/fish/photo/guide.png`，文件不超过 40KB。放在 koi 分包里，**不要放进 `assets/ui`**（那里的生成脚本断言正好 33 张图）。

`pages/sync`：`kind==='record'` 且路径形如 `/koi/fish/…/photos` 的项，标题显示“鱼照片”（原来会显示“业务记录”）；其它项的显示和重试逻辑一律不变。先读 `pages/sync/index.js:11-30` 确认这类项允许重试；如果那里按路径判权限把它拦住，就按 `koi.fish.manage` 放行，并在报告里写明。

- [ ] **Step 1: 写失败的测试**：
  - 现场拍：入队一条 `{path:'/koi/fish/<id>/photos', kind:'record', files:[1 个], payload:{taken_at:<device_capture_at>, time_source:'DEVICE', length_cm:48, client_command_id:<项的 id>}}`。
  - 相册选：`time_source:'USER_REPORTED'`，`taken_at` 是选择器的值；选未来时间不能保存。
  - 没网（`f.api` 全部失败）：仍能入队并返回，队列项状态 `LOCAL_ONLY` 或 `RETRYABLE_ERROR`，没有抛错到页面（Review Focus 1）。
  - 用测试夹具把网络恢复后调 `f.queue.synchronize()`：依次发出 上传票据（`purpose:'DOCUMENT'`）→ 上传 → 完成 → `POST /koi/fish/<id>/photos`，请求体里 `attachments` 有 1 个素材编号、`client_command_id` 等于项的 id；项变成 `SYNCED`。
  - 第一次 `POST` 超时（标记 `retryable`）后再同步：先发 `GET /sync/receipts/<id>`，回执存在时**不再** `POST`、不再重新上传文件（Review Focus 1）。
  - 21MB 的文件：提示并且不入队（Review Focus 4）。体长 `0`、`151`、`48.25` 被拦。
  - 连点两次保存只入队一条。
  - `pages/sync`：鱼照片项标题是“鱼照片”；一条水产的 `/production/events` 记录项标题和按钮与基线相同（水产不变）。
- [ ] **Step 2–5:** 确认失败 → 实现 → koi 测试全过、`.js` 全量失败清单与基线相同 → 提交 `feat(miniapp/koi): 鱼的拍照页，拍摄指引和离线补传`。

### Task 11: 联调验收

**Files:** Create `docs/plans/KOI_CHANNEL_PHASE2_ACCEPTANCE_<日期>.md`（后端仓库）

用本机预览环境（后端 `127.0.0.1:8941`，起法见第 1 步验收记录；预览公司“华海锦鲤场（本机预览）”）。不写新功能，只跑和记录；发现的缺陷按严重程度列出。

- [ ] **Step 1:** 后端全链路（真实接口、真实文件）：建 3 条鱼（最后删掉其中一条，核对列表和照片下载都看不到它） → 各传 2 张照片（一张现场时间、一张补录的旧日期）→ 换池 → 一条改“已出售” → 加参赛记录 → 作废一张照片。逐步核对列表和详情的返回。记录列表接口在 200 条鱼、每条 3 张照片时的耗时（目标 2 秒内）。
- [ ] **Step 2:** 隔离：另一家锦鲤公司、只负责别的鱼池的员工、只看成员、水产公司，四种身份分别调 13 条接口，结果与“权限”一节一致。
- [ ] **Step 3:** 回退演练：在测试库的副本上执行 `044_koi_fish_down.sql`（空表时成功、有数据时拒绝）→ 再执行 044，`pg_dump -s` 前后一致。
- [ ] **Step 4:** 测试汇总：后端 `tests/farm -k koi`、`tests/farm/test_farm_postgres.py -k photo`、`tests/admin`（与基线失败清单比）；小程序 koi 测试全过、`.js` 全量与基线失败清单相同。
- [ ] **Step 5:** 列出需要人在微信开发者工具里看的清单（菜单三项、鱼列表、详情页成长记录、拍照页指引图、断网拍照再联网、水产公司“照片”页不变），连同缺陷一起写进验收记录并提交。

---

## 任务顺序和可以同时做的

- 后端：1 → 2 →（3、4 都要改 `api.py`、`models.py`、`koi_fish.py`、路由清单，**先后做**：3 再 4）。5、6 互不相干：5 可以和 2–4 同时做；6 等 4 完成后做。
- 小程序：7 先做（它把分包页面的占位和 `app.json` 一次登记好）→ 8、9、10 各自只改自己的页面目录，可以**同时做**（10 另改 `pages/sync`，8、9 不碰）。
- 后端 1–2 和小程序 7 可以同时开工（接口形状以上面“接口”表为准）。
- 11 最后做。全部做完后做一次整体最终审查。

## 这一步不做的

- 品相评分、评分入口、模型对接（第 3 步）。
- 把照片导出去训练模型的工具（设计稿 9.4 已允许使用，导出等模型侧需要时再做）。
- 恢复已删除的鱼档案；批量建档；扫码 / 芯片识别鱼。
- 平台后台或电脑端的鱼档案页面。
- 主动给平台管理员发磁盘告警消息（见 R7）。
