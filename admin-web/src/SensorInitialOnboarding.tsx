import {abbreviateIdentifier} from './identifierText'
import Identifier from './Identifier'
import { baseSampleTime, useBaseBusinessTimezone } from './baseSampleTime'
import {useEffect,useMemo,useRef,useState} from 'react'
import {useAdminPond,usePondApi} from './AdminPondContext'
import {usePermissionCheck} from './PermissionContext'
import type {Gateway,Station} from './types'
import {initialComplete,initialFailureCode,initialFailureText,initialModelKey,initialReadinessText,initialSyncText,initialUncertain,parseCreatedInitialPoint,parseInitialJob,parseInitialOptions,parseInitialPage,parseInitialPreview,parseInitialSaved,parseOwnInitialPage,sameInitialDevice,type InitialUnitScope,type InitialJob,type InitialOptions,type InitialPage,type InitialPoint,type InitialPreview,type InitialRequest,type InitialScope} from './sensorInitialization'
import './sensor-onboarding.css'

async function readWithDeadline<T>(read:(signal:AbortSignal)=>Promise<T>):Promise<T>{
 const controller=new AbortController(),timer=window.setTimeout(()=>controller.abort(),12000)
 let cancel!:()=>void
 const expired=new Promise<never>((_,reject)=>{cancel=()=>reject(controller.signal.reason);controller.signal.addEventListener('abort',cancel,{once:true})})
 try{return await Promise.race([read(controller.signal),expired])}
 finally{window.clearTimeout(timer);controller.signal.removeEventListener('abort',cancel)}
}

