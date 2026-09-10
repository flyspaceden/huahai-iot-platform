# MQTT Stage B 配置候选合同

状态：仅本地配置与合同测试；未修改 hosts、容器、证书、账号、网络或云端服务。本文件不代替 Stage B 部署脚本、审批或实机验收。

## 1. 单向 TLS 与 cafile

`deploy/mqtt/mosquitto-stage-b.conf` 仅替换 Step 1 的证书配置：删除 Broker 的测试 `cafile`，将 `certfile`/`keyfile` 切为稳定挂载父目录下的 `current/fullchain.pem` / `current/privkey.pem`。其余已冻结参数原样保留，包括 dynsec、禁止匿名、禁止 retained message、排队/包大小/内存与连接限额。

Mosquitto 官方 2.0.22 文档说明：Broker 的 `cafile`/`capath` 用于验证连接进来的**客户端证书**；`certfile` 与 `keyfile` 启用服务端 TLS；`require_certificate false` 时客户端验证服务器，MQTT 身份继续由用户名/密码认证。本方案不要求设备客户端证书，因此不配置 Broker `cafile`，也不把系统根证书误作服务端链文件。服务端 `fullchain.pem` 必须含正确叶证书和中间链，客户端仍使用自己的可信根验证它。[官方版本化配置文档](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.0.22/man/mosquitto.conf.5.xml)

以上结论基于官方文档核对，不宣称本轮运行了 Mosquitto TLS fixture。现有镜像的真实启动/无客户端证书握手、错误密码拒绝、错误 CA/主机名拒绝均是发布门禁，不能以静态测试替代。

## 2. 容器与网络合同

- 容器内 `listener 8883`；唯一宿主发布为 `172.17.228.115:8883:8883`。不保留 `127.0.0.1:18883:8883`，不允许 `0.0.0.0` 或 IPv6 通配发布。宿主私网地址不是容器内可绑定地址，不把 `.115` 写到 Mosquitto listener 后。
- 网站 `.114` 用 Nginx **stream TCP 透传**至 `.115:8883`，不在 HTTP location 里代理、不在此处终止 MQTT TLS。公网入口先保持关闭，直到私网与客户端验收完成。
- 复用 `/data/huahai-mqtt/certificates:/mosquitto/certs:ro`、现有 dynsec/data。配置只读挂载目标仍是 `/mosquitto/config/mosquitto.conf`，源换为已审批 Stage B 文件。
- 保持已验证不可变镜像内容/运行时身份、`linux/amd64`、UID/GID `1883:1883`、128 MiB、0.5 CPU、64 pids、no-new-privileges、unless-stopped。官方 `/mosquitto/log` 卷必须显式绑定已审卷身份或依既有严格卷验证接管；禁止忽略任意额外挂载。
- 不重复生成密码、初始化 dynsec、迁移 SQL 或重建账号。重建 Broker 须保存原容器与卷身份并先停使用固定 Client ID 的服务；不得同时跑两个固定身份会话。

## 3. 三个服务客户端与 hosts

ingest、provision、expiry 全部连接 `iot-admin.huahainongke.com:8883`；使用 IoT Ubuntu 系统 CA 文件 `/etc/ssl/certs/ca-certificates.crt`（必须实机存在、受限 UID 可读、包含合法信任链）。保持 CERT_REQUIRED、主机名校验和默认 SNI；不使用测试 CA，不使用 `tls_insecure`、CERT_NONE 或修改 Paho 私有方法。

仅 IoT 主机可添加一条独立可审计行：

```text
172.17.228.115 iot-admin.huahainongke.com # huahai-mqtt-stage-b
```

部署程序尚未在此任务实现。其门禁必须：

1. 核验 `/etc/hosts` 是可信 root 普通单链接文件、父路径可信；保存原字节、权限、inode 和 SHA。解析每行去注释后的**完整 hostname token**，大小写不敏感并考虑结尾点，不用 substring 搜索。
2. 如目标域名已在任何有效行出现（包括其它 IP、IPv6、共享多别名行或重复），停止人工审核，不自动替换/合并；唯一例外是本工具已经生成的完整专用行且只出现一次，此时原样返回。其它现有行逐字保留。仅空缺时新增独立行。
3. 写入前重验原 SHA/inode，原子写入并 fsync。记录新 SHA 与新增行身份。不得覆盖整个 hosts 模板。
4. 在三个服务实际 UID/环境下验证系统解析只得到 `.115`，随后使用域名执行 CA/hostname-validating TLS；若 NSS 优先级、缓存或其它名字服务导致不同地址，停止，不关闭校验。
5. `/etc/hosts` 影响本机所有进程对该域名的解析，不仅 MQTT。须事先检查本机是否有通过此域名访问 HTTPS 管理后台的任务；若存在，需先处理路由影响，不能只验 MQTT 就上线。
6. 回退仅在当前文件仍匹配本次写入证据时恢复原字节；有并发修改则停止并保留现场，不抹掉他人的条目。

