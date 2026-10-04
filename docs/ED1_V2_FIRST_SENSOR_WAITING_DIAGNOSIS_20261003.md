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

## 用户回传只读检查后的更新

用户返回固件 `HaaS506-ED1 module V2.1.6 with ESP32S3`、MicroPython 1.28.0；根目录有 main、boot、factory、私有配置和 ed1 目录。`MAIN_SHA256=98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639` 与平台稳定启动器一致。`BOOT_SHA256=16f5b4bcb120e9a032242b47967e649a0cc577b41939e81ef7d4b4da181bd17f`，`FACTORY_SHA256=b39c4a774b00dee44921feb595a7624d2c1c0a6728b83b8ec411cbaa1cc41e11`；目前没有对应内容，不据摘要推断厂商执行方式。

`PRIVATE_CONFIG_VALID=True`，节点正确，`NETWORK_MODE=LTE`、`UPLOAD_ENABLED=True`、`TEST_ITERATIONS=None`。A 槽 1.1.0 的状态记录为 HEALTHY、没有待试用槽、trial_attempts 0。运行次数不是退出原因；没有证据需要重装身份或应用。`RESET_CAUSE=5` 来自 `%Run` 软重启后的检查，不能解释为此前物理断电的复位原因。

UTC `2026-10-04 03:38:50` 服务器复核：最后 hello 仍为 UTC 01:37:06，目标配置 1、实际 NULL、WAITING_DEVICE、无 offer。问题尚位于设备启动/网络/控制连接之前，未进入探头读取。仍不能确定是主程序没有被上电调用，还是 LTE/校时/MQTT 阶段失败。

下一份检查为 [厂商启动调用只读脚本](../scripts/ed1_v2_vendor_boot_readonly.py)，只读 `/boot.py` 和 `/factory.py` 中的导入、主程序入口及相关控制结构，保留 main.py/__main__ 等入口字面量，隐藏其他字符串和敏感行；不导入或执行厂商程序，不运行 main，不建立网络/UART，不写文件。编译与两项只读/脱敏契约测试通过，尚待该真机返回。先确认厂商是否以脚本、模块导入或后台线程方式调用 main，再设计单实例的限时联网跟踪；避免在未知启动方式下并发运行第二份采集程序。未据网上其他固件版本的第三方说明替代这台设备源码。

用户返回 V1 脚本输出后：boot.py 没有被旧筛选规则选中的行，不能据此直接说文件为空；factory.py 显示蓝牙、LED、继电器和串口工厂测试函数，输出到第 501 行左右触发 `SOURCE_LIMIT_REACHED`。这是诊断输出设计不足，主程序调用可能位于后面，不能把“采样片段没有 main”判断为缺失启动调用。

已修正脚本为 `HH_ED1_V2_VENDOR_BOOT_READ_ONLY_V2_FOCUSED`：先扫描完整有界源码，优先提取 main/__name__/exec/execfile/start_new_thread 及附近行，并始终包含文件末尾 80 行；不再让前面的通用 if/def 消耗 100 行上限。增加覆盖第 600 行以后的入口、入口不在末尾 80 行仍保留、实际最后调用保留的回归测试，三项测试与编译通过。UTC 03:50:21 的云端复核仍无新 hello、配置仍 1/NULL WAITING_DEVICE。等待现场运行更新后的同一只读脚本，不修改已安装程序。

## 2026-10-04 厂家工厂入口与可恢复切换候选

用户的新输出覆盖完整 738 行文件：factory 第 646 行定义自己的 main，第 724 行无条件调用 `main()`；该函数第 648 行创建 LED 测试线程，659/660 行执行 Wi-Fi/网络测试，716/717 行永久 `while 1: time.sleep(1)`，该入口没有调用平台 `/main.py`。boot.py 只有 5 行且没有入口引用。结合设备启动打印 `factory.py exist`，**这是一个明确的工厂脚本启动阻塞点**；厂商固件如何选择工厂模式仍没有源码文档，不能仅凭 Python 内容声称它是唯一原因，最终需通过独立冷启动回报验证。

