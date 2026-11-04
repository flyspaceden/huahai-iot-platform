# 盒子换塘与探头换盒：整合设计建议

状态：**业务九条已确认，指定本地实现与验收已完成；未发布，真机及现场设备另验。** 最新安装、接口、指定界面与旧资料保护证据见§8.8。后文历史调查及候选描述保留各自时点；本地配置保存不等于设备已应用。

本稿基于本地 `ec25b48` 工作区只读源码调查。没有连接数据库、访问设备/生产服务、操作界面、写 SQL、迁移或回填。现有点位桥接不等于已经支持跨基地移动与探头换盒。本稿补充[农事整合记录](FARM_MINIAPP_LOCAL_20261015.md)和既有传感器配置设计，不改变它们已经成立的版本/验收证据。

## 1. 已确认的九条业务规则

| 编号 | 用户已确认的规则 |
|---|---|
| B01 | 整套盒子移动、单支传感器移动都需要支持。 |
| B02 | 操作人员填写实际换塘时间，允许事后补登记；迟到数据按采样时所在位置归属，不按到达服务器的时间归属。 |
| B03 | 小程序和物联网后台均提供操作入口。 |
| B04 | 同一公司内允许跨基地移动，不允许跨公司。 |
| B05 | 单支传感器换塘会更换所连接的盒子，需要支持换盒。 |
| B06 | 一个盒子的全部传感器始终属于同一口塘，不支持一盒多塘。 |
| B07 | 移动时断电；没有电就没有采集数据。不要另造“搬运中数据”流程，也不生成零值补空档。 |
| B08 | 换塘登记提交立即生效，公司指定负责人事后复核；负责人本人提交免复核，沿用已确认的统一规则。 |
| B09 | 随盒子移动的控制设备暂停原控制关系，重新确认新塘及设备后才能再启用。 |

原先询问的搬运空档、复核和随迁控制三项均已回答，不再列为待定。下面的分层方案已完成主任务业务一致性审查与独立技术审查，可作为本地实现依据；不能把设计审查通过当成代码或设备验收完成。

## 2. 现有实现与实际缺口

| 层次 | 当前源码事实 | 对移动设计的影响 |
|---|---|---|
| 盒子 | `iot.gateways` 保存当前 `station_id/node_id`；站点属于公司。 | 当前站点是目录指针，不能覆盖它就认为历史数据已正确迁移。 |
| 实物探头/测点/通道 | [sensor_configuration.py](../src/huahai_iot/sensor_configuration.py) 的 `PhysicalSensor` 含 `asset_id/point_id/bus_id/modbus_address`；各测量输出有独立 `channel_id/binding_revision`。 | 实物、安装位置、传输通道是不同对象。一支多参数探头的全部通道随探头一起移动。 |
| 配置版本 | 同文件 `_bindings/plan_configuration` 把点位、地址、解码和模板视为语义绑定；变更需递增 binding revision。 | 改采集位置若涉及协议配置，必须形成新版本，不能改历史快照。 |
| 全局通道身份 | [001_configuration_journal.sql](../sql/postgresql/sensor_config/001_configuration_journal.sql) 的 `sensor_configuration_save` 禁止同一 channel ID 换 gateway/asset/metric。 | 探头换盒不能复制旧 channel ID 到新盒；需新的采集通道实例并保留前驱关系。 |
| 跨基地配置 | [sensor_config_repository.py](../src/huahai_iot_admin/sensor_config_repository.py) `_previous` 检测 `binding_current=false` 后报 `GATEWAY_MOVE_REQUIRES_MIGRATION`；SQL 保存也校验旧配置站点。 | 普通配置编辑不构成跨基地迁移流程。 |
| DEVICE 来源准入 | [mqtt_v2_storage.py](../src/huahai_iot/mqtt_v2_storage.py) `_source` 在读取采样配置之前，要求 admission.station 等于当前 gateway.station，组织、凭据版本、审批请求及到期时间也一致；缺失时先报 `DEVICE_APPROVAL_REQUIRED`。 | 跨基地改变当前投影会先碰到准入保护，不能只修改后面的配置站点比较，更不能把地点登记当作新基地 DEVICE 准入已经完成。 |
| 原始入库 | 同文件 `accept_raw` 在前置来源准入通过后，再要求历史配置的 station/node 与当前相同；[mqtt_v2.py](../src/huahai_iot/mqtt_v2.py) `resolve_sample` 使用归档配置解释通道、点位、原始帧和采样时间。 | 即使前置准入已通过，直接改盒子当前基地仍会令旧配置的迟到包被拒为 `V2_CONFIGURATION_UNKNOWN`。两层保护都需受控兼容，不能以小程序改塘名解决。 |
| 农事点位桥 | [001_farm.sql](../sql/postgresql/farm/001_farm.sql) 的 `farm.unit_point_bindings` 有有效起止时间；[api.py](../src/huahai_iot_farm/api.py) 当前只有查询和新增，开放旧绑定会使再绑定返回冲突。 | 缺少完整移动交接、探头换盒、控制暂停及跨基地历史解析。 |
| 微信遥测 | [003_iot_read.sql](../sql/postgresql/farm/003_iot_read.sql) 按采样时间匹配点→塘；最新值还校验当前关系及 reported 配置/hash。[024](../sql/postgresql/farm/024_overview_observation_ownership.sql) 要求最新指针与保存事件的基地/网关一致。 | 这些防错归属约束需保留意图，不能移除它们来使移动后的数据“看得见”；应接入新的可信历史解析。 |
| 预警 | [018_iot_history_pagination.sql](../sql/postgresql/farm/018_iot_history_pagination.sql) 按触发时点位绑定解释单塘预警；[water_monitor.py](../src/huahai_iot_admin/water_monitor.py) 状态按 gateway/channel 延续，[020](../sql/postgresql/farm/020_water_monitor_read.sql) 通过历史点位证明事件归属。 | 更换塘后不能让上一塘的连续窗口冒充新塘状态；旧事件保留原证据，设备移出不等于水质恢复。 |
| 资格与权限 | V2 `resolve_sample` 当前保留 `SUSPECT/UNVERIFIED/control_eligible=false`。配置写入走 gateway 范围、发布模板校验和 CSRF；[api.py](../src/huahai_iot_admin/api.py) 按 `sensor_config_enabled` 条件装载配置路由。 | 登记塘或数据可读不能自动提升标定、控制资格或设备管理权限；本稿不声称现场已具备控制能力。 |

