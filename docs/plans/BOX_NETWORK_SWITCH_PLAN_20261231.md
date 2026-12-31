# 盒子联网方式（4G / WiFi 主备）开发计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ED2 盒子能在后台填 4G、WiFi 两套联网信息，一个主用一个备用；盒子自己取设置、先试后用，主用断了自动换到备用。

**Architecture:** 盒子端新增两个只打进 ED2 包的文件（`net_link.py` 管两种网怎么连，`net_switch.py` 管存设置、试、换、报）；共用文件只加一行。平台端照“相机取拍照计划”的路：盒子每 10 分钟用签名的 HTTPS 请求报状态、取设置，由收图服务（`huahai-camera-intake`）处理。WiFi 密码在浏览器里用公钥加密，私钥只在收图服务手里。

**Tech Stack:** MicroPython（盒子）、FastAPI + PostgreSQL（`src/huahai_iot_farm`、`sql/baseline/next`）、React + TypeScript（`admin-web`）、`cryptography`（线上环境已有，不改依赖文件；收图服务解密、农事接口读公钥都用它）。

**Spec:** `docs/plans/BOX_NETWORK_SWITCH_DESIGN_20261226.md`（用户 2026-12-31 批准，原话“批准，写计划”；WiFi 密码按做法甲，换到备用网不主动提醒）。

**状态（2026-12-31）：** Task 1–16 的代码已写完并提交；Task 16 的审查修改、整分支检查和终审（Task 17）进行中。未推送、未上线，没装到任何盒子。下面各任务保留开工时的写法，后来改了的已在原处改对。

**档位：L2**（动 `firmware/`、`sql/`、`deploy/`、依赖、网关直连接口）。代码基线 main `7f55a736`。

## 给用户看的摘要

**做完你会看到**

- 盒子页“设置”里多一行“联网方式”，点“改”能选主用、备用，填 4G 接入点、WiFi 名称和密码。
- 保存后这一行显示进度：等盒子来取 → 盒子正在试 → 已换好；没换成会写原因，盒子自己退回原来的网。
- 主用断 5 分钟自动换备用，这一行和“记录”里都看得到。
- 插 USB 改 WiFi 的窗口换成同一张表单，能当场写 4G 设置；盒子程序太旧时，网页顺带把新程序装上，不用 Thonny。

**这次不做**

- “加盒子”向导不改：新盒子仍先用 WiFi 装好，再到盒子页改成 4G。现场没有 WiFi 时，新盒子先用手机热点装。用户 2026-12-31 同意平台上线后接着做“安装时直接选 4G”，另开分支。
- 不改 ED1 盒子，不做流量统计，不发提醒消息。
- 不做“先拍照存卡、再关网口上传”的分段做法：2026-12-31 实测 4G 和相机网口能同时用。

**改哪些数据库**：只新增，不改旧表旧数据。迁移 `157`：3 张新表、12 个新函数（6 个给服务用，6 个内部用）；迁移 `158`：2 个新函数（取程序文件、离线时顶掉卡住的升级）。回退脚本删掉它们；发布前照常整库备份。

**改不改 nginx 和服务配置**：改。两层 nginx 各加 1 条给盒子的地址，农事接口放行表加 2 行；收图服务和农事接口各加 1 个环境变量（钥匙文件位置）；生成 1 对钥匙。加密库线上已经装着（2026-12-31 只读核对），不用装新依赖。

**怎么发布**：备份 → 迁移 157、158 → 生成钥匙、改环境变量 → 两层 nginx → 后端 → 网页 → 验收。平台先上线，旧盒子不受影响。之后登记并安装盒子程序 2.5.0-ed2，**这一步单独问你**。

**怎么退回**：平台代码退回上一版；要退数据库时先处理在路上的设置，再跑回退脚本。盒子程序在线时可在后台退回上一版；退回后盒子只认装机时的 WiFi，现场没有那个 WiFi 就会离线，要开手机热点才能再连上。

**和方案不同的小地方（都是更稳妥的做法）**

1. WiFi 密码在浏览器里就加密，后台服务全程看不到明文（方案写的是后台收到后马上加密）。
2. 盒子“报状态”和“取设置”合成一个地址，一次来回。
3. 用 4G 时也查和相机网口的网段冲突：实测 4G 模块自己占着 `192.168.0.x`。
4. “20 分钟连不上平台就退回旧程序”只在新程序第一次连上平台之前生效，以后平时断网不会触发；还有网没试过时先试完，最长等到 40 分钟。

开发中又改了一些，全部列在设计稿 9.1。

## Global Constraints

- 仓库公开：不写凭据、真实姓名、公司名、设备编号、内网地址、WiFi 名称。示例一律用“示例果园”、`test-node-01`、`192.168.50.x`。
- WiFi 密码明文不得出现在：数据库、日志、审计记录、命令回执（`farm.command_receipts`）、接口返回、浏览器存储。盒子上只存在 `/network_settings.json`。相机密码照旧不进平台。
- ED1 的包不能超 131,072 字节（现在只剩 207 字节）。共用文件 `application.py`、`network_runtime.py`、`control_runtime.py` 只允许 Task 7 那一行改动。
- ED2 的包上限 262,144 字节（写死在现场盒子的根文件里，远程改不了），现在 203,468。本计划新增和改动的 ED2 代码压缩后合计不超过 50,000 字节，做完至少留 6,000 字节。
- 盒子上每一步最多做一次会卡住的厂家调用；换网、试网都有时限。
- 界面中文，少放次要标签和说明。页面只按盒子报上来的状态显示“已换好”。
- 测试只测主流程和权限安全；需要数据库的测试合并前必须真跑过，不能用跳过顶替。
- 新文档登记到 `docs/README.md`；发布记入 `docs/operations/deploy-history.md` 和 `docs/DEPLOYMENT.md` 新章节。
- 执行方式：子代理驱动，Opus medium 写、Opus high 逐任务审，不冲突的任务并行；整分支终审 Opus xhigh；L2 另做安全审查，最多 3 轮。

## Review Focus

每条的测试已加到对应任务里。

1. 盒子连续开机超过 6 天，毫秒计数回绕后，1 小时、6 小时这些定时器不能乱跳（Task 3）。
2. 设置文件写到一半断电：文件为空、只剩临时文件、内容不是 JSON，开机都要走退路而不是起不来（Task 2）。
3. 平台回复被截断、不是 JSON、回执签名不对：一律不算“通”，不转正（Task 4）。
4. 盒子正在取第 N 版时后台又存了第 N+1 版：不会把旧密码配到新 WiFi 名称上，旧版的结果不会把新版标成已换好（Task 9）。
5. WiFi 名称是中文、带空格、正好 32 字节；密码留空且名称变了：前后端和盒子的处理一致（Task 2、12、14）。

## 接口约定（各任务共用，改动须同步所有任务）

**盒子 → 平台**：`POST /api/iot/control/v1/devices/{node}/network-settings`，签名、请求头、钥匙和 `camera-plan` 完全相同（`camera_uplink.Uplink._signed`）。

请求体（不超过 2 KB）：

```json
{"schema":"HH-NETWORK-REPORT-v1",
 "active_version":3, "trying_version":null,
 "rejected":{"version":4,"reason":"WIFI_AUTH_FAILED"},
 "link":"LTE", "role":"PRIMARY", "signal":23,
 "wifi_ssid_hex":"e7a4bae4be8b", "backup_ok":true, "backup_reason":null,
 "switch_count":7,
 "last_switch":{"at":1798700000,"reason":"PRIMARY_DOWN","from":"LTE","to":"WIFI"},
 "blocked":null, "override":null}
```

- `active_version`：没有设置文件时为 0。`role`：`PRIMARY` / `BACKUP` / `FALLBACK`（在用退路）/ `LEGACY`（没有设置文件，照 `/device_config.py`）。
- `signal`：4G 是 csq（0–31），WiFi 是 rssi（负数）。`wifi_ssid_hex`：盒子里存着密码的那个 WiFi。
- `last_switch.at`：盒子时钟可信时的 Unix 秒，否则 `null`。`blocked`：`CREDENTIAL_PENDING` / `APP_TRIAL` / `null`。`override`：`DEVICE_CONFIG` / `null`。
- `rejected`、`trying_version`、`last_switch` 没有就是 `null`。

