# 锦鲤通道第 2 步（我的鱼）联调验收记录（2026-11-26）

- 后端：`claude/koi-channel` @ `6339796`（第 1 步验收基线 `b77a88f`），迁移 044（含小图索引）。
- 小程序：`claude/mini-koi` @ `136bde0`（已合并 Task 7–10；水产基线 `e7d6230`）。
- 测试库：本机容器 `huahai-koi-pg16`（127.0.0.1:55831，库 `huahai_farm_local_20261015`，已到 044）。
- 预览后端：127.0.0.1:8941（`create_farm_app` + `local_test_mode`，运行账号连接），验收期间一直在跑，没有停或重启。
- 没有部署、推送、上传小程序；没有改任何产品代码。验收脚本在 `/private/tmp/claude-501/koi15/`（不提交）。

## 结论

| 结果 | 数量 |
|---|---|
| PASS | 全部自动检查（Step 1 共 71 项、Step 2 共 6 组 × 14 项、Step 3 共 6 项、Step 4 共 7 项） |
| FAIL | 0（产品缺陷）；Step 1 有 1 项是验收脚本自己的期望值写错，改正后 PASS，见 S1.72 |
| NOT RUN | 小程序界面走查（第五节，需要人看）；`test_effective_permissions.py` 在 55811 上跑（那个库没有 040–044，见 E4） |

没有发现高 / 重要级别缺陷。只有两条小问题和几条观察，见第七节。

## 留给用户在小程序里看的样例（预览公司“华海锦鲤场（本机预览）”，场长身份）

| 编号 | 品种 | 现在 | 照片 | 其他 |
|---|---|---|---|---|
| K-001 | 紅白 | 在养，**3 号锦鲤池**（从 1 号池换过来，有一条换池记录） | 2 张：补录的 2025-06-01（体长 32.5）、现场拍的（**原图 4000×3000、带 EXIF 方向 6**，体长 45.0，是封面） | 2023 年、雌、购入、大日养鱼场、备注 |
| S-002 | 大正三色 | 在养，1 号锦鲤池 | 2 张：补录的 2025-09-15（补过体长 28.3）、现场拍的（45.0）；另有 1 张已作废的不显示 | **参赛记录 2 条**：上海锦鲤展 2026 第三名、全国锦鲤品评会 2025 35 部 部门优胜（另有 1 条作废的不显示） |
| SH-003 | 昭和三色 | **已出售**（日期为基地今天 2026-11-27），2 号锦鲤池 | 2 张：补录的 2024-11-20、现场拍的 | 只在“已离场 / 全部”里出现；有一条状态记录 |

另有两条编号都叫 `TMP-DEL` 的鱼已删除（第一条带 2 张照片），小程序里看不到；数据和照片文件按 R4 保留在库和私有目录里。
列表顶部应显示“在养 2 条 · 已建档 3 条”。

## 一、后端全链路（预览公司，真实 8941 服务、真实上传三步、真实文件）

脚本 `step1.py`：用 `urllib` 直接打 8941（`POST /auth/local-session {"profile":"farmer"}` → `POST /auth/company-context`）；
照片用 Pillow 现场生成 JPEG，走 `upload-tickets`（`purpose=DOCUMENT`，和小程序一致）→ `PUT …/content` → `complete`（带 sha256）→ 接口 10 登记。

