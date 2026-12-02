# 五个品种病虫害知识库 — 验收记录与上线说明（2026-12-02）

对应计划：`docs/plans/SPECIES_PEST_KNOWLEDGE_PLAN_20261202.md` 任务 V1；设计稿 `docs/plans/SPECIES_PEST_KNOWLEDGE_DESIGN_20261202.md`。
代码：平台 `claude/species-knowledge` @ `603ad43`（基于线上 `79ce538`，任务 T1–T3、C0–C4、M1、I1 已全部合入）；小程序 `claude/mini-species-knowledge` @ `1aef469`（基于 `fe2b59b`，任务 T4 及 M1、I1 的小程序部分）。

**结论：全量测试与基线逐条对比，新增失败为 0（平台 pytest、后台网页 vitest、小程序 node --test 三套）；后台网页 demo 打包通过；接口实测（开关关、开各一轮）0 项不符；现有 `/knowledge` 返回除每次请求随机生成的 `trace_id` 外与基线逐字节相同。**
**没有做：浏览器里看大屏、微信开发者工具 / 真机看小程序（由主控和用户看）；部署、推送、上传小程序。** 详见 §4。

---

## 1. 做了什么（本功能内容）

- **两条新只读接口**（农事服务，权限 `iot.knowledge.read`，不限公司类型，无迁移）：
  - `GET …/knowledge/species`：品种列表 + `detail_enabled`。
  - `GET …/knowledge/species/{key}`：`key` 只接受 `tilapia / lychee / longan / cherry_tomato / agarwood`；`fish` 和其他一律 404 `RESOURCE_NOT_FOUND`；资料读不到或组装失败 503 `KNOWLEDGE_UNAVAILABLE`。
- **两份资料文件**：`crop_pest_knowledge.json`（荔枝、龙眼、圣女果、沉香，version `2026.12.02-c1`）、`tilapia_disease_knowledge.json`（罗非鱼，version `2026.12.02-t1`）；31 张图片（作物 24、罗非鱼 7，各带缩略图，共 62 个文件约 2.1 MB）放在 `data/pathogen_media/`，走原有 `pathogen-media` 路由。
- **大屏**（admin-web）：知识库按品种切换，作物档案 / 罗非鱼档案，禁限用清单按品种类别过滤并显示原文范围；“鱼类通用”页面不变。
- **小程序**：知识页加品种选择（旧后端没有该接口时不显示），新增作物与罗非鱼详情页。
- **详细用药**沿用平台开关（`DEPLOYMENT.md` §15.2）：关时接口直接不返回剂量类字段。

## 2. 测了什么、结果

### 2.1 全量测试对比（同一台机器、同样命令；基线用 `git worktree add` 建在临时目录，跑完已 `git worktree remove`）

| 套件 | 命令 | 本分支 | 基线 | 新增失败 |
|---|---|---|---|---|
| 平台 pytest | `.venv/bin/python -m pytest -q -p no:cacheprovider -rfEs --continue-on-collection-errors`（不配测试库、不设开关） | 6660 通过，73 失败，18 个错误，1734 跳过（328 s） | `79ce538`：6613 通过，73 失败，18 个错误，1734 跳过（325 s） | **0**：91 个失败 / 错误用例 id 两边逐条相同（`comm` 差集为 0）；多出的 47 条正好是本次新增的 `tests/test_species_catalog.py`、`tests/test_species_knowledge.py`、`tests/farm/test_species_knowledge_api.py`（`--collect-only` 共 47 条），全部通过 |
| 后台网页 vitest | `npm test`（脚本自带 `VITE_ADMIN_MODE=demo`） | 215 个文件，2786 项：2778 通过，8 失败 | `79ce538`：214 个文件，2773 项：2765 通过，8 失败 | **0**：8 个失败用例两边逐条相同；多出的 13 项是新增的 `src/SpeciesKnowledge.test.tsx`，全部通过；其余每个文件的用例数与基线相同 |
| 后台网页打包 | `VITE_ADMIN_MODE=demo npm run build` | ✅ 通过（`tsc -b`、`vite build`、CSS 顺序检查；只有原有的 chunk 超 500 kB 提示）；打包产物 `ScreenWorkspace-*.js` 里有罗非鱼和沉香提醒文字，说明资料已打进网页包 | — | — |
| 小程序 | `node --test tests/*.cjs` | 404 项，404 通过，0 失败 | `fe2b59b`：394 项，394 通过 | **0**：基线 394 项名称全部仍在且通过；多出 10 项都是本次新增（`tests/knowledge-species.test.cjs`） |
| 小程序静态检查 | `node scripts/verify.js` | PASS：164 个 JS 语法、99 个 JSON、52 个路由、事件处理、97 WXML / 103 WXSS 编译 | — | — |

