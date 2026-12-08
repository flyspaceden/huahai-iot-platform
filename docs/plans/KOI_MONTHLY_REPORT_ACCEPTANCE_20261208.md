# 锦鲤月度养殖报告 本机验收记录（2026-12-08）

状态：**本机真流程两个月（11 月、12 月）走通，两份 PDF 逐节看过；保险报告测试全过、代码零改动；小程序全量无新增失败；迁移 102 在临时库回退再重做都不报错。
平台 `tests/farm` 全量与 main 逐条对照新增失败 0。未部署、未推送、未上传小程序。**

对应设计：`docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md`；计划：`docs/plans/KOI_MONTHLY_REPORT_PLAN_20261208.md`（Task 9）。

代码：
- 平台：分支 `claude/koi-monthly-report-design-20261208`（基于 main @6eac214），验收时 HEAD `7c56aea`，本记录另起一个文档提交。
- 小程序：另一仓库分支 `claude/mini-koi-monthly-report-20261208`，HEAD `d2c05c3`。本次只跑测试，没有改，也没有上传。

**没有验证的**：真探头（探头读数按 `tests/farm/test_koi_detail_postgres.py` 的做法用替身给出，见第 1 节）；小程序在开发者工具 / 真机里打开 PDF；
真正两个进程同时跑（只有租约用例，见第 7 节第 3 条）；生产库、生产 nginx。全部是本机测试库 + 本机进程的结果，没有连任何服务器。

---

## 1. 造数据并跑真流程（Step 1）

在本机共用测试库（端口 55942）里用一次性脚本（`.local/koi-monthly-acceptance/`，不进 git）造数据、驱动流程：

- 公司：本地演练公司（测试用公司名，非真实公司），用 `koi_fixtures.koi_company` 临时改成锦鲤，用完改回水产养殖。
- 2 口池：1 号池有探头水温、pH、氨氮（11-08、11-09、12-24 三天断数）；2 号池只有手工 KH、GH（11 月、12 月各 2 次）；
  1 号池 11-26 另手测一次氨氮 0.0123。
  共用库里这家演练公司另有 625 口历史测试塘（别的用例留下的空塘），会把报告撑到几百页；生成期间临时改成 INACTIVE，结束原样恢复成 ACTIVE（625 口，已核对）。
- 6 条鱼（10-05 建档，K-006 为 11-03 建档）：
  - K-001 / K-002 / K-003：10、11、12 月各一张带体长的照片（3 条两个月都有可比体长）；K-001、K-002 11 月和 12 月照片有评分（同一模型版本，K-001 70→78，K-002 66→61）；
  - K-004：11-10 从 1 号池换到 2 号池；
  - K-005：11-15 卖出（当天录入）；
  - K-006：11-28 死亡，**12-05 才补录**。
- 用例行任务的系统账号（`farm.ensure_runtime_task_actor`，取法同 `tests/farm/test_runtime_tasks_postgres.py` / `test_koi_summary.task_actor`）调
  `runtime_tasks.koi_routine_once(service, actor, company_id, now=…)`，文件目录指向 `.local/koi-monthly-acceptance/storage/`：

| 调用 | 返回 | 结果 |
|---|---|---|
| `now=2026-12-01 06:05`（北京时间） | `{"seeded": 0, "summaries": 1, "purged": 0, "monthly": "ready"}` | 11 月报告 READY，`closing_keeping=5`，PDF 5 页，文件权限 0600 |
| `now=2026-12-01 06:15` 再跑一轮 | `monthly: "none"` | 不重出，只有一份文件登记 |
| `now=2027-01-01 06:05` | `{"seeded": 0, "summaries": 1, "purged": 0, "monthly": "ready"}` | 12 月报告 READY，`closing_keeping=4`，PDF 5 页 |

加减式（存进快照的数字）：
- 11 月：月初 5 + 新建档 1 − 卖出 1 − 淘汰 0 − 死亡 0 + 改回在养 0 − 删档 0 = 月底 5；
- 12 月：月初 **5（= 11 月报告存下的月底数）** + 0 − 0 − 0 − 死亡 1 + 0 − 0 = 月底 4。

收尾：删掉本次造的报告行、文件登记、鱼、流水、照片、评分、手工读数、每日摘要（共用库里核对过都是 0 条）；
两口验收池因有不可删的分组历史（`unit_group_history` 外键）删不掉，按其他用例的惯例改成 INACTIVE 并改名“月报验收塘-…”；
公司改回水产养殖（已核对 `business_type=AQUACULTURE`）。两份 PDF 留在 `.local/koi-monthly-acceptance/`（不进 git）。

