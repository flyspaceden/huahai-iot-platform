# `admin` 自审与自行应用：2026-09-27 发布记录

## 范围与规则

- 仅现有登录名为 `admin` 的账号，在账号 ACTIVE、已登记并确认 MFA、持有有效且 ACTIVE 的 `PLATFORM_SUPER_ADMIN` 角色时，可以作为自己提交的管理变更的审核人与执行人。
- 其他账号保留原有的不同人审核/执行约束；该例外不授予新角色、不绕过请求版本、证据摘要、幂等、操作审计或业务校验。
- 覆盖既有管理审批 RPC 与底层触发器约束，包括指标目录、角色变更、校准、巡检、遥测更正、建议及投喂安全等。传感器模板等已经采用直接管理模式的路径不因本次变更扩大权限。
- 不是把所有超级管理员账号都设为可自审；只有上述指定账号满足条件时才适用。

## 实施与验证

- 独立工作区：`codex/admin-self-approval-20260927`。迁移文件 `sql/postgresql/migrations/023_admin_self_approval.sql`，SHA-256 `23f855a01391a0d7c4e158f240e472ffc9fd30fcd301046cf6755405c7de8493`。
- 回退文件 `sql/postgresql/migrations/023_admin_self_approval_rollback.sql`，SHA-256 `11163699ce9b8702232367dd2ba971649da5c64762a8acbd66e65890d12f9a58`。回退只收紧未来审批；历史已完成记录保持可审计、不删除。
- 本地在一次性 PostgreSQL 16 容器完成迁移应用、重复应用、回退、重新应用及合成账号隔离测试；指标新增和角色变更的 `admin` 自审/自应用集成测试通过，普通账号自审被拒。相关 Python、前端测试及 API 模式生产构建通过。其余审批域通过生成器精确替换、SQL 安装与既有回归覆盖；未声称每种业务域均做了线上真实变更。
- 线上通过原有两段 SSH 通道：本机到网站跳板机，再由网站专用 `huahai-iot-ops` 身份到物联网内网 ECS。直接使用本机密钥连接 IoT 内网主机被拒，是因为专用第二跳私钥按现有设计只保存在跳板机，不代表 SSH 通道整体故障。没有新增账号、密钥或公网端口。

## 线上结果

- 部署前只读检查：PostgreSQL healthy；迁移 `012_admin_calibration_write` 为 APPLIED，`023` 尚不存在；`admin` 为 ACTIVE、MFA ENROLLED、有已确认且未撤销的 MFA 凭据及有效的平台超级管理员角色。基础业务行数为基地 12、网关 13、传感器 130。
- 先做完整 PostgreSQL `pg_dump -Fc`，通过非空与 `pg_restore --list` 校验，再在单事务中应用精确迁移。备份及迁移/回退 SQL、应用日志保存在 IoT 主机 `/data/backups/huahai-admin-self-approval-20260927/20260927T051800Z`。
- 应用返回 `MIGRATION_023_APPLIED admin_self_approval=t business_counts=12|13|130`。线上复核：`023_admin_self_approval` 为 APPLIED；`admin_can_self_approve(admin)=true`；`phase5_select_checker(admin, ..., 'metric.change.review', true)=admin`；其他账号自审例外计数为 0。PostgreSQL、`huahai-iot-admin.service` 与 `huahai-iot.service` 正常。遥测消息数持续增长，故不把该实时计数作为前后必须相等的条件。
- 本次只应用数据库迁移，未覆盖并行开发的大屏或水体 pH 代码，也未部署管理前端新文案。线上真实浏览器创建→审核→应用的验收仍应针对实际业务请求单独确认；不要把数据库验证等同于 pH 观测成功。

## 回退边界

如出现异常，先保留现场日志并确认不再提交新的自审请求，核对上面的迁移摘要及完整备份，再以数据库 owner 执行已保留的回退 SQL。回退会恢复不同人审批规则，并以 `NOT VALID` 约束保护未来记录，不改写既有已自审记录。执行回退与业务结果应再次分别验收，不能只看服务进程仍在运行。
