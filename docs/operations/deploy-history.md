# 华海农业物联网 · 生产部署历史（脱敏版）

本文件是**脱敏版**部署历史：只保留日期、内容、提交号、release 目录名、迁移编号、nginx 是否改动、网页入口文件名、小程序版本和回滚要点。
原始逐条记录（含服务器地址、账号、备份哈希全文、执行回执等）只保存在维护人本机的部署记录里，不进仓库。

称呼约定：

- **物联网服务器**：跑 API、各 `huahai-farm-*` 单元、PostgreSQL 和内层 nginx（中继）的那台。
- **边缘服务器**：对公网的宝塔 nginx、后台/大屏网页 `/var/www/huahai-iot-admin/dist/api/`、农贸市场官网的那台。
- 人员一律用角色：用户（项目负责人）、平台超管、公司负责人、执行者（Claude）。
- 日期以原始记录标题为准；原始记录写了不同的“服务器时间”时在括号里注明。

## 追加规则（每次发布后必做）

每次在生产上做完发布或运维动作，在“历史索引”表**最上面**加一行，并在“最近发布详情”里加一节（只保留最近三次，更早的删掉详情、只留索引行）。
写之前按文末“脱敏自查”跑一遍 grep。模板：

```markdown
### YYYY-MM-DD 内容一句话（授权：用户原话摘要）
- 代码：分支 `xxx` @短提交号；release `/opt/huahai-iot-releases/<release 名>/platform`；有无迁移、编号。
- 备份：物联网服务器 / 边缘服务器 `/var/backups/<目录>/`（列文件名，不写哈希全文）。
- 切换：drop-in 后缀、清单文件名；重启了哪些单元；healthz / 5xx / Traceback 结果。
- nginx：哪一层、加了几行、插在哪个 map 的哪一行后。
- 网页：入口 `index-旧.js` → `index-新.js`，增量文件数。
- 小程序：版本号、提交、是否设体验版 / 提审。
- 回滚：按顺序写可直接复制的命令（路径可写，不写任何口令）。
```

## 当前线上（2026-12-09 08:06 CST）

> **本节和“最近发布详情”停在 2026-12-09，之后的发布没有逐条补进来，不要照本节回滚。** 2026-12-24 06:30 CST 线上是：后端 main `99bd6d33`、release `farm-20261224-overview-speed`，网页 main `0a443b97`，网页入口 `index-DaDb_YEr.js`；小程序开发版 `0.6.21-rc.20261223`（未设体验版、未提审）。回滚看 `docs/DEPLOYMENT.md` 对应章节和 `deploy.py status`。

| 部分 | 当前版本 |
|---|---|
| 后端（API + 10 个 farm 单元 + 4 个可选单元） | 提交 `5a0584b`，release `farm-20261208-ai-billing`（`/opt/huahai-iot-releases/farm-20261208-ai-billing/platform`）；`huahai-farm-koi-routine` 每月 1 日 06:00 后出上个月的锦鲤月度养殖报告 |
| 可选单元 | `huahai-farm-koi-scoring`（锦鲤品相评分，active）、`huahai-farm-kb-recognition`（病虫害拍照识别，active，开关开着；**12-08 起锦鲤公司只有「锦鲤」一个品种**）、**`huahai-farm-ai-reports`（承保基地 AI 分析报告，12-07 新装，active，两个模型开关开着；保险期还没填，所以还没有报告）**；**`huahai-billing`（AI 用量计量的收费服务，12-09 新装，只听本机 8096，active；只记账、不拦截、不扣费）** |
| 数据库迁移 | 最新已执行 110 → 112 → 111（12-09 AI 用量计量）；此前 102（12-08 锦鲤月度养殖报告）、此前 100 → 101（12-08 承保基地第 4 期）、 094 → 099、093、090 → 092 → 091、048 |
| 后台 / 大屏网页 | 入口 `index-C7vZn0Sm.js`（从 main `5a0584b` 构建；平台管理员多一个“AI 用量与成本”页） |
| 小程序 | 开发版 `0.6.16-rc.20261208`（提交 `4940705`，本地标签 `v0.6.16-rc.20261208`，主包 1.93 MB）；**未设体验版、未提审** |

10 个随发布切换的单元：`huahai-iot-admin`、`huahai-farm-evaluate`、`huahai-farm-notifications`、`huahai-farm-quality-reports`、
`huahai-farm-weather`、`huahai-farm-lab-documents`、`huahai-farm-pond-map`、`huahai-farm-koi-routine`、`huahai-farm-market-export`、`huahai-farm-water-analysis`；
另有三个可选单元跟着切 drop-in、只 try-restart、不作为闸门（`docs/operations/deploy-script.md`“可选单元”；`huahai-farm-ai-reports` 从 12-07 之后的发布起由脚本自动切换）。
切换方式：每个单元加一个 systemd drop-in（文件名比上一版多一个 `z`，保证最后加载），覆盖 `WorkingDirectory` 和 PYTHONPATH 环境文件；旧 release 和旧 drop-in 都保留，所以回滚 = 删掉本次 drop-in。

