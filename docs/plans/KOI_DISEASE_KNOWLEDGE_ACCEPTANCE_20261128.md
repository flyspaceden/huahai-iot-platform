# 锦鲤病害知识库 + 鱼池页病害风险提示 — 验收记录（2026-11-28）

对应计划：`docs/plans/KOI_DISEASE_KNOWLEDGE_PLAN_20261128.md` 任务 8。
代码：平台 `claude/koi-disease` @ `328c81e`（任务 2–5 已合并，基于 `claude/pathogen-guide` `127a8f2`）；小程序 `claude/mini-koi-disease` @ `951260d`（任务 6、7 已合并，基于 `claude/mini-pathogen` `2995d5e`）。

**结论：本机联调 60 项检查全部通过（接口探针 26 + 16、基线 `/knowledge` 2、小程序服务代码 8 × 2）；锦鲤相关 Postgres 用例 73 项在真实库上全部通过（0 跳过）；平台和小程序全量测试里没有新增失败，所有失败在基线上原样存在。没有发现缺陷。**
**没有做：微信开发者工具 / 真机走查、截图、部署、推送、上传小程序。** 详见 §4。

---

## 1. 本机联调（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 测试代码要求库名必须是 `huahai_farm_local_20261015`，而锦鲤测试容器 `huahai-koi-pg16`（127.0.0.1:55831）里已经有同名库，同一容器里不能再建一个同名新库。所以没有动它：用 `pg_dumpall --roles-only` + `pg_dump -Fc`（只读）把角色和这个库原样复制到一次性容器 `huahai-koi-disease-t8-pg16`（127.0.0.1:55891，同为 `postgres:16.15-bookworm`）。迁移状态和原库一样（`next/025–027、040–046` 已执行，`060` 没执行，本次不需要）。`.local/farm-dev/owner-dsn`、`runtime-dsn` 只写在临时工作目录里，指向 55891。验收完容器和卷已删除；原容器 `huahai-koi-pg16` 没有写入，仍在运行。 |
| 后端 | 只起农事（小程序）接口：`create_farm_app(..., local_test_mode=True, iot_reader=FarmIotReader(connect))`，uvicorn 监听 127.0.0.1（本分支 18991，基线 18992），库角色 `huahai_farm_runtime`，启动前跑 `seed_local_fixture`。脚本 `.local/koi-disease-t8/local_farm_api.py`。本分支起两次（`env -u HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 一次，`=true` 一次），基线 `127a8f2` 同样起两次。 |
| 鱼池水温 | 水温只能来自探头，本机库里没有接探头的真实读数，所以“探头最新读数”函数 `koi_board._probe_readings` 换成按场景文件给值（与任务 4 用例的做法相同），场景文件里没有的鱼池仍走真实查询。**亚硝酸盐“注意”是用真实接口 `POST …/koi/manual-readings` 填的手工数**；看板装配、风险判断、24 小时序列查询、权限、公司类型都走真实代码和真实库。 |
| 登录 | 真实本机会话：`POST /auth/local-session {profile}` → `POST /auth/company-context`，拿 Bearer 令牌。 |
| 公司类型 | 同一家演练公司在 `iot.organizations.business_type` 上切 `AQUACULTURE`（水产）/ `KOI`（锦鲤）来测两种公司，测完是 `KOI`（克隆库原本的值）。 |

### 1.1 接口探针（`probe.py`）

| 检查 | 开关不设 | `true` |
|---|---|---|
| 水产公司 `GET …/koi/disease-knowledge` → 409 `KOI_ONLY` | ✅ | ✅ |
| 水产公司 `GET …/knowledge` 与基线 `127a8f2` 比对 | ✅ 145,925 字节，除每次请求随机生成的 `trace_id` 外逐字节相同 | ✅ 177,627 字节，同上 |
| 锦鲤公司 `GET …/koi/disease-knowledge` 200；条目数 = 资料文件 = **16**，顺序一致 | ✅ | ✅ |
| `detail_enabled` | ✅ `false` | ✅ `true` |
| 原始响应里 `withdrawal` 出现次数 | ✅ 0 | ✅ 0 |
| 77 味药里带 `dose/course/not_for/notes` 的 | ✅ 0 / 77 | ✅ 77 / 77（= 资料里带这些字段的药数） |
| 每味药都有 `indication`、`applies_to`、`basis` | ✅ | ✅ |
| `koi_warning` 12 条（= 资料文件），文字都是固定句 | ✅ | ✅ |
| 用药列表里没有禁用药（`drug_guide.banned` 23 组） | ✅ | ✅ |
| `drug_guide.disclaimer` 与病原知识库原文相同；`drug_guide.koi_note` 是固定句 | ✅ | ✅ |
| 锦鲤自有图片 17 张大图 + 17 张缩略图都在响应里；连同引用条目的图共 36 张 / 72 个文件，都带 `credit`、`license`、`https://` 开头的 `source_url` | ✅ | ✅ |
| 72 个文件逐个经 `…/knowledge/pathogen-media/{file}`：200、`image/webp`、字节与仓库文件 sha256 一致 | ✅ 72 / 72 | ✅ 72 / 72 |

