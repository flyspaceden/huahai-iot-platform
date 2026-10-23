# 规则中心本地实现 API 契约

所有路径在 `/api/iot/farm/v1/organizations/{organization_id}` 下；沿用 `{data,trace_id}`、FarmError、`client_command_id` UUID 幂等、`expected_version` CAS。本文是本轮实现合同，不表示已部署。无真实通知、天气、模型外呼。

权限：`iot.alert_rules.read/edit/activate`、`iot.alert_simulations.read/run`、`iot.alert_baselines.read/edit/confirm`、`iot.weather.configure`。新权限不从旧角色通配继承；真正公司权限负责人显式拥有。查看原因用 `iot.alerts.read`，气象用 `iot.weather.read`。所有对象重验公司与塘范围。read/edit/activate独立；仅有旧alerts.read不能进入完整规则配置。

- `GET /alert-rules` → `{items:Rule[],unit_options:[{unit_id,station_id,code,name,base_name}],metric_options:[{code,label,unit}],permissions:{can_read,can_edit,can_activate,can_simulate,can_read_simulations,can_read_baselines,can_edit_baselines,can_confirm_baselines},capabilities:{imports:false,baseline_confirmation:true,weather_observed:true,weather_forecast:true,forecast_horizon_hours:[24]}}`
- `POST /alert-rules`、`PUT /alert-rules/{rule_id}` body `{client_command_id,expected_version,definition,reason}`；POST expected_version=0。草稿最少需有效title及有权的非空unit_ids，未完成条件可保留，不能绕过check/activate。返回 Rule 字段加 receipt_id/replayed/record_id/revision/review_status。
- `GET /alert-rules/{rule_id}` → Rule；`GET /alert-rules/{rule_id}/versions` → `{items:[{version,status,definition,active_version,effective_at,changed_at,reason,revision_id}]}`。
- `POST /alert-rules/{rule_id}/check`（edit或activate任一动作权）body `{definition}` → `{valid:true,definition,dependencies:[{source,metric_code,metric_label,unit,statistic}],issues:[],impact:{unit_count,unit_ids},can_activate:true}`；无效422，错误有reason_code/message。check不写记录。
- `POST /alert-rules/{rule_id}/activate`、`/disable` body `{client_command_id,expected_version,reason}`。只启用当前草稿；修改已启用规则保存草稿仍保留旧active；明确activate后原子更新active。

Rule：`{rule_id,title,version,status:'DRAFT'|'ENABLED'|'DISABLED',draft_definition,active_definition:null|Definition,active_version:null|number,effective_at:null|ISO,updated_at,permissions:{can_edit,can_activate}}`。version是配置CAS；active_version为启用那次配置版本。两端显示“有未生效草稿”可比较 draft_definition/active_definition。

Definition：`{rule_id?:UUID,title,condition,severity:'WARNING'|'CRITICAL',sustain_seconds,recovery_seconds,stale_after_seconds,unit_ids:[UUID...],species_ids?:[UUID...],standard_ids?:[UUID...],time_window?:{start:'HH:MM',end:'HH:MM',timezone:IANA}}`。不填未决业务默认。unit_ids必填非空，最多500。

