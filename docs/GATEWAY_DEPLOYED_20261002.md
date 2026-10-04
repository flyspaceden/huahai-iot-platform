# 新增网关正式发布与兼容性验收

日期：2026-10-02（America/New_York）。状态：服务器与网站已发布；现场 ED1 V2 新盒子尚未安装，首条 MQTT/传感器数据与冷启动验收仍待执行。

## 发布证据

用户授权条件是保留已接入 V1 盒子与“加新传感器”工作。发布前读取该对话，核对现有应用 1.0.6、配置 13/13 APPLIED，并追加兼容性验证：168 项相关 Python、46 项传感器前端通过；旧 hello 不访问新 onboarding 数据库。发现后续线上版本遗漏了原现场改址 API/启动开关注册，因此重用已完成、已测试的原代码恢复该入口；不发送改址或其他设备命令。

批准候选清单 SHA-256：`a31b6a6ff2fa82aafcff1943ae33930c6efbe18ac135d8c935ec6cb4300915df`，62 文件。压缩包 SHA-256：`f33e5315cbc34d8003ed6042db8ea51ef97c684f0626bbe6ae8ee889584f8180`。本次通过已存在、已受信的 `huahai-ops` SSH/sudo 运维通道执行，没有新开 SSH 账号或放宽主机验证。

IoT transient release unit 执行成功，输出 `PREFLIGHT_PASS`、`BACKUP_READY 201766375`、`IOT_DEPLOY_PASS_EXISTING_STATE_UNCHANGED`。新增 migration `gateway_onboarding_001_self_service`、受限数据库服务身份、私有 Unix 交付服务和新增接口。管理与配置服务按发布步骤短暂重启，MQTT 入库服务没有重启。

网站输出 `EDGE_PREFLIGHT_PASS` / `EDGE_DEPLOY_PASS`。两层新增路由、私有交付缓存/日志/临时文件限制和 `/gateway-onboarding` 门户生效，前端新首页已切换；旧 hash 资源保留，原 TLS 和传感器/控制路由保留。

## 既有内容核对

- 发布前后现有 `mqtt_identities` 身份/版本/状态/批准与绑定摘要、`sensor_configuration_state`、应用 active release/状态/健康完全相同；发布后再次查询仍一致。
- `ed1-yangjiang-01` 保持应用 1.0.6、配置目标/实际 13/13、APPLIED、HEALTHY。本次没有更新盒子文件、配置、凭据或控制密钥，没有真实新增网关，也没有创建待下发程序升级。
- 后台、配置、配置下载、MQTT 入库与私有交付服务均 active；私有 worker 无 `ONBOARDING_WORKER_RETRY`。
- 正式登录态读取型号模板、网关、原配置、运行状态、现场改址、通道遥测均 HTTP 200。原传感器页面显示 4 只当前探头；新增传感器表单正常显示已有发布型号、测点、RS485 总线、地址、周期与指标选择。只读打开表单，未保存或改址。
- 当前页面仍将已有值标为“较早读数 / 质量存疑”。这是既有观测的新鲜度/标定状态，不表示新 V2 已上传数据。本次不更改测量质量，也不把配置保持与历史值显示当作现场持续采样验收。

## 新入口与权限验收

[正式新增网关入口](https://iot-admin.huahainongke.com/gateway-onboarding) 的 HTML 与首页均 HTTP 200，摘要与批准包精确匹配。匿名安装包、接入会话与网关 API 均返回 401。现有管理员登录后，新页面、1.1.0 / ED1-V2 / 2.1.6 安装包及受权基地会话列表读取均 200；未创建会话或签发真实设备身份来模拟通过。

真实串口、首次安装、厂商 LTE 非阻塞拨号、MQTT 登录、签名 READY、传感器配置 ACK/STORED、断网与独立供电冷启动均未在本次发布验收中执行。管理员下一步选择真实新盒子所属基地，通过页面进行安装，再独立验收采集；G07/G09 的实机部分保持未关闭。

## 备份与回退

IoT 私有备份：`/data/backups/huahai-gateway-self-service-20261002/`；201,766,375 字节数据库 dump 的 pg_restore 目录验证通过，源文件/归属/服务原运行状态和旧设备状态均保存。网站备份：`/data/backups/huahai-gateway-self-service-20261002-edge/`。两个成功回执含精确候选摘要。

新增表、审核与后续遥测保留式回退；恢复原文/环境/路由/静态首页，不整库覆盖、不撤销已工作的旧网关身份。部署脚本经独立只读审查，停服纳入回滚范围；按原 service/timer 状态恢复并校验，失败明确 `ROLLBACK_INCOMPLETE`。故障注入验证了原 inactive oneshot 不被误启、单服务恢复失败不会阻止其他恢复；本次实际发布未触发回退。

私有凭据路径及部署变更已即时写入本地忽略的密码与运维记录，密码只保留于服务器 0400 文件，不进入仓库。正式 API 证据和截图位于忽略的 `runtime/gateway-release/`；其中 `online-gateway-onboarding.png`、`online-existing-sensors.png`、`online-add-sensor-form.png` 为正式页面。
