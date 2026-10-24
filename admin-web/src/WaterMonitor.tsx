import { usePermissionCheck } from './PermissionContext'
import { operationAllowed } from './functionPermissions'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import './disease-workbench.css'
import type { KnowledgeAssessment } from './PathogenKnowledge'
import { channelIdentity, type ChannelIdentity } from './channelIdentity'
import type { AerationAdvice } from './AerationAdviceCard'

type Binding = ChannelIdentity & { gateway_id: string; channel_id: string; metric_code: number; unit: string; point_name?: string; config_revision: number; binding_revision: number }
export type WaterRule = {metric_code:number;channel_id:string;minimum:number|null;maximum:number|null;duration_seconds:number;recovery_seconds:number;freshness_seconds:number;max_gap_seconds:number;min_samples:number;hysteresis:number;binding?:Binding}
type Config = {enabled:boolean;unit_name:string;note:string;rules:WaterRule[]}
type Metric = ChannelIdentity & {key:string;label:string;unit:string;value:number|null;observed_at:string|null;quality:string;calibration_state:string;status:string;detail:string;rule:WaterRule;point_name?:string;history:{at:string;value:number;quality:string;gap_before:boolean}[]}
export type WaterSnapshot = {aeration_advice?:AerationAdvice|null;knowledge_assessment?:KnowledgeAssessment;station_id:string;source_type:'DEVICE';data_truth:'FIELD_UNVERIFIED';purpose:'COMMISSIONING';version:number;state_version:number;config:Config|null;candidates:Binding[];metrics:Metric[];events:(ChannelIdentity & {id:string;key:string;kind:string;label:string;detail:string;context?:string;status:string;first_seen_at:string;resolved_at?:string})[];checked_at:string;evaluation_mode:'ON_REFRESH';poll_seconds:number}
const names:Record<number,string>={41201:'水温',41206:'溶解氧',41202:'水体pH',41204:'水体EC',41207:'氨氮',41208:'亚硝酸盐',41209:'蓝绿藻浓度'}
const statuses:Record<string,string>={normal:'未触发联调阈值',pending:'越界待确认',breach:'持续越界',recovering:'恢复观察',quality:'数据待核对',stale:'数据过期',unconfigured:'未配置阈值',disabled:'已暂停',waiting:'等待新样本'}
const time=(at?:string|null)=>at?new Date(at).toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}):'—'
export function verifyWaterSnapshot(v:WaterSnapshot,stationId:string):WaterSnapshot {
  if(!v||v.station_id!==stationId||v.source_type!=='DEVICE'||v.data_truth!=='FIELD_UNVERIFIED'||v.purpose!=='COMMISSIONING'||v.evaluation_mode!=='ON_REFRESH'||!Number.isInteger(v.version)||!Array.isArray(v.candidates)||!Array.isArray(v.metrics)||!Array.isArray(v.events)||v.metrics.some(m=>!names[m.rule?.metric_code]||!Array.isArray(m.history)||(m.value!==null&&(!Number.isFinite(m.value)||typeof m.value!=='number'))))throw new Error('真实水体数据来源、范围或格式无效')
  const a = v.knowledge_assessment
  if (a && (a.mode !== 'ENVIRONMENT_REFERENCE' || a.evaluation_mode !== 'ON_REFRESH'
    || typeof a.knowledge_version !== 'string' || !['insufficient', 'review'].includes(a.status)
    || !Number.isFinite(Date.parse(a.checked_at)) || typeof a.summary !== 'string'
    || !Array.isArray(a.gaps) || a.gaps.some(x => typeof x !== 'string')
    || !Array.isArray(a.actions) || a.actions.some(x => typeof x !== 'string')
    || !Array.isArray(a.findings) || a.findings.some(f => !f || typeof f.title !== 'string'
      || typeof f.detail !== 'string' || typeof f.point_id !== 'string' || typeof f.point_name !== 'string'
      || !Array.isArray(f.pathogen_ids) || f.pathogen_ids.some(id => typeof id !== 'string')
      || !Array.isArray(f.evidence) || f.evidence.some(e => !e || typeof e.value !== 'number'
        || !Number.isFinite(e.value) || !Number.isFinite(Date.parse(e.observed_at))
        || e.point_id !== f.point_id || typeof e.channel_id !== 'string')))) {
    throw new Error('知识库分析格式或证据范围无效')
  }
  return v
}
export function useWaterMonitor(stationId?:string,enabled=true,surface:'backend'|'screen'='backend'){
  const [snapshot,setSnapshot]=useState<WaterSnapshot|null>(null),[error,setError]=useState(''),[reload,setReload]=useState(0)
  useEffect(()=>{let active=true;setSnapshot(null);setError('');if(!enabled||!stationId||adminApi.mode!=='api')return
    let loading=false
    const read=async()=>{if(loading||document.hidden)return;loading=true;try{const next=verifyWaterSnapshot(await adminApi.read<WaterSnapshot>((surface==='screen'?'/screen-overview/water-monitor':'/water-monitor')+'?station_id='+encodeURIComponent(stationId)),stationId);if(active){setSnapshot(next);setError('')}}catch(e){if(active){setError(e instanceof Error?e.message:'真实水体读取失败')}}finally{loading=false}}
    void read();const timer=setInterval(()=>void read(),15000);return()=>{active=false;clearInterval(timer)}
  },[stationId,enabled,surface,reload]);return {snapshot,error,refresh:()=>setReload(x=>x+1)}
}

