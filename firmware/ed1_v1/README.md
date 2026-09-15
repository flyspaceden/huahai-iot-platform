# ED1 V1 阳江设备程序

## 2026-09-15 Wi-Fi整合包

已新增wifi_runtime.py及固定umqtt副本hh_mqtt_base.py（许可证UMQTT_LICENSE）。
main.py支持读取设备专属device_config.py，UPLOAD_ENABLED=True时启动上传；无配置仍本地采集。
专属配置只在outputs/ed1-yangjiang-20260915，不进Git，不能公开分享。
该包已验证电脑端实际公网MQTT登录/回执订阅并断开，尚待盒子整合程序实测。
仅温度41301已在后台启用，湿度不上传。收到STORED_CONFIRMED才代表服务器回执确认入库。
完整记录见docs/ED1_WIFI_UPLOAD_PACKAGE_20260915.md；下方旧阶段记录不代表最新交付状态。

## Wi-Fi后TLS测试（2026-09-15）

用户盒子已返回WIFI_CONNECTED、DNS_OK、CLOUD_TCP_8883_CONNECTED。
下一步上传tls_test.py与isrgrootx1.pem到设备根目录，不覆盖main.py。
在原wifi_test.py末尾追加`import tls_test`及`tls_test.run()`两行，运行wifi_test.py。
脚本联网校时后要求CERT_REQUIRED及正确server_hostname，不发送MQTT报文或凭据。
ntptime/SSLContext厂商实现仍需实机验证；缺失或失败直接报错，不降级验证。
NTP为普通非认证校时，不是安全时间来源；此脚本仅诊断，不是生产时间信任方案。
DNS耗时由厂商解析器控制；若长时间无输出应停止并提供最后阶段。

CA来自https://letsencrypt.org/certs/isrgrootx1.pem（公开根证书，不含私钥）。
DER SHA256：96bcec06264976f37460779acf28c5a7cfe8a3c0aae11a8ffcee05c0bddf08c6。
已从开发电脑用这一个CA验证真实8883端口握手成功；这不代替盒子TLS测试。
API依据https://docs.micropython.org/en/v1.22.0/library/ssl.html。

## 2026-09-15 实物寄存器修正

用户提供桌面与手握两组原始回复：桌面寄存器0约280、寄存器1为0；
手握寄存器0升至334、寄存器1约773–797。13种不重复原始帧均通过CRC与解析回归。
据此为这台阳江样机采用temperature_moisture顺序：寄存器0温度、寄存器1湿度，均除10。
这是实物对照推断，不等于厂商正式确认或传感器标定。驱动默认仍保留说明书顺序，
main.py与新sensor_test.py显式选择样机顺序，其他型号不能盲目复用。
负温度仍拒绝解析，湿度%VWC单位未确认，云端湿度上传继续关闭。

替换盒子soil_sensor.py、main.py、sensor_test.py前先把旧文件备份到电脑。
先手动运行sensor_test.py确认字段；该脚本不调用uart.deinit()，main.py退出也默认不调用。
这是针对读完后调试断连的临时措施；用户无deinit原始测试正常结束，但根因未证实。
本轮设备/报文相关71项电脑测试通过；未在盒子上执行新文件，未更改云端或签发凭据。

## 最新状态（优先于下方历史记录）

application.py已把采集、持久队列、MQTT会话连接到main.run(runtime)。
直接执行main.py仍默认本地采集，尚无完整工厂固件适配器，不能直接开机上云。
不要将tls_verified设为True冒充实机TLS验证。

主流程每10秒采集：校时后才入队，默认只上传温度41301；湿度单位未核验不上传41302。
断网保留队列，队列满暂停新采集但继续处理回执，STORED才清缓存。
存储写入结果不确定时停止，错误读数不替换为0。未校时读数不回填虚构采集时间。

固件适配器runtime须提供：
- prepare()：有超时的网络恢复/UTC维护，每30秒调用，仅时钟可信时返回True。
- mqtt_factory()：提供MQTT客户端，验证CA和服务器主机名，连接、读写和QoS1等待有超时。
- tls_verified：上述适配器通过验证后才允许True，不得使用CERT_NONE。

本次35项设备侧电脑测试通过，包含真实队列/会话与控制器的组合测试；未做实机验证。
首次仍先手动运行device_probe.py，再测试soil_sensor.py/main.py本地采集。
最终上云文件为main.py、soil_sensor.py、application.py、mqtt_outbox.py、mqtt_session.py、
telemetry_clock.py，加上待完成的固件适配器、专属配置、CA证书。
不要覆盖已有telemetry-queue.json，不上传服务器私钥或后台admin密码。