下面几项只在开关不设那一轮做（与开关无关）：

| 检查 | 结果 |
|---|---|
| 鱼池 A：水温 22℃（在烂鳃病 ≥20℃ 段内）+ 亚硝酸盐手工数 0.2（注意） | ✅ `watch` = 只有 `columnaris`（细菌性烂鳃病），理由是亚硝酸盐 WARN，文字“水温 22℃ 处于高发温度段，同时亚硝酸盐（注意）”；`season` = 其余 7 条在段内的（khv、cev、ich、trichodina、dactylogyrus、lernaea、argulus）；`note` 是固定句 |
| 鱼池 B：水温 22℃，水质正常 | ✅ `watch` 空；`season` = 段内全部 8 条 |
| 鱼池 C：水温停更（读数 99,999 秒前） | ✅ 水温 `STALE`，`watch`、`season` 都空，`temp_text` 为 null |
| 提示文字里没有“已感染 / 发病 / 确诊 / 概率” | ✅ |
| `/koi/pools` 注意 / 危险项数不受提示影响 | ✅ A = 1 注意（亚硝酸盐）/ 0 危险，B = 0 / 0 |
| 给 reviewer 的成员身份插 `farm.member_permission_overrides`（`iot.knowledge.read`, `allowed=false`） | ✅ `/koi/disease-knowledge` 403 `SCOPE_FORBIDDEN`，`/knowledge` 403，图片 403；**鱼池看板仍 200，`disease_risks` 照常（watch = columnaris）** |
| 删掉这条覆盖后 reviewer 读 `/koi/disease-knowledge` | ✅ 200 |

### 1.2 小程序服务代码接本机接口（`mini-live.cjs`，开关不设 / `true` 各 8 / 8 通过）

不是微信开发者工具：用 Node 加载小程序里真实的 `miniprogram/services/koi-disease.js`（`fetch`、`listView`、`entryView`）和 `miniprogram/services/knowledge-media.js`，`api.get` 用真实令牌请求本机接口，`wx.downloadFile` 用 Node `fetch` 代替（带同样的登录头）。

- `listView`：16 行，四组（病毒 3、细菌 4、真菌 1、寄生虫 8），没有“其他”组，每行都有名称和第一句症状；16 张缩略图都经真实 `knowledge-media` 下载，字节与仓库文件一致。
- `entryView`：16 个条目全部出数据（名称、症状、用药状态、概要）；36 张大图全部下载、字节一致（共 52 次下载）。
- 所有药的页面数据里都没有 `withdrawal`；开关不设 0 / 77 有剂量类字段，`true` 77 / 77。
- 16 个条目的免责声明和观赏鱼说明都是全文。

