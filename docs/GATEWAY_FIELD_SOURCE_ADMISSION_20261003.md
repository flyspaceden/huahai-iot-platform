# 新管理基地的现场设备来源准入

现场问题：新基地按现有规则建为 ADMIN_MANAGED / FIELD_UNVERIFIED，启用与ED1 V2真实检测通过后，“准备设备身份”仍被 MQTT_SOURCE_POLICY_FORBIDDEN 拦截。原 MQTT 请求、签发、DEVICE admission及入库全链路均要求基地 DEVICE 来源；不能只放宽请求或为单个基地手工改值。

本轮在既有 gateway_onboarding_mutate 的 prepare 事务中增加受限准入。继续保留 actor/站点范围、拥有者、版本、设备检测、硬件绑定、已审核安装包、原MQTT审批/签发/入库门禁。只有 ACTIVE、ADMIN_MANAGED、FIELD_UNVERIFIED、未现场验收的空基地，归属 ACTIVE 的非测试组织，目标网关 PENDING、无既有身份、检测为支持的ED1 V2/2.1.6并绑定同硬件摘要，才将 source_type 改为 DEVICE。

不转换测试基地、历史导入或有旧接入凭据、身份/申请、其他工作网关、传感器/配置、历史观测、核心排队入库或通道排队/已存数据的基地。先在原网关互斥锁内锁基地、组织与目标网关，核对后来源变更、完整准入审计、mqtt_submit同事务提交。普通字段API不能修改来源，也不增加Web角色的表写权限。

来源准入不改变 data_truth、field_telemetry_verified 或采样质量。FIELD_UNVERIFIED 与 false 保持；程序安装、MQTT登录、首条持续STORED、实际精度及冷启动另行验收。准备后取消不自动倒改来源，避免影响其他后续接入；迁移本身仅修改RPC定义，不批量改基地或历史数据。

审计记录 actor、station/org、session、安装包、硬件摘要及来源/验收标记/版本的前后值。回退恢复原RPC定义，保留已产生的准入审计和设备记录，不反向批量改来源或整库恢复。

验证：37 项真实隔离 PostgreSQL、新准入、原 onboarding/MQTT、有限重试组合通过，另原 API 定向通过。新管理基地从检测/准备到 DEVICE/APPROVED、FakeBroker签发、INSTALL_READY、SQL mqtt_node_source 与数据库权威快照的 Python resolve_source 验证通过；未宣称真实设备采样入库。覆盖平台超管、授权 ORG_ADMIN/STATION_OPERATOR 与受限角色下其他网关旧凭据可见/拒绝、跨基地拒绝、历史/排队数据拒绝、同事务失败恢复、同键重放以及双网关同时准备仅一次来源审计。

新范围内只对Postgres 40001/40P01写事务回滚做最多3次新事务重试，相同参数/版本/幂等键；业务拒绝、真实版本冲突、网络/设备IO不重试。源码、SQL及限定发布脚本均经独立只读审查，High/Medium已清。发布回退针对提交响应丢失重新读取登记/RPC SHA，未知状态不覆盖；3项故障注入通过。

候选 SQL SHA256 `5e30b2e5fdd28fef0d7a15f474083443447c826682eb115edace280386d2fafc`；Python `gateway_onboarding.py` SHA256 `05f09af3b86db4e34cab30bd6ba3ccb9670e683e65c3bc430303b839eb2cfc79`。已通过线上精确旧RPC/源码、服务健康与迁移未应用预检。实际部署输出 FIELD_ADMISSION_DEPLOY_PASS_NO_EXISTING_STATE_CHANGE，备份 `/data/backups/huahai-gateway-field-admission-20261003/`，dump 204,442,322 字节、目录验证通过。原身份/配置/程序/基地行在迁移前后完全相同；管理API已恢复健康，入库及签发/交付不重启。真实安装与后续采样验收分项记录如下。

## 首台新盒子的真实安装验收

2026-10-03（America/New_York），用户在另一台 Mac 的 Chrome 完成设备检测、准备身份与安装，截图依次显示安装进度、等待上线和“网关已就绪”。线上数据库只读核对：基地“阳江永兴水产”，网关“华海/永兴ED1-V2-0001”（`365aab14-1781-4dfe-9a8a-ea06abe81923`），会话 `ca565f3e-66b7-4d6c-b890-47ce36761c3b` 已从 WAITING_DEVICE 转为 READY，无错误；网关授权 ACTIVE，MQTT 身份 ACTIVE / SYNCED / DEVICE，实际应用 1.1.0、应用与本地健康均 HEALTHY，ONBOARDING_PROOF 基线已建立。

基地来源已按受限准入变为 DEVICE；data_truth 仍为 FIELD_UNVERIFIED，field_telemetry_verified 仍为 false。最近运行回报接收于 `2026-10-04 01:02:24.734423+08:00`，查询时距接收 14 秒：config_revision 0、channel_count 0、queue_pending 0、clock_valid true。尚无采集配置版本及通道入库记录，因此页面的“未配置 / 尚未回报”指传感器配置，不能当作安装失败，也不代表传感器已经产生数据。

本次同时只读核对原 V1（ed1-yangjiang-01）：程序仍为 1.0.6 / HEALTHY，配置仍为 13/13 APPLIED。本次验收未向旧盒子发出升级或硬件命令。

下一步从“实体传感器与测点”的“新增传感器”选择已发布型号、实际硬件地址和测点，检查变更后保存并同步；核对设备已生效及新鲜 STORED 读数。黄色现场维护区为独立的硬件改址入口，只有实际需要改址时才执行，不能将其视为新增传感器的必要步骤。首探头配置 ACK、持续入库与页面显示、独立供电冷启动及测量校准仍待分别验收；本轮没有重做网络出口隔离测试。
