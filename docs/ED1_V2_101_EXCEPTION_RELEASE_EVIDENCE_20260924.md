# ED1 V2 1.0.1 异常兼容修复审核证据

此文件只证明候选程序包的本地审核与既有 1.0.0 实机基线，不代表 1.0.1 已安装、启动或通过真机验收。无设备密钥、Wi-Fi/MQTT 密码、下载令牌或原始串口帧。

## 修复范围

- HaaS506-ED1 V1.0.9 的 MicroPython 1.22.0 实测 `ValueError.__init__` 不可用；原 1.0.0 在配置下载失败时，`ApplicationError` 的基类初始化再次抛 `AttributeError`，把原始原因遮蔽为 `CONFIG_REJECTED`。
- 仅修正 V2 8 个异常类：`ApplicationError`、`NetworkRuntimeError`、`ControlRuntimeError`、`ConfigStoreError`、`SchedulerError`、`AppSlotsError`、`OutboxError`、`TemplateCodecError`。不再显式调用厂商固件缺失的 `ValueError/OSError.__init__`，仍保留固定 `reason_code` 与对应字符串。没有改签名、证书、设备身份、Modbus 解码、队列确认或控制权限。
- 上述 8 个文件中，6 个属于受清单保护的应用包；`app_slots.py` 与 `config_store.py` 是稳定启动器依赖，不在本次 APP_RELEASE 应用包内，必须在后续根目录升级步骤单独核对与更新。不能把 1.0.1 应用包验收当作根目录依赖已修复。

## 已取得的真机与云端基线

- 1.0.0 A 槽、配置版本 1 在真实盒子上完成下载、SHA/签名验证、应用、持久化与 `APPLIED` ACK；云端 `accepted=true`、`advanced=true`、`sync_status=APPLIED`。
- 用户在 Thonny 执行有界 90 秒实机试验，回报 `OBSERVATION_QUEUED` 3 次、结束时 V2 队列 0；云端独立确认总共 4 条（含首次启动迭代）均 `STORED`，采样间隔约 30 秒，指标 41301 土壤温度，最新 27.8°C，质量 `SUSPECT`、未标定，版本 1 的最新值投影存在。运行报告为配置版本 1、通道 1、队列 0。
- 这些证据只覆盖 1.0.0 手动运行。根 `/main.py` 仍为现场 V1，1.0.1、无人值守冷启动、断网恢复和程序升级回退仍未验收。

## 候选构建与测试

- 1.0.1 候选：硬件 `ED1-V1`、厂商固件限定 `1.0.9`、最低启动器 `1.0.0`，6 个应用文件合计 129987 字节，未超过 128 KiB 上限。应用清单 SHA-256：`e6b4163c55563a738fd7ef38a2db55aeb7901f8e94081b1814c58f25998d9b25`。
- `tests/test_ed1_v2_exception_compat.py` 增加对 8 个异常类的回归：禁止直接调用内建错误类的 `__init__`，验证固定 reason。固件、构建、应用发布及管理 API 定向测试 **190 passed**；Ruff 对所改固件和新测试通过。
- 构建产物当前仅为本机私有临时目录中的待审核候选，尚未向云端登记、下发或安装。正式发布必须继续核对清单/单文件 SHA、上传私有仓库、operator dry-run/apply，以及实机 B 槽、回执与回退。
