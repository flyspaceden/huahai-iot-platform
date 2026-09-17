# 2026-09-17 云端发布预检（未发布）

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
