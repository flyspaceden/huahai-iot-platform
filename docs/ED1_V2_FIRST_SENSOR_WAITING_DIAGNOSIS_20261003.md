# 新 ED1 V2 首探头保存后等待同步：诊断状态

日期：2026-10-03（America/New_York）。状态：服务器侧证据已确认；用户已断电重上电仍未恢复，根因尚未确认，等待设备端只读输出。

设备：阳江永兴水产，华海/永兴ED1-V2-0001，gateway `365aab14-1781-4dfe-9a8a-ea06abe81923`，node `pending-node-0a2ba766c9fb4a97f72cf1af`。首次安装会话为 READY、采集应用 1.1.0。READY 记录的是此前首次认证与应用健康，不代表当前仍在线。

## 当前证据

- 用户已在后台创建“永兴1号鱼塘东侧”测点并保存 12mm 溶氧模板，地址 01、9600/8N1、30 秒和 41206。目标配置 **1** 已持久保存，实际版本 `NULL`，`WAITING_DEVICE`；不是保存失败。
- 最后有效 hello 接收时间 `2026-10-04 01:37:06.730546 UTC`，页面最后运行回报对应 UTC 01:37:15。用户报告断电重上电后，UTC 03:19:42 的服务器复核仍停在该 hello；没有配置 offer、配置 ACK 或通道入库。不能把旧运行报告的“队列 0”当作新配置已运行。
- `huahai-config-dispatch`、download、管理、MQTT 入库与通道 worker 均 active。配置服务最近 20 分钟无日志行；Broker stdout 最近 30 分钟仅六行，日志卷为空，无法据此判断设备是否完成 TCP/TLS 或 MQTT 登录。缺少新 hello 不能单独区分开机未运行、网络未建立、身份/协议失败。
- 新盒子在用户另一台电脑上，本机 `/dev/cu.usbserial*` 无设备，不能直接读取启动串口。没有为了诊断重复改地址、重新签发身份、覆盖私有配置或修改队列。

## 下一步

请现场电脑通过 Thonny 打开并运行 [ed1_v2_boot_readonly_probe.py](../scripts/ed1_v2_boot_readonly_probe.py)，不保存到盒子。该脚本仅读取固件、当前 reset cause、根目录文件、main/boot/factory 的摘要、私有配置有效性与非秘密运行参数、A/B 状态记录；不调用主程序、不启动网络或 UART、不写文件、不清队列、不重启、不显示密码或控制密钥。使用 Thonny 连接或停止程序可能改变当前运行/复位状态，`RESET_CAUSE` 只能解释为检查时状态，不能自动作为上次物理上电原因。

脚本通过 Python 编译与 AST 只读操作审查，但尚未在这台真机执行。下一次依据 `MAIN_SHA256`、`PRIVATE_CONFIG_VALID`、`NETWORK_MODE`、`UPLOAD_ENABLED`、`TEST_ITERATIONS`、`SLOT_STATE_RECORD` 及已有串口异常定位；如果这些记录正常，再做受控网络/启动诊断，不先猜测修改固件。首次安装后的独立供电冷启、首配置 ACK 与新鲜持续 STORED 尚未验收通过。