function RealChart({metric}:{metric?:Metric}){
  const rows=metric?.history??[],values=rows.map(r=>r.value),low=Math.min(0,...values),high=Math.max(1,...values,metric?.rule.maximum??0,metric?.rule.minimum??0)*1.1
  const width=680,height=180,left=45,right=15,top=15,bottom=30
  const start=rows.length?Date.parse(rows[0].at):0,end=rows.length?Date.parse(rows[rows.length-1].at):1
  const x=(at:string)=>left+(Date.parse(at)-start)/Math.max(1,end-start)*(width-left-right)
  const y=(v:number)=>top+(high-v)/(high-low)*(height-top-bottom)
  const segments:string[]=[];let points:string[]=[]
  for(const r of rows){if(r.gap_before&&points.length){segments.push(points.join(' '));points=[]}points.push(x(r.at)+','+y(r.value))}if(points.length)segments.push(points.join(' '))
  return <section className="trace-section"><div className="section-heading"><div><h2>真实采样曲线 · {metric?.label??'待选择'}</h2>{metric&&<p className="section-caption">{channelIdentity(metric)}</p>}<p className="section-caption">实际采样时间 · 待标定原始读数 · 中断不补值</p></div><span>{rows.length} 个独立样本</span></div><div className="chart-wrap">{rows.length?<svg role="img" aria-label="真实水体采样曲线" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none"><line x1={left} x2={width-right} y1={y(low)} y2={y(low)} stroke="var(--line)"/><text x="0" y={top+10}>{high.toFixed(1)}</text><text x="0" y={y(low)}>{low.toFixed(1)}</text>{[metric?.rule.minimum,metric?.rule.maximum].filter((v):v is number=>typeof v==='number').map((v,i)=><g key={i}><line x1={left} x2={width-right} y1={y(v)} y2={y(v)} stroke="var(--amber)" strokeDasharray="5 5"/><text x={width-right} y={y(v)-4} textAnchor="end">{v}</text></g>)}{segments.map((p,i)=><polyline key={i} points={p} fill="none" stroke="var(--teal)" strokeWidth="2.8"/>)}{rows.length===1&&<circle cx={x(rows[0].at)} cy={y(rows[0].value)} r="3" fill="var(--teal)"/>}<text x={left} y={height-3}>{new Date(start).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})}</text><text x={width-right} y={height-3} textAnchor="end">{new Date(end).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})}</text></svg>:<p className="empty-copy">从本次联调规则启用后的真实样本开始记录。</p>}</div></section>
}

export function WaterRuleEditor({snapshot,stationId,saved}:{snapshot:WaterSnapshot;stationId:string;saved:()=>void}) {
  const initial = snapshot.config?.rules ?? []
  const [rules,setRules] = useState<WaterRule[]>(() => [
    ...initial.map(({binding:_,...rule}) => rule),
    ...snapshot.candidates.filter(c => names[c.metric_code] && !initial.some(r => r.channel_id === c.channel_id)).map(c => ({
      metric_code:c.metric_code,channel_id:c.channel_id,minimum:null,maximum:null,
      duration_seconds:60,recovery_seconds:60,freshness_seconds:120,max_gap_seconds:90,min_samples:2,hysteresis:0,
    })),
  ])
  const [selected,setSelected] = useState(() => new Set(initial.map(r => r.channel_id)))
  const [unit,setUnit] = useState(snapshot.config?.unit_name ?? '本基地水体监测')
  const [note,setNote] = useState(snapshot.config?.note ?? '真实探头联调；人工参考阈值，测量标定待核验')
  const [enabled,setEnabled] = useState(snapshot.config?.enabled ?? true)
  const [error,setError] = useState(''),[busy,setBusy] = useState(false),[uncertain,setUncertain] = useState(false)
  const pending=useRef<{body:Config;version:number;key:string}|null>(null),lock=useRef(false)
  const save=async(e:React.FormEvent)=>{e.preventDefault();if(lock.current)return
    if(!pending.current)pending.current={body:{enabled,unit_name:unit,note,rules:rules.filter(r=>selected.has(r.channel_id))},version:snapshot.version,key:crypto.randomUUID()}
    lock.current=true;setBusy(true);setError('')
    try{const p=pending.current;const result=await adminApi.mutate<{station_id:string;version:number}>('/water-monitor/'+encodeURIComponent(stationId)+'/configure','POST',p.body,{version:p.version,idempotencyKey:p.key});if(result.station_id!==stationId)throw new Error('规则响应基地不匹配');pending.current=null;setUncertain(false);saved()}
    catch(e){const code=e&&typeof e==='object'&&'reasonCode'in e?String(e.reasonCode):'';if(/INVALID|VALIDATION|VERSION|CONFLICT|FORBIDDEN|AUTH|SCOPE/.test(code)){pending.current=null;setUncertain(false)}else setUncertain(true);setError(e instanceof Error?e.message:'保存未完成，请核对后重试')}
    finally{lock.current=false;setBusy(false)}
  }
  const number=(i:number,key:keyof WaterRule,value:string)=>setRules(items=>items.map((r,j)=>j===i?{...r,[key]:value===''?null:Number(value)}:r))
  return <form className="water-rule-editor" onSubmit={e=>void save(e)}>
    <h3>真实探头联调规则</h3><p>每个物理通道独立监测。同一指标可选择多个探头，各自设置阈值；新通道不自动启用。未设阈值只检查数据是否新鲜，不作水质正常结论。</p>
    {error&&<p role="alert">{error}</p>}
    <fieldset disabled={busy||uncertain}>
      <label>联调单元<input value={unit} onChange={e=>setUnit(e.target.value)} required maxLength={100}/></label>
      <label>阈值依据与用途<input value={note} onChange={e=>setNote(e.target.value)} maxLength={1000}/></label>
      <label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>启用刷新评价</label>
      {rules.map((r,i)=>{
        const channel=snapshot.candidates.find(c=>c.channel_id===r.channel_id)
        const binding=channel ?? initial.find(c=>c.channel_id===r.channel_id)?.binding ?? {channel_id:r.channel_id}
        const identity=channelIdentity(binding)
        return <fieldset key={r.channel_id}><legend>{names[r.metric_code]} · {identity}</legend>
          <label><input type="checkbox" checked={selected.has(r.channel_id)} onChange={e=>setSelected(current=>{const next=new Set(current);if(e.target.checked)next.add(r.channel_id);else next.delete(r.channel_id);return next})}/>监测 {names[r.metric_code]} · {identity}</label>
          {!channel&&<p role="alert">此通道当前不可用；请取消选择并核对传感器配置。</p>}
          <fieldset disabled={!selected.has(r.channel_id)}>
            {([['minimum','下限（空为不设）'],['maximum','上限（空为不设）'],['duration_seconds','越界持续秒数'],['recovery_seconds','恢复持续秒数'],['freshness_seconds','读数过期秒数'],['max_gap_seconds','最大采样间隔秒数'],['min_samples','确认样本数'],['hysteresis','恢复余量']] as [keyof WaterRule,string][]).map(([key,label])=><label key={key}>{label}<input type="number" required={!['minimum','maximum'].includes(key)} step={['minimum','maximum','hysteresis'].includes(key)?'any':'1'} value={String(r[key]??'')} onChange={e=>number(i,key,e.target.value)}/></label>)}
          </fieldset>
        </fieldset>
      })}
    </fieldset>
    <p>已选择 {selected.size} / 16 路。氨氮、亚硝酸盐和蓝绿藻阈值需按实测单位、养殖对象及检测依据配置。</p>
    <button className="solid-button" disabled={busy||!selected.size||selected.size>16}>{busy?'正在保存…':uncertain?'按原内容重试':'保存联调规则'}</button>
  </form>
}

export default function WaterMonitorWorkbench({stationId,snapshot,error,refresh,roles}:{stationId:string;snapshot:WaterSnapshot|null;error:string;refresh:()=>void;roles?:string[]}){
  const [selected,setSelected]=useState(''),[editing,setEditing]=useState(false),[manager,setManager]=useState(roles?.some(r=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN'].includes(r))??false)
  useEffect(()=>{if(roles)return;let active=true;void adminApi.restoreSession().then(user=>{if(active)setManager(operationAllowed(user?.functionAccess, '/water-monitor/'+encodeURIComponent(stationId)+'/configure', 'POST', user?.roles.some(r=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN'].includes(r))??false))}).catch(()=>{});return()=>{active=false}},[roles,stationId])
  const permission = usePermissionCheck()
  const canConfigure = permission('/water-monitor/'+encodeURIComponent(stationId)+'/configure', 'POST', manager)
  const metrics=error?[]:snapshot?.metrics??[],events=snapshot?.events??[],open=events.filter(e=>e.status==='OPEN'),metric=metrics.find(m=>m.key===selected)??metrics[0]
  const bucket=snapshot?.config?.unit_name.includes('水桶')??false
  const severity=metrics.some(m=>m.status==='breach')?'breach':metrics.some(m=>['quality','stale','pending'].includes(m.status))?'insufficient':'normal'
  return <div className="disease-workbench water-monitor"><div className="app-shell"><header className="masthead"><div className="identity"><div className="brand-mark">华</div><div><strong>华海农科</strong><small>真实水体探头联调台</small></div></div><div className="simulation-label"><span className="dot"/>真实设备 · 环境联调</div></header><div className="body-layout"><aside className="control-shelf"><p className="shelf-title">实际观测指标</p><div className="sector-switch">{metrics.map(m=><button key={m.key} className={'sector-button '+(metric?.key===m.key?'active':'')} onClick={()=>setSelected(m.key)}>{m.label}<small>{channelIdentity(m)}</small></button>)}</div><div className="shelf-divider"/><p className="field-label">数据来源</p><p className="helper-copy">真实设备上报 · 测量待核验<br/>真实探头读数，测量标定待核验。EC 使用 μS/cm。</p><div className="shelf-divider"/><p className="field-label">联调评价</p><p className="helper-copy">大屏或后台页面打开时每15秒读取并评价。关闭页面后停止自动刷新；这一模式不发送短信或操作设备。</p><button className="outline-button" onClick={refresh}>刷新真实数据</button>{canConfigure&&<button className="solid-button" onClick={()=>setEditing(x=>!x)}>{editing?'收起规则编辑':'配置联调规则'}</button>}</aside><main className="workbench-main"><section className="overview-strip"><div><p className="overline">真实探头联调</p><h1>{snapshot?.config?.unit_name??'本基地水体环境预警'}</h1><p className="subcopy">本基地物理通道 · 环境参考规则</p></div><div className={'overview-state '+severity}><span className="status-label">当前处理</span><strong>{error?'读取失败':!snapshot?.config?'待配置联调规则':severity==='breach'?'读数持续越界':severity==='insufficient'?'样本或数据待复核':'联调观察'}</strong><span>{open.length} 条联调事件 · 检查（北京） {time(snapshot?.checked_at)}</span></div></section>{error&&<p className="error-banner" role="alert">{error}；无法读取时不会显示为正常。</p>}{editing&&canConfigure&&snapshot&&<WaterRuleEditor key={snapshot.version} snapshot={snapshot} stationId={stationId} saved={()=>{setEditing(false);refresh()}}/>}{snapshot&&!snapshot.config&&<p className="empty-copy">栏目已启用。接入本基地水体探头后自动加载初始规则；同一指标有多个测点时，请管理员选择监测通道。</p>}<section className="signal-section"><div className="section-heading"><h2>真实水体读数</h2><span>{metrics.length} 项通道</span></div><div className="metric-grid aquaculture">{metrics.map(m=><article key={m.key} className={'metric real-status-'+m.status}><small>{m.label}</small><strong>{m.value??'—'}</strong><span className="unit">{m.unit==='—'?'':m.unit}</span><small>{statuses[m.status]??m.status}</small><small>采样（北京） {time(m.observed_at)}</small><small>{channelIdentity(m)}</small><small>标定 {m.calibration_state==='VERIFIED'?'已核验':'待核验'}</small></article>)}</div></section><RealChart metric={metric}/><section className="rule-section"><div className="section-heading"><h2>联调参考规则</h2><span>自动初始规则或后台配置 · 不作标准符合性结论</span></div><div className="rule-list">{metrics.map(m=><article className={'rule-row '+(m.status==='breach'?'breach':['stale','quality','pending'].includes(m.status)?'insufficient':'')} key={m.key}><div><span className="state-chip">{statuses[m.status]??m.status}</span><h3>{m.label}</h3><small>{channelIdentity(m)}</small><small>{m.rule.minimum??'未设下限'} ～ {m.rule.maximum??'未设上限'} {m.unit==='—'?'':m.unit}</small></div><div><p>{m.detail}</p><small>持续 {m.rule.duration_seconds} 秒 · 至少 {m.rule.min_samples} 个独立样本 · 过期 {m.rule.freshness_seconds} 秒</small></div></article>)}</div></section><section className="model-section"><h2>病害证据</h2><p className="section-footnote">{bucket?'当前为联调水桶。':'当前监测用途待核验。'}尚未绑定在养鱼种、现场症状或病原检测；这里评价水体读数与数据链路，发病概率尚不可评价。</p></section></main><aside className="incident-rail"><header className="rail-heading"><p className="overline">联调记录</p><h2>事件与复核</h2><span>{open.length} 条进行中 · 共 {events.length} 条记录</span></header><div className="event-list">{[...events].reverse().map(e=><article key={e.id} className={'event '+(e.status!=='OPEN'?'resolved':'')}><header><strong>{e.label}</strong><small>{e.status==='OPEN'?'进行中':e.status==='CLOSED_CONFIG_CHANGE'?'配置变更结束':'已恢复'}</small></header><small>{channelIdentity(e)}</small><p>{e.detail}</p>{e.context&&<p>{e.context}</p>}<time>开始（北京） {time(e.first_seen_at)}</time>{e.resolved_at&&<p>结束 {time(e.resolved_at)}</p>}</article>)}</div>{!events.length&&<p className="empty-copy">当前尚无联调事件；未配置阈值的指标不作正常结论。</p>}<div className="rail-divider"/><h3>复核建议</h3><p className="helper-copy">先核对采样时间、探头状态和原始测量；持续越界后复测水样。读数回到范围后，仍需满足后台设置的恢复时间。</p></aside></div><footer className="site-footer"><span>真实设备来源 · 标定待核验 · 联调事件独立记录</span><span>刷新时评价；不计入正式养殖告警或感染诊断</span></footer></div></div>
}

export function WaterMonitorAdmin({stationId,roles}:{stationId:string;roles:string[]}){const {snapshot,error,refresh}=useWaterMonitor(stationId);return <section className="water-monitor-admin screens-shell"><div className="platform-command appearance-light"><WaterMonitorWorkbench stationId={stationId} snapshot={snapshot} error={error} refresh={refresh} roles={roles}/></div></section>}