另外，当前网关绑定变更受[MQTT 请求冻结保护](../sql/postgresql/mqtt/006_request_approval.sql)约束，存在 APPROVED/APPLYING 请求时会拒绝 station/node 变更。投喂控制在 [phase4_repository.py](../src/huahai_iot_admin/phase4_repository.py) 校验真实来源、GOOD、有效标定、基地/批次、活动网关/node 与安全锁。新移动模块必须并入这些已有约束，不能越过它们直接更新目录。

### 2.1 既有塘档案与分布图

用户已补充确认：**塘编号在基地内唯一，不同基地可以重复**，与现有 `UNIQUE(station_id,code)` 一致，不需为此修改唯一约束。本次分布图按一个公司、一个基地理解，图本身已有塘编号和面积；没有确认另有表格，后续整理不能以提供 Excel 为前提。图上的色块或“农场队”等文字不直接认定为管理组或新增组织层级。

用户进一步明确，要由**系统原生读取各公司/基地上传的分布图**，不依赖本次助手代处理。10月19日最新规则为“选择公司/基地→上传原图→现有阿里云模型识别→有权限的人逐塘确认编号及面积→匹配或新建正式塘档案”，替代此前清晰无冲突自动建档的要求。同编号面积不同仍保留原档案，待明确确认；两端也可手动维护塘档案，删除采用可恢复的停用。下表仅保留当时尚未实现的基线调查；当前实现与分层验证见[基地分布图专项](FARM_POND_MAP_RECOGNITION_20261018.md)。

识别结果须保留原图证据和待核问题，模糊编号、面积及未知管理组不猜值。主任务记录的可辨示例为34号24亩、35号28亩、基地总3768亩；这里只说明资料口径，不代表已导入或逐塘合计已校验。基地总面积不拆摊到塘，也不当作某一塘面积；自动识别的图上位置只用于图内证据定位，不是经纬度。编号保留字符串含义，实际关联始终使用稳定 `unit_id`，不以名称、图上位置或编号单独替代身份。

本节差异检查基于后端 `cde040d`、小程序 `606c069` 的只读源码，不是新增功能验收：

| 项目 | 现状及需补齐的范围 |
|---|---|
| 正式塘档案 | [001_farm.sql](../sql/postgresql/farm/001_farm.sql) 的 `farm.production_units` 已有公司/基地/管理组、`name/code/area_value/area_unit`；面积为三位小数，没有专用 `area_mu` 字段，现单位为自由文本。`iot.aquaculture_units` 是 `TEST_GENERATOR/TEST_ONLY` 展演域，不能拿来承载本次正式塘册。 |
| 字段维护 | [UnitCreate/MetadataPatch](../src/huahai_iot_farm/models.py)、[create_catalog](../src/huahai_iot_farm/service.py) 支持创建时传编号/面积，但 [metadata_patch](../src/huahai_iot_farm/api.py) 现只改名称/状态。[后台结构页](../admin-web/src/FarmWorkspace.tsx) 新建表单无 `code`，编辑表单无编号/面积，需要补齐；本稿未修改接口或表单。 |
| 按基地塘号选择 | [小程序单元目录](../../huahai-iot-miniapp/miniprogram/pages/daily/context/index.js) 已按授权目录分页读取、按基地/管理组筛选及名称/编号搜索，[目录行](../../huahai-iot-miniapp/miniprogram/pages/daily/context/index.wxml) 已显示编号；主要塘卡/单塘标题及后台选择器仍主要显示名称，缺编号/面积。移动目标应先明确基地，再以“塘号、名称、面积”辨认并提交 `target_unit_id`，服务端派生公司/基地并继续验证目标权限；不能因跨基地同号选错塘。 |
| 现有批量能力 | [StructurePreview](../src/huahai_iot_farm/models.py) 与 [structure.py](../src/huahai_iot_farm/structure.py) 已有最多100组/500单元的 JSON 新增预览/应用，可接编号及面积，只新增不覆盖/删除；后台仅逐行名称批增。它不是已实现的 Excel、CSV、OCR 或分布图导入，逐行编号/面积核对及冲突提示仍需补齐。 |
| 分布图资料与识别 | [FarmFiles](../admin-web/src/FarmFiles.tsx) 和现有私有 media 可上传/校验 JPEG、PNG、PDF，但尚无公司/基地分布图资料关系、图上区域到 `unit_id` 的映射，或塘号/面积自动识别及建档任务。候选方向是复用私有文件存储，新增塘图识别结果契约/任务与后台入口，并按待确认入库规则接正式档案；不能把普通农事照片、已有说明书视觉识别或 JSON 批增当作这项能力已实现。 |
| 地理边界 | [GeometryCreate](../src/huahai_iot_farm/models.py) 及 `unit_geometry_versions` 保存带坐标系/来源/精度/有效时间的真实闭合边界；普通分布图片不是 GPS 围栏，不能自动写入 geometry，也不能据此开启照片地理归档、天气位置证明或控制资格。 |

用户已确认：本公司所有有效成员均可查看分布图、塘号和面积；上传、识别及更正按独立功能权限控制。点选塘后的生产/遥测仍逐塘执行现有权限，不因图上可见而授权。本节保存原只读差异调查，新地图模块的实现和验收以分布图专项为准；本轮未导入用户真实图片或回填既有塘档案。

## 3. 候选模型：盒子部署决定塘，探头接入决定继承哪个盒子

最小整合方向是保留现有采集、配置版本和农事主体，新增移动关系及审计；统一解析归属后让小程序、后台、大屏和预警使用同一依据。

