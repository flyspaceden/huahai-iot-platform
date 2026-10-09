# 大屏顶部爱买买入口

## 范围与行为

2026-10-08 用户确认在当前大屏顶部原有一排加入“爱买买 ↗”，无需另开一排；入口对所有用户权限可见。

- 共用 `CommandScreen.tsx` 无条件渲染外链，因此平台、公司、基地及草稿预览均可见。没有按角色、基地 ID、公司或展示模块配置过滤新入口。
- 保留现有公司网站的基地限定规则；公司网站和爱买买并列，右侧继续是北京时间与显示控制。新增按钮在大屏品牌栏内部，进入全屏仍可见。
- 目标 `https://ai-maimai.com/explore?from=iot-screen`，新标签打开，使用 `noopener noreferrer`。只有固定来源标记，没有用户、设备、基地 ID、令牌或推荐码。
- 普通桌面宽度（>1250px）保持品牌栏一排，通过现有空白/间距容纳按钮。窄屏沿用原响应式换行机制，不隐藏新入口，不改变大屏认证与授权数据。
- 官网介绍页在爱买买仓库独立实现；小程序正式首页码路径是 `pages/home/index`，App 码到现有公开下载页。两个系统不共享认证、数据库、依赖或凭据。

## 开发基线与发布顺序

此独立仓库没有 origin remote；本次以新版前端已提交基线 `6e267bab` 新建 `codex/aimai-screen-entry-20261008` worktree。早期本地 main 不含当前大屏，不能用旧版本覆盖当前展示。原工作区未修改。

发布时先验证爱买买官网 `/explore` 及正式二维码已上线可用，再发布本大屏静态入口。2026-10-09 已按此顺序完成生产静态发布，证据见下文。回退只需恢复本次前端改动前的静态版本，不涉及服务器配置、设备、数据库迁移或历史数据。

## 验证清单

- [x] 现有基地/平台相关 32 项测试在首轮通过。
- [x] 本地测试夹具增加公司网站并列场景；1366px 标题栏四区域纵向中心一致且无横向溢出。
- [x] VIEWER、STATION_OPERATOR、ORG_ADMIN、PLATFORM_SUPER_ADMIN、AUDITOR、INSPECTOR、AI_ANALYST、REVIEWER、CONTROL_OPERATOR 共 9 类角色可见性回归通过；相关测试共 41 项通过。
- [x] TypeScript/API 生产构建通过，保留原有 >500 kB 主包提示。1366/1920px 品牌栏各区域处于同一排，亮色/暗色及全屏入口可见；浏览器 `:fullscreen` 元素计数为 1 时外链仍可见。官网 390/320px 无横向溢出。
- [x] 独立只读代码审查无 High/Medium；官网 Low 的 iPhone 失败提示已修复。
- [x] 官网接入用户提供的小程序码原图；生产构建与源图一致，本地图片/弹层/手机布局通过，增量独立只读复核无问题。
- [x] 2026-10-09 官网先上线、IoT 静态入口后切换，两个系统公开资源与正式页面验收完成。
- [ ] 微信真机扫码进入正式首页及各应用商店安装验收。

完整官网设计与状态见爱买买仓库 `docs/features/aimai-iot-entry.md`。

## 2026-10-09 正式版本与后续集成基线

- 前端发布源码 `85739da07a6fdb2ce24e3ade69996e42b67237dd`，建立在 `6e267bab` 上，保留 V2 基地在线状态修复及原公司网站入口。此独立仓库没有远端，没有把 IoT 源码混入爱买买 GitHub 仓库。
- 入口 SHA256：`3b35d7acdc6ba1d8c150d300b6bfcd9cdd883ee73c645eb57e69df92ffe198e0`；主 JS `index-DS9TFKcK.js`，CSS `index-B4tMVIvu.css`。
- 发布包 SHA256：`26467ce21c207f5d7ac96b406076b84b398411d4ddb5f3040c1f632696565bd5`；7文件清单SHA `d98671e5c97ed3ac80898b32aa682fc50fae682b91ba5008d6cae09c5645580f`。安装器独立只读审查通过；服务器 `DRY_RUN_READY`、`APPLIED`，公网7文件全部精确匹配。
- 原入口 SHA `c5a3351456e8290cc7ad1b5e1dd0e2c2b6df7d1a6bbc7588c20889b778feca7a`；备份 `/data/backups/huahai-aimai-entry-85739da-20261009/edge/`。回退命令为 `python3 /data/backups/huahai-aimai-entry-85739da-20261009/edge/install_edge.py --rollback`，要求当前仍是本次入口，避免覆盖后续版本。
- 静态根目录 `/var/www/huahai-iot-admin/dist/api`。原资源未删；Nginx vhost SHA 保持 `f22c2b00bde3d6d48d292841d5a4d77be647f5f4afa423aeea4b02231cdbdff9`；匿名目录 API 401。后端、数据库、服务、设备和凭据均未改动。
- 官网依赖版本为 main `df6be125e3756a785ccaed8b357be610153be856`，PR #42 / run `37883270780` 已成功；发布大屏前已验证正式介绍页及用户原图可用。
- 正式已登录页面验证：永兴基地原公司链接保留，爱买买按钮与标题/上下文/时钟同排且无横向溢出；全屏中保持可见。点击实际打开新标签的 `https://ai-maimai.com/explore?from=iot-screen`；平台、公司总屏亦有入口，公司屏标题与四区仍同排。其他角色由自动化覆盖，未改生产账号权限。
- 后续涉及后台的静态发布应从本源码基线保留式集成，不从早期分支全量覆盖。完整包与回执位于当前 worktree 的本地忽略目录 `outputs/20261009-aimai-entry/`；具体运维操作同时记入本地忽略运维文档。
