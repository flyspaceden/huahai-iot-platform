# 2026-09-17 云端发布预检（未发布）

最新状态：用户要求暂停。12项迁移已应用，3个系统服务账号、4个PostgreSQL账号及1个TDengine账号已创建；候选程序已暂存，运行代码、服务和前端尚未切换。以下按时间保留过程证据。

用户恢复登录后，主代理通过云助手执行两次只读检查。

- `t-gz06xde9jx4tedc`：2026-09-17T20:25:03Z，退出0。
- `t-gz06xdeh6ifhjwg`：2026-09-17T20:27:26Z，退出0。
- `t-gz06xdevek75z40`：2026-09-17T20:31:51Z，数据库只读事务退出0；huahai_iot有32项已应用迁移，含022水产及mqtt_001..013；service_rpc尚不存在，sensor_configuration_versions尚不存在，DEVICE admission表存在。
- 目标：huahai-iot-20260830；x86_64，根盘40G，可用28G。
- `/opt/huahai-iot-platform`非Git检出。API/admin/read-proxy/MQTT ingest/TCP pilot均running；PostgreSQL16.15与TDengine3.4.1.6容器healthy，Broker已运行5天。
- 证书检查timer存在，最后service Result=success/ExecMainStatus=0；此证据不等于完整续期演练。
- 既有API与production.py匹配aa418d9；admin/api.py和postgres_repository.py不匹配，必须先定位线上增量改动，禁止整包覆盖。

## 线上摘要

| 路径（src下） | SHA256 |
|---|---|
| huahai_iot/api.py | 414cb24c281d9bf1204e124409cae812d8bf471a68f1b6551ad9831624822c1c |
| huahai_iot_admin/api.py | 23dea46df19cb5ea924b1945261f11e796a8a389d85a1958e2bd02af097faf1a |
| huahai_iot_admin/postgres_repository.py | a6c139a5de42d456da7c694a6a16a3e4998a97619ce31035debd308249191c19 |
| huahai_iot_admin/production.py | ce3352685232abb3301125397bcc747038cad282cb6602fa50642864aa1fe036 |

## 协调与后续

“设计鱼类AI预警系统”任务已确认暂停共享发布，无在途云操作。本地20bbd46干净；其历史线上是a4cfb09/31e4795/20bbd46分批窄补丁，不能按完整仓库SHA覆盖。保留022及已有水产数据，不重跑seed。

云助手文件上传限制24KiB；尚未上传或安装候选版本。账号/权限创建、数据库迁移、服务切换均未执行。

## 发布前备份

云助手`t-gz06xdfgo7spv5s`退出0（15秒）。新建root私有目录`/data/backups/huahai-sensor-config-5a2951c-20260917`，未覆盖历史备份。

- current-files.tar.gz：1365643字节；SHA256 `8b30c4c3c8b0badf04f7e888196b85778fd0fcf44a4075d53039408cbdd5616e`。
- postgres.dump：59841520字节；SHA256 `92f0fbcb2e13f2ad29c179cc2947f7eaac92cb5e980601d6dfe8abc645123adf`；pg_restore --list检查通过，未执行恢复。
- 共享发布锁保护，目录0700/文件0600；未迁移或重启服务。
- Workbench免密连接要求给22端口放行100.104.0.0/16；主代理选择暂不开通并询问用户，没有修改安全组。云助手仍可用。

## 集成与暂存（17:03 EDT）

线上两个后台摘要已由主代理独立核对，精确匹配a4cfb09。另建sensor-release-20260917工作区，从5a2951c集成三项水产提交，HEAD为bc1779a；保留传感器导航、真实水产配置和30秒刷新入口。子代理报告180前端测试及38水产测试通过；主代理补跑24项接口/部署测试通过（3项外部PG测试跳过）及大屏通道检查通过。

- 基线比较包：f-gz06xdfvzaurxfk；只读diff命令t-gz06xdg2ufw46ww因文本转义报SyntaxError，未改服务器文件，之后通过本地Git对象SHA定位差异，未重试该坏命令。
- SQL包分片：f-gz06xdgxynmbe2o、f-gz06xdh610bx6gw、f-gz06xdh6liiwwe8均传输成功。
- 只读探针和审核manifest：f-gz06xdhbltt1nuo、f-gz06xdhc50hgxs0均传输成功。
- t-gz06xdhgx0sr5s0核验所有分片/归档/12个SQL的固定摘要，暂存到`/data/releases/huahai-sensor-sql-5a2951c`，未迁移。源文件探针没有未知hash；两项水产既有hash仍报告需人工合并，主代理已在bc1779a完成对应合并审核，不能把探针safe_to_apply=false原样称为通过。
- t-gz06xdhnl8qq29s在只读连接执行迁移预演：READY_NOT_APPLIED。当前huahai_runtime与admin_login为非超级用户LOGIN，保留旧角色权限，不擅自规范化。

