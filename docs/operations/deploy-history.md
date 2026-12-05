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

## 当前线上（2026-12-06 07:55 CST）

| 部分 | 当前版本 |
|---|---|
| 后端（API + 10 个 farm 单元 + 2 个可选单元） | 提交 `6668bf7`，release `farm-20261205-kb-recognition`（`/opt/huahai-iot-releases/farm-20261205-kb-recognition/platform`） |
| 可选单元 | `huahai-farm-koi-scoring`（锦鲤品相评分，active）、`huahai-farm-kb-recognition`（病虫害拍照识别，active，**识别开关 07:54 已打开**，主模型 qwen3.8-flash、自动后备 qwen4-35b-a3b） |
| 数据库迁移 | 最新已执行 048（12-06 早上，锦鲤会话）、090 → 092 → 091（12-06 07:34） |
| 后台 / 大屏网页 | 入口 `index-DLTkhjHH.js`（从 main `36c42a7` 构建） |
| 小程序 | 开发版 `0.6.9-rc.20261206`（提交 `d0251b6`，本地标签 `v0.6.9-rc.20261206`）；**未设体验版、未提审** |

10 个随发布切换的单元：`huahai-iot-admin`、`huahai-farm-evaluate`、`huahai-farm-notifications`、`huahai-farm-quality-reports`、
`huahai-farm-weather`、`huahai-farm-lab-documents`、`huahai-farm-pond-map`、`huahai-farm-koi-routine`、`huahai-farm-market-export`、`huahai-farm-water-analysis`；
另有两个可选单元跟着切 drop-in、只 try-restart、不作为闸门（`docs/operations/deploy-script.md`“可选单元”）。
切换方式：每个单元加一个 systemd drop-in（文件名比上一版多一个 `z`，保证最后加载），覆盖 `WorkingDirectory` 和 PYTHONPATH 环境文件；旧 release 和旧 drop-in 都保留，所以回滚 = 删掉本次 drop-in。

**当前生效的回滚方法**（回到锦鲤评分版 `84cecc4` / `farm-20261205-koi-scoring`；识别的 090–092 迁移可以留着，旧代码不碰它们）：

```bash
# 本机（仓库根目录，main）：网页回到 index-D6IWCeIV.js，后端回到 84cecc4（识别单元会被 stop）
python3 scripts/release/deploy.py rollback web --name kbr-web --date 20261205 --yes
python3 scripts/release/deploy.py rollback backend --name kb-recognition --date 20261205 --yes
# 物联网服务器：要识别单元开机也不起来再
systemctl disable huahai-farm-kb-recognition
```

只想下线识别功能：两个 env 文件开关改回 `false`（或用 `.bak-kbr-on-20261206075400` 备份覆盖回去），重启 `huahai-iot-admin huahai-farm-kb-recognition`（`docs/DEPLOYMENT.md` 18.6）。
小程序回滚：重新上传 `0.6.8-rc.20261203`（提交 `08e7f06`）为开发版。再往前回退见下面各节。

## 历史索引（按时间倒序）

“迁移”一列：`—` 表示无迁移；“nginx”一列指路由白名单 / 站点配置是否改动；“网页入口”写发布后的入口文件，`不变` 表示未动网页；“小程序”只写当次上传的开发版。
2026-11-18 之前的发布由逐步脚本执行，原始记录里只有回执，部分字段未记（写 `未记`）。

| 日期 | 内容 | 后端提交 / release | 迁移 | nginx | 网页入口 | 小程序 | 回滚要点 |
|---|---|---|---|---|---|---|---|
| 12-06 07:29 | 病虫害拍照 AI 识别上线（开关关）+ 发布脚本 rsync 热修复（#4） | `6668bf7` / farm-20261205-kb-recognition | 090 → 092 → 091 | 是，两层各 +6 | index-DLTkhjHH.js | 0.6.9-rc.20261206 | 见“当前线上” |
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

