# MQTT Stage B：正式 TLS 与公网入口准备清单

## 2026-09-12 实际私网恢复完成

云助手检查 `t-gz06wuxyaou9c74` Exit0；唯一恢复与独立验收 `t-gz06wuy2fx1dse8` Exit0（12:19:41 GMT-4，20秒）。修复umask077导致generations缺少Broker组遍历权限；使用已落地代次，不重传私钥。正式证书实际叶指纹 `231c9f4fb746698492880154fe1707cd8adcf6df0643b80c49bc73de006fec0e` 验证通过，状态 `PRIVATE_MQTT_VERIFIED` 与 `PRIVATE_TLS_INDEPENDENTLY_VERIFIED`。

Broker仅私网172.17.228.115:8883，原Broker停止保留；MQTT服务、控制one-shot、timer及原后台readyz通过。未开放公网，未完成DEVICE准入或实机验收。以下内容保留为实施历史，不能用早期loopback状态覆盖此最新结果。

状态：本地代码只读审查后的实施准备，不是已部署配置。Stage A 接收端实际安装基线仍为 `62df9a0` 六文件；本地更新不能替代云端版本核验。必须先完成 Step 1 及验收，再执行本阶段。

## 2026-09-09 续做进展（分层记录）

- Step 1 运行时已恢复并独立验收：唯一恢复返回 `MQTT_POSTROLLBACK_RUNTIME_VERIFIED`；独立云助手 `t-gz06wlg57uvhu68` Exit0，Broker/ingest/定时任务正常，原 8080/8081 readyz 为 200。仍仅 loopback `18883`，未验收设备。
- 本地修复证书 Broker 的 containerd 内容身份验证、全 ID 操作绑定，接收包增加身份模块成为七成员；长期固定镜像归档必须在 Stage B 部署时单独验证复制。旧六文件线上基线未由本地修改自动更新。
- 新增 `mosquitto-stage-b.conf` 和纯函数 `mqtt_stage_b_transport.py`。后者只计算 hosts/env 候选字节，不写文件、不改账号/来源、不开放网络；原文件的 CAS、备份、原子更新和实际服务切换仍属于待实现的部署动作。
- 主审复现并修复 env 多行引号导致误改无关值的问题，拒绝超出 Step 1 单行赋值合同的语法。子任务建议未直接全盘接受。
- 主审组合测试 **174 passed（22.53 秒）**，包含显式启用的真实本地 Mosquitto 证书更新与失败回退两项；使用 OpenSSL 3。Ruff 与 `git diff --check` 通过。这不是线上正式证书、公网或实机验收。
- 网站只读预检确认 Nginx 1.26.1 有 stream/SSL/preread，已有顶层 TCP include；正式域名证书至 2026-12-03 有效，未读取/传输私钥。两机完整安全组及 IoT 接收端当轮重验尚未完成，不拿旧健康记录替代。
- 后续主任务已补齐上述只读检查：IoT `t-gz06wliogyhn8xs` Exit0（20:54:47 GMT-4），六文件 SHA 与 Stage A 完全一致，receiver.json 不存在，MQTT/原后台/定时器均 active；两组入/出方向和实例关联已从控制台实读，分别 8/11 条入规则，均无 TCP8883 放行。出方向无显式规则且控制台显示默认允许。完整证据另存部署记录，不等于主机防火墙/网络ACL全栈验证。
- **新增明确门禁**：`mqtt_ingest` 解析固定 `TEST_GENERATOR` 且仅 demo/test；`mqtt_storage` 强制身份/基地 TEST_ONLY。正式 TLS 只解决传输，真实 DEVICE 准入需独立实现与数据库、后台、大屏来源一致性测试。禁止简单改来源标签或关闭 guard。

尚未修改线上服务或已安装的接收端代码。完整候选合同见 [Stage B 配置合同](MQTT_STAGE_B_CONFIG_CONTRACT.md)。

## 首次切换验证续做

新增显式启用的 `test_mqtt_stage_b_first_install_broker.py`。主任务重跑首次切换两项、原轮换两项及配置/transport 测试，共 **40 passed（26.62 秒）**。使用本地固定 Mosquitto 镜像与测试 CA，无正式私钥、线上服务或真实传感器。

