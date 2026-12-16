# 新盒子 ED2 接入 + 两路 485 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** HaaS506-ED2 能用“加盒子”向导装机、走 WiFi 上线，两路 485 都能接探头并把读数传进平台；ED1 的行为不变。

**Architecture:** 数据库加“型号表 + 核对记录表”，装机、能力上限、总线清单、程序包上限都查它。盒子程序仍是一份源码：ED2 的板级代码和多路管理放在两个新文件里，只打进 ED2 的包；ED1 继续走原来的单路代码。WiFi 名称和密码只在浏览器和盒子之间走，不经过服务器。

**Tech Stack:** PostgreSQL plpgsql；Python 3.11 / FastAPI / psycopg 3；MicroPython 1.30（盒子）；React 19 + TypeScript + Vitest + Web Serial。**不新增任何依赖。**

**Spec:** `docs/plans/ED2_GATEWAY_DUAL_RS485_DESIGN_20261208.md`（下称“设计”，2026-12-14 批准）。

## Global Constraints

- 整件事 **L2**。合并、执行迁移、登记程序包、发布，每一项都要用户当次同意。本计划的开发部分（Task 1–8）只到“本地做完、验证通过、本地提交”为止，不推送。
- ED1 的程序包必须 ≤ **131072** 字节；现在是 129348，只剩 1724。`application.py`、`network_runtime.py` 的改动要尽量小，新逻辑放新文件。单文件上限 65536 不变。
- `firmware/ed1_v2/config.example.py` **一个字节都不改**（sha256 以 `c84b28713b55` 开头）。线上装机服务加载的是它更早的一版（提交 a1d520f，`cda07c70dfa2…`，在 `/opt/huahai-iot-platform/firmware/ed1_v2/`），唯一已登记的 ED1 安装包（程序 1.1.0）认的就是那一版：**上线时不能用仓库这份去覆盖它**。
- 现场 ED1 的 `main.py`、`app_slots.py`、`credential_store.py` 不随远程升级更新，所以 `network_runtime.py` 在 ED1 上不得依赖这三个文件的新内容。
- 现有 ED1 测试的断言不放宽；只允许把写死的值换成“名单里 ED1 那一行”。
- WiFi 名称和密码：不发给服务器、不写日志、不进报错文字、不存浏览器存储。
- 必须校验服务器证书和域名，连不上就失败，不许退回不校验。
- 只认核对过的盒子：不在名单里的型号或厂家固件一律不写入任何文件。
- 仓库是公开的：提交里不能有密钥、真实盒子编号、真人姓名、WiFi 名称和密码。
- 每个任务只写能证明主流程和安全边界的少量用例，只跑相关测试文件；全量测试只在 Task 8 跑一次。
- 每个任务：Opus medium 写，Opus high 审；互不冲突的并行，各用各的 worktree；整支分支最后由 Opus xhigh 审一次。
- 提交信息 `type(scope): 摘要`，末尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. **WiFi 名称或密码含中文、引号、反斜杠、`$&`** → 写进盒子的内容一字不差。Task 5 `writes wifi credentials literally`。
2. **盒子还没加探头，先把某一路改成 4800** → 能保存，之后加探头时这一路显示 4800（这类土壤探头出厂就是 4800；手头两只 2026-12-14 已改成 9600）。Task 4 `test_bus_settings_saved_before_first_probe`。
3. **第 2 路杂字节恰好等于探头地址** → 仍能读出正确的数，不错位。Task 2 `test_stray_byte_equal_to_address`。
4. **ED1 盒子收到两路配置** → 和现在一样拒绝，继续按旧配置采集。Task 3 `test_ed1_still_rejects_two_buses`。
5. **两路上各有一只地址 1 的探头** → 读数、诊断、改地址各归各的，不串。Task 2 `test_same_address_on_both_ports`。

## 和设计稿不同的地方

| 设计稿 | 计划 | 为什么 |
|---|---|---|
| 新增接口 `GET /gateway-hardware-profiles` | 不新增；现有的安装包列表接口多返回型号信息 | 没有安装包的型号本来就装不了。少一个接口，上线时不用改两层 nginx |
| 型号表 3 列 | 再加 `network_mode`、`uid_source`、`max_package_bytes` | 联网方式、编号取法、包上限都按型号定，放一处 |
| 多路管理“一圈读完所有路再合并返回” | **每圈只读一路，轮着来** | 读数时间是读完那一圈才打上的，合并返回会让第 1 路的时间被第 2 路拖后。轮着来不用改 ED1 共用的代码 |
| 上线消息里带型号（可选加固） | 不做 | 型号本来就是服务器写进盒子的，报回来等于照抄。改成 ED2 程序启动时核对自己是不是 ED2 |
| 第 4 步先在测试环境联调，再上线 | 分两段：先不连平台，在实物上验硬件和程序；平台上线后，在正式平台的测试塘联调 | 盒子程序把服务器地址写死为正式域名（`network_runtime.py:21-25`、`:678-683`，防止被指到别处）。搭测试服务器要另做一套改过地址的程序包，还要本机跑齐消息服务、证书、下载服务。**这一条需要用户点头** |

## 查实的现状（main c0c6b87，分支合并提交 0d17c5b）

- 装机状态机两份函数体：`admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)`（prosrc md5 `03cb8fd8a679e857e49e6cb588f1c286`）、`admin_rpc.gateway_initial_onboarding_mutate_core`（同参数，md5 `6db194233f0cc08f252e98855f7bb3a9`）。两份里要换的文字相同：“检测”一步和“准备”里的准入判断。“准备”已经会核对安装包的型号和厂家固件与检测结果一致（`APP_RELEASE_NOT_COMPATIBLE`）。
- 首次接入：`admin_rpc.sensor_initial_bundle`（md5 `9cd38e59d1a8f00ee5f7562eb0f79283`）、`sensor_initial_validate`（md5 `9b7e0d0beb9170f5a522c4ff3a9c0d47`）各有一处写死的单路清单。
- 配置快照由三个函数拼同一段 JSON：`sensor_configuration_get_pre_collection_066`、`sensor_configuration_get_pond_core_097`、`sensor_initial_get_core`，都含 `'payload_hash',v.payload_hash,`。
- 配置只从 `sensor_configuration_save*` 写进 `iot.sensor_configuration_versions`（线上结构里共 3 处 INSERT）；空 `devices` 能保存。
- 盒子试运行新程序的 30 秒内，`scheduler.step` 抛一次错就自动退回旧程序（`application.py:613-627`）。
- 上线消息 `capabilities` 是最多 64 项的自由字典。
- ED1 安装包除程序外约 106 KB（`app_slots.py` 60.8 KB、`main.py` 13.8 KB 等），整套上限 393216，所以程序包上限最多能给到约 256 KB。
- MicroPython 的串口命令行没有流控；ED1 是芯片自带 USB，ED2 经 CH341 转串口，一次发太长会丢字。网页现在一次发 2.5 KB 的检测脚本。
- 迁移编号：110–116 已用，120–129 留给果园摄像头，本期用 **130、131**。

## 文件分工