**当前生效的回滚方法**：先回退 AI 用量计量（回到 `92aaf8d` / `farm-20261208-koi-monthly`）。最快的办法不用回代码，只停计量：
把 `farm-common.env` 里 `HUAI_BILLING_URL` 一行、`admin.env` 里 `HUAI_ADMIN_BILLING_` 开头的两行注释掉（两个文件都有 `.bak-ai-billing-20261209`），逐个重启对应单元；
之后没有进程再连收费服务，AI 功能本身不受影响。需要时再 `systemctl disable --now huahai-billing`。要回代码：

```bash
python3 scripts/release/deploy.py rollback web --name ai-billing-web --date 20261208 --yes
python3 scripts/release/deploy.py rollback backend --name ai-billing --date 20261208 --yes
```

迁移 110–112 可以留着（旧代码不碰 billing 区；112 只多返回两个键）；要撤按 `docs/DEPLOYMENT.md` 20.13。两层 nginx 新加的 6 条可留，要撤用 `.bak-ai-billing-20261209` 覆盖回去。
全库备份 `/data/backups/huahai-billing-20261208/database.dump`。

再往前回退锦鲤月度养殖报告（回到 `de968d3` / `farm-20261207-phase45`，只有后端）：

```bash
python3 scripts/release/deploy.py rollback backend --name koi-monthly --date 20261208 --yes
```

代码回退后迁移 102 可以留着（旧代码不用它）；要撤按 `docs/DEPLOYMENT.md` 19.4 执行 `sql/baseline/next/rollback/102_koi_monthly_reports_down.sql`。
两层 nginx 新加的 1 条月报列表路由可留（旧代码返回 404），要撤用 `.bak-koi-monthly-20261208` 覆盖回去。
全库备份 `/data/backups/huahai-koi-monthly-20261208/database.dump`。小程序回滚：重新上传 `0.6.15-rc.20261208`（提交 `9987860`）。

再往前回退承保基地第 4、5 期（回到 `4625d0f` / `farm-20261207-kb-koi-only`）：

```bash
python3 scripts/release/deploy.py rollback web --name phase45-web --date 20261207 --yes
python3 scripts/release/deploy.py rollback backend --name phase45 --date 20261207 --yes
```

代码回退后迁移 100、101 可以留着（旧代码不用它们）；要撤就按 101 → 100 执行 `sql/baseline/next/rollback/` 下的 down 脚本（有种植记录或天气预警时拒绝；
`farm.alert_logs` 清理须超级用户并 `SET LOCAL session_replication_role = replica`）。两层 nginx 新加的 3 条种植记录路由可留（旧代码返回 404），
要撤用 `.bak-phase45-20261208` 覆盖回去。全库备份 `/data/backups/huahai-phase45-20261208/database.dump`。小程序回滚：重新上传 `0.6.14-rc.20261207`（提交 `ceb2849`）。

再往前回退锦鲤公司只保留锦鲤（回到 `86c0285` / `farm-20261208-rain-edge`，无迁移）：

```bash
python3 scripts/release/deploy.py rollback web --name kb-koi-only-web --date 20261207 --yes
python3 scripts/release/deploy.py rollback backend --name kb-koi-only --date 20261207 --yes
```

再往前只回退 12-08 的日雨量修复和演示名字清理（回到 `a99b34b` / `farm-20261207-ai-reports`，无迁移）：

```bash
python3 scripts/release/deploy.py rollback web --name rain-edge --date 20261208 --yes
python3 scripts/release/deploy.py rollback backend --name rain-edge --date 20261208 --yes
```

再往前回到锦鲤识别版 `4e1e318` / `farm-20261205-kb-koi`（先做上面两步）：

```bash
# 1) 先停并禁用报告服务（旧代码没有它）
systemctl disable --now huahai-farm-ai-reports
# 2) 本机（仓库根目录，main）：网页回到 index-JJ3L2CFR.js，后端回到 4e1e318
python3 scripts/release/deploy.py rollback web --name ai-reports-web --date 20261207 --yes
python3 scripts/release/deploy.py rollback backend --name ai-reports --date 20261207 --yes
# 3) 两层 nginx 可留着（旧代码对新路径返回 404）；要撤就用 .bak-ai-reports-20261207 覆盖回去，nginx -t 后 reload
```

迁移 094–099 回退按 `docs/DEPLOYMENT.md` 16.10.4 / 16.11.4（先回代码，再 099 → 094；097 在有地块档案或新加作物时拒绝回退）；
全库备份 `/data/backups/huahai-ai-reports-20261207/database.dump`。只想停 AI 小结：`farm-ai-reports.env` 两个开关改回 `false`，`systemctl restart huahai-farm-ai-reports`。
**以后要回退 090，必须先回退 094–099**（`docs/DEPLOYMENT.md` 18.6）。
小程序回滚：重新上传 `0.6.13-rc.20261207`（提交 `7e3cf19`）为开发版。再往前回退见下面各节。

## 待发布（未上线，只是说明）

（无）

## 历史索引（按时间倒序）

“迁移”一列：`—` 表示无迁移；“nginx”一列指路由白名单 / 站点配置是否改动；“网页入口”写发布后的入口文件，`不变` 表示未动网页；“小程序”只写当次上传的开发版。
2026-11-18 之前的发布由逐步脚本执行，原始记录里只有回执，部分字段未记（写 `未记`）。

