# 病原图片 + 国家标准用药指南 — 验收记录（2026-11-28）

对应计划：`docs/plans/PATHOGEN_IMAGE_DRUG_GUIDE_PLAN_20261128.md` 任务 7（第 1、2、4 步；第 3 步整体审查另行记录）。
代码：平台 `claude/pathogen-guide` @ `63fe851`（后端 + admin-web 已合并，基于 `236a15e`）；小程序 `claude/mini-pathogen` @ `b2ce975`（基于 `9d60430`）。

**结论：本机联调 55 项检查全部通过（接口探针 20 × 2、权限门 1、小程序页面 7 × 2）；三套全量测试里没有本次改动引起的新失败，所有失败在改动前的基线上原样存在。**
**没有做：微信开发者工具 / 真机走查、截图、生产部署、上传小程序。** 详见 §4。

---

## 1. 本机联调（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 专用容器 `huahai-pathogen-t7-pg16`（127.0.0.1:55877）：`HUAI_TEST_PG_NAME=huahai-pathogen-t7-pg16 HUAI_TEST_PG_PORT=55877 scripts/dev/live_test_db.sh reset`。脚本按预期在 `next/024` 报 `024 requires contract90` 停下；手动按顺序执行 `next/025、026、027、040–046、060`（均无错误），再写 `.local/farm-dev/owner-dsn`、`runtime-dsn`。没有碰其他会话的容器（55801 等）。 |
| 后端 | 只起农事（小程序）接口：`create_farm_app(..., local_test_mode=True, iot_reader=FarmIotReader(connect))`，uvicorn 监听 127.0.0.1:18977，库角色 `huahai_farm_runtime`，启动前 `seed_local_fixture`。脚本 `.local/pathogen-guide-t7/local_farm_api.py`。服务起了三次：不设开关（`env -u HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`）跑接口探针和权限门；`HUAI_PATHOGEN_DRUG_DETAIL_ENABLED=true` 跑接口探针和小程序页面；再不设跑小程序页面。 |
| 登录 | 真实本机会话：`POST /auth/local-session {profile}` → `POST /auth/company-context`，拿 Bearer 令牌（令牌落库，不是假对象）。 |
| 收尾 | 服务已停、容器和卷已删（`live_test_db.sh down`）、`.local/farm-dev` 已删（本工作目录原本没有）；小程序 `config.js` 没有改动过；两个临时基线工作目录已 `git worktree remove`。 |

### 1.1 接口探针（`probe.py`，开关不设 / `true` 各一轮，各 20 / 20 通过）

| 检查 | 不设 | `true` |
|---|---|---|
| `GET …/knowledge` 200；`items`（6 条）、`version`、`policy` 不变 | ✅ | ✅ |
| `pathogens.entries` = 21；`detail_enabled` | ✅ `false` | ✅ `true` |
| 74 条药里带 `dose/course/withdrawal/not_for/notes` 的条数（接口层裁剪，不只是前端隐藏） | ✅ 0 / 74 | ✅ 74 / 74 |
| 每条药都有 `name/type/prescription/applies_to/indication/basis` | ✅ | ✅ |
| `drug_guide`：`banned` 23 组、`disclaimer` 全文、`version`、`reviewed_on`、`mingbaizhi_edition` | ✅ | ✅ |
| 42 张图都有 `credit`、`license`、`https://` 开头的 `source_url` | ✅ | ✅ |
| `GET …/knowledge/pathogen-media/ich-1.webp`、`ich-1-thumb.webp`：200、`image/webp`、`Cache-Control: private, max-age=86400`、`nosniff`，字节与仓库文件 sha256 一致 | ✅ | ✅ |
| 不在目录清单 / `pathogen_knowledge.json` / `..%2Fpathogen_knowledge.json` → 404 | ✅ | ✅ |
| 不带令牌：`/knowledge` 与图片 → 401 | ✅ | ✅ |
| 别的公司（非成员）：`/knowledge` 与图片 → 403 | ✅ | ✅ |
| reviewer、admin 两个身份：`/knowledge` 与图片状态码一致（都 200） | ✅ | ✅ |

另做一项权限门检查（开关不设时）：给 reviewer 的成员身份在本机库插一条 `farm.member_permission_overrides`（`iot.knowledge.read`, `allowed=false`），reviewer 读 `/knowledge` 和读图片都 → **403 `SCOPE_FORBIDDEN`**，同时 farmer 读图片仍是 200；检查完立即删掉这条覆盖。说明图片路由和 `/knowledge` 走同一个权限码。

### 1.2 小程序页面接本机接口（`mini-live.cjs`，开关不设 / `true` 各 7 / 7 通过）

不是微信开发者工具：用 Node 加载小程序里真实的 `pages/knowledge/index.js`、`pages/knowledge/pathogen.js`、`services/knowledge-media.js`、`services/permissions.js`，`api.get` 用真实令牌请求本机接口，`wx.downloadFile` 用 Node `fetch` 代替（带同样的登录头）。

- 真实 `permissionState(bootstrap)` 给出 `iot.knowledge.read`；列表页默认“病害与用药”页签、显示页签、21 条，饲料知识 6 条仍在。
- 21 条详情全部打开、没有报错；**42 张图全部经真实 `knowledge-media` 下载，字节与目录文件一致**（42 次下载）。
- 开关不设：页面上 0 / 74 条药有剂量等字段；`true`：74 / 74。
- 21 条详情的免责声明都是全文。

---

## 2. 全量测试（各跑一次）