回复 200：

```json
{"ack":"<64 位 hex>", "desired_version":4,
 "settings":"{\"schema\":\"HH-NETWORK-SETTINGS-v1\",\"version\":4,\"primary\":\"LTE\",\"backup\":true,\"lte\":{\"apn\":\"\"},\"wifi\":{\"ssid_hex\":\"e7a4bae4be8b\",\"password_enc\":\"<128 位 hex>\"}}"}
```

- `settings` 是一段 JSON **文本**（字符串），没有就是 `null`。盒子先核对 `ack`，对了才解析，两端不用管序列化是否一致。

- `ack` = HMAC-SHA256(盒子的收图钥匙, `"HH-NETWORK-ACK-v2\n" + node + "\n" + 本次请求的 nonce + "\n" + str(desired_version) + "\n" + sha256(settings 文本的 UTF-8，null 按空串) 的小写 hex`)，小写 hex。没有设置时 `desired_version` 为 0。对不上就当没联系上平台，不算“设置不对”，也不转正。
- `settings` 只在这些都成立时给，否则 `null`：`desired.version > active_version`、不等于 `rejected.version`、状态是 `PENDING` 或 `FETCHED`、来源不是 USB、`blocked` 为空。
- `wifi` 在不用 WiFi 时为 `null`；`wifi.password_enc` 为 `null` 表示沿用盒子里存的。
- `wifi.password_enc`：密码的 UTF-8 用 `\0` 补到 64 字节，和两块 HMAC-SHA256(收图钥匙, `"HH-NETWORK-PASSWORD-v1\n" + node + "\n" + 本次请求的 nonce + "\n" + str(version) + "\n" + 块号`)（块号 0、1）连起来逐字节异或，小写 hex。边缘到中继那一段是 http，返回里不能有明文密码。
- 两端用同一组固定向量：`tests/farm/test_network_secret.py`、`tests/test_ed2_net_switch_exchange.py`。
- 错误回 `{"error":{"reason_code"}}`，沿用收图服务的写法；新错误码要加进 `camera_intake_app.py` 的 `_STATUS`。

**后台 → 平台**（农事接口，`collection_api.py`）：

- `PUT /api/iot/farm/v1/organizations/{org}/collection/gateways/{gateway_id}/network-settings`
  请求体 `{client_command_id, primary, backup, lte_apn, wifi_ssid, wifi_password_sealed, keep_wifi_password, via}`。
  `primary`：`"LTE"|"WIFI"`；`via`：`"REMOTE"|"USB"`；`wifi_password_sealed`：base64，解开后正好 384 字节，或 `null`。
- `POST .../network-settings/retries`，请求体 `{client_command_id}`。
- 两个都返回下面的 `network` 对象。权限：农事动作 `deploy`，并且 `farm.device_replacement_allowed()` 为真（即有“加盒子”权限）。

**盒子页数据**：`GET .../device-board/{gateway_id}` 的 `settings.network`：

```json
{"support":"READY", "seal_key":"<SPKI base64 或 null>",
 "desired":{"version":4,"primary":"LTE","backup":true,"lte_apn":"","wifi_ssid_hex":"e7a4bae4be8b",
            "via":"REMOTE","status":"FETCHED","reason_code":null,"can_retry":false,
            "updated_at":"2026-12-31T04:00:00Z","updated_by_name":"示例管理员"},
 "reported":{"at":"2026-12-31T04:10:00Z","link":"LTE","role":"PRIMARY","active_version":3,"signal":23,
             "wifi_ssid_hex":"e7a4bae4be8b","backup_ok":true,"backup_reason":null,
             "last_switch":null,"blocked":null}}
```

- `support`：`READY` 或 `UNSUPPORTED`。`READY` 要三样都有：型号是 ED2-V1、盒子最新 hello 的能力里有 `network_switch_v1`、平台收到过这台盒子的联网报告（说明钥匙和地址都通）。
- `status`：`PENDING` / `FETCHED` / `APPLIED` / `FAILED` / `EXPIRED` / `OVERRIDDEN`。`desired`、`reported` 没有就是 `null`。

**原因码**（盒子和平台共用）：`WIFI_NOT_FOUND`、`WIFI_AUTH_FAILED`、`WIFI_FAILED`、`WIFI_PASSWORD_MISSING`、`LTE_NO_SIM`、`LTE_NO_SIGNAL`、`LTE_CONNECT_FAILED`、`PLATFORM_UNREACHABLE`、`SETTINGS_INVALID`、`POWER_LOST`、`LAN_SUBNET_CLASH`、`PASSWORD_UNREADABLE`（只由平台写）。换网原因：`PRIMARY_DOWN`、`PRIMARY_BACK`、`BOTH_DOWN`、`LAST_RESORT`、`SETTINGS_APPLIED`、`DEVICE_CONFIG_CHANGED`。

**密码加密**：RSA-3072，RSA-OAEP，哈希和 MGF1 都用 SHA-256，label = `"HH-NETWORK-SETTINGS-v1\n" + gateway_id（小写带连字符）`。浏览器用 WebCrypto 加密，收图服务用 `cryptography` 解密。

**盒子上的时间常数**（`net_switch.py` 顶部，名字和数值照此）：

| 常数 | 值 | 用途 |
|---|---|---|
| `POLL_MS` | 10 分钟 | 平时多久报一次 |
| `PROBE_MS` | 60 秒 | 消息通道断着时多久探一次平台 |
| `DOWN_SWITCH_MS` | 5 分钟 | 连不上平台多久换备用 |
| `TRY_LIMIT_MS` | 5 分钟 | 每种网最多试多久 |
| `TRIAL_REPORT_RETRY_MS` | 15 秒 | 试新设置时多久重报一次 |
| `PRIMARY_RETRY_MS` | 1 小时 | 在用备用时多久试一次主用 |
| `FLAP_WINDOW_MS` / `PRIMARY_RETRY_FLAP_MS` | 30 分钟 / 6 小时 | 换回主用后很快又断，下次隔多久再试 |
| `BOTH_DOWN_ROTATE_MS` | 5 分钟 | 两个都不通时多久轮换 |
| `LAST_RESORT_MS` | 30 分钟 | 连不上平台多久走退路 |
| `APP_PROBATION_MS` / `APP_PROBATION_MAX_MS` | 20 分钟 / 40 分钟 | 新程序多久没连上平台就退回；还有网没试过时最多等到后一个 |

## 文件结构

| 文件 | 负责什么 |
|---|---|
| `firmware/ed1_v2/net_link.py`（新） | `WifiLink`、`LteLink`：一步一步把网连上、报信号、给相机网口提供地址信息 |
| `firmware/ed1_v2/net_switch.py`（新） | 设置文件读写和校验；试新设置、转正、退回；自动换网；向平台报状态；新程序观察期 |
| `firmware/ed1_v2/camera_hw.py`、`camera_worker.py`、`camera_uplink.py` | 相机网口改成跟“现在用的网”；`Uplink` 加一个请求 |
| `firmware/ed1_v2/multi_bus.py`、`application.py`、`main.py` | 接入点；`application.py` 只加一行 |
| `sql/baseline/next/157_gateway_network_settings.sql` + `rollback/157_gateway_network_settings_down.sql` | 表和函数 |
| `src/huahai_iot_farm/network_secret.py`（新） | 解密 WiFi 密码、算回执签名 |
| `src/huahai_iot_farm/network_settings.py`（新） | 后台保存、再试一次、盒子页的 `network` 对象 |
| `src/huahai_iot_farm/camera_intake_app.py`、`camera_intake_repository.py` | 盒子直连的新地址、每小时清理过期密码 |
| `admin-web/src/boxNetwork.ts`、`networkSeal.ts`（新）、`devices/dialogs/BoxNetwork.tsx`（新） | 表单校验和文案、浏览器加密、弹窗 |

