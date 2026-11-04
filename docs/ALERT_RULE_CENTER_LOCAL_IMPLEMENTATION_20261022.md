# 预警规则中心独立本地实现记录

记录日期：2026-10-22；本轮测点增量更新于2026-10-23（客户端时区）。状态：**本地候选已实现本节所列范围，PC与微信开发者工具交互核验仍在进行；未发布。**

本文接续[目标设计](ALERT_RULE_CENTER_DESIGN_20261022.md)，记录当前实现、证据和缺口；接口字段见[本地API契约](ALERT_RULE_CENTER_API_CONTRACT_20261022.md)。原设计的24／48小时是目标范围；用户最新确认本期先做**24小时**，本轮没有48小时可用入口。本文不把设计目标、合成数据或测试通过写成现场能力。

## 1. 工作区与边界

本轮后端／PC位于独立工作区 `huahai-iot-platform-alert-rule-center-20261022`，微信小程序位于 `huahai-iot-miniapp-alert-rule-center-20261022`。本地联调使用新建专库、独立服务及开发端口；微信使用独立项目和本地存储namespace。没有把这些候选部署到服务器、上传微信、迁入旧微信数据或重算旧业务。

最初新库执行93个组合迁移；追加076—082后累计100个，本轮083仅在新专库演练并应用后累计101个，前100份已应用文件摘要保持，未改原库；最初使用夹具前业务记录为0，未使用canonical seed。073增加规则／版本／基线／试算／天气批次，074接共享气象事实，075限制气象来源投影。075保留已验证文件，SHA-256为 `b0fd068241c9203298821b620b31e1e5583e1ed6e05bf49c8ea1c94bbed2d44d`，与[迁移回执](../.local/rule-center-dev/schema-receipt.json)一致；后续修改需追加迁移，不改写该文件。

本页链接的 `.local/` 回执是本地忽略的验证材料，不随源码提交；部署环境不能据此假定服务、迁移或供应商已就绪。连接信息与登录凭据不写入本文。

最后将新本地HTTP服务的会话名称分离为 `huahai_rule_center_session`／`huahai_rule_center_mfa`，只重启8960；[3项只读HTTP补验](../.local/rule-center-dev/local-cookie-isolation-receipt.json)确认正常登录、独立会话名称及旧名称不被新服务接受，没有外呼或修改旧服务。此前同名Cookie是否曾影响旧本地浏览器登录状态未追溯，不能据此声称旧本地会话完全未变；原系统源码、数据库及生产服务未改动。

## 2. 当前已实现范围

| 范围 | 当前实现与保留行为 |
|---|---|
| 公司规则库 | 草稿、版本历史、检查、明确生效及停用；保存新草稿保留原active版本。条件支持有限compare／all／any、明确窗口／覆盖／时段，未核阈值不预填。日变化分别表达为当日振幅、滚动窗口振幅、窗口首末变化。 |
| 权限与审计 | 新read／edit／activate、基线read／edit／confirm、试算read／run、天气configure分别授权，不由旧角色通配继承；公司／塘范围、CAS、原命令幂等保留。新规则／固定基线／气象配置及随后确认的公司鱼种／阶段标准可按对应配置权跨创建人修改；服务端固定免复核NONE，独立生效／停用／确认仍需各自动作权。原作者及版本审计保留，不放宽POND_SPECIES_ALERTS逐塘来源／现场阶段、普通生产／库存／照片或通用记录更正及其原复核。 |
| 实际评价 | 接入既有worker和事件／通知发件箱。基础界限先处理；缺数返回UNKNOWN，旧样本不能反复凑持续，测试事实不冒充正式输入。可靠实测OR分支独立成立时归实际异常；确需预报支撑时归预测风险。支撑类别变化另记关联事实，旧证据保持，不伪造恢复。 |
| 总览与原因 | 配置覆盖、可判断塘数、实测异常、预测风险和历史试算分开；无权数字不补0。原因按需读当时条件、采样／预报时间、品种来源阶段、标准／基线／规则／预报版本；重验本塘权限，不用最新配置覆盖历史。 |
| 人工基线 | 创建候选、建立新候选版本、人工确认固定版本；规则明确引用baseline_id及baseline_version，旧确认版本可查，不自动随异常漂移。 |
| 气象与24小时预报 | 基地气象测点绑定、腾讯24小时逐小时适配、明确手动刷新、不可变批次及来源版本；外部transport在事务外，返回后重新认证与核对范围／来源／位置。结构化预测当前仅接空气温度；气压、雨量、数值风速、湿度等缺字段不补0，不把气温当塘水温。 |
| 隔离试算 | CURRENT_HYPOTHESIS与AS_WAS两种模式（本轮补充见下节）；有界时间／塘／样本，缺数／截断保留未知。采集时归属由受限RPC证明，可用其后换绑的有效历史事实；不写正式评价状态、事件、outbox、个人mute或设备指令。报告读取重验实际塘及完整定义涉及的塘。 |
| PC与小程序 | PC单个“预警”模块内按任务分类；手机保留“工作台／生产／照片／我的”四底栏。旧公司品种标准、逐来源人工阶段、单塘加严／提醒、监测趋势、旧记录／参考／建议及本地演练均保留对应入口。源指标按本期支持范围筛选，旧不支持草稿明确不可用并保留原值。 |

PC是主要配置端，小程序按权限提供查看与设置；两端读取同一后端版本。界面采用农业绿、必要大字与触控目标，条件和原因逐层展开，避免次要标签及重复说明。版本冲突保留本地输入供对照；未知写回执沿原命令重试，不能误写成功或关闭弹窗后静默换新命令。

## 3. 已有验证证据

以下是不同验证层，数量不相加，不把较早源码结果套给最后改动。用户最新跨创建人／免复核口径变更后，授权核心阶段作者8文件144项通过；随后完成选定证明路径／原始输入索引及事件时钟集成。第二轮结果如下；此前root143、PC140、mini434／23／39及HTTP73／末检14保留为历史证据，不称最新全量重跑。

### 第二轮：配置授权与选定证明集成

