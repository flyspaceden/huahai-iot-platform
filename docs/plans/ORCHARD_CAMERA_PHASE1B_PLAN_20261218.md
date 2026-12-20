# 龙眼果园摄像头 第 1B 期（盒子相机模块）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。步骤用 `- [ ]` 打勾。

**Goal:** ED2 盒子按平台的相机清单定时拍照：经网口用 digest 认证向大华相机要照片，边收边写 TF 卡、边算 sha256；经 WiFi 用和第 1 期完全相同的签名协议领上传单、传照片、上报没拍到的；断电、断网后补传不重复。整个过程拆成小步，和读探头交替进行。

**Architecture:** 相机模块是 5 个新文件，只打进 ED2 的程序包（照 `board_ed2.py`、`multi_bus.py` 的做法）。挂载点放在 ED2 专用的 `multi_bus.SerialGroup.step()` 末尾：每次读完一路探头后给相机一小段时间（≤300 毫秒）。`application.py` 只多传一个参数（`runtime`），ED1 的包几乎不变。相机密码等现场设置存在盒子上单独一个文件 `/camera_settings.json`，由后台设备页新加的“相机设置”经 USB（Web Serial）写入，平台不存不传。平台这边第 1 期已上线，本期**不改平台**。

**Tech Stack:** MicroPython 1.30（ED2 实物固件 V0.1.1）；主机测试用 Python 3.11 + pytest（假的 socket、网口、引脚、TF 卡）；admin-web（React 19 + Vite + Vitest + Web Serial）。不加新依赖。

**Spec:** `docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md`（用户 2026-12-10 批准）。本期实现其 §5.2 的盒子部分（拍照、存卡、上传；**不含** §5.4 夜间闯入轮询）、§5.9 盒子取相机清单、§5.12 的“盒子程序”“装机网页”“其他设计稿”三行、§5.13 第 0 步里还没在实物上验过的项。协议照第 1 期计划 `docs/plans/ORCHARD_CAMERA_PHASE1_PLAN_20261210.md` 的约定 B、C 和 `scripts/camera_box_simulator.py`。执行的人三份都要读。

## Global Constraints

- **协议一个字节都不能和平台不同**：签名、请求头、路径、请求体字段、重试规则全照第 1 期计划约定 B、C。盒子用的“上传专用钥匙”= `HMAC-SHA256(设备钥匙 32 字节, b"camera-upload")`，设备钥匙取 `device_config.CONTROL_KEY_HEX`。不在盒子里存任何别的钥匙。
- **相机密码只在盒子上**：只存在 `/camera_settings.json`；不进平台、仓库、日志、报错文字、MQTT、浏览器存储；盒子打印状态时不打印它。
- **密码错只试一次**：大华连错几次会锁账号。某台相机认证失败一次，这台就停止再要照片，每轮只上报 `AUTH_FAILED`，直到设置文件内容变了（重新写过密码）。
- **相机模块只进 ED2 的包**。ED1 的包必须仍 ≤ 131072 字节（12-18 基线 130940，只剩 132）；ED2 的包 ≤ 262144（12-18 基线 140103）。单个文件（压缩后）≤ 65536。`network_runtime.py` **不改**（ED1 也带它）；`application.py` 只允许本计划 Task 6 那一处改动。
- **没对上网络时间就不拍、不上报**（时间错了会写进改不回来的表）。时间可信 = 和 `network_runtime.Runtime` 同一个判断：`runtime.last_sync_ms` 不为空且距今不到 `CLOCK_TRUST_MS`。
- **相机模块出任何错都不能拖累读探头**：`SerialGroup.step()` 里相机那一段的异常全部接住，只记错误码；不能让程序试运行判失败而退回旧版。
- **不碰没装相机的 ED2**：盒子上没有 `/camera_settings.json` 就不建相机模块、不开网口、不动 DO 和 TF 卡，行为和今天一样。
- 盒子程序的写法限制（ED2 实物验出）：不调用内置错误类的 `__init__`（`tests/test_box_error_classes.py` 会查）；没有 `os.replace`，用“删旧再改名”；没有 `hmac` 模块，用 `control_runtime.hmac_sha256`；`zip` 不带 `strict`；不把整张照片读进内存。
- 两个仓库是公开的：代码、测试、文档里不能有相机密码、WiFi 名称和密码、真实盒子编号、真人姓名。示例地址只用设计稿里的 `192.168.50.x`，盒子编号用 `test-node-01`。
- 只在本机做：不推送、不部署、不登记程序版本、不给生产盒子装包。整件事是 **L2**（盒子程序、设备通道、原生引脚）：推送、合并、登记程序包、给盒子装钥匙、升级盒子各要用户单独同意。
- 测试命令：`uv run --frozen --extra dev pytest <文件> -q`（pytest 在 dev 这组依赖里）；admin-web：`cd admin-web && npx vitest run <文件或目录> && npm run typecheck`。**不要过度测试**：每个任务只写证明主流程和安全边界的少量用例，只跑相关文件；`tests/` 全量（除 `tests/farm`）只在 Task 9 跑一次。
- 禁止 `git stash`、`git add -A`。提交 `type(scope): 中文描述`，末尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **相机密码填错**：每台相机只发出一次带错密码的请求；之后每轮只上报 `AUTH_FAILED`，不再连这台；重新写过设置文件后才再试。（Task 5 `test_wrong_password_tried_once_until_settings_change`）
2. **拍到一半断电，或上传完还没来得及记下就断电**：重启后这一轮已拍的视角不重拍；写了一半的文件被删掉；没确认的照片按原来的拍摄时间和 sha256 再领单，平台回 `DONE` 就挪走，平台上不出现第二张。（Task 1 `test_recover_drops_half_written_files`、Task 5 `test_power_cut_mid_round_resumes_without_duplicates`）
3. **WiFi 断了又连上**：重连后默认出口重新定到 WiFi，网口的 DNS 换成 WiFi 新分到的；积压照片从旧到新补传。（Task 3 `test_keep_wifi_default_after_reconnect`、Task 5 `test_backlog_uploads_oldest_first_after_wifi_returns`）
4. **球机没起来、某台枪机网线松了**：别的相机照拍；没拿到的那台上报 `UNREACHABLE` 或 `TIMEOUT`；不管这一轮怎么结束，继电器都断开。（Task 5 `test_dead_camera_does_not_block_others_and_relay_released`）
5. **相机模块自己抛错**（TF 卡被拔、网口打不开、平台回奇怪的内容）：探头照常按周期读，`SerialGroup.step()` 不抛错，程序不退回旧版。（Task 6 `test_camera_crash_never_reaches_scheduler`）

---

## 查到的事实（2026-12-18，基线 origin/main `387e38af`）

**在实物 ED2 上验过的（2026-12-17、12-18，脚本 `outputs/ED2实物验证/ed2_check_4_lan_wifi.py`、`ed2_check_6_camera.py`，仓库外）**

- **打开网口的步骤**：`Pin(40)` 置高、`Pin(14)` 置高、`Pin(16)` 先低 10 毫秒再高（复位），等 50 毫秒；`network.LAN(mdc=Pin(11), mdio=Pin(10), power=None, phy_type=network.PHY_CH182, phy_addr=1)`；`lan.ifconfig((地址, "255.255.255.0", "0.0.0.0", WiFi 的 DNS))`（固定地址、不设网关）；`lan.active(True)`；`network.route.set_default(wlan)`。40 号脚同时是 485 接口供电，已经是高，**不能拉低**。
- **网口和 WiFi 同时开**：连平台 5/5；取照片和连平台交替 20/20；WiFi 断开重连 3/3；剩余内存约 13.9MB；网口开了以后固件的默认出口仍是 WiFi。设计稿“网口 + WiFi 同时用”这个前提成立，不用走做法 A③。
- **大华抓图**：`GET /cgi-bin/snapshot.cgi?channel=1`，HTTP digest 认证；相机同时给 MD5 和 SHA-256 时用 MD5，只给 SHA-256 才用 SHA-256（qop=auth、nc=00000001、带 opaque 就回带）。每张都先不带认证要一次拿 401 和 nonce，再带认证要。边收边算 sha256、不整张存，实物上能跑。
- **密码错会锁账号**：连错几次大华就锁住，所以只试一次。
- 盒子 `hashlib` 有 md5、sha1、sha256。Thonny 按 F5 是软重启，**不跑 `main.py`**，所以实物检查脚本要自己把模块建起来。
- **照片偏小**：实测每张只有 66–93KB（400 万像素应有几百 KB），多半是相机网页里抓图分辨率或画质设得低。这是**装机步骤**（在相机自己的网页里设），盒子不改相机设置；盒子要把每张的宽、高、字节数记下来让人看见。
- **TF 卡**：盒子里已插一张新买的 64GB microSDXC 卡（V30、A1，用户 12-18/12-19 确认）。卖家页面写明 **64GB 及以上出厂是 exFAT**，MicroPython 只认 FAT，所以**装机前要格式化成 FAT32**（新卡，卡上没有东西）。**还没在 ED2 上挂载过**：ED1 厂家示例是 `machine.SDCard(slot=0)` 挂到 `/sd`；ED2 用哪个 slot 要实物确认（Task 9）。（2026-12-20 已在 ED2 实物上挂上，是 slot 0。）
- **供电**：中间杆**没有 220V**，只有太阳能 12V。用户 12-18 已把交换机换成 12V 供电的；**12-19 用户说球机直接插交换机取电**，即球机一直通电，不经继电器（改了设计稿“球机只在拍照时通电”的 12-10 决定）。本期仍把继电器做成每台盒子可设（约定 A），这台盒子设 `dome_relay=false`；继电器那条路只做本机测试，不做实物验证。
- **现场就是这个结构（用户 12-19）**：中间杆 1 台球机，10 亩地上 2 台枪机（设计稿原写 3 台枪机）。`192.168.50.101`、`.102` 是两台枪机，`.105` 是中间的球机 DH-SD4425-ADP-i；盒子网口 `.100`。平台按登记的视角算“应到几张”，相机少一台平台不用改；一轮 = 2 张枪机 + 球机预置位数。
- 买到的球机是 DH-SD4425-ADP-i（设计稿写的是 SD4423），预置位 CGI 是否相同要实物确认。