```text
公司
 ├─ 盒子部署历史：盒子 → 基地 → 塘（实际生效区间）
 └─ 实物探头接入历史：实物探头 → 盒子（实际生效区间）
      └─ 配置/传输通道实例：gateway + channel + config/binding revision

一条采样：可信技术身份 + observed_at → 当时实物/盒子接入 → 当时盒子所在塘
```

| 对象 | 身份与职责 |
|---|---|
| 实物 asset | 跟随同一支真实探头，换盒不变。现配置的 `asset_id` 是标识字符串，不能仅凭相同名称/地址自动认作同一实物；参与移动的对象需受控确认对应关系。 |
| transport channel | 某盒子上某测量输出的采集身份。换盒产生目标盒的新实例，并关联旧实例；不能篡改既有全局 channel 身份。 |
| point | 协议配置里的安装/测点标识，保留其原版本含义。不能把它直接当作实物身份或把全部历史点位重贴为新塘。 |
| 盒子部署 | 同一公司内该盒子当时所属基地/塘，是整盒所有传感器共同的业务采集归属。 |
| 当前作业塘 | 小程序 `f.setUnit` 的本机生产表单上下文；查看/填写生产记录使用。它不是设备的服务器采集归属，不因浏览或选作业塘而自动改变设备。 |

单探头转接目标盒后，其塘只能从目标盒部署推导，前端不提交一个互相矛盾的“探头独立塘”。原盒其余探头保持原部署；整盒移动只建立一次盒子部署交接，不给各探头分别选塘。

### 3.1 候选数据表

表名/字段为评审草案，不是迁移清单；此处不生成 SQL。

| 候选对象 | 最少需表达的信息 |
|---|---|
| `iot.physical_sensor_assets` | 稳定实物 ID、公司、显示名、已确认的型号/实物凭据、当前版本；与现有配置 asset 引用的明确对应。标定证据仍引用原体系，不复制成“已验证”。 |
| `farm.gateway_deployments` | 公司、gateway、station、unit、实际有效区间、部署版本、依据修订；同一盒子同一时刻最多一个塘，跨公司拒绝。 |
| `farm.sensor_installations` | 实物 asset、gateway、总线/地址、有效区间、接入版本、源/目标配置版本及通道实例对应；同一实物同一时刻最多接一个盒子。塘由盒子部署继承。 |
| `farm.collection_change_records` | 命令 UUID、操作种类、前后关系/版本、实际时间、登记时间、提交人、原因及更正链；立即生效/指定负责人事后复核/本人免复核。可复用已有幂等、复核与不可变修订机制，不能永久删除历史。 |

当前关系可作为可重建投影，历史变更保留不可变依据。已有 `unit_point_bindings` 可保留作兼容桥，但需有明确来源版本，不应与新部署关系成为两个可独立随意修改的权威。

部署和接入有效区间统一采用 **[开始, 结束)**：包含开始、不包含结束；采样时刻恰等于换塘/换盒边界时只命中新段，避免双重归属。结束为空表示尚无下一次交接，不代替采样时间判断。

事后补登记/更正只追加业务归属依据及版本，不更新原始采样的 frozen、原始帧、观测时刻、既有配置或 TDengine 原始标签。历史查询按有效依据重新解析，并返回采用的部署/接入/归属版本；发生重新归属时保留旧解释的审计依据，不无痕覆盖。

补登或修正历史部署后，盒子当前基地/塘及 `gateway.station_id` 等当前投影，按**当前时刻仍有效的部署段**重新计算，不能按本次修改的旧段或最新登记时间直接覆盖。更正过去某段不能把盒子从当前部署回退到旧基地/塘；历史解析和当前投影在同一变更中分别核对。

### 3.2 两条状态分开

- **业务登记**：用户填实际时间，提交立即生效，事后复核；不是等设备 ACK 才承认实际移动发生。
- **设备配置/控制**：目标配置保存、设备收到、APPLIED、收到新配置的新读数分别显示。登记成功不能伪称设备已应用，也不能把上一塘旧读数当新塘实时值。

实际移动时断电，空档没有读数，不填零、不插模拟采样、不新增搬运中采集流程。旧缓存补传仍按原采样时刻解析；不是按登记日、上传日或当前盒子目录猜归属。

## 4. 候选接口

公司接口沿现农事服务的认证/公司隔离。下列路由仅为建议命名；实现前需审查与原 IAM/设备权限的交集。

| 候选接口 | 输入/返回重点 |
|---|---|
| `GET /collection/equipment` | 当前公司获授权的盒子/实物探头、当前部署/接入版本、可选目标范围；未绑定设备也有受控目录入口，不能靠先有塘数据才能找到盒子。不能返回无权塘的生产事实或任何设备凭据。 |
| `GET /gateways/{id}/deployments` | 当前及历史基地/塘、生效时间、登记/复核状态、配置同步和控制暂停状态。 |
| `POST /gateways/{id}/deployment-moves` | `client_command_id / expected_deployment_version / target_unit_id / occurred_at / reason`；服务端从塘派生基地/公司，验证原设备与目标范围、同公司、有效区间、冲突及受控跨基地迁移。 |
| `POST /sensor-assets/{id}/transfers` | 实物版本、目标盒子、源/目标接入与配置预期版本、实际时间；目标塘只读推导。检查发布型号、总线/地址冲突和设备能力，保存新通道对应；不能顺便自动改硬件地址。 |
| `GET /collection-changes/{id}` 与更正/复核入口 | 原命令回执、实际/登记时间、前后关系、审计/更正、复核及配置状态；不以重试重建一次移动。 |
| `POST /gateways/{id}/control-reconfirmations` | 明确新部署版本、新塘和随迁设备，按原控制资格与动作权限重新确认。它独立于换塘登记和事后复核，不自动重定向/重放旧命令。 |

