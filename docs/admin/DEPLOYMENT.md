# 管理后台 Phase 6 部署与运维基线（已启用）

最后更新：2026-09-05

## 2026-10-28 私有媒体协议候选（未部署）

私有媒体下载现要求当前Cookie／Bearer及`X-Farm-Media-Grant`，URI仅含公司与文件编号，旧签名路径410。后台、小程序及两层代理须配套更新；保留诊断日志，CSP仅为图片增加`blob:`，文件重定向被拒绝。本地已关闭10月27日记录的URI凭证泄漏，详见[媒体安全验收](../MEDIA_ACCESS_HEADER_SECURITY_20261028.md)。实际目标环境、迁移和真机／现场门禁仍需单独完成，不可直接启用旧候选来混跑两种协议。

## 2026-10-27 农事运行装配候选（未部署）

当前本地代码已补正式工厂的微信登录、腾讯天气／24小时预报、阿里塘图及通知分开装配，并新增四类显式单任务入口。任务不读取后台TOTP／登录配置，继续使用独立农事角色与原RLS；构造和检查不外呼。旧版下述“尚须显式装配”的说明对应此前实现，当前配置、模板和分层证据以[农事与预警运行候选](../FARM_RUNTIME_READINESS_20261027.md)为准。

本段不表示服务器已安装或当前服务已变更。本地已复现Nginx原生错误日志保存私有Referer，正式启用仍阻断；访问日志脱敏不代替错误日志保护。目标机语法／systemd、实际生产增量、真实供应商与手机／现场仍有独立门禁；不得把本轮新库首装及备份时点恢复当成生产升级回退。

## 农事与塘口预警装配（本地候选，未部署）

2026-10-21 补充生产工厂的可选装配入口；以下不改变本文历史发布记录，也不表示服务器已经开启农事。默认 `HUAI_FARM_ENABLED=false`，保持既有启动行为。显式开启时，工厂同时注入 `FarmService` 和 `FunctionPermissionService`，安装农事后台路由及 `GET /api/iot/admin/v1/screen-overview/pond-alerts`。

| 配置 | 契约 |
|---|---|
| `HUAI_FARM_ENABLED` | 仅接受 `true`／`false`，默认 `false`。 |
| `HUAI_FARM_POSTGRES_DSN_FILE` | 服务用户拥有、单硬链接、非符号链接、0600或更严的绝对文件；DSN必须显式指定 host、port、dbname及独立角色 `huahai_farm_runtime`，不得内嵌密码。 |
| `HUAI_FARM_POSTGRES_PASSWORD_FILE` | 同样受保护的单值密码文件；不写入源码、环境值或命令行。 |
| `HUAI_FARM_PRIVATE_STORAGE_ROOT` | 预先建立、当前服务用户拥有、非符号链接的绝对0700目录。 |
| `HUAI_FARM_ALLOW_REMOTE` | 远端数据库须显式 `true`，且农事DSN使用 `sslmode=verify-full`；本机回环验收不需要。 |

后台连接和农事连接必须指向同一显式数据库目标，但分别使用后台登录角色和农事运行角色。开启时拒绝双方 `hostaddr/service/servicefile/options` 路由覆盖、多主机／端口及嵌套数据库URI；农事连接额外拒绝 `passfile`，并拒绝继承 `PGSERVICE/PGHOSTADDR/PGOPTIONS`。启动只读检查农事角色的最小权限、强制RLS或调用者视图、必要读函数与后台权限RPC，缺契约即拒绝启动；不会自动建表、迁移、授权或修改角色。

大屏仍按当前IAM公司／基地范围、屏端访问条件、农事成员／塘口范围及预警功能权求交。仅看大屏的成员不能借农事后台入口读写生产／库存。未关联的后台账号读屏不会自动创建农事身份。鱼种标准缺失／冲突数量与其余未知覆盖数量保持可空，未知不能显示成零。