| 日期 | 内容 | 后端提交 / release | 迁移 | nginx | 网页入口 | 小程序 | 回滚要点 |
|---|---|---|---|---|---|---|---|
| 2027-01-02 | 每天日出、日落自动拍照（PR #91） | `2164f475` / `farm-20270102-sun-times` | 161（加两列、四个函数，改两个函数） | 不变 | `index-CQsZUk08.js` → `index-DyPLnODy.js` | 不变 | 先 `deploy.py rollback web --name sun-times-web --date 20270102 --yes`，再 `rollback backend --name sun-times` 同日期；迁移见 `docs/DEPLOYMENT.md` 第 41 章 |
| 2027-01-02 | 保险授权、保险公司大屏、人员权限的文字把地块也写上（PR #89） | `3b862a32` / `farm-20270102-access-wording` | — | 不变 | `index-CXzgBBiu.js` → `index-CQsZUk08.js` | 不变 | `deploy.py rollback web --name access-wording-web --date 20270102 --yes`，再 `rollback backend --name access-wording` 同日期（先退后面的） |
| 2027-01-02 | 塘和地块都包括的地方不再只写塘（PR #86）；盒子设置窄屏排版、升级进度、加拍照时间改成两个下拉框（PR #88）；拍照时间块右上角加“×”（PR #90） | `2f1273ad` / `farm-20270102-pond-field-wording` | — | 不变 | `index-CryOUwWB.js` → `index-CXzgBBiu.js` | 不变 | `deploy.py rollback web --name time-blocks-web --date 20270102 --yes`，再 `rollback backend --name pond-field-wording` 同日期（先退后面的） |
| 2027-01-02 | 种植基地的遥感只看卫星图和影像日期，不再显示水面内容；“塘总览”改叫“塘/地块总览”（PR #84），只更新网页 | 不变 | — | 不变 | `index-B8JuZQX6.js` → `index-CryOUwWB.js` | 不变 | `deploy.py rollback web --name field-remote-content --date 20270102 --yes`；要再往前退，先退这一次 |
| 2027-01-02 | 种植基地的遥感弹窗写“地块识别”（PR #81）；单个基地的大屏选中地块时也读取遥感（PR #82），都只更新网页 | 不变 | — | 不变 | `index-K4NDuPAS.js` → `index-D0PDQBy7.js` → `index-B8JuZQX6.js` | 不变 | 先 `deploy.py rollback web --name field-screen-remote --date 20270102 --yes`（只退 #82），再退 #81 用 `--name remote-plot-title` 同日期 |
| 2027-01-01 | 自己定拍照时间（精确到分钟）、“马上拍一次”；相机列表可以直接删除相机（PR #79）；下发服务换到新目录；登记 2.5.2-ed2 | `17e49f05` / `farm-20270101-camera-times` | 160（加两列、两张表） | 不变 | `index-BvUIk5ok.js` → `index-K4NDuPAS.js` | 不变 | 先 `deploy.py rollback web --name camera-times-web --date 20270101 --yes`，再 `rollback backend --name camera-times` 同日期；下发服务和迁移见 `docs/DEPLOYMENT.md` 第 40 章 |
| 2027-01-01 | 调球机弹窗一屏放下，步子默认“大”（PR #77，只更新网页） | 不变 | — | 不变 | `index-C-jGNfIB.js` → `index-BvUIk5ok.js` | 不变 | `deploy.py rollback web --name ptz-panel-web --date 20270101 --yes` |
| 2027-01-01 | 第一次装 ED2 盒子可以选 4G 或 WiFi（PR #75，只更新网页） | 不变 | — | 不变 | `index-LXbmhoEB.js` → `index-C-jGNfIB.js` | 不变 | `deploy.py rollback web --name box-first-4g-web --date 20270101 --yes`；已经用 4G 装好的盒子不受影响 |
| 2027-01-01 | 在后台改了盒子联网方式，约 1 分钟内来取（PR #73，盒子要装 2.5.1-ed2 才有）；打开调球机开关；下发服务换到新目录 | `1ba95e20` / `farm-20270101-box-refresh` | 159（只加一个查询函数） | 不变 | `index-BupUkMJ8.js` → `index-LXbmhoEB.js` | 不变 | `deploy.py rollback web --name box-refresh-web --date 20270101 --yes`，再 `rollback backend --name box-refresh` 同日期；下发服务和迁移见 `docs/DEPLOYMENT.md` 第 39 章 |
| 2026-12-31 | 盒子 4G 和 WiFi 主备自动换，后台和插 USB 都能改（PR #72）；登记 2.5.0-ed2 | `43a51427` / `farm-20261231-box-network` | 157、158 | 两层都改 | `index-BpGzB2pj.js` → `index-BupUkMJ8.js` | 不变 | `deploy.py rollback web --name box-network-web --date 20261231 --yes`，再 `rollback backend --name box-network` 同日期（先退 01-01 的）；退 157 会删掉已存的联网设置，见第 38 章 |
| 2026-12-24 | 系统审计只读当前页，翻页、筛选、搜索变快（PR #67）；塘总览里的种植地块不再写“空塘”、不给放苗（PR #66） | `782bfdf7` / `farm-20261224-audit-page` | 156（只加两个只读函数，不动表和数据） | 不变 | `index-DaDb_YEr.js` → `index-2MOvOLmI.js` | 不变 | `deploy.py rollback web --name audit-page-web --date 20261224 --yes`，再 `rollback backend --name audit-page` 同日期（之后又有新发布时先退新的）；退迁移见 `docs/DEPLOYMENT.md` 第 37 章，不用重启服务 |
| 2026-12-24 | 塘多时更快：塘读数函数每个基地只算一次（PR #59）、预警评价按基地一次取读数（PR #60）、保险公司首页一家公司只查两次（PR #61） | `99bd6d33` / `farm-20261224-overview-speed` | 154、155（只换两个函数，不动表和数据） | 不变 | 不变 | 不变 | `deploy.py rollback backend --name overview-speed --date 20261224 --yes`；退迁移见 `docs/DEPLOYMENT.md` 36.2 和 16.13，不用重启服务，和代码先后随意 |
| 2026-12-24 | 后台长列表统一翻页、筛选、排序（PR #57），保险授权和接入检查的名单也一样（PR #58）；小程序长列表分批显示（小程序 PR #19）和“记一笔”草稿能存上（小程序 PR #18） | `0a443b97` / `farm-20261223-long-lists` | — | 不变 | `index-CA95rSpU.js` → `index-DaDb_YEr.js` | 开发版 `0.6.21-rc.20261223`（小程序主线 `8cd2254e`，主包 1.97 MB，未设体验版、未提审） | `deploy.py rollback web --name long-lists --date 20261223`、`rollback backend --name long-lists --date 20261223`（都加 `--yes`）。退了后端，开发版小程序会读不出列表，要从标签 `v0.6.20-rc.20261221` 用新版本号重新上传；更早的小程序不受影响 |
| 2026-12-23 | 后台窄窗口里地块名不再竖排，摄像头表格最右一列不再被截（PR #55，只有网页样式） | 网页 `bd80e3f8`；后端不变 | — | 不变 | `index-Dh4TD8ky.js` → `index-CA95rSpU.js` | 不变 | `deploy.py rollback web --name admin-narrow-web --date 20261223` |
| 2026-12-23 | 后台窄窗口里基地列表的名称不再压到旁边一列（PR #53，只有网页样式） | 网页 `4b02004e`；后端不变 | — | 不变 | `index-E-ev4bHk.js` → `index-Dh4TD8ky.js` | 不变 | `deploy.py rollback web --name base-list-narrow-web --date 20261223` |
| 2026-12-23 | 果园摄像头第 2 期：AI 看照片和存证（新任务 `huahai-farm-camera-ai` 已装，**AI 两个开关都关着**）；一起带上拍单识别认千位逗号的修复 | `719cfb8a` / `farm-20261222-camera-ai` | 153 | 中继、边缘各 +4 行（3 条 GET 和注释） | `index-CUslMFPK.js` → `index-E-ev4bHk.js` | 不变 | 先 `systemctl disable --now huahai-farm-camera-ai`，再 `deploy.py rollback web --name camera-ai-web --date 20261222`、`rollback backend --name camera-ai --date 20261222`；153 已写入每日摘要，退不掉，留着对旧代码无害 |
| 2026-12-22 | 设备进出库第一步（进货、库存、出库；拍单识别没开）。07:17 第一次上线因函数重名后台停约 3 分钟、已撤回，改名后 09:26–09:30 重新上线 | `e6f322d1` / `farm-20261221-device-stock-2` | 151 | 中继、边缘各加 `/stock/` 29 行和一段传文件的 location | `index-rd1piaOO.js` → `index-CUslMFPK.js` | 不涉及 | `deploy.py rollback web --name device-stock-web`、`rollback backend --name device-stock-2`（都加 `--date 20261221 --yes`）；nginx 留着；151 只有台账全空才退得了，见 `DEPLOYMENT.md` 34.5 |
| 12-08（服务器 12-09 06:50–08:06） | AI 用量计量（收费系统第一期）：新收费服务 `huahai-billing`，各模型调用记用量和成本，平台后台“AI 用量与成本”页；只记账不收费 | `5a0584b` / farm-20261208-ai-billing | 110 → 112 → 111 | 是，两层 admin 各 +6 | index-C7vZn0Sm.js | 不变 | 见“当前线上” |
| 12-08（服务器 12-09 00:04–00:30） | 锦鲤月度养殖报告（每月 1 日自动出上个月 PDF，小程序锦鲤首页「月度报告」） | `92aaf8d` / farm-20261208-koi-monthly | 102 | 是，两层 farm 各 +1 | 不变 | 0.6.16-rc.20261208 | 见“当前线上” |
| 12-08（服务器 10:49–11:10） | 承保基地第 4 期（地块土壤预警、基地天气预警、种植记录）+ 第 5 期（公司大屏地块画面） | `de968d3` / farm-20261207-phase45 | 100 → 101 | 是，两层 farm 各 +3 | index-B8iEPUoe.js | 0.6.15-rc.20261208 | 见“当前线上” |
| 12-07（服务器 12-08 05:08–05:12） | 锦鲤公司拍照识别只保留「锦鲤」（不显示品种）；另：两个基地大屏公司名称去掉“物联网”（后台配置发布，不是代码） | `4625d0f` / farm-20261207-kb-koi-only | — | 否 | index-DsNPLmif.js | 0.6.14-rc.20261207 | 见“当前线上” |
| 12-07（服务器 12-08 04:46–04:50） | 报告日雨量首尾缺测标“不完整”（#12）+ 演示数据名字清理（#10）随发布上线 | `86c0285` / farm-20261208-rain-edge | — | 否 | index-DeXIxTsa.js | 不变 | deploy.py rollback web/backend --name rain-edge |
| 12-07（服务器 12-08 01:29–02:00） | 承保基地 AI 分析报告 1–3 期（报告、地块底座、氮磷钾）+ 新单元 huahai-farm-ai-reports | `a99b34b` / farm-20261207-ai-reports | 094 → 099 | 是，两层 farm +10、admin +9 | index-CBCXb5NP.js | 0.6.13-rc.20261207 | 见“当前线上” |
| 12-06 12:44 | 拍照识别加「锦鲤」品种（只给锦鲤公司；须报告疫病黄框） | `4e1e318` / farm-20261205-kb-koi | 093 | 否 | index-JJ3L2CFR.js | 0.6.12-rc.20261206 | 见“当前线上” |
| 12-06 07:29 | 病虫害拍照 AI 识别上线（开关关）+ 发布脚本 rsync 热修复（#4） | `6668bf7` / farm-20261205-kb-recognition | 090 → 092 → 091 | 是，两层各 +6 | index-DLTkhjHH.js | 0.6.9-rc.20261206 | 删 kb-recognition drop-in，回 84cecc4 |
| 12-06 07:05 | 锦鲤品相评分（另一会话执行；评分单元 MemoryHigh 放宽到 2900M） | `84cecc4` / farm-20261205-koi-scoring | 048 | 是，两层各 +2 | 不变 | — | deploy.py rollback backend --name koi-scoring |
| 12-03 下午 | 知识页去提示条、分类栏修复（只改小程序） | 不变 | — | 否 | 不变 | 0.6.8-rc.20261203 | 重传 0.6.7 |
| 12-03 12:14 | 病虫害知识库补齐图片（+17 张授权照片、+7 张自绘图） | `120186b` / farm-20261203-images | — | 否 | index-D6IWCeIV.js | 0.6.7-rc.20261203 | 见“当前线上” |
| 12-03 09:25 | 五个品种病虫害知识库（荔枝/龙眼/圣女果/沉香/罗非鱼） | `59e7f86` / farm-20261203-species | — | 是，两层各 +2 | index-Dlv4E8y_.js | 0.6.6-rc.20261203 | 删 species drop-in，回 79ce538 |
| 12-02 | 大屏标题去掉“物联网”（只换网页，提交 2ca7721） | 不变（79ce538） | — | 否 | index-DyD0qQzX.js | — | cp 网页备份 |
| 11-30 | 保险公司查看授权 1–5 期 + 资料分类 | `79ce538` / farm-20261129-insurer | 062、070–077 | 是，两层 farm +23、admin +18，limit_except 加 DELETE | index-ClK_hj9K.js | 0.6.5-rc.20261130 | 先回代码，再 077→070 down |
| 11-29 | 小程序文案“AI病害模型” | 不变 | — | 否 | 不变 | 0.6.3 → 0.6.4-rc.20261129 | 体验版切回上一版 |
| 11-29 | 大屏方案 D 布局 + 增氧建议探头匹配 | `a667005` / farm-20261129-screen | — | 否 | index-Daq3l5_m.js | — | 删 screen drop-in，回 4a8199a |
| 11-29 | 大屏资质资料 PDF 预览加高（只改网页，f5920f5） | 不变 | — | 否 | index-BwDh-4vz.js | — | cp 网页备份 |
| 11-29 | PDF 预览空白：边缘后台站点 CSP 加 frame-src，frame-ancestors / XFO 改同源 | 无代码 | — | 是，边缘站点安全头 | 不变 | — | cp 站点 .before 备份 |
| 11-28（服务器 11-29） | 联合发布：病原配图与用药、锦鲤病害知识、详细用药开关、AI 水质分析单元 | `4a8199a` / farm-20261128-release | 047、061 | 是，两层 +5 | index-BqvJnyc-.js | — | 停 water-analysis → 删 drop-in → 可选 061/047 down |
| 11-28 | 农贸市场公开水质导出（market-export 新单元 + 官网取数） | `b1d7fc7` / farm-20261128-market | 060 | 是，内网新站点 + 官网站点 | 不变 | — | 停两个 timer/单元，060 down |
| 11-27（服务器 11-28） | 锦鲤鱼视频后端 | `e6e5505` / farm-20261127-koi-video | 046 | 否 | 不变 | — | 先回代码再 046 down（有 VIDEO 行时拒绝） |
| 11-27 | 当前位置地址改从天气接口取 | `82c9aac` / farm-20261127-addrweather | — | 否 | 不变 | — | 删 addrweather drop-in |
| 11-27 | 锦鲤通道上线 + 新单元 huahai-farm-koi-routine；当日网页补丁 9bcf7cb | `3c998f8` / farm-20261127-koi | 040–045 | 是，两层 +19 | index-BOUF5n95.js → index-B6Fwl1Q3.js | — | 停 koi-routine → 删 drop-in |
| 11-25 | 当前位置天气接口 + 地址共用缓存 + 后台“未启用”灰色 | `a90ce31` / farm-20261125-locweather | — | 是，两层 +1 | index-CWmCEj8z.js | 未上传 | 删 drop-in + cp 网页 |
| 11-25 | 人员页改姓名/手机号/移出公司 | `81ff029` / farm-20261125-peopleedit | 027 | 是，两层 +1 | index-Cfh6p2BK.js | — | 删 drop-in + cp 网页 |
| 11-24 | 设备中心筛选、探头归到盒子下（只改网页，e409b29） | 不变 | — | 否 | index-u4y9hhji.js | — | cp 网页备份 |
| 11-24（服务器 11-25） | 盒子拆回 / 报废 | `cd6021f` / farm-20261124-boxretire | 026 | 是，两层 +2 | index-HZIEAbGz.js | — | 删 drop-in + cp 网页 |
| 11-24（服务器 11-25） | 读数卡片 / 设备中心显示探头型号名 | `f91f54d` / farm-20261124-tilelabel | 025 | 否 | 不变 | — | 删 drop-in |
| 11-24（服务器 11-25） | 用户系统简化一至六期 | `3651f36` / farm-20261124-usersys | 010–023 + 补 024 | 是，两层增删多条 | index-B9uYRRma.js | — | 回代码；库按 024→010 down |
| 11-23（服务器 11-24） | 设备中心探头按自己的数据算状态 | `3b5d2ff` / farm-20261123-probestatus | 009 | 否 | 不变 | — | 删 drop-in；先回代码再删函数 |
| 11-23 | 现场接探头问题 1–4（只改网页，50c2d76） | 不变 | — | 否 | index-CvxZFfm4.js | — | cp 网页备份 |
| 11-21 | 公司改名入口、加探头修正（网页三次：2124fe8 / 21df30a / a04ecab） | 不变 | — | 否 | index-3wy8fLER.js | — | 逐次 cp 网页备份 |
| 11-20（服务器 11-21） | 遗留清零 + 大屏/菜单/设备引导 | `7442214` / farm-20261120-backlog | 006–008 | 是，两层 +5 | index-CWiOiV9-.js | 0.4.2-rc.20261120 | 删 drop-in；库 008→006 down |
| 11-20 | 后台网页修复两次（8fad678 / b5c2e02） | 不变 | — | 否 | index-CiRFe0ut.js | — | cp 网页备份 |
| 11-20 | 上线后点测修复 | `dfdbf6f` / farm-20261120-postlaunch | — | 否 | index-CzkOTmUW.js | 0.4.1-rc.20261120 | 删 drop-in + cp 网页 |
| 11-19 | 预警系统重做 + 前端整体优化 | `ea765f1` / farm-20261119-alerts | 005 | 是，两层 +14 | index-BaU22xjJ.js | 0.4.0-rc.20261119 | 停单元→导出预警表→005 down→删 drop-in |
| 11-18 | 塘总览 / 设备中心 / 人员三系统重做 | 未记 / farm-20261118-redesign-api | baseline/next 001–004 | 是，两层 +12 | index-4BAMdPor.js | 0.3.14-rc.20261118 | 删 drop-in + cp 网页；004 down 会删已验证手机号 |
| 11-18 | 测试数据清理（脚本 cleanup_test_data.py，删 1259 行） | — | — | 否 | 不变 | — | 从清理前备份恢复到新库核对 |
| 11-16 | 塘图 v7 修复（pond-map-v7-worker） | 未记 | 未记 | 未记 | 不变 | — | 见本地回执 |
| 11-15 | 人员管理发布（数据库包 r2、两层路由、网页 r1/r2d） | 未记 | 有，编号未记 | 是 | 未记 | 0.3.12 / 0.3.13 | 见本地回执 |
| 11-14 | 小程序手机兼容修复 | 不变 | — | 否 | 不变 | 0.3.11-rc.20261114 | — |
| 11-13 | 每塘资料发布 | 未记 / farm-20261113-pond-documents | 未记 | 是 | 未记 | 0.3.10-rc.20261113 | 见本地回执 |
| 11-13 | 小程序 039 修复（含 API/库/路由/网页）+ 历史授权兼容修复 | 未记 | 有，编号未记 | 是 | 未记 | 0.3.9-rc.20261113 | 见本地回执 |
| 11-12 | 后台体验第四、五轮（预警原因路由、大屏补丁等）；探头来源标签、增氧建议、无基地角色授权 | 未记 | 有函数迁移 | 是 | 多次切换 | 0.3.4 – 0.3.8 | 见本地回执 |
| 11-10 – 11-12 | 后台首屏、系统健康、大屏目录、慢查询、实时读数等性能修复（多次 stage/switch，部分已撤回） | 多个 farm-20261110-* | 165–168 等 | 部分 | 多次切换 | — | 各次 deploy.py restore |
| 11-09 | 阳江永兴历史查询试点 | 未记 | 162、163 | 未记 | 试点网页 | — | web-restore → api-restore，函数保留 |
| 11-07 – 11-08 | 养殖试点目标库迁移与正式切换（P2–P9，见 docs/PILOT_DEPLOYMENT_20261107.md） | farm-20261107 | 148–151、156 等 | 是 | 未记 | — | 见本地回执 |
| 11-05 | 永兴原盒子 MQTT 一年期现场恢复（运维） | 不变 | — | 否 | 不变 | — | 见本地记录 |
| 10-12 | 三种水质传感器（后台 + 大屏 + 函数迁移） | 未记 | 026（旧编号序列） | 未记 | 未记 | — | 见本地记录 |
| 10-11 | 农事日历大屏（只改网页，81a9ca3） | 不变 | — | 否 | 未记 | — | 恢复 index-before.html |
| 10-10 | 大屏目录 504 修复（a514793）+ 大屏前端（fad7e76）；传感器接入界面 r1–r3 | `a514793` | — | 否 | 未记 | — | 见本地记录 |
| 10-08 | 基地在线状态误判修复（只改网页，6e267ba） | 不变 | — | 否 | 未记 | — | 恢复 index-before.html |
| 10-04 | 大屏演示与地图（c2cf87f）、永兴公司网站按钮（29fdfa7） | 不变 | — | 否 | 未记 | — | 恢复 index-before.html |
| 09-23 | 阳江独立大屏试点（265842b） | 未记 | 3 份增量迁移 | 未记 | 未记 | — | 见本地记录 |
| 09-14 | 大屏访问验证页（nginx extension） | — | — | 是 | 不变 | — | 删 extension 配置后 reload |
| 08-29 – 08-31 | 指挥大屏首发与 V2 正式版 | — | — | 未记 | 未记 | — | 见本地记录 |