#### 2.1.1 基线上已有的失败（只记录，不修）

**平台 pytest 91 项**（73 失败 + 18 个错误，两边逐条相同），全是本机环境原因，与本功能无关：
- 没配本机测试库：大部分是 `FileNotFoundError: .local/farm-dev/owner-dsn`（日志里 51 处，各 `*_postgres.py`、`test_koi_fast_series_045_postgres` 14 个 error 等）。
- `.venv` 没装 numpy：`tests/test_pond_catalog.py`、`test_remote_monitoring.py`、`test_remote_sensing_refresh.py`、`test_remote_water_quality.py` 4 个文件收集不了（两边都是，所以用了 `--continue-on-collection-errors`）。
- 测试替身缺 `screen_stations` 等属性、sqlite 语法不支持、`admin-web/dist/api` 未构建（`test_phase6_deploy_assets` 2 项、`test_document_candidate` 1 项）、已知的 `test_farm_deployment_assets` 2 项等。
- 按文件：`tests/admin/test_farm_deployment_assets.py`（2）、`tests/admin/test_metadata_read_concurrency.py`（1）、`tests/admin/test_phase6_deploy_assets.py`（2）、`tests/admin/test_pond_telemetry.py`（2）、`tests/admin/test_pond_telemetry_http.py`（3）、`tests/admin/test_remote_sensing.py`（1）、`tests/admin/test_request_permission_reuse.py`（2）、`tests/admin/test_safe_logging_templates.py`（1）、`tests/farm/test_alert_rule_prepared_day_range.py`（1）、`tests/farm/test_alerts_backlog_006_postgres.py`（5）、`tests/farm/test_cycle_lifecycle_reads.py`（2）、`tests/farm/test_device_probe_last_data_009_postgres.py`（2）、`tests/farm/test_directory_settings.py`（2）、`tests/farm/test_document_image_transparency.py`（1）、`tests/farm/test_feed_source_options.py`（3）、`tests/farm/test_insurer_phone_071_postgres.py`（2）、`tests/farm/test_join_decision_receipt.py`（1）、`tests/farm/test_join_request_member_flow.py`（1）、`tests/farm/test_koi_alert_defaults_042_postgres.py`（1）、`tests/farm/test_koi_fast_series_045_postgres.py`（14）、`tests/farm/test_koi_fish_044_postgres.py`（1）、`tests/farm/test_koi_fish_video_046_postgres.py`（2）、`tests/farm/test_koi_manual_postgres.py`（1）、`tests/farm/test_member_detail.py`（5）、`tests/farm/test_oa_binding_postgres.py`（2）、`tests/farm/test_phone_binding_postgres.py`（4）、`tests/farm/test_photo_assignment_units.py`（5）、`tests/farm/test_photo_batch_context_access.py`（3）、`tests/farm/test_pond_map_provider.py`（1）、`tests/farm/test_repository_serialization_retry.py`（5）、`tests/farm/test_screen_accounts_postgres.py`（1）、`tests/farm/test_screen_viewer_role_postgres.py`（1）、`tests/farm/test_sensor_template_model_names_025_postgres.py`（1）、`tests/farm/test_supplement_options.py`（3）、`tests/farm_integration/test_snapshot_point_display.py`（2）、`tests/test_document_candidate.py`（1）、`tests/test_pond_catalog.py`（1）、`tests/test_remote_monitoring.py`（1）、`tests/test_remote_sensing_refresh.py`（1）、`tests/test_remote_water_quality.py`（1）。
- `test_farm_deployment_assets.py` 在基线上就失败，所以新加的两行 nginx 白名单由 `tests/farm/test_species_knowledge_api.py::test_nginx_example_lists_both_routes` 守住（已通过）。改完 `DEPLOYMENT.md` 后重跑了 `tests/test_deploy_assets.py`、`tests/admin/test_phase6_deploy_assets.py`、`tests/farm/test_species_knowledge_api.py`：41 通过，失败的仍是基线那 2 项。

**后台网页 vitest 8 项**（两边逐条相同）：`src/CommandScreen.aeration.test.tsx` 3 项（`./PlatformTelemetry` mock 缺 `useReadingClock` 导出），`src/ScreenDisabledEntries.test.tsx` 5 项（找不到“选择基地”下拉框等）。与之前记录的基线 8 项一致。