已有部署记录：公网iot-admin.huahainongke.com:8883支持TLS、拒绝匿名连接；
阳江现场档案已建立，但设备MQTT账号尚未签发，网关PENDING、传感器INACTIVE、真实来源开关仍关闭。
激活需核实设备编号和有效凭据，传感器启用需真实标定证据，不能伪造。
证书同步/检查已配置，ACME续期演练连接超时尚未解决。

下方保留此前分阶段记录，不代表当前全部状态。

适用 USR-SS010-TH，依据用户提供说明书。不是空气温湿度传感器通用驱动。

## 边界

本阶段仅本地采集，不上传 MQTT、不改设备地址、不控制继电器。
9600/8N1、地址 1、功能码 03、寄存器 0 湿度 / 1 温度。
负温度示例与描述矛盾，当前明确报错而非猜测解码。湿度暂称百分比，不标注空气相对湿度。
主循环每 10 秒尝试采集；失败不产生虚假读数。没有持久缓存或 MQTT 自动重连，后续实现。

## 上机步骤

1. 断电核对传感器供电 DC12–24V、极性和 RS485 A/B，首次仅连接此设备。
2. V1 按供应商指南连接独立 TTL 调试口；确认适配器电平，禁止把电源电压接到信号脚。
   使用 4G 时不要连接会与 4G 冲突的盒子 USB。保留厂商固件，不能随意刷通用 ESP32 固件。
3. Thonny 选择设备 MicroPython/ESP32 和实际串口，记录固件启动信息。
   如存在原文件先备份；上传 soil_sensor.py，先手动测试，再上传 main.py 用于启动运行。
4. 预期每 10 秒显示一次土壤湿度百分比和温度。错误日志不代表真实数值为 0。
5. 记录成功原始回复及环境读数，核验传感器型号、地址、负温度行为。

## 后续 MQTT 接入门禁

- 必须重新核验公网入口和证书，不能将内网地址交给 4G 设备。
- 当前接收代码仍限定 TEST_GENERATOR，正式设备授权和来源隔离尚需实现。
- 确认固件 MQTT TLS 能验证 CA 和服务器身份；不得使用 CERT_NONE 绕过验证。
- 复用 HH-MQTT-v1 格式；正确指标编码、Unix 时间、稳定消息编号、QoS1、不保留消息。
- 持久有限队列、断网重连、重复处理和 STORED 回执后确认清理必须经过测试。
- 最终需要真实传感器 → MQTT → 存储 → 后台 → 大屏一致性验收。

本地测试不证明串口、4G、TLS 或实际设备已成功运行。

## 2026-09-14 软件开发进展

新增 mqtt_outbox.py：HH-MQTT-v1 封装、有限文件队列、相同消息重发、
仅匹配主题和消息编号的 STORED 回执可清理记录。损坏队列拒绝加载，不自动删除。
湿度单位未确认时阻止上传 41302；温度使用平台指标 41301。
文件替换与断电持久性需实机文件系统验证，Flash 写入频率需现场评估。

新增 mqtt_session.py：可注入客户端的订阅、轮询、重发、心跳及有上限退避重连。
仍未接入 main.py。必须先核验该固件的 TLS 客户端 API 和 socket 超时，
不可简单设置 tls_verified=True 冒充实际验证。

当前 main.py 继续只做本地读取。晚间首次上机仍仅使用 main.py 和 soil_sensor.py。
MQTT 文件为待集成模块，不是完整可交付的上云固件。

## 阳江设备准备更新

现场联调档案已建立：yangjiang_field_01，网关/节点编号ed1-yangjiang-01。
后台仍只用admin，未生成设备MQTT用户名密码；网关待激活，勿将admin密码填入设备程序。

用户确认该V1盒子归属阳江。线上已有阳江海水养殖基地是TEST_ONLY模拟档案，不能原地改为真实来源。
本轮只读核查未创建现场档案、网关账号、标定记录或修改接入开关。

新增 device_probe.py：在Thonny选中设备解释器后手动运行，将Shell输出发回。
不要命名为main.py，不需要刷固件。它不调用网络连接、UART读写或继电器操作，
只输出固件、时间起算年份、TLS/网络/MQTT接口能力，不输出密码或设备唯一编号。
若提示NOT_DEVICE，说明当前仍是电脑本地Python，不是盒子。

新增 telemetry_clock.py，区分1970/2000两种时间起点；必须明确校时成功才生成Unix采集时间。
mqtt_outbox.py升级为v2队列状态，保存随机流编号和递增序号，重启和清空已确认队列后不复用消息ID。
读入v1队列时保留原待发报文；存储写入结果不确定则停止发布，必须重新加载确认磁盘状态。
文件系统重命名/掉电行为仍需实机验证；没有以电脑单元测试代替此项。

上述新增模块尚未接到main.py，main.py继续保持本地采集模式。厂商固件的TLS调用方式必须通过实机诊断后适配。