移动/换盒使用现有 Serializable、命令幂等及版本 CAS，按设备 ID 稳定顺序锁定受影响盒子/探头，防止并发双归属；整盒移动和同时探头转接需冲突检查。接口不能通过提交 `organization_id` 或前端授权结论扩大范围。

权限建议独立区分“看采集归属、登记换塘/换盒、更正、事后复核、重新启用控制”；目录配置和任意设备配置权限不因登记动作一并授予。角色、设备和目标基地/塘范围仍由公司最高负责人/平台 admin 在既有权限模块中分别管理，服务端执行交集校验。

## 5. 原采集协议的兼容处理

1. **优先保留现有 V2 报文/配置结构。** 现报文已有 node、config epoch/revision、channel/binding revision、observed_at；通过可信历史配置、探头接入和部署记录解析地点。是否确需增加线上字段，需协议兼容评审后决定，不能先假定旧固件会发送新字段。
2. **跨基地不能直接改 `gateway.station_id`。** 当前目录可作为“现在在哪”的投影，但须配专门迁移事务和历史入口。`_source` 的 DEVICE admission 校验先于配置解析，绑定当前站点/组织/凭据版本/审批请求/到期时间；跨基地会先触发 `DEVICE_APPROVAL_REQUIRED`。现有准入与历史身份、offer 证明须受控衔接，再处理历史 config.station 不等于当前目录的迟到包；不能只修后一个比较，也不能地点登记自动取得新基地准入。业务登记仍立即生效，采集接入资格和配置状态独立；认证、已撤销凭据和历史配置/offer/原基地证据均保留，不能以历史支持为由接纳任意旧身份。
3. **技术来源与业务地点分列。** 旧包技术 point/station/config 不改写；补登记后的实际归属由有审计依据的时间区间解析。两者不一致时显式保留依据和差异，不能把未经证明的映射当作现场核验或控制资格。历史 ACL/查询必须按解析后的公司/基地/塘执行，不能借旧 station 标签越权或漏读。
4. **换盒要保实物、换通道实例。** 目标盒使用新的 channel ID，维护与原输出的前驱关系；原通道历史继续保留。源、目标两盒各有配置版本及同步状态，数据库事务不等于两台设备已经同时 APPLIED。
5. **保持历史窗口边界。** `resolve_sample` 当前默认仅允许七天离线回放；允许事后登记不会自动放宽该技术窗口。实施时需单独核验现场断电缓存/补传时长，不能悄悄放宽时间、原始帧或版本验证，也不能宣称本稿已补齐超窗数据恢复。
6. **预警与趋势接同一归属解析。** 单塘历史按采样/触发时归属；最新值要求新部署与可信当前采集相容，不能拿旧塘最新指针填新塘。切换塘后隔开各塘评估窗口，旧预警留原证据，不因设备离开而报“水质已恢复”；不能把原塘告警状态延续成新塘已观测事实。
7. **控制暂停与重确认。** 移动登记使原控制关系失效/暂停，旧队列不得随盒子对新塘执行；新控制申请/派发必须校验当前部署版本及新塘/设备重确认。既有来源、质量、标定、角色、范围、安全锁、签名/设备回执保护保留，位置登记不提升 `control_eligible`。

需在实施评审明确安全落实点：系统无法在尚未收到补登记时自动知道设备已实际移位。现场“暂停原控制→断电移动→新塘/设备确认后启用”的安全顺序须得到真实执行路径保证；事后补登记可以补历史归属，不能倒转已发生的设备动作或补发暂停期命令。此处是 B08/B09 的实现约束，不另增“搬运中采样”业务，也不声称已有固件已保证该行为。

## 6. 双端页面建议

| 页面 | 候选改造 |
|---|---|
| 小程序设备/采集入口 | 明确显示“盒子名称、当前基地/塘、最近采样、配置/控制状态”。“换塘”选目标塘和实际时间；新塘待新读数时如实显示，不展示伪实时值。它不改 `f.setUnit` 当前作业塘。 |
| 小程序探头详情 | 显示所属盒子和由盒子继承的塘；“更换盒子”选择目标盒，目标塘只读。多参数输出作为同一实物一起显示/迁移，保留历史入口。 |
| 小程序既有首页/单塘/AI检测与预警 | 继续按当前权限展示所属塘数据，保多探头、来源/标定和采样时间；接入新的历史归属解析，原 IoT 数据仍只读，登记另走独立动作。 |
| 后台物联网设备/传感器与生产管理 | 共用上述登记流程、当前关系和历史；平台/公司最高负责人配置动作及资源权限。普通员工不因可登记换塘就能任意编辑模板、地址或凭据。 |
| 后台复核与差异 | 沿现事后复核办理登记/更正，展示实际与登记时间、源/目标、关联版本及差异；与设备配置同步、控制重新启用分别呈现。 |

具体页面路由/布局需在候选模型审查后定稿；本稿未新增页面或注册路由，不覆盖当前35页的既有验收范围。

## 7. 后续本地实现与验收门槛（尚未执行）

- 先做来源/目标与时间区间的模型/API审查，再形成新增迁移候选；不得编辑已应用旧 SQL 或自动回填旧 IoT 记录。
- 隔离新库证明：同塘整盒、同公司跨基地、一支探头换盒、全盒同塘约束、跨公司拒绝、同命令重试、双端并发、更正/事后补登和负责人复核。
- 固定数据证明：断电前A采样迟到仍归A；新塘/新盒样本归新部署；补登记不改原始包；无电空档不补0；同一物理探头旧/新通道可追溯。
- 原生/后台分别证明：选择当前作业塘不改采集归属，旧身份/公司晚回包不盖新状态，隐藏按钮与后端拒绝分别成立；被移出塘的用户不因此取得新塘数据。
- 控制专项证明：旧部署命令无法在新塘执行，新关系未确认前保持暂停，重新确认后仍执行原资格/范围校验；数据库/单元测试不替代设备断电重启及实际执行验证。
- 业务及技术设计审查已完成，本轮进入隔离本地实现；本稿不代表数据库变更、现场操作、配置下发、设备迁移、旧数据回填或上线已经完成。

