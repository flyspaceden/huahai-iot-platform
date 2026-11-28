import type { ScreenLegacyAlert, ScreenPondCatalog, ScreenPondCritical, ScreenPondSnapshot } from './screenPondData'
import type { PondAlert, PondAlertPage } from './pondAlertTypes'
export const pondIds={viewer:'10000000-0000-4000-8000-000000000001',viewerB:'10000000-0000-4000-8000-000000000002',organization:'20000000-0000-4000-8000-000000000001',base:'30000000-0000-4000-8000-000000000001',baseB:'30000000-0000-4000-8000-000000000002',a:'40000000-0000-4000-8000-000000000001',b:'40000000-0000-4000-8000-000000000002',revision:'50000000-0000-4000-8000-000000000001',point:'60000000-0000-4000-8000-000000000001',gateway:'70000000-0000-4000-8000-000000000001',channel:'80000000-0000-4000-8000-000000000001',asset:'90000000-0000-4000-8000-000000000001',event:'a0000000-0000-4000-8000-000000000001'}
export const pondOptions=[{unit_id:pondIds.a,code:'34',name:'34号塘'},{unit_id:pondIds.b,code:'35',name:'35号塘'}]
export function pondCatalog():ScreenPondCatalog {return{viewer_id:pondIds.viewer,organization_id:pondIds.organization,station_id:pondIds.base,revision_id:pondIds.revision,membership_version:1,scope_checked_at:new Date().toISOString(),scope_fingerprint:'a'.repeat(64),data_truth:'FIELD_UNVERIFIED',source_type:'DEVICE',test_only:false,synthetic_observations_allowed:false,truth_label:'现场来源待核验',station:{station_id:pondIds.base,organization_id:pondIds.organization,station_name:'本地滨海基地',data_truth:'FIELD_UNVERIFIED',source_type:'DEVICE',province:'广东省'},screen:{station_id:pondIds.base,organization_id:pondIds.organization,station_name:'本地滨海基地',slug:pondIds.base,status:'ACTIVE',version:1,published_revision_id:pondIds.revision},revision:{revision_id:pondIds.revision,revision_no:1,published_at:'2026-10-24T00:00:00Z'},config:{title:'本地塘口监测',company_name:'本地合成公司',modules:['overview','metrics','trends','devices','alerts'],refresh_seconds:30,trend_hours:6,theme:'forest',font_size:'large',layout:'standard'},items:structuredClone(pondOptions),total:2,complete:true}}
export function pondEvent(unit=pondIds.a,severity:'WARNING'|'CRITICAL'='WARNING'):PondAlert{return{alert_id:pondIds.event,unit_id:unit,station_id:pondIds.base,base_name:'本地滨海基地',pond_code:unit===pondIds.a?'34':'35',pond_name:unit===pondIds.a?'34号塘':'35号塘',alert_type:'METRIC_LOW',type_label:'溶氧偏低',severity,status:'ACTIVE',value:'2.1',unit:'mg/L',threshold_text:'低于设置下限',triggered_at:new Date().toISOString(),observed_at:new Date().toISOString(),source_type:'DEVICE',test_only:false,notification_generation:1}}
export function pondAlertPage(unit=pondIds.a):PondAlertPage{return{items:[pondEvent(unit)],health:{evaluation_state:'RUNNING',last_evaluated_at:new Date().toISOString(),monitored_units:1,units_without_sensors:0,stale_units:0,rule_count:1,unconfigured_units:0,unknown_sensor_units:0,standard_incomplete_units:0,standard_conflict_units:0},has_more:false,location_context:{single_base:true,base_name:'本地滨海基地'}}}
export function pondSnapshot(unit=pondIds.a,waterAnalysis?:unknown):ScreenPondSnapshot {const c=pondCatalog(),channel={gateway_id:pondIds.gateway,channel_id:pondIds.channel,point_id:pondIds.point,asset_id:pondIds.asset,physical_asset_id:pondIds.asset,metric_code:41206,unit:'mg/L',name:'溶解氧',point_name:'水体测点',gateway_name:'本地盒子',config_revision:1,binding_revision:1,attribution_basis:'COLLECTION_PERIOD_PROVEN'};return{...c,unit_id:unit,unit:pondOptions.find(item=>item.unit_id===unit)!,retrieved_at:new Date().toISOString(),observations:[{...channel,organization_id:c.organization_id,station_id:c.station_id,unit_id:unit,value:'6.25',value_text:'6.25',observed_at:new Date().toISOString(),quality:'GOOD',calibration_state:'VERIFIED',source_type:'DEVICE',test_only:false,control_eligible:false}],devices:[{kind:'GATEWAY',equipment_id:pondIds.gateway,gateway_id:pondIds.gateway,name:'本地盒子',physical_asset_id:null,online_status:'UNKNOWN',last_seen_at:null,attribution_basis:'COLLECTION_PERIOD_PROVEN'}],metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}],channels:[channel],history_channels:[channel],module_status:{metrics:'OK',trends:'OK',devices:'OK',alerts:'OK',inspections:'NO_DATA',advice:'NO_DATA',legacy_metrics:'NO_DATA',legacy_alerts:'NO_DATA'},inspections:[],advice:[],legacy_observations:[],legacy_alerts:[],summary:{point_count:1,channel_count:1,gateway_count:1,sensor_count:1,active_alert_count:1,critical_alert_count:0,basis:'CURRENT_PUBLISHED_UNIT_RESOURCES'},alert_page:pondAlertPage(unit),alerts:[pondEvent(unit)],...(waterAnalysis===undefined?{}:{water_analysis:waterAnalysis})}}
export function pondCritical(excluded=''):ScreenPondCritical{return{...pondCatalog(),items:excluded===pondIds.b?[]:[{...pondEvent(pondIds.b,'CRITICAL'),alert_id:'a0000000-0000-4000-8000-000000000002'}],has_more:false,excluded_unit_id:excluded||null,module_status:'OK'}}

