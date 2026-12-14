# 传感器配置发布候选

> 状态更新（2026-09-28）：单探头改址 G03 的 `017`、EC 规则修订 `018`、服务器代码、后台页面和设备应用已在阳江联调环境部署；LD764C EC 真机已由后台改为地址 02，四帧读回验证通过。**采样配置 12 因现有应用防重放日志兼容缺陷尚未生效，EC 尚未入库**；1.0.6 修复包已登记但尚未在设备安装，需一次性 Thonny 恢复。以下早期“候选／默认关闭／未部署”文字是原发布计划，不代表当前实况。详见 [单探头改址实施记录](../../docs/SENSOR_ADDRESS_MAINTENANCE_DESIGN_20260927.md) 与 [现场恢复说明](../../docs/ED1_ADDRESS_JOURNAL_RECOVERY_20260928.md)。

后台只读试采扩展的独立实施状态、权限增量和真机验收清单见 [SENSOR_DIAGNOSTIC_READ_IMPLEMENTATION_20260926.md](../../docs/SENSOR_DIAGNOSTIC_READ_IMPLEMENTATION_20260926.md)。旧的 001—015 摘要文件保持原样；016 使用 `reviewed-migrations-diagnostic-20260926.json`，先验 hash 和 dry-run，再按迁移门禁执行。现有控制服务身份增补精确 `/diagnostic` 订阅 ACL，设备身份增补同主题发布 ACL；两侧 `HUAI_SENSOR_DIAGNOSTIC_ENABLED` 在迁移、ACL 和兼容应用就绪前保持 false。此处是候选操作记录，不表示线上已启用。

后台单探头改址的候选实施见 [SENSOR_ADDRESS_MAINTENANCE_DESIGN_20260927.md](../../docs/SENSOR_ADDRESS_MAINTENANCE_DESIGN_20260927.md)。017 使用 `reviewed-migrations-address-20260927.json` 的 17 项精确 hash；先在隔离库 dry-run/执行/重放验证，再按发布门禁进入线上。改址结果复用已经授权的 `/diagnostic` 回报主题，不增加新 MQTT 主题。`HUAI_SENSOR_ADDRESS_ENABLED` 默认保持 false，直到兼容盒子应用远程升级并完成单探头真机验收。

后台 Python 增量包使用 `build_sensor_address_overlay.py --verified-baseline <现场只读摘要JSON> --output <空目录>`；四个已部署文件的旧 SHA-256 必须来自发布前线上只读检查，四个新模块的值为 `null`。安装时选择 `install_sensor_runtime_release.py --address-profile`，先 dry-run，核对反向代理新增的 `GET/POST address-changes` 精确路由与回退备份。不得用本地 Git 摘要猜测线上旧文件，也不得在并行大屏任务仍修改同一管理 API 文件时覆盖其变更。

本目录不是已执行的部署记录。所有服务默认不安装、不启动。现有V1 MQTT采集保持运行。
本文件涉及的Python脚本统一使用项目虚拟环境解释器调用：`PYTHONPATH=/opt/huahai-iot-platform/src /opt/huahai-iot-platform/.venv/bin/python scripts/<脚本名>.py ...`，不依赖可执行位或系统Python。使用固定命令发布通道时，由独立审批的安装/运行记录核对实际import来源；不能因为虚拟环境可用就误运行旧版本包。

## 发布顺序

1. 核验服务器当前代码、数据库迁移记录、在途MQTT管理任务；取得`/run/huahai-aquaculture-release.lock`共享锁。
2. 备份PostgreSQL及现有程序/环境/双层Nginx配置；记录恢复点。不得覆盖鱼类AI任务的未合入改动。
3. 对审核后的`sensor_config/001..012`生成固定SHA256清单。使用`apply_sensor_config_migrations.py`先dry-run，核对目标数据库后才`--apply`。不改已记录的迁移hash。
4. 对指定TDengine数据库执行`sql/tdengine/002_channel_telemetry.sql`；既有表不改。新写入在TD成功后才回执STORED。
5. 为控制、通道worker、资料worker建立独立非root系统账号。使用`provision_sensor_database_login.py --service control|channel|document|release`，传入受控数据库管理DSN、密码文件、准确数据库名和该服务独立密码文件，先dry-run再显式`--apply`。它创建固定的四个LOGIN，分别只继承`huahai_config_dispatch`、`huahai_worker`、`huahai_sensor_document_worker`、`huahai_release_operator`；不改已有密码，不授超级、建库、建角色、复制或BYPASSRLS。服务账号和发布登记账号都不能直接使用迁移超级用户。
6. 部署代码、构建后的管理后台和大屏，更新边缘及内层路由白名单。先启动内部服务并验证，再把`HUAI_SENSOR_CONFIG_ENABLED=true`加入需要启用新功能的服务环境。
7. 先用`bootstrap_sensor_control_identity.py`预检并显式建立固定`huahai-config-control`身份，它仅订阅hello/ack/reported、发布desired，不能管理Broker账号。正式域名必须在IoT主机解析到已核对的私网地址，CLI用`--host iot-admin.huahainongke.com --expected-private-address <私网IP>`保留TLS主机名验证，不能将正式证书当作localhost证书。维护登录使用已有受控Broker管理身份；借用其固定client-id前暂停对应timer并等待正在执行的服务结束，完成后恢复timer，不抢占正在运行的连接。新控制服务不能复用provision/expiry的Broker管理身份。首台设备只扩展自己的精确控制主题，旧telemetry/receipts权限保留，不悄悄轮换MQTT密码。
8. 一次手工安装通用启动器/应用/控制密钥之前，备份原设备文件及队列。必须核验当前固件、空间、独立上电、坏探头/断网/断电恢复；未通过前不扩大设备范围或开启应用升级。

