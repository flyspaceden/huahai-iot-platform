# ED1 V2 4G / TLS 实机证据

记录日期：2026-10-02（America/New_York）。来源：本对话用户从 Thonny 返回的完整实机日志；助手未直接控制该盒子。此记录只覆盖设备网络前置能力，不是网关自助接入交付报告。

## 硬件与程序

- 照片机身标注 ED1 V2；运行环境报告 `HaaS506-ED1 module V2.1.6 with ESP32S3`。
- MicroPython `1.28.0`，固件构建 `026d798e83-dirty on 2026-09-04`。`dirty` 为厂商构建标记，不据此判断程序被用户修改。
- 测试脚本：`/Users/jamesheden/Desktop/华海农业物联网/outputs/ED1-V2-4G-TLS-check-20261002.py`，标识 `ED1_V2_4G_TLS_CHECK_20261002_V1`。
- 脚本 SHA256：`cb6e914e8b524e6b7e61f46ab7d1b761dbb8f84a2faf589e7fa7310bf7397ff5`。
- 使用公开 ISRG Root X1、`ssl.CERT_REQUIRED` 和 `server_hostname=iot-admin.huahainongke.com`；不含设备账号或控制密钥，没有执行 MQTT 登录或发布遥测。

## 本轮用户回传关键日志

```text
CA_READY: ISRG Root X1
WIFI_ACTIVE: False
LTE_ENABLE_RETURN: True
LTE_CONNECT_RETURN: True
LTE_REPORTED: True 6
NTP_BEGIN: ntp.aliyun.com
UTC: (2026, 10, 2, 4, 45, 1)
NTP_OK
DNS_BEGIN: iot-admin.huahainongke.com
DNS_OK: 8.163.16.32
TCP_OK: 443
TLS_OK: 443 CERT_REQUIRED iot-admin.huahainongke.com
TCP_OK: 8883
TLS_OK: 8883 CERT_REQUIRED iot-admin.huahainongke.com
LTE_AFTER: True 6
WIFI_ACTIVE_AFTER: False
TLS_PASSED_PORTS: [443, 8883]
CHECK_DONE: MQTT login and telemetry were not tested
```

设备报告 UTC 2026-10-02 04:45:01，即纽约 2026-10-02 00:45:01。此为设备完成 NTP 后的日志时间，不是每个步骤独立的服务器时间戳。

## 已证实及限制

用户日志证明此次板卡加载 CA、完成 NTP、DNS、两个 TCP 连接及启用证书验证的 TLS 握手。Wi-Fi 在前后都关闭；测试操作说明要求无以太网连接，但脚本未读取以太网状态，因此“仅经 4G”的结论以现场未接网线为前提，正式自助验收需补明确出口证据。

同一调试会话此前出现 `isconnected() == False`、`status() == 6`，而实际 TCP 443/8883 仍成功（95 ms / 41 ms）。两接口差异根因尚未确认，不能把 False 单独作为联网失败门槛，也不能仅凭 status=6 标成已认证上线。更早仅启用模块未实际 connect 的 TCP 超时，不足以单独确定运营商、默认路由或固件故障。

电脑端另做了同一公开 CA 到平台两端口的正向校验，以及错误主机名/无可信 CA 的拒绝验证；这些负向检查尚未在盒子上执行，不能作为自定义固件的全部安全能力验收。

仍未验证：新网关专属 MQTT 身份及 ACL、控制密钥/hello/ACK、应用持久安装与冷启动、持续连接/断网恢复、传感器配置及 `STORED`、后台向导及普通管理员独立接入。此次 `%Run` 不是已经安装开机自启程序的证据。

临时脚本的阻塞 LTE.connect、DNS 和 NTP 内 DNS 没有完整的脚本级截止机制，独立审查将其记录为 Medium；仅用于现场有阶段输出的诊断。生产网络适配需解决调度、退避和取消，不能直接把临时脚本当成最终采集运行时。

后续目标与验收边界见[网关自助接入设计](GATEWAY_SELF_SERVICE_ONBOARDING_20261002.md)。
