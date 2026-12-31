# 后台调果园球机——盒子程序 2.4.0-ed2 验收记录（2026-12-21）

状态：**主机测试通过（对照已知失败）；候选包只量了体积，没登记、没装到任何盒子；球机单位 2026-12-31 已实测并改好换算（第 3 节），左右、上下的画面方向还没看，现场各项待现场。未推送、未发布。**

计划：`ORCHARD_CAMERA_PTZ_BOX_PLAN_20261221.md`；设计：`ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md`；发布和回退：`docs/DEPLOYMENT.md` 第 31 章。
代码：分支 `claude/camera-ptz-box-plan-20261221`，已把 main `bd65e51b` 合并进本分支（第 32 章、迁移 150 和平台显示 WiFi 名称）。

## 1. 主机测试

| 项 | 命令 | 结果 |
|---|---|---|
| 全量 | `uv run --frozen --all-extras --with-requirements deploy/remote-sensing/requirements.lock python -m pytest -q -p no:cacheprovider -rfEs` | 7738 passed、2500 skipped、80 failed、17 errors（合并 main 后的工作区，提交前）。失败全部是已知或 main 上本来就失败的，见第 5 节 |
| 只用 `--all-extras`（不带遥感依赖） | `uv run --frozen --all-extras python -m pytest -q` | 收集阶段 4 个文件报 `No module named 'numpy'`（遥感测试），整轮中断；CI 也是另外带 `deploy/remote-sensing/requirements.lock` 跑，所以按上一行为准 |
| 程序包体积 | `tests/test_ed1_v2_bundle.py::test_camera_files_only_in_ed2_package -s` | 通过，打印 `SIZE_HEADROOM application.py 10590 ED2 58676 ED1 207` |
| 改变倍换算后重跑相关测试（2026-12-31） | `pytest` 跑 `test_ed2_camera_ptz`、`_ptz_probe`、`_worker`、`_dahua`、`test_ed2_application`、`test_ed2_multi_bus`、`test_ed1_v2_bundle`、`test_camera_ptz_control` | 177 passed；本机没重跑全量，全量由合并申请的自动检查跑 |

失败逐条和 `scripts/ci/known_failures.txt` 对照见第 5 节。`tests/farm` 要数据库，本机没起库时整批跳过：跳过不算通过。

## 2. 候选包体积（常量提交前量的，不进 git、不放 `release/`）

`scripts/build_ed1_v2_bundle.py <临时目录> --version 2.4.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py`，`MANIFEST_SHA256` `99af6e6b…2220`（只作对照；常量提交后重打，以那次为准）。

| 文件（压缩后字节） | ED2-V1 | ED1-V2 |
|---|---:|---:|
| `application.py` | 54,946 | 54,946 |
| `control_runtime.py` | 22,158 | 22,158 |
| `network_runtime.py` | 22,381 | 22,381 |
| `scheduler.py` | 13,969 | 13,969 |
| `mqtt_outbox.py` | 9,504 | 9,504 |
| `template_codec.py` | 7,907 | 7,907 |
| `camera_worker.py` | 25,074 | — |
| `camera_uplink.py` | 10,810 | — |
| `camera_ptz.py`（新） | 9,169 | — |
| `camera_dahua.py` | 8,328 | — |
| `camera_store.py` | 5,017 | — |
| `multi_bus.py` | 4,889 | — |
| `camera_hw.py` | 4,294 | — |
| `board_ed2.py` | 3,003 | — |
| `segment_outbox.py` | 2,019 | — |
| **整包** | **203,468**（上限 262,144，余 58,676） | **130,865**（上限 131,072，余 **207**） |

- 单文件上限 65,536：最大的 `application.py` 余 10,590（2.3.0-ed2 时 54,292）。
- ED2 整包 2.3.0-ed2 时 190,454，这次 +13,014。
- **ED1 余量只有 207 字节**：`application.py`、`control_runtime.py` 两个型号共用，ED1 包也带。以后改这两个文件要先在别处腾出地方，否则 ED1 打不了包。`tests/test_ed1_v2_bundle.py::test_camera_files_only_in_ed2_package` 断言三个上限并打印余量。

## 3. Task 1 实测常量（`firmware/ed1_v2/camera_ptz.py`）

2026-12-31 用户在现场那台 ED2 上用 Thonny 跑了两次实测脚本（`firmware/ed2_checks/camera_ptz_probe.py`；只开网口，WiFi 和 4G 都没开），程序已照结果改：

| 项 | 实测 | 程序 |
|---|---|---|
| 水平 | 单位是度（12-20） | 照发 |
| 俯仰 | 单位是度；发 -90 停在 -15，发 90 停在 90 | `TILT_MIN = -15`、`TILT_MAX = 90` |
| 变倍 | 收发都是 1–128 的刻度，不是倍数；读回 ÷ 5.12 = 倍数，1 到 25 倍 | `ZOOM_MAX = 25`，`to_device` / `from_device` 换算 |
| 左右方向 | 没看 | `PAN_SIGN = 1`，待现场（第 31 章第 6 步） |
| 上下方向 | 没看画面；90 是垂直朝下，推出 UP 要减 | `TILT_SIGN = -1`，待现场（同上） |

