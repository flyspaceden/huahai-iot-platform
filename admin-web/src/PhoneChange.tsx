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
  const run=async(task:()=>Promise<void>)=>{setBusy(true);setError('');try{await task()}catch(e){setError(phoneErrorMessage(e))}finally{setBusy(false)}}
  const changed=()=>{
    adminApi.clearLocalSession()
    window.dispatchEvent(new Event('huahai-admin-session-ended'))
    if(typeof BroadcastChannel!=='undefined'){const channel=new BroadcastChannel('huahai-session-state');channel.postMessage('logout');channel.close()}
  }
  return <><button className="text-button" onClick={()=>setOpen(!open)}>绑定/更换手机号</button>{open&&<section className="phone-change" aria-label="手机号安全设置"><h2>绑定或更换手机号</h2><p>请在重新登录后的 5 分钟内操作。高权限账号仍需完成独立身份验证。成功后当前及旧会话失效，请用新手机号重新登录。</p><form onSubmit={e=>{e.preventDefault();void run(async()=>{const r=await request<{status:string}>('/auth/phone/change',{method:'POST',body:JSON.stringify({challenge_id:challenge,code,...(mfaCode?{mfa_code:mfaCode}:{})})});if(r.status!=='SIGN_IN_REQUIRED')throw new Error('响应未确认手机号更新');changed()})}}><label>新手机号<input type="tel" autoComplete="tel" value={phone} onChange={e=>{setPhone(e.target.value);setChallenge('');setCode('')}}/></label><button type="button" disabled={busy||!phone.trim()} onClick={()=>void run(async()=>{const r=await request<{challenge_id:string}>('/auth/sms/challenges',{method:'POST',body:JSON.stringify({phone:phone.startsWith('+')?phone:`+86${phone}`,purpose:'CHANGE_PHONE'})});setChallenge(r.challenge_id);setNotice('已向新手机号请求验证码，请完成验证。')})}>获取换绑验证码</button><label>新手机号验证码<input value={code} autoComplete="one-time-code" onChange={e=>setCode(e.target.value)}/></label><label>身份验证器验证码（已启用二次验证的账号必填）<input inputMode="numeric" maxLength={6} value={mfaCode} onChange={e=>setMfaCode(e.target.value.replace(/\D/g,''))}/></label><button type="submit" disabled={busy||!challenge||!code}>确认换绑并重新登录</button></form>{notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}<button onClick={()=>{setOpen(false);setCode('');setChallenge('');setPhone('');setMfaCode('')}}>关闭</button></section>}</>
}
