# 规则中心本地实现 API 契约

所有路径在 `/api/iot/farm/v1/organizations/{organization_id}` 下；沿用 `{data,trace_id}`、FarmError、`client_command_id` UUID 幂等、`expected_version` CAS。本文是本轮实现合同，不表示已部署。无真实通知、天气、模型外呼。

权限：`iot.alert_rules.read/edit/activate`、`iot.alert_simulations.read/run`、`iot.alert_baselines.read/edit/confirm`、`iot.alert_points.read/configure`、`iot.weather.configure`。新权限不从旧角色通配继承；真正公司权限负责人显式拥有。查看原因用 `iot.alerts.read`，气象用 `iot.weather.read`。所有对象重验公司与塘范围。read/edit/activate独立；仅有旧alerts.read不能进入完整规则配置。用户最新已确认：新COMPANY_ALERT_RULE、ALERT_BASELINE、ALERT_WEATHER_SOURCE三类配置，只要有对应功能动作及全部涉及塘／基地范围即可修改其他创建人的配置；明确生效／停用／基线确认仍各验独立动作。另按随后确认，既有SPECIES_ALERT_STANDARDS公司鱼种／阶段标准可由有iot.alerts.standard_configure的成员跨创建人修改。上述四类配置新写入由服务端固定no_review=True，review_requirement/review_status为NONE，客户端不能传入或覆盖复核策略。原作者、不可变版本、命令幂等与CAS保留；旧版本和旧回执不回填，POND_SPECIES_ALERTS逐塘来源／现场阶段、普通生产／库存／照片及通用历史更正仍按原作者／负责人及原复核规则。命令重放仍重验对应动作与缓存响应涉及的完整资源范围。

既有`GET /species-alert-standards`按原允许的预警读取／配置权限及既有放养／补苗所需目录读取权限返回标准、鱼种／指标选项、`permissions.can_manage_standards`及`unit_options:[{unit_id,station_id,code,name,base_name}]`。塘目录仅含本公司当前塘范围与后台IAM基地范围交集中的塘，不含生产事实；仅有`iot.alerts.species_configure`也可取得必要目录，不要求`structure.unit.read`或`production.read`。PC与小程序从此目录选择来源阶段维护塘口，读取失败不退回较宽或陈旧的bootstrap目录；这不新增按功能分别分配塘范围的模型。该写入标志仅取iot.alerts.standard_configure或公司权限负责人，不再受原作者限制。`PUT /species-alert-standards`沿用`{client_command_id,expected_version,standards:[{standard_id,species_id,stage_name,limits:[{metric_code,lower?,upper?}]}],reason}`与公司主数据作用范围；保存即按原逻辑发布新目录版本、同步引用塘，不引入新规则草稿／生效流程。返回配置version、原record_id及新审计revision／review_state／review_status=NONE。`GET /species-alert-standards/history`仍需该标准设置权，旧版本／已有复核事实保持；同命令重放重验当前公司与标准设置权，不再次写版本。客户端review_requirement／no_review字段均拒绝。

- `GET /alert-rules` → `{items:Rule[],unit_options:[{unit_id,station_id,code,name,base_name}],metric_options:[{code,label,unit}],permissions:{can_read,can_edit,can_activate,can_simulate,can_read_simulations,can_read_baselines,can_edit_baselines,can_confirm_baselines},capabilities:{imports:true,baseline_confirmation:true,weather_observed:true,weather_forecast:true,forecast_horizon_hours:[24]}}`
- `POST /alert-rules`、`PUT /alert-rules/{rule_id}` body `{client_command_id,expected_version,definition,reason}`；POST expected_version=0。草稿最少需有效title及有权的非空unit_ids，未完成条件可保留，不能绕过check/activate。返回 Rule 字段加 receipt_id/replayed/record_id/revision/review_status。
- `GET /alert-rules/{rule_id}` → Rule；`GET /alert-rules/{rule_id}/versions` → `{items:[{version,status,definition,active_version,effective_at,changed_at,reason,revision_id}]}`。
- `POST /alert-rules/{rule_id}/check`（edit或activate任一动作权）body `{definition}` → `{valid:true,definition,dependencies:[{source,metric_code,metric_label,unit,statistic}],issues:Issue[],impact:{unit_count,unit_ids},can_activate:boolean}`；结构／参数无效422，错误有reason_code/message；结构合法但依赖未齐200返回issues且can_activate:false，仅编辑权也不能因此启用。check不写记录。
- `POST /alert-rules/{rule_id}/activate`、`/disable` body `{client_command_id,expected_version,reason}`。只启用当前草稿；修改已启用规则保存草稿仍保留旧active；明确activate后原子更新active。