**还没在实物上验过的（Task 9 去验）**：球机预置位 CGI 和开机要多久；TF 卡挂载和格式；HTTPS 上传 800KB 用时；连续 100 张不重启；边跑相机边读探头的间隔；断电后补传不重复。（DO 继电器引脚这次不验：球机直接由交换机供电。）

**仓库里**

- ED2 的包今天 140,103 字节，上限 262,144（数据库 `130_gateway_hardware_models.sql` 的 `max_package_bytes`、`app_slots.py:32`、`build_ed1_v2_bundle.py:37` 三处都是这个值）。**包上限已经定了**，第一台 ED2 已于 12-15 装机，不用再放宽。相机模块估计压缩后 20–30KB，放得下。ED1 的包 130,940，只剩 132 字节。
- （2026-12-20 合并前实测）ED1 的包 130,948 / 131,072 字节，只剩 124；ED2 的包 190,454 / 262,144 字节。
- ED2 专用文件靠 `build_ed1_v2_bundle.py:35` 的 `MODEL_FILES` 只打进 ED2 的包；`main.py:151-169` 的 `_clear_slot_module_cache` 列着要清的模块名。`main.py` 是根目录文件，**不随远程升级更新**；列表里没有新模块名时只是同一次开机里换程序槽可能读到旧模块，首次装不受影响。
- 盒子主循环 `Application.step()`（`application.py:1597`）每圈先 `scheduler.step(now)` 再联网，`run()` 每圈睡 100 毫秒。ED2 的 `scheduler` 就是 `multi_bus.SerialGroup`（`application.py:1896-1904`），构造时 `runtime` 已经建好。
- `network_runtime.Runtime` 有 `config`、`node_id`、`wlan`、`network_connected`、`last_sync_ms`、`sync_due_ms`、`ca_file`、`clock`；`VerifiedContext(ca_file=…).wrap_socket(raw, HTTPS_HOST)` 返回带 `read_exact`、`write_all`、`close` 的流，校验证书和域名。现有的 `FixedHTTPSDownloadTransport` 只会 GET、要求有 Content-Length，不能直接用来传照片。
- 平台收图服务第 1 期 2026-12-17 已上线生产，两层 nginx 已放行 `camera-plan`、`camera-uploads`、`…/content` 三条路由。盒子程序把服务器地址写死为正式域名，所以**上传联调只能连正式平台**；照片表只追加，传上去的测试照片删不掉。装相机的那台 ED2 的上传专用钥匙已在第 1 期上线时装好（正确钥匙过验签、错钥匙 401）。
- 后台装机网页已有 Web Serial 写盒子的成套做法：`admin-web/src/gatewaySerial.ts`（`rewriteWifi`：临时文件 → 校验 → 改名）、`boxWifi.ts`（输入检查，不进请求和日志）、设备页动作表 `admin-web/src/devices/BoxPage.tsx:39`。**没有填相机密码的地方**，本期新加。
- 主机测试的写法：`tests/test_ed2_application.py` 的 `load()` 按文件加载盒子模块；整台盒子的假环境在 `tests/box_fakes.py`；收图服务的假仓库在 `tests/farm/test_camera_intake_app.py`。

---

## 约定（各任务共用）

### A. 盒子上的设置文件 `/camera_settings.json`

```json
{"schema": "HH-CAMERA-SETTINGS-v1", "user": "admin", "password": "<相机密码>",
 "lan_address": "192.168.50.100", "dome_relay": false,
 "preset_wait_s": 8}
```

| 字段 | 规则 |
|---|---|
| `user` | 1–32 位可见 ASCII，默认 `admin` |
| `password` | 8–32 位可见 ASCII |
| `lan_address` | IPv4，掩码固定 /24；不能和 WiFi 同网段（运行时查，按 WiFi 掩码和 /24 里较宽的那个比，拿不到 WiFi 掩码按 /24；撞了就不开网口，错误码 `LAN_SUBNET_CLASH`；网口开着时 WiFi 重连到同网段（比如换了路由器），约 1 分钟内（或下一次连平台前）发现并关掉网口，这次开机不再开，重启才再查） |
| `dome_relay` | `true` = 球机由继电器供电（每轮通电、拍完断电）；`false` = 球机一直通电，不碰 DO、不等开机 |
| `relay_do` | `dome_relay` 为假时可以不写；为真时必填，1 或 2（盒子上的 DO 通道号）；引脚对应见约定 D |
| `dome_boot_s` | 0–300，球机通电后等多久再连它；`dome_relay=false` 时可以不写、不用 |
| `preset_wait_s` | 2–30，球机转到预置位后等多久再拍（等对焦） |

- 文件格式不对、缺字段 → 不建相机模块，错误码 `CAMERA_SETTINGS_INVALID`，探头照常。
- “设置版本” = 文件原始字节的 sha256 前 16 位，用来解开认证锁（Review Focus 1）。
- 写了 `/camera_settings.json` 要**冷重启**（`machine.reset()`）才生效：后台“相机设置”写完会自己重启盒子；Thonny 按 F5 是软重启，不跑 `main.py`，不算。

### B. TF 卡上的目录（挂在 `/sd`，根目录 `/sd/cam/`）

| 路径 | 内容 |
|---|---|
| `tmp/<id>.part` | 正在收的照片；开机时全部删掉 |
| `q/<id>.jpg` + `q/<id>.json` | 拍好、还没确认传完的；两个都在才算数。`id` = `YYYYMMDDHHMMSS_<相机号>_<预置位或0>`（北京时间拍摄时刻，按名字排序就是从旧到新） |
| `done/YYYYMMDD/<id>.jpg` | 平台回 `DONE` 或传成功后挪过来；空间不够时整天删最旧的 |
| `state.json` | 这一轮的进度、待上报的失败、认证锁、上次给相机对时的日期（临时文件 + 改名写入） |

`q/<id>.json`：`{"camera_no": 1, "preset": null, "kind": "DAY_ROUND", "round_at": "2026-12-18T09:00:00+08:00", "captured_at": "2026-12-18T09:00:41+08:00", "byte_size": 512345, "sha256": "…", "width": 2560, "height": 1440, "tries": 0}`。前 7 个字段就是领上传单的 `items` 一项（`width`、`height`、`tries` 不发）。

写入顺序（断电只会多留垃圾、不会出错）：收到 `tmp/x.part` → 核对完整 → 改名成 `q/<id>.jpg` → 写 `q/<id>.json.tmp` → 改名成 `q/<id>.json` → 在 `state.json` 记下这个视角这一轮拍完了。开机整理：删 `tmp/` 全部；`q/` 里只有一半（缺 `.json` 或缺 `.jpg`）的删掉。

`state.json`：`{"round_at": "…", "done_targets": [[1, null], [4, 3]], "failures": [{"camera_no": 2, "preset": null, "round_at": "…", "reason": "TIMEOUT"}], "auth_locked": {"2": "<设置版本>"}, "clock_set_day": "20261218"}`。`failures` 最多 64 条，满了丢最旧的。

