# 阳江独立大屏试点：凭据、备份与生产数据恢复演练

日期：2026-09-23 UTC。范围为 `yangjiang_field_01` 试点的发布准备、生产增量迁移及内网暗启用；**尚未切换网站前端或大屏公网路由，旧匿名目录仍可读取**。网站 Nginx 只增加了受限的短信私网转发入口。旧匿名 `/api/iot/v1/stations` 须与新大屏入口上线同窗口关闭。

## 阿里云短信身份

- 用户授权后创建 RAM 程序用户 `huahai-iot-sms-prod`。`GetLoginProfile` 返回 `EntityNotExist.User.LoginProfile`，没有控制台登录资料。
- 用户仅获 `HuahaiIotSmsSendOnly` 一个自定义策略。`GetPolicy` 的默认 `v1` 内容与 [SendSms-only 策略](../deploy/screens/aliyun-sms-send-only-policy.json) 相同：唯一 `Allow` 动作 `dysms:SendSms`、资源 `*`；策略引用数为 1。
- `ListAccessKeys` 显示该用户只有一把 `Active` 密钥。密钥明文没有进入源码、Git、聊天、命令参数或发布包；通过一次性本机页面写入 `.huahai-secrets/phone-config.json`（0600），本地密码本仅记录受保护文件位置。
- 相同配置经既有双跳 SSH 标准输入送至物联网 ECS `/etc/huahai-iot-admin/phone-config.json`，文件摘要与本机一致，属主 `huahai-iot-admin`、权限 0600。它最初以未启用状态暂存；运行层安装及内网暗启用完成后，管理 API 已加载该配置，但公网短信路由仍关闭，尚无应用真实发送。
- 模板 `SMS_512630113` 的一次阿里云控制台发送成功，用户确认收件。应用使用此新 AccessKey 的真实发送尚未执行；阿里云账号共用其他业务短信模板，现阶段未改变全局发送阈值或防盗刷设置，避免影响其他业务。

## 发布前原样备份

| 对象 | 位置 | 字节数 | SHA256 |
|---|---|---:|---|
| PostgreSQL `pg_dump -Fc` | IoT ECS `/data/backups/huahai-screens-pilot-20260923T024445Z/huahai_iot.dump` | 125849730 | `6a0c3de37012ba5fba5c140bcd916911515838105ad11b145b64603f50fa82b2` |
| IoT 源码、管理路由、现有服务环境文件 | IoT ECS 同目录 `iot-before.tar.gz` | 1270201 | `1d13078093491bd2f1eb4a6ea4ff4e8b669f095721fb3a08cb28354b848a58ac` |
| 网站路由、旧大屏门禁、当前管理前端 | 网站 ECS `/var/backups/huahai-screens-pilot-20260923T024445Z/website-before.tar.gz` | 1236937 | `e9df7733e372c9fe3ebcb52fee058e3cd665dbd8c0784084c857e53f2628ebda` |

备份目录为 root-only，文件 0600。数据库归档通过 `pg_restore -l`；网站和 IoT 压缩包还需在正式安装前做目标文件级解包核查与当时 SHA 重检。备份是在此日期取得的时间点副本，后续上线前若线上文件或数据变化须重新记录切换基线。

## 隔离恢复及迁移演练

第一次尝试把归档通过网站跳板传到本机，带宽过低而主动停止，未完成的本机容器与匿名卷已移除。随后在 IoT ECS 使用本地已有 PostgreSQL 16.15 镜像启动临时容器，**无网络/无端口**，限制为 0.5 CPU、1536 MB 内存；恢复结束后容器与匿名卷也已移除。

初次远端恢复因空白容器缺少备份中 RLS 策略引用的 `huahai_admin_rpc_owner` 等角色而失败。只从生产库读取 28 个非内置角色的**名称**，在临时容器创建 `NOLOGIN` 占位角色；未复制密码或授权，然后从空库重试成功。恢复库约 1085 MB。与生产库只读比对：组织 1、基地 12、网关 13、传感器 130、管理员 1、迁移台账 47，台账有序摘要一致。

在恢复库按顺序执行 `screens/000_iam_isolation.sql`、`screens/001_screens.sql`、`phone_auth/001_phone_auth.sql`，均成功。执行后原业务数量不变；迁移台账为 49（`screens/001` 不另记项）；大屏配置表、手机挑战/身份表及关键 RPC 均存在，新增业务表为空。这证明迁移在实际生产数据快照上可应用；占位角色不等于生产授权复现，也不证明应用运行、短信发送、真实设备遥测或两家公司线上隔离。

## 尚待发布验收

1. 用精确候选文件与两台服务器当前 SHA 重核，制作可执行且可回滚的安装包。
2. 在同一受控切换窗口安装网站前端与两层精确路由，并在旧公开 API 应用层关闭匿名站点/读数/WS 旁路；执行两台真实服务器的 `nginx -t` 和无 Cookie 拒绝检查。内网管理模块已启用，仍需验证公网可达性和身份隔离。
3. 经再次授权的应用链路短信、验证码过期/重用和高权限 MFA 验收；甲/乙/平台先用隔离测试身份，真实第二公司开户后再做线上双公司验收。阳江现场数据当前仍为 `FIELD_UNVERIFIED`，需单独取得设备实测证据。

## 生产增量迁移进展

恢复演练后，两台目标服务器的 11 个关键原文件 SHA 仍与审查清单一致；两层当前 Nginx `-t` 通过。相同审核归档 SHA256 `298bde512b84b2d6525099210295b843dda9276f91babb01b6a00fcf85c610c4` 已分别暂存到两台服务器的 root-only 非运行目录，未用它覆盖运行文件。

