# ED1 TCP 联调入口 v0.1

状态：2026-09-05 已完成公网部署及电脑客户端端到端验收，ED1实机尚待联调。

## 当前可用配置（优先于下文历史候选说明）

- 地址：`iot-admin.huahainongke.com`；端口：`10011`；协议：TCP over TLS，最低TLS1.2。
- 认证节点：`pilot-ed1-001`；独立基地：`pilot-ed1-station-001`（ED1隔离联调站）。
- 指标白名单：41101空气温度、41201水温、41206溶解氧。仅填实际对应读数，不能将其他传感器值冒用这些编码。
- 设备端先导入 `release/tcp-pilot-ca.pem`，验证域名；这是独立联调自签CA/证书，不是系统默认信任的公共CA，不能关闭校验。导入方式及当前固件是否支持须由设备方验证。
- CA SHA256：`8A:27:5F:65:55:27:B5:71:21:FE:29:F2:08:4F:E3:99:ED:15:61:B7:7C:72:90:48:ED:59:7E:73:A6:56:B2:38`。
- 证书有效至2026-10-06 17:02:27 UTC；凭证有效至2026-10-05 17:02:27 UTC。到期前需要单独续发，未配置自动续期，不作为长期生产入口。
- 凭证在项目《华海物联网密码本.md》的“2026-09-05 ED1 TCP 隔离联调”节；发布给学生的工具包不包含凭证，按负责人指定方式单独提供。
- 网关档案SN是明确标注的联调占位值，不是设备出厂SN；标定为UNVERIFIED测试占位，不是已完成现场标定。
- 现场连接前不得照抄示例时间或伪造测量值；若固件只有裸TCP能力，需适配TLS及认证，不能只改IP和端口就宣称兼容。

### 已验证证据

- IoT安装任务 `t-gz06w62pw3b1edc`：独立服务已启用，备份 `/data/backups/huahai-tcp-pilot/20260905T170225Z`。
- IoT安全组 `sg-7xvihusl0n3l1e3fyfj7` 新增TCP10011，来源仅 `172.17.228.114/32`。
- 官网安全组 `sg-7xvh09xro073vdq2iy36` 原有10000–15000规则已覆盖10011，本次未新增或扩大该范围。历史其他规则未改动，安全组历史宽范围收敛是另一项审查事项。
- 官网firewalld新增运行时与永久 `10011/tcp`；Nginx新增 `/www/server/panel/vhost/nginx/tcp/huahai-tcp-pilot.conf`，通过nginx -t并平滑重载。备份 `/data/backups/huahai-tcp-pilot-edge/20260905T170902Z`。
- 外网证书校验成功TLS1.3；AUTHENTICATED；首次QUEUED、相同报文DUPLICATE且message_id相同。
- 样例采样时间1788628207、41206=6.8mg/L；message_id `5f7e201d-8e7c-5ca6-b20d-b692a1879d95`，trace_id `c0b6f917-6d97-5ee0-b2f2-644ebee9ba5f`。
- 后续大屏API从TDengine返回相同trace/采样时间/读数；认证后台同一条原始观测数值与时间一致，验证脚本 `scripts/verify_tcp_pilot_online.py` 返回 `PILOT_ADMIN_SCREEN_MATCH 1`。
- 错误凭证REJECTED；未导入联调证书时客户端拒绝信任；既有后台首页、大屏首页及阳江数据接口HTTP200。
- 数据来源仍为TEST_GENERATOR；验证的是云端联调链路，不是ED1硬件、真实传感器、地图点位或正式现场数据验收。

### 精确回退

停止并禁用 `huahai-tcp-pilot.service`；将新增的Nginx配置移动到上述备份目录后nginx -t及reload；移除本次firewalld的10011/tcp运行时/永久规则，以及IoT安全组中本次添加的172.17.228.114/32→10011规则。不要删除整个安全组或官网原有10000–15000规则，不删除数据库、原有服务或联调历史。

部署前历史检查：2026-09-05云助手只读预检查 `t-gz06w60m2zz8dmo` 返回 `PILOT_PREFLIGHT_OK`：物联网ECS为172.17.228.115，10010仅监听127.0.0.1，当时10011尚未监听；既有服务用户huahai-iot，环境文件 `/opt/huahai-iot-platform/deploy/.env`。随后负责人确认公网端口扩展，实际部署见上文。

## 范围

独立进程 `python -m huahai_iot.tcp_pilot`，不修改原10010本机测试入口。复用v2.1解析、PostgreSQL inbox和现有worker；不新增控制命令，不向现场继电器或投喂机下发。首版只用于隔离联调，来源固定TEST_GENERATOR；不得称为正式现场认证已验收。

## 连接协议

1. 客户端连接TCP over TLS（最低TLS1.2），校验服务端域名和证书链。禁止忽略证书验证，禁止明文发送凭证。ED1固件的TLS及证书校验能力尚待实机确认；若不支持，不直接降级为公网裸TCP，应另行评审受保护的网络方案。
2. 首个JSON行是独立认证握手（新增接入约定，不冒充原v2.1已有维护code）：

```json
{"op":"auth","node_id":"pilot-ed1-001","token":"通过受控渠道提供的设备专属随机凭证"}
```

3. 服务端返回 `{"status":"AUTHENTICATED","source_type":"TEST_GENERATOR"}` 后，发送原v2.1采集报文：

```json
{"code":41206,"type":"json","data":{"node_id":"pilot-ed1-001","timestamp":1788600000,"value":6.8}}
```

