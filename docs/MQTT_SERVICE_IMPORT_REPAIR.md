# MQTT 服务身份导入故障：已修复依赖权限，服务恢复未完成

阶段 09 续跑 `t-gz06whrdh476pz4` 在 17（启动后台服务）失败，09–16 已通过。
自动回退后原 worker/admin 健康、Broker 已停止；迁移与 Broker 身份保留。
不能复用旧 never-started 续跑清单，也不能重复初始化 Broker。

## 根因和实证

root 在安装器 `umask 077` 下安装 Paho，产生目录 0700 / 文件 0600。
root 内容检查通过，服务 UID 995、994 却不能导入 `paho.mqtt.client`。
服务日志与两个显式降 UID 的只读测试分别确认了这一差异。

已审脚本 `scripts/repair_paho_public_modes.py` 仅验证并修改固定两个公开库目录，
不递归改整个虚拟环境、不改 owner、不碰任何秘密或其他包。固定 wheel 与校验器
摘要、文件 inode/内容、目录成员先验证再改目录 0755/文件 0644。

- 修复：`t-gz06whtc8htepkw`，2026-09-09 00:00:02 UTC，Exit 0，35 个路径。
- 真正 systemd 沙箱导入：`t-gz06whtkzrd1w5c`，两个服务 UID 均成功导入
  Paho、psycopg；保留 NoNewPrivileges、ProtectSystem、ProtectHome、PrivateTmp，
  加 PrivateNetwork，不读凭据、不连 Broker、不改账号状态。
- 独立检查：`t-gz06whtrted3cao`，原后台 active/readyz 200，Broker 停止，
  两个临时测试单元已自动回收。

## 防回归候选

安装器只对 pip 子进程使用 umask 022，父进程和秘密文件仍保持 umask 077。
新增 Paho 文件的服务用户可读性、路径可遍历性门禁；不能只看版本或 root 导入。
本地测试证明子进程掩码不会影响父进程的严格掩码。

## 仍需完成

按回退后的新现场恢复原服务权限、候选代码和服务单元，保留账号/密码/迁移/dynsec。
真实 systemd 导入已证明不需要为了加载依赖而解除 OS 账号锁定或过期状态。
数据库账号在回退后为 NOLOGIN，重新启用必须精确绑定原 OID、comment 和权限。
业务服务实际启动、稳定性、数据入库、公网 TLS 与真实 ED1 联调尚未验收。