Rule：`{rule_id,title,version,status:'DRAFT'|'ENABLED'|'DISABLED',draft_definition,active_definition:null|Definition,active_version:null|number,effective_at:null|ISO,updated_at,permissions:{can_edit,can_activate}}`。version是配置CAS；active_version为启用那次配置版本。两端显示“有未生效草稿”可比较 draft_definition/active_definition。

Definition：`{rule_id?:UUID,title,condition,severity:'WARNING'|'CRITICAL',sustain_seconds,recovery_seconds,stale_after_seconds,unit_ids:[UUID...],species_ids?:[UUID...],standard_ids?:[UUID...],time_window?:{start:'HH:MM',end:'HH:MM',timezone:IANA}}`。不填未决业务默认。unit_ids必填非空，最多500。

Condition：
- `{op:'compare',source:'WATER'|'WEATHER_OBSERVED'|'WEATHER_FORECAST',metric_code:number,statistic:'LATEST'|'MAX'|'MIN'|'RANGE'|'CHANGE'|'PERCENT_CHANGE'|'RATE_PER_HOUR'|'DEVIATION_PERCENT'|'DAY_RANGE'|'SPATIAL_DIFFERENCE',comparison:'LT'|'LTE'|'GT'|'GTE',value:'十进制字符串',point_id?:string,measurement_role?:string,...}`。
- MAX/MIN/RANGE/CHANGE/PERCENT_CHANGE/RATE_PER_HOUR须明确 `window_seconds,minimum_samples,max_gap_seconds,minimum_coverage_percent`。DAY_RANGE（当日振幅）须明确timezone及minimum_samples/max_gap_seconds/minimum_coverage_percent，不填window_seconds；RANGE是滚动窗口振幅，CHANGE是窗口首末变化，不混称日变。DEVIATION_PERCENT不使用时间窗口，另需 `baseline_id` UUID与`baseline_version`正整数，引用已人工确认固定版本。SPATIAL_DIFFERENCE当前可执行合同要求两个不同的明确测点point_id、reference_point_id及alignment_seconds，计算主值减参考值；可按channel_id/reference_channel_id消歧。PC与小程序已提供单塘两个显式测点的差值创建表单；同角色多点自动配对未实现，不从名称、角色或深度自动选点，不平均。角色／水层／深度实际时间线见下节测点合同。WEATHER_FORECAST须forecast_hours:24（本期仅24）且statistic仅MIN/MAX/RANGE、window_seconds:86400；当前腾讯结构化数值仅41101空气温度，其他预报参数明确缺数据。WATER使用规范指标目录中可执行的WATER指标，不再按412xx前缀推断；WEATHER_OBSERVED仅使用目录中可执行且受支持的气象指标，不用预报气温代替塘水温。
- `{op:'all'|'any',conditions:[Condition...],alignment_seconds:number}`；多条件需alignment_seconds，最多64节点/6层，每组1至16子项（最终以引擎校验为准）。

`GET /alert-overview?station_id=&unit_id=` → `{permissions,summary:{enabled_units:null|number,incomplete_units:null|number,abnormal_units:null|number,forecast_risk_units:null|number},units:[{unit_id,station_id,base_name,code,name,enabled_rule_count,unknown_rule_count,last_evaluated_at,issues:[]}],rules:[{rule_id,title,active_version,applicable_units,judgeable_units,unknown_units}],evaluated_at:null|ISO,active_alerts:null|事件列表,active_alerts_has_more:null|boolean}`。无该域权限返回null，不能补0。units只显示授权塘；执行覆盖按授权交集返回，活动定义去除无权塘ID及未生效草稿。active_alerts与summary使用同事务快照，最多200条。完整方案卡片将旧基础界限和新规则按塘去重，未启用有效方案的塘保留配置缺口；两配置读取域缺一时完整方案数字为null。逐规则适用分母按当前来源品种/阶段匹配，未决阶段不擅自匹配。