| # | 检查 | 结果 |
|---|---|---|
| S1.01–02 | `fish-options`：17 个品种、4 个状态、10 口在用鱼池按数字排序（1…10 号）、`can_manage=true` | PASS |
| S1.10–11 | 建档 K-001 / S-002 / SH-003 都 201、`version=1`；同一 `command_id` 重放拿回同一 `fish_id` | PASS |
| S1.12 | 编号 `" k-001 "`（大小写、首尾空格不同）→ 409 `KOI_FISH_CODE_TAKEN`“这个编号已经用过了” | PASS |
| S1.13 | 未知品种 → 422 | PASS |
| S1.14–16 | 再建临时鱼 TMP-DEL；列表 4 条、按编号自然排序、`counts={keeping:4,total:4}`、`truncated=false`；没照片时 `cover=null`、`photo_count=0`、`latest_length_cm=null`，`variety_label`/`unit_name`/`unit_active`/`status_label` 正确 | PASS |
| S1.20–21 | 每条鱼 2 张：一张 `USER_REPORTED` 旧日期、一张 `DEVICE` 现场时间；8 次登记全部 201，都有小图编号 | PASS |
| S1.22 | 同一 `client_command_id` 再发一次（模拟补传超时重试）→ 同一 `photo_id`，库里只有一张 | PASS |
| S1.23 | 同一素材换新命令编号再登记 → 409 `KOI_PHOTO_ASSET_USED` | PASS |
| S1.24 | **4000×3000、EXIF 方向 6 的原图，小图下载回来是 480×640 JPEG**（按方向摆正、最长边 640） | PASS |
| S1.25 | 原图下载（`access-url` → 带 `X-Farm-Media-Grant` 头 GET）200，字节与上传完全一致 | PASS |
| S1.26–28 | 第三张照片 201；拍摄时间晚于现在 2 小时 → 422；`attachments` 为空 → 422 | PASS |
| S1.29–33 | 详情 3 张按 `taken_at` 升序；作废一张 → `voided:true`，详情剩 2 张；**作废照片的原图和小图下载授权都 404**；作废照片补体长 404 | PASS |
| S1.34–35 | 补体长 28.3 → 200；28.35（两位小数）→ 422 | PASS |
| S1.36–37 | 列表：K-001 `photo_count=2`、封面是拍摄时间最新的那张（现场拍的）、带小图编号、`latest_length_cm=45`；S-002 作废的那张不计数 | PASS |
| S1.40–42 | K-001 换到 3 号池 → 200、`version=2`；换到同一口池 → 422“这条鱼已经在这个鱼池里了”；换池日期在未来 → 422 | PASS |
| S1.43–45 | 详情：在 3 号池，`events` 1 条 `MOVE` 1号锦鲤池→3号锦鲤池；**旧照片仍显示拍照时的 1 号池**；`fish` 带 `origin/breeder/note/version`，`can_manage`、`can_delete` 都是 true | PASS |
| S1.46–47 | `?unit_id=3号池` 只有 K-001；`?q=s`（忽略大小写包含）→ S-002、SH-003 | PASS |
| S1.48–49 | 改资料 → `version=2`；拿旧版本号再改 → 409 `VERSION_CONFLICT` | PASS |
| S1.50–54 | 加两条参赛记录 201；年份超过今年 → 422；作废一条 → 详情只剩 1 条、`can_void=true`；再加一条后按年份倒序 2026、2025 | PASS |
| S1.60–61 | 改“已出售”不带日期 → 422；带日期 → 200 | PASS |
| S1.62–63 | 已出售的鱼登记照片、换池 → 都 409 `KOI_FISH_NOT_KEEPING` | PASS |
| S1.64 | 默认（在养）列表不含 SH-003 | PASS |
| S1.65–68 | `GONE` 只有 SH-003（“已出售”+日期）；`ALL` 4 条；SH-003 `events` 1 条 `STATUS` 在养→已出售；已出售的鱼照片照常可看 | PASS |
| S1.70–71 | 删除：确认编号不对 → 422“编号不对，没有删除”；`"  tmp-del "`（忽略大小写和首尾空格）→ 200 `deleted:true` | PASS |
| S1.72 | 删除后 `ALL` 列表不含 TMP-DEL，`counts={keeping:2,total:3}` | PASS（脚本期望值误写成 `keeping:3`，实际 2 是对的：SH-003 已出售） |
| S1.73–75 | 删除后详情 404；**它的 2 张原图和 2 张小图下载授权全部 404**；改资料、换池、作废它的照片都 404 | PASS |
| S1.76–77 | 删除后编号 TMP-DEL 能重新建档；重建的那条再删掉 | PASS |
| S1.78 | 库里核对：两条 TMP-DEL 都是 `deleted_at` 非空（软删除），第一条的 2 张照片行还在，原图 / 小图文件仍在私有目录（0600） | PASS |
| S1.80 | 最终 `ALL` 列表正好 K-001 / S-002 / SH-003，各 2 张照片 | PASS |

