// 设备中心“查看为什么没数据”：让盒子对这只探头当场读一次（只读一次寄存器，不改配置、不开始采集），结果用大白话说。
// 发起、轮询、解码与“检查连接”同一套（sensorDiagnosticRead），用这只探头在当前已生效配置里的总线、地址和型号第一个读取块。
import { useEffect, useRef, useState } from 'react'
import { usePondApi } from '../AdminPondContext'
import type { CollectionConfig, Snapshot } from '../SensorConfigurationWorkspace'
import type { ProtocolMetric } from '../types'
import { Button } from '../design'
import { configReadiness, diagnosticBlock, diagnosticRequestError, previewDiagnostic, runDiagnosticRead, type DiagnosticState } from '../sensorDiagnosticRead'
import '../probe-notice.css'

type Outcome =
  | { kind: 'running'; submitted: boolean }
  | { kind: 'ok'; state: DiagnosticState; values: Array<[string, string]> | null }
  | { kind: 'silent' }
  | { kind: 'bad'; state: DiagnosticState }
  | { kind: 'offline' }
  | { kind: 'waiting' }
  | { kind: 'empty' } | { kind: 'unsynced' } | { kind: 'missing' } | { kind: 'unsupported' }
  | { kind: 'error'; text: string }

/** 盒子回的错误码 → 大白话（探头有回应但数据不对） */
function badFrameText(code: string | null) {
  if (code && /CRC/.test(code)) return '收到的数据校验不通过：常见原因是线路受干扰或接触不良，或者同一条线上有两只探头用了同一个地址。'
  if (code && /^MODBUS_EXCEPTION_/.test(code)) return '探头回复“不支持这个读取”：配置的探头型号或寄存器可能和实物不一致，请核对探头型号。'
  return '盒子读这只探头时出错：请检查探头供电、接线和地址后再读一次。'
}