`GET /units/{unit_id}/alert-plan` → `{unit_id,legacy:{version,rules,notification_policy,...},rules:Rule[],dependencies:[],issues:[],permissions}`。legacy在旧alerts读/配权可用；新rules在rule read下可用，其余null/[]及permissions表明缺权。来源标准沿用原species-alerts入口，不在前端重算。

`GET /alert-center/{alert_id}/explanation` → `{alert_id,unit_id,title,severity,status,rule_version,triggered_at,observed_at,recovered_at,summary:{current_value,threshold,metric_label,unit},alert_type,source_type,condition_result:null|object,matched_sources:[{entry_id,species_id,species_name,stage_name,standard_id,standard_version,source_label,arrival_at,source_issue,protection_version}],metric_options:[{code,label,unit}],evidence:object,read_only:true}`；事件冻结证据，不套最新规则或当前品种阶段；旧事件没有matched_sources快照时返回[]。 condition_result中的requires_forecast、supporting_paths和supporting_input_indices由服务端引擎产生；事件按选定兼容证明分类，FORECAST的observed_at表示forecast_issued_at，RULE在OBSERVATION模式使用选定clock_at，原始采样及证据observed_at不覆盖。索引以实际available_rows为基准，非法证明显式失败；旧无这些字段的结果保留兼容。OR里实测已独立成立时归RULE；只有成立依据必须依赖预报时归FORECAST，不因树中出现预测叶就混入未来风险。

`GET /alert-simulation-options` 需试算运行权及规则必要读取权，返回 `{items:[{rule_id,title,unit_ids}],unit_options,permissions:{can_run:true}}`。规则的塘范围为历史关联范围与当前授权交集，不能由当前草稿覆盖历史范围，也不能显示从未关联该规则的其他授权塘。

`POST /alert-simulations` 接受互斥的两类命令，均含 `client_command_id,unit_ids,start_at,end_at,reason`：

- `mode:'CURRENT_HYPOTHESIS',definition`：把当前明确提交的方案假设用于历史；允许引用后来确认、但有效期覆盖评价时点的固定基线。报告明确标记实际使用过的后确认基线，不能冒充当时配置。
- `mode:'AS_WAS',rule_id`：只引用服务端已存在规则，不接受客户端definition（包括null）；按历史启用／停用、公司标准、已确认基线、气象来源版本回放。实际来源阶段采用后来核实／更正的事实并标明后补依据；不拿后来确认的基线充当当时已确认版本。

返回 `{simulation_id,status:'COMPLETED',mode,start_at,end_at,created_at,definition,report:{test_only:true,formal_events_written:0,outbox_written:0,units:[{unit_id,result,sample_count,evaluation_count?,context_start_at?,segments,truncated?,historical_attribution?,history_snapshot,input_snapshot,history_snapshot_hash,input_snapshot_hash}],warnings:[]},receipt_id,replayed}`。每塘保存不可变配置与输入快照和摘要，即使终点已停用也保留前段依据。result保留history_context；有可执行回放时还含 `context_segments,interval_initial_state,late_confirmed_baselines`。无执行定义／历史截断的保守分支不承诺这些可选字段，客户端缺少初态证明仍显示UNKNOWN；新报告的累计后确认基线只统计显示区间内有输入证据的真实评价，空清单不能被可用配置候选替代。

时间上限7天、最多20塘，每塘每来源合计最多2000输入事实；配置历史每类最多2000、总6000行，完整报告最多16,000,000字节；总原始上下文不超过14天、每塘最多32个天气来源版本。缺数／截断明确无法判断；采集时归属由受限RPC证明，质量／校准门保持。气象规则另需天气读取权；无权403，不因公司身份绕过。历史输入来自持久化实测／预报，不触发供应商请求。

启动前文按实际来源所需窗口、有效期、自然日和已启用历史方案的持续／恢复时间有界读取；单次RPC不超过7天，每来源最多两段且事实去重。仅有可靠前文输入和配置证明时承接区间前异常，否则初态UNKNOWN。当前假设从所选起点开始，不虚构之前已使用该方案。仅知阶段日期时，该日实际变化时刻至服务端记录前的未确定区间保留不确定；当日提交时上界不晚于记录时间，记录后可确认已发生，完整自然日边界仍冻结，不暗填零点。只允许已经发生的阶段变化。

