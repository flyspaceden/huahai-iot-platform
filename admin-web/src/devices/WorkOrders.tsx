// 维修单：一行一张，点“处理完了”选结果就关单，接着打开取下、换新或报废。
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, Drawer, EmptyState, ErrorState, ListFrame, Loading, Pill, timeValue, useListView } from '../design'
import { plainError } from '../pondBoard/api'
import { todayLocal } from '../pondBoard/time'
import { useCommand } from '../useCommand'
import { canDo, devicesApi, openDevice, openNewProbe, resolutionLabels, type BoxDetail, type DeviceAccess, type DeviceRow, type ProbeDetail, type Resolution, type WorkOrder } from './devices.api'
import { RemoveProbeDialog } from './dialogs/RemoveProbe'
import { ReplaceBoxDialog } from './dialogs/ReplaceBox'
import { RetireBoxDialog } from './dialogs/RetireBox'

const NEXT = { REPLACE_BOX: { title: '换一台新盒子', Dialog: ReplaceBoxDialog }, RETIRE_BOX: { title: '拆回或报废', Dialog: RetireBoxDialog }, REMOVE_PROBE: { title: '取下探头', Dialog: RemoveProbeDialog } }
type Next = { kind: keyof typeof NEXT; gatewayId: string; order: WorkOrder }
type Lists = { orders: WorkOrder[]; devices: DeviceRow[] }
const isDone = (order: WorkOrder) => order.status === 'DONE'
const activeCount = ({ orders }: Lists) => orders.filter(order => !isDone(order)).length

function dayText(iso: string) {
  const day = todayLocal(new Date(iso)), today = todayLocal()
  if (day === today) return '今天'
  if (day === todayLocal(new Date(Date.now() - 86400_000))) return '昨天'
  return day.slice(0, 4) === today.slice(0, 4) ? day.slice(5) : day
}