export default function ProbeDiagnosis({ gatewayId, sensorId, sensorName, snapshot, config, metrics }: { gatewayId: string; sensorId: string; sensorName?: string
  /** 盒子当前的配置（DataCheck 读到的）；试读只用已生效的那份 */
  snapshot: Snapshot; config: CollectionConfig; metrics: ProtocolMetric[] }) {
  const api = usePondApi()
  const [outcome, setOutcome] = useState<Outcome>({ kind: 'running', submitted: false })
  const [elapsed, setElapsed] = useState(0)
  const generation = useRef(0)
  const latest = useRef({ api, snapshot, config, metrics }); latest.current = { api, snapshot, config, metrics }
  const device = config.devices.find(d => d.asset_id === sensorId)
  const baudrate = config.buses.find(b => b.bus_id === device?.bus_id)?.baudrate

  async function run() {
    const current = ++generation.current
    const live = () => generation.current === current
    const { api, snapshot, config, metrics } = latest.current
    setElapsed(0)
    setOutcome({ kind: 'running', submitted: false })
    const readiness = configReadiness(snapshot)
    if (readiness.kind !== 'ready') { setOutcome({ kind: readiness.kind }); return }
    const target = config.devices.find(d => d.asset_id === sensorId)
    if (!target || !readiness.buses.includes(target.bus_id)) { setOutcome({ kind: 'missing' }); return }
    const block = diagnosticBlock(target.template.blocks)
    if (!block) { setOutcome({ kind: 'unsupported' }); return }
    try {
      const result = await runDiagnosticRead(api, gatewayId, { busId: target.bus_id, address: target.modbus_address, block }, { current: live, onSubmitted: () => setOutcome({ kind: 'running', submitted: true }) })
      if (result.kind === 'stale') return
      if (result.kind === 'waiting') { setOutcome({ kind: 'waiting' }); return }
      const state = result.state
      if (state.status === 'EXPIRED') { setOutcome({ kind: 'offline' }); return }
      if (state.status === 'FAILED') { setOutcome(state.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? { kind: 'silent' } : { kind: 'bad', state }); return }
      setOutcome({ kind: 'ok', state, values: null })
      try {
        const values = await previewDiagnostic(api, gatewayId, state.request_id, block.block_id, target.template)
        if (!live()) return
        const rows = Object.entries(values).map(([channel, value]): [string, string] => {
          const output = target.template.outputs.find(o => o.channel_key === channel)
          const name = metrics.find(m => Number(m.code) === output?.metric_code)?.name ?? (output ? `指标 ${output.metric_code}` : channel)
          const unit = output && !['—', '-'].includes(output.unit) ? ` ${output.unit}` : ''
          return [name, `${Number(value.toPrecision(6))}${unit}`]
        })
        setOutcome({ kind: 'ok', state, values: rows })
      } catch { /* 解不出数值不影响“探头有回应”的结论；原始报文仍可看 */ }
    } catch (reason) {
      if (!live()) return
      const refused = diagnosticRequestError(reason)
      setOutcome(refused.kind === 'unsynced' ? { kind: 'unsynced' } : { kind: 'error', text: refused.text })
    }
  }

  // 点“查看为什么没数据”进来就读一次；离开页面后旧结果不再回写
  useEffect(() => {
    void run()
    return () => { generation.current++ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const running = outcome.kind === 'running'
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => setElapsed(v => v + 1), 1000)
    return () => window.clearInterval(timer)
  }, [running])

  const name = sensorName || '这只探头'
  const again = <div className="probe-notice__actions"><Button onClick={() => void run()}>再读一次</Button></div>
  const raw = (state: DiagnosticState) => state.raw_frame_hex && <details><summary>查看原始报文</summary><code>{state.raw_frame_hex}</code></details>
  const tone = outcome.kind === 'ok' ? 'ok' : outcome.kind === 'running' ? undefined : ['silent', 'bad', 'offline'].includes(outcome.kind) ? 'crit' : 'warn'
  return (
    <section className="probe-notice" data-tone={tone} aria-label={`当场读一次：${name}`} aria-live="polite">
      <p className="probe-notice__title">{`让盒子当场读一次：${name}${device ? `（地址 ${device.modbus_address}）` : ''}`}</p>
      {outcome.kind === 'running' && <p role="status">{`${outcome.submitted ? '已发给盒子，正在等回复' : '正在核对盒子配置'}…（${elapsed} 秒，一般 10–30 秒）`}</p>}
      {outcome.kind === 'ok' && <>
        <p role="status"><strong>探头有回应</strong></p>
        {outcome.values && !!outcome.values.length && <ul aria-label="这次读到的数值">{outcome.values.map(([label, value]) => <li key={label}>{`${label}：${value}`}</li>)}</ul>}
        <p>探头能读到，若后台仍没有数据，可能是盒子采集还没按新配置启动，可先给盒子断电重启一次。</p>
        {raw(outcome.state)}
      </>}
      {outcome.kind === 'silent' && <>
        <p role="status"><strong>探头没有回应</strong></p>
        <p>盒子按配置去读了，探头没有回话。请按顺序检查：</p>
        <ol aria-label="排查清单">
          <li>供电：探头要单独接 10–30V 直流电（以探头说明书为准），可用万用表量一下探头电源两端。</li>
          <li>A/B 线：探头的 A 接盒子的 A、B 接 B；接反了读不到，可以把两根线对调再试。</li>
          <li>共地：探头电源的负极（GND）要和盒子的地接在一起。</li>
          <li>{`地址：探头标签上的地址要和这里配置的地址 ${device?.modbus_address ?? ''} 一致。`}</li>
          <li>{`波特率：探头的波特率要和盒子这条总线一致${baudrate ? `（这里是 ${baudrate}）` : ''}。`}</li>
        </ol>
        {again}
      </>}
      {outcome.kind === 'bad' && <><p role="status"><strong>探头有回应，但数据不对</strong></p><p>{badFrameText(outcome.state.error_code)}</p>{raw(outcome.state)}{again}</>}
      {outcome.kind === 'offline' && <><p role="status"><strong>盒子没有回复</strong></p><p>盒子 2 分钟内没有接这次检查，多半是盒子不在线：检查盒子供电、4G 天线和 SIM 卡，等盒子联网后再读一次。</p>{again}</>}
      {outcome.kind === 'waiting' && <><p role="status"><strong>还没收到盒子的回复</strong></p><p>已经等了一会儿，盒子可能不在线或网络慢：检查盒子供电和 4G 信号，稍后再读一次。</p>{again}</>}
      {outcome.kind === 'empty' && <p role="status">这台盒子还没有任何采集配置，探头不会被读取：请先用“加探头”给这台盒子加上这只探头。</p>}
      {outcome.kind === 'unsynced' && <><p role="status">盒子还没有应用最新的采集配置，现在不能当场读（新配置要盒子联网后才会生效，一般 1–2 分钟）。一直不同步多半是盒子不在线：检查供电和 4G 信号。</p>{again}</>}
      {outcome.kind === 'missing' && <p role="status">当前生效的配置里找不到这只探头（可能刚改过配置还没同步到盒子），请到“传感器采集配置”核对。</p>}
      {outcome.kind === 'unsupported' && <p role="status">这只探头的型号一次要读的寄存器太多，不能当场试读；请看下面的可能原因。</p>}
      {outcome.kind === 'error' && <><p role="status">{outcome.text}</p>{again}</>}
    </section>
  )
}