- 首次安装没有伪造 probe：先验证旧 local 证书 Broker，停止并保留；新容器在缺少 current 时只创建不启动，`CertificateRotation.install` 发布首代后，真实 `BrokerTLSOperations.reload` 启动它并通过真实 CA/SNI 指纹验证。
- 故意使用错误主机名时，新容器实际启动但 TLS 验证失败，进入 `BLOCKED_FIRST_INSTALL`；停止新容器、重启原容器，验证旧证书指纹恢复。
- 本地旧/新容器使用同一个明确固定的随机 loopback 端口，且不同时运行。测试清理只针对测试创建的完整 ID 和其匿名卷，并检查不存在。
- 这些验证证明现有轮换接口能完成首代启动回调，不需要虚假“已验证”阶段；**仍不替代线上容器/日志卷保留、dynsec、服务账户、客户端环境与主机解析的协调切换验收**。
- 代码包 `receiver.tar.gz` 已通过云助手 `f-gz06wlkoaxawbgg` 发送至 IoT `/root/huahai-mqtt-stage-b-256798b`（root/root0600，禁止覆盖，21:17:08 GMT-4），只是暂存，未安装到接收端，未创建正式receiver配置，未发送任何证书或私钥。
- 接收端更新脚本正在独立审查和故障注入测试；中断恢复证据/配置类型检查未收口前不得执行 apply。

### 接收端更新已实际部署

后续更新器已收口为 `759404e`：主最终36项测试通过，具备持久intent、只读中断检查和显式一次恢复。2026-09-09 22:13:56 GMT-4 云端check `t-gz06wlpqn7putj4` Exit0；22:15:37 云端apply与独立验收 `t-gz06wlpvzxztiio` Exit0。七文件现为256798b接收端包，新增root600 receiver配置与长期归档副本；现有Broker未重建且仅loopback18883，原服务和readyz正常。此更新不包含正式私钥、私网/公网端口、续期任务和真实设备准入。

### 长期镜像归档与停止边界

新增归档固定位置 `/opt/huahai-mqtt-certificate/artifacts/mosquitto-amd64.tar`，摘要仍为已有已审核镜像归档摘要。轮换的 manifest 分支校验其 manifest → config → 有序 layers 及运行时架构，不能只有字符串白名单。身份模块按独立固定摘要验证后导入。

已经校验并绑定完整容器 ID 的同一对象可以在归档缺失时复核容器身份后停止它；新进程尚未完成身份校验而归档已损坏时必须拒绝操作，不能保证自动停止。这是明确运行条件：部署须验证长期归档可读、内容正确并纳入故障监控，不能把这个行为描述为无条件失败关闭。

## 已确认的阻断项

| 阻断项 | 源码证据 | 实施要求 |
| --- | --- | --- |
| 证书 Broker 身份检查拒绝 containerd manifest ID | `scripts/mqtt_certificate_broker.py` 的 `_inspect` 只接受旧父引用/config ID | 支持当前 manifest 运行时身份，但继续验证固定归档的 manifest→config→有序 layers、架构与容器属性；不能仅扩充字符串白名单。操作绑定核验后的完整容器 ID。 |
| 正式证书路径与轮换产物不一致 | `deploy/mqtt/mosquitto.conf` 使用 `server.crt/server.key`；`mosquitto-step1.conf` 使用 `local/...`；轮换发布 `current/...` | 新增独立、冻结且可回退的 Stage B 配置，不把本地模板当生产配置。 |
| 证书探测与 Step 1 监听不同 | `scripts/receive_mqtt_certificate.py`、`scripts/check_mqtt_certificate_delivery.py` 使用 `172.17.228.115:8883`；Step 1 仅 `127.0.0.1:18883` | 明确私网发布及容器重建合同，在公网关闭时验证私网 TLS。 |
| 服务客户端仍用测试 TLS 参数 | `scripts/mqtt_step1_install.py` 的 `write_test_only_service_environments` 生成 localhost/18883/TEST_ONLY CA；`src/huahai_iot/mqtt_ingest.py`、`mqtt_identity.py` 以连接 host 进行 TLS 校验 | 同步迁移 ingest、provision、expiry 的连接主机、端口、CA；禁止关闭主机名或证书校验。 |
| 发布包不含完整更新链路 | `scripts/build_mqtt_certificate_payload.py` 固定六成员；checker、sender、units 不在其中 | 新依赖若被引入须同步冻结成员/哈希及导入前可信路径检查。分别核验 IoT 接收/检查端与网站发送端包。 |

## 待实现、测试和冻结的配置合同