Condition：
- `{op:'compare',source:'WATER'|'WEATHER_OBSERVED'|'WEATHER_FORECAST',metric_code:number,statistic:'LATEST'|'MAX'|'MIN'|'RANGE'|'CHANGE'|'PERCENT_CHANGE'|'RATE_PER_HOUR'|'DEVIATION_PERCENT'|'DAY_RANGE'|'SPATIAL_DIFFERENCE',comparison:'LT'|'LTE'|'GT'|'GTE',value:'十进制字符串',point_id?:string,measurement_role?:string,...}`。
- MAX/MIN/RANGE/CHANGE/PERCENT_CHANGE/RATE_PER_HOUR须明确 `window_seconds,minimum_samples,max_gap_seconds,minimum_coverage_percent`。DAY_RANGE（当日振幅）须明确timezone及minimum_samples/max_gap_seconds/minimum_coverage_percent，不填window_seconds；RANGE是滚动窗口振幅，CHANGE是窗口首末变化，不混称日变。DEVIATION_PERCENT不使用时间窗口，另需 `baseline_id` UUID与`baseline_version`正整数，引用已人工确认固定版本。SPATIAL_DIFFERENCE须明确主测点point_id或measurement_role、对照reference_point_id或reference_role及alignment_seconds，可按channel_id/reference_channel_id消歧。WEATHER_FORECAST须forecast_hours:24（本期仅24）且statistic仅MIN/MAX/RANGE、window_seconds:86400；当前腾讯结构化数值仅41101空气温度，其他预报参数明确缺数据。WATER仅412xx水体指标；WEATHER_OBSERVED仅已支持气象白名单，不用预报气温代替塘水温。
- `{op:'all'|'any',conditions:[Condition...],alignment_seconds:number}`；多条件需alignment_seconds，最多64节点/6层，每组1至16子项（最终以引擎校验为准）。

`GET /alert-overview?station_id=&unit_id=` → `{permissions,summary:{enabled_units:null|number,incomplete_units:null|number,abnormal_units:null|number,forecast_risk_units:null|number},units:[{unit_id,station_id,base_name,code,name,enabled_rule_count,unknown_rule_count,last_evaluated_at,issues:[]}],rules:[{rule_id,title,active_version,applicable_units,judgeable_units,unknown_units}],evaluated_at:null|ISO,active_alerts:null|事件列表,active_alerts_has_more:null|boolean}`。无该域权限返回null，不能补0。units只显示授权塘；执行覆盖按授权交集返回，活动定义去除无权塘ID及未生效草稿。active_alerts与summary使用同事务快照，最多200条。完整方案卡片将旧基础界限和新规则按塘去重，未启用有效方案的塘保留配置缺口；两配置读取域缺一时完整方案数字为null。逐规则适用分母按当前来源品种/阶段匹配，未决阶段不擅自匹配。

`GET /units/{unit_id}/alert-plan` → `{unit_id,legacy:{version,rules,notification_policy,...},rules:Rule[],dependencies:[],issues:[],permissions}`。legacy在旧alerts读/配权可用；新rules在rule read下可用，其余null/[]及permissions表明缺权。来源标准沿用原species-alerts入口，不在前端重算。

`GET /alert-center/{alert_id}/explanation` → `{alert_id,unit_id,title,severity,status,rule_version,triggered_at,observed_at,recovered_at,summary:{current_value,threshold,metric_label,unit},alert_type,source_type,condition_result:null|object,matched_sources:[{entry_id,species_id,species_name,stage_name,standard_id,standard_version,source_label,arrival_at,source_issue,protection_version}],metric_options:[{code,label,unit}],evidence:object,read_only:true}`；事件冻结证据，不套最新规则或当前品种阶段；旧事件没有matched_sources快照时返回[]。OR里实测已独立成立时归RULE；只有成立依据必须依赖预报时归FORECAST，不因树中出现预测叶就混入未来风险。

`POST /alert-simulations` body `{client_command_id,definition,unit_ids:[UUID...],start_at:ISO,end_at:ISO,mode:'CURRENT_HYPOTHESIS',reason}` → `{simulation_id,status:'COMPLETED',mode,start_at,end_at,created_at,definition,report:{test_only:true,formal_events_written:0,outbox_written:0,units:[{unit_id,result,sample_count}],warnings:[]},receipt_id,replayed}`。时间上限7天、最多20塘、每塘2000事实；不足/截断明确UNKNOWN。只支持当前规则假设回放，未实现当时配置模式。采集时归属由窄RPC证明；隔离回放保留historical_attribution标记，可使用其后已换绑的历史有效事实，质量/校准门仍严格保留，实时worker仍拒绝非当前源。气象实测窗口和已持久化历史预报批次分别回放，未有批次不造数据；缺数来源按三值条件保留，不能使独立成立的可靠OR分支消失。
`GET /alert-simulations` → `{items:[...同上...]}`，`GET /alert-simulations/{simulation_id}` → 同上。读回仍重验全部塘范围。

