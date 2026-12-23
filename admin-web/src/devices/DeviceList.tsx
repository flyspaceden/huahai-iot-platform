// 设备列表和维修单两个切换。要处理、正常、没装按后端给的状态分，网页不自己判断。
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, ErrorState, ListFrame, PageHeader, Pill, Segmented, timeValue, useListView } from '../design'
import { plainError } from '../pondBoard/api'
import type { useFarmCompany } from '../pondBoard/useFarmCompany'
import { unitText } from '../insurerScreen/model'
import { when } from './box/Line'
import { actionLabel, canDo, openAccessCheck, devicesApi, isBox, openDevice, openInstall, useDeviceAccess, type BoxRow, type DeviceAccess, type DeviceBoard, type DeviceRow, type Reading } from './devices.api'
import { MoveBoxDialog } from './dialogs/MoveBox'
import { stateTone } from './stateTone'
import { BoxDialog, WorkOrders } from './WorkOrders'

const param = (key: string) => new URLSearchParams(window.location.search).get(key) ?? ''
function writeParam(key: string, value: string) {
  const query = new URLSearchParams(window.location.search)
  if (value) query.set(key, value); else query.delete(key)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + query + window.location.hash)
}
const GROUPS = [{ value: 'NEED', label: '要处理' }, { value: 'GOOD', label: '正常' }, { value: 'IDLE', label: '没装' }, { value: 'GONE', label: '已报废' }]
const groupOf = (box: BoxRow) => box.scrapped ? 'GONE' : box.attention ? 'NEED' : box.state === 'NOT_INSTALLED' ? 'IDLE' : 'GOOD'
const order = (box: BoxRow) => GROUPS.findIndex(group => group.value === groupOf(box))