评价以确定性边界堆处理真实采样／预报发布、有效期、窗口、时区／时段和必要的持续／恢复到期。有效预报可推进墙钟；实测仍须新采样，不伪造采样。全请求最多20000次评价、2000条变化／配置分段，超限422，不保存部分完成报告。试算不写正式状态、事件、outbox、mute或设备指令，也不改旧报告。

`GET /alert-simulations` → `{items:[{simulation_id,mode,status,start_at,end_at,created_at,unit_ids,definition:{title,unit_ids,rule_id?}}],has_more}`，只返回最近100条授权摘要，授权在SQL LIMIT之前过滤；列表不带report、condition或全量输入。`GET /alert-simulations/{simulation_id}` 按需返回完整冻结报告。两者都重验试算塘及完整原定义涉及的塘，撤权后不回显旧事实；双端不把摘要当详情，也不通过POST重新计算来查看历史。

`GET /alert-baselines`（read／edit／confirm任一新基线动作可读必要配置，仍按塘范围）→ `{items:[Baseline...],metric_options:[{code,label,unit}],unit_options:[{unit_id,station_id,code,name,base_name}],permissions,confirmation_state:'MANUAL_FIXED_VERSION'}`。
Baseline：`{baseline_id,unit_id,metric_code,point_id,value,unit,status:'CANDIDATE'|'CONFIRMED',version,provenance,valid_from,valid_until,created_at,confirmed_by,confirmed_at,position_snapshot?,position_status?}`。列表的`position_status`含逐点状态及总状态`READY/PARTIAL/RECONFIRM_REQUIRED/UNKNOWN`；一个点移动只使该点不能继续套旧位置基线，不暂停整塘其他已获确认的点。
`POST /alert-baselines` body `{client_command_id,expected_version?:0,unit_id,metric_code,point_id?,value:'十进制字符串',unit,provenance,valid_from:ISO,valid_until:ISO,reason}` 创建CANDIDATE版本1；`PUT /alert-baselines/{id}`同字段+expected_version保存新候选版本，塘/指标/测点身份不能替换。
`POST /alert-baselines/{id}/confirm` body `{client_command_id,expected_version,reason}` 创建CONFIRMED新版本，也允许有confirm权限的人对已CONFIRMED基线重新确认当前位置；无需额外edit权限，不能通过此动作修改数值、单位、塘／指标／测点、依据或有效期。新版本冻结确认时逐点位置`position_snapshot`，旧版本及旧位置证明不覆盖。`GET /alert-baselines/{id}/versions`（同一必要配置读范围）→`{items:[不可变Baseline版本...]}`。确认不自动更新旧规则引用；新规则明确baseline_id+baseline_version，旧已确认版本保持原值。

`GET /weather-source-options`（仅weather.configure及完整基地范围）→`{items:[{station_id,name,source_version}]}`，供无普通天气／结构读取权的配置人员选择有权基地；不含气象值或生产资料。
`GET /stations/{station_id}/weather-sources` → `{station_id,station_name,version,state:'CONFIGURED'|'CONFIGURATION_REQUIRED',point_options:[{point_id,name,metric_codes}],observed:{state:'CONFIGURED'|'NOT_CONFIGURED',point_ids,items:[]},forecast:{state:'CONFIGURED'|'NOT_CONFIGURED',provider:null|'TENCENT_LOCATION',horizon_hours:24,batches:[]},permissions:{can_configure,can_read_weather},issues:[]}`。
来源配置GET允许weather.read原范围，或weather.configure加完整基地范围（最高配置负责人也不能据此自动获得旧weather.read）；后者只返回配置、点目录、版本等元数据，不请求或返回实测值／forecast items。configure-only客户端只请求配置元数据，不用Promise.all捆绑普通天气／预报读取。
`PUT /stations/{station_id}/weather-sources` body `{client_command_id,expected_version,provider:'TENCENT_LOCATION'|null,observed_point_ids:[UUID...],reason}`，至少明确一种来源。需要独立iot.weather.configure及整个基地资源范围；单塘查看资格不能改全基地共享来源。气象测点仅从本基地窄目录选择，默认共享同基地所有塘，只共享气象白名单，不共享别塘DO或生产资料。腾讯预报绑定另要求服务端可核实的真实基地坐标/坐标系证明，配置中不保存凭据。
`GET /stations/{station_id}/weather-forecast?horizon_hours=24` 只读已持久化当前源版本的最新批次，不触发transport。AVAILABLE/PARTIAL时返回 `{station_id,batch_id,source_version,state,provider:{code:'TENCENT_LOCATION',name:'腾讯位置服务'},resolution:'HOURLY',horizon_hours:24,issued_at,valid_from,valid_until,items:[{valid_at,temperature_c,condition_text,issued_at,wind_direction_text?,wind_power_text?}],coverage:{available_points,requested_hours,has_gaps,complete},missing_fields:['pressure_hpa','rainfall_mm','wind_speed_ms','humidity_pct']}`。无配置/批次/过期明确CONFIGURATION_REQUIRED/NO_DATA/STALE；不填假数据，48返回422。
`POST /stations/{station_id}/weather-forecast/refresh` body `{client_command_id,expected_version:source.version,reason}` → `{request_id,status:'COMPLETED'|'FAILED'|'FETCHING'|'STALE',forecast:null|上述结构,replayed}`。由具备配置权的人明确读取；transport在事务外，之后重新验证身份、源版本及坐标再保存不可变批次。重复命令通过PENDING→FETCHING的原子claim防重；FETCHING/未知结果不会自动重发收费调用。仅有configure但无weather.read时，刷新回执也只回批次／状态元数据，items=[]且data_access=METADATA_ONLY；真实provider、账号与现场数据仍需另行验收。