本地收货示例文件的 raw/LF SHA均与用户的 factory 摘要不同，未把它当成同一版本。厂家语雀 Wiki无法通过浏览工具读取，其他阿里云HaaS506芯片的文档不适用于此ESP32-S3固件。参考[MicroPython标准启动顺序](https://docs.micropython.org/en/latest/reference/reset_boot.html)可以理解boot/main与raw REPL的区别，但它不证明定制固件的factory选择逻辑。

已准备目标限定的[工厂入口备份切换脚本](../scripts/ed1_v2_factory_boot_switch.py)：只允许当前节点、ED1-V2/2.1.6、上传启用、main/boot/工厂文件的实际已核验SHA，以及A槽1.1.0 HEALTHY且无待试用槽。通过前置检查后，将 `/factory.py` 原样 rename 到 `/ed1/vendor-factory-backup-20261004/factory.py.original`，并验证原内容、main/boot/私有配置/root支持文件及整个有界 `/ed1/state` 快照不变。变更过程中若保护状态有并发变化，恢复厂家文件，保留外部新状态而不覆盖队列。重复成功运行不重复操作；未知文件或已有非空备份拒绝覆盖。

恢复脚本使用同一校验，从备份复制到临时文件并校验后恢复 `/factory.py`，不销毁备份。此项是**现场受控启动维护候选**，不是远程采集应用包；既有禁止任意包覆盖 boot/factory 的限制未放宽，浏览器安装器也尚未自动执行该切换。候选编译与 14 项保护/备份/幂等/恢复/并发/只读脱敏测试通过，**尚未在这台盒子执行**。现场切换后须关闭Thonny、断开USB调试连接并使用正常独立电源冷启动，核对新hello、1/1 APPLIED、新溶氧STORED；成功后再把已核验策略接进新盒子的后台安装流程。

用户随后报告“已独立重新上电”，但没有返回切换脚本输出。UTC 2026-10-04 04:14:13及04:16:39两次线上核对，最后hello仍为UTC01:37:06、原boot_id `5bcddf5c9bafb04be144476e23e3de36`；配置1/NULL WAITING_DEVICE，无offer/ACK、通道报告或遥测记录。**本次冷启动恢复未验收通过**，不能推定厂家文件已移动，也不能把工厂循环当成已确认唯一根因。下一步先取得脚本的FACTORY_ENTRY_BACKED_UP/ALREADY_SWITCHED或STOPPED结果；若输出已丢失，可以运行同一目标限定脚本核对，成功已切换时仅返回幂等状态，不重复移动。文件切换确认后才继续定位平台主程序与LTE/校时/MQTT阶段，不重复新增探头、改址、清队列或签发身份。

随后用户实际回传 `%Run` 输出：`FACTORY_STARTUP_SWITCH_RESULT FACTORY_ENTRY_BACKED_UP`、备份路径 `/ed1/vendor-factory-backup-20261004/factory.py.original`、`MAIN_PRIVATE_CONFIG_AND_STATE_UNCHANGED`，脚本结束回到REPL。该输出确认这一次文件切换和保护快照校验成功；开头 `factory.py exist` 是脚本执行前的固件提示，不可据它否定随后经校验的rename结果。此前那次口头“已独立重新上电”尚不能当作这次已完成切换后的冷启动验收。现在等待关闭Thonny、断开USB调试后独立上电，再用新hello/boot_id、1/1 APPLIED和溶氧STORED验证；没有因为文件切换成功就宣称联网或遥测已经恢复。

用户再次确认独立上电后，UTC04:21:02与04:32:35两次线上检查仍为旧hello/旧boot_id、配置1/NULL WAITING_DEVICE、无offer/ACK、STORED计数0。已确认的文件切换未使本轮云端冷启动验收通过，不能继续宣称工厂脚本是唯一根因。此轮不再反复改动启动文件，转为启动/联网阶段诊断。

已准备[限时运行诊断](../scripts/ed1_v2_runtime_trace.py)：验证目标节点、硬件/固件、工厂文件不存在且备份SHA正确、稳定启动器SHA及1.1.0健康槽。若application模块已在当前解释器加载，停止而不启动第二份程序。临时内存钩子保留原Runtime/Client方法委托、原TLS/主机名验证、LTE和NTP行为、30秒prepare周期；输出LTE激活/异步连接返回与原生状态、NTP结果、MQTT连接/I/O错误、应用标记及最终配置版本。先以iterations=1构造原应用，再按真实时钟调用app.step、100ms休眠约120秒；没有误把“不休眠的有限iterations测试钩子”当成真实两分钟运行。正常应用可接收已保存的签名配置并持久入库/回执；诊断结束断开本次MQTT。启动文件和私有身份前后摘要核对；异常文本经已知秘密脱敏，异常字符串参数不直接显示。

该脚本不是只读脚本，会运行既有应用的正常网络/配置/采样流程；不会替换启动文件、私有配置或主动发起硬件改地址。源码编译及18项保护、脱敏、恢复、委托、清理测试通过，其中运行路径用FakeRuntime/FakeLauncher证明钩子委托与文件未改，不能替代真机运行。真实网络调用可能增加等待，现场超过3分钟没有结束时停止并保留已输出阶段。等待现场完整日志，再判断是启动入口仍未执行、应用启动异常、LTE、校时、MQTT认证还是后续配置/串口读取问题；手动诊断成功也不能冒充独立冷启动成功。

## 厂家文件再次出现：停止重复移除，继续受控诊断

用户回传 `HH_ED1_V2_RUNTIME_TRACE_V1`、`FACTORY_PRESENT True FACTORY_BACKUP_VALID True`、`TRACE_STOPPED ('ValueError', None)`。这证明厂家文件在已核验的成功rename之后、下一次诊断之前又存在于根目录，且原备份仍完整。V1诊断因为强制要求factory不存在，在前置检查停止，**未启动平台应用、LTE或MQTT**。尚未取得重现文件的SHA，不把“固件自动重建”当作已证实机制；定制固件启动选择代码没有在当前仓库中。不能以网上其他版本或非官方文章代替此机证据。

用户问是否可以直接删除：从文件操作上可以，但成功移走后的再次出现表明重复删除没有可靠的持久启动依据。目前不再删除、改写或搬移启动文件，不更改后台身份或探头地址，也不把删除工厂文件当作已解决冷启动的方法。此前切换候选已不适合直接推广到新网关安装器。

诊断V2改为：仍要求原备份SHA匹配；若根目录factory存在，必须也匹配已核验的原factory SHA，随后保留且不导入/执行它。未知重现文件拒绝继续并输出明确的 `TRACE_STOP_REASON`。同时，平台1.1.0健康槽在导入任何槽内Runtime前由现有启动器的verify_slot校验；正常诊断继续沿用原网络、TLS、配置、采样和回执路径。main/boot/私有配置/factory及厂家备份都纳入前后摘要核对。

增加已知原factory重现仍保持内容、未知factory拒绝、缺失备份拒绝、存在与不存在factory两条完整委托路径和无factory导入/删除操作契约测试。现场运行V2无需再次删除文件或冷重启；输出 `FACTORY_MATCHES_INSPECTED` 后再据真实LTE/NTP/MQTT阶段决定修复方向。该调整只让诊断取得证据，不改变独立冷启动未验收的结论。

V2源码编译、21项相关测试及diff检查通过。尚未在这台真机执行，未改动线上服务、应用包或设备启动文件；下一步需要现场运行V2返回阶段输出，而不是重复移除factory。

## V2真机日志：平台可手动加载，诊断的字符串API不兼容

用户返回 `FACTORY_PRESENT True`、`FACTORY_BACKUP_VALID True`、`FACTORY_MATCHES_INSPECTED True`：重现的根目录factory与已核验原件相同，备份完整，但恢复者仍未确认。平台A槽1.1.0校验与导入通过，`RUNTIME_BUILD_OK LTE`、`LTE_ACTIVE_OK`、`NETWORK_STATE ('STARTING', False, False, None, None)`、`APPLICATION_START_OK`均出现；这证明手动诊断可启动已装应用并进入LTE激活阶段，不证明独立冷启或LTE联网成功。

随后 `scripts/ed1_v2_runtime_trace.py` 的 `safe_code(app.last_error)` 在诊断打印环节触发 `AttributeError: 'str' object has no attribute 'isalnum'`。这是诊断脚本使用CPython字符串分类方法造成的MicroPython兼容性错误，不是此日志已证实的采集应用、LTE或MQTT失败；实际网络还处于STARTING，原prepare周期尚未等到后续步骤。日志末尾 `TRACE_DONE_STARTUP_FILES_UNCHANGED True` 确认本次启动文件及身份/厂家备份摘要保持不变。

诊断V3将safe_code改为有界ASCII字符区间比较，不依赖isalnum/isalpha/isdigit/isascii，不增加任何设备文件修改。新增受限字符串回归、ASCII/长度/Unicode/控制字符校验及模拟STARTING→NETWORK_RETRY非空last_error→联网成功的完整运行测试，避免只测last_error=None而漏掉真机错误打印路径。其余槽校验、网络/TLS、应用正常同步/采样、清理和文件保护逻辑保持不变；现场仍需再次运行V3约两分钟获取实际LTE/NTP/MQTT阶段，不能将本次手动启动当作自动运行验收。

V3编译、32项本地相关测试及diff检查通过；只更新现场诊断源码、测试和本记录，没有部署或修改盒子应用/启动规则。

## V3真机日志：LTE/NTP通过，MQTT失败且服务器凭据已轮换

用户完整两分钟日志显示LTE激活成功，约30秒后connect_unb返回True，NTP成功将时间校正为UTC `2026-10-04 04:54:56`，原Runtime状态为READY、network_connected=True。MQTT七次连接均失败，配置版本None、NETWORK_RETRY；没有取得CONNACK成功、配置ACK或入库证据。wifi_runtime.Client会将MQTTException/AssertionError/ValueError/IndexError统一转换为 `OSError('MQTT protocol/authentication error')`，MicroPython不支持exception chaining，诊断没有原始CONNACK；不能单靠此日志认定是证书或密码错误。

UTC04:57:55云端复核仍为旧hello UTC01:37:06、配置1/NULL WAITING_DEVICE、无ACK。进一步查到本设备首次安装会话已READY且记录凭据版本1，但当前MQTT身份为版本2、ACTIVE/SYNCED、DEVICE，未过期。轮换请求在UTC `2026-10-04 01:37:22.955528` 创建、01:37:26.048484应用；最后hello恰在轮换之前。Broker目标客户端存在、未禁用，client_id与数据库一致，角色存在。没有因为READY旧会话TTL而撤销新版身份。

对该单一目标做两次顺序、TLS验证开启、MQTTv311登录检查，复用现有受限身份及其已批准的两版私有vault凭据，不输出秘密、不发布、不订阅、不新增账号、不修改密码/ACL：初始ENROLL凭据被Broker拒绝（Paho V2转换后的CONNACK原因135，Not authorized），当前ROTATE凭据CONNACK 0成功。这里的135是Paho ReasonCode映射，不是声称MQTT3.1.1原始一字节返回值135。验证后断开本次诊断会话；用户两分钟诊断已结束，不与另一个持续采集客户端并发测试。

因此服务器当前身份可登录、旧密码已失效；盒子可能仍保留初次安装的密码，**尚待设备端摘要确认**。此轮不再修改采集应用或启动文件，也不恢复旧密码/撤销新版身份。下一步只读导入现有device_config，计算MQTT_PASSWORD的SHA256并与服务器保留的两版摘要比较，禁止把密码、私有配置全文或控制密钥发到聊天。确认版本后再通过受控本地维护交付已批准的当前凭据，保留NODE_ID、控制key、配置状态和队列；当前程序没有自动远程更换私有MQTT_PASSWORD的实现，不能把修改采样配置当作密码更新。MQTT恢复和独立冷启仍是两项独立待验收。
