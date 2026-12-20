import type { CommandConfig } from './CommandScreen'
import type { PlatformChannel, PlatformMetric } from './PlatformTelemetry'
import type { PondAlert, PondAlertPage } from './pondAlertTypes'
import type { ScreenPondOption } from './screenPondSelection'
import { screenPondUuid } from './screenPondSelection'

type Row = Record<string, unknown>
export type ScreenPondFrame = { viewer_id: string; organization_id: string; station_id: string; revision_id: string; membership_version: number; scope_checked_at: string; scope_fingerprint: string; data_truth:string; source_type:string; test_only:boolean; synthetic_observations_allowed:boolean; truth_label:string }
export type ScreenPondCatalog = ScreenPondFrame & { station: Row; screen: Row; revision: { revision_id: string; revision_no: number; published_at: string }; config: CommandConfig; items: ScreenPondOption[]; total: number; complete: true }
type LegacyProof={unit_id:string;attribution_basis:'LEGACY_CONFIRMED';historical_only:true;read_only:true;control_eligible:false}
export type ScreenLegacyInspection=LegacyProof&{inspection_id:string;batch_id:string;status:string;finalized_at:string;source_type:string}
export type ScreenLegacyAdvice=LegacyProof&{advice_id:string;title:string;content:string;severity:string;valid_until:string|null}
export type ScreenLegacyObservation=LegacyProof&{event_id:string;gateway_id:string;sensor_id:string|null;metric_code:number;value_text:string;unit:string|null;observed_at:string;received_at:string|null;source_type:string;quality:string;station_id:string;organization_id:string;manifest_id:string;test_only:boolean}
export type ScreenLegacyAlert=LegacyProof&{
 alert_id:string;organization_id:string;station_id:string;alert_type:string;title:string;message:string;
 metric_code:number|null;severity:'INFO'|'WARNING'|'LOW'|'MEDIUM'|'HIGH'|'CRITICAL';
 original_status:'OPEN'|'ACKNOWLEDGED'|'RESOLVED'|'SUPPRESSED';triggered_at:string;
 original_acknowledged_at:string|null;original_resolved_at:string|null;original_suppressed_at:string|null;
 source_type:string|null;manifest_id:string;manifest_hash:string;cutoff_at:string;archived_at:string;
 notification_eligible:false;evaluation_state:'PENDING_NEW_OBSERVATION'
}
export type ScreenPondSnapshot = ScreenPondFrame & { unit_id: string; unit: ScreenPondOption; retrieved_at: string; observations: Row[]; devices: Row[]; metrics: PlatformMetric[]; channels: PlatformChannel[]; history_channels: PlatformChannel[]; module_status: Record<string,string>; summary: Record<string,number|string|null>; alert_page: PondAlertPage | null; alerts: PondAlert[];inspections:ScreenLegacyInspection[];advice:ScreenLegacyAdvice[];legacy_observations:ScreenLegacyObservation[];legacy_alerts:ScreenLegacyAlert[]; water_analysis?: unknown }
export type ScreenPondHistoryChannels = ScreenPondFrame & { unit_id:string; retrieved_at:string; time_from:string; time_to:string; items:PlatformChannel[]; complete:boolean; read_only:true; module_status:'OK'|'NO_DATA'|'FORBIDDEN'|'DISABLED'|'NOT_PUBLISHED'|'UPDATING' }
export type ScreenPondCritical = ScreenPondFrame & { items: PondAlert[]; has_more: boolean; excluded_unit_id: string | null; module_status: 'OK'|'NO_DATA'|'FORBIDDEN'|'DISABLED' }
export type ScreenPondIdentity = {point_id:string;gateway_id:string;channel_id:string;metric_code:number;output_unit:string;unregistered_source:boolean;physical_asset_id?:string;asset_id?:string}
export type ScreenPondSeries = ScreenPondFrame & { unit_id: string; requested_identity:Omit<ScreenPondIdentity,'physical_asset_id'|'asset_id'>&{physical_asset_id:string|null;asset_id:string|null}; items: Row[]; aggregation_method: 'LAST_OBSERVATION_PER_BUCKET'; sampling: 'LAST_OBSERVATION_PER_BUCKET'; aggregated: false; module_status:'OK'|'NO_DATA'|'FORBIDDEN'|'DISABLED'|'NOT_PUBLISHED'|'UPDATING' }
const channelId = (value:unknown) => typeof value==='string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(value)
const row = (value: unknown): value is Row => !!value && typeof value === 'object' && !Array.isArray(value)
const integer = (value: unknown) => Number.isSafeInteger(value) && Number(value) >= 0
const instant = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value))
const invalid = (): never => { throw new Error('SCREEN_POND_RESPONSE_INVALID') }
export function screenPondFrame(value: unknown, station: string, expected?: ScreenPondFrame): ScreenPondFrame {
 if (!row(value) || ![value.viewer_id,value.organization_id,value.station_id,value.revision_id].every(screenPondUuid) || value.station_id !== station || !integer(value.membership_version) || !instant(value.scope_checked_at) || typeof value.scope_fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(value.scope_fingerprint)) return invalid()
 if (typeof value.data_truth!=='string' || typeof value.source_type!=='string' || value.test_only!==(value.data_truth==='TEST_ONLY') || value.synthetic_observations_allowed!==(value.data_truth==='TEST_ONLY'&&value.source_type==='TEST_GENERATOR') || typeof value.truth_label!=='string' || value.synthetic_observations_allowed && value.truth_label!=='本地合成数据，不代表现场测量') return invalid()
 const frame = value as ScreenPondFrame
 if (expected && ['viewer_id','organization_id','station_id','revision_id','membership_version','scope_fingerprint','data_truth','source_type','test_only','synthetic_observations_allowed','truth_label'].some(key => frame[key as keyof ScreenPondFrame] !== expected[key as keyof ScreenPondFrame])) throw new Error('SCREEN_POND_SCOPE_CHANGED')
 return frame
}
const option = (value: unknown): value is ScreenPondOption => row(value) && screenPondUuid(value.unit_id) && (value.code === null || typeof value.code === 'string') && typeof value.name === 'string' && (value.unit_type === undefined || value.unit_type === 'POND' || value.unit_type === 'FIELD') && (value.has_cameras === undefined || typeof value.has_cameras === 'boolean')
function historyChannel(item: unknown) {
 return row(item) && [item.gateway_id,item.point_id].every(screenPondUuid) && channelId(item.channel_id) && Number.isInteger(item.metric_code) && typeof item.name==='string' && typeof item.unit==='string' && (item.physical_asset_id===null||screenPondUuid(item.physical_asset_id)) && (item.asset_id==null||typeof item.asset_id==='string')
}
export function parseScreenPondHistoryChannels(value:unknown,expected:ScreenPondFrame,unit:string,window:{start:string;end:string}) : ScreenPondHistoryChannels {
 screenPondFrame(value,expected.station_id,expected)
 const data=value as Row
 if(data.unit_id!==unit || !instant(data.retrieved_at) || !instant(data.time_from) || !instant(data.time_to) ||
  Date.parse(String(data.time_from))!==Date.parse(window.start) || Date.parse(String(data.time_to))!==Date.parse(window.end) ||
  data.complete!==(data.module_status!=='UPDATING') || data.read_only!==true || !['OK','NO_DATA','FORBIDDEN','DISABLED','NOT_PUBLISHED','UPDATING'].includes(String(data.module_status)) ||
  !Array.isArray(data.items) || data.items.length>1000 || !data.items.every(historyChannel) ||
  data.module_status!=='OK'&&data.items.length>0 || data.module_status==='OK'&&data.items.length===0)return invalid()
 return value as ScreenPondHistoryChannels
}
function alerts(items: unknown): items is PondAlert[] { return Array.isArray(items) && items.length <= 200 && items.every(item => row(item) && screenPondUuid(item.alert_id) && screenPondUuid(item.unit_id) && screenPondUuid(item.station_id) && typeof item.base_name === 'string' && (item.pond_code === null || typeof item.pond_code === 'string') && typeof item.pond_name === 'string' && typeof item.alert_type === 'string' && typeof item.type_label === 'string' && ['WARNING','CRITICAL'].includes(String(item.severity)) && ['ACTIVE','RECOVERED','RETIRED'].includes(String(item.status)) && item.test_only === false && Number.isSafeInteger(item.notification_generation) && Number(item.notification_generation)>=0 && item.source_type !== 'TEST_GENERATOR' && instant(item.triggered_at)) }
export function parseScreenPondCatalog(value: unknown, station: string, organization?: string): ScreenPondCatalog {
 const frame=screenPondFrame(value,station); if (organization && frame.organization_id !== organization) return invalid()
 const data=value as Row
 if (!row(data.station) || data.station.station_id !== station || data.station.organization_id !== frame.organization_id || data.station.data_truth!==frame.data_truth || data.station.source_type!==frame.source_type || typeof data.station.station_name !== 'string' || !row(data.screen) || data.screen.station_id !== station || data.screen.organization_id !== frame.organization_id || data.screen.published_revision_id !== frame.revision_id || !row(data.revision) || data.revision.revision_id !== frame.revision_id || !row(data.config) || !Array.isArray(data.config.modules) || !data.config.modules.every(module=>typeof module==='string') || !Array.isArray(data.items) || !data.items.every(option) || data.complete !== true || data.total !== data.items.length || new Set(data.items.map(item=>item.unit_id)).size !== data.items.length) return invalid()
 return value as ScreenPondCatalog
}
export function parseScreenPondSnapshot(value: unknown, expected: ScreenPondFrame, unit: string): ScreenPondSnapshot {
 screenPondFrame(value,expected.station_id,expected); const data=value as Row
 if (data.unit_id !== unit || !option(data.unit) || data.unit.unit_id !== unit || !instant(data.retrieved_at) || !row(data.module_status) || !Object.values(data.module_status).every(value=>typeof value==='string') || !row(data.summary) || !Array.isArray(data.observations) || !data.observations.every(item=>row(item) && item.organization_id===expected.organization_id && item.station_id===expected.station_id && item.unit_id===unit && screenPondUuid(item.point_id) && screenPondUuid(item.gateway_id) && channelId(item.channel_id) && Number.isInteger(item.metric_code) && instant(item.observed_at) && (item.source_type !== 'TEST_GENERATOR' || expected.synthetic_observations_allowed) && item.test_only === expected.test_only && item.control_eligible===false) || !Array.isArray(data.channels) || !data.channels.every(item=>row(item) && [item.gateway_id,item.point_id].every(screenPondUuid) && channelId(item.channel_id) && Number.isInteger(item.metric_code) && typeof item.name==='string' && typeof item.unit==='string') || !Array.isArray(data.history_channels) || !data.history_channels.every(historyChannel) || !Array.isArray(data.metrics) || !data.metrics.every(item=>row(item) && Number.isInteger(item.code) && typeof item.name==='string' && typeof item.unit==='string') || !Array.isArray(data.devices) || !data.devices.every(item=>row(item) && ['GATEWAY','SENSOR'].includes(String(item.kind)) && typeof item.equipment_id==='string' && item.equipment_id.trim().length>0 && screenPondUuid(item.gateway_id) && typeof item.name==='string' && item.online_status==='UNKNOWN' && item.last_seen_at===null)) return invalid()
 if (data.alert_page !== null) { const page=data.alert_page; if (!row(page) || !alerts(page.items) || page.items.some(item=>item.station_id!==expected.station_id || item.unit_id!==unit || item.status!=='ACTIVE') || !row(page.health) || !['RUNNING','NOT_STARTED','STALE'].includes(String(page.health.evaluation_state)) || !['monitored_units','units_without_sensors','stale_units','rule_count'].every(key=>integer((page.health as Row)[key])) || typeof page.has_more!=='boolean') return invalid() }
 if (!alerts(data.alerts) || data.alerts.some(item=>item.station_id!==expected.station_id || item.unit_id!==unit || item.status!=='ACTIVE')) return invalid()
 const proof=(item:unknown):item is LegacyProof&Row=>row(item)&&item.unit_id===unit&&item.attribution_basis==='LEGACY_CONFIRMED'&&item.historical_only===true&&item.read_only===true&&item.control_eligible===false
 if(!Array.isArray(data.inspections)||data.inspections.length>5000||!data.inspections.every(item=>proof(item)&&screenPondUuid(item.inspection_id)&&screenPondUuid(item.batch_id)&&['PASS','FAIL','INCONCLUSIVE'].includes(String(item.status))&&instant(item.finalized_at)&&typeof item.source_type==='string')||!Array.isArray(data.advice)||data.advice.length>5000||!data.advice.every(item=>proof(item)&&screenPondUuid(item.advice_id)&&typeof item.title==='string'&&typeof item.content==='string'&&typeof item.severity==='string'&&(item.valid_until===null||instant(item.valid_until)))||!Array.isArray(data.legacy_observations)||data.legacy_observations.length>10000||!data.legacy_observations.every(item=>proof(item)&&screenPondUuid(item.event_id)&&screenPondUuid(item.gateway_id)&&(item.sensor_id===null||typeof item.sensor_id==='string')&&Number.isInteger(item.metric_code)&&typeof item.value_text==='string'&&(item.unit===null||typeof item.unit==='string')&&instant(item.observed_at)&&(item.received_at===null||instant(item.received_at))&&typeof item.source_type==='string'&&(item.source_type!=='TEST_GENERATOR'||expected.synthetic_observations_allowed)&&typeof item.quality==='string'&&item.station_id===expected.station_id&&item.organization_id===expected.organization_id&&screenPondUuid(item.manifest_id)&&item.test_only===expected.test_only))return invalid()
 const historicalStatus=data.module_status.legacy_alerts
 if(!['OK','NO_DATA','FORBIDDEN','DISABLED','NEEDS_REVIEW','UNAVAILABLE'].includes(String(historicalStatus))||!Array.isArray(data.legacy_alerts)||data.legacy_alerts.length>5000||!data.legacy_alerts.every(item=>
  proof(item)&&screenPondUuid(item.alert_id)&&item.organization_id===expected.organization_id&&item.station_id===expected.station_id&&
  ['OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'].includes(String(item.original_status))&&
  ['INFO','WARNING','LOW','MEDIUM','HIGH','CRITICAL'].includes(String(item.severity))&&
  ['alert_type','title','message'].every(key=>typeof item[key]==='string')&&
  (item.metric_code===null||Number.isInteger(item.metric_code))&&(item.source_type===null||typeof item.source_type==='string')&&
  ['triggered_at','cutoff_at','archived_at'].every(key=>instant(item[key]))&&
  ['original_acknowledged_at','original_resolved_at','original_suppressed_at'].every(key=>item[key]===null||instant(item[key]))&&
  screenPondUuid(item.manifest_id)&&typeof item.manifest_hash==='string'&&/^[a-f0-9]{64}$/.test(item.manifest_hash)&&
  item.notification_eligible===false&&item.evaluation_state==='PENDING_NEW_OBSERVATION'
 )||new Set(data.legacy_alerts.map(item=>item.alert_id)).size!==data.legacy_alerts.length||
 historicalStatus==='OK'&&!data.legacy_alerts.length||!['OK','NEEDS_REVIEW'].includes(String(historicalStatus))&&data.legacy_alerts.length)return invalid()
 return value as ScreenPondSnapshot
}
export function parseScreenPondCritical(value: unknown, expected: ScreenPondFrame & {items?:ScreenPondOption[]}, excluded: string): ScreenPondCritical {
 screenPondFrame(value,expected.station_id,expected); const data=value as Row
 if (data.excluded_unit_id !== (excluded || null) || !['OK','NO_DATA','FORBIDDEN','DISABLED'].includes(String(data.module_status)) || !alerts(data.items) || data.items.some(item=>item.station_id!==expected.station_id || item.unit_id===excluded || expected.items && !expected.items.some(unit=>unit.unit_id===item.unit_id) || item.status!=='ACTIVE' || item.severity!=='CRITICAL') || typeof data.has_more!=='boolean' || (!['OK','NO_DATA'].includes(String(data.module_status)) && data.items.length)) return invalid()
 return value as ScreenPondCritical
}
export function parseScreenPondSeries(value: unknown, expected: ScreenPondFrame, unit: string, identity: ScreenPondIdentity): ScreenPondSeries {
 screenPondFrame(value,expected.station_id,expected); const data=value as Row
 if(typeof identity.unregistered_source!=='boolean'||identity.unregistered_source&&identity.physical_asset_id!==undefined||!identity.unregistered_source&&!screenPondUuid(identity.physical_asset_id))return invalid()
 const requested=data.requested_identity
 if (!row(requested)||requested.point_id!==identity.point_id||requested.gateway_id!==identity.gateway_id||requested.channel_id!==identity.channel_id||requested.metric_code!==identity.metric_code||requested.physical_asset_id!==(identity.physical_asset_id??null)||requested.asset_id!==(identity.asset_id??null)||requested.output_unit!==identity.output_unit||requested.unregistered_source!==identity.unregistered_source) return invalid()
 if (data.unit_id!==unit || data.aggregation_method!=='LAST_OBSERVATION_PER_BUCKET' || data.sampling!=='LAST_OBSERVATION_PER_BUCKET' || data.aggregated!==false || !['OK','NO_DATA','FORBIDDEN','DISABLED','NOT_PUBLISHED','UPDATING'].includes(String(data.module_status)) || (data.module_status==='UPDATING'?(data.complete!==false||!Array.isArray(data.items)||data.items.length!==0):data.complete!==undefined&&data.complete!==true) || !Array.isArray(data.items) || data.items.length>96 || !data.items.every(item=>row(item) && item.organization_id===expected.organization_id && item.station_id===expected.station_id && item.unit_id===unit && item.point_id===identity.point_id && item.gateway_id===identity.gateway_id && item.channel_id===identity.channel_id && item.metric_code===identity.metric_code && item.physical_asset_id===(identity.unregistered_source?null:identity.physical_asset_id) && item.asset_id===(identity.asset_id??null) && item.unit===identity.output_unit && instant(item.observed_at) && (item.source_type!=='TEST_GENERATOR'||expected.synthetic_observations_allowed) && item.test_only===expected.test_only && item.control_eligible===false)) return invalid()
 return value as ScreenPondSeries
}