### 2.2 接口实测（FastAPI TestClient 挂真实路由和真实资料文件）

做法：`install_farm_routes(FastAPI(), service=…)`，只替换登录（固定用户）、事务（假 `tx.one` 返回开关值）和 `/knowledge` 的开关读取；路由、权限码判定以外的组装、裁剪、过滤全部走真实代码和 `src/huahai_iot_admin/data/` 下的真实资料。开关关、开各一轮。脚本与原始响应在临时目录（未提交）。

| 检查 | 开关关 | 开关开 |
|---|---|---|
| `GET …/knowledge/species` 200，顺序 `fish, tilapia, lychee, longan, cherry_tomato, agarwood`，条目数 21 / 12 / 9 / 10 / 12 / 6 | ✅ `detail_enabled=false` | ✅ `true` |
| 五个品种详情都 200，`detail_enabled` 与开关一致 | ✅ | ✅ |
| 作物药不返回 `dose / method / phi / max_uses / notes` | ✅ 87 味次里 0 味带这五个字段 | ✅ 87 / 87 五个字段都有 |
| 作物药始终有 `name / type / registered_crop / target / group_basis`，且不带 `species` 字段 | ✅ | ✅ |
| 罗非鱼药不返回 `dose / course / withdrawal / not_for / notes` | ✅ 54 味次里 0 味带这五个字段（原始响应里 `withdrawal` 出现 0 次） | ✅ 54 / 54 五个字段都有（含 `withdrawal`） |
| 罗非鱼药始终有 `name / type / prescription / applies_to / indication` | ✅ | ✅ |
| 沉香 8 味“林木”大类登记药的 `warning` | ✅ 8 味都在 | ✅ 8 味都在 |
| 其他品种没有 `warning` | ✅ | ✅ |
| `fish`、`mango`、`Lychee`、40 个 `a`、`lychee.json`、`lychee%2F..`、`..%2F..%2Fetc`、`%00` | ✅ 全部 404，响应里没有 `/Users`、`.json`、`Traceback`、`data/` | ✅ 同左 |
| 禁限用清单按品种过滤 | ✅ 荔枝、龙眼、沉香 64 条：含氟虫腈，不含毒死蜱、三唑磷；圣女果 66 条：含毒死蜱、三唑磷、氟虫腈 | ✅ 同左 |
| 作物免责声明与约定原文逐字相同 | ✅ | ✅ |
| 荔枝、龙眼共用条目的药按品种过滤：逐条与资料文件比对（只留 `species` 含该品种的药，顺序不变） | ✅ 0 处不符 | ✅ 0 处不符 |
| 过滤后每个条目药名不重复（咪鲜胺 25%乳油在炭疽病里按荔枝、龙眼各登记一条） | ✅ | ✅ |
| 龙眼：资料里 `REGISTERED`、过滤后为空的 3 条（霜疫霉病、荔枝蝽、卷叶蛾）降级为 `NO_REGISTERED_DRUG`，概要“未查到登记在龙眼上的药物；以农艺、物理和生物措施为主。” | ✅ | ✅ |
| **现有 `GET …/knowledge` 与基线 `79ce538` 同样输入比对** | ✅ 146,009 字节，除 `trace_id`（每次请求随机）外逐字节相同 | ✅ 177,711 字节，同上 |
| 图片：`pathogen-media` 目录 180 个文件逐个请求 | ✅ 180 / 180 都 200、`image/webp`、字节与仓库文件相同；其中基线已有的 118 个结果与基线相同，新增 62 个（31 张 + 缩略图） | — |
| 品种详情响应里引用的图片 94 个文件（自有 62 + 罗非鱼引用病原库条目的 32）都能取到，每张有 `credit`、`license`、`https://` 开头的 `source_url` | ✅ | — |
| 未登记文件名 `crop-not-registered.webp`、`tilapia-x.webp`、`..%2Fcrop_pest_knowledge.json` | ✅ 404 | — |

资料坏了 / 缺了的 503、无权限 403、nginx 示例两行的正则，由 `tests/farm/test_species_knowledge_api.py` 覆盖（已在全量 pytest 里通过），本次没有另做。

## 3. 资料清单

### 3.1 每个品种条目数和药数