- `round_done`：最近一轮已经结束（拍完、出错、错过、按 `CARD_FULL` 放弃都算）的 `round_at`，和别的进度一起存在 `state.json`。`due_round` 看到当前整点等于它就不再开这一轮，卡被拔了又重新挂上也不会把已结束的轮次再拍一遍、已报过的失败再报一遍。
- 卡上的进度和内存里的进度怎么合（`camera_worker` 的 `state_loaded`）：这次开机**第一次**读卡时，以卡上的为准，再把卡读不了期间记在内存里的 `failures`、`auth_locked` 并进去，`round_done` 取两者中较新的；之后（同一次开机里卡被拔了又挂上）内存里的进度是从卡上那份接着记的、比卡上新，**整份写回卡上**，不再读卡上的旧进度。

### C. 一轮怎么走（北京时间 = 盒子 UTC + 8 小时）

- **什么时候开始**：时间可信、有相机清单且 `cameras` 不空、卡可用，当前北京时间的小时在 `schedule.capture_hours` 里、分钟 < 50，且 `state.json` 里这一轮（`round_at` = 这个整点）还没拍完。分钟 ≥ 50 还没拍就算错过，不补拍（平台只收 `round_at` 之后 1 小时内拍的）。
- **拍的顺序**：清单里的枪机按相机号从小到大，再是球机的预置位从小到大。`state.json.done_targets` 里有的跳过（断电续拍）。
- **网口**：空闲时只要时间可信、WiFi 连着，就提前把网口打开，之后一直开着（到点时 WiFi 正好断了也照拍）。一轮开始时网口还没开：等 WiFi 来了再开（网口要用 WiFi 的 DNS）；到第 50 分钟 WiFi 还没来、网口一次都没开过，剩下的视角都记 `UNREACHABLE`。网口打不开（`LAN_UNAVAILABLE`）或和 WiFi 撞网段（`LAN_SUBNET_CLASH`）：剩下的视角当场记 `UNREACHABLE`。
- **球机由继电器供电时**：继电器不在一轮开始时合，而是**网口通了**（或网线一直没通、已等满 `LINK_WAIT_MS` 10 秒）开始拍的那一刻才合，免得 WiFi 一直不来时球机白白通电到第 50 分钟；**在等球机开机的时间里先拍枪机**；枪机拍完、且已过 `dome_boot_s` 秒，再连球机。合上继电器后过了 `dome_boot_s + 60` 秒还连不上，球机所有预置位记 `UNREACHABLE`。拍完、出错、错过，任何一种结束都断开继电器。
- **每张**：（球机先转预置位，等 `preset_wait_s` 秒）→ 要照片 → 边收边写 `tmp/`、边算 sha256、边从开头找宽高 → 核对完整（约定 E）→ 不完整当场重抓 1 次，还不完整记 `TIMEOUT`。
- **原因码**（平台只认这四个）：连不上、连接被拒 → `UNREACHABLE`；认证失败 → `AUTH_FAILED`；超时、内容不完整 → `TIMEOUT`；卡不可用或满 → `CARD_FULL`（这一轮清单里每个视角各一条，相机号照填）。照片超过 3,000,000 字节：不传，也不上报原因（平台显示“缺图、原因未上报”），盒子状态里记 `PHOTO_TOO_LARGE`。
- **卡空间**：每轮开始前看 `/sd` 剩余空间。< 1GB 就整天删 `done/` 里最旧的，直到 ≥ 1GB 或删光；删光仍 < 100MB 就不拍，按 `CARD_FULL` 上报。**不删 `q/` 里没传的。**
- **给相机对时**：每天第一轮拍完后，给每台没被锁的相机发一次对时（约定 E），失败只记错误码；记 `clock_set_day`。

### D. ED2 板上和相机有关的引脚（`camera_hw.py` 里的常量）

| 用途 | 值 | 来源 |
|---|---|---|
| 网口 | 40、14 置高；16 复位；mdc 11、mdio 10；`PHY_CH182`、`phy_addr=1` | 实物验过 |
| TF 卡 | `SD_SLOT = 0`、挂到 `/sd` | ED1 厂家示例的写法；ED2 已于 2026-12-20 实物确认是 slot 0 |
| DO 继电器 | `DO_PINS = {1: None, 2: None}` | **待厂家资料 + 实物确认**；是 `None` 时 `dome_relay=true` 的设置不生效，错误码 `RELAY_PIN_UNKNOWN`，球机按一直通电处理 |

### E. 大华 CGI（只走网口，HTTP/1.0，`Connection: close`）

| 用途 | 请求 |
|---|---|
| 抓图 | `GET /cgi-bin/snapshot.cgi?channel=1` |
| 球机转预置位 | `GET /cgi-bin/ptz.cgi?action=start&channel=1&code=GotoPreset&arg1=0&arg2=<预置位>&arg3=0` |
| 对时 | `GET /cgi-bin/global.cgi?action=setCurrentTime&time=YYYY-MM-DD%20HH:MM:SS`（北京时间；相机时区在相机网页设成东八区，属装机步骤） |

- 照片完整 = 状态 200、收到的字节数等于 Content-Length（没给就以连接关闭为准）、开头 `FF D8`、结尾 `FF D9`、大于 1000 字节。
- 宽高从 SOF0/SOF2 段读（只看前 64KB 内）；读不到记 0，照样上传（平台自己会重算宽高）。
- 连接超时 3 秒（这一下会占着盒子，只在相机不通时发生）；之后每次收 ≤4096 字节、socket 超时 0 或很短，一张总时限 20 秒。

### F. 上传（经 WiFi，固定域名、校验证书）

- 三个请求照第 1 期约定 C：`GET …/camera-plan`、`POST …/camera-uploads`（≤20 张 + ≤20 条失败）、`PUT …/camera-uploads/{upload_id}/content`（`Authorization: Bearer`，`Content-Type: image/jpeg`，从卡上按 4096 字节一段流式发）。签名照约定 B：待签内容 7 行、请求头 `X-HH-Signed-At`、`X-HH-Nonce`（`os.urandom(16)` 的十六进制，32 位）、`X-HH-Signature`；每次请求（含重试）都换随机数和时间。
- 每次连平台前：`network.route.set_default(wlan)`；WiFi 的 DNS 和上次不同就重设网口的 `ifconfig`。
- 回答处理（`classify(status, reason)` 的结果）：

| 情况 | 动作 |
|---|---|
| 领单回 `REJECTED` | 这张丢掉（挪进 `done/`，状态记 `CAMERA_REJECTED`，平台给的具体原因不保存）；原因是 `UNKNOWN_CAMERA` / `UNKNOWN_VIEW` 时 1 分钟后重取清单 |
| PUT 回 413 或 422（`SIZE_MISMATCH` / `SHA256_MISMATCH` / `NOT_JPEG`） | `tries + 1`；超过 3 次丢掉，不能挡住后面的 |
| 整批 422 `VALIDATION_FAILED` | 拆成单条重发，单条仍 422 的丢掉 |
| 401 `GRANT_INVALID` | 重新领单 |
| 401 `SIGNATURE_EXPIRED` | 把 `runtime.sync_due_ms` 设成现在（下一圈立即对时），之后再发 |
| 401 `BAD_NONCE` / `NONCE_REPLAYED` | 换随机数立即再发一次 |
| 401 `BAD_SIGNATURE`、403、408、429、5xx、网络错误、没有 `reason_code` 的回答 | 照片留着，退避后再来：60 秒起，每次翻倍，最多 30 分钟；任何一次成功就回到 60 秒 |

- 回答头自己解析：状态行 + 头，204 没有 Content-Length 算 0；回答体 ≤16KB；不跟随跳转、不认分块。
- **相机清单**：开机后取一次，之后每 6 小时取一次；取不到 5 分钟后再试。取到就存进盒子闪存 `/ed1/state/camera-plan.json`（重启后先用它）。
- 上传从旧到新；拍照进行中先拍照，等球机开机、等对焦的时间里可以传。

### G. 每小步的时间

