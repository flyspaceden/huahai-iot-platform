import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import './gateway-network.css'

type State = { version: number; supported: boolean; ready: boolean; online: boolean; current_mode: 'WIFI' | 'LTE' | null; device_busy: boolean; maintenance_busy?: boolean; request_id: string | null; requested_mode: string | null; ssid: string | null; status: string | null; reported_at: string | null }
type Payload = { request_id: string; expected_version: number; mode: 'WIFI' | 'LTE'; ssid: string; password: string }
const labels: Record<string, string> = { PENDING: '等待盒子接收', RESERVED: '正在准备切换', SENT: '等待盒子通过新网络确认', APPLIED: '切换已生效', ROLLED_BACK: '切换失败，已恢复原方式', EXPIRED: '尚未确认切换，请核对当前方式' }
const active = new Set(['PENDING', 'RESERVED', 'SENT'])
export default function GatewayNetworkSettings({ gatewayId, canEdit }: { gatewayId: string; canEdit: boolean }) {
  const [state, setState] = useState<State | null>(null)
  const [mode, setMode] = useState<'WIFI' | 'LTE'>('LTE')
  const [ssid, setSsid] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [uncertain, setUncertain] = useState(false)
  const sent = useRef<Payload | null>(null)
  const lock = useRef(false)
  const scope = useRef(0)
  const path = `/gateways/${gatewayId}/network-settings`
  useEffect(() => {
    const generation = ++scope.current; let live = true
    setState(null); setSsid(''); setPassword(''); setError(''); sent.current = null; setUncertain(false)
    if (adminApi.mode !== 'api') return
    const load = async () => {
      try {
        const value = await adminApi.read<State>(path)
        if (!live || generation !== scope.current) return
        setState(value)
        if (sent.current && (value.request_id === sent.current.request_id || value.version > sent.current.expected_version)) {
          if (value.request_id !== sent.current.request_id) setError('联网设置已被其他操作更新，请核对当前方式后再切换。')
          sent.current = null; setPassword(''); setUncertain(false)
        }
      } catch { if (live && generation === scope.current) setError('网络切换服务暂不可用，请稍后刷新。') }
    }
    void load(); const timer = window.setInterval(() => { void load() }, 5000)
    return () => { live = false; clearInterval(timer) }
  }, [path])
  useEffect(() => {
    if (!refresh || adminApi.mode !== 'api') return
    const generation = scope.current
    void adminApi.read<State>(path).then(value => { if (generation === scope.current) setState(value) }).catch(() => { if (generation === scope.current) setError('未能刷新联网状态。') })
  }, [refresh, path])
  const bytes = (value: string) => new TextEncoder().encode(value).length
  const valid = mode === 'LTE' || (bytes(ssid) >= 1 && bytes(ssid) <= 32 && bytes(password) >= 8 && bytes(password) <= 63 && !/[\x00-\x1f\x7f]/.test(ssid + password))
  const editable = canEdit && !!state?.supported && state.online && state.ready && !state.device_busy && !active.has(state.status ?? '')
  const submit = async () => {
    if (!canEdit || !state || lock.current || (!sent.current && (!editable || !valid))) return
    const generation = scope.current
    if (!sent.current) sent.current = { request_id: crypto.randomUUID(), expected_version: state.version, mode, ssid: mode === 'WIFI' ? ssid : '', password: mode === 'WIFI' ? password : '' }
    lock.current = true; setBusy(true); setError('')
    try {
      const value = await adminApi.mutate<State>(path, 'POST', sent.current, { idempotencyKey: sent.current.request_id })
      if (generation === scope.current) { setState(value); sent.current = null; setPassword(''); setUncertain(false) }
    } catch {
      if (generation === scope.current) { setUncertain(true); setError('提交结果尚未确认。可刷新查看，或重试同一次提交。') }
    } finally { lock.current = false; if (generation === scope.current) setBusy(false) }
  }
  const frozen = busy || uncertain || !editable
  return <section className="network-settings" aria-labelledby="network-settings-title">
    <header><div><h2 id="network-settings-title">联网方式</h2><p>切换后，盒子重新连接平台才算生效；连接失败会尝试恢复原方式。</p></div><button className="secondary" disabled={busy} onClick={() => setRefresh(v => v + 1)}>刷新联网状态</button></header>
    <div className="network-state"><span>当前联网方式<strong>{!state?.online ? '等待在线回报' : state.current_mode === 'WIFI' ? 'Wi-Fi' : state.current_mode === 'LTE' ? '4G' : '尚未确认'}</strong></span><span>本次切换<strong>{labels[state?.status ?? ''] ?? '暂无切换请求'}</strong></span></div>
    {state && !state.supported && <p className="boundary-note">当前仅支持 ED1 V2／2.1.6；盒子需先运行支持后台切换的采集程序。</p>}
    {state?.supported && !state.online && <p className="boundary-note">盒子离线，恢复联网后才能下发新的切换设置。</p>}
    {state?.maintenance_busy && <p className="boundary-note">盒子正在试采、改址或等待改址核对，完成后才能切换网络。</p>}
    <fieldset disabled={frozen}><legend>选择要使用的网络</legend><div className="network-options">
      <label className={mode === 'WIFI' ? 'selected' : ''}><input type="radio" name={`network-${gatewayId}`} value="WIFI" checked={mode === 'WIFI'} onChange={() => setMode('WIFI')} /><strong>Wi-Fi</strong><span>使用现场无线网络</span></label>
      <label className={mode === 'LTE' ? 'selected' : ''}><input type="radio" name={`network-${gatewayId}`} value="LTE" checked={mode === 'LTE'} onChange={() => setMode('LTE')} /><strong>4G</strong><span>使用盒子里的 SIM 卡</span></label>
    </div>{mode === 'WIFI' && <div className="network-wifi"><label>Wi-Fi 名称<input value={ssid} autoComplete="off" onChange={e => setSsid(e.target.value)} /></label><label>Wi-Fi 密码<input type="password" value={password} autoComplete="new-password" onChange={e => setPassword(e.target.value)} /></label></div>}</fieldset>
    {error && <p className="form-error" role="alert" aria-label="联网切换错误">{error}</p>}
    <button className="primary" disabled={!canEdit || busy || (!uncertain && (!editable || !valid))} onClick={() => { void submit() }}>{busy ? '正在提交…' : uncertain ? '重试同一次提交' : mode === 'WIFI' ? '切换到 Wi-Fi' : '切换到 4G'}</button>
  </section>
}