数据 / 运维操作（不改代码）：11-28 华海锦鲤演示视频 3 段（直写库，单事务）；11-27 华海锦鲤演示数据与每 15 分钟补数定时器 `huahai-koi-demo-feed.timer`（停用：`systemctl disable --now huahai-koi-demo-feed.timer`）；
11-25 小程序首页指标设置（后台界面）；11-24 隔离已烧毁的旧盒子（后台“隔离网关”，后又“报废”）；11-29 为演练取一份生产全库备份（只读）。

## 最近发布详情

### 2026-12-08（服务器 12-09 06:50–08:06 CST）AI 用量计量上线（授权：“合并，开始部署”“一口气做完”）
- 代码：平台 main @`5a0584b`（PR #20）；release `/opt/huahai-iot-releases/farm-20261208-ai-billing/platform`；迁移 110 → 112 → 111；小程序不变。
- 只读核对：billing 区不存在、8096 空闲、拍照识别历史用量 12 行、历史契约 t。
- 备份：物联网服务器 `/data/backups/huahai-billing-20261208/database.dump`（pg_dump -Fc，约 919 MB，dump.err 空，pg_restore --list 6540 行）；迁移日志 `migrate-*.log` 在同一目录。
- 迁移：先在生产库一个事务里试跑三个文件后整体撤销（三个都成功，事后核对无残留），再正式执行，均无 ERROR；111 新导入 12 行、跳过 0 行；核对服务角色不可登录、只有接口函数的执行权、8 个功能、历史契约前后 t。切换后 111 再执行一次：新导入 0、已存在 12、跳过 0。
- 新装：数据库登录账号 `huahai_billing_login`、系统用户 `huahai-billing`、`/etc/huahai-billing`（目录 700、文件 600）、单元 `huahai-billing`（复制 API 单元最后一份发布 drop-in）；登记三个调用方（农事进程、8081、说明书识别）。
- nginx：中继 `01-huahai-admin-route-map.conf`、边缘 globals 文件的 `$huahai_admin_route_allowed` 在作物路由后各 +6，备份 `.bak-ai-billing-20261209`；两层 `nginx -t` 后 reload。公网未登录访问新接口 401。
- 切换：`deploy.py backend --name ai-billing`，drop-in 后缀 `-ai-billing-20261208.conf`；10 单元 active、restarts 0、healthz 200、契约一致；三个原有可选单元 active。之后装收费服务并启动（健康检查通过，内存约 40 MB）。
- 开启计量：`farm-common.env` 加 3 个变量（备份 `.bak-ai-billing-20261209`），锦鲤评分单元加 `billing-spool.conf`（可写目录）；12 个农事单元逐个重启，均 active、无报错。`admin.env` 加 2 个变量，8081 重启后 healthz 200。
- **没做的**：说明书识别进程跑的是不归发布脚本管的旧代码目录，里面没有收费代码，没有给它加变量，暂不计量（`docs/DEPLOYMENT.md` 20.9 第 3 步已注明）。截至记录时还没有一笔真实调用经过计量，待一次真实拍照识别核对。
- 网页：`deploy.py web --name ai-billing-web`，入口 `index-B8iEPUoe.js` → `index-C7vZn0Sm.js`，新增 45 个文件，公网入口 200。
- 负载：逐个重启期间最高约 5.5，3 分钟内回到 2.3。
- 回滚：见“当前线上”。