---

## 第一部分：盒子程序

Task 1–5 依次做（都改 `net_switch.py` 或依赖前一个）；Task 6 在 Task 1 之后可和 Task 2–5 并行；Task 7、8 最后。测试都用 `tests/box_fakes.py`，跑法 `uv run pytest tests/<文件> -q`。

### Task 1：两种网怎么连（`net_link.py`）

**Files:**
- Create: `firmware/ed1_v2/net_link.py`
- Modify: `tests/box_fakes.py`（加 `Lte`、`Route`、`Pin` 假件；`Wlan` 支持 `status()`、`ifconfig()`、`scan` 可配置）
- Test: `tests/test_ed2_net_link.py`

**Interfaces（Produces）：**

```python
WIFI, LTE = "WIFI", "LTE"
UP, WAIT = "UP", "WAIT"
PUBLIC_DNS = "223.5.5.5"

class WifiLink:
    kind = WIFI
    def __init__(self, network, clock, wlan): ...
    def start(self, settings): ...   # {"ssid": str, "password": str}；只发起，不等
    def poll(self) -> str: ...       # UP / WAIT / WIFI_NOT_FOUND / WIFI_AUTH_FAILED / WIFI_FAILED
    def stop(self): ...              # disconnect 并 active(False)
    def info(self): ...              # 连着且地址、DNS 都不是 0.0.0.0 时回 ifconfig() 四元组，否则 None
    def lan_dns(self): ...           # info()[3] 或 None
    def signal(self): ...            # wlan.status("rssi")，读不到回 None
    iface                            # 给 network.route.set_default 用的对象

class LteLink:                       # 同样的 6 个方法和 iface；kind = LTE
    def __init__(self, network, machine, clock): ...
    def start(self, settings): ...   # {"apn": str}
    def poll(self) -> str: ...       # UP / WAIT / LTE_NO_SIM / LTE_NO_SIGNAL / LTE_CONNECT_FAILED
    def lan_dns(self): ...           # 固定 PUBLIC_DNS
    def signal(self): ...            # csq，0 或 99 回 None
```

4G 的步骤照 2026-12-31 实测通过的顺序，数值不能改：3 号脚拉高；48 号脚低→高 1000 毫秒→低；等 2000 毫秒；`network.LTE()` 只建一次；`active(True)`；等 1000 毫秒；有接入点才 `apn()`；`iccid()` 10 秒内读不到算 `LTE_NO_SIM`；等 `0 < csq() < 99` 最多 40 秒，否则 `LTE_NO_SIGNAL`；`connect_unb()`；`isconnected() is True or status() == 6` 算连上，最多等 20 秒；没连上就 `active(False)`、等 3 秒、整轮重来，3 轮都不行回 `LTE_CONNECT_FAILED`。`stop()` 只 `active(False)`，不动 3 号脚。

WiFi：`status()` 为 201 回 `WIFI_NOT_FOUND`，202 回 `WIFI_AUTH_FAILED`；20 秒没连上回 `WIFI_FAILED`。

- [ ] **Step 1：写失败的测试**
  - `test_lte_powers_modem_in_vendor_order`：断言引脚和调用的先后顺序与上面一致。
  - `test_lte_waits_for_signal_before_connect`：csq 为 99 时不调用 `connect_unb`。
  - `test_lte_retries_three_rounds_then_fails`、`test_lte_no_sim`、`test_lte_no_signal`。
  - `test_each_poll_makes_at_most_one_blocking_call`：记录每次 `poll()` 里调用的厂家方法数。
  - `test_wifi_maps_status_codes`（201、202、超时三种）。
  - `test_info_none_until_address_ready`（两种网各一条）。
- [ ] **Step 2：跑测试确认失败**
- [ ] **Step 3：实现 `net_link.py`**
- [ ] **Step 4：跑测试确认通过；`uv run ruff check firmware/ed1_v2/net_link.py`**
- [ ] **Step 5：提交** `feat(firmware): ED2 两种联网方式的连接步骤`

### Task 2：设置文件（`net_switch.py` 的存取部分）

**Files:**
- Create: `firmware/ed1_v2/net_switch.py`
- Test: `tests/test_ed2_net_switch_store.py`

**Interfaces（Produces）：**

```python
STATE_PATH = "/network_settings.json"
STATE_SCHEMA = "HH-NETWORK-STATE-v1"
SETTINGS_SCHEMA = "HH-NETWORK-SETTINGS-v1"

def check_settings(value, saved_wifi):   # 平台给的 settings → 盒子内部格式；不合格抛 SwitchError(原因码)
    # 返回 {"version": int, "primary": "LTE"|"WIFI", "backup": bool,
    #       "lte": {"apn": str} | None, "wifi": {"ssid": str, "password": str} | None}
def legacy_settings(config): ...         # 从 /device_config.py 拼出 version 0、只用 WiFi 的设置
def config_wifi_mark(config) -> str: ... # device_config 里 WiFi 名称和密码的 sha256 hex
def load_state(path=STATE_PATH, os_module=None) -> dict: ...
def save_state(state, path=STATE_PATH, os_module=None): ...   # 写临时文件 → 同步 → 改名
```

状态文件的键固定为：`schema`、`current`、`previous`、`trying`、`rejected`（`{"version","reason"}`）、`config_mark`、`switch_count`、`last_switch`、`app_ok`。

- `check_settings`：`wifi.password` 为 `None` 时，只有 `saved_wifi` 的名称和它相同才沿用，否则 `WIFI_PASSWORD_MISSING`；主用或备用用到的那种网必须有对应的一段；名称 1–32 字节，接入点最多 100 个可见 ASCII 字符；其余一律 `SETTINGS_INVALID`。
- `load_state`：文件不存在、为空、不是 JSON、schema 或键不对，都回空状态（各键为 `None`，`switch_count` 为 0），不抛错。正式文件不在、只剩完整有效的 `.tmp` 时用 `.tmp`。读到 `trying` 不为空：已经开始试的，清掉它，写 `rejected = {"version": 那一版, "reason": "POWER_LOST"}`；还在等相机、没开始试的，开机后接着试。

- [ ] **Step 1：写失败的测试**
  - `test_missing_or_broken_file_gives_empty_state`：不存在、空文件、半截 JSON、只剩 `.tmp` 四种。
  - `test_trying_left_over_becomes_power_lost`。
  - `test_save_is_atomic`：改名前断电，旧文件原样。
  - `test_check_settings_keeps_saved_password_only_for_same_ssid`。
  - `test_check_settings_accepts_chinese_and_32_byte_ssid`、`test_check_settings_rejects_backup_without_second_link`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(firmware): ED2 联网设置文件`

### Task 3：自动换网（`net_switch.Switch` 的平时部分）

**Files:**
- Modify: `firmware/ed1_v2/net_switch.py`
- Test: `tests/test_ed2_net_switch_failover.py`

**Interfaces：**
- Consumes：Task 1 的两个 Link，Task 2 的存取函数。
- Produces：

```python
class Switch:
    def __init__(self, runtime, links, clock, state, config, app=None): ...   # links: {"WIFI": WifiLink, "LTE": LteLink}
    link          # 现在用的 Link（相机网口要用）；同时写到 runtime.link
    role          # PRIMARY / BACKUP / FALLBACK / LEGACY
    def step(self, now_ms): ...        # 每轮调用一次
    def reachable(self, now_ms): ...   # 消息通道连着，或 5 分钟内收到过签名正确的回执
    def note_contact(self, now_ms): ...  # 记一次“连上了平台”
    def busy(self) -> bool: ...        # 相机 busy()、正在试新设置、或程序槽状态是 TRIAL_READY / TRIAL_BOOT 时为真