| 层面 | 最新证据与边界 |
|---|---|
| 后端作者定向 | [最终12文件233项通过](../.local/rule-center-dev/backend-author-final-20261023T025420Z.json)，测试前后源码hash一致。root引擎44项是其中子集，不另行相加；这些是纯／假事务等定向验证，不是现场输入或供应商验收。 |
| PC权限读取阶段 | [35项及TypeScript／API构建通过](../.local/rule-center-dev/pc-configuration-permission-tests.json)；此前140项没有在最后窄修后全量重跑。 |
| PC首屏与空草稿后续窄修 | [分层作者回执](../.local/rule-center-dev/pc-initial-alert-entry-tests.json)：首屏／空条件摘要相关79项通过；随后追加公司标准设置员落点，仅跑该新增1项（50项未选），没有重跑79。最后TypeScript／API构建、地图资产／lazy引用与diff-check通过，4份最终源码hash绑定独立只读复核H/M/L=0。 |
| mini作者定向与静态 | [最终作者回执](../.local/rule-center-dev/mini-configuration-permission-author-tests.json)记录43项通过，native静态检查90JS、61JSON、49路由、57WXML、62WXSS（含本地private config计数）。此前434项没有重跑；静态通过不等于全部页面触控或真机通过。 |
| 新服务与专库 | [配置验收48项PASS](../.local/rule-center-dev/configuration-http-acceptance.json)：前43项为真实HTTP及合同检查，脚本随后因夹具键误写中断，修正后仅补5项只读数据库检查，没有重放写入。跨作者规则v7、基线v6保留原作者及新版本NONE；编辑／生效／停用／确认分权、命令重放及普通生产访问拒绝已核。 |
| 气象最小权限 | 上述48项包含仅配置员读取必要基地目录／源元数据、不能读取天气事实及越基地拒绝。配置写入因缺真实坐标证明返回409，未做正向气象绑定，外呼为0。不能据此称真实天气已接通。 |
| 独立只读复核 | 授权核心、选定证明／事件时钟、mini配置入口／天气事实隔离，以及PC首屏／空草稿窄修均已由其他作者定点复核闭合；源码hash、各自检查范围见下列审查回执。该复核不代替root的纯引擎复核、真实HTTP或界面验收。 |

最新mini大字selector与WeatherEdit的模拟器交互仍待验收，当前开发者工具窗口在屏外，CLI重开成功不等于可点击；PC本轮实际登录与保存进度见第4节。此前PC基线v2／低氧生效v3与旧mini停用操作保留为各自版本的实际界面证据。

### 后续窄项：公司鱼种／阶段标准

随后用户确认的SPECIES_ALERT_STANDARDS窄项已完成源码修改：有公司标准设置权可跨作者保存、服务端NONE、重放重验设置权；POND_SPECIES_ALERTS和普通事实门禁保留。作者3个相关纯／假事务测试文件85项通过，包含新增11项标准授权反例；ruff及diff-check通过，旧专库PG套件未运行。其他作者[独立只读审查](../.local/rule-center-dev/species-standard-readonly-review.json)H/M/L均为0，4份产品／测试hash一致，未代跑HTTP或数据库检查。

主任务只重启新8960服务后，[公司标准25项HTTP／数据库验收](../.local/rule-center-dev/species-configuration-http-acceptance.json)全部PASS：owner创建v1、仅standard_configure的非作者保存v2均NONE，原作者与合成旧值4／新值4.2均保留；同命令幂等、CAS409、客户端复核字段422、无标准权403、逐塘来源维护403、生产读取403及跨公司拒绝已核。仅撤销新增合成设置员的设置权后原命令重试403，finally恢复该权限，目录仍v2；未创建塘现场来源，正式事件／outbox均为0、无外呼。上述85、25、233、48各是不同验证层，不相加为完整套件；没有改已应用迁移或旧服务，也不把合成阈值当真实鱼种安全值。

### 后续窄修：当前假设试算时钟

纯／假事务反例已复现：开始前20分钟发布、仍有效的24小时预报，在120秒试算内要求持续60秒，旧调度只在issued／sample时点transition，结束仅求结果，导致没有应有的候选OPEN。当前仅修`alert_rule_center.py`试算调度与专门测试，不改共享引擎、天气接口或RPC，也不回填旧报告。

新调度以有界堆补齐开始／结束、真实输入／发布时间、有效期、窗口、自然日覆盖、时区／时段和必要持续／恢复到期；有效纯预报按墙钟，实测仍需新采样，不伪造到达记录。启动前文按各来源最大窗口／stale／本地日午夜取数，最多两段、每段不超7天、每来源总2000，交界相同事实去重；预报保留原有仍有效前批次查询。新增报告字段`evaluation_count`、`context_start_at`；全请求实际评价20000次／变化时段2000条上限，超过则422拒绝，不保存部分完成报告。

[作者回执](../.local/rule-center-dev/simulation-clock-author-tests.json)记录21项新增及2项既有试算共23项通过，74项未选，ruff／diff-check通过；没有重跑引擎44／后端233或PG。root独审提出的极小DAY_RANGE覆盖和窗口外datetime.max溢出Medium已修；[独立窄复核](../.local/rule-center-dev/simulation-clock-independent-review.json)已核这两边界、H/M=0，最终独审与后续共享模块接入的hash由主任务汇总。上述是源码与合成测试证据，未运行服务、数据库、HTTP、GUI或提供方验收。

### 第一轮历史证据

| 层面 | 当前证据 | 能说明什么 |
|---|---|---|
| 后端定向测试 | root记录143项通过，覆盖生产装配、规则引擎／接口、气象及CLI相关测试文件 | 第一轮定向代码检查；不等于最新源码全量、真实供应商或探头验收。 |
| PC代码与构建 | 7个相关测试文件140项通过；TypeScript、API构建、地图资产／lazy引用和diff-check通过 | 第一轮PC源码与受影响旧组件兼容检查；构建仍有主chunk大于500kB的提示。 |
| 小程序较早全量 | 此前434例全量通过 | 较早验证层，不能当作最后窄修后又重跑434例。 |
| 小程序第一轮窄修 | 作者23项规则中心专项及静态check通过；root额外执行规则中心＋storage namespace共39项通过，日志为mini工作区 `.local/rule-center-dev/final-targeted-tests.log` | 补核来源过滤、单位、冻结来源解释、存储隔离等；属于该轮定向复核。 |
| 专库迁移 | [93迁移回执](../.local/rule-center-dev/schema-receipt.json)，075文件hash一致 | 新专库准备与受限角色边界，未改旧库；不是生产迁移。 |
| 新服务真实HTTP | [73项HTTP回执](../.local/rule-center-dev/http-acceptance-20261023T010628.json)为PASS、73／73通过，external_calls为0 | 新服务路由、权限／版本／数据读取等合同；不证明外部天气或微信投递。 |
| 最后范围与SQL边界 | [14项末检](../.local/rule-center-dev/final-http-scope-receipt.json)通过：定义涉及A、B但仅试算A的报告，A-only用户GET404且列表不泄露；底层5参RPC禁止runtime直接执行，受限天气wrapper可执行 | 服务器已重启载入作者最终Python后，补核报告引用范围和SQL入口。 |
| worker受限运行 | [UNKNOWN回执](../.local/rule-center-dev/worker-unknown-receipt.json)：受限runtime评价6规则／2塘，无真实探头，未外呼 | 无有效设备输入时保持未知，不能当成真实异常正向链已通过；该评价数也不是当前启用数。 |
| 独立审查 | [PC](../.local/rule-center-dev/admin-readonly-review.json)、[backend](../.local/rule-center-dev/backend-readonly-review.json)、[mini](../.local/rule-center-dev/mini-readonly-review.json)三份0600回执，发现及定点复核均闭合 | 各作者之外的只读审查；源码hash及未检查范围以回执为准，不替代UI／现场验收。 |