- 相机每次被叫到最多干 300 毫秒（`STEP_BUDGET_MS`）。例外是单个不能拆的动作：连相机（≤3 秒，只在不通时；这 3 秒靠固件守 connect 超时，实物检查脚本的 `UNREACHABLE_TEST` 量）、和平台建 TLS 连接（实测约 0.3 秒）。
- 传图（PUT）发完最后一段后不阻塞等回答：每一小步只探一下回答的第一个字节（代码里 `PEEK_MS = 20`，但 esp32 固件的 socket 超时实际按约 100 毫秒走，所以一次探约 100 毫秒），没到就让出、下一步再探（平台要收完、存盘、做缩略图、写库才回 204）；从发完起 10 秒（`IO_TIMEOUT_MS`）还没回答算 `HTTP_TIMEOUT`，按退避再来。
- **已知例外**（本期不拆）：取相机清单、领上传单是整个 HTTPS 请求一步做完（建连接 + 发 + 等回答，平台快时约 0.3–0.5 秒，最坏每次读等到 10 秒），这期间盒子主循环被卡住、探头也不读；卡上的几件事也是一步做完——开机整理和读进度（`recover`、读 `state.json`、翻 `q/` 目录）、一轮开始时找 `q/` 里这一轮已有的照片、空间不够时整天删 `done/` 里的照片、64GB 卡第一次 `statvfs`；卡挂不上时每 10 分钟重挂一次（约 1.3 秒，只在卡坏或没插卡时碰到）。`CameraWorker.status()` 的 `max_step_ms` 记这次开机 `step` 最长用了多少毫秒，实物检查脚本打印它；正式程序的探头间隔仍按 Task 9 第 4 步看平台读数。
- 等球机开机、等对焦、等退避都是“到点再来”，不占时间。
- **实测口径（实物 ED2，2026-12-20）**：
  - 检查脚本自己的取图循环（连拍 100 张）一小步最长 366–382 毫秒，超过 `STEP_BUDGET_MS = 300` 毫秒的预算；这是检查脚本的循环，不是 `CameraWorker.step`。
  - 正式 `CameraWorker.step` 的 `max_step_ms`：不连平台拍一轮（TF 卡检查）382 毫秒；连正式平台、包括领单和取清单的 HTTPS 请求（上传联调）1,067 毫秒。
  - 领单和取清单仍然一次走完、会卡住盒子。1,067 毫秒是上传这条路上最长的一小步，这次运行包括了领单和取清单的 HTTPS 请求，但最长那一步具体是哪个动作（领单、取清单、PUT 建连接等）没有单独量。
  - 正式程序装到盒子以后，再看平台上探头读数的间隔，判断这 1 秒左右的阻塞能不能接受；检查脚本自测时读探头的最长间隔是 30.4 秒（每 30 秒读一次）。

---

## 文件一览

盒子（新建，全部只进 ED2 的包）：
- `firmware/ed1_v2/camera_store.py` — TF 卡目录、写入顺序、开机整理、空间清理、`state.json`
- `firmware/ed1_v2/camera_dahua.py` — digest 认证、分段收照片、宽高、转预置位、对时
- `firmware/ed1_v2/camera_hw.py` — 引脚常量、开网口、守住 WiFi 默认出口、继电器、挂 TF 卡
- `firmware/ed1_v2/camera_uplink.py` — 签名、HTTPS 请求和回答、领单 / 传图 / 取清单、`classify`
- `firmware/ed1_v2/camera_worker.py` — 读设置、清单、钟点、一轮的状态机、认证锁、上传队列、时间片

盒子（修改）：`firmware/ed1_v2/multi_bus.py`（`runtime` 参数、调相机）、`firmware/ed1_v2/application.py`（只改 `SerialGroup(...)` 那一处）、`firmware/ed1_v2/main.py`（模块缓存列表）、`scripts/build_ed1_v2_bundle.py`（`MODEL_FILES`）

实物检查：`firmware/ed2_checks/camera_1b_check.py`（Thonny 跑，不进任何包）

后台（新建）：`admin-web/src/boxCamera.ts`、`admin-web/src/devices/dialogs/BoxCamera.tsx`；（修改）`admin-web/src/gatewaySerial.ts`（加 `writeCameraSettings`）、`admin-web/src/devices/BoxPage.tsx`（动作表加一项）

测试（新建）：`tests/test_ed2_camera_store.py`、`test_ed2_camera_dahua.py`、`test_ed2_camera_hw.py`、`test_ed2_camera_uplink.py`、`test_ed2_camera_worker.py`、`admin-web/src/boxCamera.test.ts`、`admin-web/src/devices/dialogs/BoxCamera.test.tsx`；（修改）`tests/test_ed2_multi_bus.py`、`tests/test_ed1_v2_bundle.py`

文档：`docs/plans/ED2_GATEWAY_DUAL_RS485_DESIGN_20261208.md`（改“这次不做”等）、`docs/plans/ORCHARD_CAMERA_PHASE1B_ACCEPTANCE_20261218.md`（新，Task 9 填）

**可同时做的任务：** Task 1、2、3、4、7 互不依赖。Task 5 等 1–4；Task 6 等 5；Task 8 等 6、7（文档写实际文件名）；Task 9 最后。

---

### Task 1: TF 卡存储 `camera_store.py`

**Files:**
- Create: `firmware/ed1_v2/camera_store.py`
- Test: `tests/test_ed2_camera_store.py`

**Interfaces:**
- Produces:
  - `class CardStore(root="/sd/cam", os_module=None)`；`CardStore.recover() -> None`（开机整理，约定 B）
  - `begin_photo() -> PhotoWriter`；`PhotoWriter.write(chunk: bytes) -> None`（同时更新 sha256）、`.abort() -> None`、`.commit(meta: dict) -> str`（按约定 B 顺序落盘，补上 `byte_size`、`sha256`，返回 `id`）
  - `pending(limit=20) -> list[tuple[str, dict]]`（`q/` 里成对的，按 `id` 从旧到新）；`open_photo(id) -> file`；`mark_sent(id) -> None`（挪进 `done/YYYYMMDD/`、删 `.json`）；`bump_tries(id) -> int`
  - `ensure_space(free_bytes: callable) -> bool`（约定 C 的 1GB / 100MB 规则；返回能不能拍）
  - `load_state() -> dict`、`save_state(state: dict) -> None`（临时文件 + 改名；读坏了返回空状态）
- 测试用 `tmp_path` 当 `/sd/cam`，`os_module` 用真的 `os`（盒子上的 `os` 子集都有：`mkdir`、`listdir`/`ilistdir`、`rename`、`remove`、`stat`）。

- [ ] **Step 1: 写失败的测试**

```python
def test_commit_order_and_pending_oldest_first(store):
    # 先后写两张（id 时间 09:00:41、07:00:30），pending() 顺序是 07 那张在前
    # 每张 q/ 里有 .jpg 和 .json；.json 的 sha256 == hashlib.sha256(全部内容)，byte_size 对
def test_recover_drops_half_written_files(store):
    # 造 tmp/a.part、q/x.jpg（无 json）、q/y.json（无 jpg）、q/z 成对 → recover() 后只剩 z 一对
def test_mark_sent_moves_to_day_dir_and_space_rule(store):
    # mark_sent 后 q/ 里没有它、done/20261218/ 里有 jpg
    # free_bytes 先报 0.5GB：ensure_space 删最旧的一天，q/ 一个不删；全部删光仍 <100MB → 返回 False
def test_state_roundtrip_survives_torn_write(store):
    # save_state 后留下一个残缺的 state.json.tmp → load_state 仍读到上次完整的
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_camera_store.py -q`，期望 FAIL（模块不存在）

- [ ] **Step 3: 写 `camera_store.py`** — 每段写入后不 `sync`，只在 `commit` 和 `save_state` 改名前后各 `os.sync()`（有就调）。`ensure_space` 只按目录名删整天，不逐个 `stat`。错误类 `CardError(OSError)` 只设 `reason_code` 属性，不调 `__init__`。

- [ ] **Step 4: 跑测试确认通过**（同上命令），期望 PASS

- [ ] **Step 5: 提交** — `git add firmware/ed1_v2/camera_store.py tests/test_ed2_camera_store.py`；`feat(firmware): ED2 相机照片存 TF 卡`

---

### Task 2: 大华 CGI `camera_dahua.py`

**Files:**
- Create: `firmware/ed1_v2/camera_dahua.py`
- Test: `tests/test_ed2_camera_dahua.py`

**Interfaces:**
- Produces:
  - `digest_header(challenges: list[str], user, password, method, uri, cnonce) -> str`（选 MD5 / SHA-256 的规则见事实部分）
  - `class Snapshot(address, user, password, sink, clock, socket_module=None)`：`sink` 有 `write(bytes)`、`abort()`；`step(budget_ms) -> None | tuple`。未完成回 `None`；完成回 `("OK", width, height)` 或 `("FAIL", reason)`，`reason` ∈ `UNREACHABLE` / `AUTH_FAILED` / `TIMEOUT` / `TOO_LARGE`。内部先发不带认证的请求拿 401，再带认证发一次；带认证仍 401/403 → `AUTH_FAILED`，不再重发。
  - `jpeg_size(head: bytes) -> tuple[int, int]`（读不到回 `(0, 0)`）
  - `class Command(address, user, password, path, clock, socket_module=None)`：转预置位、对时用，和 `Snapshot` 一样按 `step(budget_ms)` 分小步做；未完成回 `None`，完成回 `"OK"` 或原因码，同样只试一次认证。`command(...)` 只是把它一口气跑完的薄包装（测试和简单场合用，盒子主循环里用 `Command.step`）
  - `preset_path(n) -> str`、`clock_path(beijing_tuple) -> str`