def attach(runtime, app, machine=None) -> Switch: ...
```

`attach` 做的事：读状态和 `/device_config.py`；状态里有 `config_mark` 且和现在的不一样时，把 `current` 换成 `legacy_settings`、`config_mark` 改成现在的并存盘，记 `override = "DEVICE_CONFIG"`；把 `runtime.prepare` 换成“只对时、不碰联网”，`runtime.transport_failure` 换成空操作，`runtime.transport_success` 换成 `note_contact`。每次换网后设 `runtime.network_mode`、`runtime.lte`、`runtime.lte_phase`（4G 连上为 `"READY"`，否则 `"OFF"`），并让 `app` 立即重连：`app.retry_due_ms = app.prepare_due_ms = now`、`app.retry_delay_ms = 1000`。

换网规则照设计稿 5.3 的表和 5.2 的“最后的退路”，同一时间只开一种网，换之前先 `stop()` 旧的。没有设置文件时按 `LEGACY` 只用 WiFi，行为和现在一样。换网时更新 `app.capabilities["wifi_ssid_hex"]`：用 WiFi 时填在用的名称，用 4G 时删掉这个键。每次换网 `switch_count` 加一并存盘。

- [ ] **Step 1：写失败的测试**（用假时钟推进时间）
  - `test_legacy_box_behaves_as_before`：没有文件，只连 `/device_config.py` 的 WiFi。
  - `test_primary_down_five_minutes_switches_to_backup`；4 分 59 秒时还没换。
  - `test_retries_primary_hourly_and_returns`、`test_flap_within_30_minutes_waits_six_hours`。
  - `test_both_down_rotates_every_five_minutes_without_reboot`。
  - `test_no_backup_goes_to_last_resort_after_30_minutes`：顺序是主用 → 备用 → 上一版 → 装机 WiFi。
  - `test_does_not_retry_primary_while_busy`。
  - `test_only_one_link_active_at_a_time`。
  - `test_timers_survive_tick_wraparound`：把假时钟的毫秒计数设在回绕点前后，1 小时和 6 小时的定时器照常。
  - `test_device_config_change_overrides_current`。
  - `test_link_change_updates_runtime_and_reconnects_app`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(firmware): ED2 主用断了自动换备用`

### Task 4：向平台报状态、取设置、先试后用

**Files:**
- Modify: `firmware/ed1_v2/net_switch.py`、`firmware/ed1_v2/camera_uplink.py`
- Test: `tests/test_ed2_net_switch_exchange.py`、`tests/test_ed2_camera_uplink.py`

**Interfaces：**
- `camera_uplink.Uplink.network(self, report)`：`return self._signed("POST", "network-settings", json.dumps(report).encode())`。
- `net_switch.ack_of(key, node, nonce, version, text) -> str`：按“接口约定”算回执。
- `Switch` 自己建 `Uplink(runtime.node_id, upload_key(控制钥匙), now_ms, 自己的 nonce 函数, connector(runtime))`；nonce 函数记下最近一次的值，用来核对回执。`now_ms` 用 `application.utc_ms(runtime.clock)`，时钟没对上就跳过这次。连平台前先把默认出口指到 `self.link.iface`。
- `Switch.report(now_ms)` 组出“接口约定”的请求体。

过程（照设计稿 5.2）：

1. 平时每 `POLL_MS` 报一次；消息通道断着时每 `PROBE_MS` 报一次。回执签名对才算数，并调用 `note_contact`。
2. 回复里有 `settings`：`blocked` 不为空就不收；`check_settings` 不过就记 `rejected`；通过就存成 `trying` 并存盘。相机 `busy()` 时先等，做完再开始试。
   试的这段时间不让消息通道连接（把 `runtime.mqtt_factory` 临时换成直接抛 `OSError`，试完换回并让 `app` 立即重连），这样试的时候收不到换凭据、升级程序的指令；读数照常存在盒子里，试完补传。
3. 主用、备用里已经在用的那种不重复试；另一种是备用时先试它，记 `backup_ok`、`backup_reason`，试完关掉。
4. 换到新主用，最多 `TRY_LIMIT_MS`；连上后每 `TRIAL_REPORT_RETRY_MS` 报一次 `trying_version`，收到签名正确的回执才转正：`previous = current`、`current = trying`、`trying = None`、`config_mark` 记成现在的、存盘，随即再报一次。
5. 没成：`trying = None`、`rejected = {version, reason}`、存盘，回到原来的网，连上后报出去。连上了网但等不到回执，原因是 `PLATFORM_UNREACHABLE`。
6. `blocked`：`runtime.credential_store` 的 `selected_pending` 或 `use_previous` 为真时是 `CREDENTIAL_PENDING`；`app.app_slots.state()["status"]` 是 `TRIAL_READY` 或 `TRIAL_BOOT` 时是 `APP_TRIAL`。

- [ ] **Step 1：写失败的测试**
  - `test_uplink_network_signs_post_like_other_requests`。
  - `test_commit_only_after_signed_ack_on_new_link`。
  - `test_bad_ack_truncated_or_non_json_reply_never_commits`（三种回复各一条）。
  - `test_wrong_wifi_password_reverts_and_reports_reason`。
  - `test_backup_failure_still_commits_primary_and_reports_backup_reason`。
  - `test_rejected_version_is_not_fetched_again`。
  - `test_no_settings_accepted_while_blocked`。
  - `test_mqtt_held_during_trial_and_resumed_after`：试的时候 `mqtt_factory` 抛错，转正或退回后恢复并立即重连。
  - `test_trial_waits_for_camera_to_finish`。
  - `test_report_never_contains_password`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(firmware): ED2 取联网设置，先试后用`

### Task 5：新程序连不上平台就退回

**Files:**
- Modify: `firmware/ed1_v2/net_switch.py`
- Test: `tests/test_ed2_net_switch_probation.py`

`Switch` 启动时读 `app.app_slots.state()`：`active_package_sha256` 和状态文件的 `app_ok` 不同、并且 `previous_slot` 不为空，就进入观察期。观察期内第一次 `note_contact`：把 `app_ok` 记成现在的指纹并存盘，观察期结束。满 `APP_PROBATION_MS` 还没有：还有网没试过就先都试一遍（最长到 `APP_PROBATION_MAX_MS`），等状态不是试运行后调用 `multi_bus` 调度器的 `roll_back()`：状态写成 `ROLLED_BACK` 再重启，旧程序会告诉平台这一版已退回，平台不再重发。不用 `AppSlots.rollback()`，它看不出新版失败过。没有 `previous_slot`（USB 新装的盒子）不观察。

- [ ] **Step 1：写失败的测试**
  - `test_new_app_without_contact_rolls_back_after_20_minutes`：断言调用了 `roll_back()`。
  - `test_contact_ends_probation_and_persists`：之后断网 1 小时也不退回。
  - `test_no_previous_slot_never_rolls_back`。
  - `test_power_cycle_during_probation_restarts_timer`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(firmware): ED2 新程序连不上平台自动退回`

### Task 6：相机网口跟着现在用的网

**Files:**
- Modify: `firmware/ed1_v2/camera_hw.py`（`Lan.open`、`keep_wifi_default`、`check_subnet`、`_wifi_config`、`_same_subnet`）
- Modify: `firmware/ed1_v2/camera_worker.py`（407、634、643、648、668 行的调用；新增 `busy()`）
- Test: `tests/test_ed2_camera_hw.py`、`tests/test_ed2_camera_worker.py`

**Interfaces：**
- `Lan.open(link)`、`Lan.keep_default(link)`（原 `keep_wifi_default`）、`Lan.check_subnet(link)`：`link` 是 Task 1 的 Link。地址取 `link.info()`，网口的域名服务器取 `link.lan_dns()`，默认出口指到 `link.iface`。两种网都查网段冲突。
- 链路没连上时：WiFi 仍回 `"WIFI_DOWN"`，4G 回 `"LTE_DOWN"`。先 `grep -rn WIFI_DOWN src admin-web/src firmware`，凡是把它换成文字或做判断的地方，都补上 `LTE_DOWN`。
- `camera_worker` 里 `self.runtime.wlan` 改成 `self._link()`：有 `runtime.link` 就用它，没有就用 `net_link.WifiLink(runtime.network, runtime.clock, runtime.wlan)` 包一层（没有 `net_switch` 时行为不变）。
- `CameraWorker.busy() -> bool`：不在 `IDLE`、有照片正在传、或调球机会话进行中时为真。