本节是客户端迁移合同，不声称已经修改服务 env 或 resolver。

### 当前数据来源限制：正式 TLS 不等于正式真实数据入口

当前 `mqtt_ingest.ingest_connection_from_env` 仅接受 demo/test 且 `HUAI_ALLOW_TEST_SOURCE=true`；`mqtt_storage` 的身份 SQL 仅接受 `TEST_GENERATOR` 与已批准的 test_generator。Stage B 在此范围内只准备正式 TLS **传输**，必须保留现有 test 来源标记和防护，不将 env 直接改为 production（会触发启动拒绝），不关闭 guard，不把生成数据标成真实设备数据。

公网开放前还必须独立审核并实现真实设备身份/来源适配及其测试；即使正式域名 TLS 和密码连接全部成功，也不宣称 ED1 已可上传正式传感器数据。上述限制解除需独立授权与验收，不由此配置文件隐式解除。

## 4. 首次正式证书 bootstrap 的必要顺序

现有轮换引擎 `CertificateRotation.install` 发布 current 后立即 reload/probe；旧 Step 1 Broker 仍读取 local 测试证书，单纯调用 HUP 不会自动改其路径或端口。因此**不能把首次 bootstrap 当成一次普通轮换调用**，也不能先启动缺少 current 文件的 Stage B 容器。

必须另行实现并审查一个明确的首次启动协调动作：

1. Step 1 验收通过；备份原配置/env/hosts、dynsec、数据库与卷身份，核验回退测试证书仍有效。关闭公网入口并停控制 timers/三个 MQTT 客户端，确认无未处理消息影响回退。
2. 安装已审核 receiver/checker 与依赖、root-only 配置/锁目录及 tmpfiles；保持现有 SSH 限制。取得正式私钥传输的精确授权后，经固定证书通道验证链、SAN、期限与 key pair，把首代写入可信 generation 并准备 current。此时只可记录“已暂存/待应用”，不能报告轮换 VERIFIED。
3. 在固定 bootstrap 状态机的受控应用阶段，使用 Stage B 配置、原 dynsec/data/已验证日志卷、仅 `.115:8883` 重建并启动精确 Broker。首次 reload 回调必须由此已审核的 bootstrap 操作实现，**不能要求尚不存在的正式监听先通过健康检查**。
4. 探测 `.115:8883` 时验证 SNI/hostname `iot-admin.huahainongke.com`、系统 CA 及叶指纹；磁盘 current、实际 TLS 与来源证书三者一致后，首代才可标记 VERIFIED。
5. 按 hosts 门禁迁移三个客户端；验证受限 UID 读取 CA/依赖/自己的 secret，依次启动并验证登录与 ACL。不要用它们的固定 Client ID 另起探针挤掉正式会话。
6. 测试之后的常规 renew/HUP、失败回退与 checker 补偿，再启用相应定时任务。最后才审批网站 stream 与双方安全组并验公网。

本任务只提供配置与顺序合同；首次 bootstrap 协调器、Stage B Compose、hosts 事务更新、客户端 env 迁移和公网操作均仍待独立实现/审核。

## 5. 回退依赖与验收边界

失败首先保持/恢复公网关闭，停新 timers/客户端。保留正式代次和审计，不永久删除私钥文件。首代没有上一正式证书时，不能伪造“已回退上一代”；使用真实备份恢复 Step 1 配置、测试 CA/env、原 loopback 发布并验证原服务，Stage B 仍记失败。已有正式上一代时，仅在其有效且真实 TLS 指纹一致后才标记证书回退成功。

配置/容器/hosts/env 应协调回退；不得只回 hosts 留下正式域名客户端连接公网，或只回 Broker 留下三个客户端仍连私网 8883。保留数据库、密码与 dynsec；如有非终态消息，禁止盲目降低数据处理运行时版本。外部网站 HTTPS、TCP 10011、后台和大屏不在本配置变更范围。

静态合同测试通过仅证明模板没有削弱已有参数；不代表云端部署、正式 TLS 续期、公网设备连通或真实传感器入库已完成。