- 测试用假 socket：按脚本依次回放字节（401 带两种 challenge → 200 带 JPEG），记录发出的请求。

- [ ] **Step 1: 写失败的测试**

```python
def test_digest_prefers_md5_and_matches_rfc7616_vector():
    # RFC 7616 §3.9.1 的 MD5 例子（Mufasa / Circle of Life）算出的 response 和 RFC 一致
    # 两种 challenge 都给时选 MD5；只给 SHA-256 时 header 里 algorithm=SHA-256
def test_snapshot_streams_in_slices(fake_camera):
    # 300KB 的 JPEG：每次 step(budget) 最多收 4096×若干、不超时间片；sink 收到的拼起来等于原图
    # 结果 ("OK", 2560, 1440)（测试图带 SOF0 段）
def test_wrong_password_sends_exactly_one_authorized_request(fake_camera):
    # 两次都回 401 → ("FAIL", "AUTH_FAILED")；假相机只收到 1 次不带认证 + 1 次带认证
def test_truncated_or_refused(fake_camera):
    # Content-Length 比实际多 / 结尾不是 FF D9 → ("FAIL", "TIMEOUT")，sink.abort() 被调用
    # connect 抛 OSError → ("FAIL", "UNREACHABLE")；> 3,000,000 字节 → ("FAIL", "TOO_LARGE")
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_camera_dahua.py -q`

- [ ] **Step 3: 写 `camera_dahua.py`** — 照 `ed2_check_6_camera.py` 的 `ask_camera` / `login_line` 写法，改成能分段：socket 连上后 `settimeout(0.05)`，`step` 里循环 `recv(4096)` 直到时间片用完；头部超过 8192 字节算 `TIMEOUT`。宽高只在已收到的前 64KB 里找一次。

- [ ] **Step 4: 跑测试确认通过**

- [ ] **Step 5: 提交** — `git add firmware/ed1_v2/camera_dahua.py tests/test_ed2_camera_dahua.py`；`feat(firmware): ED2 经 digest 认证向大华相机取图`

---

### Task 3: 网口、继电器、TF 卡挂载 `camera_hw.py`

**Files:**
- Create: `firmware/ed1_v2/camera_hw.py`
- Test: `tests/test_ed2_camera_hw.py`

**Interfaces:**
- Produces:
  - 常量：约定 D 全部（`LAN_PINS`、`SD_SLOT`、`SD_MOUNT = "/sd"`、`DO_PINS`）
  - `class Lan(network, machine, clock, address)`：`open(wlan) -> str`（回 `"UP"` / `"NO_LINK"` / 原因码 `LAN_UNAVAILABLE` / `LAN_SUBNET_CLASH` / `WIFI_DOWN`；`WIFI_DOWN` = WiFi 没连上、拿不到 DNS，不碰硬件、不算打不开，下次再开；按事实部分的步骤，不碰 40 号脚的电平以外的东西）；`keep_wifi_default(wlan) -> None | "LAN_SUBNET_CLASH"`（每次真要连平台前调：`route.set_default(wlan)`，WiFi DNS 变了就重设网口 `ifconfig`；WiFi 换到和网口同网段时关掉网口、回 `LAN_SUBNET_CLASH`，之后 `open` 一直回它直到重启）；打不开时 10 分钟后才再试
  - `class Relay(machine, do_channel)`：`on()`、`off()`、`known` 属性（`DO_PINS` 里是 `None` 时为假，`on/off` 什么都不做）；构造时先 `off()`
  - `mount_card(machine, os_module) -> str`（`"OK"` 或 `CARD_MISSING` / `CARD_UNFORMATTED`；已经挂着就直接 `"OK"`；不在这里格式化）
- 假 `network`、`machine.Pin`、`os` 记录每次调用和参数。

- [ ] **Step 1: 写失败的测试**

```python
def test_lan_open_sequence(fake_board):
    # 调用顺序：Pin(14,高) → Pin(16,低) → sleep ≥10ms → Pin(16,高) → LAN(mdc=11, mdio=10, phy_type=PHY_CH182, phy_addr=1)
    #           → ifconfig((地址,'255.255.255.0','0.0.0.0',WiFi DNS)) → active(True) → route.set_default(wlan)
    # 全程没有任何 Pin(40) 写 0
def test_lan_refuses_wifi_subnet(fake_board):
    # WiFi 是 192.168.50.23、网口设 192.168.50.100 → "LAN_SUBNET_CLASH"，LAN() 没被构造
def test_keep_wifi_default_after_reconnect(fake_board):
    # WiFi 重连后 DNS 从 a 变成 b：keep_wifi_default 重设网口 ifconfig 第 4 项为 b，并 set_default(wlan)
def test_relay_unknown_pin_is_inert(fake_board):
    # DO_PINS[1] 是 None → known 为假，on() 不碰任何 Pin；给测试补一个引脚后 on/off 改电平
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_camera_hw.py -q`

- [ ] **Step 3: 写 `camera_hw.py`** — 等网线接通最多 10 秒用“到点再查”，不在 `open()` 里死等（`open()` 只做上电和配置，`linked()` 另查）。

- [ ] **Step 4: 跑测试确认通过**

- [ ] **Step 5: 提交** — `git add firmware/ed1_v2/camera_hw.py tests/test_ed2_camera_hw.py`；`feat(firmware): ED2 打开网口并保持 WiFi 为默认出口`

---

### Task 4: 签名上传 `camera_uplink.py`

**Files:**
- Create: `firmware/ed1_v2/camera_uplink.py`
- Test: `tests/test_ed2_camera_uplink.py`

**Interfaces:**
- Consumes: `control_runtime.hmac_sha256(key, message)`；`network_runtime.VerifiedContext`、`HTTPS_HOST`、`HTTPS_PORT`
- Produces:
  - `upload_key(control_key: bytes) -> bytes`
  - `canonical(method, path, node, signed_at_ms, nonce, body_sha256_hex) -> bytes`、`signature(key, method, path, node, signed_at_ms, nonce, body: bytes) -> str`（和 `huahai_iot_farm.camera_signing` 逐字节相同）
  - `class Uplink(node, key, now_ms, nonce, connect)`：`connect()` 返回已校验证书的流（盒子上是 `VerifiedContext(ca_file=runtime.ca_file).wrap_socket(...)`，测试注入假流）
    - `plan() -> dict`、`claim(items, failures) -> dict`（一次请求，原样回 JSON）
    - `start_put(upload_id, grant, size) -> PutJob`；`PutJob.step(read_chunk: callable, budget_ms) -> None | tuple`（完成回 `(status, reason)`）
  - `class Refused(Exception)`：`status`、`reason` 属性（不调 `__init__` 链）
  - `classify(status: int, reason: str | None) -> str` ∈ `DROP` / `CONTENT` / `SPLIT` / `RECLAIM` / `RESYNC` / `RESIGN` / `LATER`（约定 F 的表）

- [ ] **Step 1: 写失败的测试**

```python
def test_signature_matches_platform():
    from huahai_iot_farm.camera_signing import derive_upload_key, sign
    # 同一组输入：upload_key(k) == derive_upload_key(k)；signature(...) == sign(...)；GET 用空体
def test_claim_request_verifies_on_platform_side(fake_tls):
    # 假流收下盒子发出的原始字节：拆出路径、三个头、请求体，用 camera_signing.verify(...) 验过（now_ms 同一时刻）
    # Host 头是正式域名；没有 Transfer-Encoding；Content-Length 等于请求体长度
def test_put_streams_file_and_accepts_204_without_length(fake_tls):
    # 600KB：分多次 step 发完，假流收到的体逐字节等于文件；回 "HTTP/1.1 204 No Content\r\n\r\n" → (204, None)
def test_classify_table():
    # 逐行对约定 F：("REJECTED" 不走这里)；(422,"SHA256_MISMATCH")→CONTENT；(422,"VALIDATION_FAILED")→SPLIT；
    # (401,"GRANT_INVALID")→RECLAIM；(401,"SIGNATURE_EXPIRED")→RESYNC；(401,"NONCE_REPLAYED")→RESIGN；
    # (401,"BAD_SIGNATURE")、(403,…)、(502,None)、(0,None)→LATER
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_camera_uplink.py -q`

