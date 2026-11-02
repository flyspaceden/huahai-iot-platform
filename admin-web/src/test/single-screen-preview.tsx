// 仅本地布局演示；所有接口均由夹具拦截，不读取或写入真实基地。
import { createRoot } from 'react-dom/client'
import { useState } from 'react'
import CommandScreen, { type CommandConfig } from '../CommandScreen'
import { adminApi } from '../api'
import type { WaterSnapshot } from '../WaterMonitor'
import adviceFixtures from './aeration-fixtures.json'
import { validAerationAdvice } from '../AerationAdviceCard'
import '../styles.css'
import '../screens.css'

if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
const params = new URLSearchParams(location.search)
const scenario = params.get('case') ?? 'critical'
const scope = params.get('scope') === 'base' ? 'base' : params.get('scope') === 'company' ? 'company' : 'platform'
const id = adviceFixtures.high.station_id
const stations = [
  {station_id:id,station_name:'阳江永兴水产 · 演示',province:'广东省',city:'阳江市',latitude:21.68,longitude:111.96,source_type:'DEVICE',data_truth:'TEST_ONLY',slug:'demo-yongxing',published_revision_id:'local-demo'},
  {station_id:'demo-maoming',station_name:'茂名水产基地 · 演示',province:'广东省',city:'茂名市',latitude:21.48,longitude:111.02,source_type:'DEVICE',data_truth:'TEST_ONLY',slug:'demo-maoming',published_revision_id:'local-demo'},
  {station_id:'demo-hunan',station_name:'湖南水产基地 · 演示',province:'湖南省',city:'长沙市',latitude:28.18,longitude:113.04,source_type:'DEVICE',data_truth:'TEST_ONLY',slug:'demo-hunan',published_revision_id:'local-demo'},
  {station_id:'demo-fujian',station_name:'福建水产基地 · 演示',province:'福建省',city:'漳州市',latitude:24.4,longitude:117.65,source_type:'DEVICE',data_truth:'TEST_ONLY',slug:'demo-fujian',published_revision_id:'local-demo'},
]
const metrics = [{code:41201,name:'水温',unit:'℃'},{code:41206,name:'溶解氧',unit:'mg/L'},{code:41202,name:'水体 pH',unit:''},{code:41204,name:'电导率',unit:'μS/cm'},{code:41207,name:'氨氮',unit:'mg/L'},{code:41208,name:'亚硝酸盐',unit:'mg/L'}]
const channels = metrics.map(metric => ({gateway_id:'demo-gateway',channel_id:'demo-' + metric.code,point_id:'demo-pond',point_name:'1号塘 · 演示',name:metric.name,metric_code:metric.code,unit:metric.unit}))
function forecast() {
  const value = structuredClone(scenario === 'normal' ? adviceFixtures.high : adviceFixtures.low)
  const shift = Date.now() - Date.parse(value.generated_at)
  const move = (time: string) => new Date(Date.parse(time) + shift).toISOString()
  value.generated_at = move(value.generated_at); value.valid_until = move(value.valid_until)
  value.horizon_end_at = move(value.horizon_end_at); value.switch_at = move(value.switch_at); value.review_at = move(value.review_at)
  value.schedule = value.schedule.map(row => ({...row,start_at:move(row.start_at),end_at:move(row.end_at)}))
  value.baseline_schedule = value.baseline_schedule.map(row => ({...row,start_at:move(row.start_at),end_at:move(row.end_at)}))
  value.evidence.observed_at = value.generated_at
  value.evidence.do_mg_l = scenario === 'normal' ? 6.8 : 4.8
  if (!validAerationAdvice(value, id)) throw new Error('本地增氧预测夹具无效')
  return value
}
function waterSnapshot(stationId: string): WaterSnapshot {
  const time = new Date().toISOString()
  return {station_id:stationId,source_type:'DEVICE',data_truth:'FIELD_UNVERIFIED',purpose:'COMMISSIONING',version:1,state_version:1,config:{enabled:true,unit_name:'本地演示水体',note:'TEST_ONLY',rules:[]},candidates:[],events:Array.from({length:6},(_,index)=>({id:'demo-event-'+index,key:'demo-'+index,kind:'quality',label:'演示环境记录'+index,detail:'演示记录：核对采样时间与现场复测。',status:index<4?'OPEN':'RESOLVED',first_seen_at:time,resolved_at:index<4?undefined:time,context:'演示完整复核依据。'.repeat(120)})),checked_at:time,evaluation_mode:'ON_REFRESH',poll_seconds:15,
    aeration_advice:stationId === id ? forecast() : null,
    metrics:metrics.slice(0,4).map((metric,index)=>({key:'demo-'+metric.code,label:metric.name,unit:metric.unit,value:[28.6,4.8,7.62,1260][index],observed_at:time,quality:'SUSPECT',calibration_state:'UNVERIFIED',status:scenario === 'normal' ? 'normal' : index===1?'pending':'quality',detail:'演示读数，请核对探头并复测水样。',point_name:'1号塘 · 演示',channel_id:'demo-'+metric.code,rule:{metric_code:metric.code,channel_id:'demo-'+metric.code,minimum:metric.code===41206?5:null,maximum:null,duration_seconds:60,recovery_seconds:60,freshness_seconds:120,max_gap_seconds:90,min_samples:2,hysteresis:0.1},history:[{at:time,value:[28.6,4.8,7.62,1260][index],quality:'SUSPECT',gap_before:false}]})),
  }
}
Object.assign(adminApi, {mode:'api',read:async (path: string) => {
  const url = new URL(path, location.origin)
  if (url.pathname === '/water-monitor') {
    await new Promise(resolve => setTimeout(resolve, 280))
    if (scenario === 'error') throw new Error('模拟读取失败，请稍后重试')
    return waterSnapshot(url.searchParams.get('station_id')!)
  }
  if (path.includes('remote-sensing')) return {items:[],jobs:[]}
  if (path.includes('/series?')) {
    const start = Date.parse(url.searchParams.get('time_from')!)
    return {revision_id:'local-demo',aggregated:true,sample_count:288,items:Array.from({length:48},(_,index)=>({time_from_ms:start+index*450000,time_to_ms:start+(index+1)*450000,value:6.8+Math.sin(index/5)*0.5,quality:'SUSPECT'}))}
  }
  throw new Error('本地 Demo 未提供此接口：' + url.pathname)
}})