第一轮最后专库末检只保留4个TEST_ONLY合同事件，正式事件及outbox均为0。另已停用4条此前联测残留的active合成规则，历史保留；第二轮只读回查亦确认未伪造正式预警、无外发通知且无启用合成规则，没有把合成事件当真实告警。

## 4. 实际界面核验进度

- **PC**：已实际操作基线候选并确认到v2；完整低氧规则已走通草稿→检查并生效v3→版本详情，定义、单位、持续等字段已在实际界面核对，[生效截图](../.local/rule-center-dev/pc-rule-enabled.png)已保留。这些是新专库合成验证，不是发布安全默认值，也不证明真实探头已触发；其余界面流程按下列指定范围继续核验，不把该较早记录覆盖为最新全量GUI结论。
- **PC配置编辑员首屏与草稿摘要**：在最终窄修源码下，主任务用正常密码会话登录，重新选择公司后未点击“预警”即直接进入规则库；没有最近作业403，空草稿显示“待完善条件”，仅有编辑／版本动作，没有生效／停用。见[初始规则库截图](../.local/rule-center-dev/pc-config-editor-initial-rule-library.png)。这是指定配置账号与页面流程，不扩称全部角色／页面均已点验。
- **PC仅公司标准设置权**：主任务正常密码登录并只选择公司，直接进入“品种与阶段”；标准原作者为owner，设置员可编辑并保存，公司标准保存成功提示已在界面出现，塘来源维护仍无权。正常回读确认catalog v3、服务端NONE、原作者owner保留，合成lower=4.2保持，正式事件／outbox均为0；见[GUI与数据库回执](../.local/rule-center-dev/pc-species-standard-save-receipt.json)、[保存截图](../.local/rule-center-dev/pc-species-standard-only-saved.png)。这是上述25项HTTP阶段目录v2之后的一次明确GUI保存，不把合成值当安全默认阈值。
- **PC仅气象配置权**：默认落点窄修前，主任务已正常密码登录、选公司并进入仅气象／接入菜单，基地选项仅baseA；弹窗选择腾讯、填写原因后保存，真实返回409坐标证明依赖提示，输入和选项保留、来源仍v0，见[界面截图](../.local/rule-center-dev/pc-weather-config-only-dependency.png)。没有读天气事实、正向绑定或外呼；该指定GUI证明依赖错误处理，不冒充真实天气已接通。
- **PC日期窄核**：主任务已在[当前基线v6截图](../.local/rule-center-dev/pc-baseline-current-v6.png)看到日期按 `MM/DD HH:mm:ss` 显示，原冻结值不改；只核该页面状态，不扩大为所有日期字段的GUI验收。
- **微信开发者工具**：已由官方CLI打开独立项目，选用iPhone 15 Pro Max模拟器和独立storage namespace，本地测试负责人已登录并选择公司。界面已可点击；peer成员登录仅见34塘，已走通“我的→预警设置→规则库→四步详情”，没有草稿编辑入口。电脑创建的规则在手机可见，填写原因后以独立动作权停用；HTTP及专库回读v4、DISABLED、REQUIRED事后复核且原作者保留，见[双端联调回执](../.local/rule-center-dev/pc-mini-gui-rule-receipt.json)。 该REQUIRED回执发生于最新免复核确认之前，保留为对应旧版本事实；不能当成本次NONE口径的验收。其余页面与角色继续核验。

上述是本地浏览器和开发者工具观察。没有实际iPhone真机、真实微信接收、真实腾讯外呼或现场探头异常／恢复证据，不能据此称真机或完整实时链通过。

## 5. 实现边界与剩余事项

| 项目 | 本轮边界 |
|---|---|
| 规范动态指标目录 | 本轮贯通规范目录治理、受限读者、采集／规则／标准与冻结语义；新增合成49355已按正常治理接口验收。全新协议／解码／硬件仍需适配与设备实证，不能承诺任意新探头零代码。 |
| 资料导入 | 已实现PDF原件、文字层、人工选择原文片段、候选协作／历史及生成草稿；只生成DRAFT，不自动启用。扫描OCR与大模型自动抽取未实现、未调用模型。原手册临时路径已不可读，本轮使用合成PDF，不冒称原手册验收。 |
| 历史回放 | 已实现AS_WAS与CURRENT_HYPOTHESIS，冻结配置与输入证据；历史实际阶段使用后来确认的实际事实并标后补，基线确认时间按模式区分。缺证据仍未知，不代表已复现现场全过程。 |
| 测点角色与空间配对创建 | 已有同塘角色／水层／水面向下深度实际时间线、历史及双端设置，并可创建同塘两个显式测点的同指标差值；同角色多点自动配对、平均或自动选深度未实现。详见第7节，不把元数据验收当现场采样通过。 |
| 48小时预报 | 用户明确本期先24小时；没有48小时可用入口，不以日级预报冒充48小时逐小时能力。 |
| 跨创建人更正与免复核 | 新COMPANY_ALERT_RULE／ALERT_BASELINE／ALERT_WEATHER_SOURCE已按对应权限及完整范围落实跨创建人配置更改和服务器NONE，第二轮48项已核该范围。后续SPECIES_ALERT_STANDARDS窄项另有85项作者定向、独审H/M/L=0、新服务25项HTTP／数据库验收及指定PC设置员GUI保存v3，不沿用233项／48项结论。POND_SPECIES_ALERTS来源／现场阶段和普通生产等路径不在授权扩展范围内。 |
| 日期展示验收 | PC已完成白名单时间字段展示，保留原冻结值，独立只读复核通过；[第二轮UI作者回执](../.local/rule-center-dev/pc-ui-second-pass-tests.json)记录27项定向及TypeScript／构建通过。当前基线v6的 `MM/DD HH:mm:ss` 显示已由指定GUI截图观察，其他日期字段仍按实际范围继续核验，不称全量日期验收。 |
| 供应商与现场效果 | 实际腾讯账号／参数／额度、微信授权与收件、探头质量标定、异常持续／恢复、设备归属、端到端时延仍需各自实证。新代码与回执未部署、未上传／提审／正式发布。 |

下一步继续测点档案、显式两点配对与基线重确认的PC／微信开发者工具最新页面触控；真实天气、微信／真机、现场探头与发布分别验收。已实现范围以本轮下节补充为准，不用扩大测试数量替代现场证据。

手机四步骤导航已按实际模拟器查看改为两列等宽、当前项深绿白字，保留17px与48px目标；独立CSS只读复核无High／Medium。该较早样式后的native静态检查为88JS（含1份私密本地config）、59JSON、48路由、55WXML／60WXSS；最新配置编辑器后的90／61／49／57／62见第二轮作者回执，不扩称全部页面触控或真机通过。


