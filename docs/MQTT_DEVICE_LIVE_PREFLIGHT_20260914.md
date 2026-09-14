# MQTT DEVICE 线上只读预检

云助手：t-gz06x31408842kg；2026-09-14 18:41:59 GMT-4，ExitCode0。
目标：i-7xvg1vup3yrr8lq2nzoc / huahai-iot-20260830 / 172.17.228.115。
脚本只读事务查询数据库、计算源文件散列、查询服务状态；未输出凭据。

## 结果

001–006 MQTT迁移全部APPLIED，六个checksum与发布包基线完全一致。
ingest_messages：PROCESSED 176822，DEAD 12；无其他状态，不删除或重试历史DEAD。
MQTT身份表为空（不是整个平台没有模拟数据）。
huahai-iot、huahai-iot-admin、huahai-mqtt-ingest、provision.timer、expiry.timer均active。

## 升级文件CAS基线

路径前缀：/opt/huahai-iot-platform/src/huahai_iot/

| 文件 | 当前SHA256 |
|---|---|
| mqtt_admission.py | 不存在，新文件 |
| mqtt_identity.py | 4df6ac1023fcc7131af8d6dc743cacf68f9f32bf884326c3eac5ea6ea11e0fc3 |
| mqtt_ingest.py | 4bb40408606180d1d80ef9722b444106569e1a15eee5f3be2d593917a8a89170 |
| mqtt_provision_worker.py | 8f32f776db617c5072cabe509fe7726f47cc9439cd0411cf5feda77fe578dd46 |
| mqtt_storage.py | a550d9481e9726240c617051dd5dd4492eb9dacf99bb3652031e39541c41d20b |

候选包：mqtt-device-4b4b54c.tar.gz，32571字节，19个成员。
SHA256：39e5e570b68880dd36f8e5a265d66f68ac0751b06dad714f144220012cbd565c。

上述状态只在本次预检时成立，执行前须重新核验。预检完成不等于已部署。