- [ ] **Step 1：写失败的测试**
  - `test_lan_opens_on_lte_with_public_dns`：域名服务器是 `223.5.5.5`，默认出口是 4G。
  - `test_lan_clash_with_lte_subnet`：网口地址落在 4G 模块的网段时回 `LAN_SUBNET_CLASH`。
  - `test_keep_default_follows_link_change`：换网后再调一次，出口指到新的网。
  - `test_worker_without_net_switch_still_uses_wifi`：现有 WiFi 的测试原样通过。
  - `test_busy_true_while_shooting_uploading_or_ptz`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**（现有相机测试全部照跑）
- [ ] **Step 5：提交** `feat(firmware): ED2 相机网口跟着在用的网`

### Task 7：接进主程序、打包、量体积

**Files:**
- Modify: `firmware/ed1_v2/multi_bus.py`、`firmware/ed1_v2/application.py`（只加一行）、`firmware/ed1_v2/main.py`
- Modify: `scripts/build_ed1_v2_bundle.py`（`MODEL_FILES["ED2-V1"]` 加 `"net_link.py"`、`"net_switch.py"`）
- Test: `tests/test_ed2_multi_bus.py`、`tests/test_ed2_application.py`、`tests/test_ed1_v2_bundle.py`

- `application.py` 的 `run()` 里，`app = Application(...)` 之后加一行：`if multi_port: scheduler.app = app`。这是共用文件唯一的改动。
- `multi_bus.SerialGroup`：加 `self.app = None`、`self.net = None`、`self.net_error = None`。`step()` 读完探头后、相机那一步之前调用 `_net_step(now_ms)`：`self.app` 有了且还没建过，就 `import net_switch`、`self.net = net_switch.attach(self._runtime, self.app)`、`self.app.capabilities["network_switch_v1"] = True`；之后每轮 `self.net.step(now_ms)`。出任何错只记在 `net_error`，不往外抛，不影响读探头。接入失败每 5 分钟再试；3 次还不行，没连上过平台的新程序退回，其余隔 1 小时以上重启；没有联网设置、或只用装机 WiFi 的盒子只重试。
- `main.py` 的 `_clear_slot_module_cache` 名单加 `"net_link"`、`"net_switch"`（根文件，只对以后新装的盒子生效）。
- 核对身份号：`grep -n device_uid firmware/ed1_v2/*.py`，确认只在开机时读一次；用测试钉住“WiFi 关着、在用 4G 时凭据和 hello 照常”。

- [ ] **Step 1：写失败的测试**
  - `test_serial_group_attaches_net_switch_once_app_is_set`、`test_net_switch_error_does_not_stop_sensors`。
  - `test_ed2_hello_carries_network_switch_v1_and_live_wifi_name`：用 4G 时 hello 里没有 `wifi_ssid_hex`。
  - `test_identity_unchanged_while_on_lte`。
  - `tests/test_ed1_v2_bundle.py`：ED2 文件名单加两个文件；ED1 的包 ≤ 131,072；ED2 的包 ≤ 256,144（留 6,000）；`test_ed1_bundle_grows_by_one_line_only`：ED1 包里只有 `application.py` 变了。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：打两个候选包量体积**，数字记进 PR：
  `uv run python scripts/build_ed1_v2_bundle.py <空目录> --version 2.5.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py`；ED1 的包照 `tests/test_ed1_v2_bundle.py` 里的参数打。超了就先压 `net_switch.py`，不动共用文件。
- [ ] **Step 6：提交** `feat(firmware): ED2 接入联网切换，程序 2.5.0-ed2`

### Task 8：整台盒子的模拟

**Files:**
- Test: `tests/test_box_network_switch.py`（用 `box_fakes.Box` 跑完整主程序，平台那头用假的收图服务按“接口约定”应答）

- [ ] **Step 1：写测试并跑通**，每条都断言“读数没丢、身份没变”：
  - `test_wifi_to_lte_change_keeps_readings_and_photos`。
  - `test_wrong_password_falls_back_and_reports`。
  - `test_power_cut_mid_trial_boots_on_old_settings`。
  - `test_router_off_switches_to_lte_then_back`。
  - `test_both_links_down_then_last_resort`。
  - `test_lte_only_site_without_wifi`：主用 4G、没填备用、现场没有 WiFi，开机直接走 4G。
- [ ] **Step 2：全部盒子测试跑一遍**：`uv run pytest tests/test_ed2_*.py tests/test_box_*.py tests/test_ed1_v2_*.py -q`，分成三组并行跑。
- [ ] **Step 3：提交** `test(firmware): 整台盒子换网的模拟`

---

## 第二部分：平台

Task 9、10 可并行；Task 11、12 在它们之后，互相不冲突可并行；Task 13 最后。

### Task 9：数据库（迁移 157）

**Files:**
- Create: `sql/baseline/next/157_gateway_network_settings.sql`、`sql/baseline/next/rollback/157_gateway_network_settings_down.sql`
- Test: `tests/farm/test_gateway_network_settings_157_postgres.py`（照 `tests/farm/test_camera_small_fixes_150_postgres.py` 的 `run_file` 写法）

文件骨架、超时、前置检查照 `150_camera_small_fixes.sql`。三张表都 `REVOKE ALL FROM PUBLIC`，不给任何运行角色直接读写，只通过下面的函数：

| 对象 | 内容 |
|---|---|
| `farm.gateway_network_settings` | 一台盒子一行：`gateway_id`（主键）、`organization_id`、`version`、`primary_link`、`backup`、`lte_apn`、`wifi_ssid_hex`、`wifi_password_sealed bytea`、`sealed_at`、`via`、`status`、`reason_code`、`updated_by`、`updated_at`、`fetched_at`、`settled_at`；各枚举列加 CHECK |
| `farm.gateway_network_reports` | 一台盒子一行：`gateway_id`、`reported_at`、`report jsonb`、`switch_count` |
| `farm.gateway_network_events` | `event_id`、`gateway_id`、`organization_id`、`at`、`kind`（`SAVED` / `APPLIED` / `FAILED` / `SWITCHED` / `EXPIRED`）、`detail jsonb`、`actor_id`；索引 `(gateway_id, at DESC)` |

函数都是 `SECURITY DEFINER`、`SET search_path TO 'pg_catalog', 'pg_temp'`，属主和授权照 149、150 的写法：

| 函数 | 给谁 | 做什么 |
|---|---|---|
| `farm._gateway_network_enter(p_node text, p_nonce text, OUT gateway_id uuid, OUT organization_id uuid)` | 内部 | 照 `farm._camera_intake_enter`，但不要求盒子有相机；和它共用随机数表、共用同一个按盒子的锁 |
| `farm.gateway_network_exchange(p_node text, p_nonce text, p_report jsonb) RETURNS jsonb` | `huahai_camera_intake` | 校验并存报告；`switch_count` 变大就记一条 `SWITCHED`（每台每小时最多 6 条，超过的只更新当前状态；记的时候删掉这台 180 天以前的 `SWITCHED`，别的不删）；按报告结算（见下）；返回 `{gateway_id, desired_version, settings}`，其中密码是 `wifi_password_sealed`（base64 或 null） |
| `farm.gateway_network_unreadable(p_gateway uuid, p_version integer) RETURNS void` | `huahai_camera_intake` | 那一版还在路上就标 `FAILED` / `PASSWORD_UNREADABLE`，清掉密文 |
| `farm.gateway_network_purge() RETURNS integer` | `huahai_camera_intake` | 密文存了超过 7 天且没换好的：清密文，标 `EXPIRED`，记事件 |
| `farm.gateway_network_save(p_gateway uuid, p_primary text, p_backup boolean, p_lte_apn text, p_wifi_ssid_hex text, p_sealed bytea, p_keep_password boolean, p_via text) RETURNS jsonb` | `huahai_farm_runtime` | 核对盒子属于 `farm.company()`；版本号取“上一版加 1”和“当前 Unix 分钟数”里大的那个（退库重装后不撞号），状态 `PENDING`，顶掉旧版；记 `SAVED` 事件和操作人 |
| `farm.gateway_network_retry(p_gateway uuid) RETURNS jsonb` | `huahai_farm_runtime` | 只在 `FAILED` 且 7 天内可用：版本号同 `save` 往上走、状态 `PENDING`，密文不动 |
| `farm.gateway_network_view(p_gateway uuid) RETURNS jsonb` | `huahai_farm_runtime` | 返回“接口约定”里的 `desired`、`reported`、`support`（能力的查法照迁移 149 的 `farm.camera_ptz_box_state`），另带最近 20 条事件（`SWITCHED` 最多占 10 条）；永远不返回密文 |

