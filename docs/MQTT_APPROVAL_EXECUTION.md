# MQTT 审批与配置执行候选

2026-09-07；仅 `codex/mqtt-admin-m3` 本地候选，未部署公网 MQTT。

## 用户流程

当前基地选择已登记网关 → 操作员提交接入/轮换/撤销申请 → 另一位组织管理员或平台管理员复核 → 独立配置进程应用 Broker 权限 → 验证成功后显示已应用。

申请人不可自审；仅申请人能取消待审批或已批准但未执行的申请。配置中不可取消。普通 REVIEWER 角色没有网关激活权限，不因本功能扩大权限。已应用只表示凭证配置完成，不代表设备在线或数据已存储。

## 实现边界

- MQTT 子目录迁移 `006_request_approval.sql`，不占用鱼类全局 021。
- 新增 POST `/api/iot/admin/v1/mqtt/requests/{id}/review` 和 `/cancel`；复用登录、Origin、CSRF、作用域，要求 If-Match 与幂等键。
- SQL 独立审查身份、审批证据、版本、基地权限与来源策略；审批时定下一年有效期，快到期且盒子在线时由到期服务自动续（迁移 next/146）。取消/拒绝/失败/已应用终态不能复活。
- 网关在 APPROVED/APPLYING 期间不可变更节点或基地。审批、取消、执行使用同一网关 advisory lock。
- `huahai_iot.mqtt_provision_worker` 只处理 APPROVED/APPLYING；使用独立 provisioner 数据库角色和 Broker 管理身份，后台页面及管理 API 不持有 Broker 密码。
- 初次凭证在私有目录原子、无覆盖保存后才操作 Broker；同一批准重试复用同一凭证、版本及到期时间。不会在控制台输出密码。
- Broker 操作开始后的异常保留 APPLYING，退避 30 秒自动重试；执行前无效请求才失败。撤销在有效期之后仍继续收敛禁用。
- 原 TEST_ONLY 限制、到期扫描、精确 topic/client-ID ACL、独立 QUEUED/STORED 含义保持不变；未开放真实 DEVICE 数据来源。

## 故障与运维边界

凭证发布使用同目录临时文件、fsync、硬链接无覆盖发布。极窄的 link 后 unlink 前进程崩溃可能留下同 inode 双链接；重入会安全拒绝，必须运维核验后处理，不声称任何崩溃均自动恢复。不得盲目删除已启用凭证重新生成。

人工数据库重绑与 worker 锁顺序可能造成死锁，由 PG 回滚一方；后台现有网关编辑并不提供基地/节点重绑。不得绕过冻结保护强行更新。

安装本分支包后运行入口为 `python -m huahai_iot.mqtt_provision_worker --help`；当前工作树复用旧虚拟环境，本地须使用 `PYTHONPATH=src .venv/bin/python -m huahai_iot.mqtt_provision_worker --help`。部署前必须配置独立账号、证书、受限凭证目录和调度；沿用独立 expiry 调度。候选中没有安装任何线上服务，也不将 `10011` TCP 试点端口描述为 MQTT。

## 验收

主任务独立检查子任务实现后执行：前端 139 项通过，`npm run build:api` 的 TypeScript/Vite 构建通过；后端全量 **560 passed / 9 skipped（115.59秒）**，包含真实 PostgreSQL 全迁移、受限角色、审批/取消、新 worker 故障恢复、网关锁排他及取消后不执行、真实 Broker 凭证生命周期和原接入回执测试。Ruff 与 git diff --check 通过。

9 项跳过为 8 项既有独立管理数据库变体和 1 项未配置的真实 TDengine 变体，均不视为本轮通过。初轮全量发现专用部署 dry-run 需要 dist/api，而普通构建生成 dist；按项目 build:api 重新构建后全量重跑通过，未为绕过检查修改部署脚本。

真实 Broker/PG/TDengine 接入是独立验收层；本轮新审批 worker 故障注入使用真实 PostgreSQL 与可记录权限变化的 Broker 替身，不冒称硬件验收。

后续需要：真实 Broker 完整审批驱动验收、调度及凭证交付配置、与已发布鱼类功能按差异整合、线上部署审批、设备配置与一网关一传感器端到端联调。

后续本地验证更新：真实Broker的审批驱动接入/轮换/撤销已通过，云端条件及候选服务见 [MQTT部署候选](MQTT_DEPLOYMENT_CANDIDATE.md)。此更新仍不表示线上MQTT或实体设备已经接通。