| 品种 | 条目（病害 / 虫害） | 用药（味次 / 不同药名） | 有图片的条目 | 未查到登记药物 |
|---|---|---|---|---|
| 罗非鱼 | 12（细菌 4、寄生虫 5、病毒 2、真菌 1；8 条引用病原库、4 条新写） | 54 / 38 | 12 / 12 | 无批准药物 3 条，疫苗预防 2 条（见 3.2） |
| 荔枝 | 9（2 / 7） | 22 / 22 | 3 / 9 | 4 条 |
| 龙眼 | 10（3 / 7） | 2 / 2 | 3 / 10 | 8 条 |
| 圣女果 | 12（8 / 4） | 55 / 53 | 10 / 12 | 1 条 |
| 沉香 | 6（2 / 4） | 8 / 8（全部为“林木”大类登记，都带常显提醒） | 1 / 6 | 3 条 |

禁限用清单：60 种禁用（`ALL`）+ 3 种在蔬菜、瓜果、茶叶、菌类、中草药材上禁用（`RESTRICTED`：乙酰甲胺磷、丁硫克百威、乐果）+ 3 种按名录原文限定范围（`SCOPED`：毒死蜱、三唑磷只对蔬菜；氟虫腈对所有农作物）。

没有图片的条目（页面显示“图片待补”）：荔枝 霜疫霉病、炭疽病、蒂蛀虫、尺蠖、卷叶蛾、叶瘿蚊；龙眼另有 鬼帚病、角颊木虱；圣女果 灰霉病、黄化曲叶病毒病；沉香 天牛、卷叶虫、金龟子、炭疽病、幼苗枯萎病。

### 3.2 “未查到登记药物”条目

| 品种 | 条目 | 原因 |
|---|---|---|
| 荔枝、龙眼 | 瘿螨、尺蠖、龟背天牛 | 资料里就是 `NO_REGISTERED_DRUG` |
| 荔枝 | 叶瘿蚊 | 同上 |
| 龙眼 | 鬼帚病、角颊木虱 | 同上（龙眼独有条目） |
| 龙眼 | 霜疫霉病、荔枝蝽、卷叶蛾 | 资料里的药只登记在荔枝上，按品种过滤后为空，接口降级 |
| 圣女果 | 白粉病 | 北京资料点名的 4 种药在番茄 / 白粉病上都查不到登记 |
| 沉香 | 卷叶虫、金龟子、幼苗枯萎病 | 查不到沉香 / 白木香点名登记；“林木”大类登记的防治对象或施用方式对不上（如百菌清“林木 / 病害”是林分喷雾，不用于苗床幼苗枯萎病） |
| 罗非鱼 | 链球菌、小瓜虫、斜管虫 | `NO_APPROVED_DRUG`：原文适用对象不涵盖罗非鱼（斜管虫在鱼类通用页列了硫酸铜硫酸亚铁粉，原文只点名九种鱼、无“等”） |
| 罗非鱼 | 罗非鱼湖病毒病、传染性脾肾坏死病 | `VACCINE_PREVENTION`：无药；鳜传染性脾肾坏死病灭活疫苗原文“仅用于接种健康鳜”，罗非鱼不适用 |

荔枝、龙眼的药少，主要因为“果树”大类登记按用户裁定不列（见 §5）。龙眼全品种只有 2 味药：炭疽病 咪鲜胺 25%乳油、蒂蛀虫 氯虫苯甲酰胺 35%水分散粒剂。

### 3.3 “未能核实”清单（核实不了的一律未列；全文见 `docs/plans/SPECIES_PEST_CONTENT_TABLE_20261202.md` 第 6、7 节和各品种稿）

**通用（crop_common）**
- GB 2763—2026 卫健委原页抓取被拒（HTTP 412），用农药检定所文章和政府网站所载标准文本交叉核实，locator 补了备用定位。
- 樱桃番茄变种学名、现行写法 Solanum lycopersicum 未在一手出处核实（数据用农业部令第27号种级学名）。
- 沉香学名一手出处只找到国家药监局征求意见稿；药典“沉香”基原条文未直接读到；“土沉香”别名未另找出处。
- 荔枝、龙眼、番茄学名读的是 FAOLEX 收录的农业部令副本。
- 中国农药信息网 C0 只确认了数据中心入口（具体登记由各品种稿逐证查）。