说明：第一次跑 `step1.py` 时脚本按 `error.code` 取错误码（实际字段是 `reason_code`），跑到 S1.12 判断失误、在建 TMP-DEL 处中止，
当时已建了 4 条鱼、传了 18 个素材。用库属主把这次留下的鱼档案四张表的行、18 个素材行和私有目录里的对应文件**硬删**后重跑，上表是第二次的完整结果。

### 性能：200 条鱼 × 3 张照片

在**单独新建的锦鲤公司**里测（`perf.py`），不碰预览公司：

- 公司 `d3e60894-73af-48cb-b231-f1a2e12aff35`（“锦鲤性能验收公司af0586”），一个基地、两个分组、5 口池（1–4 号在“一区”，5 号在“二区”）、
  一个场长（全公司）、一个只负责二区的养殖员（供 Step 2）。
- 数据全部走真实接口：200 条鱼（P-001…P-200，每口池 40 条），每条 3 张 800×600 JPEG，走完上传三步 + 登记 + 生成小图，共 600 张，建完用了 251 秒。
- 计时用 `create_farm_app`（运行账号连接）+ `TestClient`，每个请求连调 5 次：

| 请求 | 返回条数 | 耗时（秒） | 结果 |
|---|---|---|---|
| `GET …/koi/fish?status=ALL` | 200 | 0.123 / 0.091 / 0.089 / 0.096 / 0.103 | PASS（目标 2 秒） |
| `GET …/koi/fish`（默认在养） | 200 | 0.152 / 0.132 / 0.107 / 0.102 / 0.100 | PASS |
| `GET …/koi/fish?q=P-1` | 100 | 0.079–0.243 | PASS |
| `GET …/koi/fish?unit_id=1号池` | 40 | 0.085–0.184 | PASS |
| `GET …/koi/fish/{id}`（3 张照片 + 1 条参赛记录） | — | 0.086–0.126 | PASS |

每行都有 `cover.thumb_asset_id`、`photo_count=3`。测完 Step 2 后把这家公司改成 `status='INACTIVE'`（`business_type` 仍是 `KOI`），数据都留着：
200 条鱼、601 张照片（含 Review Focus 4 的一张坏文件）、1 条参赛记录、1 条换池记录；素材文件在 `/private/tmp/claude-501/koi15/media`。

### Review Focus 3 / 4 补充（性能公司里，`extra.py`）

| # | 检查 | 结果 |
|---|---|---|
| RF3-1 | 把 4 号池临时停用：池里 40 条鱼仍在列表，`unit_active=false`；`fish-options` 的鱼池里没有 4 号池 | PASS |
| RF3-2 | 停用池里的鱼换到在用的 1 号池 → 200 | PASS |
| RF3-3 | 把鱼换进停用池 → 422“这个鱼池已停用”；在停用池建档 → 422“请选择一个在用的鱼池” | PASS（测完 4 号池已改回 ACTIVE） |
| RF4-1 | 上传坏 JPEG（只有文件头）→ 登记 201、`thumb_asset_id=null`；列表封面就是这张、`thumb_asset_id=null`（小程序退回用原图） | PASS |
| RF4-2 | 超过 20MB（20,000,001 字节）取上传票 → 422 | PASS |

## 二、隔离：四种身份 × 13 条接口

脚本 `iso.py`（`create_farm_app` + `TestClient`，运行账号连接）。最后一列“M”是顺带测的照片原图下载授权（`POST …/media/{asset}/access-url`）。
每个写接口都发合法请求体，保证结果来自权限 / 范围判断而不是参数校验。