本入口不会启动预警评估、通知发送、塘图识别工作进程或设备指令客户端。微信登录、天气、塘图识别等外部服务仍须各自显式装配；未配置时继续明确不可用。本地验收通过 `load_alert_provider_from_environment=False` 隔离通知配置，禁止由测试启动过程触发真实服务。将来部署还需单独检查服务配置、工作进程、代理路由白名单和客户端请求域名；本轮不执行这些变更。

## 2026-10-10 传感器自助接入界面静态更新

独立 `/sensor-onboarding` 已上线，复用登录、授权基地、原文/草稿审核和配置接口；不预载总后台全量遥测。发布源码ff9775e，r2入口ebf7ed24...，381项前端测试、7文件公网哈希和正式登录态安装表单验收通过。保留知识库/市场入口与原5探头10指标配置，不发布后端、固件或迁移。r1/r2备份、严格回退和旧总后台全量读数超时限制见 [专项记录](../SENSOR_ONBOARDING_UX_20261010.md)。本文以下2026-09-05记录为历史基线，不代表本次入口或当前实机状态。

## 最新发布：三基地八类联调及读取收口

阳江、惠州、茂名八类联调扩展已上线。019保存三站24快照，正式协议48项不变；后台与大屏24/24一致，原124项读数回归仍一致。管理bundle为index-BqLF3NPG.js，大屏20260905-eight1。后续解决历史全量预载、生成器无效重复写、元数据N+1及async路由同步阻塞；06:24:02读取热补后有限双标签观察通过，新错误日志0。完整任务ID、文件hash、备份及保留的历史504证据见EIGHT_CAPABILITY_DEPLOYMENT_20260905.md。不代表真实设备或压力测试验收。

## 最新发布：全部基地联调扩充

017/018于2026-09-05成功应用，云助手`t-gz06w45f8pvr5kw`退出0；10基地、125传感器档案、124项读数。武汉19项原样，其他9基地共105项（七站各12、长沙畜类10、喀什禽类11）。管理后台与大屏API124/124逐值、逐时间、逐来源一致，全部TEST_GENERATOR。
正式`/screen/`版本为`20260905-expanded2`，支持指标分页/轮换和惠州地图点。实际浏览器惠州12项四页全可达，后台惠州12行、喀什11行正确。备份与完整证据见`SENSOR_EXPANSION_20260905.md`。下方较早31条/5数据基地记录不代表当前数量。

本文说明已启用的部署资产和剩余验收门禁。2026-09-04物联网ECS上的`huahai-iot-admin.service`已enable/start，API仅监听`127.0.0.1:8081`；物联网私网中继仅监听`172.17.228.115:18081`，安全组只允许官网ECS `172.17.228.114/32`访问该端口。`iot-admin.huahainongke.com`已配置DNS、独立TLS证书、API模式静态前端及双层Nginx路由白名单。真实设备和真实现场数据验收仍是独立门禁。

## 当前边界

- 管理前端只能使用 `admin-web/dist/api`。构建时必须显式设置 `VITE_ADMIN_MODE=api`，并检查 `index.html` 的 `<meta name="huahai-admin-mode" content="api">`。`dist/demo`、demo 元数据或把 demo 目录复制为正式静态根目录都必须拒绝。
- 管理 API 是独立 FastAPI 应用，候选 systemd 单元固定回环 `127.0.0.1:8081`；已有 IoT 数据 API 的 `127.0.0.1:8080` 不得被替换或复用。
- 入口域名只允许 `iot-admin.huahainongke.com`。它与静态前端同源，前端请求的 `/api/iot/admin/v1/*` 由 Nginx 转发，不配置跨域开放。
- 入口 ECS 到 IoT ECS 的私网中继固定为 `172.17.228.115:18081`，只接受已批准入口 `172.17.228.114`；中继再转发到 `127.0.0.1:8081`。数据库 `5432/6030/6041`、测试 TCP 和现有 `/screen/` 均不进入此 vhost。
- 管理服务使用独立受限用户 `huahai-iot-admin`，不复用 `huahai-iot`、公开大屏、数据库 owner 或测试 token。ECS已生成独立数据库密码和TOTP信封密钥，三个配置文件均由该用户拥有并为0400；明文未进入unit、Nginx、Git、命令参数、日志或截图。
- `create_admin_app` 默认仍是 `MEMORY_DEMO`，但systemd只调用fail-closed production factory。该factory要求004–015精确contract及最小权限边界；015仅增加可选本人改密RPC，不设置首次登录强制改密。TDengine只读账号、真实worker/磁盘/备份探针和对外启用仍未完成。