## 2. 两份 PDF 逐节看（Step 2）

文件：`.local/koi-monthly-acceptance/koi-monthly-2026-11.pdf`、`koi-monthly-2026-12.pdf`（各 5 页，另用 `pdftotext` 核对了文字层）。

| 节 | 11 月 | 12 月 | 判断 |
|---|---|---|---|
| 一、概况 | 2 口池、在养 5、新建档 1、卖出 1、死亡 0、预警 0、完整度 93%（28/30）；5 句结论 | 在养 4、死亡 1、完整度 97%（30/31）；“1 号池的水温有 21 天进入注意或危险” | 对 |
| 二、水质 | 1 号池三项探头指标、四档天数（水温 7/21/0/0，pH 25/3/0/0，氨氮 25/0/0/3）；三张曲线，11-08、11-09 断开；手工氨氮 0.012；2 号池 KH/GH 表和手工读数 | 水温 0/9/21/0（12 月降到 12 ℃ 以下进“注意”），曲线 12-24 断开；2 号池 KH 60 注意、GH 320 注意 | 对；与造的数据逐项相符 |
| 三、预警和病害风险 | 本月没有记录 | 本月没有记录 | 对：本次没造预警；病害规则只有“柱状病（水温≥20 ℃ + 亚硝酸盐）”带水质条件，造的数据没有亚硝酸盐，不该触发 |
| 四、鱼群变化 | 新建档 K-006、卖出 K-005（实际 11-15）；换池 K-004 1 号池→2 号池；**没有 K-006 的死亡** | **死亡 K-006，录入 2026-12-05，实际 2026-11-28（补录）**；换池本月没有记录 | 对 |
| 五、生长 | 3 条可比，平均 +1.7 cm；最快 K-001 +2.5、K-003 +1.5，最慢 K-002 +1 | 平均 +0.7；最快 K-001 +1.5、K-002 +0.4，最慢 K-003 +0.3 | 对；最快 / 最慢不重叠 |
| 六、品相 | 2 条有评分（前 25% 1、前 50% 1）；进步 / 退步本月没有记录（10 月没有评分） | 前 10% 1、后 50% 1；进步 K-001 +8，退步 K-002 −5 | 对 |
| 七、照片和参赛 | 拍照 3 张、3 条鱼、视频 0、参赛没有记录 | 同 | 对 |
| 八、数据说明 | 统计区间 11-01 0 点至 12-01 0 点；按录入时间算月份；评分档不是公司内部排名；衍生指标不列入；病害提示不是诊断 | 区间 12-01 至 2027-01-01 | 对 |
| 附表 | 6 条（K-005 已出售、K-006 此时仍在养） | 5 条（K-005 上月已卖、本月不再列；K-006 已死亡） | 对 |

没有药名：两份 PDF 的文字层里检索“药”和常见渔药名（高锰酸钾、甲醛、敌百虫、硫酸铜、土霉素、恩诺沙星、氟苯尼考、聚维酮碘、二氧化氯等），都没有。

看到的小问题（第 1、2 条已在终审修复里改掉，见第 10 节；第 3 条仍在第 8 节）：
1. ~~只有手工读数的池，标题写成“2 号池（本月有水质数据 无数据 天）”~~ → 现在写“2 号池（本月有手工读数 2 天）”。
2. ~~增长去掉末尾 0（写 “+1” 不是 “+1.0”）~~ → 体长、增长一律 1 位小数。
3. 字体用的是不嵌入的 `STSong-Light`（与保险 AI 报告同一做法）。本机这个看图工具的渲染没有中文字体，栅格图里中文全空；文字层完整。手机上打开要靠系统自带中文字体替代，需在真机上看一眼。

## 3. 列表接口和文件接口（Step 3）

用本机 API（`create_farm_app`，文件目录同上）：

| 客户端 | 调用 | 结果 |
|---|---|---|
| admin（全公司场长） | `GET /organizations/{公司}/koi/monthly-reports` | 200；2026-12、2026-11 两条，都是 READY，带文件编号；`can_download=false`（没有“下载报告”，符合约定） |
| admin | `POST …/media/{文件}/access-url`（VIEW）→ `GET …/download` | 两份都 200，字节与生成的文件完全相同，开头 `%PDF-` |
| farmer（养殖员） | 列表、access-url（VIEW / DOWNLOAD） | 全部 404 |
| admin、farmer 拿别家公司的路径 | 列表、access-url | 403（公司上下文不符，平台通用把关；没有任何数据露出） |

