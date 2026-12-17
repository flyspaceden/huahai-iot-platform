// 设备列表和维修单两个切换。三段按后端给的状态分，网页不自己判断。
import { useEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, EmptyState, ErrorState, Loading, PageHeader, Pill, Segmented } from '../design'
import { plainError } from '../pondBoard/api'
import type { useFarmCompany } from '../pondBoard/useFarmCompany'
import { actionLabel, canDo, devicesApi, isBox, openDevice, openInstall, useDeviceAccess, type BoxRow, type DeviceAccess, type DeviceBoard, type DeviceRow, type Reading } from './devices.api'
import { MoveBoxDialog } from './dialogs/MoveBox'
import { stateTone } from './stateTone'
import { BoxDialog, WorkOrders } from './WorkOrders'

const compact = (text: string) => text.replace(/\s/g, '').toLowerCase()
const param = (key: string) => new URLSearchParams(window.location.search).get(key) ?? ''
function writeParam(key: string, value: string) {
  const query = new URLSearchParams(window.location.search)
  if (value) query.set(key, value); else query.delete(key)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + query + window.location.hash)
}
/** 接入排查在外壳里是另一页，外壳按 popstate 换页。 */
function openAccessCheck(serialNo: string | null) {
  const company = param('company_id')
  window.history.pushState(null, '', '/?' + new URLSearchParams({ workspace: 'access-check', ...(company ? { company_id: company } : {}), ...(serialNo ? { q: serialNo } : {}) }))
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export type DeviceListProps = { client: FarmClient; org: string; company: ReturnType<typeof useFarmCompany> }
export function DeviceList({ client, org, company }: DeviceListProps) {
  const access = useDeviceAccess(company.permissions)
  // 记在地址栏：从维修单点进盒子页，后退时还在维修单
  const [view, setView] = useState(() => param('device_view') === 'orders' ? 'orders' : 'devices')
  const [openOrders, setOpenOrders] = useState<number>()
  const [board, setBoard] = useState<DeviceBoard | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [station, setStation] = useState(() => param('device_station'))
  const [query, setQuery] = useState('')
  const [scrapped, setScrapped] = useState<DeviceRow[] | 'failed' | null>(null)
  const [installing, setInstalling] = useState<BoxRow | null>(null)
  const [notice, setNotice] = useState('')
  const counted = useRef(false)
  const onDevices = view === 'devices', wanted = compact(query), searching = wanted !== ''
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
    devicesApi.orders(client, org, 'ACTIVE').then(value => { if (live) { counted.current = true; setOpenOrders(value.items.length) } }, () => {})
    return () => { live = false }
  }, [client, org, onDevices])
  // 已报废的只在搜索时才去读
  useEffect(() => {
    if (!searching || scrapped !== null) return
    let live = true
    devicesApi.board(client, org, true).then(value => { if (live) setScrapped(value.items.filter(row => row.scrapped)) }, () => { if (live) setScrapped('failed') })
    return () => { live = false }
  }, [client, org, searching, scrapped])

  const rows = [...(board?.items ?? []).filter(item => !item.scrapped), ...(searching && Array.isArray(scrapped) ? scrapped : [])]
  const boxes = rows.filter(isBox)
  const probeNames = new Map<string, string[]>()
  for (const row of rows) if (!isBox(row) && row.attached) probeNames.set(row.gateway_id, [...probeNames.get(row.gateway_id) ?? [], row.name])
  const stations = [...new Map((board?.items ?? []).flatMap(row => row.station_id ? [[row.station_id, row.station_name ?? '基地'] as const] : []))]
    .map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label, 'zh-CN', { numeric: true }))
  // 这里没有设备的基地、别家公司的基地：当作没筛
  const chosen = stations.some(item => item.value === station) ? station : ''
  const found = boxes.filter(row => (!chosen || row.station_id === chosen)
    && (!searching || [row.name, row.serial_no, row.unit_name, ...probeNames.get(row.device_id) ?? []].some(text => text && compact(text).includes(wanted))))
  const gone = found.filter(row => row.scrapped), kept = found.filter(row => !row.scrapped)
  const need = kept.filter(row => row.attention)
  const idle = kept.filter(row => !row.attention && row.state === 'NOT_INSTALLED')
  const good = kept.filter(row => !row.attention && row.state !== 'NOT_INSTALLED')
  // 按塘成员看不到没装的
  const sections = [['要处理', need], ['正常', good], ...(board?.scope === 'COMPANY' ? [['没装', idle]] : [])] as Array<[string, BoxRow[]]>
  const visible = sections.filter(([, rows]) => rows.length)
  const row = (box: BoxRow) => <Row key={box.device_id} box={box} access={access} org={org} onInstall={() => { setNotice(''); setInstalling(box) }} />

  return <section className="devices">
    <PageHeader className="device-list-head" title="设备" actions={<>
      <Segmented label="设备或维修单" value={view} options={[{ value: 'devices', label: '设备' }, { value: 'orders', label: '维修单', count: openOrders || undefined }]}
        onChange={value => { setView(value); setNotice(''); setScrapped(null); writeParam('device_view', value === 'orders' ? value : '') }} />
      {onDevices && canDo(access, org, 'ADD_BOX') && <Button variant="primary" className="device-list-add" onClick={() => openInstall('add-box', chosen ? { station_id: chosen } : {})}>加盒子</Button>}
    </>} />
    {!onDevices ? <WorkOrders client={client} org={org} access={access} onActiveCount={value => { counted.current = true; setOpenOrders(value) }} /> : <>
      {notice && <p role="status" className="device-list-notice">{notice}</p>}
      {error && <ErrorState message={error} onRetry={reload} />}
      {!board ? !error && <Loading /> : <>
        <div className="device-list-filters">
          {stations.length > 1 && <div className="ds-field"><div className="ds-select"><select className="ds-control ds-select__control" aria-label="基地" value={chosen}
            onChange={event => { setStation(event.target.value); writeParam('device_station', event.target.value) }}>
            <option value="">全部基地</option>{stations.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}
          </select></div></div>}
          <div className="ds-field"><input type="search" className="ds-control ds-input" aria-label="搜索设备" placeholder="搜索盒子、探头、塘" value={query}
            onChange={event => { setQuery(event.target.value); if (scrapped === 'failed') setScrapped(null) }} /></div>
        </div>
        {visible.map(([title, rows]) => <section key={title} className="devices-section device-list-section" aria-label={title}>
          <h2>{title} <span className="devices-muted ds-num">{rows.length}</span></h2>
          <ul className="devices-card">{rows.map(row)}</ul>
        </section>)}
        {gone.length > 0 && <ul className="devices-card device-list-gone" aria-label="已报废">{gone.map(row)}</ul>}
        {searching && scrapped === 'failed' && <ErrorState compact message="已报废的设备没有读取成功。" onRetry={() => setScrapped(null)} />}
        {!visible.length && !gone.length && (searching && scrapped === null ? <Loading /> : scrapped !== 'failed' && <EmptyState title={searching || chosen ? '没有这样的设备' : '还没有设备'} />)}
      </>}
    </>}
    {installing && <BoxDialog client={client} org={org} gatewayId={installing.device_id} title={actionLabel.INSTALL} onClose={() => setInstalling(null)}>
      {detail => <MoveBoxDialog client={client} org={org} detail={detail} onClose={() => setInstalling(null)} onDone={message => { setInstalling(null); setNotice(message); reload() }} />}
    </BoxDialog>}
  </section>
}

function Row({ box, access, org, onInstall }: { box: BoxRow; access: DeviceAccess; org: string; onInstall: () => void }) {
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
    </div>}
    <div className="device-list-end">{box.scrapped ? <Pill>{box.state_label}</Pill> : <Action box={box} access={access} org={org} onInstall={onInstall} />}</div>
  </li>
}
const readingText = ({ label, reference, value, unit }: Reading) =>
  `${label}${reference && !label.includes('参考值') ? '（参考值）' : ''} ${value === null ? '—' : [Number(value.toFixed(2)), unit].filter(part => part !== null).join(' ')}`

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
    TROUBLESHOOT: () => openAccessCheck(box.serial_no),
  }[action]
  return <Button size="sm" className="devices-row__action" aria-label={`${actionLabel[action]}：${box.name}`} onClick={go}>{actionLabel[action]}</Button>
}