### 2026-12-08（服务器 12-09 00:04–00:30 CST）锦鲤月度养殖报告（授权：“不需要每一步都让我确定，你直接全部上传部署就行”）
- 代码：平台 main @`92aaf8d`（PR #18）；release `/opt/huahai-iot-releases/farm-20261208-koi-monthly/platform`；小程序 main @`4940705`（小程序仓库 PR #12）。迁移 102，网页不动。
- 只读核对：`farm.koi_monthly_reports` 不在、101 在、历史契约 t；上传用途检查 8 个值（102 重建后为这 8 个加 `KOI_MONTHLY_REPORT`）；`koi-routine` 与 API 同一服务用户，`farm-common.env` 已配私有目录且该用户可写。
- 备份：物联网服务器 `/data/backups/huahai-koi-monthly-20261208/database.dump`（pg_dump -Fc，约 915 MB，dump.err 空，pg_restore --list 6518 行）；迁移文件和执行日志在同一目录 `sql/`、`migrate-102.log`（sha256 与仓库一致）。
- 迁移：102 执行无 ERROR；核对 RLS `t|t`、上传用途检查含 `KOI_MONTHLY_REPORT` 和原有值、运行角色可读不可删、历史契约前后 t。
- nginx：中继 `02-huahai-farm-route-map.conf`、边缘 globals 文件的 `$huahai_farm_route_allowed` 各 +1（月报列表 GET），插在 map 头后，备份 `.bak-koi-monthly-20261208`；两层 `nginx -t` 后 reload。公网：新路径先到后端（旧代码 ROUTE_NOT_FOUND），发布后未登录 401；未登记路径仍 nginx 404。
- 切换：`deploy.py backend --name koi-monthly --migrations-applied --nginx-done --deploy-reviewed --l2-approved`，drop-in 后缀 `-koi-monthly-20261208.conf`；10 单元 active、restarts 0、healthz 200、契约一致；三个可选单元 active。
- 首轮生成：线上当前应出月份是 11 月；切换后第一轮 `koi-routine` 给唯一的锦鲤公司出了 11 月报告（READY，12 页，月底在养 7 条，文件登记 VERIFIED、sha256 与报告行一致），日志无报错。
- 小程序：开发版 `0.6.16-rc.20261208`（`4940705`，从干净目录上传，带线上 config.js 和 miniprogram_npm；主包 2,023,735 B，总 2,427,107 B），未设体验版、未提审。
- 回滚：见“当前线上”。

