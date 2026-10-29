import { timeZoneLabel } from './timeZoneLabel'
import {useEffect,useMemo,useRef,useState} from 'react'
import {useAdminPond,usePondApi} from './AdminPondContext'
import {usePermissionCheck} from './PermissionContext'
import type {Gateway,Station} from './types'
import {initialComplete,initialFailureCode,initialFailureText,initialModelKey,initialReadinessText,initialSyncText,initialUncertain,parseCreatedInitialPoint,parseInitialJob,parseInitialOptions,parseInitialPage,parseInitialPreview,parseInitialSaved,parseOwnInitialPage,sameInitialDevice,type InitialUnitScope,type InitialJob,type InitialOptions,type InitialPage,type InitialPoint,type InitialPreview,type InitialRequest,type InitialScope} from './sensorInitialization'
import './sensor-onboarding.css'

type Props={station?:Station;gateways:Gateway[];onInventory?:()=>void}
export default function SensorInitialOnboarding({station,gateways,onInventory}:Props){
 const pond=useAdminPond(),permission=usePermissionCheck(),[gatewayId,setGatewayId]=useState(()=>new URLSearchParams(window.location.search).get('gateway_id')??''),[locked,setLocked]=useState(false),[view,setView]=useState<'new'|'history'>('new')
 const choices=gateways.filter(g=>g.id&&g.stationCode===station?.code),gateway=choices.find(g=>g.id===gatewayId)
 const canCreate=permission('/sensor-initializations','POST',false)
 return <section className="page-section collection-workspace sensor-onboarding">
  <header className="page-title"><div><h1>接入新传感器</h1><p>{station?.name} · {pond?.unit?.name??'请选择塘口'}</p></div>{onInventory&&permission('/sensors')&&<button className="secondary" onClick={onInventory}>查看已有传感器</button>}</header>
  {!pond?.unit?<p className="boundary-note">请先选择塘口</p>:!canCreate?<p role="alert">当前账号不能读取或新增接入任务</p>:<>
   <div className="onboarding-tabs" role="tablist" aria-label="新探头与接入记录"><button role="tab" aria-selected={view==='new'} disabled={locked} onClick={()=>setView('new')}>新增探头</button><button role="tab" aria-selected={view==='history'} disabled={locked} onClick={()=>setView('history')}>本塘接入记录</button></div>
   {view==='history'&&station?.id&&station.organizationId?<InitialHistory key={pond.scopeKey+':history'} scope={{organization_id:station.organizationId,station_id:station.id,unit_id:pond.unit.unit_id}}/>:<>
    <label className="onboarding-gateway">探头连接的盒子<select value={gateway?.id??''} disabled={locked} onChange={event=>setGatewayId(event.target.value)}><option value="">请选择盒子</option>{choices.map(item=><option key={item.id} value={item.id}>{item.name||item.code}</option>)}</select></label>
    {!choices.length&&<p className="boundary-note">本塘尚无已登记盒子</p>}
    {gateway&&station?.id&&station.organizationId?<InitialTask key={pond.scopeKey+':'+gateway.id} scope={{organization_id:station.organizationId,station_id:station.id,unit_id:pond.unit.unit_id,gateway_id:gateway.id!}} onLock={setLocked}/>:choices.length>0&&<p className="boundary-note">请选择本塘的盒子，再填写新探头</p>}
   </>}
  </>}
 </section>
}
const steps=['选择型号','确定位置','设置采样','核对设备同步']
const phaseText=(job:InitialJob)=>initialComplete(job)?'首次接入完成':job.phase==='DRAFT'?'待设置采样':'尚未完成'
function InitialTask({scope,onLock}:{scope:InitialScope;onLock:(value:boolean)=>void}){
 const pondApi=usePondApi(),identity=useMemo(()=>JSON.stringify(scope),[scope.organization_id,scope.station_id,scope.unit_id,scope.gateway_id])
 const [options,setOptions]=useState<InitialOptions|null>(null),[page,setPage]=useState<InitialPage|null>(null),[loading,setLoading]=useState(true),[loadError,setLoadError]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false)
 const [step,setStep]=useState(0),[modelKey,setModelKey]=useState(''),[name,setName]=useState(''),[pointId,setPointId]=useState(''),[pointName,setPointName]=useState(''),[createdPoints,setCreatedPoints]=useState<InitialPoint[]>([])
 const [job,setJob]=useState<InitialJob|null>(null),[busId,setBusId]=useState(''),[address,setAddress]=useState(''),[interval,setInterval]=useState(''),[channels,setChannels]=useState<string[]>([]),[preview,setPreview]=useState<InitialPreview|null>(null),[statusUnavailable,setStatusUnavailable]=useState(false),[notice,setNotice]=useState('')
 const [uncertain,setUncertain]=useState<'point'|'create'|'save'|null>(null)
 const alive=useRef(true),locked=useRef(false),loads=useRef(0),jobReads=useRef(0),attempts=useRef(new Map<string,{path:string;body:string;key:string}>()),currentJob=useRef(job);currentJob.current=job
 const model=options?.models.find(item=>initialModelKey(item)===modelKey),points=[...(options?.points??[]),...createdPoints.filter(item=>!options?.points.some(point=>point.point_id===item.point_id))]
 const canWrite=pondApi.context?.canWrite===true,canStart=canWrite&&options?.can_create===true&&options.readiness.state==='READY'
 const canEdit=canWrite&&job?.can_edit===true&&!job.read_only
 const listPath='/sensor-initializations?'+new URLSearchParams({gateway_id:scope.gateway_id,limit:'100'})
 const assertCurrent=()=>{pondApi.assert();if(!alive.current)throw new Error('POND_CONTEXT_CHANGED')}
 const command=async(path:string,body:Record<string,unknown>,action:string)=>{const encoded=JSON.stringify(body),prior=attempts.current.get(action);if(!prior||prior.path!==path||prior.body!==encoded)attempts.current.set(action,{path,body:encoded,key:crypto.randomUUID()});const value=await pondApi.mutate<unknown>(path,'POST',body,{idempotencyKey:attempts.current.get(action)!.key});assertCurrent();return value}
 // 整页刷新和轮询共用任务读取代际，禁止同版本旧ACK倒灌。
 const load=async()=>{
  const ticket=++loads.current,jobTicket=++jobReads.current,prior=currentJob.current;setLoading(true);setLoadError('');setOptions(null)
  try{
   const [rawOptions,rawPage,rawJob]=await Promise.all([pondApi.read<unknown>('/sensor-initialization-options?'+new URLSearchParams({gateway_id:scope.gateway_id})),pondApi.read<unknown>(listPath),prior?pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(prior.initialization_id)):Promise.resolve(null)])
   assertCurrent();const next=parseInitialOptions(rawOptions,scope),jobs=parseInitialPage(rawPage,scope),fresh=rawJob===null?null:parseInitialJob(rawJob,scope)
   if(fresh&&prior&&(fresh.initialization_id!==prior.initialization_id||fresh.asset_id!==prior.asset_id||fresh.version<prior.version))throw new Error('SENSOR_INITIAL_RESPONSE_INVALID')
   if(ticket===loads.current){setOptions(next);setPage(jobs);if(fresh&&jobTicket===jobReads.current&&currentJob.current?.initialization_id===prior?.initialization_id)restore(fresh,true)}
  }catch(reason){if(alive.current&&ticket===loads.current){setOptions(null);setPage(null);setLoadError(initialFailureText(reason))}}
  finally{if(alive.current&&ticket===loads.current)setLoading(false)}
 }
 useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;loads.current++;jobReads.current++;attempts.current.clear();onLock(false)}},[identity])
 useEffect(()=>{onLock(busy||uncertain!==null)},[busy,uncertain,onLock])
 const restore=(value:InitialJob,keepInputs=false)=>{jobReads.current++;setJob(value);currentJob.current=value;setStep(value.phase==='DRAFT'?2:3);setPreview(null);setStatusUnavailable(false);setNotice('');if(!(keepInputs&&(value.phase==='DRAFT'||value.can_edit&&!value.read_only))){setBusId(value.new_device_config?.bus_id??'');setAddress(value.new_device_config?String(value.new_device_config.modbus_address):'');setInterval(value.new_device_config?String(value.new_device_config.interval_seconds):'');setChannels(value.new_device_config?.enabled_channel_keys??value.model.outputs.map(item=>item.channel_key))}setError('')}
 const open=async(value:InitialJob)=>{if(locked.current||uncertain)return;locked.current=true;setBusy(true);setError('');const ticket=++jobReads.current;try{const next=parseInitialJob(await pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(value.initialization_id)),scope);assertCurrent();if(ticket!==jobReads.current)return;if(next.initialization_id!==value.initialization_id)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');restore(next)}catch(reason){if(alive.current)setError(initialFailureText(reason))}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const refreshJob=async()=>{const prior=currentJob.current;if(!prior)return;const ticket=++jobReads.current;try{const next=parseInitialJob(await pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(prior.initialization_id)),scope);assertCurrent();if(next.initialization_id!==prior.initialization_id||next.asset_id!==prior.asset_id||next.version<prior.version)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');if(ticket===jobReads.current&&currentJob.current?.initialization_id===prior.initialization_id){setJob(next);currentJob.current=next;setStatusUnavailable(false)}}catch(reason){if(alive.current&&ticket===jobReads.current&&currentJob.current?.initialization_id===prior.initialization_id){setStatusUnavailable(true);setError(initialFailureText(reason))}}}
 useEffect(()=>{if(job?.phase!=='CONFIGURED')return;let inFlight=false;const timer=window.setInterval(()=>{if(!inFlight&&!locked.current){inFlight=true;void refreshJob().finally(()=>{inFlight=false})}},10000);return()=>clearInterval(timer)},[job?.initialization_id,job?.phase])
 const run=async(action:'point'|'create'|'preview'|'save',work:()=>Promise<void>)=>{if(locked.current)return;locked.current=true;setBusy(true);setError('');try{pondApi.assert(true);await work();if(alive.current)setUncertain(null)}catch(reason){if(alive.current){setError(initialFailureText(reason));if(action!=='preview'&&initialUncertain(reason))setUncertain(action);if(action==='preview'||action==='save'&&!initialUncertain(reason))setPreview(null)}}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const createPoint=()=>void run('point',async()=>{const value=await command('/measurement-points',{station_id:scope.station_id,unit_id:scope.unit_id,name:pointName.trim()},'point'),created=parseCreatedInitialPoint(value,scope,pointName.trim());setCreatedPoints(old=>old.some(item=>item.point_id===created.point_id)?old:[...old,created]);setPointId(created.point_id);attempts.current.delete('point')})
 const create=()=>{if(!model||!points.some(item=>item.point_id===pointId)||!name.trim()||!canStart)return;void run('create',async()=>{const body={unit_id:scope.unit_id,gateway_id:scope.gateway_id,point_id:pointId,name:name.trim(),template_id:model.template_id,template_version:model.version},value=parseInitialJob(await command('/sensor-initializations',body,'create'),scope);if(value.point.point_id!==body.point_id||value.name!==body.name||initialModelKey(value.model)!==initialModelKey(model))throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');restore(value);setPage(old=>old?{...old,items:[value,...old.items.filter(item=>item.initialization_id!==value.initialization_id)]}:null)})}
 const selectedBus=options?.buses.find(item=>item.bus_id===busId),addressNumber=Number(address),intervalNumber=Number(interval)
 const blocker=!job?'':!selectedBus?'请选择已有总线':!address.trim()||!Number.isInteger(addressNumber)||addressNumber<1||addressNumber>247?'请填写1–247的实际通信地址':selectedBus.occupied_addresses.includes(addressNumber)&&!(job.new_device_config?.bus_id===busId&&job.new_device_config.modbus_address===addressNumber)?'该地址已被现有探头占用':!interval.trim()||!Number.isInteger(intervalNumber)||intervalNumber<(options?.limits.min_interval_seconds??1)||intervalNumber>(options?.limits.max_interval_seconds??0)?'请按允许范围填写采样周期':!channels.length?'至少选择一个指标':''
 const request=():InitialRequest=>({unit_id:scope.unit_id,expected_task_version:job!.version,expected_revision:options!.configuration.revision,bus_id:busId,modbus_address:addressNumber,interval_seconds:intervalNumber,enabled_channel_keys:job!.model.outputs.filter(item=>channels.includes(item.channel_key)).map(item=>item.channel_key)})
 const invalidate=()=>{setPreview(null);setError('');setNotice('')}
 const check=()=>{if(!job||!options||blocker||!canEdit)return;void run('preview',async()=>{const body=request(),value=parseInitialPreview(await command('/sensor-initializations/'+encodeURIComponent(job.initialization_id)+'/preview',body,'preview'),scope,job,body);setPreview(value)})}
 const save=()=>{if(!job||!preview||!options||!canEdit||(!uncertain&&blocker))return;void run('save',async()=>{const body=uncertain==='save'?JSON.parse(attempts.current.get('save')!.body) as InitialRequest:request(),value=parseInitialSaved(await command('/sensor-initializations/'+encodeURIComponent(job.initialization_id)+'/save',body,'save'),scope,job,body,preview);restore(value);await load();const displayed=currentJob.current??value;setNotice(displayed.new_device_config&&!sameInitialDevice(displayed.new_device_config,body)?'本次提交已保存，以下为当前最新设置':'本次提交已保存')})}
 const more=async()=>{if(!page?.has_more||!page.next_cursor||locked.current)return;locked.current=true;setBusy(true);try{const next=parseInitialPage(await pondApi.read<unknown>(listPath+'&cursor='+encodeURIComponent(page.next_cursor)),scope);assertCurrent();setPage({...next,items:[...page.items,...next.items.filter(item=>!page.items.some(prior=>prior.initialization_id===item.initialization_id))]})}catch(reason){if(alive.current)setError(initialFailureText(reason))}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const reset=()=>{if(busy||uncertain)return;setJob(null);currentJob.current=null;setStep(0);setModelKey('');setName('');setPointId('');setPointName('');setPreview(null);setError('');setNotice('');attempts.current.clear();jobReads.current++;void load()}
 return <>
  <ol className="onboarding-steps" aria-label="新探头接入进度">{steps.map((label,index)=><li key={label} aria-current={step===index?'step':undefined} data-complete={index<step}><span>{index<step?'✓':index+1}</span>{label}</li>)}</ol>
  {loading&&<p role="status">正在读取本次接入所需资料…</p>}{loadError&&<p role="alert" className="form-error">{loadError}<button className="secondary" onClick={()=>void load()}>重新读取</button></p>}{error&&<p role="alert" className="form-error">{error}</p>}{notice&&<p className="success-copy" role="status">{notice}</p>}
  {options&&<>
   <div className="mutation-footer"><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void load()}>重新读取接入资料</button></div>
   {!canStart&&!job&&<p className="boundary-note">{!canWrite?'该塘已停用，不能新增探头':initialReadinessText(options.readiness.reason_code)}</p>}
   {!job&&step===0&&<section className="onboarding-known"><h2>选择已发布型号</h2><label>探头型号<select value={modelKey} disabled={busy||uncertain!==null} onChange={event=>setModelKey(event.target.value)}><option value="">请选择型号</option>{options.models.map(item=><option key={initialModelKey(item)} value={initialModelKey(item)}>{item.manufacturer?item.manufacturer+' · ':''}{item.model_name}（版本 {item.version}）</option>)}</select></label>{model&&<p>{model.outputs.map(item=>`${item.metric_name}（${item.unit}）`).join('、')}</p>}{!options.models.length&&<p>暂无可用的已发布型号</p>}<button className="primary" disabled={!canStart||!model||busy||uncertain!==null} onClick={()=>setStep(1)}>下一步</button></section>}
   {!job&&step===1&&<section className="onboarding-installation"><h2>{model?.model_name}</h2><fieldset className="collection-fields" disabled={busy||uncertain!==null}>
    <label>新探头名称<input maxLength={120} value={name} onChange={event=>setName(event.target.value)}/></label><label>安装测点<select value={pointId} onChange={event=>setPointId(event.target.value)}><option value="">请选择测点</option>{points.map(item=><option key={item.point_id} value={item.point_id}>{item.name}</option>)}<option value="new">新建测点</option></select></label>
    {pointId==='new'&&<><label>新测点名称<input value={pointName} maxLength={120} onChange={event=>setPointName(event.target.value)}/></label><button className="secondary" type="button" disabled={!pointName.trim()||!canStart} onClick={createPoint}>创建测点</button></>}
   </fieldset>{uncertain==='point'&&<button className="primary" disabled={busy} onClick={createPoint}>重试确认测点</button>}<div className="mutation-footer"><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>setStep(0)}>上一步</button><button className="primary" disabled={busy||!canStart||!model||!name.trim()||!points.some(item=>item.point_id===pointId)||uncertain==='point'} onClick={create}>{uncertain==='create'?'重试确认接入任务':'建立接入任务'}</button></div></section>}
   {job&&<section className="onboarding-installation"><h2>{job.name}</h2><p>{job.model.model_name} · {job.point.name}</p>
    {job.phase!=='DRAFT'&&<><InitialResult job={job} unavailable={statusUnavailable}/><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void refreshJob()}>刷新本次同步状态</button></>}
    {job.phase==='DRAFT'||job.can_edit&&!job.read_only?<><fieldset className="collection-fields" disabled={busy||uncertain!==null||!canEdit} onChange={invalidate}>
     <label>已有总线<select value={busId} onChange={event=>setBusId(event.target.value)}><option value="">请选择总线</option>{options.buses.map(item=><option key={item.bus_id} value={item.bus_id}>{item.bus_id} · {item.baudrate} / {item.data_bits}{item.parity}{item.stop_bits}</option>)}</select></label>
     <label>新探头实际地址<input type="number" min={1} max={247} value={address} onChange={event=>setAddress(event.target.value)}/></label><label>采样周期（秒，{options.limits.min_interval_seconds}–{options.limits.max_interval_seconds}）<input type="number" min={options.limits.min_interval_seconds} max={options.limits.max_interval_seconds} value={interval} onChange={event=>setInterval(event.target.value)}/></label>
     <fieldset><legend>本次采集指标</legend>{job.model.outputs.map(item=><label className="confirm-line" key={item.channel_key}><input type="checkbox" checked={channels.includes(item.channel_key)} onChange={event=>setChannels(prior=>event.target.checked?[...prior,item.channel_key]:prior.filter(key=>key!==item.channel_key))}/>{item.metric_name}（{item.unit}）</label>)}</fieldset>
    </fieldset>{!canEdit&&<p className="boundary-note">本次接入任务仅可查看</p>}{blocker&&canEdit&&<p role="status">{blocker}</p>}{preview&&<div className="boundary-note"><strong>{job.phase==='DRAFT'?'仅新增这只探头':'仅调整本次新探头'}</strong><p>目标配置版本 {preview.revision} · 等待设备确认后生效</p></div>}
    <div className="mutation-footer"><button className="secondary" disabled={busy||uncertain!==null} onClick={reset}>返回型号选择</button><button className="secondary" disabled={busy||uncertain!==null||!canEdit||!!blocker} onClick={check}>{job.phase==='DRAFT'?'检查本次新增':'检查本次调整'}</button><button className="primary" disabled={busy||!canEdit||!preview||uncertain==='point'||uncertain==='create'||(!uncertain&&!!blocker)} onClick={save}>{uncertain==='save'?'重试确认保存结果':'保存并同步'}</button></div></>:<>

     <p>{job.new_device_config?.bus_id} · 地址 {job.new_device_config?.modbus_address} · {job.new_device_config?.interval_seconds} 秒</p><div className="mutation-footer"><button className="secondary" disabled={busy||uncertain!==null} onClick={reset}>接入下一只探头</button></div>
    </>}
   </section>}
  </>}
  {!!page?.items.length&&<details className="onboarding-resume"><summary>本人的接入任务</summary>{page.items.map(item=><div key={item.initialization_id}><span>{item.name} · {phaseText(item)}</span><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void open(item)}>查看本次任务</button></div>)}{page.has_more&&<button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void more()}>读取更多记录</button>}</details>}
 </>
}

