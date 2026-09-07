# MQTT 本地实现与验收记录

日期：2026-09-06。范围：M1本地Broker、M2可靠入库基础；M0设备协议确认尚未结束。没有部署线上MQTT、没有开放8883、没有改变TCP10011和既有大屏。

2026-09-07更新：第二批已补持久限流、节点级RETRY、回执generation、内部凭证配置/轮换/过期扫描基础。以下“仍需完成”中的对应旧条目由 [MQTT_SECOND_BATCH.md](MQTT_SECOND_BATCH.md) 更新取代；公网及后台向导仍未实施。

主审最终复验：全量后端 **488 passed、8 skipped**（42.78秒）。跳过的是未配置独立DSN的8项既有管理后台数据库测试；本次MQTT数据库测试使用隔离PG并加载现有全部迁移，未跳过。真实Broker权限脚本由主审独立复跑通过，新增/修改Python文件Ruff检查通过。真实Broker+PG+TDengine端到端变体和测试替身变体均通过。

## 实现文件

- `mqtt_payload_adapter.py`：严格HH-MQTT-v1、4KiB、主题与node精确匹配、重复键/非有限数值拒绝、原v2.1解析和稳定payload摘要。
- `mqtt_storage.py`：已同步且未过期的隔离身份、基地/传感器/标定校验、事务原始记录/inbox/绑定快照/回执outbox、重复与冲突处理。
- `mqtt_ingest.py`：Paho2.1.0，TLS验证、持久MQTT3.1.1会话、QoS1手动确认、有界消费队列、独立回执发布线程、失联退出由supervisor重启，避免跨会话MID误确认。
- `runtime.py`和`config.py`：新增显式 `HUAI_MQTT_ENABLED`，默认false。开启时使用冻结绑定resolver及数据库会话标记。
- `sql/postgresql/mqtt/001_mqtt_ingress.sql`：独立候选迁移，尚未应用线上。新增独立服务角色、RLS策略、不可直接更新保护、终态回执与旧worker阻断触发器。
- `deploy/mqtt/`：固定摘要Mosquitto、TLS和Dynamic Security本地配置。`deploy/mqtt-requirements.lock`锁定Paho及wheel摘要。

## 关键审核与修正

子agent结果均由主agent读取源码并重新测试，不以子agent报告代替验收。

1. Broker初始测试只用MQTT5；已补并复跑MQTT3.1.1正向收发、越权订阅、Broker明确拒绝发布日志、Client ID绑定及旧连接撤销。
2. 超长消息不能不断重投拖垮服务：解析失败先持久拒绝审计，再确认；Broker另有消息/包大小上限。
3. SUBACK必须授予QoS1，降为QoS0不能宣称订阅就绪。
4. 回执等待PUBACK在独立线程，不阻塞接入消费。数据库错误或未确认发布不会提前标记sent。
5. 已拒绝的合法业务ID不得随后被自动变为成功；消息冲突不能覆盖原QUEUED/STORED结果。
6. 旧worker即使误启动，也不能领取MQTT记录后按新设备归属写库：数据库触发器要求snapshot-aware会话标记，否则事务失败。部署时仍必须先升级所有共享inbox消费者，旧worker会失败，不是自动兼容。
7. PG测试从仅基础schema升级到全部现有迁移001、002、004–020后，再应用候选MQTT DDL；真实RLS和角色约束一起验证。
8. 同一节点重复采样事务串行化，冻结设备归属和标定快照；非MQTT旧观测没有快照时不能被新MQTT消息冒认绑定。

## 运行与测试

仅对明确可丢弃的本地PostgreSQL测试实例使用 `HUAI_MQTT_TEST_DSN`。测试会创建及删除独立 `mqtt_test_*` 数据库，并应用角色/迁移；禁止指向共享生产集群。fixture用advisory lock串行初始化，避免并行ALTER ROLE冲突。

