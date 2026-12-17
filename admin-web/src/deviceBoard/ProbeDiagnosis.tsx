// 让盒子对一只探头当场读一次（只读一次寄存器，不改配置、不开始采集），结果用大白话说。
// 用在：盒子页每只探头的“当场读一次”、加探头等数据时的“当场读一次”。
// 发起、轮询、解码与“检查连接”同一套（sensorDiagnosticRead）。探头按“这台盒子 + 哪一路 + 地址”在当前已生效配置里找
// （设备中心的探头编号是实物编号，和配置里的技术编号不是同一个），用它的型号第一个能试读的读取块。
import { probeReferenceName } from '../probeReference'
import { useEffect, useRef, useState } from 'react'
import { usePondApi } from '../AdminPondContext'
import type { CollectionConfig, PhysicalSensor, Snapshot } from '../collectionConfig'
import type { ProtocolMetric } from '../types'
import { busName, soleBus } from '../busName'
import { Button, Select } from '../design'
import { BOX_BUSY_HINT, DIAGNOSTIC_POLL_UNTIL_EXPIRED, configReadiness, diagnosticBlock, diagnosticRequestError, previewDiagnostic, runDiagnosticRead, type DiagnosticState } from '../sensorDiagnosticRead'
import { reasonOf } from '../useCommand'
import '../probe-notice.css'

// 不按“运行状态多久没报告”判断盒子不在线：现场盒子程序（1.1.0）只在开机 / 改配置时报告运行状态，有时连这也没有，
// 而心跳与数据照常上来；这里也拿不到可靠的盒子级新鲜度。所以总是发起试读，以服务端约 1.5 分钟后的过期结论为准（最多轮询约 132 秒）。

type Outcome =
  | { kind: 'running'; submitted: boolean }
  | { kind: 'ok'; state: DiagnosticState; values: Array<[string, string]> | null }
  | { kind: 'silent' }
  | { kind: 'bad'; state: DiagnosticState }
  | { kind: 'offline' }
  | { kind: 'waiting' }
  | { kind: 'choose' }
  | { kind: 'empty' } | { kind: 'unsynced' } | { kind: 'missing' } | { kind: 'disabled' } | { kind: 'unsupported' }
  | { kind: 'busy' }
  | { kind: 'error'; text: string }

/** 探头在已生效配置里的位置：哪一路 + 地址。没带是哪一路时，只有一路的盒子就用那一路；多路不按地址猜。 */
export type ProbeTarget = { busId?: string | null; address: number }
export function findConfigured(config: CollectionConfig, target: ProbeTarget): PhysicalSensor | undefined {
  const bus = target.busId || soleBus(config)
  const same = config.devices.filter(d => d.modbus_address === target.address && d.bus_id === bus)
  return same.length === 1 ? same[0] : undefined
}

/** 盒子回的错误码 → 大白话（探头有回应但数据不对） */
function badFrameText(code: string | null) {
  if (code && /CRC/.test(code)) return '收到的数据校验不通过：常见原因是线路受干扰或接触不良，或者同一条线上有两只探头用了同一个地址。'
  if (code && /^MODBUS_EXCEPTION_/.test(code)) return '探头回复“不支持这个读取”：配置的探头型号或寄存器可能和实物不一致，请核对探头型号。'
  return '盒子读这只探头时出错：请检查探头供电、接线和地址后再读一次。'
}