结算规则（`exchange` 里）：报告的 `active_version` 等于在路上的那一版 → `APPLIED`、清密文、记事件；`rejected.version` 等于它 → `FAILED` 加原因，密文保留；`override = "DEVICE_CONFIG"` 且那一版已 `APPLIED` → `OVERRIDDEN`；给出 `settings` 时把 `PENDING` 改成 `FETCHED`。报告里的版本比在路上的小，不动状态。

`save` 的密码规则：`p_keep_password` 为真且名称没变，保留原密文（没有密文就让盒子沿用自己存的）；名称变了又没给新密文、`p_via` 不是 `USB`，报 `HUAI_REASON:WIFI_PASSWORD_REQUIRED`；`p_sealed` 不为空时必须正好 384 字节。

- [ ] **Step 1：写失败的测试**
  - `test_apply_twice_rollback_twice_apply_again`。
  - `test_exchange_marks_fetched_then_applied_and_wipes_sealed`。
  - `test_rejected_keeps_sealed_and_retry_bumps_version`。
  - `test_save_during_fetch_supersedes_old_version`：盒子随后报旧版换好，新版仍是 `PENDING`；新名称配的是新密文。
  - `test_nonce_replay_refused`、`test_gateway_without_camera_is_served`。
  - `test_purge_expires_after_seven_days`。
  - `test_runtime_roles_cannot_select_sealed_column`：用 `huahai_farm_runtime`、`huahai_camera_intake` 直接查表都被拒。
  - `test_save_refuses_other_company_gateway`。
  - `test_support_ready_needs_capability_and_a_report`。
- [ ] **Step 2–4：确认失败 → 写迁移和回退脚本 → 在本地测试库真跑通过**
- [ ] **Step 5：提交** `feat(sql): 157 盒子联网设置`

### Task 10：解密、回执签名、钥匙脚本、依赖

**Files:**
- Create: `src/huahai_iot_farm/network_secret.py`、`scripts/network_settings_keypair.py`
- Modify: `deploy/requirements-runtime.lock`（`pyproject.toml`、`uv.lock` 不改：发布脚本会拒绝，线上也已有这个库）
- Test: `tests/farm/test_network_secret.py`

**Interfaces（Produces）：**

```python
def open_sealed(private_pem: bytes, gateway_id: UUID, sealed: bytes) -> str   # 解不开抛 SealError
def seal(public_pem: bytes, gateway_id: UUID, password: str) -> bytes         # 只给测试和本机验收用
def public_spki_b64(public_pem: bytes) -> str
def ack(key: bytes, node: str, nonce: str, version: int, settings: str | None) -> str
def mask_password(key: bytes, node: str, nonce: str, version: int, password: str) -> str
```

`cryptography` 在函数里面才导入，别的服务不装它也能启动。钥匙脚本：`python scripts/network_settings_keypair.py --private <路径> --public <路径>`，生成 RSA-3072；私钥文件权限 0600；目标文件已存在就拒绝，不覆盖。锁文件用仓库现有的办法重新生成（先看 `uv.lock` 和 `deploy/requirements-runtime.lock` 上次是怎么改的）。

- [ ] **Step 1：写失败的测试**：`test_round_trip`、`test_wrong_gateway_cannot_open`（label 绑着盒子）、`test_tampered_sealed_raises`、`test_ack_matches_firmware`（同一组输入和 `net_switch.ack_of` 结果相同）、`test_keypair_script_refuses_to_overwrite`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(farm): 联网设置密码的解密和钥匙脚本`

### Task 11：盒子直连的地址（收图服务）

**Files:**
- Modify: `src/huahai_iot_farm/camera_intake_app.py`、`src/huahai_iot_farm/camera_intake_repository.py`
- Test: `tests/farm/test_network_settings_intake.py`

- 新路由 `@app.post(DEVICE_PATH + "/network-settings")`：读请求体（上限 2 KB，超了回 413）→ `authenticate` → 用 pydantic 模型校验（`extra="forbid"`，照 `_Preview`）→ `repository.network_exchange(node, nonce, report)` → 有 `wifi_password_sealed` 就 `open_sealed`；解不开、或解出来不是 8–63 个可见 ASCII 字符（和 `boxWifi.ts` 的 `wifiProblem` 同一条规则），就调 `repository.network_unreadable(...)`，这次 `settings` 给 `null` → 加上 `ack` 返回。不调用 `require_free_space()`。
- 私钥从环境变量 `HUAI_CAMERA_INTAKE_NETWORK_PRIVATE_KEY_FILE` 指的文件读，服务启动时读一次；没配置、钥匙不对或缺加密库时，带密码的设置这次给 `null`，不标失败，日志写 `SEAL_*` 原因码，修好后盒子下次来取就能拿到；别的照常。
- `lifespan` 里加每小时一次的 `repository.network_purge()`，照 `_purge_previews_forever`。
- 日志只记盒子号和原因码，不记请求体和回复。

- [ ] **Step 1：写失败的测试**
  - `test_exchange_returns_signed_settings_with_masked_password`。
  - `test_bad_signature_refused`、`test_unknown_box_403`、`test_oversized_body_413`、`test_unknown_field_refused`。
  - `test_unreadable_password_marks_failed_and_returns_no_settings`。
  - `test_password_never_logged`（抓日志断言）。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(farm): 盒子报联网状态、取设置的地址`

### Task 12：后台保存、再试一次、盒子页数据

**Files:**
- Create: `src/huahai_iot_farm/network_settings.py`
- Modify: `src/huahai_iot_farm/collection_api.py`、`src/huahai_iot_farm/permissions.py`（照 `"configuration-syncs": "transfer"` 加 `"network-settings": "deploy"`）、`src/huahai_iot_farm/device_detail.py`
- Test: `tests/farm/test_network_settings_api_postgres.py`、`tests/farm/test_collection_api_contract.py`

- 两个写接口照“接口约定”；写操作走 `tx.command(route, payload, callback)`，照 `device_replacements.py` 的 `_authorize`：`repo.authorize(tx, "deploy", write=True)`，再查 `farm.device_replacement_allowed()`，不过回 403 `SCOPE_FORBIDDEN`。盒子程序不支持时，远程保存和再试一次回 409 `NETWORK_SWITCH_UNSUPPORTED`；报废的盒子回 409 `GATEWAY_REVOKED_IMMUTABLE`。
- 请求体校验：`wifi_ssid` 1–32 字节（UTF-8），`lte_apn` 最多 100 个字符、只许字母数字和 `._-`；主用或备用用到 WiFi 时必须有名称；`wifi_password_sealed` 解 base64 后 384 字节。存库前把名称转成小写 hex。
- 公钥从环境变量 `HUAI_FARM_NETWORK_SETTINGS_PUBLIC_KEY_FILE` 读；没配置时 `seal_key` 为 `null`，带新密码的远程保存回 503 `DEPENDENCY_NOT_READY`，只改 4G 的照常。
- `device_detail.detail`：`settings["network"] = network_settings.view(tx, gateway_id)`；迁移还没执行时（函数不存在）给 `None`，不让盒子页报错。
- `_records`：把 `view` 带回的事件加进“记录”，文字例如“联网方式改为主用 4G、备用 WiFi”“主用 4G 断了，换到备用 WiFi”“没换成：密码不对”“换回主用 4G”。新 kind `NETWORK`。