## 测点角色、水层与深度

独立权限`iot.alert_points.read/configure`与塘范围相交；configure可读必要配置并跨创建人维护，服务端`review_state=NONE`，不扩大普通生产、照片或设备换塘的复核政策。无普通结构／生产／遥测读权的配置员也能使用必要塘／点目录。规则read／edit／activate任一权限仅能取得配对所需的窄目录，不能据此读测点变更历史。

- `GET /alert-point-options?unit_id=UUID`：返回`{unit_options,permissions:{can_read,can_configure},unit_id?,points?}`。不带unit_id时只返五字段塘目录；带ID时另外返回本塘`{point_id,name,metric_codes,channel_options,attribution_state}`，没有读数、生产事实或别塘名称。metric/channel目录不表示设备已应用或已经采到可靠数据。
- `GET /units/{unit_id}/alert-points`：返回`{unit_id,points,changes,permissions,depth_reference:'WATER_SURFACE_DOWN',depth_unit:'m',business_timezone,timezone_version}`。每点含总CAS`version`、`can_initialize`、`profile_state`及可空`current_profile`。已移出本塘但有本塘历史的点仍返回`NOT_CURRENT`历史标识、原塘最后登记角色／水层、空指标／通道，不读取新塘或当前设备资料；历史入口及撤销保留。
- `POST /units/{unit_id}/alert-points`：命令`{client_command_id,expected_version,point_id,operation:'CREATE'|'CORRECT'|'VOID',reason,...}`。CREATE另需`position_action:'INITIAL'|'MOVE'`；CORRECT／VOID需`change_id,expected_change_version`，与本点总版本双CAS。CREATE／CORRECT均需已发生且带时区的`actual_at`，可空`measurement_role,layer,depth_m`；深度为非负十进制字符串或null，0是已知水面位置，null才是未知。VOID只含目标／版本／原因，不接受替换属性。返回`{unit_id,point_id,version,change,review_state:'NONE',receipt_id,replayed}`。
- `GET /units/{unit_id}/alert-points/{point_id}/versions`：返回`{unit_id,point_id,version,items}`；各版保留实际时间、登记时间和登记人，原始版本及其作者不覆盖。公共归属证明只投影必要锚点字段，不返回节点、技术基地或控制代际；服务端完整不可变审计保留。普通读、POST重放及同步回执均重验权限和塘范围。每塘位置上下文的当前逻辑变化及绑定各最多2000项，单点历史最多2000版；超限拒绝，不返回截断历史供判断。

INITIAL仅建立首份位置属性，不把登记当作真实移动；MOVE记录同塘实际换层，立即生效、免复核。更正沿原逻辑事件和位置代际，真实移动不能用INITIAL或错字更正替代；INITIAL纠时跨越已有MOVE时标冲突，不恢复旧基线。撤销保留版本并重算有效时间线，不永久删除。角色、水层、深度未知均保持null，不从名称推断或补零。