## 环境与密钥

本目录三个`*.env.example`是服务专用候选模板，不得复制顶层demo环境作为生产环境。
其中数据库端口、TDengine数据库和域名私网解析必须对照服务器核验；channel模板的writer占位符必须替换为已核验的非root写入账号。文档识别默认关闭。
`reviewed-migrations-5a2951c.json`固定本地已测12个SQL的摘要，部署时核对，不在服务器临时重新生成并自认可信。
`/var/lib/huahai-sensor-config`父目录需允许服务遍历（root所有0755）；control/channel/document各子目录分别由对应服务所有0700，密码0400或0600。不要让root所有0700父目录挡住服务读密码。环境文件仍由systemd读取，root所有0600。
既有`huahai_runtime`可能是继承ingest/worker/api的LOGIN；本次不得擅自撤销其旧权限或声称其成为纯只读角色。新public-read RPC权限与旧角色权限分开核验，角色拆分另行安排且不得中断旧采集。

- 控制服务：`HUAI_CONFIG_POSTGRES_DSN`使用`huahai_sensor_control_login`（不含密码）、`HUAI_CONFIG_POSTGRES_PASSWORD_FILE`、`HUAI_CONTROL_KEY_DIRECTORY`；`HUAI_MQTT_HOST`使用证书域名，`HUAI_MQTT_CA_FILE`为公开信任根，`HUAI_SENSOR_CONTROL_MQTT_PASSWORD_FILE`只指向新`huahai-config-control`身份的私有文件。unit固定此用户名/client-id，不使用旧`HUAI_MQTT_CONTROL_*`管理身份。
- 发布登记/首次commission：DSN使用`huahai_sensor_release_login`；它继承NOLOGIN的`huahai_release_operator`并可执行固定operator RPC。NOLOGIN组角色自身不能用于密码登录。
- 每盒子control key与MQTT密码分离。服务端文件`<node>.key`为64位hex、私有目录0700、文件0600或0400，归控制服务账号所有；原始密钥不进入Git、浏览器表单或普通日志。
- 通道worker沿用`HUAI_STORAGE_BACKEND=database`、PostgreSQL/TDengine路径型密码配置。独立进程只使用worker角色，不复用管理后台数据库身份。
- 资料worker：`HUAI_DOCUMENT_POSTGRES_DSN`、`HUAI_DOCUMENT_POSTGRES_PASSWORD_FILE`、`HUAI_DOCUMENT_WORKER_ID`。
- 可选视觉API：明确设置`HUAI_SENSOR_VISION_API=responses`、`HUAI_SENSOR_VISION_ENABLED=true`、`HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED=true`及endpoint、allowed-origin、model、key-file。没有配置时不启动识别worker，手工模板仍可使用。代码不内置默认模型、价格或真实密钥。

## HTTP路由边界

- 管理新增路由必须加到**两层**admin route map；未知路径/方法继续拒绝。
- `/api/iot/admin/v1/sensor-documents`仅该精确上传路径允许最大12MiB请求体（Base64后）；其他管理接口保留256KiB上限。必须保留已有会话、CSRF和限速限制。
- `/api/iot/control/v1/devices/...`下载走现有HTTPS443，经固定内网relay转到`127.0.0.1:8094`；不是新增公网管理端口。只放行审核后的GET配置/应用下载路径，Bearer grant不可写入访问日志。
- 原始资料content路由仍受管理会话和组织权限保护；图片不得作为脚本或HTML提供，PDF/DOCX为附件下载。

## 程序包登记与首次安装基线

1. `build_ed1_v2_bundle.py`只构建本地候选安装包，不含设备凭据，不声称完成实机验收。默认兼容范围仅为已观察到的ED1 V1厂商固件1.0.9，不能扩展到未经验证版本。ED1-V2、ED2-V1见下面“按型号打包和登记”。
2. 审查测试报告后，用`prepare_sensor_app_artifact.py --bundle <候选目录> --review-evidence <审核记录> --output <新的私有目录>`生成固定manifest、程序文件和证据摘要。审核记录必须真实，不能把仿真写成实体板验收。
3. `register_sensor_app_release.py register`默认只预检；核对数据库、版本、程序和测试证据hash后才显式应用。发布身份只使用`huahai_release_operator`固定RPC，不给浏览器上传代码的能力。
4. 首次手工安装通用程序并通过本地试运行后，`commission`预检当前设备hello、运行回报、已登记包及明确的硬件/厂商固件/启动器和经验证容量。明确确认后登记已运行健康的A槽，首次远程升级B才有可回退基线。
5. 新控制主题ACL使用单节点工具，要求调用当前身份/准入预检RPC的受控运维数据库身份；不能拿普通后台会话直接调用。旧密码不轮换，失败时仅补齐或回退本次精确ACL。