### 2026-12-07（服务器 12-08 05:08–05:12 CST）锦鲤公司拍照识别只保留「锦鲤」（授权：用户确认方案“可以”）
- 代码：平台 main @`4625d0f`（PR #14）；release `/opt/huahai-iot-releases/farm-20261207-kb-koi-only/platform`；小程序 main @`ceb2849`（小程序仓库 PR #10）。**无迁移、nginx 不动、开关不动**。
- 内容：锦鲤公司识别品种清单只有「锦鲤」，接口拒绝锦鲤公司发其他品种；锦鲤公司旧的其他品种记录可看可判、不能重新识别；“说错了”只能选锦鲤条目；电脑后台和小程序清单只有一项时不显示品种。水产等其他公司不变。
- 切换：`deploy.py backend --name kb-koi-only`，drop-in 后缀 `-kb-koi-only-20261207.conf`；10 单元 active、复查稳定；三个可选单元 try-restart 后均 active。网页 `index-DeXIxTsa.js` → `index-DsNPLmif.js`，新增 43 个文件，公网入口 200；备份边缘 `/var/backups/huahai-release-20261207-kb-koi-only-web/`。
- 小程序：开发版 `0.6.14-rc.20261207`（`ceb2849`，CI 通过、verify 通过），未设体验版、未提审。
- 同时（数据操作，非代码）：用户登录后，执行者在后台「配置大屏」把阳江设备联调点、阳江永兴水产两个基地大屏的公司名称由“华海AI农业物联网”改为“华海AI农业”，保存→预览→发布（分别为第 5 版、第 2 版，原因“公司名称去掉‘物联网’（用户要求）”）。回滚：在该页“发布历史”对上一版点“回滚到此配置”。
- 回滚：见“当前线上”。

## 脱敏自查（每次追加后在仓库根目录跑）

```bash
f=docs/operations/deploy-history.md
grep -nE '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' $f            # 任何 IPv4
grep -niE 'passw|secret|token|apikey|api_key|appsecret|openid|私钥|口令|密码' $f
grep -nE '(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$)' $f          # 手机号
grep -nE '[0-9]{17}[0-9Xx]' $f                           # 身份证
grep -nE 'wx[0-9a-f]{16}' $f                             # 小程序 appid
```

期望：除本节命令本身外无命中。
