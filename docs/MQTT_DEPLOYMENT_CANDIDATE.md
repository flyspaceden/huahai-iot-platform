# MQTT 隔离联调部署候选

2026-09-07。本页是候选配置与门禁，不是已部署声明。

## 本轮已验证

真实 PostgreSQL 管理身份提交/独立审批，经受限 provisioner worker 操作固定版本 TLS Mosquitto：接入成功、新凭证可登录；轮换使旧会话断开/旧密码失效，新凭证有效；撤销后新凭证也失效，数据库和后台查询均为已应用。错误 client-ID 被拒绝。测试使用临时独立容器和数据库，不修改阿里云。

新增 `tests/admin/test_mqtt_approval_real_broker.py` 由主任务执行通过。测试日志不包含设备凭证；测试结束清理自己的 Broker/数据库。

本轮全量回归569 passed、9 skipped（144.24秒）。9项为8项既有独立管理PG变体及1项未配置的真实TDengine变体，不能视为本轮通过。之后补强REVOKE主动断开活跃连接、错误client-ID不踢掉原连接的证据，并增加8883模板检查，针对最终改动重跑4项通过。Ruff和git diff --check通过。独立审查未发现新P1；其提出的断会话证据不足已由主任务补测试并验证。未修改前端代码，本轮不重复宣称前端测试重跑。

## 候选服务

| 服务 | OS 账号 | 配置 | 权限 |
|---|---|---|---|
| huahai-mqtt-ingest | huahai-mqtt-ingest | /etc/huahai-mqtt/ingest.env | Broker 遥测订阅/回执发布，PG huahai_mqtt |
| huahai-mqtt-provision | huahai-mqtt-provisioner | /etc/huahai-mqtt/approval-provisioner.env | 独立 Broker 控制身份，PG huahai_mqtt_provisioner |
| huahai-mqtt-expiry | huahai-mqtt-provisioner | /etc/huahai-mqtt/provisioner.env | 另一独立 Broker 控制身份，PG huahai_mqtt_provisioner |

审批进程与到期进程必须使用不同 Broker username/client-ID/凭证三元组。只改 client-ID 而复用绑定用户名会认证失败；复用整个身份会互相断线。两进程可以复用受限数据库角色，不可共用接收器的 Broker 身份。

接收器只需要 PG 凭据，不再借用全运行时 Settings 迫使分配 TDengine 密码。数据写入 TDengine 仍由独立 inbox worker 执行。

接收器明确配置 HUAI_STORAGE_BACKEND=database、HUAI_ENV=test、HUAI_ALLOW_TEST_SOURCE=true、HUAI_MQTT_ENABLED=true、HUAI_POSTGRES_DSN（不含密码）、HUAI_POSTGRES_PASSWORD_FILE，以及 Broker host/port/CA/username/client-ID/password-file。不允许把生产环境开关切成允许测试来源来伪装真实接入。

审批配置进程使用 HUAI_MQTT_PROVISIONER_DSN/PASSWORD_FILE，与 Broker 控制凭据隔离；凭证目录由 systemd StateDirectory 创建于 /var/lib/huahai-mqtt-provisioner，0700，子目录保存批准绑定的0600凭证。实际交付时须按用户要求把重要登录资料记录至本地密码本，但不得进入Git/浏览器日志/构建包。

审批 timer 每次进程退出后5秒再启动；内部失败重试仍有30秒退避。到期 timer 保持30秒。接收器异常退出后15秒重启，120秒内最多10次，超限应告警。所有候选仅引用固定绝对路径；正式安装须先验证Python环境、paho锁定版本、目录权限与端口连通。

## 发布顺序与未关闭门禁

1. 对两机现状只读核验，不改变原10011、数据库回环绑定和已上线鱼类54f729e。
2. 以已上线版本为基准整合MQTT差异，禁止用旧390现场快照整包覆盖。
3. 备份并应用mqtt/001–006，确认既有工作进程启用冻结绑定；未升级的worker不能消费MQTT记录。
4. 配置独立服务账户、Broker动态安全状态、可信TLS证书及自动续期/重载；不同控制进程不得争用同client-ID。
5. 先私网/回环启动Broker、接收器、审批及到期服务，再以受控测试节点验证入库和STORED。
6. 再核对公网8883、安全组、转发与证书域名，执行外部认证/跨设备拒绝测试。当前compose仍仅127.0.0.1映射，不代表公网已开放。
7. 设备侧配置host、TLS端口、CA、username/password/client-ID、topic与HH-MQTT-v1；收到STORED后才能清除该样本。

正式 DEVICE 来源、真实标定和真实传感器验收尚未完成；当前候选继续限定TEST_ONLY。不得为让真实盒子显示“已接入”而篡改数据来源。云端安装、systemd实际运行、证书续期与ED1固件兼容均需另有验证记录。

## 本轮云端只读核验

部署任务2026-09-07回执（IoT云助手 t-gz06we59e3ueb5s，Exit0；网站SSH与安全组浏览器现场核验）：两机无1883/8883监听、无MQTT服务；两层安全组无8883规则，网站firewalld runtime/permanent均未开放8883。原网站10011仍转发172.17.228.115:10011，相关服务active，未修改。

网站现有域名证书位于 /etc/letsencrypt/live/iot-admin.huahainongke.com/fullchain.pem，Let's Encrypt YR1，有效期至2026-12-03 01:08:40 UTC；certbot-renew.timer及nginx reload hook存在，但未执行本轮续期dry-run。IoT原TCP试点证书是短期自签证书，未发现自动续期，不可直接当作长期公网MQTT证书。

候选拓扑：网站8883独立stream透传到IoT8883，由Broker终止TLS；模板 nginx-stream-8883.conf.example 未安装。公网连接上限24，为Broker总32连接预留内部服务空间；每出口IP8连接只是首轮联调限制，共享4G出口须按现场情况评估。IoT安全组应仅允许网站172.17.228.114/32连接8883，不开放数据库。

发布前仍须完成公开域名证书到IoT的受限分发、原子更新及Broker重载/握手验证，不能只复制一次私钥便宣称自动续期。当前未复制私钥、未创建正式设备凭据、未改安全组/防火墙/端口。