function InitialResult({job,unavailable=false}:{job:InitialJob;unavailable?:boolean}){
 const complete=initialComplete(job),ack=job.acceptance.accepted_ack&&!!job.acceptance.ack_at,sample=job.acceptance.valid_sample&&!!job.acceptance.sample_observed_at
 const ackText=ack?'设备已确认':['APPLIED','APPLIED_WITH_WARNINGS'].includes(job.configuration.application_state)?'等待本次有效设备确认':initialSyncText(job.configuration.application_state)
 const time=(value:string|null)=>value?new Date(value).toLocaleString('zh-CN')+' '+timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone):'尚未确认'
 return <>
  <div className="onboarding-checks" role="status"><p><strong>首次接入</strong>{complete?'本次首次接入已完成':'尚未完成'}</p><p><strong>配置</strong>{job.phase==='DRAFT'?'尚未保存':'已保存'}</p><p><strong>设备确认</strong>{unavailable?'暂时无法核实':job.phase==='DRAFT'?'尚未提交':ackText} · 目标 {job.configuration.target_revision??'—'} / 实际 {unavailable?'—':job.configuration.reported_revision??'未回报'}</p><p><strong>有效采样</strong>{unavailable&&!complete?'暂时无法核实':sample?'本探头有效数据已入库':'尚未核验'}</p></div>
  {job.acceptance.test_only===true&&<p className="boundary-note">本地测试接入记录</p>}
  <details><summary>查看接入依据</summary><dl><dt>本次设备确认时间</dt><dd>{time(job.acceptance.ack_at)}</dd><dt>本探头有效采样时间</dt><dd>{time(job.acceptance.sample_observed_at)}</dd><dt>首次接入完成时间</dt><dd>{time(job.acceptance.completed_at)}</dd></dl></details>
 </>
}
function InitialHistory({scope}:{scope:InitialUnitScope}){
 const historyError=(reason:unknown)=>/TOO_LARGE|LIMIT/.test(initialFailureCode(reason))?'接入记录超出读取上限，未截断显示':initialFailureText(reason)
 const api=usePondApi(),[page,setPage]=useState<InitialPage|null>(null),[selected,setSelected]=useState<InitialJob|null>(null),[loading,setLoading]=useState(false),[error,setError]=useState('')
 const alive=useRef(true),reads=useRef(0),seen=useRef(new Set<string>()),identity=JSON.stringify(scope)
 const load=async(cursor?:string)=>{
  const ticket=++reads.current;setLoading(true);setError('');if(!cursor){setPage(null);setSelected(null);seen.current.clear()}
  try{const raw=await api.read<unknown>('/sensor-initializations?'+new URLSearchParams({limit:'100',...cursor?{cursor}:{}})),next=parseOwnInitialPage(raw,scope);if(!alive.current||ticket!==reads.current)return
   if(cursor&&next.has_more&&(next.next_cursor===cursor||seen.current.has(next.next_cursor!)))throw new Error('SENSOR_INITIAL_RESPONSE_INVALID')
   if(cursor)seen.current.add(cursor);setPage(prior=>cursor&&prior?{...next,items:[...prior.items,...next.items.filter(item=>!prior.items.some(old=>old.initialization_id===item.initialization_id))]}:next)
  }catch(reason){if(alive.current&&ticket===reads.current)setError(historyError(reason))}finally{if(alive.current&&ticket===reads.current)setLoading(false)}
 }
 const open=async(item:InitialJob)=>{const ticket=++reads.current;setSelected(null);setLoading(true);setError('');try{const value=parseInitialJob(await api.read<unknown>('/sensor-initializations/'+encodeURIComponent(item.initialization_id)),{...scope,gateway_id:item.gateway_id});if(!alive.current||ticket!==reads.current)return;if(value.initialization_id!==item.initialization_id||value.asset_id!==item.asset_id||value.version<item.version)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');setSelected(value)}catch(reason){if(alive.current&&ticket===reads.current)setError(historyError(reason))}finally{if(alive.current&&ticket===reads.current)setLoading(false)}}
 useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;reads.current++}},[identity])
 return <section className="onboarding-installation"><header className="page-title"><h2>本塘本人的接入记录</h2><button className="secondary" disabled={loading} onClick={()=>void load()}>重新读取记录</button></header>
  {loading&&<p role="status">正在读取接入记录…</p>}{error&&<p role="alert" className="form-error">{error}</p>}
  {selected?<><h3>{selected.name}</h3><p>{selected.model.model_name} · {selected.point.name}</p><InitialResult job={selected}/>{selected.new_device_config&&<p>原接入总线 {selected.new_device_config.bus_id} · 地址 {selected.new_device_config.modbus_address} · 周期 {selected.new_device_config.interval_seconds} 秒</p>}<div className="mutation-footer"><button className="secondary" disabled={loading} onClick={()=>setSelected(null)}>返回接入记录</button><button className="secondary" disabled={loading} onClick={()=>void open(selected)}>重新读取本条记录</button></div></>:page&&<><p>已读取 {page.items.length} 条{page.has_more?'，仍有更多记录':''}</p><div className="table-frame"><table><thead><tr><th>新探头</th><th>型号与测点</th><th>首次接入状态</th><th>操作</th></tr></thead><tbody>{page.items.map(item=><tr key={item.initialization_id}><td>{item.name}</td><td>{item.model.model_name} · {item.point.name}</td><td>{phaseText(item)}</td><td><button className="secondary" disabled={loading} onClick={()=>void open(item)}>查看接入记录</button></td></tr>)}</tbody></table></div>{page.has_more&&<button className="secondary" disabled={loading} onClick={()=>void load(page.next_cursor!)}>读取更多接入记录</button>}{!page.items.length&&!loading&&!error&&<p className="boundary-note">本塘暂无本人的接入记录</p>}</>}
 </section>
}
