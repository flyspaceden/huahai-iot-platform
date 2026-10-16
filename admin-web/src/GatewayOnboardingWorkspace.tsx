import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Station } from './types'
import { GatewaySerial } from './gatewaySerial'
import type { DeviceProbe, Installation } from './gatewaySerial'
import './gateway-onboarding.css'

type Session = { id: string; gateway_id: string; station_id: string; phase: string; version: number; name: string; install_position: string; error_code: string | null; ready_at: string | null }
type Bundle = { bundle_id: string; hardware: string; vendor_firmware: string; version: string }
const labels: Record<string, string> = { DRAFT: '等待连接盒子', DETECTED: '设备检测通过', PROVISIONING: '正在准备设备身份', INSTALL_READY: '可以开始安装', INSTALLING: '安装尚待确认', WAITING_DEVICE: '等待盒子上线', READY: '网关已就绪', CANCEL_PENDING: '正在取消接入', CANCELLED: '已取消', EXPIRED: '接入会话已过期' }
const final = new Set(['READY', 'CANCELLED', 'EXPIRED'])
const reason = (e: unknown) => {
  const code = e && typeof e === 'object' && 'reasonCode' in e ? String(e.reasonCode) : ''
  if (code.startsWith('AUTH_SESSION_')) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录后继续。' }
  return ({ ONBOARDING_NOT_CONFIGURED: '网关自助接入服务尚未配置。', ONBOARDING_DELIVERY_DISABLED: '安装服务尚未配置。', ONBOARDING_EXISTING_GATEWAY: '这台网关已有接入身份，请使用维护流程。', ONBOARDING_HARDWARE_ALREADY_BOUND: '盒子已有绑定，请核对目标设备。', VERSION_CONFLICT: '接入进度已变化，正在刷新，请核对后继续。', ONBOARDING_SESSION_CLOSED: '会话已完成、取消或过期，请刷新查看。' }[code] ?? (e instanceof Error ? e.message : '请求结果尚未确认，请使用原步骤重试。'))
}
const token = () => btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(48)))).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '')

