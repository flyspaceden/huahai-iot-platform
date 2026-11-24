import { useState } from 'react'
import { phoneErrorMessage } from './phoneErrors'
import { request } from './api/http'
import { adminApi } from './api'
export default function PhoneChange() {
  const [open,setOpen]=useState(false)
  const [phone,setPhone]=useState('')
  const [code,setCode]=useState('')
  const [mfaCode,setMfaCode]=useState('')
  const [challenge,setChallenge]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  // 动态验证码一栏只在服务端明确要求（返回 MFA_CODE_REQUIRED）后才出现；不要求时界面上看不到它
  const [mfaNeeded,setMfaNeeded]=useState(false)
  // 统一成 +861XXXXXXXXXX：发验证码和确认更换用同一个号码（服务端按摘要与验证码记录核对）
  const fullPhone=()=>{const compact=phone.replace(/[\s-]/g,'').replace(/^\+?86/,'');return `+86${compact}`}
  const reason=(e:unknown)=>e&&typeof e==='object'&&'reasonCode' in e?String(e.reasonCode):e instanceof Error?e.message:''
  const run=async(task:()=>Promise<void>)=>{setBusy(true);setError('');try{await task()}catch(e){if(reason(e)==='MFA_CODE_REQUIRED')setMfaNeeded(true);setError(phoneErrorMessage(e))}finally{setBusy(false)}}
  const changed=()=>{
    adminApi.clearLocalSession()
    window.dispatchEvent(new Event('huahai-admin-session-ended'))
    if(typeof BroadcastChannel!=='undefined'){const channel=new BroadcastChannel('huahai-session-state');channel.postMessage('logout');channel.close()}
  }
  return <><button className="text-button" onClick={()=>setOpen(!open)}>更换手机号</button>{open&&<section className="phone-change" aria-label="更换手机号"><h2>更换手机号</h2><p>请在重新登录后的 5 分钟内操作。成功后当前及旧会话失效，请用新手机号重新登录。</p><form onSubmit={e=>{e.preventDefault();void run(async()=>{const r=await request<{status:string}>('/auth/phone/change',{method:'POST',body:JSON.stringify({challenge_id:challenge,code,phone:fullPhone(),...(mfaCode?{mfa_code:mfaCode}:{})})});if(r.status!=='SIGN_IN_REQUIRED')throw new Error('响应未确认手机号更新');changed()})}}><label>新手机号<input type="tel" autoComplete="tel" value={phone} onChange={e=>{setPhone(e.target.value);setChallenge('');setCode('')}}/></label><button type="button" disabled={busy||!phone.trim()} onClick={()=>void run(async()=>{const r=await request<{challenge_id:string}>('/auth/sms/challenges',{method:'POST',body:JSON.stringify({phone:fullPhone(),purpose:'CHANGE_PHONE'})});setChallenge(r.challenge_id);setNotice('已向新手机号请求验证码，请完成验证。')})}>获取换绑验证码</button><label>新手机号验证码<input value={code} autoComplete="one-time-code" onChange={e=>setCode(e.target.value)}/></label>{mfaNeeded&&<label>六位动态验证码<input inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={mfaCode} onChange={e=>setMfaCode(e.target.value.replace(/\D/g,''))}/></label>}<button type="submit" disabled={busy||!challenge||!code}>确认换绑并重新登录</button></form>{notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}<button onClick={()=>{setOpen(false);setCode('');setChallenge('');setPhone('');setMfaCode('');setMfaNeeded(false)}}>关闭</button></section>}</>
}