| 文件 | 负责什么 |
|---|---|
| `sql/baseline/next/130_gateway_hardware_models.sql` + `rollback/…_down.sql` | 名单表、安装包外键、登记函数、两份状态机、安装包列表 |
| `sql/baseline/next/131_gateway_multi_bus.sql` + `rollback/…_down.sql` | 总线清单函数、配置触发器、首次接入、快照加 `bus_ids`、程序包上限 |
| `firmware/ed1_v2/board_ed2.py`（新） | ED2 引脚、上电、收发切换、滤杂字节 |
| `firmware/ed1_v2/multi_bus.py`（新） | 多路管理，对外和 `SerialScheduler` 一样 |
| `firmware/ed1_v2/config.v2.example.py`（新） | ED2 和以后新 ED1 包用的配置模板 |
| `admin-web/src/boxModels.ts`（新） | 型号匹配、型号显示文字 |
| `admin-web/src/boxWifi.ts`（新） | 把 WiFi 填进配置、校验、生成试连脚本 |
| `admin-web/src/busName.ts`（新） | 总线中文名 |

## 先后

| 批次 | 任务 | 说明 |
|---|---|---|
| 0 | Task 0 | 线上只读核对，没做完不写迁移的标记核对部分 |
| 1 | Task 1、Task 2 | 同时做 |
| 2 | Task 3（要 1、2）、Task 4（要 1）、Task 5（要 1） | 同时做 |
| 3 | Task 6（要 4） | |
| 4 | Task 7（要 3、5） | 用户操作实物；可以和 Task 6 同时 |
| 5 | Task 8 → Task 9 | 顺序做，Task 9 每一步先问用户 |

---

### Task 0: 线上只读核对（需要用户允许连线上库）

**Files:** 不改文件；结果记进本文件末尾“线上核对结果”。

只执行 SELECT，走现有只读通道，不输出任何密码、盒子编号。

- [x] **Step 1: 查下面几项**（2026-12-14 已做，结果见文末）

| 查什么 | 期望 | 不符合怎么办 |
|---|---|---|
| 上面 4 个函数的 `md5(prosrc)` | 与本文件一致 | 停。以线上函数体为准重写迁移里的标记 |
| 三个快照函数、`sensor_app_release_register`、`gateway_install_bundle_register` 里要替换的文字各出现几次 | 与 Task 1、4 写的次数一致 | 同上 |
| `iot.sensor_configuration_versions` 最新版里用过哪些 `bus_id` | 只有 `rs485-1` | 有别的也能走（触发器允许沿用旧名），记下来给 Task 4 加一条用例 |
| `iot.gateway_install_bundles` 的约束名、行数、各行 `template_sha256` | 约束名同本文件，指纹都是 `c84b28713b55…` | 指纹不止一种时，装机服务要同时加载对应的模板 |
| 有配置、但没有 `iot.sensor_app_gateway_capabilities` 行的盒子数 | 记录数量 | 这些盒子按一路处理 |
| 正在进行中的装机（phase 不在 READY / CANCELLED / EXPIRED） | 记录数量 | 上线那天再查一次 |

---

### Task 1: 型号名单 + 装机后端（130、接口、装机服务、脚本）

**Files:**
- Create: `sql/baseline/next/130_gateway_hardware_models.sql`、`sql/baseline/next/rollback/130_gateway_hardware_models_down.sql`、`firmware/ed1_v2/config.v2.example.py`
- Modify: `src/huahai_iot_admin/gateway_onboarding.py:42-50`、`src/huahai_iot/gateway_onboarding_service.py:190-330,335-480`、`scripts/run_gateway_onboarding_service.py:34,53`、`scripts/register_gateway_install_bundle.py:18-23`、`deploy/gateway-onboarding/huahai-gateway-onboarding.service.example`
- Test: `tests/farm/test_gateway_hardware_130_postgres.py`（新）、`tests/admin/test_gateway_onboarding.py`、`tests/farm/test_initial_gateway_onboarding_postgres.py`

**Interfaces:**
- Produces（表）:
  - `iot.gateway_hardware_models(hardware text PK, display_name text, bus_ids jsonb, network_mode text CHECK IN ('LTE','WIFI'), uid_source text CHECK IN ('UNIQUE_ID','WIFI_MAC'), max_package_bytes integer)`
  - `iot.gateway_hardware_profiles(hardware text FK, vendor_firmware text, uname_machine text UNIQUE, min_free_bytes bigint, status text CHECK IN ('ACTIVE','RETIRED'), PRIMARY KEY(hardware, vendor_firmware))`
- Produces（接口）: `GET /gateway-install-bundles` 每行多出 `display_name, network_mode, uid_source, bus_ids, uname_machine, min_free_bytes`；只列核对记录为 `ACTIVE` 的。`POST …/probe` 请求体多一个可选字段 `uname_machine`。
- Produces（Python）: `PrivateDelivery.__init__(connect, *, mqtt_directory, control_directory, config_templates: Sequence[str])`。

两张表的初始数据：

| hardware | display_name | bus_ids | network_mode | uid_source | max_package_bytes |
|---|---|---|---|---|---|
| `ED1-V2` | `ED1 V2` | `["rs485-1"]` | `LTE` | `UNIQUE_ID` | 131072 |
| `ED2-V1` | `ED2 V1` | `["rs485-1","rs485-2"]` | `WIFI` | `WIFI_MAC` | 262144 |

| hardware | vendor_firmware | uname_machine | min_free_bytes | status |
|---|---|---|---|---|
| `ED1-V2` | `2.1.6` | `HaaS506-ED1 module V2.1.6 with ESP32S3` | 524288 | ACTIVE |
| `ED2-V1` | `0.1.1` | `HaaS506-ED2 module V0.1.1 NONE with ESP32S31` | 1572864 | ACTIVE |

- [ ] **Step 1: 写数据库用例**（沿用 `test_initial_gateway_onboarding_postgres.py` 的 `maps_scene` 和 `bundle_fixture`；需要数据库，本地跑）

```python
def test_130_probe_rules(scene):
    # 旧网页不带 uname：只放行 ED1 2.1.6
    assert probe(scene, ED1).phase == "DETECTED"
    assert probe(scene, {**ED1, "uname_machine": ED1_UNAME}).phase == "DETECTED"
    assert probe(scene, {**ED2, "uname_machine": ED2_UNAME}).phase == "DETECTED"
    for bad in (
        ED2,                                                   # ED2 必须带自报字符串
        {**ED2, "uname_machine": ED1_UNAME},                   # 字符串和型号对不上
        {**ED2, "uname_machine": ED2_UNAME + " "},             # 整串相等才算
        {**ED2, "vendor_firmware": "0.1.2", "uname_machine": ED2_UNAME},
        {**ED2, "uname_machine": ED2_UNAME, "free_bytes": 1572863},
        {**ED1, "free_bytes": 524287},
    ):
        assert_reason(lambda: probe(scene, bad), "ONBOARDING_DEVICE_NOT_COMPATIBLE")

def test_130_retired_profile_is_refused(scene): ...        # RETIRED → 检测拒绝；安装包列表里没有它
def test_130_ed2_cannot_take_ed1_bundle(scene): ...         # 检测为 ED2，准备选 ED1 包 → APP_RELEASE_NOT_COMPATIBLE
def test_130_register_unknown_profile_is_refused(scene): ...# target_hardware='ED3-V1' → INSTALL_BUNDLE_INVALID
def test_130_both_state_machines_changed(scene): ...        # 两份函数体都不再含 'ED1-V2' 以外条件下的写死判断：
                                                            # 普通接入和首次接入各跑一遍 ED2 检测
def test_130_rollback_restores_bodies_and_refuses_after_ed2(scene): ...
    # 没有 ED2 包：回退后两份 md5 等于本文件记录的值；登记过 ED2 包：回退报错且什么都没改
```