export type DeviceListProps = { client: FarmClient; org: string; company: ReturnType<typeof useFarmCompany> }
export function DeviceList({ client, org, company }: DeviceListProps) {
  const access = useDeviceAccess(company.permissions)
  // 记在地址栏：从维修单点进盒子页，后退时还在维修单
  const [view, setView] = useState(() => param('device_view') === 'orders' ? 'orders' : 'devices')
  const [openOrders, setOpenOrders] = useState<number>()
  const [board, setBoard] = useState<DeviceBoard | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [searching, setSearching] = useState(false)
  const [scrapped, setScrapped] = useState<DeviceRow[] | 'failed' | null>(null)
  const [installing, setInstalling] = useState<BoxRow | null>(null)
  const [notice, setNotice] = useState('')
  const counted = useRef(false)
  const onDevices = view === 'devices'
  const reload = () => setRevision(value => value + 1)

  useEffect(() => {
    if (!onDevices) return
    let live = true
    setError('')
    devicesApi.board(client, org).then(value => { if (live) setBoard(value) }, reason => { if (live) setError(plainError(reason, '设备没有读取成功。')) })
    return () => { live = false }
  }, [client, org, onDevices, revision])
  // 没处理完的张数：维修单那边读过就用它的，这里不再读；读不到就不显示
  useEffect(() => {
    if (!onDevices || counted.current) return
    let live = true
    devicesApi.openOrders(client, org).then(value => { if (live) { counted.current = true; setOpenOrders(value) } }, () => {})
    return () => { live = false }
  }, [client, org, onDevices])
  // 已报废的只在搜索时才去读
  useEffect(() => {
    if (!searching || scrapped !== null) return
    let live = true
    devicesApi.board(client, org, true).then(value => { if (live) setScrapped(value.items.filter(row => row.scrapped)) }, () => { if (live) setScrapped('failed') })
    return () => { live = false }
  }, [client, org, searching, scrapped])

  const whole = board?.scope === 'COMPANY'
  const rows = [...(board?.items ?? []).filter(item => !item.scrapped), ...(searching && Array.isArray(scrapped) ? scrapped : [])]
  // 按塘成员看不到没装的
  const boxes = rows.filter(isBox).filter(box => whole || groupOf(box) !== 'IDLE').sort((a, b) => order(a) - order(b))
  const probeNames = new Map<string, string[]>()
  for (const row of rows) if (!isBox(row) && row.attached) probeNames.set(row.gateway_id, [...probeNames.get(row.gateway_id) ?? [], row.name])
  const stations = new Map((board?.items ?? []).flatMap(row => row.station_id ? [[row.station_id, row.station_name ?? '基地'] as const] : []))
  const list = useListView(board && boxes, {
    id: 'devices', scope: org, natural: '要处理的在前',
    text: box => [box.name, box.serial_no, box.unit_name, ...probeNames.get(box.device_id) ?? []],
    filters: {
      state: { all: '全部', label: '状态', kind: 'chips', of: groupOf, options: GROUPS.filter(group => group.value === 'IDLE' ? whole : group.value !== 'GONE') },
      // 只有一个基地时不用选
      ...(stations.size > 1 ? { station: { all: '全部基地', of: (box: BoxRow) => box.station_id, options: [...stations].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label, 'zh-CN', { numeric: true })) } } : {}),
    },
    sorts: {
      name: { label: '名称', of: box => box.name },
      last_data_at: { label: '最近上报', of: box => timeValue(box.last_data_at), first: 'desc' },
      unit: { label: '所在塘', of: box => box.unit_name && [box.station_name, box.unit_name].filter(Boolean).join(' ') },
    },
  })
  const wanted = list.query.trim()
  if (searching !== (wanted !== '')) setSearching(wanted !== '')
  // 换个词再搜时，上次没读出来的已报废设备再试一次
  useEffect(() => setScrapped(value => value === 'failed' ? null : value), [wanted])

  // 基地也记在地址栏：别的页面带着基地过来时按它筛；从盒子页退回来、筛的就是它，页码不动
  const byStation = list.filters.find(filter => filter.key === 'station'), station = byStation?.value ?? ''
  const linked = useRef<string | null>(param('device_station'))
  // 画出来之前就筛好，不先闪一下全部设备
  useLayoutEffect(() => {
    if (!board) return
    const link = linked.current
    linked.current = null
    // 这里没有设备的基地、别家公司的基地：当作没筛
    if (link && link !== station && byStation?.options.some(item => item.value === link)) { list.clear(); byStation.set(link); return }
    writeParam('device_station', station)
  }, [board, station]) // eslint-disable-line react-hooks/exhaustive-deps

  // 什么都没找到、已报废的又还没读到时，先不说“没有”
  const waiting = searching && list.state === 'empty' && !Array.isArray(scrapped)
  const shown = !waiting ? list : scrapped === 'failed' ? { ...list, failed: '已报废的设备没有读取成功。', retry: () => setScrapped(null) } : { ...list, state: 'loading' as const }

  return <section className="devices">
    <PageHeader className="device-list-head" title="设备" actions={<>
      <Segmented label="设备或维修单" value={view} options={[{ value: 'devices', label: '设备' }, { value: 'orders', label: '维修单', count: openOrders || undefined }]}
        onChange={value => { setView(value); setNotice(''); setScrapped(null); writeParam('device_view', value === 'orders' ? value : '') }} />
      {onDevices && canDo(access, org, 'ADD_BOX') && <Button variant="primary" className="device-list-add" onClick={() => openInstall('add-box', station ? { station_id: station } : {})}>加盒子</Button>}
    </>} />
    {!onDevices ? <WorkOrders client={client} org={org} access={access} onActiveCount={value => { counted.current = true; setOpenOrders(value) }} /> : <>
      {notice && <p role="status" className="device-list-notice">{notice}</p>}
      {error && <ErrorState message={error} onRetry={reload} />}
      {(board || !error) && <ListFrame list={shown} label="设备" unit="台" search="设备名、编号、塘名、探头" sortable empty="还没有设备">
        <ul className="devices-card">{list.rows.map(box => <Row key={box.device_id} box={box} access={access} org={org} timed={list.sort?.key === 'last_data_at'} onInstall={() => { setNotice(''); setInstalling(box) }} />)}</ul>
      </ListFrame>}
      {searching && scrapped === 'failed' && !waiting && <ErrorState compact message="已报废的设备没有读取成功。" onRetry={() => setScrapped(null)} />}
    </>}
    {installing && <BoxDialog client={client} org={org} gatewayId={installing.device_id} title={actionLabel.INSTALL} onClose={() => setInstalling(null)}>
      {detail => <MoveBoxDialog client={client} org={org} detail={detail} onClose={() => setInstalling(null)} onDone={message => { setInstalling(null); setNotice(message); reload() }} />}
    </BoxDialog>}
  </section>
}