采样、历史试算及事件证据按采集时有效位置解释；新位置没有新采样不能复用旧位置样本，空间配对还须同塘、同指标、质量／新鲜度及明确时间容差。已移动点的旧位置基线暂停使用，人工重新确认后另存固定值新版本；规则仍引用原`baseline_version`，须明确修改、检查并启用新规则版本才采用新基线。既有无位置快照基线保留未发生移动的INITIAL兼容，不自动认定已移动位置获确认。跨塘、跨基地移动继续使用原设备归属登记，水层配置不能代替换塘。

## 资料导入与实际阶段

预警资料使用独立 `iot.alert_imports.read/edit`；本公司任一读／编辑者可看原文及候选，编辑者可跨创建人协作且免复核，保留版本／原作者。上传为 `purpose:ALERT_RULE_IMPORT` 的PDF资产，不能借照片用途或原回执绕过权限。

- `GET /alert-rule-import-options`：返回按独立权限过滤的必要目录与动作，不增加生产数据权。
- `GET/POST /alert-rule-imports`：列表／创建；创建含 `{client_command_id,asset_id,title}`，202返回可持久化的解析任务。
- `GET /alert-rule-imports/{id}`、`GET .../{id}/pages?page_no=1`：资料、候选及分页原文；`POST .../{id}/extract|cancel` 用 `{client_command_id,expected_version,reason}` 明确重试或取消。
- `POST .../{id}/candidates` 含 `{client_command_id,segment_ids}`；原文引用、页码与摘要由服务端固定，不接客户端伪造出处。
- `GET/PUT /alert-rule-import-candidates/{id}`、`GET .../{id}/versions`、`GET .../{id}/versions/{version}`；PUT含 `{client_command_id,expected_version,definition,unresolved,reason}`，允许保留未完成条件，不补隐含阈值。
- `POST .../{id}/skip|create-draft` 用原版本和原因；生成草稿另验规则编辑及全部塘范围，只生成DRAFT。明确检查与启用沿用独立规则动作，候选不自动变成正式监测。

本地解析仅支持PDF文字层：20,000,000字节、50页、50万字符、2000片段、30秒子进程上限；每份资料最多100个候选，每个候选选择1至16片段；解析最多3次。扫描件／图片没有OCR或大模型自动抽取，不能称已完成AI识别。任务有租约、次数上限和失败状态，不执行文档里的指令。上传、候选、规则来源及命令回执均重验当前权限。

`GET/POST /units/{unit_id}/species-stage-changes`：GET返回授权塘的来源、变化历史、时区版本和仅含standard_id/species_id/stage_name的必要标准目录。POST `{client_command_id,expected_version,changes,reason}`，changes最多200项；CREATE含operation/entry_id/standard_id可空/active及时间字段，CORRECT另含change_id/expected_change_version，VOID只含operation/entry_id/change_id/expected_change_version。来源entry_id稳定，更正与撤销还需change_id/expected_change_version。INSTANT填带时区effective_at；DATE_ONLY填actual_date与expected_timezone_version，不能同时传effective_at。拒绝未来日期／时间；同一来源一次仅一项变化，历史不可覆盖。现场阶段仍按原权限／作者或负责人、更正及事后复核执行，普通员工提交PENDING立即生效，复核负责人本人EXEMPT，不套用配置NONE政策。

## 本地智能预警隔离演练

以下读取入口仅由私有本地runner显式安装，生产`install_farm_routes`不安装；没有开放测试采样上传或演练执行HTTP。既有`alert_rule_worker.evaluate(test_only=True)`继续返回0且不写状态／事件。受限本地runner调用新增`evaluate_drill`，与正式路径共用评价循环、DSL、测点投影、transition及事件持久化；输入只取服务端严格清单中的`TEST_GENERATOR`／`test_only:true`合成事实，不读取或写入正式遥测。每次演练使用独立合成公司／基地／塘，清单锁定run_id、测点与规则active_version／定义hash，变化即停止；本期只验单塘WATER组合，不据此声称天气、病原检测或设备联动已验。既有表的test_only列隔离状态／事件，无新增迁移或083改写。

`GET /alert-drills/{run_id}`需私有服务`local_test_mode`及实际回环请求、当前有效成员、`iot.alerts.read`、`iot.alert_simulations.read`和本轮塘范围；服务端另核公司／基地的精确TEST_ONLY标记、清单run／规则／版本与持久化事件。未知run、越权或依据不匹配不回显旧事实。URL不切公司，执行权限不因可读而增加。成功响应为`{data:DrillView}`，此私有端点不承诺正式接口的trace_id字段。