## 6. 本轮补充：目录、资料、实际阶段与双模式历史试算

本节更新第5节原先的“动态目录／资料／历史回放未实现”状态。所有写操作仍限定8960的新专库，本轮未部署、push、微信上传或修改旧工程、旧库和设备。

### 实现与保护

- 规范指标目录由既有平台变更流程治理。受限farm／MQTT／admin／文档任务共享目录；规则、采样与历史保存语义版本、名称、单位和证明。停用指标不以旧值继续判安全；完整历史语义来自服务器冻结依据。新增076—082迁移已应用，100份文件摘要保持。
- PDF上传使用独立资料用途、功能权限和公司隔离；文字层解析任务有租约、超时、资源及次数上限。原文页码、片段及摘要由服务器固定；候选可跨编辑者协作、保留版本，生成草稿另验规则编辑及完整塘范围。文档内容只作为资料，不执行其指令；未接OCR或大模型抽取。
- 实际来源阶段有CREATE／CORRECT／VOID时间线，精确时间与仅日期分开；拒绝未来日期／时刻；仅日期时保留实际变化时刻不确定区间，当日记录上界不晚于服务端提交时刻，不暗填零点。普通员工提交立即生效并事后复核，负责人本人免复核；配置NONE不扩大到现场阶段。
- AS_WAS按当时生效配置、已确认基线和气象源版本；实际阶段使用后来核实的实际变化并标后补。CURRENT_HYPOTHESIS可使用后确认但时效覆盖的固定基线，明确属于假设。每塘冻结历史配置／输入与hash；终点停用或缺数也保留前段依据。
- 后确认提示按区间内实际输入证明累计，结束前过期仍保留使用记录；无输入不把“配置可用”说成“已使用”。新报告明确累计空数组优先；旧报告无该字段才兼容既有context标记，不重写旧报告。
- 历史试算列表只返授权摘要，最多100条；点击按ID读完整报告。两端遇坏响应、撤权、切公司或迟到响应清除旧结果，不通过POST重算查看历史；原未知写请求仍用同键确认。后台展开依据使用报告冻结的指标名称／单位和中文状态。

### 本轮实际证据

| 层面 | 指定证据与限制 |
|---|---|
| 规范指标治理 | [49355真实接口收据](../.local/rule-center-dev/canonical-metric-49355-acceptance.json)：17项检查／8次HTTP，正常申请、异人审核、授权应用；新旧两层拒绝同码改单位。仅新合成人员／元数据；本地密码会话不等于人工MFA或设备已应用。 |
| 资料与阶段HTTP | [22项真实接口](../.local/rule-center-dev/import-stage-http-acceptance.json)：合成PDF解析READY、跨作者候选／版本／草稿、权限／CAS／回执、仅日期NULL实际时刻及未来拒绝。租约UUID被序列化为字符串导致任务未结束的问题已修，原任务明确恢复READY；不是第二次上传或模型调用。 |
| 历史双模式HTTP | [最初10项](../.local/rule-center-dev/simulation-http-acceptance.json)与[最终源码补验](../.local/rule-center-dev/simulation-final-http-acceptance.json)分层记录。最新服务正常认证后分别提交两种试算，零采样均UNKNOWN；当前假设可用后确认基线但无输入，累计实际使用清单为空。冻结详情与摘要合同、正式事件／outbox均0已核。 |
| 最后定向代码检查 | root最新10个Python测试文件185项通过，包含历史23项、规则／时钟、权限回执、实际阶段和启动合同。PC试算47项、TypeScript与API构建通过；mini试算21项及原生97JS／65JSON／53路由／61WXML／66WXSS通过。上述为不同层／可能交叠的集合，不累计为全系统总数，也不沿用旧全套结论。 |
| 独立审查 | [caller与双端详情](../.local/rule-center-dev/historical-simulation-caller-independent-review.json)M1—M4闭合、H/M/L均0；[后确认投影窄审](../.local/rule-center-dev/late-baseline-projection-independent-review.json)由root审另一作者实现及反例，H/M/L均0。其余目录、导入、阶段和SQL各有对应作者外审查回执，范围与hash分别记录。 |
| 数据库边界 | [集成边界回执](../.local/rule-center-dev/post-integration-db-boundaries.json)：跨公司历史气象、候选历史不可改、伪造出处均拒绝；100迁移摘要保持。最终HTTP补验另回查正式事件及outbox仍0；本轮未外呼。 |

PC已实际从摘要打开当前假设报告，看到“无法判断”、区间初态未知及后确认参数提示，再展开冻结基线／阶段版本。新报告与旧报告提示合同分开验收；最终截图、历史模式实际页面与微信窗口状态继续记录，不以模拟页面或缓存截图冒充真机。

本轮测点实际时间线与显式两点配对已由第7节更新；待办仍包括同角色多点自动配对口径、扫描资料识别、真实腾讯24小时账号数据、最新小程序原生触控／实体手机、现场探头及异常恢复时延。相应业务口径未确认时不预填、不自动启用；未上线。

已应用076迁移末尾有一行空白，完整暂存diff-check给出格式告警；本轮保留该低优先格式项，避免改写已应用文件及100份迁移摘要。其他受影响文件无空白错误。


## 7. 2026-10-23：测点位置时间线、两点差值与配置专员目录

### 已确认并实现

测点角色、水层和深度是业务属性，与设备报文、技术测点身份及换塘归属分开。深度从水面向下，以米记录；缺项保留未知。INITIAL建立首份档案；同塘实际移层另记MOVE。具有`iot.alert_points.configure`且在塘范围内的人员可跨创建人维护，立即生效且免复核；更正／撤销使用本点总CAS和原变化版本，保留原作者、登记时间、实际时间及全部历史。INITIAL纠时越过已有移动会标冲突，不能绕用原位置基线。跨塘／基地仍走原设备移动及事后复核流程，不用水层设置替代。

083新增三张受公司／塘RLS限制的档案／事件／不可变版本表及受限测点元数据RPC；没有改变设备配置、原采样或已有迁移。managed点按已有实际归属证明解析，legacy点按有效绑定证明；窄目录只有本塘名称、指标和通道等必要元数据，不冒充设备已应用或可靠采样。移出本塘的历史点仍能从本塘历史入口查看和撤销，不读取新塘或当前设备资料。公共历史和回执移除无关技术节点／控制资料，内部审计不改。

基线确认保存逐点位置快照。塘级基线所含某探头移层，只暂停该探头套旧位置基线，其他未移动且已确认的探头可继续判断；未知／冲突不显示安全。confirm权限可对原固定值重新确认当前位置，另存CONFIRMED新版本，不要求额外edit权，也不能改值／有效期；旧基线版本及旧规则引用不自动更新。要采用新位置基线，仍须明确改规则引用并检查／启用。历史与试算冻结实际采样时的位置依据，不把旧位置读数当作移动后的新采样。