## 4. 保险报告没受影响（Step 4）

- `uv run --extra dev pytest tests/farm/test_ai_report_worker.py tests/farm/test_ai_report_pdf.py tests/farm/test_ai_report_end_to_end_postgres.py tests/farm/test_ai_report_company_postgres.py tests/farm/test_insurer_ai_reports_postgres.py -q`：**59 passed**。
- `git diff origin/main --stat -- src/huahai_iot_farm/ai_report_*.py src/huahai_iot_farm/insurer_ai_reports.py`：**没有输出**（origin/main = 6eac214 = 本分支起点）。
- 迁移 102 不动 `farm.ai_report_*` 表和函数、不动 `runtime_task_scopes`；只把 `media_assets_upload_purpose_check` 在 094 的八个值后加一个 `KOI_MONTHLY_REPORT`。

## 5. 全量测试（Step 5）

### 5.1 平台 `tests/farm`

命令：`PYTHONPATH=.:src uv run --extra dev pytest tests/farm -q -p no:cacheprovider --continue-on-collection-errors`
（不带 `PYTHONPATH=.:src` 和 `--continue-on-collection-errors` 时，4 个文件导入 `scripts` / `tests` 包失败，整轮在收集阶段就中断；写法同第 4 期验收记录）。

结果：**106 failed / 79 errors**，4344 passed，590 skipped（22 分钟）。

计划里的基线“56 failed / 18 errors”是旧共享库上数的（第 4 期验收记录已说明：干净库上 main 是 98 / 79），不能直接比。所以按用例名逐条对照：
把本次失败 / 报错涉及的 40 个文件，用 origin/main（@6eac214，本分支起点）的代码在**同一个库**上再跑一遍（临时 worktree，跑完已删）：

- main：106 failed / 80 errors；与本分支的失败名单逐条比，只差 2 处，都不是本分支引起的：
  1. `test_document_image_transparency.py`：main 的临时环境缺 `pypdf` 导致整文件导入失败；补齐依赖后 main 上 `test_document_job_retains_alpha_and_opaque_black[RGBA]` 同样失败（与本分支一致）；
  2. `test_farm_postgres.py::test_photo_content_versions_privacy_void_and_pdf_merge`：main 那一轮失败、本分支通过；单独在 main 上重跑通过，是偶发。
- 失败里没有任何 `test_koi_monthly_*`；名字带 koi 的 4 条是 `test_kb_recognition_093_postgres.py`（知识库识别迁移 093 的用例，与锦鲤月报无关，main 上同样报错）。
- 平台改动涉及的 `permissions.py`、`media.py`、`production.py`、`koi_board.py`、`runtime_tasks.py` 相关文件里的失败（如 `test_effective_permissions.py`、`test_member_detail.py`）main 上逐条相同。

结论：**本分支新增失败 0。**全量跑完后核对过：演练公司仍是水产养殖，月报表里没有残留行。

另：`tests/admin/test_farm_deployment_assets.py`（不在 `tests/farm` 里）有 2 条失败，看报错是路径参数规则表的问题（与第 4 期验收记录 3.3 同类，本次没在 main 上逐条复核）；本分支没有改 nginx 示例，见第 9 节第 3 条。

### 5.2 小程序

`TZ=Asia/Shanghai node scripts/ci-test.js`（仓库自己的全量入口；Node 24 上直接 `node --test tests/` 会解析不了模块，按约定用脚本的文件清单形式）：
- 阻断测试 80 个文件、642 条：**全部通过**（含新加的 `tests/koi-monthly.test.cjs`）；
- 遗留测试：基线 61 个已知失败用例（`tests/legacy-known-failures.txt`），**清单外新失败 0 个**，转为通过 0 个；脚本退出码 0。

## 6. 迁移可回退（Step 6）

没有动共用库。在同一容器里临时建库 `koi_rollback_scratch_20261208`，用共用库的结构（`pg_dump -s`，已执行到 102）恢复进去（0 个错误），以 `huahai_owner` 身份：

1. 执行 `sql/baseline/next/rollback/102_koi_monthly_reports_down.sql`：通过；`farm.koi_monthly_reports` 已删，`media_assets_upload_purpose_check` 回到 094 的八个值；
2. 再执行一次回退脚本：通过（表不存在时跳过，CHECK 重写为同样八个值，可重复执行）；
3. 重新执行 `sql/baseline/next/102_koi_monthly_reports.sql`：通过；行级安全开启且强制、1 条策略、CHECK 含 `KOI_MONTHLY_REPORT`；
   用 `pg_dump -s -t farm.koi_monthly_reports` 与共用库比对，表结构、约束、策略、授权**完全一致**；