export function pondLegacyAlert(patch:Partial<ScreenLegacyAlert>={}):ScreenLegacyAlert{return{
 alert_id:'b0000000-0000-4000-8000-000000000001',organization_id:pondIds.organization,
 station_id:pondIds.base,unit_id:pondIds.a,alert_type:'METRIC_LOW',title:'旧系统溶氧偏低',message:'原预警内容',
 metric_code:41206,severity:'CRITICAL',original_status:'OPEN',triggered_at:'2026-10-20T01:00:00Z',
 original_acknowledged_at:null,original_resolved_at:null,original_suppressed_at:null,source_type:'DEVICE',
 manifest_id:'c0000000-0000-4000-8000-000000000001',manifest_hash:'a'.repeat(64),
 cutoff_at:'2026-10-24T01:00:00Z',archived_at:'2026-10-24T01:01:00Z',attribution_basis:'LEGACY_CONFIRMED',
 historical_only:true,read_only:true,control_eligible:false,notification_eligible:false,
 evaluation_state:'PENDING_NEW_OBSERVATION',...patch,
}}

// AI 水质分析（结果结构 v1）：取 11-25 15:00 那次稳定午后的结果量级
export const okAnalysis={
 status:'OK',reason:null,analyzed_at:'2026-11-25T07:00:00Z',method_version:1,level:'LOW',fraction_text:'3.8%',
 items:[
  {key:'tan',label:'氨氮',unit:'mg/L',grade:'ROUGH',value:0.2,value_text:'0.2',low:0.1,low_text:'0.1',high:0.4,high_text:'0.4'},
  {key:'no2',label:'亚硝酸盐',unit:'mg/L',grade:'ROUGH',value:0.05,value_text:'0.05',low:0.01,low_text:'0.01',high:0.1,high_text:'0.10'},
  {key:'nh3',label:'有毒氨（非离子氨）',unit:'mg/L',grade:'ROUGH',value:0.008,value_text:'0.008',low:0.004,low_text:'0.004',high:0.015,high_text:'0.015',extra_text:'占氨氮 3.8%'},
  {key:'tan_limit',label:'氨氮警戒线',unit:'mg/L',grade:'FIRM',value:0.5,value_text:'0.5'},
 ],
 conclusion:'估计氨氮 0.2 mg/L，低于警戒线；亚硝酸盐偏低。',advice:'按日常管理即可，下午 3 点前后可加测一次氨氮核对。',
 inputs:[
  {label:'水温',value_text:'20.1 ℃',observed_at:'2026-11-25T06:58:00Z'},{label:'pH',value_text:'8.01',observed_at:'2026-11-25T06:58:00Z'},
  {label:'溶解氧',value_text:'9.84 mg/L',observed_at:'2026-11-25T06:58:00Z'},{label:'昨夜溶氧',value_text:'10.5 → 7.7 mg/L',observed_at:null},
  {label:'夜间耗氧',value_text:'约 0.25 mg/L/时',observed_at:null},
 ],
 fraction_hours:Array.from({length:16},(_,hour)=>[Date.UTC(2026,10,24,16+hour),Number((2.6+Math.sin(hour/3)*0.8+hour*0.05).toFixed(1))]),
 limitation:'由水温、pH、溶氧推算，不是探头实测。倒藻、连续阴雨、刚换水时误差会变大；用药、换水前请以化验为准。AI 分析结果不触发预警。',
}
export const noDataAnalysis={
 status:'NO_DATA',reason:'INPUT_STALE',analyzed_at:'2026-11-25T07:00:00Z',method_version:1,level:null,fraction_text:null,
 items:okAnalysis.items.map(({key,label,unit,grade})=>({key,label,unit,grade})),
 conclusion:null,advice:null,inputs:[],fraction_hours:[],limitation:okAnalysis.limitation,
}