| 接口 | X① 别家锦鲤公司场长 → 预览公司路径 | X② 别家锦鲤公司场长 → 自己公司路径 + 预览公司的编号 | S 只负责 5 号池的养殖员 → 1 号池的鱼 | V 只看成员 → 预览公司 | A 水产公司养殖员 → 自己公司路径（随机编号 / 预览公司编号） |
|---|---|---|---|---|---|
| 1 GET fish-options | 403 SCOPE_FORBIDDEN | 200（自己的 5 口池） | 200，鱼池只有 5 号池 | 200，10 口池，`can_manage=false` | 409 KOI_ONLY |
| 2 GET fish | 403 | 200（只有自己的 200 条） | 200，只有 5 号池的 40 条 | 200，3 条，`can_manage=false` | 409 KOI_ONLY |
| 3 POST fish | 403 | 404（预览公司的鱼池） | 404（1 号池不在范围） | 403 | 409 KOI_ONLY |
| 4 GET fish/{id} | 403 | 404 | 404 | 200，`can_manage=false`、`can_delete=false` | 409 KOI_ONLY |
| 5 POST profile | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 6 POST moves | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 7 POST status | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 8 POST shows | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 9 POST fish-shows/{id}/voids | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 10 POST photos | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 11 POST fish-photos/{id}/voids | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 12 POST fish-photos/{id}/length | 403 | 404 | 404 | 403 | 409 KOI_ONLY |
| 13 POST deletion | 403 | 404 | **403**（见 L1） | 403 | 409 KOI_ONLY |
| M 原图下载授权 | 403 | 404 | 404 | 200 | 404 |

补充：S 对自己 5 号池里的鱼详情 200；预览公司场长拿性能公司的鱼编号查详情 404。

逐项对照公共约定“权限”一节：GET 要 `photos.read`（四种身份都有）；POST 要 `koi.fish.manage`（只看成员没有 → 403）；
鱼不在本人范围 → 404；非锦鲤公司 409 `KOI_ONLY` 先于 403 / 404（A 列用随机编号和预览公司编号两次都是 409）；
别家公司的鱼 / 照片 / 参赛记录一律 404。全部一致（S 列删除一项的顺序见 L1）。
X① 是现有的公司上下文闸门（令牌里的公司与路径不符）统一 403，不是鱼档案接口自己的判断。

## 三、回退演练（只在临时副本上）

| # | 检查 | 结果 |
|---|---|---|
| C1 | `CREATE DATABASE koi_rb_scratch_20261126 TEMPLATE huahai_farm_local_20261015` 直接成功（8941 每次请求才连库，建库那一刻没有连接），没有停服务 | PASS |
| C2 | 副本里有 205 条鱼、610 张照片、4 条参赛记录、3 条流水；执行 `rollback/044_koi_fish_down.sql` → **拒绝**：“拒绝回退 044：库里已有 822 行鱼档案数据……”，psql 退出码 3，四张表和权限项 `koi_fish` 都还在 | PASS |
| C3 | 清空四张表后再执行回退 → 成功；四张表全部消失，`permission_items` / `role_default_items` 里没有 `koi_fish`，个人调整里没有 `koi.fish.manage`，`farm.ensure_runtime_task_actor` 定义里不再含 `koi.fish.manage`；再执行一遍回退也成功（可重复） | PASS |
| C4 | 再执行 `044_koi_fish.sql` → 成功；`pg_dump -s` 与回退前的副本对比：**去掉 `\restrict` / `\unrestrict` 两行随机串后完全一致**（80,182 行）；再执行一遍 044，`pg_dump -s` 仍完全一致 | PASS |
| C5 | `farm._history_contract_ok()` 前后都是 false（本地一开始就是 false，同第 1 步），没有变化 | PASS |
| C6 | 临时库已 `DROP DATABASE`；集群里只剩原来的 5 个库 | PASS |

## 四、自动化测试