export function screenPondSeriesKey(value:Record<string,unknown>) { return JSON.stringify([value.gateway_id,value.channel_id,value.point_id,value.metric_code,value.physical_asset_id??null,value.asset_id??null,value.unit??'']) }

// 地块画面点气象格子看走势（2026-12-19）：/ponds/{unit}/weather-series 的回包
export type ScreenFieldWeatherSeries = ScreenPondFrame & { unit_id:string; item:string; unit:string|null; items:Row[]; aggregated:false; sampling:'LAST_OBSERVATION_PER_BUCKET'|'RAIN_PER_BUCKET'; module_status:'OK'|'NO_DATA'|'FORBIDDEN'|'DISABLED'|'NOT_PUBLISHED' }
export function parseScreenFieldWeatherSeries(value:unknown,expected:ScreenPondFrame,unit:string,item:string):ScreenFieldWeatherSeries{
 screenPondFrame(value,expected.station_id,expected); const data=value as Row
 if(data.unit_id!==unit||data.item!==item||data.aggregated!==false||!['LAST_OBSERVATION_PER_BUCKET','RAIN_PER_BUCKET'].includes(String(data.sampling))||!['OK','NO_DATA','FORBIDDEN','DISABLED','NOT_PUBLISHED'].includes(String(data.module_status))||!Array.isArray(data.items))return invalid()
 if((data.items as unknown[]).some(entry=>!row(entry)||typeof entry.observed_at!=='string'||!Number.isFinite(Date.parse(entry.observed_at))||typeof entry.value!=='string'))return invalid()
 if(data.module_status==='OK'&&!(data.items as unknown[]).length||data.module_status!=='OK'&&(data.items as unknown[]).length)return invalid()
 return value as ScreenFieldWeatherSeries
}