---

## 2. 全量测试（各跑一次，同一台机器、同样命令）

| 套件 | 命令 | 本分支 | 基线 | 新增失败 |
|---|---|---|---|---|
| 平台 pytest | `uv run --extra dev --extra documents --with numpy --with 'rasterio<1.5' --with scipy --with shapely python -m pytest -q -p no:cacheprovider -rfE`（不设开关、不配测试库） | 6604 passed，70 failed，14 errors，1546 skipped（8234 条，372 s） | `127a8f2`：6580 passed，70 failed，14 errors，1546 skipped（8210 条，398 s） | **无**：84 个失败用例 id 两边逐条相同（`comm` 差集为 0）；多出的 24 条是本次新增用例，全部通过 |
| 锦鲤 Postgres 用例（真实库 55891） | `pytest tests/farm/test_koi_board_postgres.py test_koi_manual_postgres.py test_koi_detail_postgres.py test_koi_visibility_postgres.py test_koi_metric_visibility_postgres.py test_koi_disease_guide_api.py test_koi_disease_risk.py tests/test_koi_disease_catalog.py` | **73 passed，0 skipped**（看板 10 条，含任务 4 新加、此前没在真实库上跑过的 `disease_risks` 断言） | — | — |
| 小程序 | `tests/` 下每个 `*.js`、`*.cjs` 逐个 `node` 运行 | 73 个文件：53 通过，20 失败；新增 `koi-disease-pages.test.cjs` 通过，`koi-home`、`koi-service` 通过 | `2995d5e`：72 个文件：52 通过，20 失败 | **无**：20 个失败文件两边相同，首条错误逐个相同 |

### 2.1 旧失败（只记录，不修）

- **平台 84 项**：与病原知识库验收（`docs/plans/PATHOGEN_IMAGE_DRUG_GUIDE_ACCEPTANCE_20261128.md`）记录的 82 项相同，另多 2 项，基线上也同样失败，都是本机环境原因：`tests/admin/test_phase6_deploy_assets.py::test_default_invocation_only_reports_dry_run`（`admin-web/dist/api` 没有构建，本次没跑 `npm run build:api`）、`tests/test_document_candidate.py::test_candidate_inventory_is_complete_but_not_a_deployment_approval`（同样是 `API_BUILD_REQUIRED`）。其余包括全量跑时没配测试库导致的 `FileNotFoundError: .local/farm-dev/owner-dsn`、`test_koi_fast_series_045_postgres` 14 个 error，以及已知的 `tests/admin/test_farm_deployment_assets.py` 2 项。
- **因为 `test_farm_deployment_assets.py` 那 2 项在基线上就失败，新加的 nginx 白名单行没有被测试守住**。手工核对过：这行正则能匹配 `GET:/api/iot/farm/v1/organizations/{uuid}/koi/disease-knowledge`，不匹配 `POST`。
- **小程序 20 项**：`account-pages`、`api-network`、`core`、`daily-race`、`equipment`、`media-pages`、`navigation`、`offline-feed`、`overview-pages`、`photo-preview`、`photos`、`pond-maps`、`pond-registry`、`production-pages`、`production-time-binding`、`production-time`、`record-time`、`remaining-local-acceptance`、`session-expiry-pages`、`tasks`，与病原知识库验收记录的 20 个相同。
- **环境说明**：克隆来的库里演练公司已经有 4,217 个测试鱼池（之前测试留下的），所以 `/koi/pools` 一次要几十秒，探针为它单独放宽了超时。这是测试库数据量的问题，与本次改动无关（本次没改鱼池列表）。

---

## 3. 证据位置