| # | 命令 | 结果 |
|---|---|---|
| E1 | `.venv/bin/python -m pytest tests/farm/test_koi_*.py -q`（14 个文件，按文件名跑） | 233 passed、1 failed：`test_koi_business_type_040_postgres.py::test_column_default_and_check`（断言整库没有非水产公司；库里现在有预览公司和性能公司两家锦鲤公司，即第 1 步 D6，旧问题）。PASS |
| E2 | `.venv/bin/python -m pytest tests/farm/test_farm_postgres.py -k photo -q` | 9 passed、3 failed：`test_photo_is_retried_when_late_stock_supplies_missing_cycle`、`test_task_file_read_rechecks_function_input_acl_and_preserves_real_photo_use[documents]`、`[counting]`。基线 `b77a88f`（临时工作树，`PYTHONPATH` 指向基线 `src`，同一个库）**同样这 3 条**。PASS |
| E3 | `.venv/bin/python -m pytest tests/farm/test_media_header_access.py -q` | 21 passed。PASS |
| E4 | `tests/farm/test_effective_permissions.py:216` 的改动（期望值改为 `calc("MANAGER") - pi.KOI_ONLY_FARM_CODES`） | 文件写死 55811（`huahai-user-system-pg16`）；只读查了那个库：**没有 040–044**（没有 `farm.koi_fish`、`farm.koi_manual_readings`，没有 koi 权限项），按要求**跳过、没往那个库跑迁移**。另把文件原样复制到 `/private/tmp/claude-501/koi15/`、只把端口断言改成 55831（库已到 044，用例都在事务里、结束回滚）跑了一遍：15 passed，含 `test_postgres_company_admin_role_without_appointment_counts_as_manager`。PASS（补充核实，非 55811） |
| E5 | `.venv/bin/python -m pytest tests/admin -q` | 1262 passed、13 failed、339 skipped；基线 `b77a88f` 是 1255 passed、13 failed，**13 条失败名字完全相同**（`test_farm_deployment_assets` ×2、`test_metadata_read_concurrency` ×1、`test_phase6_deploy_assets` ×2、`test_pond_telemetry` ×2、`test_pond_telemetry_http` ×3、`test_remote_sensing` ×1、`test_request_permission_reuse` ×2）；多出的 7 个通过是 Task 5 的磁盘健康用例。PASS |
| E6 | 小程序（`miniprogram/` 下）`node --test --test-reporter=tap ../tests/koi-*.test.cjs`（12 个文件） | 109/109 通过。PASS |
| E7 | 小程序 `node --test --test-concurrency=1 --test-reporter=tap ../tests/*.test.js` | 336 个，275 通过、61 失败；在临时工作树检出基线 `e7d6230` 跑同一命令同样 336/275/61，**`not ok` 名字逐条比对完全相同**。PASS |

## 五、需要人在微信开发者工具里看的（没跑）

本机没有 `miniprogram-automator`，小程序登录也要微信 code 换会话，按要求不做图形界面自动化（同第 1 步 F1）。
开发者工具指向 `127.0.0.1:8941`，用本地测试登录“农户”（锦鲤预览公司场长）看锦鲤，用“复核人”（本地农事演练公司，水产）看水产：

1. **底部菜单三项**：锦鲤公司是“鱼池 / 我的鱼 / 我的”，“我的鱼”是鱼形图标；切到水产公司后回到原来的菜单。
2. **鱼列表**：顶部“在养 2 条 · 已建档 3 条”+ 新建入口；“在养 / 已离场 / 全部”切换（已离场只有 SH-003，带“已出售”）；按编号搜索（输入停 300 毫秒才查）；卡片小图、标题、资料行、“2 张照片”；只看成员没有新建入口。
3. **详情页成长记录**：K-001 的两张照片按时间排、各自的体长和鱼池（两张都是 1 号池，鱼现在在 3 号池）、换池记录；**4000×3000 带方向的那张小图和点开原图方向是否正确**；S-002 两条参赛记录（年份倒序）；SH-003 已出售时拍照、换池入口是否隐藏或给出“已经不在养了”的提示；删除是否两次确认、要输入编号。
4. **拍照页指引图**：`koi/fish/photo/guide.png`（蓝色圆盆、鱼头朝上、手机正上方往下拍）和下面的几条提示；从相册选时出现拍摄时间选择（默认现在）。
5. **断网拍照再联网**：断网拍一张 → 同步页显示待传 → 联网后补传成功，详情里**只有一张**（后端重放已在 S1.22 核过）；补传中途切走 / 超时再重试。
6. **水产公司“照片”页不变**：同一个人切到本地农事演练公司，照片页的筛选、分组、待同步、上传与基线 `e7d6230` 逐项对照无变化；权限页面看不到“管理鱼档案”。
7. 补充：大于 20MB 的照片在小程序端先拦住的提示；坏文件那条（性能公司，已停用，看不到）不用看。

## 六、小程序新代码配旧后端（没有鱼档案接口）时“我的鱼”页（读代码判断）

- 旧后端（第 1 步代码）已经返回 `business_type=KOI`，所以菜单照常是“鱼池 / 我的鱼 / 我的”，`pages/gallery` 按 `f.isKoi()` 走 `reloadKoi()`，渲染 `<koi-fish-list>`。
- `components/koi-fish-list/index.js` 的 `reload()` 调 `GET /koi/fish`。旧后端没有这个路由：FastAPI / 网关返回 404，`services/api.js:22` 把它变成
  `Error("资源不存在或当前不可访问")`、`reason_code='REQUEST_FAILED'`（`serviceMessage` 的 404 默认文字）。