PC入口为“预警→测点与水层”，手机入口为“我的→预警设置→测点与水层”；read／configure分权，配置员不需生产、结构或遥测事实读取权。PC与手机实际时间控件均以基地业务时区解释，保留未编辑时刻精度，时区缺失或歧义不暗填。规则条件新增同塘两个显式测点、同一指标的差值，计算“主测点－对照测点”，需明确采样容差，多通道须消歧；不自动按同角色选点、不平均、不支持本期跨塘比较。

公司鱼种标准GET另返回五字段`unit_options`；来源阶段维护仅有`iot.alerts.species_configure`及塘范围也可选塘。双端主动读取配置目录，坏响应或撤权不退回陈旧bootstrap，且不因此开放生产事实。此处仍使用现有功能权限与统一资源范围的交集，不声称已新增各功能分别分配不同塘范围的模型；来源实际阶段仍按原作业复核政策。

### 本轮验证层与未验边界

| 层面 | 本轮结果 |
| --- | --- |
| 定向代码验证 | 后端288项Python、PC145项及TypeScript／API构建通过；按本轮集合记录，不与此前185、233或各作者子集累加。小程序测点阶段134项定向及99JS／66JSON／54路由／62WXML／67WXSS原生静态检查通过；最新完整执行见第8节，26份业务变更摘要由作者外审查覆盖且H/M为0。各集合按回执分列，不称全系统全量或触控通过。 |
| 新专库 | [083专库演练](../.local/rule-center-dev/point-profile-migration-dryrun.json)与[应用回执](../.local/rule-center-dev/point-profile-migration-applied.json)记录累计101个组合迁移，前100份hash未变；未修改原库、原工程或实际设备。 |
| 真实本地HTTP | [29项HTTP回执](../.local/rule-center-dev/point-profile-http-acceptance.json)通过，使用合成的元数据测点而非现场探头，读回6个历史版本；正式事件0、通知／outbox 0，没有外部调用。证明配置、权限、版本及回执流程，不证明现场采样或告警效果。 |
| 新位置上下文历史试算 | [两模式真实HTTP回执](../.local/rule-center-dev/simulation-point-context-http-acceptance.json)：AS_WAS／CURRENT_HYPOTHESIS各用新命令POST一次并GET详情，24个检查组通过；每份冻结4条逻辑测点变化与2条归属绑定，报告／输入hash与自身数据库快照一致，额外技术／审计字段未泄露。零采样仍UNKNOWN，正式事件／outbox／遥测／天气批次均0，规则版本39未变；不代表实物触发验收。 |
| 气象历史窄修 | 两处JSONB驱动绑定修复另有56项气象历史／权限相关定向通过，与288项交叠，不求和；没有真实天气来源正向绑定或新天气服务调用，不能写“真实气象联动已验”。 |
| PC指定界面及回读 | [指定PC回执](../.local/rule-center-dev/point-profile-pc-gui-acceptance.json)：实际CUA更正合成测点乙角色为“表层监测”成功；HTTP回读证实actual_at精确时刻和0.5米深度未变，未移动对象的塘级基线保持READY。新增一次CORRECT后专库profile_versions共7行，旧29项HTTP／6行是前一时点证据，分别保留；双向跨公司点目录读取另有2次拒绝核验。随后[PC移层与重确认回执](../.local/rule-center-dev/point-baseline-reconfirm-pc-gui-acceptance.json)完成合成测点乙MOVE网页保存及仅confirm权限账号重新确认：基线第3版到第4版，固定值、有效期和原依据不变，旧快照保留，新位置READY；专库测点历史现8行。不扩大成全部PC流程或实物已验。 |
| 微信开发者工具（早先阻塞状态） | CLI重开及关闭GPU加速后曾仅首次重编译同步，切页正文冻结；后续同调用激活窗口后一度恢复指定测点更正子流程，见第8节。恢复并不持续稳定，完整新页／配对及真实手机验收仍未完成。 |

未执行新真实手机、现场硬件、真实天气服务、通知发件、服务器部署、微信上传或上线。下一步补齐可靠原生GUI及真实输入的配对流程，再分别安排真实天气、手机及现场采样至预警时延验收；同角色多点自动配对仍待明确业务口径，不由系统猜定。


## 8. 2026-10-23继续验收：原生指定流程、完整小程序检查与预警证据分层

本节保留智能worker隔离持久链接入前的原生阻塞与测试时点；后续指定基线保存和本地智能演练进展见第9节，不覆盖本节历史失败或旧源码证据。

### 原生恢复、已验子流程与再次阻塞

主任务一度通过同一次CUA调用内激活窗口，再点击／滚动并核对下一帧截图恢复正文同步；工作台、我的、登录、预警设置、测点、基线与气象、基线详情等页面曾可见。窗口曾处于屏外（CG位置X=-1312），随后移回当前桌面；这不构成画面冻结根因已完全查明。没有清开发者工具缓存、修改系统权限或基础库。

[原生测点与HTTP回读](../.local/rule-center-dev/mini-point-native-http-acceptance.json)和[保存截图](../.local/rule-center-dev/native-20261023/point-saved.png)只证明一个明确子流程：本地测试负责人登录、选甲公司34号塘与测点乙→查看历史→更正→原生粘贴中文角色与理由→保存。正常HTTP回读该点总版本head4、历史4版／CORRECT，中文角色精确一致，原实际瞬间及2米深度未变，基线第4版仍READY。不是新MOVE、日期滚轮、整页全状态或实体手机验收。

基线详情曾实际读到第2版，并确认空依据会阻断提交；此后输入不可靠，未在小程序完成确认／重新确认保存。最新字段内提示尚未原生复核；最后正常GET已确认该未提交目标仍为第2版，没有因失败输入产生确认写入。它与已READY的第4版测点基线是不同验收对象，不互相套用。

随后CUA setValue出现30秒超时，多次getApp重连15秒超时；getState能列应用，但按清单displayName连接返回Invalid app。AppleScript／Quartz仍可捕获指定窗口，鼠标和输入不可靠；仅图标点击、AX路由／标题变化或旧正文截图不算通过。完整新页面、日期／时间选择、未知回执与返回流程继续保留原生验收缺口，不把曾恢复一次写成工具问题已根治。

### 两处界面窄修与完整执行

