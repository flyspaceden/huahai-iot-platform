# MQTT 第二批实现与测试

日期：2026-09-07。仅本地候选实现；没有上线MQTT，没有开放8883，没有修改TCP10011、后台或大屏。

最终主审验证：**518 passed、8 skipped，62.05秒**。跳过的8项是未配置独立DSN的既有管理后台数据库测试；本轮MQTT完整迁移的PG测试、真实Broker生命周期测试、真实TDengine端到端变体均执行。修改的Python文件Ruff全部通过。测试后仅清理本轮独立PG/TDengine容器及其测试数据，不影响其他项目容器。

## 已实现

### 持久限流与临时回执

`mqtt_rate_limit.py` 与候选 `002_rate_limit.sql`：PostgreSQL时间、每设备滑动60秒/60次准入。锁后检查过期，事务提交保存配额；跨进程和重启共享，每网关最多60个时间戳，未知设备不扩建bucket。服务角色只能调用受控函数，不能自行重置配额。

这是准入次数而非成功入库数，后续写入失败也保守消耗一次。超限消息返回节点级临时重试通知，不永久拒绝采样。接收服务把持久通知提交后才进入有界内存冷却，避免每个超限ID都写入新行。每个网关只保留一个节点限流通知，窗口内不重复修改。

设备端必须理解新约定：

```json
{"status":"RETRY","scope":"NODE","node_id":"pilot-ed1-001","reason_code":"RATE_LIMIT","retry_after_seconds":30,"retry_until":1788628237,"trace_id":"示例追踪编号"}
```

该通知只控制整个节点的上传节奏，不确认某个采样。设备不得因MQTT PUBACK或NODE通知清除本地样本；只在对应message_id的STORED后认为完成。示例时间必须由服务器实际生成，客户端可使用相对等待时间避免时钟偏差。

失效身份先持久拒绝审计，再30秒缓存拒绝，避免Broker配置同步窗口中形成审计洪泛。QoS0不在可靠交付协议内，按每主题最多一个待审计样本处理。已有QoS1消息与其他设备队列不被单主题QoS0冷启动洪泛挤满。

### 回执并发保护

候选 `004_receipt_delivery.sql` 增加内部generation及RETRY状态。每次重投回执递增generation；PUBACK之后用outbox_id+generation条件更新sent_at。旧发送过程不能把新重发请求误标成已发送。终态REJECTED与STORED不被临时NODE通知覆盖。

### 凭证生命周期

`mqtt_identity.py` 与候选 `003_identity_lifecycle.sql` 提供独立provisioner角色和内部已授权操作接口：

- PG先PENDING/REVOKED并提交，Broker禁用旧连接、配置精确角色和Client ID、设置新凭证、真实TLS登录核验通过后才SYNCED。
- 同网关操作串行，旧版本拒绝，同审批标识绑定配置及凭证摘要，不能用旧请求覆盖新凭证。
- 配置前后核对有效期、基地与网关状态；跨过期时间不启用。失败PG保持不可入库并尽力禁用该设备身份。
- 不误禁用/替换共享Broker管理账号；配置和过期扫描都核对设备角色归属。
- `expire()`处理过期身份并可重试失败。当前身份表源仍仅TEST_ONLY，不授予正式DEVICE来源。
- TLS命令必须匹配correlationData，超时与错误脱敏；随机秘密不进入repr或日志。

`ApprovedIdentity` 是可信内部调用参数，不是“随便填写一个审批UUID就获得授权”。还没有接入后台审批API，不向用户开放直接HTTP写入口。

### 过期扫描入口

`python -m huahai_iot.mqtt_identity_expiry --help` 提供单次扫描程序。独立PG凭证变量为 `HUAI_MQTT_PROVISIONER_DSN` 和 `HUAI_MQTT_PROVISIONER_PASSWORD_FILE`，Broker管理凭证与采集服务完全分开。

`deploy/mqtt/huahai-mqtt-expiry.service` 和 `.timer` 是候选配置，30秒周期，尚未安装/启用。线上安装前需创建受限OS账号、配置私有文件、核验Broker管理身份权限及超时告警。只有部署并运行验证后才能称为自动过期管理已上线。

## 主审发现与修复

1. 每个超限ID新增RETRY导致数据库洪泛：改为节点聚合通知与冷却快速路径。
2. 冷启动QoS0绕过inflight窗口：每主题最多一个待处理审计样本，6000条只进入一条，不影响其他主题入队。
3. PG失效身份重复写审计：持久一次后有界拒绝缓存，600次输入仅一次DB检查和审计。
4. 回执发送确认覆盖新重投：generation条件更新；实PG验证旧generation不能清除新任务。
5. 生命周期中时间引用、跨过期窗口、共享管理身份保护：读源码修正并复跑真实Broker/PG测试。

子agent只提交候选代码；主agent独立读源码、修改整合并复跑测试。测试范围不是线上发布范围。

## 验证方式

限流、回执、生命周期使用完整现有001/002/004–020迁移后再应用排序的MQTT候选001–004。测试只使用独立loopback PostgreSQL，每个用例创建并清理随机测试数据库。

真实Broker使用已固定摘要的Mosquitto。生命周期验证过期/轮换踢旧连接、新密码成功、旧密码和冒用Client ID拒绝、PG失败不假SYNCED、共享管理账号不误改。

端到端测试启动真正的Broker、Paho接收服务、PG、snapshot-aware worker和TDengine3.4.1.6，包含限流器及回执generation。临时容器只绑定loopback，不改变其他项目容器。

## 尚未完成

- M3后台MQTT配置向导、审批API对接和配置同步可视化。
- 设备端对NODE RETRY的处理、持久缓存及现场协议冻结。
- Broker重启/网络故障/证书续期等更全面的组合测试和容量压测；本地洪泛用例不是全面DDoS保证。
- 公网MQTT、生产凭证/证书、定时扫描上线及真实ED1验收。
- 原先回执/原始记录/去重数据的长期保留和归档政策。