## 8. 本轮本地实现合同（2026-10-19）

本节细化已批准规则，供数据库、采集接入和双端并行实现；当前是本地候选，不连接现用库，不发设备命令。后端新增 `065_collection_relocation.sql` 及 `collection_models.py`、`collection_repository.py`、`collection_service.py`、`collection_timeline.py`；采集／控制集成独立使用后续迁移。现有原始采样、配置、资格及旧审批不回填或覆盖。

### 8.1 身份、时段和版本

- `physical_sensor_assets` 保存明确确认的稳定实物 UUID；初次注册引用服务器已保存的 `gateway_id + config_revision + technical_asset_id`，不凭字符串同名跨盒合并实物。
- `collection_resources` 保存每个 `GATEWAY/SENSOR` 的当前版本、显式timeline_version及网关控制 generation。空时间线也发布新head，撤销唯一登记不得回退取period表旧max；纯控制/技术CI版本变化不移动timeline head。部署／安装表保存每一资源版本的完整、不可变时段快照；旧快照不删除。`collection_changes` 追加原操作、更正、撤销及前后依据，`collection_reviews` 按准确变更版本事后复核；`sensor_channel_instances` 记录换盒后的新通道与前驱；`collection_control_confirmations` 只记录当前关系重新确认，不代表现场执行。
- 区间统一 `[valid_from, valid_until)`。版本0表示从未显式纳管；首次登记前不推断历史位置。每次更正／撤销重新构造受影响资源的有效时间线，当前关系按服务器当前时间取段，不按提交顺序取旧目标。业务归属立即生效；技术目录同步、DEVICE准入、配置APPLIED和控制资格分别处理。
- 所有写请求有 `client_command_id`、`reason`。CAS统一为 `expected:[{kind:"GATEWAY"|"SENSOR",id:UUID,version:integer>=0}]`；options给出实际必需的资源集合，转接须包含实物及两盒，不能漏项。重放仍先核当前动作、原源／目标范围；更正／撤销还需原提交人或公司指定复核负责人。
- 权限为独立9项：`collection.read/register/deploy/transfer/correct/void/review/control_pause/control_reconfirm`。后台沿当前IAM公司、基地、功能、使用面与农事资源交集；普通塘读范围不向上推成基地管理。只有动作而无read的人员可取该动作最小options，不返回历史或其他生产事实。

### 8.2 HTTP和模块函数

公司前缀下统一 `/collection`；响应继续使用 `data/trace_id` 包装，分页继续 `items/has_more/next_cursor`。`collection_service` 暴露下表同名函数，均接收当次 `tx`，不保存token或后台授权快照。

| HTTP | 函数 / data形状 |
|---|---|
| GET `/equipment?kind=GATEWAY\|SENSOR` | `equipment(tx,kind)`；有界分页。行 `{kind,equipment_id,name,version,managed,gateway_id,physical_asset_id,current_deployment,current_installation,technical_sync,control,allowed_actions}`，不适用字段为null。 |
| GET `/equipment/gateways/{id}`、`/equipment/sensors/{id}` | `gateway_detail(tx,id)` / `sensor_detail(tx,id)`；上述当前字段，加 `deployments/installations/channels/expected`；read才可取历史。 |
| GET `/options?kind=REGISTER\|DEPLOY\|TRANSFER\|CORRECT\|VOID\|REVIEW\|CONTROL_PAUSE\|CONTROL_RECONFIRM&source_id?&change_id?&occurred_at?` | `options(tx,kind,source_id=None,occurred_at=None,change_id=None)`；`{kind,source_id,occurred_at,sources,expected,gateways,units,sensors,source,change}`，候选数组有界，超过1000明确返回COLLECTION_OPTIONS_LIMIT而不静默截断；每项以稳定ID提交。未选source时仅返回该动作可用sources；选source后提供最小当前依据和control.confirmation_snapshot，不能借此读历史。equipment/detail/changes均需collection.read。REGISTER的source是gateway；DEPLOY是gateway；TRANSFER是实物UUID；CORRECT/VOID/REVIEW以change_id确定原操作；选中后source_id须与该操作一致。sources行包含source_id/name/expected，变更来源另含change_id/change_kind/revision。gateways和source的registration_candidates包含technical_asset_id/name/bus_id/modbus_address/point_id/channel_count/physical_asset_id/registration_state/expected，其中registration_state为NEW/ASSIGNED/RESTORABLE；候选不授予资源权限。change的target_gateway_id/target_bus_id/target_modbus_address/target_technical_asset_id为flat字段，纯时间更正保原目标与通道。 |
| GET `/changes`、`/changes/{id}` | `changes(tx)` / `change_detail(tx,id)`；详情 `{change_id,record_id,revision,operation,change_kind,occurred_at,received_at,submitted_by,reason,payload,before,after,review_requirement,review_status,reviews,allowed_actions}`，列表不暴露全payload。 |
| POST `/gateways/{id}/deployment-moves` | `deploy(tx,id,DeploymentMove)`；基础命令加 `target_unit_id,occurred_at`。初次登记expected网关0。目标基地／公司由塘派生。 |
| POST `/sensor-assets/registrations` | `register(tx,SensorRegistration)`；基础命令加 `gateway_id,config_revision,technical_asset_id,occurred_at,name?,physical_asset_id?`。配置hash、点位、总线、输出由服务器归档取证。原登记撤销后，仅明确选择RESTORABLE候选的同一physical_asset_id才可恢复；不得把仍安装在其它盒子的实物从原盒接管。 |
| POST `/sensor-assets/{id}/transfers` | `transfer(tx,id,SensorTransfer)`；基础命令加 `target_gateway_id,target_bus_id,target_modbus_address,source_config_revision,target_config_revision,occurred_at,target_technical_asset_id?`。目标塘只由目标盒部署推导；未配置目标由服务端生成新channel；已配置目标须操作者明确选择target_technical_asset_id，验证真实归档、已发布模板和全部选中输出，且未绑定其它实物。不得按同名或地址自动合并。一支探头所有输出共同转接，不自动修改硬件地址。 |
| POST `/changes/{id}/corrections` | `correct(tx,id,ChangeCorrection)`；基础命令加 `occurred_at,target_unit_id? / target_gateway_id?,target_bus_id?,target_modbus_address?,source_config_revision?,target_config_revision?,target_technical_asset_id?`，只允许原操作所需字段，不变更稳定实物身份或原注册技术证据。 |
| POST `/changes/{id}/voids` | `void(tx,id,ChangeVoid)`；基础命令，追加撤销依据，不删原记录或后续事实。 |
| POST `/changes/{id}/reviews` | `review(tx,id,ChangeReview)`；基础命令加 `decision:VERIFIED\|NEEDS_CORRECTION`。复核当前准确变更版本；公司指定负责人本人提交EXEMPT，其余REQUIRED/PENDING。 |
| POST `/gateways/{id}/control-pauses`、`/control-reconfirmations` | `pause(tx,id,ControlPause)` / `reconfirm(tx,id,ControlReconfirmation)`；基础命令。确认另加 `generation,deployment_version,unit_id,equipment_set_hash`，由detail的control.confirmation_snapshot取得。原设备资格和执行入口仍检查，不发MQTT或声称停机。 |

