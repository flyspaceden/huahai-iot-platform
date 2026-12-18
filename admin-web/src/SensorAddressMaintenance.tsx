import Identifier from './Identifier'
import { uiError } from './uiError'
import { uncertainResult } from './useCommand'
import { usePondApi } from './AdminPondContext'
import { useEffect, useRef, useState } from 'react'
import type { CollectionConfig } from './collectionConfig'
import { Button, TextField } from './design'
import './sensor-configuration.css'

type Result = {
  request_id: string
  bus_id?: string
  profile_id?: string
  expires_at?: string
  old_address?: number
  new_address?: number
  reconciled_address?: number | null
  status: 'PENDING' | 'RESERVED' | 'SENT' | 'APPLIED' | 'FAILED' | 'UNCERTAIN' | 'EXPIRED'
  before_hex?: string | null
  write_echo_hex?: string | null
  after_hex?: string | null
  probe_hex?: string | null
  error_code?: string | null
}
type ReadProbe = { request_id: string; status: string; error_code?: string | null; raw_frame_hex?: string | null }
const probeStatus = (probe: ReadProbe) => probe.status === 'OK' ? '读通了'
  : probe.status === 'FAILED' && probe.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? '没有回应'
  : ({ FAILED: '没有读成，请再读一次', EXPIRED: '盒子没有回应，请再读一次' } as Record<string, string>)[probe.status] ?? '等盒子回报'
const STATUS: Record<Result['status'], string> = {
  PENDING: '等盒子回报', RESERVED: '等盒子回报', SENT: '等盒子回报', APPLIED: '地址已经改好，其他探头可以接回去了。',
  FAILED: '没有改成，地址没变。请检查接线和型号。', EXPIRED: '盒子没有收到，地址没变。请再改一次。', UNCERTAIN: '可能已经改了，核对好以前不要再改。',
}

/** 写成了、没做成，或已经核对出现在的地址：不用再处理。 */
const settled = (value: Result) => ['APPLIED', 'FAILED', 'EXPIRED'].includes(value.status) || value.reconciled_address != null