生产库在确认原台账 47 项且新增屏幕/手机号表不存在后，使用现有数据库 owner/migration 身份按已核验 SHA 顺序执行 `screens/000`、`screens/001`、`phone_auth/001`。执行日志位于 IoT ECS `/data/backups/huahai-screens-pilot-20260923T024445Z/migration-apply.log`，SHA256 `1b92ad8ab5aeabc416e59bcaa1c54475592caf74bbff6d806e3b7b6df9dd87b5`。后置核对：台账 49、新表与关键 RPC 存在，组织 1/基地 12/网关 13/传感器 130/管理员 1 未变。IoT、管理与通道服务 active，IoT readyz 200；旧大屏与匿名站点接口仍按原方式运行。生产应用、前端、路由和短信环境尚未切换。

## 运行层第一阶段与内网暗启用

基于本地提交 `4f36348` 的 [运行层清单](../deploy/screens/runtime-phase1-manifest.json)及[受控安装封装](../scripts/install_screen_runtime_phase1.py)，目标 IoT ECS 的 dry-run 返回 `DRY_RUN_READY`（14 文件，原文件 SHA、已备份数据库/迁移日志及关闭的功能开关全部核实）。安装脚本随后返回 `APPLIED`，备份在 `/data/backups/huahai-screens-runtime-phase1-20260923T0320Z`。它只替换 14 个 Python 文件，停止/重启 IoT API 和管理 API；通道及说明书 worker 未动。服务 readyz 均为 200，旧匿名站点仍 200，公网新 `/screens` 仍 404。

管理环境文件另做 root 0600 原文备份 `/data/backups/huahai-screens-pilot-20260923T024445Z/admin-env-before-dark-activation`，然后原子加入 `HUAI_SCREENS_ENABLED=true` 与私有 `HUAHAI_PHONE_CONFIG_FILE` 路径，仅重启管理 API。启动契约通过、readyz 200；内网无 Cookie 的屏幕目录与手机号状态接口均返回 401，而公网相同新路径仍由旧路由白名单返回 404。此阶段没有向真实号码发短信、创建或发布任何基地大屏配置，也没有修改网站路由、前端或旧公开 API。新 AccessKey 已在进程中加载但只供该未公开的管理 API 使用。

内网手机号挑战接口的非发送检查：缺少可信 Origin 返回 `ORIGIN_REQUIRED` 403；携带管理域 Origin 且使用不可能的 11 位号码返回 `PHONE_REGION_UNSUPPORTED` 400，说明请求到达手机号服务校验层，未触发真实短信。此检查不能证明阿里云 API 签名或送达。

网站前端四个新哈希资源已从相同审核包按 SHA 校验后添加到静态 `assets/` 目录，原有资源未删；活动入口 `index.html` 仍是旧 SHA `d30f17d31ee184bf9fd722e326cbe77120efc6f36c60b224466e69de0c4c16ba`，因此该资源暂存不会改变用户正在加载的管理页面。

## 旧静态别名补查

公网无 Cookie 请求 `/screen-api/` 实际返回 200 和“华海AI农业指挥大屏”HTML；网站 webroot 还保留 `screen.old`、`screen.before-*`、`.screen.*` 及 `.eight-previous-screen-*` 等历史目录。原审核包只处理 `/screen/`、`/screen-v2/`、`/screen-login`，因此不能用于公网切换。已修改候选生成器并重新从目标机原文构建审核包，当前 SHA256 `edc77c93d7e4b3907db633431ba1b63386bcc36aad8bfc1e203b5252238b1286`，在两台服务器非运行目录暂存。新候选使旧静态别名返回 404，五个预期旧入口跳转至新登录目录；无网络 Nginx 容器验证 7 个别名 404、5 个跳转 302、普通页面 200，`nginx -t` 通过。生产网站的**大屏路由配置**仍未切换，旧 `/screen-api/` 目前仍可访问，必须与旧站点数据 API 同窗口封闭。

## 短信出口修复与应用发送

用户授权应用再发一条验证码。首次内网请求返回 `SMS_UNAVAILABLE` 503；IoT ECS 对 `dysmsapi.aliyuncs.com:443` 与其他公网 HTTPS 均连接超时，阿里云发送记录仍只有先前控制台测试的一条，未重试。网站 ECS 可直接连阿里云；IoT ECS 可通过私网 HTTPS 到网站域名对应的私网 IP。

本地提交 `dd338aa` 把阿里云发送器增加固定网站域名 TLS 校验、私网 IP 固定连接及无重试路径；新 [Nginx 转发配置](../deploy/screens/aliyun-sms-private-relay.conf.example)只接受 IoT ECS 私网源 `172.17.228.115`，只代理到 `dysmsapi.aliyuncs.com:443`，验证上游证书，不是通用代理。AccessKey Secret 仍留在 IoT ECS。网站 Nginx `-t` 与 reload 成功；公网空 POST 和伪造 `X-Forwarded-For` 均 403，IoT 私网空 POST 得到阿里云上游错误响应 400，Python 客户端也经 TLS 得到同一上游响应。相关 12 项后端测试通过。

IoT ECS 旧 `phone_runtime.py` 与旧私有配置原文备份在 `/data/backups/huahai-sms-relay-20260923`（root-only）；按精确 SHA 换入新源码和增加 `relay_private_ip` 的 0600 配置，管理 API 重启后 readyz 200。随后沿已授权的同一应用验收目标发起一次验证码，内网 API 返回 200 并创建挑战；阿里云发送记录新增 `SMS_512630113` 的一条“发送成功”，总计 2 条，显示收件时间。用户手机侧是否收到该次应用短信仍待确认。没有把完整测试号码、验证码或 AccessKey 写入发布记录。