### 按型号打包和登记

每种盒子各打一个包、各登记一次。型号和厂家固件必须是数据库 `iot.gateway_hardware_profiles` 里 `ACTIVE` 的组合。登记 ED2 之前先做完 [部署手册第 22 章](../../docs/DEPLOYMENT.md) 的前几步。

| 型号 | `--target-hardware` | `--vendor-firmware` | `--version` | 程序上限（字节） |
|---|---|---|---|---|
| ED1 V2 | `ED1-V2` | `2.1.6` | `2.x.y` | 131072 |
| ED2 V1 | `ED2-V1` | `0.1.1` | `2.x.y-ed2` | 262144 |

- **版本号**：比线上最新版大，全平台不能重复；ED2 一律带 `-ed2` 后缀，ED1 不带。
- **模板**：两种型号都要写 `--config-template config.v2.example.py`。不写就会用仓库里的 `config.example.py`，线上没有这一份，装机时会被拒绝。

在仓库里打包并生成待登记目录（`<…>` 按上表换；输出目录必须是新的）：

```bash
uv run python scripts/build_ed1_v2_bundle.py <候选目录> --version <版本号> --target-hardware <型号> --vendor-firmware <厂家固件> --config-template config.v2.example.py
uv run python scripts/prepare_sensor_app_artifact.py --bundle <候选目录> --review-evidence <审核记录> --output <私有目录>
```

登记用**新 release** 的代码运行（旧代码不收超过 131072 字节的包）。两条命令都是先不带 `--apply` 预检，核对后再带；先登记程序，再登记安装包：

```bash
# 1. 程序：预检，核对输出里的版本、型号对应的大小和指纹
python scripts/register_sensor_app_release.py register --dsn <无密码DSN> --password-file <文件> --expected-database <库名> --artifact-dir <私有目录> | tee pre.json
# 核对后登记：--confirm 要和预检给出的确认文字逐字相同
python scripts/register_sensor_app_release.py register --dsn <无密码DSN> --password-file <文件> --expected-database <库名> --artifact-dir <私有目录> \
  --apply --confirm "$(python -c 'import json; print(json.load(open("pre.json"))["confirmation"])')"

# 2. 安装包：预检，成功时打印 INSTALL_SHA256 和 VERIFIED_NOT_REGISTERED（程序没登记时预检会失败）
python scripts/register_gateway_install_bundle.py --bundle-dir <候选目录> --dsn <无密码DSN> --password-file <文件>
# 核对后登记，成功时打印 REGISTERED
python scripts/register_gateway_install_bundle.py --bundle-dir <候选目录> --dsn <无密码DSN> --password-file <文件> \
  --apply --reviewed-install-sha256 <上一步的 INSTALL_SHA256> --review-evidence-sha256 <审核记录文件的 sha256>
```

盒子出厂自带 `main.py` 时，安装包的预检和登记都要加 `--factory-main-sha256 <出厂 main.py 的 sha256>`，否则网页不肯覆盖它。ED2 出厂没有 `main.py`，不用加。

## 回退

先关闭新功能开关和新控制/资料worker，恢复旧API/前端/大屏发布快照。保留新日志、配置和遥测表，不删除新收集的数据。
若已有V2盒子上线，不可直接停其接入/持久化worker；先切回已验证设备应用并确认队列处理，再下线V2服务。旧程序与底层固件不靠数据库回退自动恢复。

## 未完成的外部验收

模型服务账号/数据处理授权、真实ED1首次安装与故障注入、多设备容量实测，以及长期凭据轮换/证书续期必须分别验证，不能用本地软件测试代替。
# 2026-09-21 文档识别增量说明

新文档识别批次请使用 `reviewed-migrations-documents-20260921.json`（001–015）。
`apply_sensor_config_migrations.py` 会验证旧12项摘要，再仅执行待应用的013–015；不要重跑旧SQL或重建账号。
源码使用 `install_sensor_runtime_release.py --document-profile`，须准备完整13文件stage及新鲜线上摘要对应的安装清单。
旧 `sensor-runtime-manifest-bc1779a.json` 和旧静态包校验常量不能直接用于本批。
先停旧 document worker，再迁移/安装相匹配的 API 与 worker；模型开关与密钥另行安全配置。
详见 `docs/MANUAL_RECOGNITION_WORKFLOW.md`。以下原发布说明保留为历史记录。