export type WorkOrdersProps = { client: FarmClient; org: string; access: DeviceAccess; /** 读到没处理完的有几张。 */ onActiveCount?: (count: number) => void }
export function WorkOrders({ client, org, access, onActiveCount }: WorkOrdersProps) {
  const [lists, setLists] = useState<Lists | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  /** 旧探头取下了、话还没看完：往这台盒子加新探头。 */
  const [addTo, setAddTo] = useState<{ gatewayId: string; probe?: ProbeDetail } | null>(null)
  /** 正在取下的那只：取下以后资料里就没有它了，先记着型号。 */
  const removing = useRef<ProbeDetail>(undefined)
  const [finishing, setFinishing] = useState<WorkOrder | null>(null)
  const [next, setNext] = useState<Next | null>(null)
  const ticket = useRef(0), count = useRef(onActiveCount)
  count.current = onActiveCount
  // 维修单里没有探头在哪台盒子上，从设备列表里对；报废的盒子也要对得上
  const read = useCallback(async (): Promise<Lists> => {
    const [orders, board] = await Promise.all([devicesApi.orders(client, org), devicesApi.board(client, org, true)])
    return { orders, devices: board.items }
  }, [client, org])
  const load = useCallback(async () => {
    const mine = ++ticket.current
    try {
      const fresh = await read()
      if (mine !== ticket.current) return
      setLists(fresh); setError(''); count.current?.(activeCount(fresh))
    } catch (reason) {
      if (mine === ticket.current) setError(plainError(reason, '维修单没有读取成功。'))
    }
  }, [read])
  useEffect(() => { void load(); return () => { ticket.current += 1 } }, [load])

  const deviceOf = (order: WorkOrder) => lists?.devices.find(row => row.kind === order.device_kind && row.device_id === order.device_id)
  const boxOf = (order: WorkOrder) => order.device_kind === 'GATEWAY' ? order.device_id : attachedProbe(order)?.gateway_id
  // 已经取下的探头不算在哪台盒子上
  const attachedProbe = (order: WorkOrder) => { const row = deviceOf(order); return row?.kind === 'SENSOR' && row.attached ? row : undefined }
  const deviceName = (order: WorkOrder) => {
    const box = order.device_kind === 'SENSOR' && lists?.devices.find(row => row.kind === 'GATEWAY' && row.device_id === boxOf(order))
    return (box ? box.name + ' / ' : '') + order.device_name
  }
  const nextOf = (order: WorkOrder): Next | null => {
    const gatewayId = boxOf(order), device = deviceOf(order)
    if (!gatewayId || !device || device.scrapped || order.resolution !== 'REPLACED' && order.resolution !== 'RETIRED') return null
    const kind = order.device_kind === 'SENSOR' ? 'REMOVE_PROBE' : order.resolution === 'REPLACED' ? 'REPLACE_BOX' : 'RETIRE_BOX'
    const possible = kind === 'REPLACE_BOX' ? device.installed : kind === 'RETIRE_BOX' ? device.can_retire : Boolean(device.expected)
    return possible && canDo(access, org, kind) ? { kind, gatewayId, order } : null
  }
  const canAdd = canDo(access, org, 'ADD_PROBE')
  /** 探头早就取下了：新探头装在报修的那口塘。那里有几台盒子、对不出是哪台时不猜。 */
  const boxForNew = (order: WorkOrder) => {
    const probe = deviceOf(order)
    if (!canAdd || order.resolution !== 'REPLACED' || probe?.kind !== 'SENSOR' || probe.attached || !order.unit_id && order.place !== 'STATION') return undefined
    const here = lists!.devices.filter(row => row.kind === 'GATEWAY' && !row.scrapped && (order.place === 'STATION' ? row.place === 'STATION' && row.station_id === probe.station_id : row.unit_id === order.unit_id))
    return (here.find(row => row.device_id === probe.gateway_id) ?? (here.length === 1 ? here[0] : undefined))?.device_id
  }
  const finished = (order: WorkOrder) => {
    const then = nextOf(order), box = boxForNew(order)
    // 早就取下的探头查不到型号
    if (box) { setFinishing(null); openNewProbe(box); return }
    setFinishing(null); setNext(then); setNotice(then ? '' : '已记下')
    void load()
  }
  const nextDone = (message: string, result?: { pending: boolean }) => {
    const done = next!
    setNext(null); setNotice(message)
    // 换探头：旧的取下了，接着装新的
    if (done.kind === 'REMOVE_PROBE' && done.order.resolution === 'REPLACED' && canAdd) {
      // 盒子还没收到新设置：先让人看到那句话
      if (!result?.pending) { openNewProbe(done.gatewayId, removing.current); return }
      setAddTo({ gatewayId: done.gatewayId, probe: removing.current })
    }
    void load()
  }

  // 报修时在哪口塘；那口塘现在一台设备都没有时对不出名字
  const unitNames = new Map(lists?.devices.flatMap(row => row.unit_id && row.unit_name ? [[row.unit_id, row.unit_name] as const] : []))
  const unitName = (order: WorkOrder) => order.unit_id ? unitNames.get(order.unit_id) : undefined
  const list = useListView(lists?.orders, {
    id: 'devices.orders', scope: org, natural: '待修的在前',
    text: order => [order.title, order.detail, deviceName(order), unitName(order)],
    filters: { state: { all: '全部', label: '状态', kind: 'chips', of: order => isDone(order) ? 'DONE' : 'ACTIVE', options: [{ value: 'ACTIVE', label: '待修' }, { value: 'DONE', label: '处理过的' }] } },
    sorts: { created_at: { label: '报修时间', of: order => timeValue(order.created_at), first: 'desc' }, closed_at: { label: '处理时间', of: order => timeValue(order.closed_at), first: 'desc' } },
  })
  const row = (order: WorkOrder) => {
    const gatewayId = boxOf(order)
    return <li key={order.order_id} className="device-list-order">
      <div className="device-list-order__what"><strong>{order.title}</strong>{order.detail && <span className="devices-muted">{order.detail}</span>}</div>
      <div className="device-list-order__where">{gatewayId ? <Button variant="text" size="sm" className="device-list-order__device" onClick={() => openDevice(gatewayId)}>{deviceName(order)}</Button> : <span>{deviceName(order)}</span>}
        {unitName(order) && <span className="devices-muted">{unitName(order)}</span>}</div>
      <span className="devices-muted ds-num">{dayText(list.sort?.key === 'created_at' ? order.created_at : order.closed_at ?? order.created_at)}</span>
      <span className="device-list-order__end">{isDone(order) ? <Pill>{order.resolution ? resolutionLabels[order.resolution] : order.status_label}</Pill>
        : order.version !== undefined && canDo(access, org, 'FINISH_ORDER') && <Button size="sm" aria-label={`处理完了：${order.title}`} onClick={() => { setNotice(''); setAddTo(null); setFinishing(order) }}>处理完了</Button>}</span>
    </li>
  }
  return <>
    {notice && <div className="device-list-notice"><p role="status">{notice}</p>{addTo && <Button onClick={() => openNewProbe(addTo.gatewayId, addTo.probe)}>加新探头</Button>}</div>}
    {error && <ErrorState message={error} onRetry={() => { setError(''); void load() }} />}
    {(lists || !error) && <ListFrame list={list} label="维修单" unit="张" search="设备、塘、地块、问题" sortable empty="还没有维修单"><ul className="devices-card">{list.rows.map(row)}</ul></ListFrame>}
    {finishing && <FinishDialog key={finishing.order_id} order={finishing} name={deviceName(finishing)} client={client} org={org} read={read}
      onDone={finished} onClose={() => { setFinishing(null); void load() }}
      onChanged={fresh => {
        ticket.current += 1
        setLists(fresh); count.current?.(activeCount(fresh))
        const current = fresh.orders.find(item => item.order_id === finishing.order_id && !isDone(item)) ?? null
        setFinishing(current)
        if (!current) setNotice('别人已经处理完了')
      }} />}
    {next && <BoxDialog client={client} org={org} gatewayId={next.gatewayId} probeId={next.kind === 'REMOVE_PROBE' ? next.order.device_id : undefined} title={NEXT[next.kind].title} onClose={() => setNext(null)}>
      {(detail, probe) => { removing.current = probe; const Step = NEXT[next.kind].Dialog; return <Step client={client} org={org} detail={detail} probe={probe} order={next.order} onClose={() => { setNext(null); void load() }} onDone={nextDone} /> }}
    </BoxDialog>}
  </>
}