- [ ] **Step 2: 跑，确认失败** — `uv run pytest tests/farm/test_gateway_hardware_130_postgres.py -q`，期望 FAIL（表不存在）。

- [ ] **Step 3: 写 130 迁移**（照 096 / 153 的写法：`pg_get_functiondef` → 核对标记次数 → `replace` → `EXECUTE`，次数不符就 `RAISE` 中止；`lock_timeout 5s`、`statement_timeout 30s`；可重复执行）

  1. 建两张表、插入上面的行（`ON CONFLICT DO NOTHING`）；`REVOKE ALL … FROM PUBLIC`，`GRANT SELECT` 给 `huahai_admin_data_rpc_owner`、`huahai_config_dispatch_owner`、`huahai_gateway_onboarding_worker`。
  2. `iot.gateway_install_bundles`：删 `gateway_install_bundles_hardware_check`、`gateway_install_bundles_vendor_firmware_check`，加外键 `gateway_install_bundles_profile_fkey (hardware, vendor_firmware) → iot.gateway_hardware_profiles`。
  3. 新函数（属主 `huahai_admin_data_rpc_owner`，不授给任何登录角色），两份状态机共用：

```sql
CREATE FUNCTION iot.gateway_probe_accepted(probe jsonb) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog','iot' AS $$
  SELECT EXISTS (SELECT 1 FROM iot.gateway_hardware_profiles p
    WHERE p.status = 'ACTIVE'
      AND p.hardware = probe->>'hardware' AND p.vendor_firmware = probe->>'vendor_firmware'
      AND coalesce((probe->>'free_bytes')::bigint, 0) >= p.min_free_bytes
      AND (p.uname_machine = probe->>'uname_machine'
           OR (probe->>'uname_machine' IS NULL AND p.hardware = 'ED1-V2' AND p.vendor_firmware = '2.1.6')))
$$;
```

  4. 两份状态机各换两处（每个标记在每份函数体里恰好出现 1 次）：
     - 检测：`body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'` → `NOT iot.gateway_probe_accepted(body)`；同一句里的 `OR coalesce((body->>'free_bytes')::bigint,0)<524288` 删掉。
     - 准入：`s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'` → `NOT iot.gateway_probe_accepted(s.probe)`；后面的 `OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288` 删掉。
  5. `operator_rpc.gateway_install_bundle_register`：三行写死的判断换成 `m->>'vendor_firmware_min' IS DISTINCT FROM m->>'vendor_firmware_max' OR NOT EXISTS(… profiles WHERE hardware=m->>'target_hardware' AND vendor_firmware=m->>'vendor_firmware_min' AND status='ACTIVE')`；另外两处 `'ED1-V2'`、`'2.1.6'` 换成 `m->>'target_hardware'`、`m->>'vendor_firmware_min'`。
  6. `admin_rpc.gateway_install_bundles()`、`gateway_initial_install_bundles(uuid)`：`CREATE OR REPLACE`，保留原权限检查，联两张名单表多取上面 6 列，只取 `ACTIVE`。

- [ ] **Step 4: 写回退脚本**：有 `hardware <> 'ED1-V2'` 的安装包或装机记录（`probe->>'hardware'`），或者型号不是 `ED1-V1` / `ED1-V2` 的能力行，就 `RAISE` 中止（线上本来就有一台 ED1-V1，不能算）；否则反向替换、恢复两条 CHECK、删外键、函数、两张表。文件头写清“先回代码，再回 131，最后 130”。

- [ ] **Step 5: 写新配置模板** `config.v2.example.py`：复制 `config.example.py`，只改三处——`HARDWARE` 允许 `("ED1-V1","ED1-V2","ED2-V1")`；`HARDWARE == "ED2-V1"` 时 `NETWORK_MODE` 必须是 `"WIFI"`；报错文字里的 “ED1” 改成 “gateway”。

- [ ] **Step 6: 写后端用例**（`tests/admin/test_gateway_onboarding.py`，不需要数据库）

```python
def test_delivery_fills_config_from_bundle_model():
    cfg = delivered_config(hardware="ED2-V1", vendor_firmware="0.1.1", network_mode="WIFI", template=NEW)
    assert cfg.HARDWARE == "ED2-V1" and cfg.VENDOR_FIRMWARE == "0.1.1" and cfg.NETWORK_MODE == "WIFI"
    assert cfg.WIFI_SSID == "" and cfg.WIFI_PASSWORD == ""
    with pytest.raises(ValueError):
        cfg.validate()                         # 浏览器没填 WiFi 之前盒子不会启动

def test_delivery_picks_template_by_fingerprint(): ...   # ED1 旧包 → 旧模板，逐字节与改动前相同；未知指纹 → REVIEWED_INSTALL_BUNDLE_MISMATCH
def test_hello_records_bundle_hardware_and_updates(): ...# 同一台盒子先 ED1 后 ED2 → 能力行变成 ED2-V1 / 0.1.1
def test_probe_dto_accepts_new_model_and_rejects_junk(): ...# hardware="ED2-V1" 通过；"ED2 V1"、超长 uname → 422
def test_register_script_accepts_ed2_bundle(tmp_path): ...  # load_bundle 不再只认 ED1；下限≠上限仍拒绝
```

- [ ] **Step 7: 实现**
  - `Probe`：`hardware: str` 按 `^[A-Z0-9][A-Z0-9-]{0,31}$`，`vendor_firmware: str` 按 `^[0-9]+(\.[0-9]+){0,3}$`，`uname_machine: str | None`（≤128，可打印 ASCII）。`uname_machine` 为空时不写进提交给数据库的 JSON。
  - `PrivateDelivery`：查询多取 `b.hardware, b.vendor_firmware, m.network_mode`；模板按 `sha256 → 文本` 建表。
  - `handle_hello`（跑在下发配置的服务里，不在装机服务里）：查询多取安装包的型号和厂家固件，两条 INSERT 用它们；运行它的数据库账号要有能力表的 UPDATE 权限，缺就在 130 里只补这几列；能力行改 `ON CONFLICT(gateway_id) DO UPDATE SET hardware, vendor_firmware, config_schema, launcher_version`。
  - `run_gateway_onboarding_service.py`：`--config-template` 改 `action="append"`，示例单元文件写两个。

- [ ] **Step 8: 跑测试** — `uv run pytest tests/farm/test_gateway_hardware_130_postgres.py tests/farm/test_initial_gateway_onboarding_postgres.py tests/admin/test_gateway_onboarding.py tests/admin/test_gateway_onboarding_api.py tests/admin/test_gateway_onboarding_retry.py -q`，期望全过；原 ED1 用例不改断言。