type Props={station?:Station;gateways:Gateway[];accountId?:string;onInventory?:()=>void}
type WriteAction='point'|'create'|'save'
type Attempt={path:string;body:string;key:string}
type Recovery={scope:InitialScope;action:WriteAction;attempt:Attempt;form:{modelKey:string;name:string;pointId:string;pointName:string;busId:string;address:string;interval:string;channels:string[]};job:InitialJob|null;preview:InitialPreview|null}
const storageFailure='无法保存本次接入恢复记录，请保持此页面并重试'
function readRecovery(key:string|undefined,scope:InitialUnitScope):Recovery|null{
 if(!key)return null
 const raw=sessionStorage.getItem(key);if(!raw)return null
 if(raw.length>200000)throw new Error('INVALID_RECOVERY')
 const value=JSON.parse(raw) as Recovery,form=value?.form,attempt=value?.attempt
 if(!value?.scope||(['organization_id','station_id','unit_id'] as const).some(part=>value.scope[part]!==scope[part])||typeof value.scope.gateway_id!=='string'||!['point','create','save'].includes(value.action)||!form||!['modelKey','name','pointId','pointName','busId','address','interval'].every(part=>typeof form[part as keyof typeof form]==='string')||!Array.isArray(form.channels)||!form.channels.every(item=>typeof item==='string')||!attempt||typeof attempt.path!=='string'||typeof attempt.body!=='string'||typeof attempt.key!=='string'||!attempt.key)throw new Error('INVALID_RECOVERY')
 const body=JSON.parse(attempt.body)
 if(!body||body.unit_id!==scope.unit_id)throw new Error('INVALID_RECOVERY')
 if(value.action==='save'){
  value.job=parseInitialJob(value.job,value.scope);value.preview=parseInitialPreview(value.preview,value.scope,value.job,body)
  if(attempt.path!=='/sensor-initializations/'+encodeURIComponent(value.job.initialization_id)+'/save')throw new Error('INVALID_RECOVERY')
 }else if(value.job!==null||value.preview!==null||value.action==='point'&&(attempt.path!=='/measurement-points'||body.station_id!==scope.station_id)||value.action==='create'&&(attempt.path!=='/sensor-initializations'||body.gateway_id!==value.scope.gateway_id))throw new Error('INVALID_RECOVERY')
 return value
}
export default function SensorInitialOnboarding(props:Props){
 const pond=useAdminPond()
 return <InitialWorkspace key={[props.accountId,props.station?.organizationId,props.station?.id,pond?.unit?.unit_id,pond?.scopeKey].join(':')} {...props}/>
}
function InitialWorkspace({station,gateways,accountId,onInventory}:Props){
 const pond=useAdminPond(),permission=usePermissionCheck()
 const storageKey=accountId&&station?.organizationId&&station.id&&pond?.unit?`hh-sensor-initial:v1:${encodeURIComponent(accountId)}:${station.organizationId}:${station.id}:${pond.unit.unit_id}`:undefined
 const [recovery,setRecovery]=useState(()=>{try{return {value:readRecovery(storageKey,{organization_id:station?.organizationId??'',station_id:station?.id??'',unit_id:pond?.unit?.unit_id??''}),error:''}}catch{return {value:null,error:'本次接入恢复记录无法读取，请联系管理员核对'}}})
 const [gatewayId,setGatewayId]=useState(()=>recovery.value?.scope.gateway_id??new URLSearchParams(window.location.search).get('gateway_id')??''),[locked,setLocked]=useState(false),[view,setView]=useState<'new'|'history'>('new')
 const choices=gateways.filter(g=>g.id&&g.stationCode===station?.code),gateway=choices.find(g=>g.id===(gatewayId||(choices.length===1?choices[0].id:'')))
 const canCreate=permission('/sensor-initializations','POST',false)
 return <section className="page-section collection-workspace sensor-onboarding">
  <header className="page-title"><div><h1>接入新传感器</h1><p>{station?.name} · {pond?.unit?.name??'请选择塘口'}</p></div>{onInventory&&permission('/sensors')&&<button className="secondary" onClick={onInventory}>查看已有传感器</button>}</header>
  {!pond?.unit?<p className="boundary-note">请先选择塘口</p>:!canCreate?<p role="alert">当前账号不能读取或新增接入任务</p>:<>
   <div className="onboarding-tabs" role="tablist" aria-label="新探头与接入记录"><button role="tab" aria-selected={view==='new'} disabled={locked} onClick={()=>setView('new')}>新增探头</button><button role="tab" aria-selected={view==='history'} disabled={locked} onClick={()=>setView('history')}>本塘接入记录</button></div>
   {view==='history'&&station?.id&&station.organizationId?<InitialHistory key={pond.scopeKey+':history'} scope={{organization_id:station.organizationId,station_id:station.id,unit_id:pond.unit.unit_id}}/>:<>
    <label className="onboarding-gateway">探头连接的盒子<select value={gateway?.id??''} disabled={locked||recovery.value!==null} onChange={event=>setGatewayId(event.target.value)}><option value="">请选择盒子</option>{choices.map(item=><option key={item.id} value={item.id}>{item.name||item.code}</option>)}</select></label>
    {!choices.length&&<p className="boundary-note">本塘尚无已登记盒子</p>}{recovery.value&&!gateway&&<p role="alert">待确认任务的盒子已不在本塘，请联系管理员核对</p>}
    {recovery.error?<p role="alert">{recovery.error}</p>:gateway&&station?.id&&station.organizationId?<InitialTask key={pond.scopeKey+':'+gateway.id} storageKey={storageKey} recovery={recovery.value} onPending={value=>setRecovery({value,error:''})} onRecovered={()=>setRecovery({value:null,error:''})} scope={{organization_id:station.organizationId,station_id:station.id,unit_id:pond.unit.unit_id,gateway_id:gateway.id!}} onLock={setLocked}/>:choices.length>0&&<p className="boundary-note">请选择本塘的盒子，再填写新探头</p>}
   </>}
  </>}
 </section>
}
const defaultInterval=(options:InitialOptions|null)=>String(options?Math.max(options.limits.min_interval_seconds,Math.min(30,options.limits.max_interval_seconds)):30)
const connectionText=(job:InitialJob)=>job.new_device_config?`${job.new_device_config.bus_id} · 地址 ${job.new_device_config.modbus_address}`:'待配置地址'
const phaseText=(job:InitialJob)=>initialComplete(job)?'首次接入完成':job.phase==='DRAFT'?'待设置采样':'尚未完成'
function InitialTask({scope,onLock,storageKey,recovery,onPending,onRecovered}:{scope:InitialScope;onLock:(value:boolean)=>void;storageKey:string|undefined;recovery:Recovery|null;onPending:(value:Recovery)=>void;onRecovered:()=>void}){
 const pondApi=usePondApi(),identity=useMemo(()=>JSON.stringify(scope),[scope.organization_id,scope.station_id,scope.unit_id,scope.gateway_id])
 const [options,setOptions]=useState<InitialOptions|null>(null),[page,setPage]=useState<InitialPage|null>(null),[loading,setLoading]=useState(true),[loadError,setLoadError]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false)
 const [modelKey,setModelKey]=useState(recovery?.form.modelKey??''),[name,setName]=useState(recovery?.form.name??''),[pointId,setPointId]=useState(recovery?.form.pointId??''),[pointName,setPointName]=useState(recovery?.form.pointName??''),[createdPoints,setCreatedPoints]=useState<InitialPoint[]>([])
 const [job,setJob]=useState<InitialJob|null>(recovery?.job??null),[busId,setBusId]=useState(recovery?.form.busId??''),[address,setAddress]=useState(recovery?.form.address??''),[interval,setInterval]=useState(recovery?.form.interval??''),[channels,setChannels]=useState<string[]>(recovery?.form.channels??[]),[preview,setPreview]=useState<InitialPreview|null>(recovery?.preview??null),[statusUnavailable,setStatusUnavailable]=useState(false),[notice,setNotice]=useState('')
 const [uncertain,setUncertain]=useState<WriteAction|null>(recovery?.action??null),[storageWarning,setStorageWarning]=useState('')
 const alive=useRef(true),locked=useRef(false),loads=useRef(0),jobReads=useRef(0),attempts=useRef(new Map<string,Attempt>(recovery?[[recovery.action,recovery.attempt]]:[])),currentJob=useRef(job);currentJob.current=job
 const model=options?.models.find(item=>initialModelKey(item)===modelKey),points=[...(options?.points??[]),...createdPoints.filter(item=>!options?.points.some(point=>point.point_id===item.point_id))]
 const chosenModel=job?.model??model,defaultName=[pointId==='new'?pointName.trim():points.find(item=>item.point_id===pointId)?.name,model?.model_name].filter(Boolean).join(' · ').slice(0,120)
 const canWrite=pondApi.context?.canWrite===true,canStart=canWrite&&options?.can_create===true&&options.readiness.state==='READY'
 const canEdit=canWrite&&job?.can_edit===true&&!job.read_only
 const listPath='/sensor-initializations?'+new URLSearchParams({gateway_id:scope.gateway_id,limit:'100'})
 const assertCurrent=()=>{pondApi.assert();if(!alive.current)throw new Error('POND_CONTEXT_CHANGED')}
 const clearRecovery=()=>{if(storageKey)try{sessionStorage.removeItem(storageKey);setStorageWarning('')}catch{setStorageWarning('结果已确认，但恢复记录尚未清理，请保持此页面')};onRecovered()}
 const command=async(path:string,body:Record<string,unknown>,action:WriteAction|'preview',proof?:{job:InitialJob;preview:InitialPreview})=>{
  assertCurrent();pondApi.assert(true)
  const encoded=JSON.stringify(body),prior=attempts.current.get(action)
  if(uncertain===action&&prior&&(prior.path!==path||prior.body!==encoded))throw new Error('SENSOR_INITIAL_RESPONSE_INVALID')
  if(!prior||prior.path!==path||prior.body!==encoded)attempts.current.set(action,{path,body:encoded,key:crypto.randomUUID()})
  const attempt=attempts.current.get(action)!
  if(action!=='preview'){
   const record:Recovery={scope,action,attempt,form:{modelKey,name:action==='create'?String(body.name):name||defaultName,pointId:action==='create'?String(body.point_id):pointId,pointName,busId,address,interval,channels},job:proof?.job??null,preview:proof?.preview??null}
   try{if(!storageKey)throw new Error();sessionStorage.setItem(storageKey,JSON.stringify(record));onPending(record)}catch{throw new Error('SENSOR_INITIAL_STORAGE_UNAVAILABLE')}
  }
  const value=await pondApi.mutate<unknown>(path,'POST',body,{idempotencyKey:attempt.key});assertCurrent();return value
 }
 // 整页刷新和轮询共用任务读取代际，禁止同版本旧ACK倒灌。
 const load=async()=>{
  const ticket=++loads.current,jobTicket=++jobReads.current,prior=currentJob.current;setLoading(true);setLoadError('');setOptions(null)
  try{
   const [rawOptions,rawPage,rawJob]=await Promise.all([pondApi.read<unknown>('/sensor-initialization-options?'+new URLSearchParams({gateway_id:scope.gateway_id})),pondApi.read<unknown>(listPath),prior?pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(prior.initialization_id)):Promise.resolve(null)])
   assertCurrent();const next=parseInitialOptions(rawOptions,scope),jobs=parseInitialPage(rawPage,scope),fresh=rawJob===null?null:parseInitialJob(rawJob,scope)
   if(fresh&&prior&&(fresh.initialization_id!==prior.initialization_id||fresh.asset_id!==prior.asset_id||fresh.version<prior.version))throw new Error('SENSOR_INITIAL_RESPONSE_INVALID')
   if(ticket===loads.current){setOptions(next);setPage(jobs);setBusId(value=>value||(next.buses.length===1?next.buses[0].bus_id:''));setInterval(value=>value||defaultInterval(next));if(fresh&&!uncertain&&jobTicket===jobReads.current&&currentJob.current?.initialization_id===prior?.initialization_id)restore(fresh,true)}
  }catch(reason){if(alive.current&&ticket===loads.current){setOptions(null);setPage(null);setLoadError(initialFailureText(reason))}}
  finally{if(alive.current&&ticket===loads.current)setLoading(false)}
 }
 useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;loads.current++;jobReads.current++;attempts.current.clear();onLock(false)}},[identity])
 useEffect(()=>{onLock(busy||uncertain!==null)},[busy,uncertain,onLock])
 const restore=(value:InitialJob,keepInputs=false)=>{jobReads.current++;setJob(value);currentJob.current=value;setPage(old=>old?{...old,items:old.items.map(item=>item.initialization_id===value.initialization_id&&item.version<=value.version?value:item)}:old);setPreview(null);setStatusUnavailable(false);setNotice('');if(!(keepInputs&&(value.phase==='DRAFT'||value.can_edit&&!value.read_only))){setBusId(value.new_device_config?.bus_id??(options?.buses.length===1?options.buses[0].bus_id:''));setAddress(value.new_device_config?String(value.new_device_config.modbus_address):'');setInterval(value.new_device_config?String(value.new_device_config.interval_seconds):defaultInterval(options));setChannels(value.new_device_config?.enabled_channel_keys??value.model.outputs.map(item=>item.channel_key))}setError('')}
 const open=async(value:InitialJob)=>{if(locked.current||uncertain)return;locked.current=true;setBusy(true);setError('');const ticket=++jobReads.current;try{const next=parseInitialJob(await pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(value.initialization_id)),scope);assertCurrent();if(ticket!==jobReads.current)return;if(next.initialization_id!==value.initialization_id)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');restore(next)}catch(reason){if(alive.current)setError(initialFailureText(reason))}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const refreshJob=async()=>{const prior=currentJob.current;if(!prior)return;const ticket=++jobReads.current;try{const next=parseInitialJob(await readWithDeadline(signal=>pondApi.read<unknown>('/sensor-initializations/'+encodeURIComponent(prior.initialization_id),signal)),scope);assertCurrent();if(next.initialization_id!==prior.initialization_id||next.asset_id!==prior.asset_id||next.version<prior.version)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID');if(ticket===jobReads.current&&currentJob.current?.initialization_id===prior.initialization_id){setJob(next);currentJob.current=next;setPage(old=>old?{...old,items:old.items.map(item=>item.initialization_id===next.initialization_id&&item.version<=next.version?next:item)}:old);setStatusUnavailable(false)}}catch(reason){if(alive.current&&ticket===jobReads.current&&currentJob.current?.initialization_id===prior.initialization_id){setStatusUnavailable(true);setError(initialFailureText(reason))}}}
 useEffect(()=>{if(job?.phase!=='CONFIGURED'||uncertain)return;let inFlight=false;const timer=window.setInterval(()=>{if(!inFlight&&!locked.current){inFlight=true;void refreshJob().finally(()=>{inFlight=false})}},10000);return()=>clearInterval(timer)},[job?.initialization_id,job?.phase,uncertain])
 const run=async(action:'point'|'create'|'preview'|'save'|(()=> 'point'|'create'|'preview'|'save'),work:()=>Promise<void>)=>{if(locked.current)return;locked.current=true;jobReads.current++;setBusy(true);setError('');try{pondApi.assert(true);await work();if(alive.current)setUncertain(null)}catch(reason){const stage=typeof action==='function'?action():action;if(alive.current){setError(reason instanceof Error&&reason.message==='SENSOR_INITIAL_STORAGE_UNAVAILABLE'?storageFailure:initialFailureText(reason));const pending=stage!=='preview'&&(initialUncertain(reason)||uncertain===stage);setUncertain(pending?stage:null);if(!pending){clearRecovery();setPreview(null)}}}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const add=()=>{
  if(!options||(!uncertain&&(blocker||!(job?canEdit:canStart))))return
  let stage:'point'|'create'|'preview'|'save'='preview'
  void run(()=>stage,async()=>{
   let target=currentJob.current
   if(!target){
    let targetPoint=pointId
    if(targetPoint==='new'&&uncertain!=='create'){
     stage='point';const pointBody={station_id:scope.station_id,unit_id:scope.unit_id,name:pointName.trim()}
     const created=parseCreatedInitialPoint(await command('/measurement-points',pointBody,'point'),scope,pointBody.name);clearRecovery()
     setCreatedPoints(old=>old.some(item=>item.point_id===created.point_id)?old:[...old,created]);setPointId(created.point_id);targetPoint=created.point_id;attempts.current.delete('point')
     if(!canStart||blocker){setError('测点已保存。'+(blocker||'请重新读取盒子状态后继续接入'));return}
    }
    stage='create';const creation=uncertain==='create'?JSON.parse(attempts.current.get('create')!.body) as {unit_id:string;gateway_id:string;point_id:string;name:string;template_id:string;template_version:number}:{unit_id:scope.unit_id,gateway_id:scope.gateway_id,point_id:targetPoint,name:(name||defaultName).trim(),template_id:model!.template_id,template_version:model!.version}
    const created=parseInitialJob(await command('/sensor-initializations',creation,'create'),scope)
    if(created.point.point_id!==creation.point_id||created.name!==creation.name||created.model.template_id!==creation.template_id||created.model.version!==creation.template_version)throw new Error('SENSOR_INITIAL_RESPONSE_INVALID')
    clearRecovery();target=created;restore(created,true);setPage(old=>old?{...old,items:[created,...old.items.filter(item=>item.initialization_id!==created.initialization_id)]}:null)
    if(created.phase!=='DRAFT'||!created.can_edit||created.read_only){restore(created);return}
   }
   stage='preview'
   const body:InitialRequest={unit_id:scope.unit_id,expected_task_version:target.version,expected_revision:options.configuration.revision,bus_id:busId,modbus_address:addressNumber,interval_seconds:intervalNumber,enabled_channel_keys:target.model.outputs.filter(item=>channels.includes(item.channel_key)).map(item=>item.channel_key)}
   const checked=parseInitialPreview(await command('/sensor-initializations/'+encodeURIComponent(target.initialization_id)+'/preview',body,'preview'),scope,target,body)
   setPreview(checked);stage='save';await persist(target,body,checked)
  })
 }
 const selectedBus=options?.buses.find(item=>item.bus_id===busId),addressNumber=Number(address),intervalNumber=Number(interval)
 const blocker=!job&&!model?'请选择已发布型号':!job&&(pointId==='new'?!pointName.trim():!points.some(item=>item.point_id===pointId))?'请选择测点或填写新测点名称':!job&&!(name||defaultName).trim()?'请填写探头名称':!selectedBus?'请选择已有总线':!address.trim()||!Number.isInteger(addressNumber)||addressNumber<1||addressNumber>247?'请填写1–247的实际通信地址':selectedBus.occupied_addresses.includes(addressNumber)&&!(job?.new_device_config?.bus_id===busId&&job.new_device_config.modbus_address===addressNumber)?'该地址已被现有探头占用':!interval.trim()||!Number.isInteger(intervalNumber)||intervalNumber<(options?.limits.min_interval_seconds??1)||intervalNumber>(options?.limits.max_interval_seconds??0)?'请按允许范围填写采样周期':!channels.length?'至少选择一个指标':''
 const request=():InitialRequest=>({unit_id:scope.unit_id,expected_task_version:job!.version,expected_revision:options!.configuration.revision,bus_id:busId,modbus_address:addressNumber,interval_seconds:intervalNumber,enabled_channel_keys:job!.model.outputs.filter(item=>channels.includes(item.channel_key)).map(item=>item.channel_key)})
 const invalidate=()=>{setPreview(null);setError('');setNotice('')}
 const check=()=>{if(!job||!options||blocker||!canEdit)return;void run('preview',async()=>{const body=request(),value=parseInitialPreview(await command('/sensor-initializations/'+encodeURIComponent(job.initialization_id)+'/preview',body,'preview'),scope,job,body);setPreview(value)})}
 const persist=async(target:InitialJob,body:InitialRequest,checked:InitialPreview)=>{const value=parseInitialSaved(await command('/sensor-initializations/'+encodeURIComponent(target.initialization_id)+'/save',body,'save',{job:target,preview:checked}),scope,target,body,checked);clearRecovery();restore(value);await load();const displayed=currentJob.current??value;setNotice(displayed.new_device_config&&!sameInitialDevice(displayed.new_device_config,body)?'本次提交已保存，以下为当前最新设置':'本次提交已保存')}
 const save=()=>{if(!job||!preview||!options||!canEdit||(!uncertain&&blocker))return;void run('save',async()=>{const body=uncertain==='save'?JSON.parse(attempts.current.get('save')!.body) as InitialRequest:request();await persist(job,body,preview)})}
 const more=async()=>{if(!page?.has_more||!page.next_cursor||locked.current)return;locked.current=true;setBusy(true);try{const next=parseInitialPage(await pondApi.read<unknown>(listPath+'&cursor='+encodeURIComponent(page.next_cursor)),scope);assertCurrent();setPage({...next,items:[...page.items,...next.items.filter(item=>!page.items.some(prior=>prior.initialization_id===item.initialization_id))]})}catch(reason){if(alive.current)setError(initialFailureText(reason))}finally{locked.current=false;if(alive.current)setBusy(false)}}
 const reset=()=>{if(busy||uncertain)return;setJob(null);currentJob.current=null;setModelKey('');setName('');setPointId('');setPointName('');setBusId('');setAddress('');setInterval('');setChannels([]);setPreview(null);setError('');setNotice('');attempts.current.clear();jobReads.current++;void load()}
 const retryText=uncertain==='point'?'重试确认测点':uncertain==='create'?'重试确认接入任务':uncertain==='save'?'重试确认保存结果':'新增并下发'
 const busField=<label>已有总线<select value={busId} onChange={event=>setBusId(event.target.value)}><option value="">请选择总线</option>{options?.buses.map(item=><option key={item.bus_id} value={item.bus_id}>{abbreviateIdentifier(String(item.bus_id??'—'))} · {item.baudrate} / {item.data_bits}{item.parity}{item.stop_bits}</option>)}</select></label>
 return <>
  {loading&&<p role="status">正在读取本次接入所需资料…</p>}{loadError&&<p role="alert" className="form-error">{loadError}<button className="secondary" onClick={()=>void load()}>重新读取</button></p>}{error&&<p role="alert" className="form-error">{error}</p>}{notice&&<p className="success-copy" role="status">{notice}</p>}{storageWarning&&<p role="alert">{storageWarning}</p>}{uncertain&&<p role="status">有一项接入结果待确认，请继续原请求</p>}
  {options&&<>
   {!job&&<p className="onboarding-auto-note">选择已发布型号后，后台会一次完成检查与下发，并自动跟进盒子确认和首条有效数据。同型号探头无需重新核对协议。</p>}
   <div className="onboarding-actions"><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void load()}>重新读取接入资料</button></div>
   {!canStart&&!job&&<p className="boundary-note">{!canWrite?'该塘已停用，不能新增探头':initialReadinessText(options.readiness.reason_code)}</p>}
   {job&&<><h2>{job.name}</h2><p>{job.model.model_name} · {job.point.name}</p>{job.phase!=='DRAFT'&&<><InitialResult job={job} unavailable={statusUnavailable}/>{job.phase==='CONFIGURED'&&<p className="onboarding-auto-note" role="status">配置已保存，正在自动跟进。无需再次保存或新建探头；断线和读取失败不会被当作接入完成。</p>}<button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void refreshJob()}>刷新本次同步状态</button></>}</>}
   {!job||job.can_edit&&!job.read_only?<section className="onboarding-form">
    <fieldset className="collection-fields" disabled={busy||uncertain!==null||!(job?canEdit:canStart)} onChange={invalidate}>
     {!job&&<><label>探头型号<select value={modelKey} onChange={event=>{setModelKey(event.target.value);setChannels(options.models.find(item=>initialModelKey(item)===event.target.value)?.outputs.map(item=>item.channel_key)??[])}}><option value="">请选择已发布型号</option>{options.models.map(item=><option key={initialModelKey(item)} value={initialModelKey(item)}>{item.manufacturer?item.manufacturer+' · ':''}{item.model_name}（版本 {item.version}）</option>)}</select></label>{!options.models.length&&<p>暂无可用的已发布型号</p>}
      <label>安装测点<select value={pointId} onChange={event=>setPointId(event.target.value)}><option value="">请选择测点</option>{points.map(item=><option key={item.point_id} value={item.point_id}>{item.name}</option>)}<option value="new">新建测点</option></select></label>
      {pointId==='new'&&<label>新测点名称<input value={pointName} maxLength={120} onChange={event=>setPointName(event.target.value)}/></label>}
     </>}
     <div><label>探头当前实际地址<input type="number" min={1} max={247} value={address} aria-describedby="initial-address-note" onChange={event=>setAddress(event.target.value)}/></label><small id="initial-address-note">盒子按此地址读取，不会修改探头硬件地址。</small></div>
     {options.buses.length>1&&busField}
     <details className="onboarding-advanced"><summary>高级设置</summary>
      {!job&&<label>新探头名称<input maxLength={120} value={name||defaultName} onChange={event=>setName(event.target.value)}/></label>}
      {options.buses.length===1&&busField}
      <label>采样周期（秒，{options.limits.min_interval_seconds}–{options.limits.max_interval_seconds}）<input type="number" min={options.limits.min_interval_seconds} max={options.limits.max_interval_seconds} value={interval} onChange={event=>setInterval(event.target.value)}/></label>
      <fieldset><legend>本次采集指标</legend>{chosenModel?.outputs.map(item=><label className="confirm-line" key={item.channel_key}><input type="checkbox" checked={channels.includes(item.channel_key)} onChange={event=>setChannels(prior=>event.target.checked?[...prior,item.channel_key]:prior.filter(key=>key!==item.channel_key))}/>{item.metric_name}（{item.unit}）</label>)}</fieldset>
     </details>
    </fieldset>
    {blocker&&!busy&&!uncertain&&<p role="status">{blocker}</p>}
    <div className="onboarding-actions"><button className="secondary" disabled={busy||uncertain!==null} onClick={reset}>{job&&uncertain===null?'接入另一只探头':'重新填写'}</button>
     {!job||job.phase==='DRAFT'?<button className="primary" disabled={busy||!canWrite||(!uncertain&&(!!blocker||!(job?canEdit:canStart)))} onClick={uncertain==='save'?save:add}>{busy?'正在提交…':retryText}</button>:<><button className="secondary" disabled={busy||uncertain!==null||!canEdit||!!blocker} onClick={check}>检查本次调整</button><button className="primary" disabled={busy||!canEdit||!preview||(!uncertain&&!!blocker)} onClick={save}>{uncertain==='save'?'重试确认保存结果':'保存并同步'}</button></>}
    </div>
   </section>:<>{job.new_device_config?<p><Identifier value={String(job.new_device_config.bus_id??'—')}/> · 地址 {job.new_device_config.modbus_address} · {job.new_device_config.interval_seconds} 秒</p>:<p>本次接入任务仅可查看</p>}<div className="onboarding-actions"><button className="secondary" disabled={busy||uncertain!==null} onClick={reset}>接入下一只探头</button></div></>}
  </>}
  {!!page?.items.length&&<details className="onboarding-resume"><summary>本人的接入任务</summary>{page.items.map(item=><div className="onboarding-task-row" key={item.initialization_id}><span className="onboarding-task-identity"><strong>{item.name}</strong><small>{connectionText(item)}</small><small>{phaseText(item)}</small></span><button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void open(item)}>查看本次任务</button></div>)}{page.has_more&&<button className="secondary" disabled={busy||uncertain!==null} onClick={()=>void more()}>读取更多记录</button>}</details>}
 </>
}