```sh
.venv/bin/python -m pip install --require-hashes -r deploy/mqtt-requirements.lock
.venv/bin/python scripts/test_mqtt_broker.py
HUAI_MQTT_TEST_DSN='host=127.0.0.1 port=65401 user=postgres dbname=postgres' \
  .venv/bin/python -m pytest tests/test_mqtt_storage.py tests/test_mqtt_end_to_end.py -q
.venv/bin/python -m pytest tests/test_mqtt_payload_adapter.py tests/test_mqtt_ingest.py tests/test_mqtt_broker_config.py -q
```

Broker测试使用官方固定镜像、随机loopback端口、临时证书和随机密码，finally清理自己的容器。不会清理其他用户容器。MQTT入库服务的运行入口为 `python -m huahai_iot.mqtt_ingest --help`；实际运行必须显式提供服务用户名、Client ID、证书及私有密码文件，数据库模式、测试来源和MQTT开关缺一不可，不兜底内存或匿名。

## 已验证和未验证边界

真实Broker：TLS、匿名和错误密码拒绝、精准主题权限、Client ID冒用拒绝、正常连接不被冒用踢下线、身份撤销踢旧连接；MQTT3.1.1和MQTT5分别验证。源码单测覆盖解析、提交前后ACK、拒绝审计失败、失联不ACK、SUBACK降级、队列满和回执PUBACK确认。

真实PG：全部既有迁移后的专用角色、事务回滚、并发去重、观测冲突、冻结归属、标定撤销、TEST_ONLY门禁及同事务终态回执。

`test_mqtt_end_to_end.py` 包含两种变体：RecordingTDWriter测试替身，以及显式配置隔离TDengine后的真实写入/查询。本次两者均通过：真实TLS Broker、Paho订阅服务、PG、worker、ARM64 TDengine3.4.1.6写入和查询、QUEUED/STORED回执构成完整本地链路，上传6.8后查得6.8。它不代表公网或ED1实机验收。

实际TDengine ARM64镜像摘要：`sha256:6fcf34b62acb48329b2a6859765532eb81b75bc1fb089e3a3219a816b2586840`。实库测试使用 `HUAI_MQTT_TD_TEST_URL` 和私有 `HUAI_MQTT_TD_TEST_PASSWORD_FILE`；每次仅创建/删除独立随机 `mqtt_test_*` 数据库，URL必须为loopback。不能指向线上TDengine。镜像初始化日志可能误报密码设置成功，已通过真实认证查询核验，不以日志代替验证。

仍需完成，不能据此直接发布正式设备接入：

- Broker重启及持久会话、设备/订阅端进程崩溃重投的组合测试；当前单测不等价于所有真实断电窗口。
- 持久的每设备速率配额与过载隔离。已去掉会因一台设备第61条消息就停止整个服务的错误实现；全局有界队列和Broker连接/内存配额不等于此项已完成。
- 自动身份配置服务、凭证到期/轮换到Broker的同步、证书续期与告警；当前入库检查过期，但不能代替Broker主动断开过期会话。
- 后台M3向导和接入状态页面；本轮未改前端。
- 长期回执/去重保留期限、outbox并发发布的generation/lease保护及大规模积压测试；当前只允许一个订阅进程和一个回执线程，不横向启动多个副本。
- 设备固件、真实传感器、供应商legacy格式、多测点协议、现场标定与正式DEVICE来源准入。
- M4公网部署、证书域名和规则变更必须另行验收；当前不向设备方提供MQTT可用地址。

## 部署顺序门禁

备份并停止新MQTT接纳；应用候选迁移；升级所有inbox worker并启用MQTT冻结绑定；验证PG权限和回执；初始化Broker身份/ACL且确认同步；启动入库服务；本地端到端通过后再批准公网入口。不能只启动新订阅服务、让旧worker并行消费共享inbox。

回滚保留已接收事实和数据库表，先停止MQTT接入并处理队列；不直接删除快照触发器后让旧worker消费剩余MQTT记录。切回旧消费者前必须排空/隔离该部分任务，TCP现有数据与服务不删除。