- [ ] **Step 9: 提交** — `feat(onboarding): 装机按核对名单认盒子，支持 ED2`

---

### Task 2: 盒子程序——ED2 板级支持和多路管理

**Files:**
- Create: `firmware/ed1_v2/board_ed2.py`、`firmware/ed1_v2/multi_bus.py`
- Test: `tests/test_ed2_board.py`、`tests/test_ed2_multi_bus.py`（新，不需要数据库）

**Interfaces:**
- Consumes: 现有 `scheduler.SerialScheduler`（不改）、`application._bus_settings`、`application.derive_serial_timing`（由调用方传入）。
- Produces:
  - `board_ed2.HARDWARE = "ED2-V1"`
  - `board_ed2.PORTS = (("rs485-1", 1, 33, 34, 35), ("rs485-2", 2, 38, 39, 37))`（总线名，串口号，发，收，切换）
  - `board_ed2.open_ports(machine=None, os_module=None, clock=None) -> list[tuple[str, BoardUart]]`
  - `BoardUart.init(baudrate, bits, parity, stop, timeout)`、`.any() -> int`、`.read(n) -> bytes | None`、`.write(data) -> int`
  - `multi_bus.SerialGroup(clock, ports, scheduler_class, bus_settings, derive_timing, first_bus)`；`first_bus` 是盒子配置里的那组串口参数
  - `SerialGroup.configure(body, epoch) -> True`（`body=None` 表示没有配置：每路都开、不读探头）、`.step(now)`、`.diagnostic_read(bus_id, address, function, start, count)`、`.address_change(bus_id, profile_id, old, new)`、`.devices`、`.state(asset_id=None)`

- [ ] **Step 1: 写板级用例**（假 `machine.UART` / `Pin`，按时间顺序记下每个动作）

```python
def test_write_holds_direction_pin_until_sent():
    # 顺序必须是：清空接收 → 切换脚 1 → 等 200 微秒 → 写 → 轮询 txdone → 切换脚 0
    assert events == ["drain", "de=1", "sleep_us:200", "write", "txdone", "txdone", "de=0"]

def test_direction_pin_released_when_sending_never_finishes():
    # txdone 一直为 False：等到 len*10*1000000//baud*4 微秒为止，切换脚仍回到 0
def test_direction_pin_released_when_write_raises(): ...

REQ = bytes.fromhex("010300000001840a")
RSP = bytes.fromhex("010302000a3843")
@pytest.mark.parametrize("stray", [b"\x00", b"\x1d", b"\x00\x1d"])
def test_stray_bytes_are_dropped(stray): assert exchange(REQ, stray + RSP) == RSP
def test_stray_byte_equal_to_address(): assert exchange(REQ, b"\x01" + RSP) == RSP
def test_exception_reply_passes(): assert exchange(REQ, bytes.fromhex("018302c0f1")) == bytes.fromhex("018302c0f1")
def test_partial_frame_waits_for_the_rest(): ...      # 分两次到：前半帧 → any()==0；到齐 → any()==整帧长
@pytest.mark.parametrize("address,function,count", [(3, 3, 1), (4, 4, 2), (1, 3, 5)])
def test_stray_equal_to_address_and_function(address, function, count): ...  # 杂字节 = 地址，也 = 功能码 → 读到的就是原帧
def test_bad_crc_is_passed_up(): ...                  # 整帧到齐但校验错 → 原样交给轮询器，不当成没回答
def test_too_many_stray_bytes_is_silence(): ...      # 连续 17 个对不上 → any() 一直为 0，到下次 write 复位
def test_init_always_passes_pins(): ...              # 每次 init 都带 tx/rx，否则会回到默认引脚
def test_refuses_to_start_on_other_board(): ...      # os.uname().machine 不以 "HaaS506-ED2 " 开头 → BOARD_MISMATCH，不动任何引脚
```

- [ ] **Step 2: 写多路用例**（用真的 `SerialScheduler` + 假串口）

```python
def test_same_address_on_both_ports():
    group.configure(two_port_body(addr1=1, addr2=1), epoch=3)
    first, second = group.step(0), group.step(0)
    assert {e["channel_id"] for e in first} == {"ch-a"} and {e["channel_id"] for e in second} == {"ch-b"}
    group.diagnostic_read("rs485-2", 1, 3, 0, 1)
    assert port1.writes == before1 and len(port2.writes) == before2 + 1

def test_step_polls_one_port_per_call_in_turn(): ...
def test_silent_probe_does_not_stop_other_port(): ...
def test_each_port_uses_its_own_speed(): ...          # 4800 / 9600：两路 init 参数和超时各算各的
def test_configure_failure_restores_everything():
    # 第 2 路 init 抛错 → 两路串口参数、探头表都回到旧配置，错误往上抛
def test_configure_requires_exact_port_names(): ...   # 少一路、多一路、名字不同 → BUS_LIST_UNSUPPORTED
def test_no_configuration_opens_both_ports(): ...     # 第 1 路用 first_bus，第 2 路 9600/8N1，devices 为空
def test_unknown_bus_is_refused(): ...                # 诊断读 "rs485-3" → UNKNOWN_BUS，没有任何写
```

- [ ] **Step 3: 跑，确认失败** — `uv run pytest tests/test_ed2_board.py tests/test_ed2_multi_bus.py -q`。

- [ ] **Step 4: 实现。** 定死的做法：
  - `open_ports`：核对板型 → 40 号脚拉高 → 两个切换脚置 0 → 打开串口。
  - 滤杂字节：`write` 时记下地址、功能码和整帧长度（03/04 是 5 + 2×请求里的个数，06/16 是 8；异常回答是 5）。在收到内容的前 17 个位置里找“地址 + 功能码”或“地址 + (功能码 | 0x80)”：某个位置起整帧到齐且 CRC 正确，就丢掉它前面的字节，其余原样放行；还有位置没到齐就继续等（`any()` 为 0）；都到齐却没有一个 CRC 正确，从第一个放行，让轮询器照常报校验错。每次 `write` 复位，第一次 `write` 之前不过滤。（2026-12-14 审查后改：原来只看两个字节，地址 3 或 4 的探头遇到和地址相同的杂字节会错位。）
  - `configure`：先按新配置把每一路的设置、时序、轮询器全部建好，再逐路 `init`；中途失败把已改的串口改回去，旧的轮询器一直没换。重试间隔等参数沿用同一路的旧轮询器。
  - `step` 每次只读一路，下次轮到下一路。

- [ ] **Step 5: 跑，期望全过；提交** — `feat(firmware): ED2 板级支持与两路 485 管理`

---

### Task 3: 盒子程序接入、编号、体积上限、打包