function InitialResult({job,unavailable=false}:{job:InitialJob;unavailable?:boolean}){
 const businessTimezone=useBaseBusinessTimezone()
 const permission=usePermissionCheck()
 const complete=initialComplete(job),ack=job.acceptance.accepted_ack&&!!job.acceptance.ack_at,sample=job.acceptance.valid_sample&&!!job.acceptance.sample_observed_at
 const ackFailure=({REJECTED:'盒子拒绝了本次配置',FAILED:'设备报告配置应用失败',ROLLED_BACK:'设备报告配置已回滚'} as Record<string,string>)[job.diagnostics?.ack_status??'']??(job.configuration.sync_status==='FAILED'?'设备同步失败':'')
 const ackText=ackFailure?(ack?'已有配置应用确认；':'')+ackFailure:ack?'设备已确认':['APPLIED','APPLIED_WITH_WARNINGS'].includes(job.configuration.application_state)?'等待本次有效设备确认':initialSyncText(job.configuration.application_state)
 const time=(value:string|null)=>value?baseSampleTime(value,businessTimezone):'尚未确认'
 return <>
  <div className="initial-progress" role="status">
    <strong>{complete?'本次首次接入已完成':unavailable?'暂时无法核实接入状态':'尚未完成'}</strong>
    <ol aria-label="本次接入进度">
      <li data-done={job.phase!=='DRAFT'}><strong>保存配置</strong><span>{job.phase==='DRAFT'?'尚未保存':'已保存'}</span></li>
      <li data-done={ack&&!ackFailure&&!unavailable}><strong>设备确认</strong><span>{unavailable?'暂时无法核实':job.phase==='DRAFT'?'尚未提交':ackText}</span></li>
      <li data-done={sample&&(!unavailable||complete)}><strong>有效采样</strong><span>{unavailable&&!complete?'暂时无法核实':sample?'本探头有效数据已入库':'等待本探头有效采样'}</span>{sample&&(!unavailable||complete)&&<small>{time(job.acceptance.sample_observed_at)}</small>}</li>
    </ol>
  </div>
  {!unavailable&&!complete&&ackFailure&&<p role="alert">{ack?'本次配置曾有应用确认，但最新回执异常。':'尚未取得本次配置的有效应用确认。'}请保留任务，核对盒子状态后再调整；不要重复新建探头。</p>}
  {!unavailable&&!complete&&ack&&!ackFailure&&!(job.diagnostics?.channels.length)&&<p role="status">盒子已确认配置，正在等待本探头有效采样。若持续无数据，请核对探头供电、接线和实际地址。</p>}
  {!unavailable&&!complete&&job.diagnostics?.channels.map(channel=>{
   const stale=Date.now()-Date.parse(channel.reported_at)>Math.max(90000,(job.new_device_config?.interval_seconds??30)*3000)
   const label=job.model.outputs.find(output=>output.channel_key===channel.channel_key)?.metric_name
   const status=channel.status==='TIMEOUT'?'探头没有回复，请核对供电、接线和实际地址':channel.status==='READ_ERROR'?'读取异常，请核对探头接线、型号和通信参数':channel.status==='DISABLED'?'本指标采集已停用':'探头有回复，正在核对有效入库'
   return <p key={channel.channel_key} role="status">{label}：{stale?'上次回报，当前状态待核对；':''}{status}。<small>回报时间：{time(channel.reported_at)}</small></p>
  })}
  {!unavailable&&!complete&&job.diagnostics&&<details><summary>查看本次排查依据</summary><p>状态核对时间：{time(job.diagnostics.checked_at)}</p>{job.diagnostics.ack_error_code&&<p>设备回执代码：{job.diagnostics.ack_error_code}</p>}{job.diagnostics.channels.filter(channel=>channel.error_code).map(channel=><p key={channel.channel_key}>{job.model.outputs.find(output=>output.channel_key===channel.channel_key)?.metric_name}：{channel.error_code}</p>)}</details>}
  {complete&&job.first_sample&&<section className="boundary-note" aria-label="首次入库样本"><h3>首次入库样本（固定记录）</h3><p>{job.model.outputs.find(output=>output.channel_key===job.first_sample!.channel_key)?.metric_name}：<strong>{job.first_sample.value.toLocaleString(undefined,{maximumFractionDigits:6})} {job.first_sample.unit}</strong></p><p title={job.first_sample.observed_at}>采样时间：{time(job.first_sample.observed_at)}</p><p>{job.first_sample.quality==='SUSPECT'?'读数需核对；':''}技术接入已完成，测量准确性仍需现场确认。此记录不会随实时数据刷新。</p></section>}
  {complete&&!job.first_sample&&<p role="status">首条有效样本已入库，样本明细暂未读取。</p>}
  {complete&&permission('/screens/'+job.station_id+'/snapshot','GET',false)&&<a className="primary onboarding-screen-link" href={'/screens/base/'+encodeURIComponent(job.station_id)+'?unit_id='+encodeURIComponent(job.unit_id)}>查看本塘数据</a>}
  {job.acceptance.test_only===true&&<p className="boundary-note">本地测试接入记录</p>}
  <details><summary>查看接入依据</summary><dl><dt>配置版本</dt><dd>目标 {job.configuration.target_revision??'—'} / 实际 {unavailable?'—':job.configuration.reported_revision??'未回报'}</dd><dt>本次设备确认时间</dt><dd>{time(job.acceptance.ack_at)}</dd><dt>本探头有效采样时间</dt><dd>{time(job.acceptance.sample_observed_at)}</dd><dt>首次接入完成时间</dt><dd>{time(job.acceptance.completed_at)}</dd></dl></details>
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
  {selected?<><h3>{selected.name}</h3><p>{selected.model.model_name} · {selected.point.name}</p><InitialResult job={selected}/>{selected.new_device_config&&<p>原接入总线 <Identifier value={String(selected.new_device_config.bus_id??'—')}/> · 地址 {selected.new_device_config.modbus_address} · 周期 {selected.new_device_config.interval_seconds} 秒</p>}<div className="mutation-footer"><button className="secondary" disabled={loading} onClick={()=>setSelected(null)}>返回接入记录</button><button className="secondary" disabled={loading} onClick={()=>void open(selected)}>重新读取本条记录</button></div></>:page&&<><p>已读取 {page.items.length} 条{page.has_more?'，仍有更多记录':''}</p><div className="table-frame"><table><thead><tr><th>新探头</th><th>型号与测点</th><th>接入地址</th><th>首次接入状态</th><th>操作</th></tr></thead><tbody>{page.items.map(item=><tr key={item.initialization_id}><td>{item.name}</td><td>{item.model.model_name} · {item.point.name}</td><td>{connectionText(item)}</td><td>{phaseText(item)}</td><td><button className="secondary" disabled={loading} onClick={()=>void open(item)}>查看接入记录</button></td></tr>)}</tbody></table></div>{page.has_more&&<button className="secondary" disabled={loading} onClick={()=>void load(page.next_cursor!)}>读取更多接入记录</button>}{!page.items.length&&!loading&&!error&&<p className="boundary-note">本塘暂无本人的接入记录</p>}</>}
 </section>
}