### 2026-12-06 07:29–07:46 病虫害拍照 AI 识别上线，开关关（授权：“合并并测试”→ 选“上服务器，开关先关着”）
- 代码：平台 main @`6668bf7`（PR #3）；release `/opt/huahai-iot-releases/farm-20261205-kb-recognition/platform`；网页从 main @`36c42a7`（含热修复 PR #4）构建。
- 备份：物联网服务器 `/data/backups/huahai-kb-recognition-20261206/huahai_iot-before-090.dump`（858 MB，含 .toc、.sha256）；发布备份 `/var/backups/huahai-release-20261205-kb-recognition/`；边缘 `/var/backups/huahai-release-20261205-kbr-web/`（web-index.before.html）。
- 迁移：先在 schema-only 恢复的临时库演练（正向两遍、回退、再正向）后删库；生产 07:34 按 090 → 092 → 091 执行，10 个函数可执行、2 个权限项、四表 FORCE RLS、`_history_contract_ok()` 前后均 t。
- 配置：`farm-api.env` 加四行（开关 false、主模型 qwen3.8-flash、后备留空）；新建 `farm-kb-recognition.env`（0600，间隔 1 秒，开关 false，单价按设计预置价）；单元 `huahai-farm-kb-recognition` 按示例安装（python 换成线上平台环境），第一份 drop-in 复制 admin 最后一份。
- nginx：边缘、中继两层各在第一个 map `$huahai_farm_route_allowed` 开头加 6 行（备份 `.bak-kb-recognition-20261206…`），两层 `nginx -t` 后 reload；公网未登录 GET 401、POST 无 body 422，未登记路径仍 nginx 404。
- 切换：drop-in 后缀 `-kb-recognition-20261205.conf`，清单 `dropins-kb-recognition.txt`；10 单元 active、restarts 0、healthz 200、journal 无报错、契约一致；随后 `systemctl enable --now huahai-farm-kb-recognition`（空转，约 54 MB）。07:41 复查 12 个单元 active、Traceback 0、5xx 0。
- 网页：第一次 `deploy.py web` 在 rsync 停下（macOS rsync 2.6.9 不认 `--chmod=D755,F644`，旧入口未变）→ 热修复 PR #4 改符号写法 → 用 `--name kbr-web` 重发：`index-D6IWCeIV.js` → `index-DLTkhjHH.js`，新增 43 个文件。
- 小程序：开发版 `0.6.9-rc.20261206`（`d0251b6`，含识别分包和锦鲤评分页；主包 1.88 MB），未设体验版、未提审。
- 07:47–07:55 打开开关（授权：“试过就打开”）：服务器以服务身份实调 qwen3.8-flash 与 qwen4-35b-a3b 共 20 次（单次 1.1–3.5 秒、输入约 1.5k token、无思考内容、usage 正常）；百炼北京价格页五个模型单价与配置一致；两个 env 文件开关改 true、后备填 qwen4-35b-a3b（备份 `.bak-kbr-on-20261206075400`），重启 API 与识别单元，healthz 7 秒恢复，无报错、5xx 0。
- 回滚：见“当前线上”。

### 2026-12-06 07:05–07:25 锦鲤品相评分（另一会话执行；授权：“直接上线”）
- 代码 `84cecc4`，release `farm-20261205-koi-scoring`；迁移 048（备份 `/data/backups/huahai-koi-scoring-20261206/`）；nginx 两层各 +2；评分环境 `/data/huahai-koi-scoring/`，模型包 koi-rank-20261205。
- 服务器实测内存峰值约 2.6–2.7 GB，用户同意 `MemoryHigh` 放宽到 2900M（`MemoryMax=3G` 不变）后启动评分单元；小程序随 0.6.9-rc.20261206 一起上传。
- 回滚：`python3 scripts/release/deploy.py rollback backend --name koi-scoring --date 20261205 --yes`；048 有评分数据后只能靠备份恢复（`docs/DEPLOYMENT.md` 17.12）。

### 2026-12-03 12:14–12:30 病虫害知识库补齐图片（授权：“把所有的图片都要补齐，然后发布”）

- 代码：平台 `claude/species-images-20261203` @`120186b`（基于线上 59e7f86）：+17 张公开授权照片、+7 张自绘图（按用户要求不加署名标记），作物 29 条全部有图；无作者时大屏不显示署名行。sql / uv.lock / pyproject / deploy 与线上相同，**无迁移、nginx 不动**。
- 安装包 `/data/import/farm-20261107/release-20261203-images/release-slim.tgz`（sha256 前缀 `57553e03`，与本机一致）；release `/opt/huahai-iot-releases/farm-20261203-images/platform`；预检 PREFLIGHT_OK，110 个媒体文件、无缺图条目。
- 备份：物联网服务器 `/var/backups/huahai-release-20261203-images/`（dropins-before、systemd-before.tgz、units-before、contract-before）；边缘服务器同名目录 `web-index.before.html`（入口 index-Dlv4E8y_.js）。
- 12:25:32 切换：11 个 drop-in，后缀 `-images-20261203.conf`，清单 `dropins-images.txt`；10 单元 active、重启计数 0；healthz 200；journal 无 Traceback / CONTRACT / KNOWLEDGE_UNAVAILABLE；evaluate 单进程；history-indexer active。
- 12:28:55 网页：增量 79 个新文件，入口 index-Dlv4E8y_.js → **index-D6IWCeIV.js**（CSS 不变）。
- 小程序开发版 0.6.7-rc.20261203（7e2f795）已上传；下午又上传 0.6.8-rc.20261203（08e7f06，只改知识页提示条与分类栏）。均未设体验版、未提审。
- 冒烟：契约不变、5xx 0、failed 0；公网 species / 图片路由 401（到后端），乱写路径仍 nginx 404。
- 回滚：见上方“当前生效的回滚方法”。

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
