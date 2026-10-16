import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Pond, PondCheck, PondProfile } from './ponds'

export default function PondStandards({pond,datasetId,stationId,version,canEdit,onSaved}:{pond:Pond;datasetId:string;stationId:string;version:number;canEdit:boolean;onSaved:(profile:PondProfile,version:number)=>void}) {
  const [check,setCheck]=useState<PondCheck|null>(null),[error,setError]=useState(''),[saving,setSaving]=useState(false),[refresh,setRefresh]=useState(0)
  const [profile,setProfile]=useState<PondProfile>(pond.profile??{water_type:'UNCONFIRMED',point_id:null})
  const generation=useRef(0),pending=useRef<{json:string;key:string}|null>(null)
  const currentCheck=check?.dataset_id===datasetId&&check.pond_id===pond.pond_id&&check.station_id===stationId?check:null
  const shownProfile=currentCheck?profile:pond.profile??{water_type:'UNCONFIRMED',point_id:null}
  useEffect(()=>{
    const current=++generation.current
    setCheck(null);setError('');setSaving(false);setProfile(pond.profile??{water_type:'UNCONFIRMED',point_id:null})
    let inFlight=false
    const read=async()=>{if(inFlight)return;inFlight=true;try{
      const value=await adminApi.read<PondCheck>(`/remote-sensing/${encodeURIComponent(datasetId)}/pond-check/${pond.pond_id}`)
      if(value.dataset_id!==datasetId||value.pond_id!==pond.pond_id||value.station_id!==stationId||!Array.isArray(value.readings)||!Array.isArray(value.points))throw new Error('测点身份不匹配')
      if(current===generation.current){setCheck(value);setError('')}
    }catch{if(current===generation.current){setCheck(null);setError('实测标准提示读取失败，未将缺测显示为正常。')}}finally{inFlight=false}}
    void read()
    const timer=setInterval(()=>{if(!document.hidden)void read()},60000)
    return()=>{generation.current++;clearInterval(timer)}
  },[datasetId,stationId,pond.pond_id,version,refresh])
  async function save(){
    const current=generation.current
    const body={expected_version:version,pond_id:pond.pond_id,water_type:profile.water_type,point_id:profile.point_id},json=JSON.stringify(body)
    if(pending.current?.json!==json)pending.current={json,key:crypto.randomUUID()}
    setSaving(true);setError('')
    try{
      const value=await adminApi.mutate<{pond_id:string;profile:PondProfile;boundary_version:number}>(`/remote-sensing/${encodeURIComponent(datasetId)}/pond-profile`,'POST',body,{idempotencyKey:pending.current.key})
      if(value.pond_id!==pond.pond_id||!Number.isInteger(value.boundary_version))throw new Error('保存结果身份不匹配')
      if(current===generation.current){pending.current=null;onSaved(value.profile,value.boundary_version)}
    }catch{if(current===generation.current)setError('保存未确认，请重试；版本冲突时重新打开弹窗后再保存。')}
    finally{if(current===generation.current)setSaving(false)}
  }
  return <section className="rs-pond-standards" aria-label="实测国标参考预警"><h3>实测国标参考预警</h3><p><a href="https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/199003/t19900301_66502.shtml" target="_blank" rel="noreferrer">GB 11607-1989 渔业水质标准</a></p>
    {canEdit&&pond.verification==='CONFIRMED'&&<div className="rs-pond-profile"><label>本塘水体类型<select value={shownProfile.water_type} disabled={saving||!currentCheck} onChange={e=>setProfile(p=>({...p,water_type:e.target.value as PondProfile['water_type']}))}><option value="UNCONFIRMED">待确认</option><option value="FRESH">淡水</option><option value="BRACKISH">咸淡水</option></select></label><label>关联本塘测点<select value={shownProfile.point_id??''} disabled={saving||!currentCheck} onChange={e=>setProfile(p=>({...p,point_id:e.target.value||null}))}><option value="">未关联</option>{currentCheck?.points.map(p=><option key={p.point_id} value={p.point_id}>{p.name}</option>)}</select></label><button disabled={saving||!currentCheck} onClick={()=>void save()}>{saving?'正在保存…':'保存类型与测点'}</button></div>}
    {pond.verification!=='CONFIRMED'&&<p>确认塘界后，可设置水体类型并关联本塘测点。</p>}
    {error&&<p role="alert">{error}<button onClick={()=>setRefresh(r=>r+1)}>重新核验实测</button></p>}
    {!currentCheck&&!error&&<p role="status">正在核对本塘测点…</p>}
    {currentCheck&&<><p>{currentCheck.message}</p>{currentCheck.readings.map(r=><article className="rs-standard-reading" data-status={r.status} key={r.channel_id}><strong>{r.metric_code===41202?'水体pH':'溶解氧'} · {r.value??'—'} {r.unit==='—'?'':r.unit}</strong><small>{r.status==='WARNING'?'国标限值预警':r.status==='ATTENTION'?'需关注':r.status==='INSUFFICIENT'?'证据不足':'本次未触及瞬时限值'}</small><p>{r.message}</p>{r.clause&&<small>{r.clause}</small>}<small>实测采样 {r.observed_at?.replace('T',' ').slice(0,19)}（UTC）</small></article>)}{currentCheck.background&&<><small>后台核验 {currentCheck.background.latest?.checked_at?.replace('T',' ').slice(0,19)??'尚无记录'}（UTC）{!currentCheck.background.fresh?' · 等待有效新核验':''}</small><details><summary>预警与核验记录 · 最近 {currentCheck.background.events.length} 条</summary>{currentCheck.background.events.length===0?<p>尚无本塘后台核验记录；设置类型和关联测点后自动开始。</p>:currentCheck.background.events.map(e=><article className="rs-standard-reading" key={e.event_id}><strong>{e.kind==='PROFILE_CHANGED'?'配置变更':e.kind==='RECOVERED'?'实测恢复至瞬时范围':e.kind==='WARNING'?'国标限值预警':e.kind==='ATTENTION'?'需关注':e.kind==='INSUFFICIENT'?'证据不足':'本次未触及瞬时限值'}</strong><small>{e.checked_at.replace('T',' ').slice(0,19)}（UTC，历史核验）</small>{e.readings.map(r=><p key={r.channel_id}>{r.message}</p>)}</article>)}</details></>}
      <small>仅单位、标定、质量和时效通过的实测值参与判定。咸淡水不自动套淡水pH限值；遥感指数和反射率不参与国标超标判断。由后台独立核验并留存状态变化，不发送短信或控制设备。</small></>}
  </section>
}