**荔枝、龙眼**
- GB/T 8321 未取得可检索原文；NY/T 1478-2013、NY/T 1479 无免费全文，未用。
- 80%敌百虫可溶粉剂（荔枝树 蝽蟓）：标签无荔枝安全间隔期和每季次数，未列。
- “果树”大类登记：无官方作物分类依据，未列（用户已裁定不列）。
- 广西、广东若干农技页面已 404；惠农网转载稿、来源不明的农技知识库稿未采用。
- 未收条目：酸腐病、藻斑病（荔枝），叶斑病、白蛾蜡蝉、亥麦蛾（龙眼）——无合格出处。

**圣女果**
- GB/T 8321 番茄条目原文；番茄病虫害防治 NY/T 规程无可读全文。
- 各条目拉丁学名（`latin` 留空）；晚疫病“卵菌”归属的农业部门原文。
- 白粉病北京资料点名的 4 种药在番茄 / 白粉病上查不到登记，不列。
- 晚疫病的氟菌·霜霉威、霜脲·锰锌，叶霉病的氟菌·戊唑醇（混剂未逐一核对），斑潜蝇的“灭虫胺”（未查到登记）。
- 未收条目：蚜虫、棉铃虫——知识字段无省级以上一手原文。

**沉香**
- T/GDFS 57—2025《沉香主要病虫害综合防控技术规程》全文站点当日 504，只见检索摘要，一律未用；介壳虫、煤烟病、根结线虫病、立枯病、褐天牛等待取得全文后再补（目前只有 6 条）。
- DB46/T 198 无可读全文；黄野螟药剂筛选文献属试验非登记，不列；湖南省林业局原文中的药无对应登记，不列。
- 天牛、卷叶虫、金龟子、炭疽病、幼苗枯萎病 5 条 `latin` 为空串。

**罗非鱼**
- 水霉病 复方甲霜灵粉（明白纸2号序号14）原文未能核实，不列。
- 新写条目柱状黄杆菌病、水霉病的“怎么确认”是通用说法，无逐字出处（同锦鲤库）。
- SC/T 7235-2020《罗非鱼链球菌病诊断规程》未取到原文，不引用；“高温季链球菌病”无合格出处，不写。
- 未收条目：弗朗西斯菌病——无 WOAH / FAO 技术文件 / 国标行标 / 部文件出处。

## 4. 没有测什么

- **浏览器里看大屏**（计划 V1 第 3 步的逐个品种点一遍：切换、筛选、搜索、详情、图片、禁限用清单、“鱼类通用”与线上一致、网页上没有用量和安全间隔期）**本任务没有做，由主控在浏览器里看**。代码层面：`SpeciesKnowledge.tsx`、`PathogenKnowledge.tsx` 没有任何地方渲染 `dose / method / phi / max_uses / notes / withdrawal / course`（`speciesKnowledgeData.ts` 只有类型声明）；但大屏是把资料 JSON 打进网页包的，这些文字仍在 JS 包里（设计 §7.3 已定，同已上线的鱼类目录）。
- **微信开发者工具 / 真机**：品种选择、作物和罗非鱼详情页的真实版面、图片滑动和大图预览、常显提醒的样子，**需用户看**。页面逻辑由 `tests/knowledge-species.test.cjs` 覆盖，不覆盖版面。
- 没有起真实数据库：开关读取用假 `tx.one` 返回值代替（真实 SQL `farm.pathogen_drug_detail_enabled()` 在 §15.2 开关验收时已测过）；没有经 nginx。
- 没有用小程序服务代码接本机接口跑联调（页面用例已用接口形状的夹具覆盖）。
- 内容本身（每条药、每个数字是否与出处原文一致）不在本任务复核范围，由 C0–C4 各自的审查完成。
- 没有部署，没有推送，没有上传小程序。

## 5. 用户裁定（2026-12-02）

1. 图片：31 张候选全部同意入库（P29 柱状黄杆菌病那张的图注写明病原为 Flavobacterium davisii）。
2. 罗非鱼：辛硫磷溶液、敌百虫溶液、精制敌百虫粉**不列**（原文“鲷慎用”“特种水产动物慎用”）。
3. 沉香：“林木”大类登记的 8 味药**保留**，每味药名下常显提醒（开关关也显示）：“登记作物为林木，标签未规定沉香叶、沉香药材的安全间隔期；采叶、采香前请咨询当地植保或林业部门。”
4. 荔枝、龙眼：“果树”大类登记**不列**。

`SPECIES_PEST_CONTENT_TABLE_20261202.md` 第 8 节“待用户决定”是审查版快照，以上裁定为准。仍待用户的：沉香只有 6 条，T/GDFS 57—2025 全文需用户手动取得后再补条目。