写响应统一 `{change_id,record_id,revision,business_effect:POSTED|VOIDED,review_status,attribution_revision,resources:[{kind,id,version}],technical_sync,control,configuration_plan,receipt_id,replayed}`。technical_sync/control按gateway_id为键分别给出每盒状态；TRANSFER的configuration_plan只含already_configured/target_gateway_id/target_technical_asset_id，其它动作null。technical_sync只陈述可证明状态（`PENDING_CONFIGURATION/REQUIRES_ADMISSION/WAITING_DEVICE/APPLIED/NOT_CONFIGURED`），不能由业务登记伪造APPLIED。控制是 `PAUSED/RECONFIRMED`，confirmation_snapshot与所有相关版本绑定；更改后旧generation不可继续授权旧命令。

### 8.3 采集／查询集成边界

`collection_repository.resolve_collection(tx, gateway_id, config_revision, config_hash, technical_asset_id, channel_id, binding_revision, observed_at, *, config_epoch=None, technical_station_id=None, node_id=None, metric_code=None, point_id=None, at_change_id=None)` 返回：

```json
{"managed":true,"resolution_state":"RESOLVED|UNPROVEN|CONFLICT","reason_code":"受控原因码",
 "organization_id":"UUID","technical_station_id":"UUID","business_station_id":"UUID或null","unit_id":"UUID或null",
 "physical_asset_id":"UUID或null","deployment_period_id":"UUID或null","deployment_version":1,
 "installation_period_id":"UUID或null","installation_version":1,"channel_instance_id":"UUID或null",
 "effective_from":"ISO或null","effective_until":"ISO或null","is_current":false,
 "control_generation":1,"attribution_revision":1}
```

归档配置、offer、认证／撤销等技术证据先由原采集链验证；resolver再次交叉核对归档channel、asset、metric、point及binding。技术station保原值，不覆盖frozen。未纳管才允许旧查询路径；有真实部署/已登记实物/通道证据即managed，单独暂停控制的资源头不把采集变为纳管。网关或实物任一已纳管即managed，缺依据不得退回point映射。latest必须同当前时段／generation，不能因A→B→A又是同塘就把旧A读数当实时。公司attribution_revision由不可变业务变更与CI新增共同单调推进，使用collection_revision_for(company)；正常配置新增可信CI同样使历史查询游标／缓存失效，无关配置不虚增。CONFIG同步与执行控制分线：prepare与dispatch的真实SQL都要检查暂停及generation；旧发布命令不能靠DB声称已撤回，原nonce/epoch/TTL/ACK仍保留。

### 8.4 换盒计划的受控配置导入

换盒登记不等于已经改好两盒配置。新增 `collection_configuration.py` 只从仍有效的服务器移接记录构造“源盒移除此实物全部输出／目标盒加入新channel”两个草稿；其余设备与总线保留。旧配置仍为不可变归档。`sensor_channel_instances.config_revision` 是证据锚点下限，不把下一号配置猜成该计划；resolver以真实归档的asset、point、bus/address、模板版本、输出解码、channel/binding语义核对。无关配置升级保持同语义时仍可追溯；计划预期版本被其它保存占用时，后续实际归档也须按同一语义证明，缺证据保持UNPROVEN。

- GET `/collection/changes/{id}/configuration-plan`：`plan(tx,id,adapter)`；返回 `{change_id,physical_asset_id,source,target,device_applied:false}`。每侧为 `{gateway_id,expected_config_revision,desired,plan_hash,sync_status,requires_point_creation,requires_target_authorization,already_configured}`。already_configured表示该侧草稿与当前归档相同，不需重复保存；源侧仍可能需要卸载配置。GET不创建点位、不保存配置。
- POST `/collection/changes/{id}/configuration-plan/imports`：`import_plan(tx,id,ConfigurationImport,adapter,trace_id=None)`。输入仅 `{client_command_id,reason,side:SOURCE|TARGET,expected_change_id,expected_config_revision,plan_hash}`，不接受任意desired或凭据。每次只保存一侧，分别幂等/CAS；返回原配置保存结果及side/gateway_id/change_id、farm receipt_id/replayed、`device_applied:false/application_status:PENDING_NOT_APPLIED`，不能把保存成功说成设备APPLIED。
- 授权为 `collection.read` 与当次后台IAM `gateway:update`、源／目标设备及基地范围的交集；TARGET另检查原测点创建动作，其事务权限沿现有 `sensor.create→sensor:update` 映射，不新增角色或隐式授权。小程序登记权限不能代替后台配置权限。
- 使用原 `SensorConfigurationRepository` 的preview/save、已发布模板、点位、设备profile、metric admission校验。新适配器仅在原回执／保存SQL外加计划仍当前及相关资源共享锁；原配置历史、校验与请求缓存仍保留。预留目标点仅能通过绑定当前计划、固定UUID、真实目标技术基地的受控RPC创建，不产生GPS。
- farm事务不先占collection资源写锁跨连接调用配置适配器，避免自锁；真正保存和normal cache重放在同一SQL事务复核最新移接／安装依据。旧farm回执读取也调用 `authorize_import_receipt(tx,response,route_key,adapter)`，当前权限已失效则拒绝；已持久成功回执读取按原源/目标当前范围及原IAM功能核验，不要求原计划仍可执行，读副本附historical/current_plan_active。实际POST及无farm回执的normal缓存恢复仍要求当前计划有效，旧计划不得再次保存。保存后响应丢失保留原命令和旧归档输入重试，不以新配置快照重新拼成另一次操作。

