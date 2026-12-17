import {abbreviateIdentifier} from './identifierText'
import Identifier from './Identifier'
import { uiError } from './uiError'
import { uncertainResult } from './useCommand'
import { usePondApi } from './AdminPondContext'
import { useEffect, useRef, useState } from 'react'
import type { CollectionConfig } from './collectionConfig'
import { busName, soleBus } from './busName'
import { Button, Select, TextField } from './design'
import './sensor-configuration.css'

type Profile = { id: string; label: string }
const profiles: Profile[] = [
  { id: 'LD758C_ID_0064_V1', label: 'LD758C pH 电极（9600，地址寄存器 0064）' },
  { id: 'LD764C_ID_0064_V2', label: 'LD764C EC 变送器（9600，旧地址读写 0064）' },
  { id: 'SOIL5_ID_07D0_V1', label: '五插针土壤探头（9600，地址寄存器 07D0）' },
  { id: 'HK_TH_ID_000A_V1', label: '汇控温湿度探头（9600，000A；重新上电生效）' },
]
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
const probeStatus = (probe: ReadProbe) => probe.status === 'OK' ? '已收到有效回复'
  : probe.status === 'FAILED' && probe.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? '未收到探头回复'
  : ({ PENDING: '等待处理', RESERVED: '等待执行', SENT: '等待盒子回报', FAILED: '读取失败，请核对回执', EXPIRED: '任务已过期' } as Record<string, string>)[probe.status] ?? '状态待核对'

/** 写成了、没做成，或已经核对出现在的地址：不用再处理。 */
const settled = (value: Result) => ['APPLIED', 'FAILED', 'EXPIRED'].includes(value.status) || value.reconciled_address != null