**Files:**
- Modify: `firmware/ed1_v2/application.py:1857-1965`、`firmware/ed1_v2/network_runtime.py:606-620`、`firmware/ed1_v2/main.py:97-125,142-157`、`firmware/ed1_v2/credential_store.py`、`firmware/ed1_v2/app_slots.py:29-33,472,488,839`、`scripts/build_ed1_v2_bundle.py`、`src/huahai_iot/app_release.py:51-52,255,269`
- Test: `tests/test_ed1_v2_application.py`、`tests/test_ed1_v2_bundle.py`、`tests/test_ed1_v2_app_slots.py`、`tests/test_ed1_v2_network_runtime.py`、`tests/test_app_release.py`、`tests/test_ed2_application.py`（新）

**Interfaces:**
- Consumes: Task 2 的 `open_ports`、`SerialGroup`；Task 1 的 `config.v2.example.py`（两任务并行时先按文件名约定，合并后跑打包用例）。
- Produces:
  - `credential_store.device_uid(hardware, *, machine=None, network=None) -> bytes`：ED1 取 `machine.unique_id()`；`ED2-V1` 取 WiFi 网卡地址（没激活先 `active(True)`），不是 6 字节或全 0 就抛 `DEVICE_UID_UNAVAILABLE`；别的型号抛 `HARDWARE_UNSUPPORTED`。
  - `app_slots.package_limit(hardware) -> int`、`app_release.package_limit(hardware) -> int`：`{"ED2-V1": 262144}`，其余 131072。
  - `build_bundle(..., config_template="config.example.py")`；命令行加 `--version --target-hardware --vendor-firmware --config-template`。

- [ ] **Step 1: 写用例**

```python
def test_ed1_still_rejects_two_buses(): ...           # 现有 test_default_run_reconfigures_uart_and_rejects_multiple_snapshot_buses 保持原样通过
def test_ed1_never_imports_multi_port_code(): ...     # HARDWARE=ED1-V2 跑 run()：sys.modules 里没有 multi_bus、board_ed2；UART(2) 只带编号
def test_ed2_run_reads_both_ports(tmp_path): ...      # 存好的两路配置启动 → 两路读数都进待传队列
def test_ed2_config_change_failure_rolls_back(tmp_path): ...  # 第 2 路设置失败 → 回执为失败，仍按旧配置读
def test_ed2_restores_default_without_config(tmp_path): ...
def test_uid_source_by_model(): ...                   # ED1 用 unique_id；ED2 用网卡地址；main 和 network_runtime 得到同一个值
def test_ed1_runtime_works_with_old_credential_store(): ...   # support 里放没有 device_uid 的旧文件，ED1 的 Runtime 照常创建
def test_package_limit_by_model(): ...                # 131073 字节：ED1 拒绝、ED2 通过；262145：都拒绝（盒子、后端各一条）
def test_bundles_have_expected_files_and_size(tmp_path):
    ed1, ed2 = build("ED1-V2", "2.1.6"), build("ED2-V1", "0.1.1", config_template="config.v2.example.py")
    assert ed1.total_size <= 131072 and not {"board_ed2.py", "multi_bus.py"} & ed1.paths
    assert ed2.total_size <= 262144 and {"board_ed2.py", "multi_bus.py"} <= ed2.paths
    assert sha256(CONFIG_EXAMPLE).startswith("c84b28713b55")
```

- [ ] **Step 2: 跑，确认新用例失败，原有用例仍过。**

- [ ] **Step 3: 实现**
  - `application.run`：`HARDWARE` 不是 `ED1-V1` / `ED1-V2` 时建 `SerialGroup`，`configure(current_body, config_epoch)` 后当作 `scheduler` 用；`configure_snapshot` 开头加一句转给它；`restore_snapshot(None)` 转 `configure(None, …)`。ED1 的代码路径一行不改。
  - `network_runtime.py`：ED1 保留原来的 `machine.unique_id()`；其他型号才 `from credential_store import device_uid`。
  - `main.py`：`_committed_credentials` 用 `device_uid(config.HARDWARE)`；`_clear_slot_module_cache` 的名单加 `board_ed2`、`multi_bus`。
  - 打包：`MODEL_FILES = {"ED2-V1": ("board_ed2.py", "multi_bus.py")}`；模板一律打成 `root/config.example.py`；目标型号不是 ED1 / ED2 就报错。

- [ ] **Step 4: 跑** — `uv run pytest tests/test_ed1_v2_*.py tests/test_ed2_*.py tests/test_ed1_credential_sync.py tests/test_app_release.py -q`，期望全过。把两种包的实际字节数写进提交说明。

- [ ] **Step 5: 提交** — `feat(firmware): 按型号选单路或多路，ED2 单独打包`

---

### Task 4: 平台——一台盒子多路 485（131、后端）

**Files:**
- Create: `sql/baseline/next/131_gateway_multi_bus.sql`、`sql/baseline/next/rollback/131_gateway_multi_bus_down.sql`
- Modify: `src/huahai_iot/sensor_configuration.py:269-311`、`src/huahai_iot_admin/sensor_config_repository.py`、`src/huahai_iot_admin/sensor_initial_repository.py:21,128-133`、`src/huahai_iot_admin/api.py:2097,2130`、`src/huahai_iot_admin/sensor_config_api.py:66-80`
- Test: `tests/farm/test_gateway_multi_bus_131_postgres.py`（新）、`tests/test_sensor_configuration.py`、`tests/admin/test_sensor_initial_repository.py`、`tests/farm/test_sensor_initialization_postgres.py`

**Interfaces:**
- Consumes: Task 1 的型号表。
- Produces:
  - `iot.gateway_bus_ids(target uuid) RETURNS jsonb`：先按 `iot.sensor_app_gateway_capabilities.hardware` 查型号表，查不到（旧盒子、`ED1-V1`）按 `["rs485-1"]`；如果这台盒子最新一版配置的总线条数和它相同，就沿用那一版的名字和顺序（线上有 3 台旧盒子叫 `rs485`）。
  - 配置快照和首次接入资料里多一项 `bus_ids`（有序字符串数组），网页据此建空配置。
  - 原因码 `CONFIG_BUS_LIST_INVALID`，文字“这台盒子的 485 路数和配置对不上，请刷新后重试。”

- [ ] **Step 1: 写用例**

```python
# 数据库
def test_131_bus_list_by_model(scene): ...            # ED1 一路、ED2 两路、没有能力行的旧盒子一路
def test_131_trigger_rejects_wrong_bus_list(scene): ...   # ED2 只给一路、ED1 给两路 → CONFIG_BUS_LIST_INVALID（直接调保存函数，绕过后端）
def test_131_old_name_is_kept(scene): ...             # 没有能力行、上一版叫 "rs485" → bus_ids 返回 ["rs485"]，继续用它能存，换成 "rs485-1" 拒绝
def test_bus_settings_saved_before_first_probe(scene):
    save_config(ed2, buses=[bus("rs485-1", 4800), bus("rs485-2", 9600)], devices=[])
    mark_applied(ed2)
    assert [(b["bus_id"], b["baudrate"]) for b in initial_options(ed2)["buses"]] == [("rs485-1", 4800), ("rs485-2", 9600)]
def test_131_first_probe_on_second_port(scene): ...   # 没有任何配置时首次接入选 rs485-2 → 存下的配置有两路、探头在第 2 路
def test_131_release_limit_by_model(scene): ...       # 登记 131073 字节：ED1 拒绝、ED2 通过
def test_131_rollback(scene): ...                     # 有两路配置 → 回退拒绝；没有 → 函数体恢复

# 不需要数据库
def test_load_is_summed_across_ports(): ...           # 两路各 0.35 → BUS_CAPACITY_EXCEEDED；单路 0.59 仍通过
```

