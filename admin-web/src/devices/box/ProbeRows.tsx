// 盒子上的探头：一只一行，点开能看能改。改间隔、停用、恢复先读最新设置，只动这一只的这一项。
import { useEffect, useRef, useState } from 'react'
import { usePondApi } from '../../AdminPondContext'
import { editProbeDevice, type CollectionConfig, type Snapshot } from '../../collectionConfig'
import { useUnsavedGuard } from '../../companySelection'
import { Button, Pill, Select } from '../../design'
import { uiError } from '../../uiError'
import { reasonOf, TRY_AGAIN, useCommand } from '../../useCommand'
import type { BoxDetail, DeviceAction, ProbeDetail } from '../devices.api'
import { stateTone } from '../stateTone'
import { busCount, busLabel, day, Line, readingText } from './Line'
import { settingsReason } from './settingsText'
import ReadNow, { configurationPath, parseConfiguration } from './ReadNow'

export type ProbeDialog = 'calibrate' | 'address' | 'moveProbe' | 'removeProbe'
type Props = {
  detail: BoxDetail
  /** 有权限、盒子也没报废。 */
  can: (action: DeviceAction) => boolean
  /** 装在塘、地块或基地上，而且那里在用。 */
  placed: boolean
  opened: string | null; onToggle: (deviceId: string) => void
  /** 正在当场读的探头；serial 变了就重读。 */
  read: { probe: string; serial: number } | null; reading: boolean
  onRead: (deviceId: string) => void; onReading: (reading: boolean) => void
  onDialog: (dialog: ProbeDialog, probe: ProbeDetail) => void
  onSaved: (message: string) => void
}

export default function ProbeRows(props: Props) {
  return <ul className="box-probes">{props.detail.probes.map(probe => {
    const open = props.opened === probe.device_id
    return <li key={probe.device_id}>
      <button type="button" className="box-probe" aria-expanded={open} onClick={() => props.onToggle(probe.device_id)}>
        <strong>{probe.name}</strong>
        <span className="box-readings">{probe.readings.map(item => <span key={item.channel_id}><span className="devices-muted">{item.label}{item.reference && !item.label.includes('参考值') && '（参考值）'}</span> <b className="ds-num">{readingText(item)}</b></span>)}</span>
        <Pill tone={stateTone(probe.state)}>{probe.state_label}</Pill>
      </button>
      {/* 收起时也留着：还不确定存上没有的那次不能丢 */}
      <div hidden={!open} className="box-probe__body"><ProbeBody {...props} probe={probe} /></div>
    </li>
  })}</ul>
}

const INTERVALS = [30, 60, 300, 600, 1800]
const intervalText = (seconds: number) => seconds % 60 ? `${seconds} 秒` : `${seconds / 60} 分钟`

/** 停用只关探头这一级；以前按通道停用的，恢复时要把通道也打开，否则还是读不到。 */
function changed(config: CollectionConfig, assetId: string, change: { interval_seconds?: number; enabled?: boolean }): CollectionConfig {
  const next = editProbeDevice(config, assetId, change)
  if (!change.enabled) return next
  return { ...next, devices: next.devices.map(device => device.asset_id !== assetId || device.channels.some(channel => channel.enabled) ? device
    : { ...device, channels: device.channels.map(channel => ({ ...channel, enabled: true })) }) }
}