- [ ] **Step 3: 写 `camera_uplink.py`** — 请求只用校验过的 ASCII 拼；通行证只放请求头、不进任何日志和错误码。回答头 ≤4096 字节、体 ≤16KB，超了算 `LATER`。

- [ ] **Step 4: 跑测试确认通过**

- [ ] **Step 5: 提交** — `git add firmware/ed1_v2/camera_uplink.py tests/test_ed2_camera_uplink.py`；`feat(firmware): ED2 相机照片签名上传，协议和收图服务一致`

---

### Task 5: 拍照轮次和上传队列 `camera_worker.py`

**Files:**
- Create: `firmware/ed1_v2/camera_worker.py`
- Test: `tests/test_ed2_camera_worker.py`

**Interfaces:**
- Consumes: Task 1 `CardStore`、Task 2 `Snapshot` / `Command` / `preset_path` / `clock_path`、Task 3 `Lan` / `Relay` / `mount_card`、Task 4 `Uplink` / `classify` / `Refused`
- Produces:
  - `load_settings(text: str) -> dict`（约定 A；不合格抛 `CameraError("CAMERA_SETTINGS_INVALID")`）
  - `attach(runtime, settings_path="/camera_settings.json", parts=None) -> CameraWorker | None`（没有设置文件回 `None`；`parts` 给测试注入假的存储、网口、继电器、相机、上传）
  - `CameraWorker.step(now_ms) -> None`（约定 G 的时间片；内部异常不往外抛，记进 `last_error`）
  - `CameraWorker.status() -> dict`：`{"phase", "round_at", "pending", "last_error", "last_photo": {"camera_no", "preset", "byte_size", "width", "height"}}`（不含密码）
  - `clock_trusted(runtime, clock) -> bool`、`beijing(utc_seconds) -> tuple`、`due_round(beijing_now, capture_hours, state) -> str | None`（约定 C）

测试用一个“假果园”夹具：假时钟（可快进）、假卡（Task 1 用 `tmp_path`）、3 台假枪机 + 1 台假球机（可设成不通、密码错、开机要 90 秒）、假继电器、假平台（照 `tests/farm/test_camera_intake_app.py` 的 `FakeRepository` 语义：同 `(camera_no, preset, captured_at, sha256)` 已传过回 `DONE`，记下收到的每张）。

- [ ] **Step 1: 写失败的测试**

```python
def test_full_round_bullets_during_dome_boot(orchard):
    # 清单 3 枪机 + 球机 10 个预置位；09:00 到点
    # 先合继电器，90 秒内拍完 3 台枪机，过 90 秒才连球机；共 13 张，全部到假平台，relay 最后是断开
    # 每张 round_at = 09:00+08:00，captured_at 在 [09:00, 09:50)；sha256 和卡上文件一致
def test_relay_off_mode_skips_relay_and_wait(orchard):
    # dome_relay=false：继电器从不被碰；球机不等开机，紧接枪机就拍
def test_wrong_password_tried_once_until_settings_change(orchard):
    # 2 号枪机密码错：09:00 那轮它收到 1 次带认证请求；11:00 那轮 0 次，两轮都上报 AUTH_FAILED
    # 换一份设置文件（设置版本变了）再 attach：13:00 再试一次
def test_dead_camera_does_not_block_others_and_relay_released(orchard):
    # 3 号枪机不通、球机一直连不上：其余照拍；上报 3 号 UNREACHABLE、球机每个预置位 UNREACHABLE；继电器断开
def test_power_cut_mid_round_resumes_without_duplicates(orchard):
    # 拍到第 5 张时“断电”（丢掉 worker 对象，只留卡）；再 attach：只拍剩下 8 张
    # 第 3 张已传完但 mark_sent 前断电：重启后再领单，假平台回 DONE；假平台总共只有 13 张不同照片
def test_backlog_uploads_oldest_first_after_wifi_returns(orchard):
    # WiFi 断 3 轮：照拍照存；恢复后上传顺序按 captured_at 从旧到新，每批 ≤20 张
def test_untrusted_clock_or_bad_card_never_shoots(orchard):
    # last_sync_ms=None：到点不拍、不领单；卡挂不上：不拍，这一轮每个视角上报 CARD_FULL
def test_step_respects_budget(orchard):
    # 一轮跑下来，任意一次 step 用时 ≤ 300ms + 一次连接（假时钟量）
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_camera_worker.py -q`

- [ ] **Step 3: 写 `camera_worker.py`** — 一个小状态机：`IDLE → (RELAY_ON) → SHOOT(目标i) / PRESET_MOVE / PRESET_WAIT / DOME_WAIT → RELAY_OFF → IDLE`；上传是另一条独立的线：`IDLE → CLAIM → PUT(j) → …`。每次 `step` 先推拍照（不在等待中时），时间片还有剩就推上传。上传失败按约定 F 退避；`RESYNC` 时把 `runtime.sync_due_ms` 设成现在。认证锁存 `state.json.auth_locked`，值是设置版本。清单缓存读写 `/ed1/state/camera-plan.json`。

- [ ] **Step 4: 跑测试确认通过**

- [ ] **Step 5: 提交** — `git add firmware/ed1_v2/camera_worker.py tests/test_ed2_camera_worker.py`；`feat(firmware): ED2 按清单定时拍照、断电续拍、积压补传`

---

### Task 6: 接进盒子程序和 ED2 的包

**Files:**
- Modify: `firmware/ed1_v2/multi_bus.py`（`SerialGroup.__init__` 加 `runtime=None`，`step` 末尾调相机）
- Modify: `firmware/ed1_v2/application.py:1900-1903`（只加一个实参 `runtime`）
- Modify: `firmware/ed1_v2/main.py:151-169`（缓存列表加 5 个模块名）
- Modify: `scripts/build_ed1_v2_bundle.py:35`（`MODEL_FILES["ED2-V1"]` 加 5 个文件）
- Test: `tests/test_ed2_multi_bus.py`、`tests/test_ed1_v2_bundle.py`

**Interfaces:**
- Consumes: Task 5 `attach(runtime) -> CameraWorker | None`、`CameraWorker.step(now_ms)`
- Produces: `SerialGroup(clock, ports, scheduler_class, bus_settings, derive_timing, first_bus, runtime=None)`；第一次 `step` 时才 `attach`，先 `os.stat("/camera_settings.json")`，没有这个文件就连 `camera_worker` 都不导入（`import camera_worker` 失败或 `attach` 出错都只记 `camera_error`，以后不再试）；`SerialGroup.camera`（`CameraWorker` 或 `None`，给检查脚本看状态）

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_ed2_multi_bus.py
def test_camera_crash_never_reaches_scheduler(rig):
    # 注入一个 step 必抛错的相机：SerialGroup.step 照常返回探头事件，不抛错；camera_error 记了原因
def test_no_settings_file_means_no_camera(rig):
    # 没有 /camera_settings.json：camera 是 None，网口、DO、TF 卡相关的假对象一次都没被碰
def test_probe_interval_not_stretched_by_camera(rig):
    # 30 秒周期的探头 + 一轮拍照（假时钟）：相邻两次读数间隔 ≤ 30 秒 + 1 秒
# tests/test_ed1_v2_bundle.py
def test_camera_files_only_in_ed2_package():
    # ED2 包含 5 个 camera_*.py，总大小 ≤ 262144、每个 ≤ 65536；ED1 包不含任何 camera_*，总大小 ≤ 131072