- [ ] **Step 2: 跑，确认失败。**

- [ ] **Step 3: 写 131 迁移**（替换方法同 130）
  1. `iot.gateway_bus_ids`（属主 `huahai_owner`，`STABLE SECURITY DEFINER`，`EXECUTE` 只给 `huahai_admin_data_rpc_owner`）。
  2. `iot.sensor_configuration_versions` 加 `BEFORE INSERT` 触发器 `sensor_configuration_bus_list_guard`：总线名的集合必须等于 `iot.gateway_bus_ids(NEW.gateway_id)`，否则 `RAISE 'HUAI_REASON:CONFIG_BUS_LIST_INVALID'`；重名也拒绝。
  3. 三个快照函数：`'payload_hash',v.payload_hash,` → 后面加 `'bus_ids',iot.gateway_bus_ids(g.gateway_id),`（各 1 次）。
  4. `sensor_initial_bundle`、`sensor_initial_validate`：写死的单路清单换成由 `iot.gateway_bus_ids(...)` 逐路生成的 `{"bus_id":…,"baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}`，顺序同型号表（各 1 次）。
  5. `operator_rpc.sensor_app_release_register`：`total_size>131072` → 按 `target_hardware` 取型号表的 `max_package_bytes`，查不到用 131072。

- [ ] **Step 4: 改后端**
  - 负载判断改成 `sum(bus_load.values()) > profile.max_bus_utilization`。
  - 三处 `CapabilityProfile(max_buses=1)` 保留为默认；`preview` / `save` / 首次接入在拿到快照后用 `model_copy(update={"max_buses": len(snapshot["bus_ids"])})`，并先核对总线名，给出 `CONFIG_BUS_LIST_INVALID`（422）。
  - `_plan` 的 `initial_buses` 由 `snapshot["bus_ids"]` 生成。
  - `BUS_COUNT_UNSUPPORTED` 的文字改成“这台盒子没有这么多路 485。”

- [ ] **Step 5: 跑** — 上面四个测试文件 + `tests/admin/test_sensor_config_api.py tests/admin/test_sensor_initialization.py`，期望全过；**提交** — `feat(sensor-config): 总线清单按盒子型号，负载按整台合计`

---

### Task 5: 网页装机——认型号、填 WiFi、改 WiFi

**Files:**
- Create: `admin-web/src/boxModels.ts`、`admin-web/src/boxWifi.ts`、`admin-web/src/deviceBoard/WifiFields.tsx`、`admin-web/src/deviceBoard/BoxWifiDialog.tsx`
- Modify: `admin-web/src/gatewaySerial.ts`、`admin-web/src/GatewayOnboardingWorkspace.tsx`、`admin-web/src/deviceBoard/InstallWizard.tsx`、`admin-web/src/deviceBoard/DeviceBoardWorkspace.tsx`（盒子的操作里加“改 WiFi”）、`admin-web/src/test/gatewayDevice.py`
- Test: `admin-web/src/GatewayOnboardingHardwareFence.test.tsx`、`admin-web/src/deviceBoard/InstallWizard.test.tsx`、`admin-web/src/boxWifi.test.ts`（新）、`admin-web/src/boxModels.test.ts`（新）

先用 `ui-ux-pro-max` 过一遍 WiFi 这一步的布局。不加多余的说明文字。

**Interfaces:**
- Consumes: Task 1 的安装包列表字段。
- Produces:

```ts
export type BoxModel = { hardware: string; vendor_firmware: string; display_name: string; network_mode: 'LTE' | 'WIFI';
  uid_source: 'UNIQUE_ID' | 'WIFI_MAC'; bus_ids: string[]; uname_machine: string; min_free_bytes: number }
export function matchModel(unameMachine: string, models: BoxModel[]): BoxModel | null   // 整串相等
export function modelSummary(m: BoxModel): string                                      // “ED2 V1（WiFi，485 × 2）”
export type Wifi = { ssid: string; password: string }
export function wifiProblem(w: Wifi): string | null
export function applyWifi(config: Uint8Array, w: Wifi): Uint8Array
// GatewaySerial
identify(): Promise<string>                         // 只读 os.uname().machine，不写、不启动网络
probe(model: BoxModel): Promise<DeviceProbe>        // DeviceProbe 多 uname_machine
tryWifi(w: Wifi): Promise<'OK' | 'NOT_FOUND' | 'REJECTED' | 'TIMEOUT'>
install(payload, report, options: { model: BoxModel; wifi?: Wifi }): Promise<void>
rewriteWifi(w: Wifi): Promise<void>
```

- [ ] **Step 1: 写用例**（沿用 `gatewayDevice.py` 假盒子；加型号参数和假 `network`）