以下是候选合同，不是可以直接执行的已批准配置：

- 固定证书域名：`iot-admin.huahainongke.com`；设备只能获得 CA 信任材料，不能获得服务器私钥。
- 保留 `/data/huahai-mqtt/certificates` 稳定父目录只读挂载至 `/mosquitto/certs`。Broker 候选配置使用 `certfile /mosquitto/certs/current/fullchain.pem` 与 `keyfile /mosquitto/certs/current/privkey.pem`。CA 配置须结合单向 TLS 的实际 Mosquitto 行为验证，不能继续引用 TEST_ONLY CA。
- 保留已建立的 dynamic-security 数据、数据库账号、服务密码及数据卷，**不重新初始化 dynsec、不重新生成已有密码、不重复迁移 SQL**。明确处理官方匿名日志卷，并保留完整容器身份与资源限制校验。
- 私网候选监听为 `172.17.228.115:8883`，网站 `172.17.228.114` 经 stream 代理接入；不发布 IoT 的 `0.0.0.0:8883` 作为便捷替代。是否保留额外 loopback 映射须在实现前冻结，不能由本文件擅自决定。
- 本地三个 MQTT 客户端必须使用正式域名进行 SNI/主机名验证与合适的可信根。候选方案是仅在 IoT 主机将正式域名解析到私网监听地址；另一方案是显式分离连接地址与 TLS server name。两者需择一实现并测试，不能假定当前 Paho 包装已支持分离。
- 检查器使用固定私网地址连接、正式域名验证证书。实际 Broker、磁盘 current、网站谱系的叶指纹必须一致，不能以 HUP 成功代替验收。
- 接收配置固定实际非 root Broker UID/GID；校验 root-owned staging、可信根、精确锁文件与父路径。安装 tmpfiles 后才运行/启用依赖锁文件的 units。

## 部署顺序与停止条件

1. 完成 Step 1 验收，记录当前源、账号、dynsec、容器/卷身份及备份；冻结 Stage B 源码、配置、依赖和回退计划。
2. 在公网关闭状态更新已审核的接收端及检查端，验证身份模块依赖、固定 sudo/SSH 限制不退化；准备接收配置与可信根。
3. 按首次无正式证书的启动状态机准备 Broker 配置/私网映射。保持网站公网 stream 与公网安全组未开放，传输仅固定域名证书谱系。私钥扩展信任边界须符合具体授权。
4. 通过受限 SSH 首次投递，验证完整链、SAN、期限、私钥读取权限、实际 TLS 指纹；再迁移三个服务客户端并逐项验证认证、权限和数据处理，不重复连接已运行服务的固定 Client ID。
5. 验证续期/HUP、失败回退、定时补偿、锁争用与失败关闭。启用 sender/check 定时任务前核验 systemd 实际行为。当前告警模板只有本机 authpriv 日志；真实通知接收渠道仍需选择与验证。
6. 私网 TLS、服务与故障验证通过后，按重要网络变更边界审核网站 stream 配置与双方安全组；先 `nginx -t`，保留旧配置与回退。再测试公网 TLS/MQTT，不能等同于 ED1 实机验收。
7. 最后进行一台真实设备、一项真实传感器、一个基地的数据入库与后台/大屏一致性验收；设备 TLS/时钟/报文兼容仍需真实证据。

任一阶段不满足身份、证书或回退条件即停止扩大网络暴露。绝不以关闭 TLS 校验或放宽镜像/挂载校验来继续。

## 回退与授权边界

- 公网开放前失败保持公网关闭；开放后失败先阻断新公网入口，再停止受影响的受控服务。证书代次回退必须核验上一代仍有效且实际呈现旧指纹。
- Broker 重建/客户端配置回退须使用本阶段真实备份，保留 dynsec、数据、账号及审计。存在未处理消息时不得盲目降级运行时；不得把部分安装状态称为完整恢复。
- 原 TCP `10011`、网站 HTTP/HTTPS、既有后台和鱼类功能必须保持，不借此替换整套 Nginx 或清空数据。
- 真实 TLS 私钥传输、新公网 `8883`/私网安全组变更及永久删除历史临时密钥属于需特别核对授权的动作；若工具要求当前具体确认，必须按准确对象和目的地取得确认。普通准备工作不需要反复打断用户。
- 本清单不授权新云资源采购、不开放数据库端口、不声明真实设备已接入。