`.local/koi-disease-t8/`（`.gitignore` 忽略，只留本机，不含库口令）：`local_farm_api.py`、`probe.py`、`mini-live.cjs`、`live.sh`（脚本）；`probe-feat-off.json`、`probe-feat-on.json`、`probe-base-off.json`、`probe-base-on.json`、`mini-live-off.json`、`mini-live-on.json`（逐项结果）；`knowledge-{feat,base}-{off,on}.bin`（`/knowledge` 原始响应）、`koi-knowledge-{off,on}.json`；`pytest-feat.log`、`pytest-base.log`、`feat-ids.txt`、`base-ids.txt`、`mini-feat.txt`、`mini-base.txt`（测试日志与失败清单）；`server-*.log`。
**没有截图**（没有在微信开发者工具里打开页面）。

收尾：服务已停；一次性容器 `huahai-koi-disease-t8-pg16` 和卷已删；临时导出的角色文件和 DSN 文件已删；三个临时工作目录（平台基线 `127a8f2`、平台 `328c81e` 测试库用、小程序基线 `2995d5e`）已 `git worktree remove`；小程序 `miniprogram/config.js` 没有改动过。

---

## 4. 没有做的事

- **微信开发者工具 / 真机走查没有做**：没有看到列表页、详情页、鱼池页风险提示区的真实渲染、图片滑动、`wx.previewImage` 大图、真实 `wx.downloadFile`，也没有看德系锦鲤警示、上报提示在页面上的样子。页面逻辑由任务 6、7 的页面用例和上面的 Node 服务联调覆盖，不覆盖版面。
- 只驱动了小程序的两个服务模块，没有用 Node 加载 `koi/disease/index.js`、`koi/disease/detail/index.js` 页面本身接本机接口（页面用例已覆盖）。
- 鱼池水温来自替换后的探头读数函数（见 §1），探头真实读数查询（`farm.overview_iot`）没有在有探头数据的库上跑。
- 没有部署，没有推送，没有上传小程序开发版。

## 5. 上线清单（用户点头后再做）

1. **先上或同时上 `claude/pathogen-guide`**：锦鲤的引用条目、免责声明、禁用药清单、图片路由都取自病原知识库，不能单独先上本分支。本分支基于 `127a8f2`，合并即带上它。
2. **部署前核对线上 `RELEASE-SHA`**，确认线上没有本分支之外的已上线提交；有其他会话已上线的提交，先合并进来再发。AI 水质分析会话（平台 `claude/ai-water-analysis` @`33d96ee`、小程序 `claude/mini-ai-water` @`c6e3e28`）也改了重叠的文件（平台 `src/huahai_iot_farm/api.py`、`permissions.py`、`deploy/farm/nginx-farm-route-map.conf.example`；小程序 `miniprogram/app.json`）：本次用 `git merge-tree` 试合 `claude/koi-disease` × `claude/ai-water-analysis`、`claude/mini-koi-disease` × `claude/mini-ai-water`，当前都没有文本冲突；以部署当时两边的最新提交为准，合并后重跑相关用例。
3. **nginx 两层（边缘和中继）白名单各加一行**，写在 `/koi/pools$` 那行后面（原文见 `docs/DEPLOYMENT.md` §15.1 和 `deploy/farm/nginx-farm-route-map.conf.example`），两层都 `nginx -t` 通过再 reload。图片沿用病原知识库已加的 `pathogen-media` 那行，不用另加。
4. **没有数据库迁移**，不加权限码（用 `iot.knowledge.read`）。
5. **开关和病原知识库共用** `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`（`farm-api.env`，默认不设）：不设时锦鲤接口不返回剂量、疗程、不能用于、注意事项；`withdrawal` 在锦鲤接口里任何情况下都不返回。是否打开仍等微信小程序服务类目确认（见病原知识库验收 §5）。
6. **先后端，后小程序**：新小程序配旧后端时，知识页显示“暂不可用”、鱼池页只显示入口，不报错。小程序上传开发版 / 提审要用户点头。
7. **回退**：切回旧 release，两层 nginx 去掉这行白名单，reload；没有数据要清理。

## 6. 本次提交

只有本文。