| 套件 | 命令 | 结果 | 本次改动引起的新失败 |
|---|---|---|---|
| 平台 pytest | `uv run --extra dev --extra documents --with numpy --with 'rasterio<1.5' --with scipy --with shapely python -m pytest -q -p no:cacheprovider -rfE` | **6582 passed，68 failed，14 errors，1546 skipped**（8210 条，316 s） | **无** |
| admin-web | `cd admin-web && npm test && npm run build:api` | 测试 **2711 passed，8 failed**（207 个文件中 2 个失败）；`build:api` **成功**（CSS 顺序、地图资源校验通过） | **无** |
| 小程序 | `tests/` 下每个 `*.js`、`*.cjs` 逐个 `node` 运行（72 个，含 2 个 harness 模块） | **52 通过，20 失败**；新增的 `knowledge-pathogen.test.cjs` 通过 | **无** |

本次新增用例单独复跑：`tests/farm/test_pathogen_guide_api.py tests/test_pathogen_catalog.py` → 7 passed。

### 2.1 旧失败（只记录，不修）

判定方法：在 scratchpad 里用 `git worktree add --detach` 取基线（平台 `236a15e`、小程序 `9d60430`），用同样命令重跑失败项，比对失败清单。

- **平台 82 项（68 failed + 14 errors）**：把这 82 个用例 id 在 `236a15e` 上重跑 → 同样 82 项失败，清单逐条相同（`comm` 差集为 0）。其中 49 处是 `FileNotFoundError: .local/farm-dev/owner-dsn`（这些用例要求本机测试库但不会自动跳过；全量跑时专用库已收掉），其余是旧的环境 / 历史问题（如 `test_koi_fast_series_045_postgres` 14 项、`test_repository_serialization_retry` 5 项）。已知的 `tests/admin/test_farm_deployment_assets.py` 2 项（`{day}/{code}/{version}` 段规则）在其中。明细：`.local/pathogen-guide-t7/feat-fail-ids.txt`、`pytest-full2.log`、`pytest-base-subset.log`。
- **环境说明**：`uv run --extra dev` 单跑会在收集阶段因缺 `pypdf`（在 `documents` 额外依赖里）和 `numpy`/`rasterio`/`scipy`/`shapely`（没有写进 `pyproject.toml`）中断 15 个文件，所以加了 `--extra documents` 和临时 `--with`；`rasterio` 最新 1.5.2 在本机要编译 GDAL，改用 `<1.5` 的现成包。没有改 `pyproject.toml` / `uv.lock`。
- **admin-web 8 项**：`CommandScreen.aeration.test.tsx` 3 项（`No "useReadingClock" export is defined on the "./PlatformTelemetry" mock`）、`ScreenDisabledEntries.test.tsx` 5 项（找不到“选择基地”下拉框）。在 `236a15e` 上同样 8 项失败。
- **小程序 20 项**：`account-pages`（`f.queue.subscribe is not a function`）、`api-network`、`core`、`daily-race`、`equipment`、`media-pages`、`navigation`、`offline-feed`、`overview-pages`、`photo-preview`、`photos`、`pond-maps`、`pond-registry`、`production-pages`、`production-time-binding`、`production-time`、`record-time`、`remaining-local-acceptance`、`session-expiry-pages`、`tasks`。在 `9d60430` 上同样 20 个文件失败，首条错误逐个相同。

---

## 3. 证据位置

`.local/pathogen-guide-t7/`（`.gitignore` 忽略，只留本机）：`local_farm_api.py`、`probe.py`、`mini-live.cjs`（脚本）；`probe-off.json`、`probe-on.json`、`mini-live-off.json`、`mini-live-on.json`（逐项结果）；`pytest-full2.log`、`pytest-base-subset.log`、`feat-fail-ids.txt`、`web-test.log`、`web-build.log`、`web-base.log`（测试日志）。
**没有截图**（没有在微信开发者工具里打开页面）。

---

## 4. 没有做的事

- **微信开发者工具 / 真机走查没有做**：这里不能操作开发者工具界面。没有看到真实渲染、swiper 滑动、`wx.previewImage` 大图、真实 `wx.downloadFile` 和“图片待补”“目前没有国家批准的针对性药物”在页面上的样子（这些由任务 6 的页面用例和上面的 Node 页面联调覆盖逻辑，不覆盖版面）。
- admin-web 大屏 / 后台页面没有在浏览器里接本机接口走查（只跑了用例和 `build:api`）。
- 没有部署，没有推送，没有上传小程序开发版。
- 部署配置里没有 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`：上线后默认关闭（不返回剂量等五个字段）；要打开需要在农事接口的服务环境里设为 `true` 并重启。

## 5. 上线前用户要做的事

1. **在微信公众平台确认小程序服务类目**（展示兽药用法用量是否需要医疗 / 兽药相关类目或资质），确认后再决定是否把 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 打开。类目没确认前保持不设。
2. **批准部署**。部署前要：
   - 先核对线上 `RELEASE-SHA`，确认线上没有本分支之外的已上线提交被覆盖；
   - 与其他会话已上线 / 待上线的提交合并后再发。**AI 水质分析会话（平台 `claude/ai-water-analysis`、小程序 `claude/mini-ai-water`）也改了 `src/huahai_iot_farm/api.py` 和小程序 `miniprogram/app.json`**。本次用 `git merge-tree` 试合：平台 `claude/pathogen-guide` × `claude/ai-water-analysis`（@`62dd0a0`）、小程序 `claude/mini-pathogen` × `claude/mini-ai-water`（@`c6e3e28`）当前都没有文本冲突，但合并后要重跑相关用例，且以部署当时两边的最新提交为准；
   - 小程序上传开发版 / 提审同样要用户点头。

## 6. 本次提交

只有本文。

## 用户裁定（2026-11-28）

- 开关关闭时，“不能用于”（`not_for`）与剂量、疗程、休药期、注意事项一起隐藏，不单独常显。维持现有实现，无需改代码。
