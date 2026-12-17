import { probeReferenceName } from './probeReference'
import { busCountFrom, busName, soleBus } from './busName'
import { abbreviateIdentifier } from './identifierText'
import Identifier from './Identifier'
import { uiError } from './uiError'
import { useInstallationApi } from './AdminPondContext'
import { useContext, useEffect, useRef, useState } from 'react'
import type { Gateway, ProtocolMetric } from './types'
import type { SensorTemplate } from './collectionConfig'
import type { Connection } from './sensorOnboardingTask'
import { Button, TextField } from './design'
import { configReadiness, diagnosticRequestError, previewDiagnostic, readDiagnosticConfig, runDiagnosticRead, type DiagnosticBlock, type DiagnosticState } from './sensorDiagnosticRead'
import { PermissionContext } from './PermissionContext'
import { adminPageAllowed, adminPageHref } from './AdminSidebar'
import './probe-notice.css'

type Block = DiagnosticBlock
type Diagnostic = DiagnosticState
export type ProbeSelection = { raw: string; requestId: string; observedAtMs: number | null; gatewayId: string; busId: string; address: number }
/** 不能试读时给的中性提示（不是错误）：盒子还没有任何采集配置 / 配置还没同步到盒子。 */
type Notice = 'empty' | 'unsynced'
export const NO_CONFIG_NOTICE = '这台盒子还没有任何采集配置，暂时不能单独检查连接。第一次接探头请直接点“开始接入”，保存后盒子会按新配置读取，并在下一步显示是否收到数据。'
export const UNSYNCED_NOTICE = '盒子还没有应用当前的采集配置，暂时不能检查连接。盒子联网后会自动同步，一般 1–2 分钟，之后再点“检查连接”。'

/** 不能试读时的提示：没有配置时把“开始接入”作为下一步（只在用户点击时提交）；没同步时给“传感器采集配置”入口。 */
export function ProbeNotice({ kind, onStart, startDisabled }: { kind: Notice; onStart?: () => void; startDisabled?: boolean }) {
  const access = useContext(PermissionContext)
  if (kind === 'empty') return <div className="probe-notice" role="status" aria-label="还不能检查连接">
    <p>{NO_CONFIG_NOTICE}</p>
    {onStart && <div className="probe-notice__actions"><Button variant="primary" disabled={startDisabled} onClick={onStart}>开始接入</Button></div>}
  </div>
  const q = new URLSearchParams(window.location.search)
  // 新标签页打开：不打断当前的加探头进度。只在确知有这个页面权限时给链接（不知道权限时只给文字）
  const href = access?.route_permissions && adminPageAllowed('sensor-config', access) ? adminPageHref('sensor-config', q.get('station_id') ?? undefined, q.get('unit_id') ?? undefined) : ''
  return <div className="probe-notice" data-tone="warn" role="status" aria-label="还不能检查连接">
    <p>{UNSYNCED_NOTICE}</p>
    {href ? <a href={href} target="_blank" rel="noreferrer">到“传感器采集配置”查看同步状态</a> : <p>可请有采集配置权限的同事到“传感器采集配置”查看同步状态。</p>}
  </div>
}