本节是本地候选合同；真实配置集成、隔离迁移与双端验收分别记录，不能由纯构造测试推定已连接设备或已执行现场移动。

#### 8.5 正常配置更正和历史边界

- 原受控normal-save的可信归档可为已确认实物追加CONFIG_SAVE通道实例：保同gateway/technical_asset、全局不可跨盒channel身份及真实binding语义，记录technical_created_by，不伪造业务提交人、不造会员。新CI以predecessor及同逻辑record的安装依据相连，登记日期合法更正不切断该链；旧CI/raw/原配置不改。新增输出也须原发布模板/设备能力与原save校验。
- 新技术CI使相关资源版本和控制generation增加并暂停，要求重新确认；无关配置保存而binding语义不变不重复追加CI或重开控制。实际reported/原采集证明仍独立，不能由保存新配置提升质量、标定或控制资格。
- 业务时间线只解析受影响资源及其依赖的逻辑记录当前版本，完整审计历史保留；不以全公司累计1000次变更作为永久写入上限。equipment有界原始页过滤授权后仍保留next_cursor/has_more，空授权页也须沿游标继续。
- 已确认历史来源矛盾口径：先登记4日A→B、后补2日A→C却无C→A依据，保留两项事实，4日起无法证明的读数列待核对；不强归B、不退回旧point。安装期resolution_state=UNPROVEN和COLLECTION_SOURCE_TIMELINE_CONFLICT，设备/变更/options给discrepancy(state/reason_codes/change_ids)，不显示猜测塘为当前已证实地点。相关自动控制保持暂停且不能重确认；原提交人/指定负责人沿既有更正权限修正后重新解析归属。
- 待核对数值读取仍需collection.read与iot.telemetry.read及相关原记录全部源/目标当前和历史范围；只collection.read仅见冲突状态。独立pending-readings入口不把值塞任一塘生产/历史，仅给安全数值、采样时间、metric/quality和关联原因；不返回wire/private帧。负责人更正后待核对归空、正常历史恢复，原样本与旧记录不改。

### 8.6 待核对读数与统一读取版本（最终候选合同）

公司前缀下第17个设备接口为 GET `/collection/equipment/sensors/{asset_id}/pending-readings?time_from&time_to&cursor&limit`，调用 `collection_pending.read(tx,sensor_id,time_from=None,time_to=None)`。它要求 `collection.read ∩ iot.telemetry.read`；只获前者可见安装冲突状态及按权限核对记录，不能读取数值。进入RPC前，`collection_repository.pending_scope` 核实物当前及当前关联范围；每条候选值返回前再核其关联原记录全部源／目标当前及历史范围。不能以原技术站点、猜测的塘或仅一个目标范围替代；无权行过滤后仍保留授权页的游标，不把空页当作读完。

066候选RPC为 `farm.collection_pending_readings_page(sensor UUID,since timestamptz,until timestamptz,after_at timestamptz,after_id text,limit integer)`，返回 `history_at/history_id/item` 供 `tx.rpc_page`。item只给事件ID、实物／盒子／channel、采样与接收时间、metric名称／编号／单位、`value_text`、原来源／事实类型、quality/calibration、待核原因及关联记录ID；API白名单强制 `read_only:true`、`quality_flags.control_eligible:false`，不返回wire/raw私有帧、签名地址、凭据或猜测塘ID。归属不明的数据保留并单列待核；更正后该项退出待核列表、正常历史恢复，不能以丢弃样本完成“修复”。

首次缺省窗口为截至当前UTC的7天；显式窗口须含时区、最大31天，边界统一 `[time_from,time_to)`。响应固定返回UTC规范化 `time_from/time_to`，下一页复用该窗口；签名游标绑定公司、实物、当前权限／范围及统一归属版本，补登、更正或可信CI改变后旧游标失效并要求刷新。

时间线使用资源的显式 `timeline_version` 作为权威快照头：撤销唯一登记也发布空快照，不能从period表的旧max恢复已撤归属；纯控制及技术CI更新只增资源版本，不改变业务时间线头。统一 `farm.collection_revision_for(company)` 为本公司最大不可变业务序号加本公司不可变CI数量；业务更正和正常配置新增CI都单调推进，单纯采样频率／无关配置保存不虚增。resolver、控制上下文和066读取游标使用同一版本依据。上述内容仍是本地候选实现和验收合同，不代表迁移已安装、API已重载、设备已应用或真实现场移动已验。


### 8.7 一次性数据库演练与本地加载边界（2026-10-19）

完整 V7 演练实际通过195项、24个测试文件；83项迁移首装及83项重复登记一致。使用新建一次性本机库，初始生产／照片事实为0，无prepare、seed、期初或旧数据迁入。受限运行角色没有超级用户／BYPASSRLS；原角色属性保持，新增角色不带登录或宽权，测试源码首尾哈希一致，临时库已删除。私密原始收据为 `.local/farm-dev/collection-pg-v7-receipt.json`，SHA256为 `68247790802834b3668a1c0633087e8f5a306286f047a73e5a5564ee94c6f2b0`；V1～V6失败记录均保留，未改报通过。