/** preset：改哪只、改成几已经定好，这四项锁住不让改；探头改好后自动调 onApplied，不用再点。 */
export default function SensorAddressMaintenance({ gatewayId, configuration, ready, onApplied, preset, resume = '', onSent }: {
  gatewayId: string
  configuration: CollectionConfig
  ready: boolean
  onApplied: (address: number, busId: string, changeId: string) => void
  preset?: { profile: string; busId: string; oldAddress: number; newAddress: number }
  /** 上次没做完、已认定是这只的那条记录。 */
  resume?: string
  /** 写入已经发出、还没有结果时为 true，这时关掉要提醒。 */
  onSent?: (sent: boolean) => void
}) {
  const pondApi=usePondApi()
  const [chosenProfile, setProfile] = useState(profiles[0].id)
  const [chosenBus, setBus] = useState(soleBus(configuration))
  const [typedOld, setOldAddress] = useState(1)
  const [typedNew, setNewAddress] = useState(2)
  const { profile, busId: bus, oldAddress, newAddress } = preset ?? { profile: chosenProfile, busId: chosenBus, oldAddress: typedOld, newAddress: typedNew }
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
  const isPreset = (value: Result) => !!preset && value.profile_id === profile && value.bus_id === bus && value.old_address === oldAddress && value.new_address === newAddress
  useEffect(() => () => { generation.current++ }, [])
  useEffect(() => {
    let active = true
    setResult(null); setBus(soleBus(configuration)); setProbes({}); setIsolated(false); setHistoryReady(false); setPowerCycled(false)
    void pondApi.read<Result | null>(`/gateways/${encodeURIComponent(gatewayId)}/address-changes`)
      .then(latest => { if (active) {
        // 记录里没有探头编号，四项相同也可能是别的探头的：已经了结的只认这个窗口里做的。没了结的不管是哪只的都要先核对
        const value = preset && latest && settled(latest) && !(latest.request_id === handled.current && isPreset(latest)) ? null : latest
        setResult(value); setHistoryReady(true); setError('')
        setSent(!!value && value.request_id === handled.current && !settled(value))
        if (preset && value && (value.status === 'APPLIED' || value.reconciled_address === newAddress)) return onApplied(newAddress, bus, value.request_id)
        if (value && profiles.some(item => item.id === value.profile_id)) {
          setProfile(value.profile_id!)
          // 没做成的旧任务只带出型号和地址；多路时这次写哪一路由用户重选
          if (value.bus_id) setBus(['FAILED', 'EXPIRED'].includes(value.status) ? soleBus(configuration) : value.bus_id)
          if (value.old_address) setOldAddress(value.old_address)
          if (value.new_address) setNewAddress(value.new_address)
        }
      } })
      .catch(() => { if (active) setError('暂时无法核对上一笔改址任务，请勿再次发送写入。') })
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
  const confirmedBus = configuration.buses.find(item => item.bus_id === result?.bus_id)?.bus_id
  const supportedBus = selectedBus?.baudrate === 9600 && selectedBus.data_bits === 8
    && selectedBus.parity === 'N' && selectedBus.stop_bits === 1
  const occupied = configuration.devices.some(item => item.enabled && item.bus_id === bus
    && item.modbus_address === newAddress)
  const hkSourceActive = profile === 'HK_TH_ID_000A_V1' && configuration.devices.some(item => item.enabled
    && item.bus_id === bus && item.modbus_address === oldAddress)
  const blocked = Boolean(error) || (result != null && !['FAILED', 'EXPIRED'].includes(result.status))
  const valid = ready && historyReady && supportedBus && isolated && !blocked && Number.isInteger(oldAddress)
    && Number.isInteger(newAddress) && oldAddress >= 1 && oldAddress <= 247
    && newAddress >= 1 && newAddress <= 247 && oldAddress !== newAddress && !occupied && !hkSourceActive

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
        if (preset && state.status === 'APPLIED') return onApplied(newAddress, bus, submitted.request_id)
        if (settled(state)) setSent(false)
        if (['APPLIED', 'FAILED', 'UNCERTAIN', 'EXPIRED'].includes(state.status)) return
      }
      setError('本次任务尚无可靠回报。请勿重复点击；先按请求编号查看后台状态和探头实际地址。')
    } catch (reason) {
      if (!submittedOk && !uncertainResult(reason)) setSent(false)
      if (generation.current === current) setError(reason && typeof reason === 'object'
        && 'reasonCode' in reason && reason.reasonCode === 'ADDRESS_PROFILE_DEVICE_UPGRADE_REQUIRED'
        ? '盒子尚未确认支持汇控改址规则。请先完成受控程序升级；本次未创建改址任务。'
        : reason && typeof reason === 'object' && 'reasonCode' in reason && reason.reasonCode === 'ADDRESS_DEVICE_OFFLINE'
          ? '盒子在线回报已过期。请恢复联网并刷新状态后再操作；本次未创建改址任务。'
        : uiError(reason, '改址未完成。请勿盲目重试。'))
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
      setError('只读核对未收到结果；不得以猜测的地址解除不确定状态。')
    } catch (reason) {
      if (generation.current === current) setError(uiError(reason, '只读核对失败。'))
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
      setError(uiError(reason, '核对证据不足，未解除不确定状态。'))
    } finally { setBusy(false) }
  }

  const complementary = probes.old && probes.next && (
    (probes.old.status === 'OK' && probes.next.status === 'FAILED'
      && probes.next.error_code === 'SENSOR_RESPONSE_TIMEOUT')
    || (probes.next.status === 'OK' && probes.old.status === 'FAILED'
      && probes.old.error_code === 'SENSOR_RESPONSE_TIMEOUT')
  )

  return <div className="address-maintenance-body" aria-label="探头硬件地址维护">
    {!preset && <p className="address-maintenance-purpose"><strong>此工具会写入探头硬件地址。</strong>地址已经独立的探头，可直接在上方“新增传感器”中配置采样。</p>}
    <p>先拔下这一路上的其他探头，只留要改地址的这只，并确认供电；改完再接回去。</p>
    {!preset && <p className="address-rules-note">下面是平台支持的改地址规则，不是扫描或自动识别出的传感器列表。采集型号请在“新增传感器”表单中选择。</p>}
    <div className="mutation-grid">
      {!preset && <Select label="改地址规则（支持的型号）" value={profile} disabled={busy} onChange={event => { setProfile(event.target.value); setBus(soleBus(configuration)); setIsolated(false); if (event.target.value === 'HK_TH_ID_000A_V1') setNewAddress(4) }} options={profiles.map(item => ({ value: item.id, label: item.label }))} />}
      {configuration.buses.length > 1 && <Select label="接在哪一路" value={bus} disabled={busy || !!preset} placeholder="请选择" onChange={event => { setBus(event.target.value); setIsolated(false) }} options={configuration.buses.map((item, index) => ({ value: item.bus_id, label: preset ? `第 ${index + 1} 路` : abbreviateIdentifier(busName(item.bus_id, configuration.buses.length)) }))} />}
      <TextField label={preset ? '原来的地址' : '改前硬件地址'} type="number" min={1} max={247} value={oldAddress} disabled={busy || !!preset} onChange={event => { setOldAddress(Number(event.target.value)); setIsolated(false) }} />
      <TextField label={preset ? '新地址' : '改后硬件地址'} type="number" min={1} max={247} value={newAddress} disabled={busy || !!preset} onChange={event => { setNewAddress(Number(event.target.value)); setIsolated(false) }} />
    </div>
    {!selectedBus && configuration.buses.length > 1 && <p role="alert">请选择接在哪一路</p>}
    {selectedBus && !supportedBus && <p role="alert">这一路的通信参数不是 9600、无校验、1 个停止位，不能在这里改地址。</p>}
    {occupied && <p role="alert">改后的地址已经有探头在用，请换一个。</p>}
    {hkSourceActive && <p role="alert">改前的地址还有探头在用。请先停用那只探头，等盒子收到新设置后再改，免得读数记到它名下。</p>}
    <label className="confirm-line"><input type="checkbox" checked={isolated} disabled={busy} onChange={event => setIsolated(event.target.checked)} />我已现场确认：其他探头已从这一路断开，只有要改的探头连接并供电；型号与当前地址已核实。</label>
    {profile === 'HK_TH_ID_000A_V1' && <p className="address-maintenance-purpose">厂家规定：地址写入000A后，重新上电才生效。这里只写一次，不会修改000B波特率；随后必须核对旧、新地址。</p>}
    <div className="onboarding-actions">
    <Button type="button" disabled={!valid || busy} onClick={() => { void start() }}>{profile === 'HK_TH_ID_000A_V1' ? '写入一次地址，随后重新上电核对' : preset ? '改地址' : '执行一次硬件改地址并核验'}</Button>
    <Button type="button" disabled={busy} onClick={() => { setError(''); setLatestRefresh(value => value + 1) }}>刷新上一笔任务</Button>
    </div>
    {result && <div role="status"><p>请求编号：<code><Identifier value={String(result.request_id??'—')}/></code>；状态：{result.status === 'APPLIED' ? '写入及读回均已验证' : result.status === 'UNCERTAIN' ? '写入可能已发生，结果不确定，禁止直接重试' : result.status === 'FAILED' ? '写入前失败，请先排查接线和型号' : result.status === 'EXPIRED' ? '未执行或未收到可靠回报，请核对设备' : '等待盒子回报'}</p>
      {result.before_hex && <p>写前地址回复：<code>{result.before_hex}</code></p>}
      {result.write_echo_hex && <p>写入回显：<code>{result.write_echo_hex}</code></p>}
      {result.after_hex && <p>写后地址读回：<code>{result.after_hex}</code></p>}
      {result.probe_hex && <p>新地址试读：<code>{result.probe_hex}</code></p>}
      {result.status === 'APPLIED' && <><p>现在可接回其他探头，{preset ? `这只探头现在是地址 ${result.new_address}。` : `再使用新地址 ${result.new_address} 建立采样配置。改址成功不等于配置已发布或数据已入库。`}</p><div className="onboarding-actions">{confirmedBus && <Button variant="primary" type="button" onClick={() => result.new_address && onApplied(result.new_address, confirmedBus, result.request_id)}>{preset ? `用新地址 ${result.new_address} 继续` : '用新地址新增采样配置'}</Button>}<Button type="button" onClick={() => { setResult(null); setBus(soleBus(configuration)); setIsolated(false) }}>{preset ? '重新改一次' : '开始另一只探头'}</Button></div></>}
      {result.status === 'UNCERTAIN' && result.reconciled_address == null && <div>
        {hkPowerCycleRequired ? <><p role="alert"><strong>{result.error_code === 'ADDRESS_POWER_CYCLE_REQUIRED' ? '地址写入已有回显，等待重新上电核对。' : '本次写入结果尚未确认，需重新上电后核对地址。'}</strong> 保持只连接汇控探头。断电后重新上电，再确认旧、新地址；现在不能算改址完成，也不得再次写入。</p><label className="confirm-line"><input type="checkbox" checked={powerCycled} disabled={busy} onChange={event => setPowerCycled(event.target.checked)} />我已给目标汇控探头断电并重新上电，仍只连接这一只探头。</label>{!hkReadbackReady && <p role="status">重新上电后，待原控制任务窗口结束，再只读核对；不会自动重复写地址。</p>}</> : <p role="alert">本次可能已写入硬件。保持只有目标探头接线，用后台分别只读旧、新地址；一边读通、另一边超时才可审计地解除不确定状态。不得直接重试写入。</p>}
        <Button type="button" disabled={!isolated || busy || !hkReadbackReady} onClick={() => { void readAddress('old') }}>只读核对旧地址 {result.old_address}</Button>
        <Button type="button" disabled={!isolated || busy || !probes.old || !hkReadbackReady} onClick={() => { void readAddress('next') }}>只读核对新地址 {result.new_address}</Button>
        {probes.old && <p>旧地址：{probeStatus(probes.old)}</p>}
        {probes.next && <p>新地址：{probeStatus(probes.next)}</p>}
        <Button type="button" disabled={!complementary || !isolated || busy || !hkReadbackReady} onClick={() => { void reconcile() }}>提交只读证据并解除不确定状态</Button>
      </div>}
      {result.status === 'UNCERTAIN' && result.reconciled_address != null && <div><p role="status">已用两次只读任务核对：目标探头当前地址为 {result.reconciled_address}。原改址结果仍保留“不确定”历史，不伪装成写入成功。</p>
        {confirmedBus && result.reconciled_address === result.new_address && <Button variant="primary" type="button" onClick={() => result.reconciled_address && onApplied(result.reconciled_address, confirmedBus, result.request_id)}>{preset ? `用新地址 ${result.reconciled_address} 继续` : '用核对后的地址新增采样配置'}</Button>}
        <Button type="button" onClick={() => { setResult(null); setProbes({}); setBus(soleBus(configuration)); setIsolated(false) }}>{preset ? '重新改一次' : '开始另一笔维护任务'}</Button>
      </div>}
    </div>}
    {error && <p role="alert">{error}</p>}
  </div>
}