export default function SensorReadProbe({ block, gateways, candidate, metrics = [], disabledReason, onFrame, connection, onStart, startDisabled }: { block: Block; gateways: Gateway[]; candidate: SensorTemplate; metrics?: ProtocolMetric[]; disabledReason?: string; onFrame?: (probe: ProbeSelection) => void | Promise<void>; connection?: Connection
  /** 加探头里：盒子还没有任何采集配置时，提示里的“开始接入”（与页面底部按钮同一动作，用户点了才提交）。 */
  onStart?: () => void; startDisabled?: boolean }) {
  const pondApi=useInstallationApi()
  const [localGatewayId, setGatewayId] = useState('')
  const [busId, setBusId] = useState('')
  // 自己选盒子时：盒子已生效配置里有几路；多路由用户选，不默认第一路
  const [ports, setPorts] = useState<string[]>([])
  const [localAddress, setAddress] = useState(1)
  const gatewayId = connection?.gatewayId ?? localGatewayId
  const address = connection?.address ?? localAddress
  const [adopted, setAdopted] = useState(false)
  const [adopting, setAdopting] = useState(false)
  const [result, setResult] = useState<Diagnostic | null>(null)
  // 这份结果实际读的是哪一路，和结果一起存
  const [readPort, setReadPort] = useState('')
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState<Notice | null>(null)
  const [preview, setPreview] = useState<Record<string, number> | null>(null)
  const [previewError, setPreviewError] = useState('')
  const [busy, setBusy] = useState(false)
  const [elapsed, setElapsed] = useState(0)
  const generation = useRef(0)
  useEffect(() => () => { generation.current++ }, [])
  const ruleKey = JSON.stringify([block, candidate])
  useEffect(() => {
    // A reply belongs to the exact requested probe and decode rules. A form
    // edit invalidates both the pending poll and a previously displayed frame.
    generation.current++; setResult(null); setPreview(null); setPreviewError(''); setStatus(''); setError(''); setNotice(null); setBusy(false); setAdopted(false); setAdopting(false)
  }, [ruleKey, address, gatewayId, connection?.busId, busId])
  useEffect(() => {
    setPorts([]); setBusId('')
    if (connection || !localGatewayId) return
    let active = true
    // 读不到时不提示：点“检查连接”会再核对一次并说明原因
    void (async () => {
      try {
        const value = configReadiness(await readDiagnosticConfig(pondApi, localGatewayId))
        if (active && value.kind === 'ready') setPorts(value.buses)
      } catch { /* 同上 */ }
    })()
    return () => { active = false }
  }, [localGatewayId])
  const choosing = connection ? !connection.busId && (connection.busCount ?? 1) > 1 : ports.length > 1 && !ports.includes(busId)
  useEffect(() => { if (!busy) return; const timer = window.setInterval(() => setElapsed(v => v + 1), 1000); return () => clearInterval(timer) }, [busy])

  async function start() {
    if (disabledReason) return
    const current = ++generation.current
    const live = () => generation.current === current
    setError(''); setNotice(null); setResult(null); setPreview(null); setPreviewError(''); setElapsed(0); setBusy(true); setStatus('核对盒子配置…')
    try {
      const config = await readDiagnosticConfig(pondApi, gatewayId)
      if (!live()) return
      const readiness = configReadiness(config)
      // 新盒子从没下发过配置（目标版本 0）或配置还没同步：诊断读依赖已生效配置里的 485 总线，此时不当错误
      if (readiness.kind !== 'ready') { setStatus(''); setNotice(readiness.kind); return }
      const wanted = connection ? connection.busId : busId
      const port = wanted ? readiness.buses.find(id => id === wanted) : soleBus({ buses: readiness.buses.map(bus_id => ({ bus_id })) })
      if (!wanted && readiness.buses.length > 1) { if (!connection) setPorts(readiness.buses); setStatus('请选择接在哪一路'); return }
      if (!port) throw new Error('这台盒子没有这一路。')
      let run
      try { run = await runDiagnosticRead(pondApi, gatewayId, { busId: port, address, block }, { current: live, onSubmitted: () => setStatus('已提交试读，等待盒子回复…') }) }
      catch (reason) {
        if (!live()) return
        // 服务端也会核对配置是否已应用（含刚好在两次读取之间变化的情况）
        const refused = diagnosticRequestError(reason)
        setStatus('')
        // 盒子正在做另一次试读：给同一句大白话提示（不是报错）
        if (refused.kind === 'unsynced') setNotice('unsynced'); else if (refused.kind === 'busy') setStatus(refused.text); else setError(refused.text)
        return
      }
      if (run.kind === 'stale') return
      if (run.kind === 'waiting') { setStatus('仍未收到结果。请稍后刷新设备状态，再重新发起一次试读。'); return }
      const state = run.state
      setResult(state); setReadPort(port)
      setStatus(state.status === 'OK' ? '探头有回复，请核对读数。' : state.status === 'EXPIRED' ? '盒子未回报试读结果，请核对在线状态。' : state.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? '探头没有回复，请核对供电、接线和实际地址。' : '试读失败，请检查盒子、探头供电、接线和实际地址。')
      if (state.status === 'OK') {
        try {
          const values = await previewDiagnostic(pondApi, gatewayId, state.request_id, block.block_id, candidate)
          if (live()) setPreview(values)
        } catch {
          if (live()) setPreviewError('试读成功，当前候选规则尚不能解码；请核对地址、指标和倍率。')
        }
      }
    } catch (reason) {
      if (live()) setError(uiError(reason, '试读请求未完成，请核对盒子状态。'))
    } finally {
      if (live()) setBusy(false)
    }
  }

  return <div className={onFrame ? 'boundary-note' : 'onboarding-probe'} aria-label={`读取块 ${block.block_id} 现场试读`}>
    {onFrame && <><strong>检测这只探头的连接与读数</strong>
      <details className="onboarding-protocol-summary"><summary>通信参数</summary><p>功能码 {String(block.function).padStart(2, '0')} · 寄存器起始位置 {block.start} · {block.count} 个寄存器</p><p>同一路上有地址重复的探头时，才需要把这只单独接。</p></details></>}
    {connection ? onFrame && <p>{gateways.find(g => g.id === gatewayId)?.name ?? gatewayId} · {connection.busId && <><Identifier value={busName(connection.busId, connection.busCount ?? busCountFrom(connection.busId))}/> · </>}地址 {address || '待填'}</p> : <div className="mutation-grid"><label>采集盒子<select value={gatewayId} disabled={busy} onChange={e => setGatewayId(e.target.value)}><option value="">请选择盒子</option>{gateways.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label>
      {ports.length > 1 && <label>接在哪一路<select value={busId} disabled={busy} onChange={e => setBusId(e.target.value)}><option value="">请选择</option>{ports.map(id => <option key={id} value={id}>{abbreviateIdentifier(busName(id, ports.length))}</option>)}</select></label>}
      <TextField label="探头实际地址" type="number" min={1} max={247} value={address} disabled={busy} onChange={e => setAddress(Number(e.target.value))} /></div>}
    <Button type="button" disabled={!!disabledReason || busy || choosing || !gatewayId || !Number.isInteger(address) || address < 1 || address > 247 || ![3, 4].includes(block.function) || !Number.isInteger(block.start) || !Number.isInteger(block.count) || block.count < 1 || block.count > 16} onClick={() => { void start() }}>{busy ? `等待盒子回复（${elapsed} 秒）` : '检查连接'}</Button>
    {disabledReason && <p role="status">{disabledReason}</p>}
    {!busy && (!gatewayId || !address) && <p className="help">先填写盒子和探头的实际地址。</p>}{!busy && choosing && !status && <p className="help">{connection ? '请先返回选择接在哪一路' : '请选择接在哪一路'}</p>}{notice && (onFrame ? <p role="status">{notice === 'empty' ? '这台盒子还没有接过探头，请换一台试读。' : '盒子还没有收到最新设置，过一两分钟再试。'}</p> : <ProbeNotice kind={notice} onStart={onStart} startDisabled={startDisabled} />)}{status && <p role="status">{status}</p>}{error && <p role="alert">{error}</p>}
    {result?.raw_frame_hex && <div>{preview && <div className="onboarding-probe-readings">{Object.entries(preview).map(([channel, value]) => { const output = candidate.outputs.find(item => item.channel_key === channel); const name = probeReferenceName(output?.metric_code, 'DEVICE') ?? metrics.find(item => Number(item.code) === output?.metric_code)?.name ?? output?.channel_key ?? channel; return <article key={channel} aria-label={`${name}：${value} ${output?.unit ?? ''}`}><span>{name}</span><strong>{value} {!['—','-'].includes(output?.unit ?? '') && <small>{output?.unit}</small>}</strong></article> })}</div>}{previewError && <p role="status">{previewError}</p>}<details><summary>查看原始报文与 CRC</summary><code>{result.raw_frame_hex}</code><p>收到时间 {result.observed_at_ms ? new Date(result.observed_at_ms).toLocaleString() : '待核对'}</p></details>{onFrame && result.status === 'OK' && <Button type="button" disabled={adopting || adopted || !!disabledReason} onClick={async () => { const current = generation.current; setAdopting(true); try { await onFrame({ raw: result.raw_frame_hex!, requestId: result.request_id, observedAtMs: result.observed_at_ms, gatewayId, busId: readPort, address }); if (current === generation.current) setAdopted(true) } catch { if (current === generation.current) setError('样例尚未采用，请重试。') } finally { if (current === generation.current) setAdopting(false) } }}>{adopting ? '正在保留样例证据…' : adopted ? '已采用这次读数' : '采用这次读数'}</Button>}</div>}
  </div>
}