export default function ProbeDiagnosis({ gatewayId, target: opened, sensorName, snapshot, config, metrics, compact = false, blocked = false, network, hasData = false, onRunning, onAgain }: { gatewayId: string; target: ProbeTarget; sensorName?: string
  /** 同一台盒子上另一只探头正在试读（服务端一台盒子同一时间只接一个）：“再读一次”先不能点 */
  blocked?: boolean
  /** 告诉页面这里是否正在试读，好让同一台盒子的其他“当场读一次”先等一等 */
  onRunning?: (running: boolean) => void
  /** 盒子的配置（确认收到数据页读到的）；试读只用已生效的那份 */
  snapshot: Snapshot; config: CollectionConfig; metrics: Array<Pick<ProtocolMetric, 'code' | 'name'>>
  /** 盒子怎么上网：知道型号时只说该看的那一样 */
  network?: 'LTE' | 'WIFI'
  /** 平台上有这只探头的数据：读到了就不用再提断电重启 */
  hasData?: boolean
  /** “再读一次”改由页面重读盒子配置后重来；不给时用手上这份配置再读 */
  onAgain?: () => void
  /** 放在探头行里时不再重复标题 */
  compact?: boolean }) {
  const api = usePondApi()
  const [outcome, setOutcome] = useState<Outcome>({ kind: 'running', submitted: false })
  const [elapsed, setElapsed] = useState(0)
  const generation = useRef(0)
  const latest = useRef({ api, snapshot, config, metrics }); latest.current = { api, snapshot, config, metrics }
  // 没带是哪一路、盒子又有两路：让用户选，不按地址猜
  const [port, setPort] = useState('')
  const asking = !opened.busId && config.buses.length > 1
  const target: ProbeTarget = asking ? { ...opened, busId: port } : opened
  const device = findConfigured(config, target)
  const baudrate = config.buses.find(b => b.bus_id === device?.bus_id)?.baudrate

  async function run() {
    const current = ++generation.current
    const live = () => generation.current === current
    const { api, snapshot, config, metrics } = latest.current
    setElapsed(0)
    setOutcome({ kind: 'running', submitted: false })
    const readiness = configReadiness(snapshot)
    if (readiness.kind !== 'ready') { setOutcome({ kind: readiness.kind }); return }
    if (!opened.busId && config.buses.length > 1 && !port) { setOutcome({ kind: 'choose' }); return }
    const found = findConfigured(config, target)
    if (!found || !readiness.buses.includes(found.bus_id)) { setOutcome({ kind: 'missing' }); return }
    if (!found.enabled) { setOutcome({ kind: 'disabled' }); return }
    const block = diagnosticBlock(found.template.blocks)
    if (!block) { setOutcome({ kind: 'unsupported' }); return }
    try {
      const result = await runDiagnosticRead(api, gatewayId, { busId: found.bus_id, address: found.modbus_address, block }, { current: live, attempts: DIAGNOSTIC_POLL_UNTIL_EXPIRED, onSubmitted: () => setOutcome({ kind: 'running', submitted: true }) })
      if (result.kind === 'stale') return
      if (result.kind === 'waiting') { setOutcome({ kind: 'waiting' }); return }
      const state = result.state
      if (state.status === 'EXPIRED') { setOutcome({ kind: 'offline' }); return }
      if (state.status === 'FAILED') { setOutcome(state.error_code === 'SENSOR_RESPONSE_TIMEOUT' ? { kind: 'silent' } : { kind: 'bad', state }); return }
      setOutcome({ kind: 'ok', state, values: null })
      try {
        const values = await previewDiagnostic(api, gatewayId, state.request_id, block.block_id, found.template)
        if (!live()) return
        const rows = Object.entries(values).map(([channel, value]): [string, string] => {
          const output = found.template.outputs.find(o => o.channel_key === channel)
          const name = probeReferenceName(output?.metric_code, 'DEVICE') ?? metrics.find(m => Number(m.code) === output?.metric_code)?.name ?? (output ? `指标 ${output.metric_code}` : channel)
          const unit = output && !['—', '-'].includes(output.unit) ? ` ${output.unit}` : ''
          return [name, `${Number(value.toPrecision(6))}${unit}`]
        })
        setOutcome({ kind: 'ok', state, values: rows })
      } catch { /* 解不出数值不影响“探头有回应”的结论；原始报文仍可看 */ }
    } catch (reason) {
      if (!live()) return
      // 盒子现在用的设置里没有这一路：和找不到探头一样处理
      if (reasonOf(reason) === 'DIAGNOSTIC_BUS_INVALID') { setOutcome({ kind: 'missing' }); return }
      const refused = diagnosticRequestError(reason)
      setOutcome(refused.kind === 'unsynced' ? { kind: 'unsynced' } : refused.kind === 'busy' ? { kind: 'busy' } : { kind: 'error', text: refused.text })
    }
  }

  // 挂载即读一次。推到下一轮再发：开发环境 StrictMode 先挂载再卸载的那一次会被取消，不会连发两次
  useEffect(() => {
    const timer = window.setTimeout(() => { void run() }, 0)
    return () => { window.clearTimeout(timer); generation.current++ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const running = outcome.kind === 'running'
  const runningRef = useRef(onRunning); runningRef.current = onRunning
  useEffect(() => { runningRef.current?.(running) }, [running])
  useEffect(() => () => { runningRef.current?.(false) }, [])
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => setElapsed(v => v + 1), 1000)
    return () => window.clearInterval(timer)
  }, [running])

  const name = sensorName || '这只探头'
  const again = <div className="probe-notice__actions"><Button disabled={blocked} onClick={() => onAgain ? onAgain() : void run()}>再读一次</Button>{blocked && <span className="probe-notice__hint">{BOX_BUSY_HINT}</span>}</div>
  const raw = (state: DiagnosticState) => state.raw_frame_hex && <details><summary>查看原始报文</summary><code>{state.raw_frame_hex}</code></details>
  const tone = outcome.kind === 'ok' ? 'ok' : outcome.kind === 'running' ? undefined : ['silent', 'bad', 'offline', 'waiting'].includes(outcome.kind) ? 'crit' : 'warn'
  return (
    <section className="probe-notice" data-tone={tone} aria-label={`当场读一次：${name}`} aria-live="polite">
      {!compact && <p className="probe-notice__title">{config.buses.length > 1 && target.busId ? `让盒子当场读一次：${name} · ${busName(target.busId, config.buses.length)} · 地址 ${target.address}` : `让盒子当场读一次：${name}（地址 ${target.address}）`}</p>}
      {asking && <Select label="接在哪一路" value={port} disabled={running} placeholder="请选择" options={config.buses.map(b => ({ value: b.bus_id, label: busName(b.bus_id, config.buses.length) }))}
        onChange={e => { generation.current++; setPort(e.target.value); setOutcome({ kind: 'choose' }) }} />}
      {outcome.kind === 'choose' && <div className="probe-notice__actions"><Button disabled={blocked || !port} onClick={() => void run()}>当场读一次</Button>{blocked && <span className="probe-notice__hint">{BOX_BUSY_HINT}</span>}</div>}
      {outcome.kind === 'running' && <p role="status">{`${outcome.submitted ? '已发给盒子，正在等回复' : '正在核对盒子配置'}…（${elapsed} 秒，一般 10–30 秒；盒子没回应时最多等约 1.5 分钟）`}</p>}
      {outcome.kind === 'ok' && <>
        <p role="status"><strong>探头有回应</strong></p>
        {outcome.values && !!outcome.values.length && <ul aria-label="这次读到的数值">{outcome.values.map(([label, value]) => <li key={label}>{`${label}：${value}`}</li>)}</ul>}
        {!hasData && <p>探头能读到，若后台仍没有数据，可能是盒子采集还没按新配置启动，可先给盒子断电重启一次。</p>}
        {raw(outcome.state)}
      </>}
      {outcome.kind === 'silent' && <>
        <p role="status"><strong>探头没有回应</strong></p>
        <p>盒子按配置去读了，探头没有回话。请按顺序检查：</p>
        <ol aria-label="排查清单">
          <li>供电：探头要单独接 10–30V 直流电（以探头说明书为准），可用万用表量一下探头电源两端。</li>
          <li>A/B 线：探头的 A 接盒子的 A、B 接 B；接反了读不到，可以把两根线对调再试。</li>
          <li>共地：探头电源的负极（GND）要和盒子的地接在一起。</li>
          <li>{`地址：探头标签上的地址要和这里配置的地址 ${device?.modbus_address ?? target.address} 一致。`}</li>
          {baudrate && <li>{`波特率：探头的波特率要和盒子这一路一致（这里是 ${baudrate}）。`}</li>}
        </ol>
        {again}
      </>}
      {outcome.kind === 'bad' && <><p role="status"><strong>探头有回应，但数据不对</strong></p><p>{badFrameText(outcome.state.error_code)}</p>{raw(outcome.state)}{again}</>}
      {(outcome.kind === 'offline' || outcome.kind === 'waiting') && <>
        <p role="status"><strong>盒子没有回应：可能不在线，或盒子当前没在处理检查请求</strong></p>
        <p>等了约 1.5 分钟，盒子没有接这次检查。请检查：</p>
        <ol aria-label="盒子排查清单">
          <li>电源灯：盒子有没有通电、指示灯亮不亮。</li>
          <li>{`网络灯：指示灯是否正常。${network === 'WIFI' ? '看 WiFi 有没有改过。' : network === 'LTE' ? '看天线和 SIM 卡有没有插好。' : '4G 盒子看天线和 SIM 卡有没有插好，WiFi 盒子看 WiFi 有没有改过。'}`}</li>
          <li>还是不行：给盒子断电重启一次，等 1–2 分钟联网后再读一次。</li>
        </ol>
        {again}
      </>}
      {outcome.kind === 'empty' && <p role="status">这台盒子还没有任何采集配置，探头不会被读取：请先用“加探头”给这台盒子加上这只探头。</p>}
      {outcome.kind === 'unsynced' && <><p role="status">盒子还没有应用最新的采集配置，现在不能当场读（新配置要盒子联网后才会生效，一般 1–2 分钟）。一直不同步多半是盒子不在线：检查盒子供电和网络。</p>{again}</>}
      {outcome.kind === 'missing' && <><p role="status">盒子现在用的设置里没有这只探头，可能刚改过，等盒子收到新设置再读一次。</p>{again}</>}
      {outcome.kind === 'disabled' && <p role="status">这只探头被停用了，盒子不会读它，恢复使用后再看。</p>}
      {outcome.kind === 'unsupported' && <p role="status">这只探头的型号一次要读的寄存器太多，不能当场试读；请看下面的可能原因。</p>}
      {outcome.kind === 'busy' && <><p role="status">{BOX_BUSY_HINT}</p>{again}</>}
      {outcome.kind === 'error' && <><p role="status">{outcome.text}</p>{again}</>}
    </section>
  )
}
