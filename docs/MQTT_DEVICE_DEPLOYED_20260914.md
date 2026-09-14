# MQTT 正式设备能力部署记录（开关保持关闭）

## 最终结果

2026-09-14 19:16:28 GMT-4 独立云助手复核通过：t-gz06x346ry4kj5s，ExitCode0。
物联网ECS i-7xvg1vup3yrr8lq2nzoc / 172.17.228.115。

- 001–009 MQTT迁移均APPLIED，全部checksum与候选包一致。
- 五个服务源文件与4b4b54c候选包逐个SHA匹配。
- huahai-iot、huahai-iot-admin、huahai-mqtt-ingest、provision.timer、expiry.timer均active。
- MQTT接收进程NRestarts=0；两个本机readyz端口8080/8081均HTTP200。
- 真实设备开关在实际Python进程环境中为false；MQTT身份数量仍为0。
- 未创建账号、未开放公网端口、未修改网站/大屏/鱼类AI代码。

## 备份及版本

服务器备份目录：/data/backups/huahai-mqtt-device-4b4b54c。
database.dump：42473972字节，pg_restore -l验证通过，独立复核再次验证SHA：
`4da90f3aa95d78cb799807dc5302e7b1d0603c0c99617ec3cf95e54b7ffe22dc`。
原四个文件及uid/gid/mode、原服务状态保留；新增mqtt_admission.py原本不存在。

发布包SHA：39e5e570b68880dd36f8e5a265d66f68ac0751b06dad714f144220012cbd565c。
代码候选提交：4b4b54cb04961af4f5de7d76cd07911d526e64d6（业务实现1ee1eeb）。
一次性上传脚本初版SHA：c01ded60cfd252d46bf00f2ac8c1801cbd588a19ca7116061155e39959a04ad1。
本地后续修正的是部署脚本校验时序，不改变已发布的五个业务源文件。

## 执行与恢复证据

1. 两段发布包发送：f-gz06x33f87vccn4 / f-gz06x33h7pk83y8，均成功，root:root 0600，不覆盖。
2. 一次性脚本发送：f-gz06x33jpbd3h1c，成功。
3. 首次执行：t-gz06x33njygpmgw，11秒Exit1；备份、迁移及文件替换已完成，但立即读取Type=simple的进程环境过早，记录DEVICE_GATE_NOT_EFFECTIVE后停止MQTT服务。
4. 只读诊断：t-gz06x33srtsscu8，Exit0；确认schema-applied与五文件匹配，原API健康，未盲目重跑迁移。
5. 限定恢复：t-gz06x341948j85c，Exit0；先核验备份、源文件及关闭配置，再启动服务。SERVICE_TYPE=simple，第一次轮询尚未完成exec，第二次（等待0.25秒）DEVICE_GATE_VERIFIED。
6. 独立复核：t-gz06x346ry4kj5s，Exit0，INDEPENDENT_POSTCHECK_OK_DEVICE_DISABLED。

开关文件：/data/releases/huahai-mqtt-device-4b4b54c/device-disabled.env。
systemd drop-in：/etc/systemd/system/huahai-mqtt-ingest.service.d/zzzz-device-gate-4b4b54c.conf。
本地部署脚本已增加有上限的实际进程等待，5项安装器测试通过，不放松开关校验。

## 后续边界

该结果是代码与数据库升级成功，不是硬件接入完成。
公网MQTT入口、证书自动续期、正式现场档案/标定/设备凭证、开启DEVICE和实机上传尚待后续操作。
当前不能将此状态描述为盒子已能通过4G连接。代码尚未推送远端Git/运行远端CI。