- [ ] **Step 1：写失败的测试**
  - `test_save_then_view_shows_pending`、`test_retry_after_failure`。
  - `test_requires_gateway_create_permission`：没有“加盒子”权限的人 403；保险公司只读身份 403；别的公司的盒子 404。
  - `test_receipt_and_response_hold_no_plain_password`：查 `farm.command_receipts` 和返回体。
  - `test_chinese_ssid_stored_as_hex`、`test_name_changed_without_password_409`。
  - `test_box_detail_has_network_and_records`；`test_box_detail_works_before_migration`。
  - 契约表加 `("gateways/box/network-settings", "deploy")`、`("gateways/box/network-settings/retries", "deploy")`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(farm): 后台保存盒子联网方式`

### Task 13：部署文件

**Files:**
- Modify: `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`、`deploy/farm/nginx-admin-relay-farm-vhost.conf.example`（各加一条 `network-settings` 的 `location`，照 `camera-plan` 那一条，请求体上限 4k）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（加 `PUT …/collection/gateways/{id}/network-settings` 和 `POST …/network-settings/retries` 两行，照第 315 行）
- Modify: `deploy/farm/camera-intake.env.example`、`deploy/farm/farm-api.env.example`（各加一个钥匙文件变量，值用占位路径）
- Modify: `docs/DEPLOYMENT.md`（第 38 章：核对加密库、生成钥匙、环境变量、迁移 157 和 158 的备份和回退、nginx 两层、验证办法、没装相机的盒子要先跑 `scripts/camera_upload_key.py`）
- Test: `tests/admin/test_farm_deployment_assets.py`（`test_camera_intake_routes_in_both_layers` 加新地址；放行表两行各一条断言）

- [ ] **Step 1：写失败的测试 → Step 2：改文件 → Step 3：测试通过**
- [ ] **Step 4：提交** `feat(deploy): 联网设置的 nginx、环境变量和部署说明`

---

## 第三部分：后台网页

Task 14 可在“接口约定”定稿后和第二部分并行；Task 15 在 Task 14 之后。检查命令：`cd admin-web && npm run typecheck && npm test -- <文件>`，最后 `npm run build`。

### Task 14：盒子页的“联网方式”和远程改

**Files:**
- Create: `admin-web/src/boxNetwork.ts`、`admin-web/src/networkSeal.ts`、`admin-web/src/devices/dialogs/BoxNetwork.tsx`
- Modify: `admin-web/src/devices/devices.api.ts`（`BoxDetail.settings.network` 的类型；`saveNetwork`、`retryNetwork`）、`admin-web/src/devices/box/BoxCards.tsx`、`admin-web/src/devices/BoxPage.tsx`（`DIALOGS`）、`admin-web/src/test/devicesMock.ts`、`admin-web/src/devices/devices.css`
- Test: `admin-web/src/boxNetwork.test.ts`、`admin-web/src/networkSeal.test.ts`、`admin-web/src/devices/dialogs/BoxNetwork.test.tsx`、`admin-web/src/devices/BoxPage.test.tsx`

**Interfaces（Produces）：**

```ts
// boxNetwork.ts
export type NetworkForm = { primary: 'LTE' | 'WIFI'; backup: boolean; lteApn: string; wifiSsid: string; wifiPassword: string }
export function networkProblem(form: NetworkForm, savedSsidHex: string | null): string | null
export function networkLine(network: BoxNetwork, online: boolean): { main: string; sub: string | null; tone: 'ok' | 'wait' | 'bad' }
export const NETWORK_REASON: Record<string, string>
// networkSeal.ts
export async function sealPassword(spkiB64: string, gatewayId: string, password: string): Promise<string>  // base64
```

- `support` 是 `UNSUPPORTED` 或没有 `network`：这一行和“改 WiFi”窗口照现在的样子，不出现新入口。
- `READY`：一行“联网方式”，版式照设计稿 5.1。文字由 `networkLine` 给：
  - 已换好：`4G，信号好` / `WiFi：示例果园，信号一般`；有备用时副行 `备用 WiFi：示例果园`。4G 信号 ≥20 好、10–19 一般、<10 差；WiFi ≥-65 好、-66 到 -75 一般、更低为差。
  - `PENDING`：`等盒子来取（最多 10 分钟）`；盒子离线：`盒子离线，上线后才会取`；来源是 USB：`等现场用 USB 写入`。
  - `FETCHED`：`盒子正在试`。`FAILED`：`没换成，仍在用 WiFi：密码不对`，`can_retry` 时带“再试一次”。
  - `EXPIRED`：`密码已删除，请重新填写`。`OVERRIDDEN`：`现场改过 WiFi，请重新保存`。
  - 在用备用：`主用 4G 断了，正在用备用 WiFi，12:31 换的`。在用退路：`在用退路：WiFi`。备用没通：副行 `备用 WiFi 没连上：密码不对`。
- `NETWORK_REASON` 覆盖“接口约定”的全部原因码，文字用大白话（没搜到这个 WiFi、密码不对、没读到 SIM 卡、4G 没有信号、连上了网但连不上平台、试到一半断电了、和相机网口的网段冲突……）。
- 弹窗用 `DialogForm`、`Segmented`、`Checkbox`、`FormRow`、`TextField`；密码框沿用 `WifiFields` 的遮挡写法。没选中也没当备用的那种网不显示输入框。`reported.wifi_ssid_hex` 和填的名称相同时，密码框占位“已保存，不改就留空”，留空提交 `keep_wifi_password: true`。有新密码时先 `sealPassword` 再提交；`seal_key` 为空时提示“现在不能远程改 WiFi 密码，请用 USB 改”。提交用 `useCommand`；有待处理的版本时用 `useAutoRefresh` 每 10 秒刷新盒子页。权限用 `can('CHANGE_NETWORK')`：“装盒子”和“加盒子”两项都要。上次因为密码没连上的 WiFi，必须重新填密码。
- `networkProblem` 的 WiFi 规则复用 `boxWifi.ts` 的 `wifiProblem`。

- [ ] **Step 1：写失败的测试**
  - `networkSeal.test.ts`：`test_sealed_opens_with_node_crypto_using_same_label_and_hash`（用 `node:crypto` 的 `privateDecrypt`，`oaepHash: 'sha256'`、`oaepLabel`）；换一个盒子号解不开。
  - `boxNetwork.test.ts`：每种状态一条 `networkLine`；`networkProblem` 的中文名称、32 字节、名称变了没填密码。
  - `BoxNetwork.test.tsx`：只选 4G 时不显示 WiFi 输入框；提交的内容里没有明文密码；留空沿用；保存失败按原因码显示文字。
  - `BoxPage.test.tsx`：`UNSUPPORTED` 时页面和现在一样；没有 `CHANGE_WIFI` 权限时没有“改”。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过，`npm run build` 通过**
- [ ] **Step 5：提交** `feat(admin-web): 盒子页联网方式`

### Task 15：插 USB 改

**Files:**
- Modify: `admin-web/src/gatewaySerial.ts`、`admin-web/src/devices/dialogs/BoxNetwork.tsx`、`admin-web/src/test/gatewayDevice.py`（假盒子支持 4G 和新文件）
- Test: `admin-web/tests/gatewaySerial.test.ts`、`admin-web/src/devices/dialogs/BoxNetwork.test.tsx`

**Interfaces（Produces）：**

```ts
type LteResult = 'OK' | 'NO_SIM' | 'NO_SIGNAL' | 'FAILED' | 'TIMEOUT'
tryLte(apn: string): Promise<LteResult>
writeNetworkSettings(settings: { version: number; primary: 'LTE' | 'WIFI'; backup: boolean; lteApn: string; wifi: Wifi | null }): Promise<void>
```

- `tryLte` 在盒子上跑的脚本照 `net_link.LteLink` 的顺序，最后解析平台域名并连 443 端口，通了才算 `OK`。
- `writeNetworkSettings` 照 `writeCameraSettings`：主用那种网先试通（WiFi 用现成的 `tryWifi`）；在盒子上读旧的 `/network_settings.json`，把旧 `current` 放进 `previous`，新设置放进 `current`，`trying` 清空，`config_mark` 重算；写临时文件 → 盒子上核对指纹和 schema → 改名 → 重启。密码只经串口，不读回浏览器。
- 弹窗里“用 USB 改”的流程：核对插着的是不是这台盒子（沿用 `deviceBoard/BoxWifiDialog.tsx` 的 `isSameBox`、`recognize`，写法照 `BoxCamera.tsx`）→ `tryNetwork` 在盒子上试通 → `saveNetwork(..., via: 'USB')` 拿到版本号 → `writeNetworkSettings` → 重启。先试通再登记，没试通不顶掉后台上一版。盒子离线时弹窗直接给这个入口。盒子程序不支持时（`UNSUPPORTED`），只改 WiFi 仍用原来的 `rewriteWifi`；要用 4G 就先换程序，见 Task 16。

- [ ] **Step 1：写失败的测试**
  - `test_try_lte_reports_no_sim_and_ok`。
  - `test_write_network_settings_keeps_previous_and_never_echoes_password`。
  - `test_power_cut_before_rename_leaves_old_file`（用 `fault: 'power-cut-rename'`）。
  - `test_wrong_box_plugged_is_refused`。
- [ ] **Step 2–4：确认失败 → 实现 → 确认通过**
- [ ] **Step 5：提交** `feat(admin-web): 插 USB 改联网方式`

### Task 16：插 USB 给装过的 ED2 盒子换程序

用户 2026-12-31 开工时提出：不想用 Thonny，也不想开热点。Task 15 之后做。

**Files:**
- Create: `sql/baseline/next/158_sensor_app_release_files.sql` 和回退脚本；`admin-web/src/devices/dialogs/BoxProgram.tsx`
- Modify: `src/huahai_iot_admin/app_release_repository.py`、`app_release_api.py`、`permission_routes.py`、`admin-web/src/gatewaySerial.ts`、`admin-web/src/devices/dialogs/BoxNetwork.tsx`、`admin-web/src/test/gatewayDevice.py`
- Test: 对应的接口、数据库、`gatewaySerial`、弹窗测试

- 数据库加两个函数，不建表：`admin_rpc.sensor_app_release_files(p_version text) RETURNS jsonb` 返回清单原样字节和全部文件；`admin_rpc.sensor_app_deployment_replace(...)` 在盒子离线满 6 小时时顶掉卡住的上一次升级（登记升级的接口带 `replace_pending: true` 才用它），另给函数属主补一项列授权。接口用原地址加 `?files=true`，nginx 不改。内容字段不叫 `body_b64`（会被 `_redact` 删掉）。
- 权限：同时要 `gateway:create` 和 `gateway:update`，因为写之前要先登记一次升级，后台显示的版本才对得上。
- 分成 `copyProgram(release, report)`、`installProgram(release)`、`restart()` 三步：核对指纹 → 写 `/ed1/usb-app/<指纹>/`，逐个校验、可续传 → 在盒子上用它自己的 `AppSlots.install` 装进备用槽，`fetch` 从临时目录读，时限 180 秒 → 确认 `TRIAL_READY` → `machine.reset()`。构造参数从 `/device_config.py` 取，照 `main.py`。
- 写之前：核对是这台盒子；`/app_slots.py` 指纹不认识就停；已有别的待试版本就停；只清备用槽留下的临时目录，不碰在用的槽。
- 弹窗：盒子程序不支持联网切换时，“联网方式”的 USB 流程依次是：试通 → 传新程序文件 → 后台登记 → 写联网设置 → 装程序 → 只重启一次。先写设置是因为旧程序不看这个文件，新程序第一次开机就能用 4G；有新版可装时也能单独换。
- 断电：写临时文件或装到一半，旧程序照跑，重连接着做；装好后新程序起不来，盒子自己退回。
- 测试：换完状态是 `TRIAL_READY` 且身份、凭据、相机设置文件不变；写到一半断电能续；装到一半断电旧程序仍在；插错盒子拒绝；只有一项权限的人拿不到文件（403）。

---

## 第四部分：收尾、发布、现场

### Task 17：文档和整体检查

- [ ] 设计稿标题改成“用户 2026-12-31 批准”，第 9 节写上两个答复；本计划登记到 `docs/README.md`。
- [ ] 整分支检查，分组并行：`uv run pytest tests/test_ed2_*.py tests/test_box_*.py tests/test_ed1_v2_*.py -q`；`uv run pytest tests/farm -q`（要本地测试库，不能跳过）；`uv run pytest tests/admin/test_farm_deployment_assets.py -q`；`uv run ruff check .`；`cd admin-web && npm run typecheck && npm test && npm run build`。
- [ ] 整分支终审（深度 + 安全，Opus xhigh）。安全审查重点：密码有没有任何明文落点、签名和回执能不能重放或伪造、没有权限的人能不能保存、别的公司的盒子能不能被读到或改到。
- [ ] 本机验收，照 `docs/operations/acceptance.md` 五项：起完整后台，用真浏览器在盒子页保存一次带密码的设置，用脚本扮盒子取走，确认解出的密码正确、库里没有明文、页面走完“等盒子来取 → 正在试 → 已换好”；换没有权限的身份看；窄屏看这一行和弹窗的排版。
- [ ] 开 PR，写明：档位 L2、用户同意的日期和原话、两个候选包的体积、迁移回退脚本、和方案不同的小地方。

### 平台发布（照 `docs/operations/release-tiers.md` 和 `deploy-script.md`）

1. 整库备份，记下位置。
2. 执行迁移 157、158。
3. 只读核对运行环境能导入 `cryptography`，不符合就停下来，不当场装。
4. 生成钥匙：私钥放收图服务的配置目录（0600，属主是服务用户），公钥放农事接口的配置目录；两个环境变量文件各加一行。
5. 两层 nginx 加新地址和放行行，分别 `nginx -t` 后重载。
6. 发布后端、重启收图服务，再发布网页。
7. 线上验收：现有盒子页和“改 WiFi”照旧；用签名错误的请求打新地址应被拒绝；记发布记录、`docs/DEPLOYMENT.md` 和本地的部署记录。

**回退**：照 `docs/DEPLOYMENT.md` 第 38 章。只退代码可以直接退；还要退数据库时，先处理在路上的设置，再退代码，最后跑回退脚本。

### 盒子程序 2.5.0-ed2（单独问用户后才做）

1. 打包并登记 2.5.0-ed2（`scripts/register_sensor_app_release.py`），调球机的开关继续关着。
2. 现场那台盒子离线、没有 WiFi。首选：电脑插 USB，打开后台盒子页，在“联网方式”里选 4G；网页试通 4G、传程序、写设置、装程序，盒子重启后走 4G 上线。步骤见验收文档第 2 节。
3. 备选：手机开一个和盒子里存的名称、密码都相同的 2.4G 热点，上线后远程升级，再改成 4G。
4. 装之前先在一台真 ED2 上把 `BOX_NETWORK_SWITCH_ACCEPTANCE_20261231.md` 第 1 节过一遍，含中途断电。

**现场验收**（设计稿第 7 节）：改成 4G 后读数和照片正常；故意填错 WiFi 密码能自己退回并显示原因；关掉热点约 5 分钟换到 4G，再打开能换回；试到一半断电能回到原来的网；用 4G 连着平台放一天。4G 和 WiFi 互换因为现场没有 WiFi，用热点来验。