## 资产清单

| 文件 | 用途 | 本次状态 |
|---|---|---|
| `deploy/huahai-iot-admin.service.example` | 回环 8081 的独立 systemd 单元及沙箱 | 候选模板 |
| `deploy/nginx-admin-http-context.conf.example` | Nginx `http{}` 请求/连接限速区声明（每台主机一次） | 候选模板 |
| `deploy/nginx-admin-route-map.conf.example` | 从当前OpenAPI生成的精确method/path白名单，安装于Nginx `http{}` | 候选模板 |
| `deploy/nginx-admin-edge-vhost.conf.example` | 入口 ECS HTTPS 静态站点与私网中继 vhost | 候选模板 |
| `deploy/nginx-admin-relay-vhost.conf.example` | 物联网 ECS 私网 relay vhost | 候选模板 |
| `deploy/nginx-admin-vhost.conf.example` | 已废弃索引（无 `server`/`listen`，不可安装） | 仅兼容索引 |
| `scripts/install_huahai_admin_service.sh` | 校验并原子写入 unit 的安装脚本 | 默认 dry-run，不会启停服务 |
| `admin-web/dist/api` | 固定 API 模式静态工件 | 仅供构建后验收 |

## 构建和本地静态检查

在项目目录执行以下只读验收。构建输出只能是 `admin-web/dist/api`；不要把整个 `dist` 或 `dist/demo` 作为网站根目录。

```bash
cd /opt/huahai-iot-platform/admin-web
VITE_ADMIN_MODE=api npm run build:api
grep -F '<meta name="huahai-admin-mode" content="api"' dist/api/index.html
! grep -F '<meta name="huahai-admin-mode" content="demo"' dist/api/index.html
```

随后在仓库根目录运行：

```bash
cd /opt/huahai-iot-platform
bash -n scripts/install_huahai_admin_service.sh
.venv/bin/pytest -q tests/admin/test_phase6_deploy_assets.py
```

安装脚本不带确认值时只打印 dry-run 计划，不创建用户、目录、备份、unit 或 lock；静态构建也必须先通过 API 元数据检查。

## 人工准备（不由脚本代办）

以下步骤需要运维人员和用户分别确认，本文不执行：

1. 确认入口 ECS 与 IoT ECS 位于批准的同一 VPC，安全组仅允许入口私网地址到 `18081`；确认公网没有数据库端口和 `8081/18081` 的泛开放规则。
2. 由受控运维流程创建 `huahai-iot-admin`（`/nonexistent` home、`/usr/sbin/nologin` shell），创建不含明文秘密的 `/etc/huahai-iot-admin/admin.env`。该文件只保存下列绝对文件路径；三个目标文件必须位于同目录、不是符号链接，并为 `huahai-iot-admin:huahai-iot-admin`、`0400`：

   ```text
   HUAI_ADMIN_POSTGRES_DSN_FILE=/etc/huahai-iot-admin/postgres.dsn
   HUAI_ADMIN_POSTGRES_PASSWORD_FILE=/etc/huahai-iot-admin/postgres.password
   HUAI_ADMIN_TOTP_KEYS_FILE=/etc/huahai-iot-admin/totp-keys.json
   ```

   DSN必须使用 `huahai_admin_login` 且不含密码；密码与TOTP解封密钥只进入各自文件。