4. 删除临时库，容器里的临时文件一并删掉。

回退脚本的“还有报告 / 还有月报文件就拒绝”这两道守卫本次没有在临时库里触发（临时库只有结构没有数据）。

## 7. Review Focus 逐条对应

| # | 关注点 | 证明它的用例 / 观察 | 结果 |
|---|---|---|---|
| 1 | 12 月才补录的 11 月死鱼进 12 月“死亡”并标补录，11 月报告不变；12 月月初 = 11 月月底，加减式成立 | `test_koi_monthly_fish.py::test_backfilled_death_counts_in_month_recorded`；`test_koi_monthly_pdf.py::test_render_contains_sections_and_backfill_mark`；**本次真流程**：11 月 PDF 没有 K-006 死亡，12 月 PDF “死亡 K-006 录入 2026-12-05 实际 2026-11-28（补录）”，12 月月初 5 = 11 月 `closing_keeping` 5，两个月加减式都成立 | 通过 |
| 2 | 读探头序列时数据库出错：记失败排重试，不是“本月无数据”，不出缺水质的 PDF | `test_koi_monthly_water.py::test_read_raises_when_series_query_fails`、`::test_read_raises_when_latest_readings_query_fails`、`::test_read_raises_when_disease_catalog_unreadable`；`test_koi_monthly_worker_postgres.py::test_read_failure_is_failed_not_empty_and_retries_later`（QUEUED、attempts=1、30 分钟后重试、目录里没有文件）、`::test_fifth_failure_stops`、`::test_task_actor_passes_telemetry_read_gate` | 通过（全量里这些用例都过） |
| 3 | 每 10 分钟一轮、可能两个进程同时跑：同一公司同一月只出一份、只登记一个文件；月报出错不影响预警开启、每日摘要、清视频 | `test_koi_monthly_worker_postgres.py::test_generates_once_and_registers_file`、`::test_running_lease_blocks_second_worker`、`::test_lease_taken_during_render_discards_result`、`::test_expired_lease_takeover_counts_as_failure`、`::test_routine_survives_monthly_error`；`test_koi_monthly_102_postgres.py::test_runtime_can_queue_one_report_per_month`（UNIQUE）；**本次真流程**：06:15 再跑一轮返回 `none`，只有一份文件 | 通过（并发靠租约 + UNIQUE 证明，没有真的起两个进程） |
| 4 | 没权限的人拿文件编号直接调通用下载接口：养殖员、只管部分池的管理员、保险查看替身、别的公司一律 404 | `test_koi_monthly_api_postgres.py::test_others_get_404`（养殖员、全公司养殖员、只看、部分基地场长、只看大屏、保险查看替身、非锦鲤公司）、`::test_file_access_follows_same_rule`（VIEW / DOWNLOAD 都 404；旧文件、非 READY 报告的文件 404）；别的公司：`test_koi_monthly_102_postgres.py::test_other_company_rows_invisible`（行级安全）；**本次真流程**：farmer 列表、access-url 都 404；拿别家公司路径调用是 403（平台通用公司上下文把关，先于月报判定） | 通过；别的公司是 403 不是 404，见第 8 节 |
| 5 | 同月内卖出又改回在养、建档当月就删档：加减式两边都记，月底对得上；不在养的鱼删档不减在养数 | `test_koi_monthly_fish.py::test_sold_then_restored_and_created_then_deleted_in_same_month`、`::test_wrong_opening_raises`（对不上直接抛 `LedgerMismatch`，不会出错报告） | 通过 |

## 8. 偏差和已知不足

- **与约定 B 的偏差（已认可）**：氨氮、亚硝酸盐、余氯三项低浓度指标保留 **3 位**小数（约定 B 写的是“小数保留 2 位”）；统计先用原值算，最后才取舍。PDF 里 0.0123 显示为 0.012。
  终审修复后**预警最严重一次的读数**也按指标取位（氨氮、亚硝酸盐 3 位），同属这一偏差。