DrillView为`{capability:'LOCAL_RULE_DRILL_READONLY',mode:'RULE_DRILL',test_only:true,run_id,organization_id,synthetic_clock:true,as_of,phase:{step_id:string,step_index:0..100,label,evaluated_at},policy,location_context,items,rules,has_more:false,read_only:true}`。phase与规则状态来自本轮已保存的测试状态；items最多200项，rules最多5项。规则摘要只含`rule_id,title,rule_version,truth,active,missing,evaluated_at`，不把FALSE写成现场安全。卡片保留位置、类别／等级、阈值文字、模拟采样／触发／恢复时间等必要字段；`alert_id`是稳定`drill:`摘要展示ID，不返回真实事件UUID、notification_generation、revision或全量技术／账户证据，不能用于普通UUID mute接口。公共`GET /sync/receipts/{command_id}`对`alert-drill-step:`回执统一404，私有执行重放仍先核当前权限／范围／锁定版本。

policy中的`writes_formal_events,sends_wechat,plays_sound,allows_mute,controls_devices,diagnosis`六项均为布尔false。PC、小程序与大屏另经本地开发／回环配置和严格capability／policy门显示独立只读演练区，缺标记即拒显；没有声音、订阅、静音或控制动作。正式中心／总览／大屏仍过滤TEST_ONLY，正式通知发件与发送门保留；演练不暂停原有正式预警轮询。首版本地小程序需用户明确选择“演练负责人”身份和公司，不关联或修改真实微信账号；仅大屏账号的既有权限不因演练入口放宽。

本轮[作者29检查／9阶段实际本地回执](../.local/rule-center-dev/smart-drill-http-acceptance.json)记录正常配置HTTP、固定基线v2与规则active v2、共享worker、1条测试状态及2个测试事件（一恢复、一活动）；正式事件／outbox／原始遥测／天气批次／网关均保持0。[最终独立61检查](../.local/rule-center-dev/smart-drill-final-independent-readonly-review.json)通过正常IAM GET与专库READ ONLY核对各阶段、版本／命令绑定及隔离；两组检查不相加。[PC／公司屏指定呈现收据](../.local/rule-center-dev/smart-drill-pc-screen-gui-acceptance.json)分别记录完整当前AX／DOM列表与viewport截图，截图不单独证明所有卡片。代码测试、页面展示、小程序Bearer、原生手机、声音与现场时延分别记录，详见[实现记录第9节](ALERT_RULE_CENTER_LOCAL_IMPLEMENTATION_20261022.md#9-本地智能预警隔离完整链与原生续验)。

## 规范指标目录

受限服务从规范目录读取指标类别、单位、解码能力和不可变语义版本；接入、采集、旧基础预警、新规则、公司标准、资料候选及历史证据使用同一目录。新指标按既有平台变更申请／异人审核／授权应用流程生效；公司规则配置不能绕过平台语义治理。单位／类型等语义不允许以同码重定义，停用后旧事实与历史名称保留，新执行保持不可判断。

采样、配置与规则保留冻结的metric_binding。历史只用服务器保存且可验证的完整语义版本，不从客户端信任任意目录；缺失旧证明不能静默套最新值。仅有名称重命名不会改写旧采样显示。协议适配、硬件支持与真实设备应用仍分别验证，不承诺任意新探头无代码接入。

## 2026-11-11 氮磷间接风险补充

见[氮磷风险接入](NUTRIENT_RISK_ALERTS_20261111.md)。规则定义增加可选 `risk_profile` 与 `risk_basis`，规则目录增加 `risk_templates`，事件列表/原因增加可空 `risk_assessment`，冻结解释同存 evidence。沿用 RULE、现有权限、生效、试算和事件/outbox，不创建天气预报或氮磷浓度。仅本地候选，未启用现场规则。

### 大屏冻结原因只读入口（2026-11-11本地候选）

`GET /api/iot/admin/v1/screens/{slug}/ponds/{unit_id}/alerts/{alert_id}/explanation`：使用大屏身份与已发布版本，不调用农事后台接口。须同时满足已发布基地、关联用户当前公司/塘范围、alerts栏目及iot.alerts.read，事件还须精确匹配公司/基地/塘且不是测试事实。返回既有原因详情加大屏scope信息，read_only=true，风险解释来自冻结事件，不重新推断。无写接口、无通知或评价副作用。