- 公共large-selector将两处不受支持的`[disabled]`样式选择器改为条件class；原生disabled、aria、当前项、取消及JS过期事件门保持。[作者定向](../.local/rule-center-dev/large-selector-disabled-class-author-tests.json)与[独立只读审查](../.local/rule-center-dev/large-selector-disabled-class-independent-review.json)均无High／Medium／Low；实际禁用外观及控制台警告仍按可用原生窗口核验。
- 基线确认／重确认缺原因改为输入框旁`confirmReasonError`，输入后清局部提示；不再把缺字段引导为“重新读取”。网络、403、CAS及未知回执的原键／原内容恢复保持，API载荷、权限和实际值不变。[作者定向](../.local/rule-center-dev/baseline-confirm-feedback-author-tests.json)与[独审](../.local/rule-center-dev/baseline-confirm-feedback-independent-review.json)无High／Medium／Low；最新原生反馈和完整确认保存未据此算通过。
- 首两次完整npm执行分别发现清单漏六个已注册页面、塘图旧总页数仍为48。只补现有验收清单及48→54静态计数，原严格true能力、导航、DOM及动态全路由集合断言保留；没有删测试或放宽业务检查。[清单独审](../.local/rule-center-dev/mini-acceptance-checklist-independent-review.json)无High／Medium／Low，两次失败日志保留。
- [最后一次完整npm及原生静态检查](../.local/rule-center-dev/mini-full-selector-baseline-final-20261023T204655Z/receipt.json)：44段脚本中27个node:test分组共535项全部PASS，另17个自定义assert脚本完成。17不是额外测试用例数，不与535相加；其18条PASS输出也不另计用例。`check`为99JS／66JSON／54路由／62WXML／67WXSS通过。仅该次完整执行为最终全量代码证据，不拼接较早失败与定向计数，不代替原生或真机验收。

### 两层预警测试不能合并为智能worker真实全链

| 层面 | 已验证与限制 |
| --- | --- |
| 基础`pond_alerts`专库TEST_ONLY链 | [实际25检查收据](../.local/rule-center-dev/testonly-alert-chain-acceptance.json)与[独审](../.local/rule-center-dev/testonly-alert-chain-independent-review.json)：9个虚拟时阶段通过正常配置／个人mute HTTP和受限事务TEST_ONLY输入，得到4个测试事件、2个`test:`状态；peer仅见本人2条mute，owner本人0条，个人静音不消除风险或影响他人，恢复后新异常不沿用旧静音。正式事件／outbox／原始遥测／天气批次／网关均0且与before相同；正式列表过滤测试事件。它不是现场采集HTTP、真实探头或实测时延。 |
| 两个QA停止点 | 首次新夹具继承INACTIVE默认值，系统正确未评价；仅精确新TEST_ONLY公司／基地显式激活后恢复，成功配置未重发。第二次脚本误以为owner能列peer的个人静音，正确RLS实际owner0／peer2；保留停止记录，仅只读收尾核对，没有改业务／权限或重跑成功评价、配置、静音。这两项是验收脚本修正，不记为业务故障。 |
| 智能规则内存集成 | 新`tests/farm/test_alert_center_lifecycle.py`两项及另选既有四项定向分列；[作者回执](../.local/rule-center-dev/alert-center-lifecycle-engine-author-tests.json)与[独审](../.local/rule-center-dev/alert-center-lifecycle-engine-independent-review.json)无High／Medium／Low。真实DSL校验→测点纯投影→`test_only=True`条件引擎→状态转换，覆盖生效后计时、新鲜采样才累计、开启／恢复／再开启、移层旧基线UNKNOWN而原风险保持、绝对界限继续保护及明确新基线版本后恢复适用。没有调用智能worker、数据库或供应商。 |
| 智能worker安全门 | 既有`alert_rule_worker(test_only=True)`返回0且不写正式状态／事件／outbox的保护保留；这项保护测试不能当作智能worker已完成真实评价全链。上行基础worker专库链与本行智能引擎内存层分别记录，不能拼成一次端到端通过。 |

本轮没有真实手机声音／微信收件、现场采样至预警时延、真实天气服务调用或上线证据；未发外部通知、未改设备。下一步继续可靠窗口下的剩余原生流程与真实输入配对，现场、手机、天气与发布另验；[最后只读核对](../.local/rule-center-dev/local-acceptance-continuation-postflight.json)另以正常GET确认测点乙head4／中文／2米及原测点基线v4 READY、未提交手机目标仍v2；专库正式事件／outbox／原始遥测／天气批次／网关均0。四个原工作区的精确HEAD与tracked clean保持，已应用083摘要`64104b62da80386c46b8122de4338da8759fe49fc5b5f0a6fdee3bb59bccd8d6`未变；不把本地分逻辑提交扩大为push、PR或部署。

## 9. 本地智能预警隔离完整链与原生续验

本节保留该次智能链、PC／屏及小程序Bearer验收时点；后续原生演练红绿、日期窄修和公开区域天气实测见第10节，原失败及旧版本证据保持。

### 智能worker隔离链与安全边界

新增显式`evaluate_drill`与独立只读演练视图，复用现有智能worker评价循环、DSL、测点投影、transition及事件保存。正式`evaluate(test_only=True)`拒写保护保持；没有把旧基础25检查或内存2项拼作本轮真实链路。每轮使用新合成公司／基地／塘／身份，服务端清单绑定run、测点、规则active_version及定义hash；输入有TEST_GENERATOR与test_only双标记，虚拟评价时间明确，不写正式遥测，不伪装DEVICE。仅本地专库显式逐阶段运行，没有启动常驻持续worker或发送服务。