```

- [ ] **Step 2: 跑测试确认失败** — `uv run --frozen --extra dev pytest tests/test_ed2_multi_bus.py tests/test_ed1_v2_bundle.py -q`

- [ ] **Step 3: 改 4 个文件** — 相机放在本路探头读完、返回事件之前调用，用 `try/except Exception` 包住。`application.py` 除这个实参外一个字节都不动。

- [ ] **Step 4: 跑测试确认通过，并量包** — 同上命令 PASS；再跑 `uv run --frozen python scripts/build_ed1_v2_bundle.py <临时目录> --version 2.3.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py` 和 ED1 的同一条（`--target-hardware ED1-V2 --vendor-firmware 2.1.6`），把两个 `TOTAL_SIZE` 写进提交说明。`uv run --frozen --extra dev pytest tests/test_ed2_*.py tests/test_ed1_v2_*.py tests/test_box_*.py -q` 全过（ED1 断言不放宽）。

- [ ] **Step 5: 提交** — `git add` 上面 6 个文件；`feat(firmware): 相机模块接进 ED2 主循环和程序包`

---

### Task 7: 后台“相机设置”（经 USB 写进盒子）

**Files:**
- Create: `admin-web/src/boxCamera.ts`、`admin-web/src/devices/dialogs/BoxCamera.tsx`
- Modify: `admin-web/src/gatewaySerial.ts`（加 `writeCameraSettings`）、`admin-web/src/devices/BoxPage.tsx:39`（动作表加 `camera`，只对型号 `ED2-V1` 的盒子显示，标题“相机设置”）
- Test: `admin-web/src/boxCamera.test.ts`、`admin-web/src/devices/dialogs/BoxCamera.test.tsx`

**Interfaces:**
- Produces:
  - `type CameraSettings = { user: string; password: string; lanAddress: string; domeRelay: boolean; relayDo: 1 | 2; domeBootS: number; presetWaitS: number }`；`DEFAULT_CAMERA`（`admin`、空密码、`192.168.50.100`、`false`、`1`、`90`、`8`；球机默认一直通电，用户 12-19 现场就是这样）
  - `cameraProblem(s: CameraSettings): string | null`（约定 A 的规则，中文提示）
  - `cameraFile(s: CameraSettings): string`（约定 A 的 JSON，键名照约定 A；末尾加 32 个随机的空格或制表符再换行，每次写出的字节都不同，同一个密码重写也能解开认证锁）
  - `GatewaySerial.writeCameraSettings(s: CameraSettings): Promise<void>`：照 `rewriteWifi` 的做法，先认出插着的就是这台盒子（复用 `BoxWifiDialog` 的 `recognize` / `isSameBox` 逻辑），写 `/camera_settings.tmp` → 在盒子上 `json.loads` 并核对 `schema` 和键 → 改名成 `/camera_settings.json` → `machine.reset()`。
- 对话框字段：相机用户名、相机密码、盒子网口地址、“球机由继电器供电”（是 / 否）、选“是”时出现 DO 通道和开机等待秒数、预置位等待秒数。按钮“写进盒子”。成功提示“已写进盒子，盒子正在重启”。

- [ ] **Step 1: 写失败的测试**

```ts
test('camera settings are written literally and never leave the browser', async () => {
  // 密码含引号、反斜杠、$&：盒子收到的 JSON 解析后逐字相同
  // 期间 fetch 被调用的所有请求体、console 输出、localStorage/sessionStorage 里都没有这串密码
})
test('rejects bad input before touching the box', () => {
  // 密码 7 位、网口地址 192.168.50.300、开机等待 301 秒 → cameraProblem 给出提示，串口一次都没写
})
test('camera action only shows for ED2 boxes', () => {
  // ED1-V2 的盒子页动作里没有“相机设置”；ED2-V1 的有
})
```

- [ ] **Step 2: 跑测试确认失败** — `cd admin-web && npx vitest run src/boxCamera.test.ts src/devices/dialogs/BoxCamera.test.tsx`

- [ ] **Step 3: 写代码** — 不加新样式，沿用 `WifiFields` 的输入框和 `Dialog`。密码输入框 `type="password"`、`autoComplete="off"`。不新增后端接口。

- [ ] **Step 4: 跑测试和类型检查** — 同上 + `npm run typecheck`，期望全过

- [ ] **Step 5: 提交** — `git add` 上面 6 个文件；`feat(admin-web): 盒子页加“相机设置”，经 USB 写进盒子`

---

### Task 8: 改 ED2 设计稿、写实物检查脚本

**Files:**
- Modify: `docs/plans/ED2_GATEWAY_DUAL_RS485_DESIGN_20261208.md`（§2“这次不做”、§5.3“体积预算”、§6 第 3 条）
- Modify: `docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md`（§1 加“现场实况”一条）
- Create: `firmware/ed2_checks/camera_1b_check.py`

**Interfaces:**
- Consumes: Task 1–6 的模块（检查脚本从 `/ed1/apps/<当前槽>/` 导入，和正式程序是同一份）

- [ ] **Step 1: 改 ED2 设计稿** — §2 把“开关量输入输出（DI/DO）……TF 卡”改为“……（**装果园摄像头的盒子例外**：用网口连相机、DO 控球机继电器、TF 卡存照片，见 `ORCHARD_CAMERA_DESIGN_20261210.md` 和 `ORCHARD_CAMERA_PHASE1B_PLAN_20261218.md`；没有 `/camera_settings.json` 的 ED2 一样不碰）”；“ED2 走 4G、走网口上网”保留（网口只连相机、不上网）。§5.3 体积预算加一句：相机模块 5 个文件只进 ED2 的包，加上后 ED2 包实测 X 字节（Task 6 的数），上限仍是 256KB。§6 第 3 条补“网口和 WiFi 同时开已于 2026-12-17、12-18 在实物上验证”。文首状态行不改。同时在 `ORCHARD_CAMERA_DESIGN_20261210.md` §1 末尾加一条“现场实况（用户 2026-12-19）”：中间杆 1 台球机 + 地里 2 台枪机；球机直接插 12V 交换机取电、一直通电（替换 12-10“球机只在拍照时通电”）；中间杆没有 220V。正文其余“3 台枪机”“每轮 13 张”的字样不逐处改，以这一条为准。

- [ ] **Step 2: 写检查脚本** — 顶部只有开关，不写任何密码（密码从盒子上的 `/camera_settings.json` 读）。按 Task 9 的表依次做，每一项打印“通过 / 没通过 + 数字”，最后打印小结；不打印密码、钥匙、通行证。用 `ast.parse` 过一遍（`uv run --frozen python -c "import ast,sys;ast.parse(open(sys.argv[1]).read())" firmware/ed2_checks/camera_1b_check.py`），并确认 `tests/test_box_error_classes.py` 仍过（必要时把 `firmware/ed2_checks` 加进它的扫描目录）。

- [ ] **Step 3: 提交** — `git add docs/plans/ED2_GATEWAY_DUAL_RS485_DESIGN_20261208.md docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md firmware/ed2_checks/camera_1b_check.py`（以及改过的测试）；`docs(ed2): 装摄像头的盒子用网口、DO、TF 卡；加相机实物检查脚本`

---

### Task 9: 全量测试、实物验证（用户用 Thonny 在真盒子上跑）、验收记录

**Files:**
- Create: `docs/plans/ORCHARD_CAMERA_PHASE1B_ACCEPTANCE_20261218.md`

- [ ] **Step 1: 本机全量** — `uv run --frozen --extra dev pytest tests --ignore=tests/farm -q`（对照 `scripts/ci/known_failures.txt`）；`cd admin-web && npx vitest run && npm run typecheck`。结果写进验收记录。

- [ ] **Step 2: 打候选包** — Task 6 那条 ED2 打包命令，输出到 `release/`（不进 git），记下 `MANIFEST_SHA256` 和大小。

- [ ] **Step 3: 用户在装相机的 ED2 上做（不连平台的部分）** — Thonny 打开 `firmware/ed2_checks/camera_1b_check.py` 按 F5（软重启不跑 `main.py`，脚本自己建模块）。两种做法：
  - **做法一（不装新程序包，现场盒子照跑已发布的 2.2.0-ed2）**：1）Thonny 里在盒子上建文件夹 `/camtest`，把 `firmware/ed1_v2/` 的 `camera_dahua.py`、`camera_hw.py`、`camera_store.py`、`camera_uplink.py`、`camera_worker.py` 这 5 个文件复制进去（相机文件另外只用到 `control_runtime.py`、`network_runtime.py`，这两个和 2.2.0-ed2 的完全一样，用盒子上原有的；检查脚本用到的 `board_ed2.py`、`template_codec.py`、根目录 `main.py` 也用原有的）；2）把 `firmware/ed2_checks/camera_settings.example.json` 另存到盒子上为 `/camera_settings.json`，把 password 的占位文字换成相机密码（后台“相机设置”还没上线，先手写；占位文字没换时脚本会提示）；3）脚本顶部改成 `MODULE_DIR = "/camtest"`；4）按 F5；5）做完按盒子的复位键（或拔插电），回到正式程序。`/camera_settings.json` 对 2.2.0-ed2 没有影响：那个版本的盒子程序里没有任何地方读它（已在 origin/main `387e38af` 和发布基线 `2c96f62` 的 firmware 里查过，都没有 `camera_settings`）。
  - **做法二（装本期程序包）**：按包里 `安装说明.md` 用 Thonny 装到 ED2；用后台“相机设置”写入设置（或照做法一第 2 步手写）；`MODULE_DIR` 留空，脚本用当前程序槽里的相机模块。
  - 第 4 步要用正式程序拍照、上传，**必须先装本期程序包**（做法二）；做法一只够第 3 步。

  逐项：

| 项 | 通过标准 |
|---|---|
| TF 卡挂载 | `/sd` 挂上，能写读删；剩余空间约 58GB 以上。挂不上：报 slot 号和错误。卡是新卡、出厂 exFAT：检查脚本顶部开关 `FORMAT_CARD = False`，用户改成 `True` 才**尝试**在盒子上格式化（只在卡被认成不是 FAT 时、且用户把开关打开才格式化；装过正式程序、可能存着没传完照片的卡，不要打开这个开关，先插 Mac 看能不能读；固件没有格式化功能、或格式化失败——官方 MicroPython 的 `VfsFat.mkfs` 只建 FAT12/16，64GB 卡会失败——就用 USB 读卡器插 Mac，在“磁盘工具”里选整张卡抹掉，格式选“MS-DOS (FAT)”、方案选“主引导记录”）。其他挂不上的情况一律不格式化 |
| 球机 | 一直通电（插交换机）；转 3 个预置位，每个都拍到、画面不同 |
| 连续 100 张不重启 | 3 台（2 枪机 + 球机）轮流取 100 张，全部完整；每张打印宽、高、字节数；剩余内存不持续下降 |
| 边收边写卡、边算指纹 | 卡上文件的 sha256 和收的时候算的一致（100 张抽 10 张在电脑上复算） |
| 照片大小 | 如果宽高不是 2560×1440 左右、或每张不到 200KB：在相机网页里把抓图设成 400 万像素、画质中档，再跑一次 |
| 连不通的相机 | 顶部 `UNREACHABLE_TEST` 填一个没人用的 `192.168.50.x` 才测：对它取一次图，一小步最长 ≤ 3500 毫秒；超过就是固件不守 connect 超时（约定 G 的 3 秒例外不成立） |
| 正式程序拍一轮（不连平台） | 用正式程序的 `CameraWorker` 按脚本顶部的相机拍一轮（不取清单、不上传、不给相机对时，照片写在 `/sd/camcheck/worker/`）：每个视角都拍到；打印 `max_step_ms`（这一轮 `step` 最长用时），超过 1 秒记进验收记录 |
| 相机不卡读数循环（脚本自测） | 接一只土壤探头，脚本在自己的循环里每 30 秒读一次、同时拍照，最长间隔 ≤ 31 秒。这不是正式调度，正式的探头间隔在第 4 步验 |

- [ ] **Step 4: 上传联调（要用户先同意，见“需要你定的”第 5 条）** — 前提：这台盒子已装本期程序包（第 3 步的做法一不够，正式程序里要有相机模块）；后台登记了这台盒子的相机和视角。这台盒子的上传专用钥匙第 1 期上线时已装好。

| 项 | 通过标准 |
|---|---|
| 取清单 | 盒子打印的相机数、视角数和后台登记的一致 |
| 一轮 2 + 球机预置位数张 | 后台照片墙这一轮“收齐” |
| HTTPS 传 800KB 左右的照片 | 成功，记下每张用时 |
| 拍到一半拔电 | 重新上电后只补拍没拍的；后台这一轮没有重复照片 |
| 传到一半拔电 | 重新上电后补传；后台没有重复照片 |
| 断 WiFi 一小时 | 照拍照存；恢复后从旧到新补齐 |
| 探头间隔（正式程序） | 冷重启后，一轮拍照期间看平台上这台盒子探头的读数间隔：探头读数最长间隔 ≤ 32 秒（领单、取清单一次约 1 秒的阻塞已接受），同时记下 max_step_ms |
| 密码故意填错一次 | 这台只被请求 1 次，后台显示“认证失败”；改回正确密码后恢复 |

- [ ] **Step 5: 写验收记录并提交** — 照第 1 期验收记录的格式：做了什么、结果、没做的。`git add docs/plans/ORCHARD_CAMERA_PHASE1B_ACCEPTANCE_20261218.md`；`docs(camera): 第1B期本机和实物验收记录`

---

## 我替你定的（可以推翻）

1. 相机挂在 ED2 专用的 `SerialGroup.step()` 末尾，不在 `application.py` 里加新逻辑：ED1 的包只剩 132 字节，`application.py` 两种包都带。
2. 相机密码和球机供电方式等现场设置存在盒子上单独的 `/camera_settings.json`，不写进 `device_config.py`：改 `device_config` 的模板会改变已登记安装包的模板指纹。
3. 填相机设置放在后台盒子页的“相机设置”（接 USB），不放进“加盒子”向导：装机流程不用改，和“改 WiFi”同一套做法。写完盒子自动重启生效。
4. 写设置时不让盒子先试一次密码：试错会消耗相机的“错几次就锁”次数。密码错由第一轮拍照发现、只试一次、上报“认证失败”。
5. 球机由继电器供电时，**等球机开机的那段时间先拍枪机**，球机通电时间不变、一轮更快结束。
6. 一轮只在整点后 50 分钟内开始，错过不补拍（平台只收整点后 1 小时内拍的）。
7. 照片不完整当场重抓 1 次；超过 3MB 的不传、不上报原因（平台四个原因码都不贴切），盒子状态里记。
8. 卡剩余 < 1GB 删最旧一天的已传照片；删光仍 < 100MB 停拍报“卡满”。卡挂不上也按“卡满”上报。
9. 上传失败退避 60 秒起、翻倍、最多 30 分钟；相机清单每 6 小时取一次，存在盒子闪存里。
10. 相机每次最多占 300 毫秒；连不通的相机一次最多卡 3 秒；取清单、领单和卡上整理等几件事是已知例外（见约定 G）。
11. 每天第一轮拍完给相机对一次时，失败不影响拍照。
12. 认证锁按“设置文件内容”解：重新写过密码才再试那台相机（后台每次写出的文件末尾空白都不同，同一个密码再写一次也算内容变了）。
13. DO 通道到引脚的对应、TF 卡 slot 先写成待填常量，实物确认后填进代码（再走一次审查），没填时继电器不动作、球机按一直通电处理。
14. 本期不碰夜间闯入（第 4 期），但上传队列按“种类”字段走，以后插队的闯入照片不用改存储格式。

## 需要你定的

已答（用户 2026-12-19）：`.101`、`.102` 是两台枪机，`.105` 是中间球机；球机直接插交换机取电（一直通电）；TF 卡是新买的 64GB 卡，出厂 exFAT，要格式化成 FAT32。现场 = 中间 1 台球机 + 地里 2 台枪机。

已答（用户 2026-12-20）：

1. **照片分辨率**：先不改。枪机 1080P、球机 1440P，画质 5/6。
2. **上传联调连正式平台**：用另建的测试地块“相机测试”。它在龙眼园基地里，测试照片会出现在这个基地的照片墙上（照片表只追加，传上去删不掉）。
3. ED2 包上限：已在 ED2 接入时定为 256KB 并上线，加相机后估计约 170KB，**不用再定**，这里只是告知。

TF 卡格式化：在盒子上格式化不成（官方固件只建 FAT12/16）。要用 USB 读卡器把卡插到 Mac，在“磁盘工具”里选整张卡，格式选“MS-DOS (FAT)”、方案选“主引导记录”。

## 验证记录

（实施时填写：每个任务跑过的命令、结果。）

- **相机一小步实测用时（实物 ED2，2026-12-20）**：
  - 检查脚本自己的取图循环连拍 100 张时，一小步最长 366–382 毫秒，超过 `STEP_BUDGET_MS = 300` 毫秒的预算；检查脚本一次没插 TF 卡的运行里打印过最长 1,312 毫秒（是哪段循环、哪一步还没查）。
  - 正式 `CameraWorker.step` 的 `max_step_ms`：TF 卡检查里不连平台拍一轮 5/5 张，382 毫秒；上传联调不用 TF 卡、连正式平台 5/5 张传上，1,067 毫秒，这次运行包括领单和取清单的 HTTPS 请求，最长那一步是哪个动作没有单独量。
  - 领单和取清单仍是一次走完、会卡住盒子（约定 G 的已知例外）。正式程序装到盒子以后，再看平台上探头读数的间隔，判断这 1 秒左右的阻塞能不能接受。
  - 约定 G 原写的“每一小步只用约 20 毫秒探回答”按 esp32 固件实际约 100 毫秒，已在 §G 改成实测口径。
- **TF 卡检查（实物 ED2，2026-12-20）**：卡在 Mac 上格式化成 FAT32、方案为主引导记录；写读删正常，连拍 100 张内存平稳；检查脚本自测读探头最长间隔 30.4 秒。