function Preview() {
  const [selectedId, setSelectedId] = useState(id)
  const station = stations.find(item => item.station_id === selectedId)!
  const config: CommandConfig = {title:'华海AI水产指挥大屏',company_name:'华海农科',modules:['metrics','trends','devices','alerts','inspections'],refresh_seconds:30,trend_hours:6}
  const observations = channels.map((channel,index) => ({...channel,value:[28.6,scenario === 'normal' ? 6.8 : 4.8,7.62,1260,0.08,0.03][index],quality:'SUSPECT',source_type:'TEST_GENERATOR',observed_at:new Date().toISOString()}))
  const alerts = scenario === 'normal' ? [] : [{alert_id:'demo-1',title:'2号塘 · 溶氧持续偏低',message:'演示事件：溶氧低于参考范围，需现场复核并记录处置。',severity:'HIGH',status:'OPEN'},{alert_id:'demo-2',title:'3号塘 · 探头通信中断',message:'演示事件：最近采样未更新，请检查供电与链路。',severity:'WARNING',status:'OPEN'}]
  return <div className="screens-shell"><CommandScreen scope={scope} title="华海AI水产指挥大屏" stations={scope === 'base' ? [station] : stations} selectedId={selectedId} onSelect={setSelectedId} config={config}
    navigation={<><strong style={{color:'var(--pc-amber)'}}>本地布局 Demo · 全部为模拟数据</strong><label>演示场景<select aria-label="演示场景" value={scenario} onChange={event => {params.set('case',event.target.value);location.search=params.toString()}}><option value="critical">预警与待复核</option><option value="normal">无待处置记录</option><option value="error">读取异常</option></select></label></>}
    data={{slug:station.slug,boot:{revision:{revision_id:'local-demo',config}},metrics,channels,snapshot:{retrieved_at:new Date().toISOString(),module_status:{metrics:'OK',alerts:scenario==='error'?'UNAVAILABLE':'OK',inspections:'OK'},observations,alerts,devices:[{gateway_id:'demo-gateway',gateway_code:'演示网关',online_status:'ONLINE',last_seen_at:new Date().toISOString()}],inspections:[]}}}
    stats={<div className="command-kpis">{[['授权基地',scope === 'base' ? '1' : '4'],['演示网关','4'],['传感器通道','24'],['当前基地读数','6'],['待处置告警',String(alerts.length)]].map(([label,value])=><article key={label}><span>{label}</span><strong>{value}</strong></article>)}</div>}
    footer={<><span>本地布局 Demo · 模拟基地与点位 · 不连接现场设备</span><span>地图可拖动缩放 · 点击入口查看详情</span></>}/></div>
}
createRoot(document.getElementById('root')!).render(<Preview/>)