变倍发出去的数和读回的数：

| 发 | 1、2 | 4 | 8 | 10 | 16 | 32 | 64 | 100 | 122 | 128 |
|---|---|---|---|---|---|---|---|---|---|---|
| 读回 | 5.12 | 7.168 | 11.264 | 13.312 | 18.944 | 34.304 | 65.536 | 100.352 | 121.344 | 128 |
| 倍数 | 1 | 1.4 | 2.2 | 2.6 | 3.7 | 6.7 | 12.8 | 19.6 | 23.7 | 25 |

- “倍数”的依据：读回 11.264 时球机另报 `AbsPosition[2]=220`（2.2 倍），最大 25 和球机型号 SD4425 一致。球机还报一个 `ZoomValue`（100 到 1256），和倍数对不上，不用。
- 原来的程序把刻度当倍数：点“拉远”可能不动或反而拉近，点“左右上下”也会把变倍带跑。这一版没有装到过盒子上。
- 第一次实测收尾时，俯仰发 0 停在了 -5.12；第二次俯仰发了 6 次都准，原因不明。对使用没有影响：每一步都先读实际位置，操作的人看预览再存。
- 每次转动后 3 到 4.5 秒内停稳（只看位置，没看对焦）。

## 4. 现场项（全部待现场）

| 项 | 通过标准 | 结果 |
|---|---|---|
| 真 ED2 上逐个导入候选包文件（22.4） | 没有加载失败 | 待现场 |
| 远程装 2.4.0-ed2 | hello `app_version` = `2.4.0-ed2`，`capabilities.camera_ptz_v1` = true，WiFi 盒子带 `wifi_ssid_hex` | 待现场 |
| 三个预置位各调一次 | 左/右/上/下/拉近/拉远都有预览，存为预置位后照片历史出现“方向调整” | 待现场 |
| 按一次到看见预览 | 记秒数 | 待现场 |
| 左右、上下方向 | 点“左”画面往左；反了改 `PAN_SIGN`/`TILT_SIGN` 重新发版 | 待现场 |
| 探头读数间隔 | 调整期间不明显拉长（1B 的标准：最长 ≤ 32 秒） | 待现场 |
| 下一轮整点照片 | 是存好的新方向 | 待现场 |
| 预览还在传时再点 | 回 `BUSY_ROUND`，预览出来后能继续 | 待现场 |
| 拍照计划 | 改钟点后 10 分钟内盒子按新计划 | 待现场 |
| 盒子页 WiFi 名称 | 第 32 章上线后显示名称（中文正常） | 待现场 |
| 退回 2.3.0-ed2 | 开机不报 `CONTROL_SEQUENCE_STATE_INVALID`，照常读数拍照 | 只在出问题时做 |

## 5. 失败对照

97 条失败/错误：

- 12 条在 `scripts/ci/known_failures.txt` 里（那份清单共 20 条，另外 8 条这次通过或被跳过）；
- 其余 85 条全在 `tests/farm/`（CI 不跑这个目录，清单也不收它们）：68 failed、17 errors，涉及 31 个文件（`test_koi_fast_series_045_postgres.py` 14 条、`test_unit_profiles.py` 10 条等）。在 main `bd65e51b` 的干净工作区用同一命令只跑这 85 条：**68 failed、17 errors，一条不差**，都是 main 上本来就有的，和这一支无关；
- `tests/farm/` 以外没有清单外的失败。

## 6. 失败码

计划“我替你定的”第 8 条的 7 个码，外加盒子内部出错的 `CAMERA_INTERNAL_ERROR`（时钟/纪元不对、意外异常）。逐个对照和后台显示见 `DEPLOYMENT.md` 31.1。

## 7. 后续事项（不在这一支改）

- **后台没有 `CAMERA_INTERNAL_ERROR` 的文字**：`admin-web/src/fieldCameras/api.ts` 的 `ptzFailText` 对认不出的码显示“球机没有执行这一步”，不会露原码，但看不出是盒子出错。以后在平台加一句（例如“盒子出错了，请稍后再试”）。
- **`BUSY_ROUND` 的文字只说“正在整点拍照”**：盒子在上一条调球机任务没做完（含预览还在传，最长约 2 分钟）、或到点轮次在等时也回这个码。操作的人可能以为在拍照。要分开就得另加码，平台和盒子一起改。
- **ED1 包余量 207 字节**：见第 2 节。
- 1B 留下的现场项（拔电补拍、断网补传、相机对时等）仍按 `ORCHARD_CAMERA_PHASE1B_ACCEPTANCE_20261218.md` 跟进，和这一版一起装上后顺便看。
