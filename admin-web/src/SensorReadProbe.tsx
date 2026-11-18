import Identifier from './Identifier'
import { uiError } from './uiError'
import { useInstallationApi } from './AdminPondContext'
import { useEffect, useRef, useState } from 'react'
import type { Gateway, ProtocolMetric } from './types'
import type { SensorTemplate } from './SensorConfigurationWorkspace'
import type { Connection } from './sensorOnboardingTask'

type Block = { block_id: string; function: number; start: number; count: number }
type Diagnostic = { request_id: string; status: string; raw_frame_hex: string | null; error_code: string | null; observed_at_ms: number | null }
type Config = { desired_revision: number; reported_revision: number | null; payload: string | null }
export type ProbeSelection = { raw: string; requestId: string; observedAtMs: number | null; gatewayId: string; busId: string; address: number }
type Preview = { values: Record<string, number> }

export default function SensorReadProbe({ block, gateways, candidate, metrics = [], disabledReason, onFrame, connection }: { block: Block; gateways: Gateway[]; candidate: SensorTemplate; metrics?: ProtocolMetric[]; disabledReason?: string; onFrame?: (probe: ProbeSelection) => void | Promise<void>; connection?: Connection }) {
  const pondApi=useInstallationApi()
  const [localGatewayId, setGatewayId] = useState('')
  const [busId, setBusId] = useState('')
  const [localAddress, setAddress] = useState(1)
  const gatewayId = connection?.gatewayId ?? localGatewayId
  const address = connection?.address ?? localAddress
  const [adopted, setAdopted] = useState(false)
  const [adopting, setAdopting] = useState(false)
  const [result, setResult] = useState<Diagnostic | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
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
    generation.current++; setResult(null); setPreview(null); setPreviewError(''); setStatus(''); setError(''); setBusy(false); setAdopted(false); setAdopting(false)
  }, [ruleKey, address, gatewayId, connection?.busId])
  useEffect(() => { if (!busy) return; const timer = window.setInterval(() => setElapsed(v => v + 1), 1000); return () => clearInterval(timer) }, [busy])

  async function start() {
    if (disabledReason) return
    const current = ++generation.current
    setError(''); setResult(null); setPreview(null); setPreviewError(''); setElapsed(0); setBusy(true); setStatus('核对盒子配置…')
    try {
      const config = await pondApi.read<Config>(`/gateways/${encodeURIComponent(gatewayId)}/configuration`)
      if (generation.current !== current) return
      if (config.desired_revision < 1 || config.reported_revision !== config.desired_revision || !config.payload) {
        throw new Error('盒子尚未应用当前采样配置。请先检查配置同步状态。')
      }
      const body = JSON.parse(config.payload) as { buses?: Array<{ bus_id?: string }> }
      const busId = connection ? body.buses?.find(b => b.bus_id === connection.busId)?.bus_id : body.buses?.[0]?.bus_id
      if (!busId) throw new Error('未找到已配置的 RS485 总线。')
      setBusId(busId)
      const requested = await pondApi.mutate<Diagnostic>(
        `/gateways/${encodeURIComponent(gatewayId)}/diagnostic-reads`, 'POST',
        { request_id: crypto.randomUUID(), bus_id: busId, address, function: block.function, start: block.start, count: block.count },
      )
      if (generation.current !== current) return
      setStatus('已提交试读，等待盒子回复…')
      for (let attempt = 0; attempt < 48; attempt++) {
        if (generation.current !== current) return
        await new Promise(resolve => window.setTimeout(resolve, 2000))
        if (generation.current !== current) return
        const state = await pondApi.read<Diagnostic>(
          `/gateways/${encodeURIComponent(gatewayId)}/diagnostic-reads/${encodeURIComponent(requested.request_id)}`,
        )
        if (generation.current !== current) return
        if (['OK', 'FAILED', 'EXPIRED'].includes(state.status)) {
          setResult(state)
          setStatus(state.status === 'OK' ? '探头有回复，请核对读数。' : state.status === 'EXPIRED' ? '盒子未回报试读结果，请核对在线状态。' : state.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? '探头没有回复，请核对供电、接线和实际地址。' : '试读失败，请检查盒子、探头供电、接线和实际地址。')
          if (state.status === 'OK') {
            try {
              const decoded = await pondApi.mutate<Preview>(
                `/gateways/${encodeURIComponent(gatewayId)}/diagnostic-reads/${encodeURIComponent(requested.request_id)}/preview`,
                'POST', { block_id: block.block_id, candidate },
              )
              if (generation.current === current) setPreview(decoded.values)
            } catch {
              if (generation.current === current) setPreviewError('试读成功，当前候选规则尚不能解码；请核对地址、指标和倍率。')
            }
          }
          return
        }
      }
      setStatus('仍未收到结果。请稍后刷新设备状态，再重新发起一次试读。')
    } catch (reason) {
      if (generation.current === current) setError(uiError(reason, '试读请求未完成，请核对盒子状态。'))
    } finally {
      if (generation.current === current) setBusy(false)
    }
  }

  return <div className={onFrame ? 'boundary-note' : 'onboarding-probe'} aria-label={`读取块 ${block.block_id} 现场试读`}>
    {onFrame && <><strong>检测这只探头的连接与读数</strong>
      <details className="onboarding-protocol-summary"><summary>通信参数</summary><p>功能码 {String(block.function).padStart(2, '0')} · 寄存器起始位置 {block.start} · {block.count} 个寄存器</p><p>同一总线中仅地址重复时，才需要隔离目标探头。</p></details></>}
    {connection ? onFrame && <p>{gateways.find(g => g.id === gatewayId)?.name ?? gatewayId} · <Identifier value={String(connection.busId??'—')}/> · 地址 {address || '待填'}</p> : <div className="mutation-grid"><label>采集盒子<select value={gatewayId} disabled={busy} onChange={e => setGatewayId(e.target.value)}><option value="">请选择盒子</option>{gateways.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label>
      <label>探头实际地址<input type="number" min={1} max={247} value={address} disabled={busy} onChange={e => setAddress(Number(e.target.value))} /></label></div>}
    <button className="secondary" type="button" disabled={!!disabledReason || busy || !gatewayId || !Number.isInteger(address) || address < 1 || address > 247 || ![3, 4].includes(block.function) || !Number.isInteger(block.start) || !Number.isInteger(block.count) || block.count < 1 || block.count > 16} onClick={() => { void start() }}>{busy ? `等待盒子回复（${elapsed} 秒）` : '检查连接'}</button>
    {disabledReason && <p role="status">{disabledReason}</p>}
    {!busy && (!gatewayId || !address) && <p className="help">先填写盒子和探头的实际地址。</p>}{status && <p role="status">{status}</p>}{error && <p role="alert">{error}</p>}
    {result?.raw_frame_hex && <div>{preview && <div className="onboarding-probe-readings">{Object.entries(preview).map(([channel, value]) => { const output = candidate.outputs.find(item => item.channel_key === channel); const name = metrics.find(item => Number(item.code) === output?.metric_code)?.name ?? output?.channel_key ?? channel; return <article key={channel} aria-label={`${name}：${value} ${output?.unit ?? ''}`}><span>{name}</span><strong>{value} {!['—','-'].includes(output?.unit ?? '') && <small>{output?.unit}</small>}</strong></article> })}</div>}{previewError && <p role="status">{previewError}</p>}<details><summary>查看原始报文与 CRC</summary><code>{result.raw_frame_hex}</code><p>收到时间 {result.observed_at_ms ? new Date(result.observed_at_ms).toLocaleString() : '待核对'}</p></details>{onFrame && result.status === 'OK' && <button className="secondary" type="button" disabled={adopting || adopted || !!disabledReason} onClick={async () => { const current = generation.current; setAdopting(true); try { await onFrame({ raw: result.raw_frame_hex!, requestId: result.request_id, observedAtMs: result.observed_at_ms, gatewayId, busId, address }); if (current === generation.current) setAdopted(true) } catch { if (current === generation.current) setError('样例尚未采用，请重试。') } finally { if (current === generation.current) setAdopting(false) } }}>{adopting ? '正在保留样例证据…' : adopted ? '已采用这次读数' : '采用这次读数'}</button>}</div>}
  </div>
}