/** timed：正按最近上报排，把时间写出来。 */
function Row({ box, access, org, timed, onInstall }: { box: BoxRow; access: DeviceAccess; org: string; timed: boolean; onInstall: () => void }) {
  const open = () => openDevice(box.device_id)
  // 状态正常、只是有事没做完：说那件事，不写“正常”
  const say = box.state_text ?? box.notices[0]?.text
  return <li className="devices-row device-list-row">
    <div className="device-list-name">
      <button type="button" className="devices-row__open" onClick={open}>{box.name}</button>
      <span className="devices-muted">{[box.station_name, box.unit_name].filter(Boolean).join(' / ')}</span>
    </div>
    {!box.scrapped && <div className="device-list-state">
      {!(box.state === 'NORMAL' && box.attention) && <Pill tone={stateTone(box.state)}>{box.state_label}</Pill>}
      {say && <span>{say}</span>}
      {box.state === 'NORMAL' && !say && box.readings.map(item => <span key={item.channel_id} className="devices-muted ds-num">{readingText(item)}</span>)}
      {timed && <span className="devices-muted ds-num">{box.last_data_at ? when(box.last_data_at) : '没有上报过'}</span>}
    </div>}
    <div className="device-list-end">{box.scrapped ? <Pill>{box.state_label}</Pill> : <Action box={box} access={access} org={org} onInstall={onInstall} />}</div>
  </li>
}
const readingText = ({ label, reference, value, unit }: Reading) =>
  `${label}${reference && !label.includes('参考值') ? '（参考值）' : ''} ${value === null ? '—' : [Number(value.toFixed(2)), unitText(unit)].filter(part => part !== '').join(' ')}`

function Action({ box, access, org, onInstall }: { box: BoxRow; access: DeviceAccess; org: string; onInstall: () => void }) {
  const action = box.next_action
  if (action === 'TROUBLESHOOT' && !canDo(access, org, action)) return <span className="devices-muted">请联系平台</span>
  const can = action && canDo(access, org, action)
    && (action !== 'INSTALL' || box.can_move)
    && (action !== 'RESUME_INSTALL' || Boolean(box.onboarding?.mine || box.onboarding?.restartable))
  if (!can) return <svg className="device-list-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
  // 查原因、核对、当场读一次都在盒子页里做：打开后接着做那件事
  const inBox = () => openDevice(box.device_id, false, action)
  const go = {
    INSTALL: onInstall, DIAGNOSE: inBox, REVIEW: inBox, READ_NOW: inBox,
    ADD_PROBE: () => openInstall('add-probe', { device_id: box.device_id }),
    RESUME_INSTALL: () => openInstall('add-box', { station_id: box.station_id ?? undefined, unit_id: box.unit_id ?? undefined, device_id: box.device_id }),
    TROUBLESHOOT: () => openAccessCheck({ gateway_id: box.device_id, serial_no: box.serial_no }),
  }[action]
  return <Button size="sm" className="devices-row__action" aria-label={`${actionLabel[action]}：${box.name}`} onClick={go}>{actionLabel[action]}</Button>
}
