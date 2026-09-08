# MQTT 步骤 1：仅服务器内部部署

用户当前只要求第1步（Broker、接收程序、数据库配置）。不包含真实网站TLS私钥传输、证书同步/健康定时器、网站Nginx/前端发布、公网8883或实体盒子设置。

## 固定部署契约

- 已校验AMD64 Mosquitto2.0.22 image ID `sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3`，离线load后再次校验，不拉浮动tag。Broker容器只发布127.0.0.1:18883→8883，非root1883:1883、128MiB、0.5CPU、64pids、no-new-privileges。
- 新建本机测试CA和30天服务器证书，SAN localhost/127.0.0.1；CA私钥留root-only位置，不挂载Broker。仅本机服务信任这张CA，不能称为设备公网证书。
- Broker数据目录 /data/huahai-mqtt/broker-data 属1883:1883 0700；证书稳定父目录 /data/huahai-mqtt/certificates root:1883 0750，local/server.key只Broker用户可读。执行前若1883已属于无关宿主机用户/组则停止，不盲目chown。
- bootstrap根秘密先root-only保存，dynsec init密码走stdin。创建三个独立服务身份：huahai-mqtt-ingest、huahai-mqtt-provision、huahai-mqtt-expiry，密码至少32字符且四份互不相同。精确ACL/getClient/getRole/实际登录验证完成后，由新provision身份禁用bootstrap账号。
- ingest只订阅/接收devices/+/telemetry及发送devices/+/receipts；另两个独立控制身份仅持有CONTROL主题/响应权限，不是Broker命令级“只撤销”权限。默认四类ACL全拒绝、retain禁用。
- OS账号huahai-mqtt-ingest和huahai-mqtt-provisioner均nologin、独立组；PG专用LOGIN分别仅继承huahai_mqtt和huahai_mqtt_provisioner，不授超级/建库/建角色/复制/BYPASSRLS。bootstrap验证后才把必要密码复制到各服务用户0400秘密文件，env由root600管理且仅DSN/文件路径。
- 现有runtime/config仅按精确旧SHA增加MQTT冻结绑定能力，huahai-iot env只新增HUAI_MQTT_ENABLED=true，worker本体与其他env不改写。管理API增量保留已上线鱼类接线，不发布前端和网站白名单。

## 数据库部署与回退

`apply_mqtt_migrations.py` 要求明确库名、精确六文件manifest、顺序及摘要；只删除已核验的每文件外层BEGIN/COMMIT，用一个事务提交全部DDL与iam.schema_migrations的mqtt_前缀账本。前置020/021须APPLIED，错库、部分表无账本、账本摘要漂移和危险旧角色均拒绝。

首次生产MQTT角色/表不存在已实查；若执行前出现已有角色，需额外审对象ACL，不以角色属性检查代替。ALREADY_APPLIED只证明账本/表名，不是RPC/RLS/trigger完整验收。

先备份原源码、env、角色/权限与数据库，校验备份。bootstrap完成前不启动业务服务；失败停止本次Broker，不继续。提交后的回退保留MQTT表和账本/审计，不回灌整库；若存在MQTT未处理inbox，禁止恢复不识别绑定的旧runtime，先停接收并收敛队列。

## 主审本地验证

- 实库migration runner 5项通过：只读preflight、六迁移原子应用、最后一项故障全回滚、错库/无账本对象拒绝、checksum漂移拒绝。
- bootstrap及步骤1边界共9项通过，包含真实固定Broker：三服务身份登录、ingest收遥测/发回执、CONTROL越权拒绝、初始账号禁用后拒绝登录。
- Compose配置解析通过，固定loopback与本机证书边界测试通过；独立审查未发现新增直接P1，部署driver须继续落实现场UID、备份、启动顺序、权限实测及回退门禁。

本文件是冻结前候选合同，不是服务器安装成功。线上资源/原SHA预检任务t-gz06wel5reb1qm8 Exit0，镜像/paho/MQTT对象当前尚未安装；实际执行结果须另记录。