export default function GatewayOnboardingWorkspace({ station, roles, onReady }: { station?: Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>; roles: string[]; onReady: () => void }) {
  return <Onboarding key={station?.id ?? 'none'} station={station} roles={roles} onReady={onReady} />
}
function Onboarding({ station, roles, onReady }: { station?: Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>; roles: string[]; onReady: () => void }) {
  const [sessions, setSessions] = useState<Session[]>([]), [session, setSession] = useState<Session | null>(null)
  const [bundles, setBundles] = useState<Bundle[]>([]), [bundleId, setBundleId] = useState('')
  const [name, setName] = useState(''), [position, setPosition] = useState(''), [sn, setSn] = useState('')
  const [probe, setProbe] = useState<DeviceProbe | null>(null), [busy, setBusy] = useState(false)
  const [error, setError] = useState(''), [progress, setProgress] = useState(''), [loading, setLoading] = useState(true)
  const [confirmed, setConfirmed] = useState(false)
  const driver = useRef<GatewaySerial | null>(null), alive = useRef(true), running = useRef(false)
  const keys = useRef(new Map<string, string>()), delivery = useRef<{ session: string; token: string } | null>(null)
  const permission = usePermissionCheck()
  const enabled = adminApi.mode === 'api' && !!station?.id && permission('/gateway-onboardings', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  const state = useRef(session); state.current = session
  const request = async <T,>(path: string, body: Record<string, unknown>, version?: number) => {
    const encoded = new TextEncoder().encode(JSON.stringify(body))
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', encoded))).map(v => v.toString(16).padStart(2, '0')).join('')
    const identity = path + digest
    if (!keys.current.has(identity)) keys.current.set(identity, crypto.randomUUID())
    return adminApi.mutate<T>(path, 'POST', body, { version, idempotencyKey: keys.current.get(identity) })
  }
  const refresh = async () => {
    if (!station?.id || adminApi.mode !== 'api') { setLoading(false); return }
    try {
      const [list, releases] = await Promise.all([adminApi.read<Session[]>(`/gateway-onboardings?station_id=${station.id}`), adminApi.read<Bundle[]>('/gateway-install-bundles')])
      if (!alive.current) return
      setSessions(list); setBundles(releases)
      if (state.current) { const fresh = list.find(s => s.id === state.current?.id); if (fresh) setSession(fresh) }
    } catch (e) { if (alive.current) setError(reason(e)) }
    finally { if (alive.current) setLoading(false) }
  }
  useEffect(() => {
    alive.current = true; void refresh()
    const timer = setInterval(() => { if (!running.current) void refresh() }, 5000)
    return () => { alive.current = false; clearInterval(timer); void driver.current?.close(); driver.current = null; delivery.current = null; keys.current.clear() }
  }, [])
  const act = async (work: () => Promise<void>) => {
    if (running.current || !enabled) return
    running.current = true; setBusy(true); setError('')
    try { await work() } catch (e) { if (alive.current) setError(reason(e)) }
    finally { running.current = false; if (alive.current) { setBusy(false); await refresh() } }
  }
  const change = async (kind: string, body: Record<string, unknown> = {}) => {
    const current = state.current
    if (!current) throw new Error('请先选择接入会话。')
    const next = await request<Session>(`/gateway-onboardings/${current.id}/${kind}`, { expected_version: current.version, ...body }, current.version)
    if (alive.current) { setSession(next); state.current = next }
    return next
  }
  const connect = () => {
    if (!enabled || busy) return
    // 在点击内立即发起端口选择，保留浏览器用户手势。
    const selected = GatewaySerial.select()
    void act(async () => {
      await driver.current?.close(); driver.current = null
      const serial = await selected
      if (!alive.current) { await serial.close(); return }
      driver.current = serial
      const value = await serial.probe()
      if (!alive.current) { await serial.close(); return }
      setProbe(value)
      if (value.slot_recovery_required) throw new Error('盒子应用槽需要维护恢复，普通接入已暂停。')
      if (value.hardware !== 'ED1-V2' || value.vendor_firmware !== '2.1.6') throw new Error('当前首版仅支持已核验的 ED1 V2、固件 2.1.6。')
      const current = state.current
      if (current?.phase === 'DRAFT') {
        await change('probe', { hardware: value.hardware, vendor_firmware: value.vendor_firmware, uid: value.uid, free_bytes: value.free_bytes, existing_identity: value.existing_identity, previous_session_id: value.identity_session ?? value.marker ?? null })
      }
      setProgress('盒子已连接，请核对型号和所属基地。')
    })
  }
  const install = () => void act(async () => {
    const current = state.current
    if (!current || !driver.current || !confirmed) return
    if (!delivery.current || delivery.current.session !== current.id) delivery.current = { session: current.id, token: token() }
    const payload = await request<{ session: Session; installation: Installation }>(`/gateway-onboardings/${current.id}/delivery`, { expected_version: current.version, delivery_token: delivery.current.token }, current.version)
    if (!alive.current) return
    setSession(payload.session); state.current = payload.session
    try {
      await driver.current.install(payload.installation, text => { if (alive.current) setProgress(text) })
      // 不留存安装响应；秘密只在本轮内存及串口缓冲中短暂存在。
      await driver.current.close(); driver.current = null
      if (alive.current) await change('installation-report', { success: true })
    } catch (e) {
      await driver.current?.close(); driver.current = null
      throw e
    } finally { delivery.current = null; if (alive.current) { setProbe(null); setConfirmed(false) } }
  })
  return <section className="page-section gateway-onboarding">
    <header className="page-title"><div><h1>新增网关接入</h1><p>{station?.name ?? '请先选择基地'}：连接一次 USB，后台引导安装；后续配置和升级通过网络完成。</p></div><button className="secondary" disabled={busy || loading} onClick={() => void refresh()}>刷新进度</button></header>
    {!enabled && <p className="boundary-note">请使用有基地管理权限的账号，在正式 API 环境中操作。</p>}
    {loading && <p role="status">正在读取接入会话…</p>}
    {error && <p role="alert" className="form-error">{error}</p>}
    {enabled && !session && <form onSubmit={e => { e.preventDefault(); void act(async () => { const s = await request<Session>('/gateway-onboardings', { station_id: station!.id!, name: name.trim(), install_position: position.trim(), serial_no: sn.trim() || null }); if (alive.current) { setSession(s); state.current = s } }) }}>
      <div className="onboarding-fields"><label>网关名称<input required maxLength={120} value={name} disabled={busy} onChange={e => setName(e.target.value)} /></label><label>基地内安装位置（选填）<input maxLength={200} placeholder="例如：1号鱼塘泵房、2号温室入口" value={position} disabled={busy} onChange={e => setPosition(e.target.value)} /><small>填写盒子在所选基地内的具体位置。</small></label><label>机身序列号（选填）<input maxLength={128} value={sn} disabled={busy} onChange={e => setSn(e.target.value)} /></label></div><button className="primary" disabled={busy || !name.trim() || !bundles.length}>创建接入档案</button>
      {!bundles.length && !loading && <p>尚无已核验的安装版本，管理员需先配置安装服务。</p>}
    </form>}
    {session && <div className="onboarding-current"><h2>{session.name}</h2><p>所属基地：{station?.name}；位置：{session.install_position || '尚未填写'}</p><p role="status" className="onboarding-state">{labels[session.phase] ?? '状态待核对'}</p>
      <ol className="onboarding-steps"><li>创建档案</li><li>连接并检测盒子</li><li>准备独立身份</li><li>安装并自动上线</li></ol>
      {session.error_code && <p role="alert">上一步尚未完成，请保留本次会话继续处理。</p>}
      {busy && <button className="secondary" onClick={() => { void driver.current?.close(); setProgress('现场操作正在停止；保留本次会话后可继续。') }}>停止现场操作</button>}
      {!final.has(session.phase) && session.phase !== 'CANCEL_PENDING' && <>
        <p>为新盒子准备供电、SIM 和 4G 天线。选择串口前关闭 Thonny 的设备连接；检测会短暂停止盒子当前程序。</p>
        <button className="secondary" disabled={busy || !enabled || !GatewaySerial.supported()} onClick={connect}>连接并检测盒子</button>
        {GatewaySerial.supported() && !probe && ['DRAFT', 'DETECTED'].includes(session.phase) && <p>点击后，请在 Chrome 的设备选择窗口中选中盒子串口，再点击“连接”。没有看到窗口时可退出浏览器全屏检查；此时无需重新创建档案。</p>}
        {!GatewaySerial.supported() && <p>当前浏览器不支持设备串口，请使用桌面 Chrome 打开后台。</p>}
        {probe && <p>已检测：ED1 V2，厂商固件 {probe.vendor_firmware}；剩余存储 {Math.floor(probe.free_bytes / 1024)} KiB。</p>}
        {session.phase === 'DETECTED' && <div className="onboarding-fields"><label>安装版本<select value={bundleId} disabled={busy} onChange={e => setBundleId(e.target.value)}><option value="">请选择已核验版本</option>{bundles.map(b => <option key={b.bundle_id} value={b.bundle_id}>{b.version} · ED1 V2 / 4G</option>)}</select></label><button className="primary" disabled={busy || !bundleId || !probe} onClick={() => void act(async () => { await change('prepare', { bundle_id: bundleId }) })}>准备设备身份</button></div>}
        {['INSTALL_READY', 'INSTALLING', 'WAITING_DEVICE'].includes(session.phase) && <><label className="onboarding-confirm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />已核对目标盒子及所属基地，同意安装通用程序。</label><button className="primary" disabled={busy || !probe || !confirmed} onClick={install}>安装并接入</button></>}
        {progress && <p role="status">{progress}</p>}
        <button className="text-button" disabled={busy || !enabled} onClick={() => void act(async () => { await driver.current?.close(); driver.current = null; await change('cancel') })}>取消本次接入</button>
      </>}
      {session.phase === 'READY' && <><p>平台已确认网关身份及程序健康。尚无传感器时不会生成读数。</p><button className="primary" onClick={onReady}>添加传感器</button></>}
      {final.has(session.phase) && <><button className="secondary" onClick={() => { setSession(null); state.current = null }}>返回接入列表</button>{['CANCELLED','EXPIRED'].includes(session.phase) && <button className="primary" disabled={busy || !enabled} onClick={() => void act(async () => { const s = await request<Session>('/gateway-onboardings', { gateway_id: session.gateway_id, name: session.name, install_position: session.install_position }); if (alive.current) { setSession(s); state.current = s } })}>重新开始本台接入</button>}</>}
    </div>}
    {!!sessions.length && <div className="table-frame"><table><thead><tr><th>网关</th><th>位置</th><th>接入状态</th><th>操作</th></tr></thead><tbody>{sessions.map(s => <tr key={s.id}><td>{s.name}</td><td>{s.install_position || '—'}</td><td>{labels[s.phase] ?? '状态待核对'}</td><td><button className="secondary" disabled={busy} onClick={() => { void driver.current?.close(); driver.current = null; setProbe(null); setProgress(''); setConfirmed(false); setSession(s); state.current = s }}>查看并继续</button></td></tr>)}</tbody></table></div>}
  </section>
}