实测修复包括目标配置使用独立规范化副本、公开投影通过精确配置归档取得旧节点，以及功能拒绝正确返回403。正常模板语义升级仍要求显式增加绑定版本；测试按channel_key对应真实metric校验两个输出，不能依赖随机UUID的数组顺序。纯接口／待核读数34项及独立审查、双端定向测试／类型检查的证据分别保留，不将它们等同于原生触控或现场采样。

截至本节记录，新迁移尚未加载到任务库，原两项API仍为旧运行版本。后续只允许在同一已核源码提交下增量安装缺少的19项迁移、核对原表原字段摘要，再重载本任务8941／8942两个API；不重置库、不运行worker或外部模型、不改变真实设备。独立新TEST_ONLY公司、真实本机HTTP、后台／小程序操作及只读末检仍分别待记录；配置保存不等于设备APPLIED、ACK或控制执行。


### 8.8 租户读取执行边界与当前本地证据（2026-10-19）

本节更新本任务库与指定本地流程的实际状态；前节调查、候选和V1～V8原证据按各自时点保留，不据新通过改写旧失败。

067只修正严格归属解析前的执行顺序：先以MATERIALIZED筛选本公司、同公司技术站及完整归档／hash／frozen证据，再调用原resolver；overview先原范围验证，再物化获授权单元／本公司预警。跨基地仍按公司和实际时间归属，不硬等技术基地。原NULL内部／IAM／public调用分支保留，farm runtime缺公司仍拒；没有新表权限、认证绕过、异常吞掉或原始数据回填。

- 代码与临时库：SQL／测试提交304d4c43…，后台指标提交11105b20…，mini99c8a69；[V9收据](../.local/farm-dev/collection-pg-v9-receipt.json)为199通过、1警告、517.31秒，84首装／repeat84、24文件／594字节绑定，旧角色属性相等，临时库与临时DSN均已删除。当前594字节与提交一致，不能以旧起点HEAD名称代新源。V8实际198／1失败仅测试误调内部RPC，改走生产screen_channels包装及原scope后新跑V9，原FAILED保留。
- 本任务库：[067收据](../.local/farm-dev/collection067-local-migration-v1.json)SHA `6ca5b516ebebbcb37dba83334aec8dd807e61449cb4e43dab9f409238bfb7f02`，COMPLETE／committed／无未知提交，83→84。当前169公司／195表所有原列count／digest、角色前后相等；仅3个指定函数体变，OID／owner／ACL／GUC相同。没有业务回填或API重启，主Python进程仍为9890；此当前安装基线不代替原168公司／179安全表的历史末检。
- 正常读取：[8941收据](../.local/farm-dev/collection067-home-http-v1.json)为2认证＋3GET、0业务写入；生产／照片／库存／复核／预警AVAILABLE，遥测NO_DATA，三塘无ERROR，换盒VERIFIED／0201／PENDING_CONFIGURATION／PAUSED。mini99c8a69普通编译后的[首页像素](../../huahai-iot-miniapp/.local/page-audit/collection-native-home067-final-phone-02.png)可见暂无进行中预警／监测暂无数据、轮次1／投喂20／仓10／照片0／差异0与底四导航。无数据不是伪造零值或设备采样通过。
- 指定业务链：设备Page原v2六次201及六组保存检查点齐全，但最终旧4CI摘要断言STOPPED，原件不改、不重跑写；正常GET与源码／原生只读取当前2项登记指标，历史4CI保留。跨模块HTTP v2另完成21唯一命令／54请求／3检查点，员工复核403、负责人七条复核；后台reviewer002正常表单201／AX及GET证明换盒复核无误，[实际详情像素](../.local/farm-dev/collection-admin-review-visible-detail-v2-20261019.png)显示地址7原因、左列表及右详情复核无误；另外五条设备登记待复核。旧顶页图不作成功图证。配置仍待更新、控制仍暂停；界面与日志详见[小程序专项](../../huahai-iot-miniapp/docs/设备换塘本地实现与验证-20261019.md)。

[隔离IAM最终收据](../.local/farm-dev/collection-iam-http-v7-receipt.json)（SHA `bad81b7a77b4538641a5827cc5bd77cf93c09419b557d90993f5e8dfc3014c05`）实际PASS_REAL_LOCAL_HTTP_DISPOSABLE_REMOVED，46次真实本地HTTP／27条commands记录／5检查点。两个生成测试账户完成TOTP，不作为真实人员MFA证明；独立测试checker审批且自审403。新VIEWER经明确功能／双基地范围及farmread授权后，正常SOURCE／TARGET各保存revision2、PENDING_NOT_APPLIED；撤sensor功能后旧TARGET回执403。动作单项readDENY／deployALLOW的设备目录403、options200仅两盒无history、未POST移动；仅大屏me为screen真／backend假，stations403、screenoverview200为空目录、farmoptions403，不称发布大屏。unknown=false，临时DB／API／自建secret文件均已清理，原角色属性相同，主业务／IAM行未读写，provider／worker／device／MQTT为0。先前失败原件保持，未执行稿不计尝试；不逐版本改写失败为通过。[最终主库只读收据](../.local/farm-dev/collection-final-readonly-v3.json)（SHA `332ba0e506bc7d406ef78d1b1e4f9e257c22a55ba2197fd9c3ea52a26b14062d`）已exit0／COMPLETE_ORIGINAL_FACTS_UNCHANGED：原168公司／179安全表before==after、changed为空，按原组织过滤与安全列口径的13项IAM授权／业务用户摘要相同。事务为REPEATABLE READ READ ONLY且SHOW确认on，显式ROLLBACK；代码11105下745份绑定产品文件字节前后相同，应用认证调用／业务写入／provider调用均0，收据已独审。该结果不证明所有认证／会话／凭据列均不变。原生lostfocus capture01失败保留，02才是本轮可读首页，不称工具完全修复。没有push、部署、微信发布、现场设备APPLIED／ACK、MQTT命令或真机全流程结论。
