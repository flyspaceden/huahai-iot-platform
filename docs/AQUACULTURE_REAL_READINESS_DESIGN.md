# 真实水产预警准备与观测契约 R1

日期：2026-09-07。在本阶段业务代码变更前冻结设计。已上线54f729e数据库演示保持独立；本阶段不将TEST_ONLY改标为DEVICE，不自动建立真实池塘/批次，也不启用设备控制。

## 交付范围

R1交付后台真实养殖配置草稿、逐指标传感器绑定与阈值、服务端准备检查、标准来源记录、正式观测数据契约和可回放规则引擎。未完成真实入口准入时没有可用的启用操作。当前MQTT仍硬拒正式DEVICE来源，因此不从现有生成器、浏览器回放或未验证的历史inbox回填现场告警。

正式入口与事实桥接为R2：由MQTT任务提供经验证的身份、接收时冻结绑定、标定快照及落库回执，双方联调后才开放实际消费/激活。R1中的纯引擎可以用隔离测试事实验证，但不会据测试事实在生产生成告警。

## 当前代码证据

- worker按“恢复原始事实→冻结或当前metadata resolver→写TDengine/PG→mark_processed→内存事件”处理；内存事件不可充当可靠队列。
- PROCESSED表示worker先取得目标存储写成功回执，不等于跨库原子提交或现场身份验证。
- TelemetryTags只有station UUID和gateway/sensor code；MQTT bindings另保留inbox_id、gateway/sensor UUID、credential_version、tags和metric_snapshot。
- 既有约束只允许同一基地同一指标一个ACTIVE传感器，多池同指标多探头需要协议与数据库后续演进，本阶段不静默放宽。

## 后台操作

新增“真实养殖配置”页，演示页不变。

1. 在当前授权基地创建配置草稿：现场池名、鱼种、学名（未确认允许空）、生长阶段、同基地批次（可暂不绑定）、负责人说明。
2. 选择协议指标和已建档传感器；由服务端返回规范单位、sensor/gateway UUID、来源、状态和有效标定资格。不能以“正常”展示文案代替结构化资格。
3. 每指标填写允许/最佳/严重上下界、独立样本数、触发时长、最大间隔、过期时限、恢复余量和恢复时长，以及标准名称/编号、条款、适用条件、链接。
4. 保存草稿不等于审核通过或开启监测。读取准备检查列出缺批次/物种未确认/缺传感器/测试源/未标定/入口未准入等问题。
5. 当前未提供正式启用API；页面明确“待真实入口联调与规则审核”。默认不公开真实池名与规则到公开大屏；将来需明确发布投影范围。

草稿读写必须带UUID关系、版本与幂等键；编辑仍只允许平台/组织管理员并执行同基地关系检查，不授观察者或确认告警人员修改规则权限。没有现场资料时只显示空态，不创建样板真实记录。

## 数据与API

全局022新增独立 `iot.aquaculture_live_configs` 和配置版本历史，FORCE RLS，管理登录没有表DML，公开runtime不能读取/写入；通过既有受保护RPC维护。

- GET `/api/iot/admin/v1/aquaculture-real?station_id=<uuid>`：配置、候选批次/传感器/指标及准备检查。
- POST `/api/iot/admin/v1/aquaculture-real`：创建DRAFT配置，带Idempotency-Key。
- PATCH `/api/iot/admin/v1/aquaculture-real/{id}`：更新完整配置，If-Match+Idempotency-Key。
- 不提供DELETE、activate或写入观测的公开/管理API；正式事件必须来自内部可信生产者。

配置字段：unit_name、species_name、scientific_name、species_confirmed、growth_stage、batch_id、responsible_note、rules。每规则含metric_code、sensor_id可空、unit由注册表提供、minimum/maximum、critical_minimum/maximum、ideal_minimum/maximum、min_samples、duration_seconds、recovery_seconds、max_gap_seconds、freshness_seconds、hysteresis、standard_name/number/clause/scope/url。所有阈值均须有限，严重区间须在允许区间之外，恢复区间不得为空；同一配置同指标不重复。

准备检查必须保守：当前无经验证DEVICE入口，始终返回 `DEVICE_INGRESS_NOT_VERIFIED`；规则未经过独立审核返回 `RULE_REVIEW_REQUIRED`。其他缺失项仍应逐一显示，不能因为总开关关闭而省略可修复问题。绑定别站批次/传感器直接拒绝保存；本基地测试传感器允许作为草稿候选，但明确不能通过现场资格。

## 正式观测契约

内部事实需要稳定observation_id、持久化原始记录引用、station/gateway/sensor UUID、metric_code和单位、source=DEVICE、quality、observed_at和received_at、time_source、credential_version、冻结绑定版本、标定版本、真实入口批准版本、storage_status=STORED及目标存储回执引用。不能由客户端自行提交布尔 `is_real=true` 授权事实。

纯Python引擎接受已由可信适配器验证的事实对象与规则，仍检查DEVICE、完整证据引用、匹配的站点/传感器/指标/单位、时区时间与有限数值。测试源、缺存储回执、错绑定一律拒绝；BAD/SUSPECT显示质量异常并保留已有风险。相同观测或同刻采样不重复计数；冲突事实显式异常；迟到重排结果确定；断流保持未恢复状态；普通越界需要样本数与时长；严重线即时触发；恢复迟滞；重入新事件；未触发前不同方向的样本不合并累计；已经触发的同一规则事件遇方向反转，记录方向变化并保持最高风险，直到完整正常恢复窗口结束，不能清掉旧风险。

R2可靠消费应使用与PROCESSED提交相协调的持久outbox/补扫检查点，按原始记录身份幂等。实际源身份由冻结MQTT binding和已批准producer contract验证，绝不只按inbox.source字符串判断。新增桥接需同时升级相关worker并验证重启重投，不在本阶段修改共享worker/runtime或解除MQTT TEST_ONLY门禁。

## 验收

- 配置CRUD正向、版本/幂等、管理员/观察者、跨站批次/传感器、规范单位和非法阈值、无真实入口不能启用。
- 真实PG迁移前置021、FORCE RLS、登录无表权限、runtime无访问、重复创建幂等、配置历史、保留式回退。
- 纯引擎的真实事实契约否定测试及越界/重入/恢复/断流/质量/乱序/重复测试。隔离测试事实不代表实际DEVICE接入完成。
- 后台加载/空态/保存/冲突、旧请求竞态、标签与准备原因；保留旧演示和公共大屏回归。
- 本轮不预设现场池塘和物种，不写生产数据。是否发布配置页由候选冻结后的统一发布流程决定；物理网关联调与R2启用单独记录。

## 现场联调资料

需要基地与池号、实际鱼种/阶段、批次、网关型号与固件、传感器型号/协议/单位/量程/频率、标定资料、安装位置、采样时钟能力和负责人。凭据另走受控文件，不写入本表或公开文档。

R2桥接还必须管理完整历史/持久检查点；纯引擎最多接收10,000条，不能任意截断仍未恢复事件的起点。`live_decision_allowed=false`时禁止依据历史recovered字段解除在线告警。

连续性窗口同时受最大采样间隔与过期时限约束；任一超出即重置候选/恢复累计，不能把已发生断流的两点拼成持续超限。

## 实施验证

本轮结果与发布边界见 [R1验收记录](AQUACULTURE_R1_VERIFICATION_20260907.md)。