17:03后已请求一次明确安全权限确认：12项迁移及专用OS/数据库/MQTT账号，待用户答复，未执行任何权限变更或服务切换。Workbench白名单也尚未获授权，未添加。

## 已确认后的数据库变更与程序暂存

- 用户答复“允许按上述范围部署”，范围为12项迁移、3个非root系统服务账号、4个受限数据库账号及专用MQTT控制身份，不改旧设备密码、不新增公网端口。
- `t-gz06xdi2a1kvwu8`（17:07:39 EDT）退出0：12项迁移全部APPLIED，共享文件锁、固定脚本/SQL摘要及单事务保护。无服务重启。UI等待曾超时，主代理只读取结果确认，未重复提交。
- 专用账号工具暂存：`f-gz06xdi7n8unnr4`、`f-gz06xdi88xrwykg`；此时仅传文件，尚未配置账号。
- bc1779a运行源码7分片已传：`f-gz06xdiewkf8t1c`、`f-gz06xdifd8pugw0`、`f-gz06xdifxchfbpc`、`f-gz06xdiikb6ycjk`、`f-gz06xdiizav0ni8`、`f-gz06xdijixwrz0g`、`f-gz06xdimvhxutj4`。
- `t-gz06xditzxt32tc`暂存校验被38个macOS AppleDouble附加项挡住，失败发生在创建目标目录前。主代理在本地复现、验证全部附加项名称和magic后明确排除，不放宽源码hash要求。
- `t-gz06xdj10kvvlkw`（17:18:28 EDT）退出0：38个候选源码摘要、已有源码基线/水产版本均核对，暂存到`/data/releases/huahai-sensor-runtime-bc1779a`。主API/admin/MQTT ingest均active。候选未激活。

## 账号、依赖与暂停点

- `t-gz06xdj7go18w74`：候选模块导入成功；既有运行环境为demo、TDengine旧写入用户名root。没有擅自改旧环境或密码。
- `t-gz06xdjooq1va4g`：网站侧只读确认后台根为`/var/www/huahai-iot-admin/dist/api`，入口hash为`5d602dc52ce2447802e07573492c19a3fdc596dceaa1507a8ae1de5497ec8ec3`；实际vhost是`/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf`，hash为`2ad19215f9d6816bcbb53bfcda1ee1f40832b76b765db219c60bfd6eab0064a1`。未改网站服务器文件。
- `t-gz06xdjwv74xt6o`（17:28:23 EDT）：3个固定nologin系统账号、对应私有目录及5个私有凭据文件创建成功，未启动服务。
- `t-gz06xdk33y7jklc`：4个PostgreSQL账号提交成功且登录校验均通过，但包装器退出1。主代理复制执行信息核实：Monaco textarea填充保留了第二份脚本，第二段被“账号已存在”预检阻止，未轮换密码。后续只用标准Meta+A/剪贴板粘贴，并逐次校验编辑器全文等于预期；禁止重复运行该创建命令。
- `t-gz06xdko2l3q4g0`（17:36:51 EDT）：独立只读登录核验退出0，四账号的身份及组成员关系全部通过。
- 主代理独立复测TDengine3.4.1.6.community，确认表级/库级GRANT不支持，非root用户仍可跨库读写、建库和删除stable。严格单库权限门禁测试按预期失败，不记为最小权限验收通过。用户明确接受测试阶段实例级权限；正式生产仍需独立实例或支持授权的版本。
- `t-gz06xdlib3otce8`（17:46:16 EDT）退出0：创建`huahai_sensor_writer`，SYSINFO=0，独立密码保存在channel私有目录；登录通过且SHOW USERS被拒绝。建立并核验`huahai_telemetry.telemetry_channels`18列，未写入采样，未修改旧密码或启动worker。
- 用户随后要求暂停。最后操作已终结（执行中0）；尚未创建MQTT控制Broker身份、安装/启动新unit、切换API/前端/Nginx，或改动真实盒子。
- `t-gz06xdltbwy4hz4`（17:49:42 EDT）暂停前只读检查退出0：主API、admin、MQTT ingest均active，`127.0.0.1:8080/readyz`返回成功。无本任务在途部署操作。

### 下次恢复

先重新核验线上状态、发布共享锁与其他任务。不要重跑账号创建脚本或重新生成密码。继续配置MQTT身份/精确ACL、私有控制密钥目录与service env，完成TDengine/community权限边界记录，安装并验证新服务，再按既有vhost原文窄合并两层路由及后台/大屏静态资源。模型服务配置和真实ED1首次安装仍属独立外部验收。