## 6. 上线步骤（用户点头后再做）

与 `docs/DEPLOYMENT.md` §15.3 一致：

1. **上线前先核对线上 `RELEASE-SHA`**，把线上已有、本分支没有的提交合入后再打包，避免覆盖别的会话已上线的改动。本分支基于 `79ce538`；写本文时本地 `claude/screen-title-20261202`（`2ca7721` 大屏标题去“物联网”、`b639693` 发布清单补充）有 2 个提交不在本分支，`git merge-tree` 试合无冲突——以部署当时线上实际为准。合入后重跑相关用例。
2. **无数据库迁移**，不加权限码（用 `iot.knowledge.read`）。依赖第 15 节病原知识库和第 15.2 节开关（迁移 047），本分支基于 `79ce538`，代码已包含；如线上还没执行迁移 047，按 §15.2 先执行。
3. **农事 nginx 两层（边缘和中继）白名单各加 2 行**，写在 `/knowledge/pathogen-media/` 那行后面（原文见 §15.3 和 `deploy/farm/nginx-farm-route-map.conf.example`）；两层都 `nginx -t` 通过后再 reload。图片沿用已有的 `pathogen-media` 那行。
4. **详细用药沿用平台开关**（§15.2，默认关），无新增配置。
5. **后端先上**，再**重新打包后台网页**（admin-web；大屏把资料 JSON 打进网页包，不重新打包大屏看不到品种），最后**上传小程序** `claude/mini-species-knowledge`（版本号由上传时定，当前 `config.js` 仍是 `0.6.5-rc.20261130`；上传 / 提审要用户点头）。新小程序遇到旧后端（404）时不显示品种选择，页面与现在一样。
6. **回退**：切回旧 release，两层 nginx 去掉这 2 行，reload；后台网页、小程序回到上一版；无数据需要清理。

## 7. 发现的问题（本任务不改 src 和资料，只记录）

没有发现阻塞上线的缺陷。以下是观察到的小问题和需要知道的事：

1. **低：罗非鱼水霉病第 2 张图（`tilapia-saprolegnia-2.webp`）主图只有 221×163 像素，和缩略图是同一个文件（字节相同）**。是从论文图 6C 小图裁出来的，放大看会糊。其余主图最小 368×246（`tilapia-tilv-2`）、384×288（`crop-tomato-leaf-mold-2`）。要不要换图或接受，由主控 / 用户定。
2. **低（文字口径）：“未查到登记药物”的概要有两种写法**——资料里本来就是 `NO_REGISTERED_DRUG` 的条目写“未查到登记在该作物上的药物；…”，按品种过滤后降级的写“未查到登记在龙眼上的药物；…”（后者是约定 C 规定的写法）。同一页（龙眼）里两种写法并存，不影响使用。
3. **知道即可：没有图片的条目较多**——荔枝 6 / 9、龙眼 7 / 10、沉香 5 / 6、圣女果 2 / 12 显示“图片待补”（见 §3.1）。
4. **知道即可：龙眼全品种只有 2 味药**，8 / 10 条“未查到登记药物”（“果树”大类登记按裁定不列）。
5. **知道即可：大屏的用量、安全间隔期文字在网页 JS 包里**（页面不显示；设计 §7.3 已定，与已上线的鱼类目录相同）。
6. **给浏览器检查的提示**：大屏知识库选作物时，顶部说明仍是鱼类那句“从水体变化，找到需要核查的病原…”和病原库版本号“整理候选版 …”（`PathogenKnowledge.tsx` 的 `kb-intro`，T3 未改）；主控在浏览器里看时顺带确认是否要改。
7. **文档：`SPECIES_PEST_CONTENT_TABLE_20261202.md` 第 8 节“待用户决定”是审查版快照**，用户已裁定（§5），未改该文件。
8. **环境：`.venv` 缺 numpy**，平台有 4 个测试文件两边都收集不了；之前锦鲤验收用 `uv run --with numpy …` 跑，本次没装包。
9. **上线前要合的提交**：本地 `claude/screen-title-20261202` 有 2 个提交不在本分支（大屏标题、发布清单），试合无冲突；它是否已上线要看线上 `RELEASE-SHA`。小程序 `config.js` 版本号未改（`0.6.5-rc.20261130`）。

## 8. 本次提交

本文；`docs/DEPLOYMENT.md` §15.3 补“上线前核对 RELEASE-SHA”一条和网页重新打包、小程序上传的说明。