function ProbeBody({ detail, can, placed, read, reading, onRead, onReading, onDialog, onSaved, probe }: Props & { probe: ProbeDetail }) {
  const { box } = detail
  const api = usePondApi(), latest = useRef(api); latest.current = api
  const { run, busy, uncertain, error } = useCommand<true>()
  const [preparing, setPreparing] = useState(false), [problem, setProblem] = useState(''), [wanted, setWanted] = useState<number | null>(null), [saved, setSaved] = useState(false)
  const message = useRef('')
  const working = preparing || busy, locked = working || uncertain
  useUnsavedGuard(locked)
  // 存上以后先显示新的值，等页面重读出来再跟着资料走
  useEffect(() => setSaved(false), [probe])
  const finish = (result?: true) => { if (result) { setSaved(true); onSaved(message.current) } }
  const configure = async (change: { interval_seconds?: number; enabled?: boolean }, done: string) => {
    if (locked) return
    setPreparing(true); setProblem(''); setWanted(change.interval_seconds ?? null)
    let body: Record<string, unknown>
    try {
      const snapshot = await latest.current.read<Snapshot>(configurationPath(box.gateway_id))
      if (snapshot.binding_current === false) return setProblem('这台盒子换过地方，设置还没跟上，暂时不能改。')
      body = { desired: changed(parseConfiguration(snapshot), probe.asset_id, change), expected_revision: snapshot.desired_revision }
    } catch (reason) {
      return setProblem(reason instanceof Error && reason.message === 'unknown probe' ? '盒子的设置里没有这只探头，请重新打开这一页。' : uiError(reason, '盒子的设置没有读出来，请再试一次。'))
    } finally { setPreparing(false) }
    message.current = done
    finish(await run(key => latest.current.mutate(configurationPath(box.gateway_id), 'POST', body, { idempotencyKey: key }).then(() => true as const, reason => {
      // 每次保存前都重读，再点一次就是最新的
      const code = reasonOf(reason), text = code === 'CONFIG_VERSION_CONFLICT' ? TRY_AGAIN : settingsReason(code)
      throw text ? Object.assign(new Error(text), { reasonCode: code, status: 409 }) : reason
    })))
  }

  const canConfigure = placed && can('CONFIGURE'), disabled = probe.state === 'DISABLED'
  const interval = (locked || saved ? wanted : null) ?? probe.interval_seconds
  const options = [...new Set([...INTERVALS, ...(probe.interval_seconds ? [probe.interval_seconds] : [])])].sort((a, b) => a - b)
  const newest = [...probe.calibrations].sort((a, b) => Date.parse(b.performed_at) - Date.parse(a.performed_at)), calibrated = newest[0]
  // 一只探头有几项，各看各的最近一次
  const failed = probe.channels.filter(channel => newest.find(item => item.channel_id === channel.channel_id)?.outcome === 'FAIL').map(channel => channel.label)
  const route = busLabel(probe.bus_id, busCount(detail))
  return <>
    {read?.probe === probe.device_id && <ReadNow key={read.serial} detail={detail} probe={probe} onRunning={onReading} />}
    <div className="box-lines">
      <Line name="多久读一次">{canConfigure
        ? <Select label="多久读一次" fieldClassName="box-interval" disabled={locked} placeholder={interval ? undefined : '请选择'} value={interval ? String(interval) : ''} options={options.map(value => ({ value: String(value), label: intervalText(value) }))}
          onChange={event => { const seconds = Number(event.target.value); void configure({ interval_seconds: seconds }, `${probe.name}改成每 ${intervalText(seconds)}读一次`) }} />
        : interval ? intervalText(interval) : '—'}</Line>
      <Line name="上次校准" action={placed && can('CALIBRATE') && <Button variant="text" size="sm" onClick={() => onDialog('calibrate', probe)}>校准</Button>}>{calibrated ? <>{day(calibrated.performed_at)}{failed.length > 0 && <span className="box-error">{failed.join('、')}不合格</span>}</> : '还没校准过'}</Line>
      <Line name="接在" action={placed && can('CHANGE_ADDRESS') && <Button variant="text" size="sm" onClick={() => onDialog('address', probe)}>改地址</Button>}>{route && `${route}，`}地址 {probe.address}</Line>
    </div>
    <div className="box-actions">
      {placed && can('READ_NOW') && <Button size="sm" disabled={reading || disabled || box.state === 'OFFLINE' || box.state === 'ACCESS_STOPPED'} onClick={() => onRead(probe.device_id)}>当场读一次</Button>}
      {placed && probe.expected && can('MOVE_PROBE') && <Button size="sm" onClick={() => onDialog('moveProbe', probe)}>换到别的盒子</Button>}
      {canConfigure && <Button size="sm" disabled={locked} onClick={() => { void configure({ enabled: disabled }, disabled ? `${probe.name}已恢复使用` : `${probe.name}已停用，不再读`) }}>{disabled ? '恢复使用' : '停用'}</Button>}
      {probe.expected && can('REMOVE_PROBE') && <Button size="sm" onClick={() => onDialog('removeProbe', probe)}>取下</Button>}
    </div>
    {working && <p role="status" className="devices-muted">正在保存…</p>}
    {!working && (problem || error) && <p role="alert" className="box-error">{problem || error}{uncertain && <Button size="sm" onClick={() => { void run().then(finish) }}>再试一次</Button>}</p>}
  </>
}