私有runner才安装`GET /organizations/{organization_id}/alert-drills/{run_id}`；实际回环请求、本地模式、现成员、预警查看／试算查看和塘范围，以及清单与持久事件一致性均需核验。生产API不安装该入口。响应严格capability／全false policy；卡片是不可用于普通mute的`drill:`展示ID，公共sync拒绝演练执行回执，完整技术／账户信息不出视图。正式中心／总览／屏与发件仍过滤测试，不暂停正式轮询；演练没有声音、通知、控制或诊断动作。合同见[API契约](ALERT_RULE_CENTER_API_CONTRACT_20261022.md#本地智能预警隔离演练)。

| 层面 | 本轮证据及范围 |
| --- | --- |
| 智能链真实本地执行 | [作者29检查／9虚拟阶段回执](../.local/rule-center-dev/smart-drill-http-acceptance.json)：正常API保存候选并人工确认固定基线v2、规则草稿／检查／active v2，然后受限事务执行共享worker。未触发→持续异常→活动测试事件→重复样本不冒充恢复→新样本恢复→再次异常新建事件；最终1条test状态、2个测试组合事件（一恢复、一活动）。正式事件／outbox／raw遥测／天气批次／网关before与after全部0。合成溶氧／基线数字仅验证流程，不是公司鱼种安全标准或现场测量。 |
| 独立审查 | [源码／假事务独审](../.local/rule-center-dev/smart-drill-backend-independent-review.json)覆盖隔离与只读合同；[阶段2独立正常IAM GET及专库READ ONLY](../.local/rule-center-dev/smart-drill-phase2-independent-readonly-review.json)25项保留当时证据。[最终独立61检查](../.local/rule-center-dev/smart-drill-final-independent-readonly-review.json)已核9个原phase命令／响应、run／规则／基线版本与合成来源、恢复／再次不同事件ID、权限和正式过滤；作者29、阶段2的25及独立61不相加。该次独审曾因TEXT值“6”与数字6的QA断言停止，收据保留后按正确类型只读收尾，不记业务故障或重跑评价。 |
| PC与公司大屏 | 主任务已正常IAM登录、手动选公司并读取本轮持久演练结果，[指定GUI收据](../.local/rule-center-dev/smart-drill-pc-screen-gui-acceptance.json)记录[PC活动](../.local/rule-center-dev/smart-drill-pc-active.png)及恢复过程。最终phase8的[PC完整当前AX／DOM](../.local/rule-center-dev/smart-drill-pc-final-ax.txt)与[公司屏完整当前AX／DOM](../.local/rule-center-dev/smart-drill-screen-final-ax.txt)均含1已恢复／1紧急；[PC截图](../.local/rule-center-dev/smart-drill-pc-final.png)与[公司屏截图](../.local/rule-center-dev/smart-drill-screen-final.png)仅记录viewport，不单独证明所有卡片，数据事实另由独立61核对。演练区与正式统计分开，全policy为false；不扩大为仅大屏账号授权、真实声音或整套后台GUI验收。 |
| 小程序指定原生保存 | [指定原生回执](../.local/rule-center-dev/native-baseline-resume-acceptance-20261024.json)及[独立回读／截图核验](../.local/rule-center-dev/native-baseline-resume-independent-review-20261024.json)：此前手机目标基线v2→v3重新确认，位置READY，固定值／有效期／依据及旧版本保持。这是指定保存子流程，与旧测点基线v4及新演练基线v2分别记录，不借它证明新演练页面已进入。 |
| 小程序新演练HTTP | [本地Bearer合同回执](../.local/rule-center-dev/smart-drill-mini-bearer-http-acceptance.json)：显式本地演练身份、公司目录／选择、bootstrap及指定run读取通过，跨公司读取404；阶段8显示2事件／1活动。尚未在可靠原生窗口中以新演练身份登录并完成入口／详情展示，HTTP不代替原生触控或实体手机。 |
| 本轮源码验证 | 后端[235项作者纯／假事务](../.local/rule-center-dev/smart-drill-backend-author-tests-v2.json)，PC[85项及TypeScript／API构建](../.local/rule-center-dev/alert-drill-ui-author/receipt.json)，小程序最新[547项完整node:test及17个自定义assert脚本](../.local/rule-center-dev/alert-drill-entry-author/receipt.json)分别通过；17脚本不作为额外用例相加。静态check为100JS／66JSON／54路由／62WXML／67WXSS。较早535／543／545与定向子集保留各自时点，不合计、不拼接为全系统数量或原生通过。 |

### 两个夹具失败与最小恢复

第一次按ACTIVE插入组织被既有“初始INACTIVE”触发器拒绝，事务回滚。[真实只读证明](../.local/rule-center-dev/smart-drill-fixture-rollback-readonly-proof.json)核本轮16类新记录全部0；随后[独审通过的单次恢复](../.local/rule-center-dev/smart-drill-fixture-recovery-independent-review.json)复用原计划ID、身份和命令键，按INACTIVE创建、精确本轮ID／标记启用。原失败记录、计划摘要和旧夹具保留，没有改触发器、迁移或重跑已成功业务步骤。

首候选正常HTTP又被403正确拒绝：[只读诊断](../.local/rule-center-dev/smart-drill-configuration-403-readonly-proof.json)确认本轮配置员虽有ENROLLED标记及IAM owner记录，但没有已确认MFA凭据，不满足最高负责人豁免；旧COMPANY_ADMIN也不会继承新增预警动作。此时基线／版本／规则／业务记录／事件／状态及原键回执均0。按[独审恢复方案](../.local/rule-center-dev/smart-drill-configuration-403-independent-review.json)，仅本轮新成员显式补基线read／edit／confirm、规则read／edit／activate、试算read／run八项；原MFA、owner门禁和全局角色保持。原完整body／有效期与原键恢复一次，随后只执行从未尝试的确认／草稿／检查／启用；旧403及失败记录保留，没有整段重跑configure或改083。

该塘只有legacy点及有效绑定，没有INITIAL档案；[只读位置前置核验](../.local/rule-center-dev/smart-drill-unconfigured-position-readonly-check.json)确认归属RESOLVED、NOT_CONFIGURED且未移动，基线快照与采样投影使用相同稳定初始epoch，可判READY。未落库合成固定值与样本的偏离纯引擎结果为TRUE；metric_codes仍为空，没有借channel_source伪装采集配置完成，也没有追加测点权限或INITIAL记录。

### 当前原生阻塞与下一步

原生指定保存后窗口再次不可操作：最新System Events窗口数量为0，截图／AX可返回缓存内容，不能据此证明新页面可点击或已登录演练身份。官方自动化9420入口曾以通配地址监听，现已关闭；没有为恢复工具降低网络隔离或修改OS权限。此前未证明点击目标的本地AppleScript／Quartz后备助手已停用，只留审计文本，不继续用它扩大验收结论。[原工作区只读postflight](../.local/rule-center-dev/smart-drill-original-workspaces-postflight.json)确认四个原工作区HEAD／tracked clean及083原摘要保持；本轮只有新本地候选及专库演练，没有原系统或生产环境变更。

下一步在正式电脑工具可操作时核验小程序新演练、日期／时间、移层及显式两点配对等尚未覆盖的原生流程。真实腾讯24小时来源正向绑定／天气事实、现场探头采集与恢复／端到端时延、实体手机前后台／声音及微信送达分别安排；本轮TEST_ONLY无声演练不作为这些层的验收，也不构成上线、微信上传或发布。

## 10. 公开区域天气实测、原生演练状态与日期窄修

### 公开区域参考天气：两次真实请求

用户授权选择阳江平冈的公开坐标做本地天气测试；本次采用[高德公开地点B02960MYNW](https://ditu.amap.com/place/B02960MYNW)，纬度21.759493、经度111.903161，按[高德坐标系说明](https://lbs.amap.com/api/javascript-api-v2/guide/abc/basetype)标记GCJ02。该点只标为`REGIONAL_REFERENCE`，不是用户农场或某塘的真实位置证明，气温也不作为水温。

复用旧私有Key及现有腾讯适配器，独立脚本严格执行一次now、一次hours24；[请求日志](../.local/rule-center-dev/regional-weather-reference-20261024/journal.json)在每次transport前落盘，[真实回执](../.local/rule-center-dev/regional-weather-reference-20261024/receipt.json)记录共2请求，均收到响应，没有自动重试。原始响应经脱敏、规范化结果及收据只归档在0600本地材料中，未输出Key或带Key请求地址。

| 结果层 | 实际可用与限制 |
| --- | --- |
| 当前天气 | [规范化实况](../.local/rule-center-dev/regional-weather-reference-20261024/now-normalized.json)为AVAILABLE，返回空气温度、相对湿度、天气文字及更新时间；只证明此公开参考点的本次接口响应。 |
| 24小时逐小时请求 | [规范化预报](../.local/rule-center-dev/regional-weather-reference-20261024/hours-normalized.json)为PARTIAL，requested_hours=24、available_points=22、complete=false。原回包24个时点中09／10时已过去，规范化保留北京时间11时至次日08时的22个未来时点。返回时点之间has_gaps=false，不代表完整覆盖未来24小时；不补齐另外时点，不把PARTIAL写成完整预报。 |
| 预报字段 | 数值只有空气温度，另有天气文字、风向及风力文字；气压pressure_hpa、雨量rainfall_mm、数值风速wind_speed_ms、预报湿度humidity_pct明确缺失。实况湿度可用与预报湿度缺失分开，风力文字不换算成数值风速。实况原始回包另有air_pressure，但单位尚未核实且未规范化，不作为已接入气压或预警可用。规则仍按明确的来源／覆盖／字段要求判断，不以空缺填0。 |
| 业务接入 | 脚本不连接数据库、不修改五个合成基地的TEST_ONLY标记或坐标、不建来源／预报批次、不发送通知或设备指令。新8960尚未注入天气provider／坐标证明，后台与小程序尚未接到基地天气；既有智能worker只消费已保存批次，不自动拉腾讯。本次standalone结果不算基地绑定或预警全链通过。 |

[真实结果独立只读复核](../.local/rule-center-dev/regional-weather-real-result-independent-review.json)完成27类核对，确认2请求、6份私密归档、源hash、脱敏及原响应重解析与规范化一致；352个内部逐字符串断言归并到上述类别，不当作测试数量，也不与7项假transport测试相加。审查者未再次外呼、读取旧Key或操作数据库／GUI。

### 小程序原生演练红绿状态

主任务已在微信开发者工具实际进入本地只读演练，phase8的两条事件在同一可视区显示：已恢复为浅绿，活动紧急为浅红，见[新原生截图](../.local/rule-center-dev/native-continuation-20261024/drill-native-events-red-green.png)和[对应页面文本](../.local/rule-center-dev/native-continuation-20261024/drill-native-page-after-color.txt)。[截图／文本独立静读](../.local/rule-center-dev/native-continuation-20261024/drill-native-status-color-static-review.json)确认此指定外观；审查者没有独立操作编译器或实体手机。早先两卡同绿及functionalPages热更新错误截图保留为前阶段，不用于新颜色通过结论。

[状态色窄修作者32项](../.local/rule-center-dev/alert-drill-status-color-author/receipt.json)与[独审](../.local/rule-center-dev/alert-drill-status-color-independent-review.json)分别记录派生状态及已有样式复用。演练仍无声、无订阅／mute／控制动作，不改正式预警轮询、权限或事件事实；不扩大为真实手机提醒或全套小程序原生验收。

### 日期组件修复：源码与指定原生场景通过

原生基线日期曾复现“不滚动直接确认，22日变成其他日期”，原失败截图／输入草稿与未提交回读保留。现在三个页面的五处纯日期入口改用独立年月日multiSelector，日期按日历值处理；原时间控件、时区／瞬间、DATE_ONLY载荷、权限／CAS及业务JS保持。日期取消、无变化确认、月底／闰年、空日期定位、过期回调和禁用状态已做定向检查。

[日期修复作者回执](../.local/rule-center-dev/date-only-picker-author/receipt.json)实际完整结果是557项node:test通过，另17个自定义assert脚本完成；定向113项与新增9项是相关子集，不与557或前版547相加。静态check为102JS／67JSON／54路由／63WXML／68WXSS。[独审](../.local/rule-center-dev/date-only-picker-independent-review.json)确认原时间／业务合同保留并独立跑113项及原有时间断言；没有重跑557全套或代操作原生控件。

日期修复后已完成指定原生回归：[root验收回执](../.local/rule-center-dev/native-continuation-20261024/root-native-acceptance-20261024.json)记录完整编译后，22日不滚动直接确认仍22；滚到23后取消日期选择器，表单仍22／结束日24，未点击业务保存。其余4处纯日期调用者、选择器再次重开重置及整张表单离页因CUA连续两次30秒超时未观察，继续保留缺口。[最终独立只读核对](../.local/rule-center-dev/native-continuation-20261024/after-remaining-forms-independent-readonly-receipt.json)的同9次业务GET完整JSON与before完全一致，只证明既有版本／历史未变，不证明整张表单已取消或离页。小程序补色086bf5b、纯日期f296b65为本地提交，没有上传发布。下一步仍分别完成剩余日期／移层／显式两点配对原生流程，以及真实基地坐标证明与天气来源绑定、气象站／水质探头输入和时延、实体手机声音／送达；公开区域参考成功不替代这些验收，未上线或修改原系统。


## 11. 操作体验与重复标题收尾

规则范围搜索及完整选塘预览、基线候选保存后的独立确认、公司／塘内标准保留草稿切换、气象就地设置和重复面板标题清理已本地实现。保存中／结果未知向外层工作台报告，避免切页丢原请求；基线回执逐项核对对象／内容后才进入确认。小程序取消、步骤回顶部、日期与来源目录进度及本轮分层证据见[操作体验记录](OPERATION_UX_LOCAL_20261024.md)。本轮没有把公开区域天气查询升级为真实基地接入，也没有新增现场或手机通知验收。


## 2026-11-01 单探头日振幅追赶优化（本地）

稳定、有序、归属／质量／语义明确的单探头水质日振幅，在单次评价内准备门禁、日统计及精确原证据前缀SHA；每个真实采样／过期／覆盖边界仍推进原状态机。事件转换用原完整评价重核，不一致从初始状态整条回退，最终输出仍完整生成，未知时保留最后真实推进SHA。多探头、乱序、移动／不明质量等不支持分支沿原路径；没有全局或跨公司缓存，也未改SQL、规则业务条件、分页、锁或通知因果口径。

初始候选275纯通过，非作者236纯、104组旧HEAD完整引擎对照、13组额外质量／范围／新鲜度反例通过，原transition AST未变。独审发现畸形profile.state列表／对象的新快路防御Low，现仅补类型守卫及2反例；最终39定向与非作者修点复验通过，三源及测试摘要匹配。原大集合与点测保留为修前SHA的证据，不冒充新版本整跑；移除守卫/两测试与旧冻结字节一致。

同进程1000条合成数据点测完整求值2596→1，约13.59→0.12秒，完整状态／结果／事件对照一致；暖路径均一次完整求值且无额外准备。此为单机合成点测，非180塘或现场SLA。当前RPC的2000行上限、真实乱序与复杂分支回退成本、同公司长事务等待均未解决；2880条直接函数测试不等于SQL已完整读取。没有调用外部模型／微信／硬件或写原系统。