- 组件 catch 后 `setData({error, cards:[]})`，页面显示错误条“**鱼档案暂不可用**”+ 小字“资源不存在或当前不可访问”+“重试”按钮（`index.wxml:12`）；不白屏、不弹登录、不清会话
  （404 不触发 `blockAuthorization`，那只对 403）。没有新建入口（`canManage` 默认 false），点重试还是同样的错误。
- 鱼池首页、我的页不受影响。结论：能用但提示不说明“服务端还没升级”，见 L2。

## 七、缺陷（按严重程度）

没有高 / 重要级别缺陷。

**L1（小）删除接口对没有“撤销照片”权限的成员先回 403，不看鱼在不在他的范围。**
- 复现：S（养殖员，只负责 5 号池，没有 `photos.void`）对 1 号池的鱼调接口 13 → 403 `SCOPE_FORBIDDEN`；其他 12 条接口都是 404。
- 位置：`src/huahai_iot_farm/koi_fish_records.py:199` `delete_fish` 在 `apply` 外先 `tx.require(DELETE)`，鱼是否可见在 `apply` 里（`:202`）才查（Task 3 台账已记“删除权限在 apply 外查”）。
- 影响：不泄露鱼是否存在（任何编号都是 403），和公共约定“不在范围 → 404”的先后顺序不一致而已。小程序对没有 `can_delete` 的人本来就不显示删除。可不改。

**L2（小）小程序配旧后端时，“我的鱼”只显示“鱼档案暂不可用 / 资源不存在或当前不可访问”。**
- 位置：`miniprogram/components/koi-fish-list/index.js` `reload()` 的 catch；`services/api.js:5` 的 404 默认文字。
- 影响：只出现在“小程序先发、后端还没上 044 + 新代码”的窗口；用户会以为是数据丢了。部署顺序按 `docs/DEPLOYMENT.md` 10.21 节先后端后小程序就不会遇到。可以考虑 404 时改说“鱼档案功能还没开通，请联系管理员”。

**L3（小，测试，旧）`test_koi_business_type_040_postgres.py::test_column_default_and_check` 断言整库没有非水产公司。** 即第 1 步 D6，仍未改；本次因为库里有预览公司和性能公司（已停用）两家锦鲤公司而失败。

### 观察（不算缺陷）

- **O1**：照片的拍摄时间返回 UTC（如 `2026-11-26T22:11:24+00:00`），小程序显示时要按基地时区换算；本机时区是美东，验收里日期一律按基地时区（上海）取“今天”，所以换池 / 出售日期是 2026-11-27。
- **O2**：TEMPLATE 建副本这次直接成功，是因为 8941 没有常驻连接；有请求正在跑时会失败（那时按要求改用 `pg_dump` 恢复）。
- **O3**：性能公司里建 600 张照片（每张生成小图）用了 251 秒，平均每张约 0.4 秒（含上传三步），小图在命令事务里同步生成（Task 4 已知设计）。

## 八、可复现命令摘要

```
cd /private/tmp/claude-501/koi15
P=/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-20261125/.venv/bin/python
$P step1.py                 # 预览公司全链路（打 8941），结果 step1.json
$P perf.py create           # 新建性能公司 + 200 条鱼 × 3 张照片，perf.json
$P perf.py time             # 列表 / 详情计时，perf-timing.json
$P iso.py                   # 四种身份 × 13 条接口，iso.json
$P extra.py                 # 停用鱼池 / 坏文件 / 超大文件，extra.json
$P perf.py inactive         # 性能公司改 INACTIVE
# 回退演练（容器内 psql，-v ON_ERROR_STOP=1）
CREATE DATABASE koi_rb_scratch_20261126 TEMPLATE huahai_farm_local_20261015;
pg_dump -s → before.sql；down（有数据，拒绝）；清空四张表；down ×2；up ×2；pg_dump -s → after.sql；diff（去掉 \restrict 行）；DROP DATABASE
```