3. 在入口 ECS 放置已验收的 `admin-web/dist/api` 到固定根目录 `/var/www/huahai-iot-admin/dist/api`，核对目录中没有 demo 工件；在 IoT ECS 放置代码到精确路径 `/opt/huahai-iot-platform`。
4. 在两台 Nginx 的 `http{}` 上下文各安装一次 `nginx-admin-http-context.conf.example` 和 `nginx-admin-route-map.conf.example`；入口 ECS 只安装 `nginx-admin-edge-vhost.conf.example`，物联网 ECS 只安装 `nginx-admin-relay-vhost.conf.example`。这些文件已经按主机角色分离，不需要人工剪裁。先核对证书路径、IP、源地址、路由和 `nginx -t`；不要替换现有官网或 `/screen/` vhost。

## 安装脚本的确认门

默认行为：

```bash
sudo /opt/huahai-iot-platform/scripts/install_huahai_admin_service.sh
```

只有在以下条件已由用户明确授权、并且所有前置检查通过后，才允许写 unit：

```bash
sudo env CONFIRM_HUAHAI_ADMIN_INSTALL=INSTALL_HUAHAI_ADMIN_SERVICE \
  /opt/huahai-iot-platform/scripts/install_huahai_admin_service.sh
```

即使确认值正确，脚本也只做以下可回滚写入：在 `/var/backups/huahai-iot-admin/` 保存既有 unit（如果有），用同目录临时文件校验后原子 `mv` 到 `/etc/systemd/system/huahai-iot-admin.service`，并使用 `flock` 防止并发安装。失败时恢复备份或移除这次新写入的精确目标。脚本不会执行 `systemctl daemon-reload`、`enable`、`start`、`restart`，不会改 Nginx、DNS、证书、数据库或 `/screen/`。

写入后的下一步仍需单独审批并人工运行 `systemd-analyze verify`；随后才可另行决定是否 daemon-reload、启用和启动。启动前必须先解决下面的生产阻塞项。

## Nginx 安全门

模板只接受精确 `server_name iot-admin.huahainongke.com`，包含同源 CSP、`frame-ancestors 'none'`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、HSTS、COOP/CORP 和 Permissions-Policy。每个 Nginx 实例的 `http{}` 上下文还必须只声明一次 `limit_req_zone`、`limit_conn_zone` 和路由 map；两个管理 API location 都设置 `client_max_body_size 256k`、请求限速、连接限数，并返回 429，而不是把限流配置重复写进每个 server block。

API 路由按明确的认证、读取、创建、PATCH 和 maker-checker transition 白名单转发；未知 `/api/iot/admin/` 返回 404，未列出的方法被拒绝，模板没有 DELETE。私网 relay 再做一次相同的路由/方法限制、来源 IP 限制和 8081 回环转发。不能将此模板与现有公开 `/screen/` 配置混合替换，也不能把 `proxy_pass` 改成数据库或 wildcard 地址。

入口ECS安装静态文件后还必须在实际网站根执行以下验收，不能只检查源码树：

```bash
test "$(readlink -f /var/www/huahai-iot-admin/dist/api)" = /var/www/huahai-iot-admin/dist/api
test -z "$(find /var/www/huahai-iot-admin/dist/api -type l -print -quit)"
grep -F '<meta name="huahai-admin-mode" content="api"' /var/www/huahai-iot-admin/dist/api/index.html
! grep -RIl --exclude='*.map' 'huahai-admin-mode" content="demo' /var/www/huahai-iot-admin/dist/api
```

入口 vhost 同时启用 `disable_symlinks` 和精确 `$host` 拒绝；仍需在目标 ECS 分别执行 `nginx -t`，并验证错误 Host 返回拒绝状态以及 relay 只接受批准的入口私网地址。

## 正式启用后仍未完成的门禁