`GET /alert-baselines` → `{items:[Baseline...],metric_options:[{code,label,unit}],unit_options:[{unit_id,station_id,code,name,base_name}],permissions,confirmation_state:'MANUAL_FIXED_VERSION'}`。
Baseline：`{baseline_id,unit_id,metric_code,point_id,value,unit,status:'CANDIDATE'|'CONFIRMED',version,provenance,valid_from,valid_until,created_at,confirmed_by,confirmed_at}`。
`POST /alert-baselines` body `{client_command_id,expected_version?:0,unit_id,metric_code,point_id?,value:'十进制字符串',unit,provenance,valid_from:ISO,valid_until:ISO,reason}` 创建CANDIDATE版本1；`PUT /alert-baselines/{id}`同字段+expected_version保存新候选版本，塘/指标/测点身份不能替换。
`POST /alert-baselines/{id}/confirm` body `{client_command_id,expected_version,reason}` 创建CONFIRMED新版本。`GET /alert-baselines/{id}/versions`→`{items:[不可变Baseline版本...]}`。确认不自动更新旧规则引用；新规则明确baseline_id+baseline_version，旧已确认版本保持原值。

`GET /stations/{station_id}/weather-sources` → `{station_id,station_name,version,state:'CONFIGURED'|'CONFIGURATION_REQUIRED',point_options:[{point_id,name,metric_codes}],observed:{state:'CONFIGURED'|'NOT_CONFIGURED',point_ids,items:[]},forecast:{state:'CONFIGURED'|'NOT_CONFIGURED',provider:null|'TENCENT_LOCATION',horizon_hours:24,batches:[]},permissions:{can_configure},issues:[]}`。
`PUT /stations/{station_id}/weather-sources` body `{client_command_id,expected_version,provider:'TENCENT_LOCATION'|null,observed_point_ids:[UUID...],reason}`，至少明确一种来源。需要独立iot.weather.configure及整个基地资源范围；单塘查看资格不能改全基地共享来源。气象测点仅从本基地窄目录选择，默认共享同基地所有塘，只共享气象白名单，不共享别塘DO或生产资料。腾讯预报绑定另要求服务端可核实的真实基地坐标/坐标系证明，配置中不保存凭据。
`GET /stations/{station_id}/weather-forecast?horizon_hours=24` 只读已持久化当前源版本的最新批次，不触发transport。AVAILABLE/PARTIAL时返回 `{station_id,batch_id,source_version,state,provider:{code:'TENCENT_LOCATION',name:'腾讯位置服务'},resolution:'HOURLY',horizon_hours:24,issued_at,valid_from,valid_until,items:[{valid_at,temperature_c,condition_text,issued_at,wind_direction_text?,wind_power_text?}],coverage:{available_points,requested_hours,has_gaps,complete},missing_fields:['pressure_hpa','rainfall_mm','wind_speed_ms','humidity_pct']}`。无配置/批次/过期明确CONFIGURATION_REQUIRED/NO_DATA/STALE；不填假数据，48返回422。
`POST /stations/{station_id}/weather-forecast/refresh` body `{client_command_id,expected_version:source.version,reason}` → `{request_id,status:'COMPLETED'|'FAILED'|'FETCHING'|'STALE',forecast:null|上述结构,replayed}`。由具备配置权的人明确读取；transport在事务外，之后重新验证身份、源版本及坐标再保存不可变批次。重复命令通过PENDING→FETCHING的原子claim防重；FETCHING/未知结果不会自动重发收费调用。真实provider、账号与现场数据仍需另行验收。

资料导入本轮仅通过capabilities.imports=false表示，UI不展示可执行上传/AI按钮；正式实现需另行人工核对与外部费用边界，不提供虚假API。