以上时间与数值仅为格式示例，发送时使用实际采样时间与读数。每条消息为UTF-8、单行JSON并以换行符结束，不能发送Python字典字符串。网关编码、序列号、固件版本无需在常规报文中反复携带。

4. 认证等待10秒、采集连接闲置120秒关闭；低频设备可以每轮采样重新连接认证。首版无心跳维护报文。每个节点同时一条认证连接，每连接最多120条/分钟，服务端认证后及认证等待连接最多32条（配置可更低）。部署边缘另需限制TLS握手连接和总流量，应用配额不是DDoS防护。
5. 相同采样重发必须保留同一时间与数值；`QUEUED`只表示PostgreSQL持久化入队，`DUPLICATE`只表示重复入队已识别，不保证TDengine写入完成。worker写入失败可能重试/死信，需核对latest/历史和消息状态。缺失采样时间时使用接收时间，跨连接重试不能保证采样级去重，不用于正式补传。
6. `REJECTED`停止自动重发并排查身份/绑定/报文；`RETRY`按退避重连，保留原报文。连接断开且没有回执时也按同一采样重试，不生成新采样时间。

## 设备登记与隔离

必须新建独立 `pilot-` 前缀节点，不复用现有大屏生成器节点。基地必须为ACTIVE且 `data_truth=TEST_ONLY`、`source_type=TEST_GENERATOR`；网关、对应指标传感器必须已启用且标定有效。每个节点/指标必须唯一对应一支传感器，多同类探头仍待协议设计。

白名单文件为运维受控配置，不是现有管理后台凭证表的替代或自动同步。每个报文重新读取以支持连接期间撤销、过期、换钥；登记文件采用同目录临时文件完成后原子替换，权限0600。已创建独立联调凭证，未完成现场设备身份验收。

```json
{
  "pilot-ed1-001": {
    "enabled": false,
    "expires_at": 0,
    "token_sha256": "随机高熵设备凭证的SHA256摘要",
    "station_code": "经核实的隔离联调基地编码",
    "gateway_code": "经核实的独立网关编码",
    "sensors": {"41206": "经核实的溶解氧传感器编码"}
  }
}
```

操作人员使用安全随机生成器生成至少32字符凭证，按负责人指定密码本保存，设备及测试客户端获得私有文件副本；不要将凭证放进命令参数、日志、截图或Git。有效期最多约31天，变更摘要可撤销旧凭证。

每笔入队前校验真实数据库元数据和白名单的基地/网关/传感器一致性。当前worker仍在消费时重新解析绑定，尚未持久化完整认证绑定快照：**联调期间禁止重绑节点、网关和传感器；更换归属使用新节点，并先停用、等待旧队列排空。这个限制未闭环之前不得升级为正式DEVICE入口。**

## 服务与客户端

在现有运行时及数据库环境配置下启动；只安装额外模块，不覆盖整个线上源码目录。

```sh
python -m huahai_iot.tcp_pilot --host 127.0.0.1 --port 10011 \
  --cert /etc/huahai-tcp-pilot/fullchain.pem \
  --key /etc/huahai-tcp-pilot/privkey.pem \
  --registry /etc/huahai-tcp-pilot/registry.json
```

环境需要 `HUAI_STORAGE_BACKEND=database`、非production且允许测试来源、现有PG与TDengine连接配置和私有密码文件。启动时检查PG inbox；TDengine入库由已有worker负责，不重复启动后台、大屏或生成器。配置加载失败即退出，不使用内存替代数据库。

```sh
python scripts/tcp_pilot_client.py --host 经核验的证书域名 --port 经核验的端口 \
  --node pilot-ed1-001 --token-file 本地私有凭证文件 --packet-file 本地JSONL文件
```

私有测试CA可通过 `--ca-file` 指定，不能关闭证书验证。

## 公网部署门禁

已安装的systemd配置为 `deploy/huahai-tcp-pilot.service`，独立Nginx stream片段为 `deploy/tcp-pilot-stream.conf.example`。公网ECS10011透传到IoT私网10011，IoT安全组仅允许公网ECS私网IP172.17.228.114/32，不能全VPC放行。

- 核对IoT ECS无公网IP的现状，采用既有公网ECS的独立TCP透传及受限私网路径或另行批准的网络方式，不改变官网HTTP路由。
- 核对证书域名、签发及续期路径；TLS在本服务终止，TCP透传不得把来源元信息混进JSONL。
- 仅对所需端口配置规则，数据库5432/6030/6041继续禁止公网访问；先完成私网TLS测试再放通公网。
- 配置独立受限用户或核实既有服务用户权限、systemd资源限制和日志轮转；限流覆盖握手阶段，失败信息不泄露SQL/凭证。
- 建立独立联调节点、白名单凭证及明确有效期。空白名单只用于拒绝访问检查，不宣称业务可用。
- 验证外网TLS、拒绝未认证请求、一笔PG入队、worker成功、TDengine读数、后台/大屏一致，记录任务ID和回滚位置。
- 回滚仅停止新服务、撤销新增端口/转发，保留联调数据及审计，不删除数据库或改变现有服务。

## 本地测试覆盖

真实本地TLS套接字：合法认证、错误凭证、未认证上传、节点/指标越权、数据库绑定不符、连接期间撤销、重复消息、分片/合并消息、禁止明文入口。内存测试中的ACCEPTED不冒充数据库QUEUED；实库端到端与公网验收必须另做。

2026-09-05本地验证：相关协议/worker/TCP测试110 passed；全量后端427 passed、8 skipped（未配置明确隔离的PostgreSQL测试DSN）；接收模块、客户端及单测Ruff通过。随后完成线上入队/TDengine/后台及大屏接口验收，见开头部署证据。