const RESULTS: Resolution[] = ['FIXED', 'NO_FAULT', 'REPLACED', 'RETIRED']
type FinishProps = { order: WorkOrder; name: string; client: FarmClient; org: string; read: () => Promise<Lists>; onDone: (order: WorkOrder) => void; onChanged: (fresh: Lists) => void; onClose: () => void }
function FinishDialog({ order, name, client, org, read, onDone, onChanged, onClose }: FinishProps) {
  const [resolution, setResolution] = useState<Resolution>('FIXED')
  const { run, busy, uncertain, error } = useCommand<WorkOrder>(key => devicesApi.completeOrder(client, org, { order_id: order.order_id, version: order.version! }, resolution, key), async () => {
    const fresh = await read()
    // 上一次其实存上了：当作成功
    const saved = fresh.orders.find(item => item.order_id === order.order_id && isDone(item) && item.resolution === resolution)
    if (!saved) onChanged(fresh)
    return saved
  })
  const submit = () => { void run().then(saved => { if (saved) onDone({ ...order, ...saved, resolution }) }) }
  return <Dialog open title="处理完了" description={name} onClose={onClose} closeDisabled={busy} closeOnScrim={false}
    footer={<><Button disabled={busy} onClick={onClose}>取消</Button><Button variant="primary" loading={busy} onClick={submit}>确定</Button></>}>
    {/* 结果不明时再点是原样重发，不能换结果 */}
    <fieldset className="devices-options" aria-label="结果" disabled={busy || uncertain}>{RESULTS.map(value => <label key={value} className="devices-option">
      <input type="radio" name="resolution" checked={resolution === value} onChange={() => setResolution(value)} /><span>{resolutionLabels[value]}</span>
    </label>)}</fieldset>
    {error && <p role="alert" className="device-list-error">{error}</p>}
  </Dialog>
}

type BoxDialogLoaderProps = { client: FarmClient; org: string; gatewayId: string; probeId?: string; title: string; onClose: () => void; children: (detail: BoxDetail, probe?: ProbeDetail) => ReactNode }
/** 列表里没有盒子页的整份资料：先读出来再打开弹窗。 */
export function BoxDialog({ client, org, gatewayId, probeId, title, onClose, children }: BoxDialogLoaderProps) {
  const [detail, setDetail] = useState<BoxDetail | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setError('')
    devicesApi.box(client, org, gatewayId).then(value => { if (live) setDetail(value) }, reason => { if (live) setError(plainError(reason, '这台盒子没有读取成功。')) })
    return () => { live = false }
  }, [client, org, gatewayId, attempt])
  const probe = probeId ? detail?.probes.find(item => item.device_id === probeId) : undefined
  if (detail && (!probeId || probe)) return <>{children(detail, probe)}</>
  return <Drawer open title={title} onClose={onClose}>
    {error ? <ErrorState message={error} onRetry={() => setAttempt(value => value + 1)} /> : detail ? <EmptyState title="这只探头已经不在这台盒子上" /> : <Loading />}
  </Drawer>
}
