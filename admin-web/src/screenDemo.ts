import type { CommandData } from './CommandScreen'
import type { MappedStation } from './ScreenMap'
import type { PlatformMetric } from './PlatformTelemetry'

type Example = PlatformMetric & { value: number; swing: number; point: string }
const air: Example[] = [
  { code: 41101, name: '空气温度', unit: '℃', value: 27.8, swing: 2, point: '环境演示测点' },
  { code: 41102, name: '空气湿度', unit: '%', value: 68, swing: 7, point: '环境演示测点' },
  { code: 41107, name: '二氧化碳', unit: 'ppm', value: 620, swing: 90, point: '环境演示测点' },
]
const soil: Example[] = [
  { code: 41301, name: '土壤温度', unit: '℃', value: 25.6, swing: 1.3, point: '种植演示测点' },
  { code: 41302, name: '土壤湿度', unit: '%VWC', value: 42, swing: 4, point: '种植演示测点' },
  { code: 41303, name: '土壤电导率', unit: 'mS/cm', value: .65, swing: .06, point: '种植演示测点' },
  { code: 41304, name: '土壤pH', unit: '', value: 6.6, swing: .12, point: '种植演示测点' },
]
const water: Example[] = [
  { code: 41201, name: '水温', unit: '℃', value: 26.4, swing: 1.1, point: '水体演示测点' },
  { code: 41202, name: '水体pH', unit: '', value: 7.6, swing: .16, point: '水体演示测点' },
  { code: 41206, name: '溶解氧', unit: 'mg/L', value: 6.8, swing: .6, point: '水体演示测点' },
  { code: 41207, name: '氨氮', unit: 'mg/L', value: .12, swing: .02, point: '水体演示测点' },
]
export type ScreenDemo = CommandData & { demo: true }
// Presentation-only examples. Never persist these as telemetry or issue device commands.
export function buildScreenDemo(station: MappedStation, now = Date.now()): ScreenDemo {
  const type = station.station_type
  const examples = type === 'AQUACULTURE' ? water : type === 'LIVESTOCK' || type === 'POULTRY' ? air : type === 'CROP' ? [...soil, ...air.slice(0,2)] : [...soil.slice(0,2), ...water.slice(0,3), ...air.slice(0,2)]
  const seed = [...station.station_id].reduce((sum,c)=>sum+c.charCodeAt(0),0)
  const gateway = 'demo:' + station.station_id
  const channels = examples.map(example=>({ gateway_id: gateway, channel_id: 'demo:' + example.code, metric_code: example.code, name: example.name, unit: example.unit, point_id: example.point, point_name: station.station_name + ' · ' + example.point }))
  const observations = examples.map((example,index)=>({
    station_id: station.station_id, gateway_id: gateway, channel_id: channels[index].channel_id,
    point_name: channels[index].point_name, metric_code: example.code, unit: example.unit,
    value: demoValue(example, seed, now), observed_at: new Date(now).toISOString(),
    source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', quality: 'SUSPECT', field_verified: false,
  }))
  return { demo: true, slug: station.slug ?? station.station_id,
    boot: { revision: { revision_id: 'presentation-demo-v1', config: { modules: ['metrics','trends'], trend_hours: 6 } } },
    snapshot: { observations, alerts: [], advice: [], inspections: [], retrieved_at: new Date(now).toISOString(), truth_label: 'DEMO 演示数据 · 非现场采样', module_status: { metrics:'AVAILABLE', alerts:'DISABLED', advice:'DISABLED', inspections:'DISABLED' } },
    metrics: examples.map(({code,name,unit})=>({code,name,unit})), channels,
  }
}
function demoValue(example: Example, seed: number, time: number) {
  return Number((example.value + example.swing * Math.sin(time/3600000 + seed*.1 + example.code*.01)).toFixed(example.swing < .1 ? 3 : 2))
}
export function demoSeries(stationId: string, code: number, hours: number, now = Date.now()) {
  const example = [...air,...soil,...water].find(item=>item.code===code)
  if (!example) return []
  const seed = [...stationId].reduce((sum,c)=>sum+c.charCodeAt(0),0)
  return Array.from({length:49},(_,index)=>{
    const time = now - hours*3600000*(48-index)/48
    return { value:demoValue(example,seed,time), observed_at:new Date(time).toISOString(), source_type:'TEST_GENERATOR', quality:'SUSPECT', data_truth:'TEST_ONLY' }
  })
}

// Unpublished bases may already have ingested data while their publish job is pending.
// These rows are served by the existing station-scoped telemetry endpoint, not generated.
export function unpublishedTelemetry(station: MappedStation, rows: Record<string, unknown>[]): CommandData {
  const definitions: PlatformMetric[] = [...air,...soil,...water,{code:41204,name:'水体电导率',unit:'μS/cm'},{code:41105,name:'光照强度',unit:'lux'},{code:41108,name:'氨气',unit:'ppm'}]
  const observations: Record<string, unknown>[] = rows.map(row=>{
    const original = row.original as Record<string, unknown>
    const overlay = row.effective_overlay as Record<string, unknown> | undefined
    return { ...row, value:overlay?.display_value ?? original.value_text, source_type:original.source_type,
      quality:overlay?.quality ?? original.quality, invalidated:overlay?.invalidated ?? false,
      field_verified:original.field_verified, unit:row.unit ?? definitions.find(item=>item.code===Number(row.metric_code))?.unit ?? '' }
  })
  const metrics = [...new Map(observations.map(row=>{
    const code=Number(row.metric_code), known=definitions.find(item=>item.code===code)
    return [code,{ code, name:String(row.metric_name ?? known?.name ?? code), unit:String(row.unit ?? '') }]
  })).values()]
  return { slug:station.slug ?? station.station_id,
    boot:{ revision:{ revision_id:'unpublished-collected',config:{modules:['metrics']} } },
    snapshot:{observations,retrieved_at:new Date().toISOString(),truth_label:observations.length?'已采集数据 · 独立大屏待发布':'尚无已采集数据 · 独立大屏待发布',module_status:{metrics:observations.length?'AVAILABLE':'NO_DATA',alerts:'DISABLED',advice:'DISABLED',inspections:'DISABLED'}},
    metrics, channels:observations.flatMap(row=>row.channel_id?[{ gateway_id:String(row.gateway_id),channel_id:String(row.channel_id),metric_code:Number(row.metric_code),name:metrics.find(metric=>metric.code===Number(row.metric_code))?.name,unit:String(row.unit??''),point_name:typeof row.point_name==='string'?row.point_name:station.station_name+' · 已采集测点' }]:[]),
  }
}
