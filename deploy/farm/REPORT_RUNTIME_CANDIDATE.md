# 报告运行时离线候选

此候选仅供本地交付审查，不是部署成功记录。10月30日主安装器已接入完整36轮子锁和归档；仍拒绝覆盖已有Python、虚拟环境或轮子目录，原系统未改，不能直接对现有服务执行。

`requirements-report-runtime.candidate.lock` 和 `report-runtime-wheelhouse.candidate.tsv` 针对 Linux x86_64、CPython 3.12，分别固定完整依赖及各轮子的来源和哈希。核心锁 `deploy/requirements-runtime.lock` 里的包，这里版本都相同（2026-12-31 起核心锁也是 `cffi 2.1.1`，并含 `cryptography 50.0.2`）；另加报告依赖，其中 `Pillow 13.0.0`、`pypdf 6.21.4`。当前 `uv.lock` 已对齐34个运行轮子的版本、URL和SHA，另2个构建工具保留在离线锁中；新测试逐项检查一致性。

该候选要求系统使用 glibc，版本至少为 2.34；其中 cryptography 轮子使用 `manylinux_2_34_x86_64` 标签。不适用于使用 musl 的 Alpine 系统，也不适用于 ARM 架构。目标操作系统与 Python 归档均须另行核对。

本地断网 Linux amd64 容器通过了 `pip install --no-index --require-hashes`、`pip check`、项目安装、密码散列校验、合成报告生成及 PDF 读取和扫描页处理；随后在 Ubuntu 22.04 容器中也通过相同检查。Ubuntu 容器中的 Python 3.12.14 是从本地 Python 镜像复制的，并非目标部署包，不代表服务器安装、服务启动或现场验收。测试轮子留在忽略的 `.local/report-runtime-evaluation/full-safe-candidate/wheelhouse`，不入仓。

2026-10-29 的 OSV 查询中，候选的 36 个包只有旧核心 `setuptools 84.0.0` 命中 GHSA-xmj3-9gf7-h52w；该公告针对 Windows 上旧式 wheel 安装路径和恶意 wheel，不等于已证明 Ubuntu 服务受影响。漏洞数据会更新，发布前仍须重新扫描。PDF／图像解析仍需保留资源和时间限制，也不能只依赖版本号判断安全。

`scripts/build_report_wheelhouse_candidate.py` 从已下载的轮子按清单逐个校验后，构建可复现的候选归档；输出文件必须不存在。用上面的 36 个轮子本地重建后，归档的 SHA-256 为 `32ae5aefdb169b2b68f474c0fe74abc467e250ce3f60bc1e6f734b0c2a8bd9ef`。主安装器已纳入该归档、完整哈希锁和36个轮子；旧候选补丁移入本轮忽略的验收档案，不再作为安装入口，避免重复执行。新增CA、时区和报告模块预检以主脚本为准。

在隔离目录复制项目 `pyproject.toml` 和当前 `uv.lock` 后，可以用 `uv lock` 指定以下版本生成对齐候选：`anyio==4.14.2`、`argon2-cffi==23.1.0`、`argon2-cffi-bindings==21.2.0`、`psycopg==3.3.4`、`psycopg-binary==3.3.4`、`pycparser==2.22`、`uvicorn==0.52.4`、`pillow==13.0.0`、`pypdf==6.21.4`；每项分别通过 `-P` 传入。生成的候选通过离线 `uv lock --check`，运行依赖的 34 个轮子与清单的 URL／SHA 完全一致；`setuptools` 和 `wheel` 为安装构建工具，不列入项目 `uv.lock`。10月30日当前项目锁已替换为该对齐候选；旧核心锁仅作原部署基线比较，不是主安装器当前输入。

复用原脚本及候选补丁后，在断网 Ubuntu 22.04 容器执行过安装流程和报告合成测试；测试为了使用容器内构建的 Python 归档，只将 Python 归档摘要替换成测试值，候选补丁仍保留原脚本的正式 Python 摘要。补丁在解压前检查归档路径、链接目标、链接链、重复路径及特殊文件；内部安全链接可保留，穿过已声明的非目录写入、非目录成员使用目录尾缀，或硬链接未指向此前已出现的普通归档文件（含目标尾随 `/` 或 `/.`）都会被拒绝。测试 Python 归档含内部链接并已通过检查；实际目标 Python 归档和目标主机尚未验证。

本轮真实Linux进程沿完整哈希锁安装后，补齐极简镜像缺失的公共CA和系统时区库；主脚本增加Ubuntu标准CA及Asia/Shanghai、Etc/UTC文件前置检查，并由实际Python校验证书库、时区偏移和报告模块。没有关闭TLS校验或增加自动模型重试。发布前仍须校验正式Python归档和目标平台、依赖及业务回归；不能用此前替换Python摘要的演练代替正式归档安装。当前证据与未验边界见 `docs/本地交付验收清单-20261030.md`。