```ts
it('installs ED2 and keeps wifi off the wire', …)      // 全流程走完；所有 fetch 的地址、请求头、请求体里都没有 WiFi 名称和密码
it('refuses an unlisted box before writing anything', …) // uname 不在名单 → “这台盒子的型号或厂家固件还没有核对过，不能自动安装”；假盒子文件没变化
it('still installs ED1 exactly as before', …)          // ED1：没有 WiFi 步骤，检测时不碰 network，写入文件与改动前一致
it('lists only bundles matching the detected box', …)
it('stops when wifi fails on the box', …)              // NOT_FOUND → “没搜到这个 WiFi（要 2.4G，且不能隐藏名称）”；REJECTED → “WiFi 密码不对，或信号太弱”；都不往下写
it('sends long commands in chunks', …)                 // 单次写串口 ≤128 字节，两次之间有间隔
it('writes wifi credentials literally', () => {
  const w = { ssid: '果园"A\\b', password: `p'$&$1\\"中文` }
  expect(readBack(applyWifi(template, w))).toEqual(w)   // 用 gatewayDevice.py 真的执行这份配置后读回
})
it('needs exactly one empty wifi line each', …)        // 模板里缺或重复 → 抛错
it('changes wifi without touching identity', …)        // rewriteWifi：只有两行变化；中途断电旧文件仍完整；ED1（LTE）拒绝
```

- [ ] **Step 2: 跑，确认失败** — `cd admin-web && npx vitest run src/boxWifi.test.ts src/boxModels.test.ts src/GatewayOnboardingHardwareFence.test.tsx src/deviceBoard/InstallWizard.test.tsx`

- [ ] **Step 3: 实现。** 定死的做法：
  - 检测两步：先 `identify()`，再 `matchModel`。对不上名单、但满足现在的 ED1 判断（`HaaS506-ED1 module V2.` 开头且含 `ESP32S3`）时，按原来的 ED1 流程走、不带 `uname_machine`，保证 ED1 不会因为字符串有细微差别装不了。其余拒绝。
  - `uid`：`WIFI_MAC` 的型号取法同 Task 3 的 `device_uid`；`UNIQUE_ID` 的不碰 `network`。
  - 串口发送按 128 字节一段，段间 10 毫秒，两种盒子都这样。
  - `wifiProblem`：名称 1–32 字节（UTF-8），密码 8–63 个可打印 ASCII；没密码的 WiFi 不支持。
  - `applyWifi`：`WIFI_SSID = ''`、`WIFI_PASSWORD = ''` 各恰好匹配一行；值用 `JSON.stringify` 写成 Python 字符串；替换用函数形式，避免 `$&` 被当成特殊写法。先填好再算指纹。
  - `tryWifi`：先扫描有没有这个名称，再连，最多 20 秒；结束后断开。用户输入只放进命令，不进报错文字。
  - `rewriteWifi`：在盒子上改 `/device_config.py`——确认 `NETWORK_MODE` 是 WIFI → 写临时文件 → 加载并 `validate()` → 改名替换 → 重启。文件内容不传回浏览器。写之前先核对插着的是不是选中的那台（盒子里的 `ONBOARDING_SESSION_ID` 对平台装机记录的 `gateway_id`）：不是就拒绝，核对不了就不提盒子名字。
  - 密码只放在组件状态里，装完、取消、离开页面就清掉；输入框默认遮住，可以点开看。
  - 文案：型号、联网方式一律取自 `modelSummary`；“装好 SIM 卡和 4G 天线”只在 `LTE` 时出现；“检查盒子供电和 4G 信号”改成“检查盒子供电和网络”。

- [ ] **Step 4: 跑测试 + `npx tsc -b`，期望全过；本地打开 `onboarding-preview` 对 ED1 / ED2 各截一张图（电脑宽度和 375 宽度）。**
- [ ] **Step 5: 提交** — `feat(admin-web): 加盒子自动认 ED2，本机填写 WiFi`

---

### Task 6: 网页——两路 485 的显示和选择、程序升级页

**Files:**
- Create: `admin-web/src/busName.ts`
- Modify: `SensorConfigurationWorkspace.tsx:153,175,201-222,319`、`SensorInventoryWorkspace.tsx:72`、`SensorOnboardingWorkspace.tsx:128,241,269`、`SensorInitialOnboarding.tsx:98,144,171`、`SensorAddressMaintenance.tsx:44,191`、`SensorReadProbe.tsx:78`、`deviceBoard/ProbeDiagnosis.tsx:30`、`deviceBoard/SensorMoveDialog.tsx:28,54,146`、`deviceBoard/BoxMoveDialog.tsx:90,135,284`、`channelIdentity.ts:11`、`CommandScreenPanels.tsx:94`、`FarmCollectionEquipment.tsx`、`GatewayApplicationWorkspace.tsx`（都在 `admin-web/src/`）
- Test: `admin-web/src/busName.test.ts`（新）、`SensorOnboardingWorkspace.test.tsx`、`SensorInitialOnboarding.test.tsx`、`deviceBoard/MoveWording.test.tsx`

**Interfaces:**
- Consumes: Task 4 的 `snapshot.bus_ids`。
- Produces:

```ts
export function busName(busId: string, busCount: number): string
// busCount===1 → '485'；'rs485-1' → '485 第 1 路（A1/B1）'；'rs485-2' → '485 第 2 路（A2/B2）'；其他名字原样返回
export function emptyConfiguration(nodeId: string, busIds: string[]): CollectionConfig   // 每路 9600/8N1，devices 为空
export function soleBus(config: CollectionConfig): string   // 只有一路返回它，多路返回 ''
```

- [ ] **Step 1: 写用例**

```ts
it('names ports as printed on the box', …)
it('builds an empty configuration from the server bus list', …)      // bus_ids 两路 → 两路；缺 bus_ids（旧后端）→ ['rs485-1']
it('asks which port on a two-port box and hides it on one', …)       // 加探头：ED2 出现“接在哪一路”，不预选；ED1 不出现
it('never preselects a port on a two-port box', …)                   // 改地址、探头换盒子、盒子换塘
it('diagnoses the port it was opened for', …)                        // 两路都有地址 1：没带是哪一路 → 让用户选，不按地址猜
it('offers only versions for this box model', …)                     // 升级页：ED2 只看到 target_hardware='ED2-V1'
```

- [ ] **Step 2: 跑，确认失败 → 实现 → `npx vitest run` 上述文件 + `npx tsc -b` 通过。**
- [ ] **Step 3: 提交** — `feat(admin-web): 两路 485 按机身端子显示和选择`

---

### Task 7: 实物验收第一段——不连平台

要用户在另一台电脑上操作。每一步给一个文件和一张接线图，用户把结果贴回来。脚本放 `outputs/ED2实物验证/`，不进仓库。

- [ ] **Step 1: 网页检测（只读）。** 用 Task 5 的 `gatewaySerial.ts` 打一个单独的 HTML 文件，Chrome 直接打开：识别型号、读编号、试连 WiFi。通过标准：型号显示“ED2 V1（WiFi，485 × 2）”；连开 10 次串口都能检测成功，记下盒子会不会重启；WiFi 名称错、密码错各给出对应提示。
- [ ] **Step 2: 两路同时读。** Thonny 跑 Task 2 的两个文件 + 现有轮询器：两只土壤探头各接一路（都是 9600、地址 1）。测试脚本已验证过 300 次连读和 100 次轮流读，这里验的是正式代码。通过标准：每路连读 1000 次，没有一次读错；拔掉一路的探头，另一路照常。
- [ ] **Step 3: 编号和证书。** 冷启动后立刻读网卡地址，连读 20 次一致；从文件加载根证书（`cafile=`）能连上 8883，换错的证书连不上。
- [ ] **Step 4: 长时间运行。** Step 2 的程序连跑 12 小时。通过标准：没有停下，剩余内存不持续下降，读错为 0。
- [ ] **Step 5: 出问题就改 Task 2 / 3 / 5 并补用例；结果写进设计稿“第 0 步结果”后面。**

---

### Task 8: 总审查和合并准备

- [ ] **Step 1: 演练迁移**：本地测试库执行 130 → 131 → 回退 131 → 回退 130 → 再执行一遍，四个函数的 md5 与“查实的现状”一致。
- [ ] **Step 2: 用真打出来的 ED2 包在本地库走一遍**：登记程序（超过 131072 字节）→ 登记安装包 → 检测 → 准备 → 交付 → 上线消息 → 能力行是 ED2-V1、`bus_ids` 是两路。写成 `tests/farm/test_ed2_onboarding_postgres.py` 一条用例。
- [ ] **Step 3: 全量测试跑一次**：`uv run pytest -q`（含 `tests/farm`）、`cd admin-web && npx tsc -b && npm test && npm run build:api`。
- [ ] **Step 4: 整支分支审查**（Opus xhigh，功能 + 安全，最多 3 轮）。安全重点：WiFi 密码有没有外泄的路；不在名单的盒子能不能绕过；两份状态机是否都改到；ED1 的包和配置是否逐字节不变。
- [ ] **Step 5: 更新文档**：`docs/DEPLOYMENT.md`（迁移、回退、装机服务多一个模板）、`deploy/sensor-config/README.md`（按型号打包的命令）、`docs/README.md` 登记设计稿和本计划。
- [ ] **Step 6: 向用户报告，请求同意推送和开 PR。合并另外再问。**

---

### Task 9: 上线和实物验收第二段（每一项都先问用户）

具体命令以 `docs/DEPLOYMENT.md` 第 22 章和 `deploy/sensor-config/README.md`“按型号打包和登记”为准。

- [ ] **Step 1: 再跑一次 Task 0 的核对**，并确认此刻没有进行到一半的装机。
- [ ] **Step 2: 备份数据库 → 执行 130、131。** 可以完整回退，直到登记 ED2 安装包或检测第一台 ED2（130 退不回去）、存下第一份两路配置（131 退不回去）；之后只能往前修。
- [ ] **Step 3: 发后端**（`deploy.py backend`）。它只切 `huahai-iot-admin` 等单元，下面三个服务**不在它的清单里**，发完后逐个手动切（systemd drop-in 改 `PYTHONPATH` 和工作目录到新 release，装机服务的 `ExecStart` 也要改成新 release 里的脚本（只改 `PYTHONPATH` 会起不来），旧 drop-in 留备份，一个确认正常再切下一个）：

| 服务 | 现在跑的代码 | 为什么要切 |
|---|---|---|
| `huahai-gateway-onboarding` | `/opt/huahai-iot-platform`（装机服务是 a1d520f 版，比主线旧） | 按型号填配置、认多份模板 |
| `huahai-config-dispatch` | `farm-20261112-reported-observer-round5` | `handle_hello` 登记型号；程序包上限 |
| `huahai-config-download` | `farm-20261112-control-runtime-round4` | 程序包上限 |

  切之前先列出每个服务现用版本到新版本之间它会用到的文件差异，逐条确认不会带上没打算上线的行为。release 包里没有 `firmware/`：新模板单独传到 `/opt/huahai-iot-platform/firmware/ed1_v2/config.v2.example.py`；装机服务的启动参数保留原来那一个 `--config-template`，再加一个指向新文件。

  两条不能违反的顺序：① 装机和下发配置两个服务**都**换成新代码之前，不登记 ED2 安装包（旧代码会把 ED2 记成 ED1-V2 / 2.1.6，`sensor_app_gateway_baselines` 还改不回来）；② 任何一个要退回旧代码之前，先确认没有 ED2 停在“安装中 / 等待上线”。装机服务启动后看日志：列出的模板指纹应有 `cda07c70…` 和新模板，且没有“安装包缺模板”的提示。
  以后打新的 ED1 包也要带 `--config-template config.v2.example.py`：仓库默认那份模板线上没有。
  发布包里不再带 `config.example.py`（免得覆盖线上旧模板）；如果以后换新服务器，要手工放上线上现用的那一份，否则装机服务起不来。
- [ ] **Step 4: 发网页**（`deploy.py web`）。
- [ ] **Step 5: 确认 ED1 没受影响**：线上 ED1 继续上报；打开一台 ED1 的采集配置，只预览不保存，通过。手头有可试的 ED1 就完整装一次；没有的话，下一台新 ED1 装机时我在场盯着。
- [ ] **Step 5b: 登记前先在实物上跑一遍**（不通过就不登记：登记后数据库退不回去，第一台装好后 `main.py` 只能接 USB 改）。用第 5 步检测脚本和网页检测页，逐项看：

| 查什么 | 通过标准 |
|---|---|
| 正式程序每个文件都能加载 | 没有加载失败的 |
| `time.ticks_add(0, -1)` | 1073741823 |
| 改名盖掉旧文件 | 可以；顺便记下文件系统类型 |
| 存满 1000 条 | 每次写盘低于 5 秒，重新开机读回 1000 条低于 30 秒，内存够用 |
| 出故障后自动重启 | 60 秒后自己重启，之后网页和 Thonny 仍能连上 |

- [ ] **Step 6: 打包并登记 ED2 程序**（先不带 `--apply` 预检，核对输出后再带）

```bash
uv run python scripts/build_ed1_v2_bundle.py <候选目录> --version 2.2.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py
uv run python scripts/prepare_sensor_app_artifact.py --bundle <候选目录> --review-evidence <审核记录> --output <私有目录>
uv run python scripts/register_sensor_app_release.py register --dsn <无密码DSN> --password-file <文件> --expected-database <库名> --artifact-dir <私有目录>
uv run python scripts/register_gateway_install_bundle.py --bundle-dir <候选目录> --dsn <无密码DSN> --password-file <文件>
```

  版本号以当时线上最新版为准，全平台不能重复，ED2 一律带 `-ed2` 后缀。出厂没有 `main.py`，所以不传 `--factory-main-sha256`。

- [ ] **Step 7: 在测试塘装这一台 ED2，逐项验收**

| 验收项 | 通过标准 |
|---|---|
| 装机 | 向导走完，盒子自己上线，型号显示 ED2 V1 |
| 加探头 | 两路各加一只土壤探头（都是 9600、地址 1），后台、大屏、小程序都看到读数，拔掉一只只影响它自己 |
| 换口 | 在后台把一只探头从第 1 路换到第 2 路（先拔掉第 2 路那只），读数接着走，不串 |
| 诊断读、改地址 | 各做一次（改地址用现有的 `SOIL5_ID_07D0_V1` 规则，先核对探头符合这条规则） |
| 断电、断 WiFi 10 分钟 | 自己恢复，断网期间的读数补传，没有重复 |
| 改 WiFi | 接 USB 改一次，探头和身份都还在 |
| 程序升级 | 升一个版本号，成功并确认；再退回一次 |
| 连续运行 | 72 小时不掉线，读错为 0。连着跑超过 6.2 天和 12.4 天（毫秒计数转半圈、一圈）由模拟 14 天的用例 `tests/test_box_long_uptime.py` 覆盖；果园第一台装好后，第 7 天和第 13 天再各看一次它还在传读数 |

- [ ] **Step 8: 用第二台 ED2 核对编号不同，才能批量装机。** 记录写进 `docs/operations/deploy-history.md`。

## 线上核对结果（2026-12-14，只读）

| 查的 | 结果 |
|---|---|
| 四个函数的 md5、要替换的文字出现次数 | 全部和本文件一致；全库只有这 5 个函数写死 `ED1-V2` / `2.1.6` / `rs485-1` |
| 总线名 | 7 台有配置的盒子都是一路：4 台叫 `rs485-1`，**3 台叫 `rs485`** → Task 4 的总线清单沿用旧名 |
| 安装包 | 只有 1 个（ED1-V2 / 2.1.6 / 程序 1.1.0），模板指纹 **`cda07c70dfa2…`**，和线上装机服务加载的文件一致，和仓库现在这份不同 → 见 Global Constraints |
| 约束名 | 同本文件 |
| 能力行 | ED1-V1 一台、ED1-V2 两台；有配置但没有能力行的 4 台 → 按一路处理 |
| 装机记录 | READY 2、CANCELLED 2，没有进行到一半的 |
| 新表、新函数的名字 | 都没被占用 |
| 服务从哪里跑 | 装机、下发配置、下发程序三个服务不归 `deploy.py` 管 → 见 Task 9 Step 3 |