- 迁移前备份`huahai_iot_20260903T175849Z.dump`和迁移后备份`huahai_iot_20260904T000529Z.dump`已完成SHA-256与`pg_restore --list`验证；仍需对迁移后备份做独立恢复演练。
- `admin`已按负责人要求改为账号密码直接登录，并在真实TLS域名下完成登录、`/me`会话读取、22项管理读取和CSRF退出验收；TOTP挑战不再用于生产登录。可选改密可在负责人需要更换密码时执行。
- TDengine 只读账号迁移、PostgreSQL/TDengine 备份恢复、磁盘和审计保留策略；未配置的TDengine/worker/磁盘/备份健康项只能显示 `UNVERIFIED`。
- 接入消息重试、outbox重试和备份/恢复执行仍未注册管理API；010的只读页面不代表这些执行能力已上线。
- Nginx/systemd语法、最小方法/路由及公网未认证`401`/未知路由`404`已验收；日志脱敏、压测、故障恢复和安全扫描仍待执行。
- 真实 `HaaS506-ED1` 网关、传感器、协议 v2.2 与现场数据的独立验收。`TEST_GENERATOR` 只能留在隔离演示环境，不能产生生产 AI 建议、投喂计划或现场事实声明。
- DNS、TLS证书和服务启停已经用户确认并完成；Phase 6当前状态为“管理后台已启用，真实设备/真实数据验收待完成”。

## 2026-09-04 生产启用证据

- 公网入口：`https://iot-admin.huahainongke.com/`，HTTP自动301跳转HTTPS，页面标题为“华海AI农业物联网 · 管理后台”。
- DNS：`iot-admin.huahainongke.com A 8.163.16.32`。
- TLS：Let's Encrypt独立证书，当前到期时间`2026-12-03 01:08:40 UTC`，Certbot已安装自动续期任务。
- 权限边界：未认证`GET /api/iot/admin/v1/me` 返回401，未知管理路由返回404；管理数据库端口和8081/18081均没有公网监听。
- 登录链路：真实`admin`账号完成账号密码直接登录、会话`/me`、22项管理读取与CSRF退出闭环；登录后不显示六位验证码页面。
- 回滚点：官网ECS `/data/backups/huahai-iot-admin/edge-enable-20260904T020700Z`。
- 不变性：部署前后`/www/wwwroot/huahainongke.com/screen`全部文件SHA-256 manifest逐项相等，公网`/screen/`仍返回200。

## 2026-09-04 后台与大屏联通更新

- PostgreSQL迁移`016_demo_multisite_test_metadata`增加阳江、茂名、贵阳、桂林4个TEST_ONLY基地、4个测试网关和12个测试传感器。所有数据均标记`TEST_GENERATOR`，不得解释为现场设备。
- 多基地生成器仍通过v2.1 JSONL、PostgreSQL inbox、worker和TDengine完整链路写入，不直接写时序库。失败任务`t-gz06w0r5m11ctmo`已自动回滚；最终幂等重执行任务`t-gz06w0s6w0viccg`成功，备份目录为`/data/backups/huahai-iot-admin/multisite-live-v3-20260904T052635Z`。
- 管理后台修复会话撤销自动返回登录页、来源/角色/状态中文化、检测档案结构化表单和传感器重复操作区。检测报告文件上传仍保持禁用，直到对象存储和病毒隔离扫描完成。
- 正式`/screen/`默认读取公开只读`/api/iot/v1/*`，不调用管理API；内置预览只允许本机显式`?source=preview`。大屏回滚点：`/data/backups/huahai-iot-admin/screen-live-v2-20260904T053357Z`。
- 浏览器验收：9个基地、5个有数据基地、5个网关；武汉和四个新增基地均显示“联调数据”，四个新增基地各有3项独立指标；地图矢量缩放与一屏布局保留。

## 2026-09-04 管理前端修复及实时读取边界（早期状态）

- 公网管理前端已发布结构化检测档案、单组传感器维护面板、会话撤销/令牌重放自动退回登录页、计划状态及角色/二次验证/任务的中文映射。回滚点为`/data/backups/huahai-iot-admin/admin-ui-fixes-20260904T060120Z`。
- 大屏已从TDengine读取联调数据；管理后台的`/telemetry/latest`仍保持能力关闭，不得宣称已完成管理端实时读取。
- 本地已新增专用TDengine只读候选适配层：先通过PostgreSQL IAM执行`telemetry.read`权限与基地范围校验，再按基地/网关/传感器/指标查询TDengine；TD-only行不伪造`observation_event_id`且不允许更正。尚未部署，需先在TDengine创建`huahai_admin_readonly`并完成生产负载/分页验收。