/** preset：改哪只、改成几已经定好，这里不能改；探头改好后自动调 onApplied。 */
export default function SensorAddressMaintenance({ gatewayId, configuration, ready, onApplied, preset, resume = '', onSent }: {
  gatewayId: string
  configuration: CollectionConfig
  ready: boolean
  onApplied: (address: number, busId: string, changeId: string) => void
  preset: { profile: string; busId: string; oldAddress: number; newAddress: number }
  /** 上次没做完、已认定是这只的那条记录。 */
  resume?: string
  /** 写入已经发出、还没有结果时为 true，这时关掉要提醒。 */
  onSent?: (sent: boolean) => void
}) {
  const pondApi=usePondApi()
  const { profile, busId: bus, oldAddress, newAddress } = preset
  const [isolated, setIsolated] = useState(false)
  const [result, setResult] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [latestRefresh, setLatestRefresh] = useState(0)
  const [historyReady, setHistoryReady] = useState(false)
  const [probes, setProbes] = useState<{ old?: ReadProbe; next?: ReadProbe }>({})
  const [powerCycled, setPowerCycled] = useState(false)
  const [nowMs, setNowMs] = useState(Date.now())
  const generation = useRef(0)
  /** 在这个窗口里写的、核对的，或接着上次做的那一条。 */
  const handled = useRef(resume)
  const [sent, setSent] = useState(!!resume)
  useEffect(() => { onSent?.(sent); return () => onSent?.(false) }, [sent])
  const isPreset = (value: Result) => value.profile_id === profile && value.bus_id === bus && value.old_address === oldAddress && value.new_address === newAddress
  useEffect(() => () => { generation.current++ }, [])
  useEffect(() => {
    let active = true
    setResult(null); setProbes({}); setIsolated(false); setHistoryReady(false); setPowerCycled(false)
    void pondApi.read<Result | null>(`/gateways/${encodeURIComponent(gatewayId)}/address-changes`)
      .then(latest => { if (active) {
        // 记录里没有探头编号，四项相同也可能是别的探头的：已经了结的只认这个窗口里做的。没了结的不管是哪只的都要先核对
        const value = latest && settled(latest) && !(latest.request_id === handled.current && isPreset(latest)) ? null : latest
        setResult(value); setHistoryReady(true); setError('')
        setSent(!!value && value.request_id === handled.current && !settled(value))
        if (value && (value.status === 'APPLIED' || value.reconciled_address === newAddress)) onApplied(newAddress, bus, value.request_id)
      } })
      .catch(() => { if (active) setError('上次改地址的结果没有读出来，先不要改，请点“重新读取”。') })
    return () => { active = false }
  }, [gatewayId, latestRefresh])
  const hkPowerCycleRequired = result?.profile_id === 'HK_TH_ID_000A_V1'
    && result.status === 'UNCERTAIN' && result.reconciled_address == null
  const expiryMs = result?.expires_at ? Date.parse(result.expires_at) : NaN
  const hkReadbackReady = !hkPowerCycleRequired || (powerCycled && Number.isFinite(expiryMs) && nowMs > expiryMs)
  useEffect(() => {
    setPowerCycled(false)
    setNowMs(Date.now())
  }, [result?.request_id])
  useEffect(() => {
    if (!hkPowerCycleRequired) return
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hkPowerCycleRequired])
  const selectedBus = configuration.buses.find(item => item.bus_id === bus)
  const supportedBus = selectedBus?.baudrate === 9600 && selectedBus.data_bits === 8
    && selectedBus.parity === 'N' && selectedBus.stop_bits === 1
  const occupied = configuration.devices.some(item => item.enabled && item.bus_id === bus
    && item.modbus_address === newAddress)
  const hkSourceActive = profile === 'HK_TH_ID_000A_V1' && configuration.devices.some(item => item.enabled
    && item.bus_id === bus && item.modbus_address === oldAddress)
  const blocked = Boolean(error) || (result != null && !['FAILED', 'EXPIRED'].includes(result.status))
  const valid = ready && historyReady && supportedBus && isolated && !blocked && oldAddress !== newAddress && !occupied && !hkSourceActive

  async function start() {
    if (!valid || busy) return
    const current = ++generation.current
    // 编号先记下：回应丢了，刷新时也认得出是这一条
    const requestId = crypto.randomUUID()
    let submittedOk = false
    handled.current = requestId
    setBusy(true); setError(''); setResult(null); setSent(true)
    try {
      const base = `/gateways/${encodeURIComponent(gatewayId)}/address-changes`
      const submitted = await pondApi.mutate<Result>(base, 'POST', {
        request_id: requestId, bus_id: bus, profile_id: profile,
        old_address: oldAddress, new_address: newAddress, isolation_confirmed: true,
      })
      submittedOk = true
      handled.current = submitted.request_id
      setResult({ ...submitted, profile_id: profile })
      for (let attempt = 0; attempt < 50; attempt++) {
        await new Promise(resolve => window.setTimeout(resolve, 2000))
        if (generation.current !== current) return
        const state = await pondApi.read<Result>(`${base}/${encodeURIComponent(submitted.request_id)}`)
        if (generation.current !== current) return
        setResult(state)
        if (state.status === 'APPLIED') return onApplied(newAddress, bus, submitted.request_id)
        if (settled(state)) setSent(false)
        if (['FAILED', 'UNCERTAIN', 'EXPIRED'].includes(state.status)) return
      }
      setError('盒子还没有回报，先不要再改，过一会儿点“重新读取”。')
    } catch (reason) {
      if (!submittedOk && !uncertainResult(reason)) setSent(false)
      if (generation.current === current) setError(reason && typeof reason === 'object'
        && 'reasonCode' in reason && reason.reasonCode === 'ADDRESS_PROFILE_DEVICE_UPGRADE_REQUIRED'
        ? '盒子的程序太旧，改不了这种探头的地址，请先升级程序。'
        : reason && typeof reason === 'object' && 'reasonCode' in reason && reason.reasonCode === 'ADDRESS_DEVICE_OFFLINE'
          ? '盒子不在线，没有开始改。等盒子连上网络，点“重新读取”后再改。'
        : uiError(reason, '还不确定改没改，先不要再改，请点“重新读取”。'))
    } finally {
      if (generation.current === current) setBusy(false)
    }
  }

  async function readAddress(which: 'old' | 'next') {
    if (!result || result.status !== 'UNCERTAIN' || result.reconciled_address != null
        || !isolated || busy || !result.bus_id || !hkReadbackReady) return
    const address = which === 'old' ? result.old_address : result.new_address
    if (!address) return
    const current = ++generation.current
    setBusy(true); setError('')
    try {
      const base = `/gateways/${encodeURIComponent(gatewayId)}/diagnostic-reads`
      const submitted = await pondApi.mutate<ReadProbe>(base, 'POST', {
        request_id: crypto.randomUUID(), bus_id: result.bus_id,
        address, function: 3, start: 0, count: 1,
      })
      for (let attempt = 0; attempt < 48; attempt++) {
        await new Promise(resolve => window.setTimeout(resolve, 2000))
        if (generation.current !== current) return
        const state = await pondApi.read<ReadProbe>(`${base}/${encodeURIComponent(submitted.request_id)}`)
        if (generation.current !== current) return
        if (['OK', 'FAILED', 'EXPIRED'].includes(state.status)) {
          setProbes(value => ({ ...value, [which]: state }))
          return
        }
      }
      setError('盒子没有回报，请再读一次。')
    } catch (reason) {
      if (generation.current === current) setError(uiError(reason, '没有读成，请再读一次。'))
    } finally {
      if (generation.current === current) setBusy(false)
    }
  }

  async function reconcile() {
    if (!result || !probes.old || !probes.next || !isolated || busy || !hkReadbackReady) return
    setBusy(true); setError('')
    try {
      await pondApi.mutate(
        `/gateways/${encodeURIComponent(gatewayId)}/address-changes/${encodeURIComponent(result.request_id)}/reconcile`,
        'POST', { old_probe_id: probes.old.request_id, new_probe_id: probes.next.request_id,
          isolation_confirmed: true },
      )
      handled.current = result.request_id
      setLatestRefresh(value => value + 1)
    } catch (reason) {
      setError(uiError(reason, '没有核对成，请把两个地址再读一次。'))
    } finally { setBusy(false) }
  }

  const complementary = probes.old && probes.next && (
    (probes.old.status === 'OK' && probes.next.status === 'FAILED'
      && probes.next.error_code === 'SENSOR_RESPONSE_TIMEOUT')
    || (probes.next.status === 'OK' && probes.old.status === 'FAILED'
      && probes.old.error_code === 'SENSOR_RESPONSE_TIMEOUT')
  )

  return <div className="address-maintenance-body" aria-label="改探头地址">
    <p>先拔下这一路上的其他探头，只留要改地址的这只，并确认供电；改完再接回去。</p>
    <div className="mutation-grid">
      {configuration.buses.length > 1 && <TextField label="接在哪一路" value={`第 ${configuration.buses.findIndex(item => item.bus_id === bus) + 1} 路`} disabled readOnly />}
      <TextField label="原来的地址" type="number" value={oldAddress} disabled readOnly />
      <TextField label="新地址" type="number" value={newAddress} disabled readOnly />
    </div>
    {selectedBus && !supportedBus && <p role="alert">这一路的通信参数不是 9600、无校验、1 个停止位，不能在这里改地址。</p>}
    {occupied && <p role="alert">新地址已经有探头在用，请换一个。</p>}
    {hkSourceActive && <p role="alert">原来的地址还有探头在用。请先停用那只探头，等盒子收到新设置后再改，免得读数记到它名下。</p>}
    <label className="confirm-line"><input type="checkbox" checked={isolated} disabled={busy} onChange={event => setIsolated(event.target.checked)} />我已现场确认：这一路上只接着要改的这只探头，已经通电，型号和原来的地址都对。</label>
    {profile === 'HK_TH_ID_000A_V1' && <p className="address-maintenance-purpose">这种探头改完要断电再通电才生效，然后核对地址。</p>}
    <div className="onboarding-actions">
    <Button type="button" disabled={!valid || busy} onClick={() => { void start() }}>改地址</Button>
    <Button type="button" disabled={busy} onClick={() => { setError(''); setLatestRefresh(value => value + 1) }}>重新读取</Button>
    </div>
    {result && <div role="status"><p>{result.reconciled_address != null ? `核对好了，探头现在是地址 ${result.reconciled_address}。` : STATUS[result.status]}</p>
      {result.status === 'UNCERTAIN' && result.reconciled_address == null && <div>
        {hkPowerCycleRequired && <label className="confirm-line"><input type="checkbox" checked={powerCycled} disabled={busy} onChange={event => setPowerCycled(event.target.checked)} />这只探头已经断电再通电，这一路上仍只接着它。</label>}
        {hkPowerCycleRequired && powerCycled && !hkReadbackReady && <p>还要稍等一会儿才能核对。</p>}
        <p>把两个地址各读一次：一个读通、另一个没有回应，才算核对好。</p>
        <Button type="button" disabled={!isolated || busy || !hkReadbackReady} onClick={() => { void readAddress('old') }}>读旧地址 {result.old_address}</Button>
        <Button type="button" disabled={!isolated || busy || !probes.old || !hkReadbackReady} onClick={() => { void readAddress('next') }}>读新地址 {result.new_address}</Button>
        {probes.old && <p>旧地址：{probeStatus(probes.old)}</p>}
        {probes.next && <p>新地址：{probeStatus(probes.next)}</p>}
        <Button type="button" disabled={!complementary || !isolated || busy || !hkReadbackReady} onClick={() => { void reconcile() }}>确认核对结果</Button>
      </div>}
      {result.status === 'UNCERTAIN' && result.reconciled_address != null && result.reconciled_address !== newAddress && <Button type="button" onClick={() => { setResult(null); setProbes({}); setIsolated(false) }}>重新改一次</Button>}
      <details><summary>技术详情</summary>
        <p>请求编号：<code><Identifier value={String(result.request_id ?? '—')} /></code></p>
        {result.before_hex && <p>写前地址回复：<code>{result.before_hex}</code></p>}
        {result.write_echo_hex && <p>写入回显：<code>{result.write_echo_hex}</code></p>}
        {result.after_hex && <p>写后地址读回：<code>{result.after_hex}</code></p>}
        {result.probe_hex && <p>新地址试读：<code>{result.probe_hex}</code></p>}
      </details>
    </div>}
    {error && <p role="alert">{error}</p>}
  </div>
}