- **探头选取（已知限制，不改）**：水质统计和曲线取的是**这口池现在绑定的那一路探头**；月中换过探头的池，换之前那一路的读数不进报告。数据说明里写了“水质曲线取当前在用的那一路探头”。
- ~~空塘每口占一个小标题 + “本月没有记录”~~：终审修复后合成一句“以下鱼池本月没有水质记录：…”，概况里的鱼池数照样算它们。
- 中文字体不嵌入（第 2 节第 3 条），上线前在真机微信里打开一份看一眼。
- 别的公司的人调本公司路径得到 403（公司上下文不符），不是 404；不露数据，但与“一律 404”的字面说法不同。
- 本次没有造水质预警、参赛记录、视频，这几节只看到“本月没有记录”的样子；有内容时的排版由 `test_koi_monthly_pdf.py` 的样例覆盖。
- 生成时间写的是实际出报告的时刻（本次是 2026-12-08），不是传入的 `now`；线上二者一致。

## 9. 上线要做的事（每一步都要用户单独同意；完整步骤见 `docs/DEPLOYMENT.md` 第 19 节）

1. **合并**：平台分支合进 main；小程序分支合进小程序 main。
2. **执行迁移 102**（物联网服务器，先全库备份）：`sql/baseline/next/102_koi_monthly_reports.sql`。
   回退：先回代码，再执行 `sql/baseline/next/rollback/102_koi_monthly_reports_down.sql`（有报告行或月报文件时会拒绝，要先导出备份并清掉）。
3. **nginx 白名单加 1 条**：`GET /api/iot/farm/v1/organizations/{公司}/koi/monthly-reports`。终审修复已把它写进 `deploy/farm/nginx-farm-route-map.conf.example`
   （第一个 map，有测试守着）；上线时照抄进中继和边缘两层，否则小程序拿不到 200，入口会一直不显示。文件仍走已有的 `media/{文件}/access-url` 和 `download`。
4. **发平台**：重启 API 和 `huahai-farm-koi-routine` 服务（报告由例行任务在每月 1 日 06:00 以后出上个月的；PDF 写在 `HUAI_FARM_PRIVATE_STORAGE_ROOT`，与 API 同一服务用户；
   `koi-routine` 没配这个变量时月报直接跳过）。新代码启动时核对 `farm.koi_monthly_reports`，**迁移 102 不先执行，API 起不来**。
5. **传小程序**：上传体验版，真机打开一份月报看字体和分享菜单，再提审。
6. 需要重出某月时用 `scripts/koi_monthly_report_reset.py`（只能重置当前应出的那个月；用平台虚拟环境 `/opt/huahai-iot-platform/.venv/bin/python` 跑，
   系统 python3 导入不了 `huahai_iot_farm`）。旧 PDF 文件留在私有目录，确认新报告出了再手动删。

## 10. 终审修复（2026-12-08）

终审提出的问题全部按定下的做法改了（逐条见 `.superpowers/sdd/KOI_MONTHLY_REPORT_PLAN_20261208/final-fix-report.md`）。影响报告内容的：

- 病害风险：没有探头、改用手工的氨氮 / 亚硝酸盐 / 硝酸盐，当天的手工读数（取当天最高值，三项都是越高越差）也参与规则判断；水温仍只取探头。
- 品相只认评分服务**当前模型**的评分（与小程序同一口径；服务没报到过时都算当前）。
- 附表“体长”= 本月最后一次量的，本月没量过写“—”。
- 概况评分句：没有前 10% 档的鱼时不写“其中 0 条在…”。
- 列表接口：已过生成期还停在排队 / 生成中的更早月份报“生成失败”。
- 读最新探头读数遇到并发冲突（SerializationFailure / DeadlockDetected）原样抛出交给事务重试，不再算一次生成失败。
- 启动必需表加 `farm.koi_monthly_reports`；重置脚本补了库测试。

修完后用同一个 `.local/koi-monthly-acceptance/` 脚本重跑了一遍真流程（另加一口完全没有水质记录的“3 号池”），两份 PDF 各 5 页，逐页看过：
2 号池标题“本月有手工读数 2 天”；“以下鱼池本月没有水质记录：3 号池”；增长 “+1.0”“+0.4”，体长 “29.0”；11 月概况“本月 2 条鱼有评分。”（不再写“其中 0 条”）；
“六、品相”整节与评分档表在同一页；12 月附表 K-004、K-006 体长“—”。收尾同第 1 节（报告行、文件登记、鱼、读数都删了；
两次重跑新建的 6 口验收池删不掉，改成 INACTIVE 并改名“月报验收塘-…”；临时停用的历史测试塘恢复 ACTIVE；公司改回水产养殖）。