## 2026-09-04 21:50 UTC 最终上线状态

以上只读数据库账户计划已被下述方案替代。实机版本为 `3.4.1.6.community`，该版本社区版不支持 GRANT 权限管理，因此没有创建 `huahai_admin_readonly`，也不宣称数据库账户级只读。

- `huahai-iot-read-proxy.service` 已启动并开机启用，只监听 `127.0.0.1:8082`，以既有 `huahai-iot` 用户运行，持有原接入服务的数据库凭据。
- 代理只提供固定 GET `/healthz`、`/latest`、`/series`，校验 Bearer token；不接受 SQL、目标地址、未知/重复参数，最多4并发。管理服务仅持有代理调用令牌，没有获得 TDengine root 密码。
- 管理API先由PostgreSQL IAM检查 `telemetry.read` 及基地范围，再读代理；同步网络调用放入线程池。查询保持基地、网关、传感器和指标身份；TD-only 行 `observation_event_id=null`、`correction_eligible=false`，展示原始观测，不假装已应用更正层。
- `/telemetry/latest` 公网认证后返回31条记录、31条正确传感器匹配：武汉19，阳江/茂名/贵阳/桂林各3；全部为 TEST_GENERATOR。与大屏公开API逐值比较为31/31相同。
- 阳江近6小时单指标历史返回36条、不重复；历史查询每基地最多1000条，超过时返回422 `TELEMETRY_RESULT_TOO_LARGE`，要求缩小时间/指标范围，不静默截断。跨范围与无权限错误保持403；公网未登录读取为401。
- 部署成功任务 `t-gz06w373j2t3kzk`；最终接口/监听器验证 `t-gz06w37sz1dpaf4`；回滚目录 `/data/backups/huahai-iot-admin/read-proxy-20260904T214049Z`。
- 前端资源 `index-0q6BT9Pl.js`：显示中文指标传感器名称、真实观测时间及观测来源；前端回滚目录 `/data/backups/huahai-iot-admin/admin-ui-fixes-20260904T215048Z`。
- 本地380项后端测试通过、8项隔离数据库测试跳过；最终相关回归23项通过，前端33项通过、生产构建通过。生产实机 SQL、受限用户 factory 和公网认证链路另行验证通过。
- 代理调用令牌已加密取回并按负责人要求记录在密码本。现场设备数据、报告上传和真实设备下发仍属独立验收事项。

安装脚本：`release/install_admin_read_proxy_20260904.py`。旧 `deploy_admin_tdengine_readonly_20260904.sh` 不适用于本机社区版，禁止重跑。

## 2026-09-05 管理体验与会话/读取修复上线

最新线上管理前端为`index-BqLF3NPG.js`，SHA256 `ae5955a814d375059014ce7e86bddbfc6ed0e2a4cbe01ffba9a99ed5a92c6e50`。包含自动编号建档、中文关联选择、单抽屉维护、左右独立滚动、历史查询、用户角色申请、审批/告警/协议治理及会话并发协调。接入消息/审计/任务预载限首200条窗口，并发GET限4；明确窗口不是全部历史。

配套phase3自动编号与020证据RLS修复任务`t-gz06w4cg5i2i5fk`。后续元数据N+1与阻塞读取热补任务`t-gz06w4hrk8a99ts`于06:24:02 UTC完成；备份`/data/backups/huahai-iot-admin/metadata-read-20260905T062358Z`。保持认证依赖async及原安全规则，只对10个无await读取路由使用worker线程，缓存限单次请求关联对象。

主审公网指纹核验及Chrome双标签观察：两轮5分钟续期后仍登录，审计出现rotate SUCCESS；读取热补后06:26和06:29两个标签无错误、数据到06:25。早期实际504保留记录；本结论为有限正常使用观察，不是压力测试。前端123测试通过；后端全新PG16全部418测试通过。完整过程、证据与未完成外部门禁见`UX_IMPLEMENTATION_20260905.md`。
