// 接入排查：查任意公司的盒子，看断在哪一段。能做什么只看后端给的 actions，网页不判断。
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Button, Checkbox, Drawer, EmptyState, ErrorState, Loading, PageHeader, Pill, Textarea, type Tone } from '../design'
import { fullDay, when } from '../devices/box/Line'
import { DialogForm } from '../devices/dialogs/shared'
import { devicesApi, type PlatformAction, type PlatformActionResult, type PlatformGateway, type PlatformRequest } from '../devices/devices.api'
import MoreMenu from '../MoreMenu'
import { plainError } from '../pondBoard/api'
import { TRY_AGAIN, useCommand } from '../useCommand'
import { useUnsavedGuard } from '../companySelection'
import { openCompanyBox, param, writeParam } from './ops.api'
import './ops.css'

/** 后端也给 RESTART_INSTALL，这里不做：点了会把安装记到平台人员名下，现场的人 24 小时内反而装不了。 */
type Action = Exclude<PlatformAction, 'RESTART_INSTALL'>
/** warning：要再确认一次的，确认时说清后果。 */
const ACTIONS: Record<Action, { label: string; submit: string; done: string; warning?: string; danger?: boolean }> = {
  EXTEND: { label: '延长一年', submit: '延长一年', done: '已延长' },
  RETIRE_LEGACY: { label: '停用旧版登记', submit: '停用', done: '旧版登记已停用' },
  QUARANTINE: { label: '隔离', submit: '隔离', done: '已隔离', warning: '隔离后盒子连不上平台，解除后恢复。', danger: true },
  RELEASE: { label: '解除隔离', submit: '解除隔离', done: '已解除隔离', warning: '解除后盒子可以重新连上平台。' },
  REVOKE: { label: '撤销接入', submit: '撤销接入', done: '已提交撤销', warning: '撤销后这台盒子不能再接入平台。', danger: true },
  APPROVE: { label: '批准申请', submit: '批准', done: '已批准' },
  CANCEL_REQUEST: { label: '取消申请', submit: '取消申请', done: '申请已取消' },
}
const IN_MENU: Action[] = ['RETIRE_LEGACY', 'QUARANTINE', 'RELEASE', 'REVOKE']
const REQUESTS: Record<PlatformRequest['action'], string> = { ENROLL: '接入', ROTATE: '换接入凭据', REVOKE: '撤销接入', RELEASE: '解除隔离' }
const REQUEST_STATUS: Record<string, string> = { PENDING_REVIEW: '等批准', APPROVED: '已批准，等处理', APPLYING: '正在处理', APPLIED: '已完成', REJECTED: '没批准', CANCELLED: '已取消', FAILED: '没成功', EXPIRED: '已过期' }
const PILLS: Record<string, [string, Tone]> = {
  INSTALLING: ['安装中', 'info'], OFFLINE: ['离线', 'crit'], PENDING: ['还没接入', 'neutral'], EXPIRED: ['凭据到期', 'crit'], QUARANTINED: ['已隔离', 'crit'], REVOKED: ['接入已撤销', 'crit'], DETACHED: ['已拆回', 'neutral'], SCRAPPED: ['已报废', 'neutral'],
}
const STAGES = [['WRITTEN', 'written', '写入程序'], ['ONLINE', 'online', '连上网络'], ['DATA', 'data', '平台收到数据']] as const

/** 哪家公司、哪个基地、哪台盒子：各公司的盒子常常重名，操作时都带上。 */
const placeOf = (row: PlatformGateway) => [row.organization_name, row.station_name, row.name, row.serial_no ? `机身编号 ${row.serial_no}` : `盒子编号 ${row.gateway_code}`].filter(Boolean).join(' / ')

const expiryText = (row: PlatformGateway) => `接入凭据 ${fullDay(row.credential_expires_at!)}${row.credential_state === 'EXPIRED' ? '已到期' : '到期'}`

type Opened = { gatewayId: string; show: 'REQUESTS' } | { gatewayId: string; show: Action; requestId?: string }

/** 撤销接入没做成、凭据也没再换过：盒子还能接入。申请记录新的在前，后端最多给 10 条。 */
const revokeFailed = (row: PlatformGateway) => {
  const last = row.requests.find(item => item.kind === 'CREDENTIAL' && (item.status === 'APPLIED' || item.action === 'REVOKE' && item.status === 'FAILED'))
  return last?.status === 'FAILED' && row.credential_state !== 'REVOKED'
}

export function AccessCheck() {
  const [text, setText] = useState(() => param('q')), [asked, setAsked] = useState(text)
  const [items, setItems] = useState<PlatformGateway[] | null>(null), [next, setNext] = useState<string | null>(null)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [notice, setNotice] = useState<{ gatewayId: string; text: string } | null>(null)
  const [opened, setOpened] = useState<Opened | null>(null)
  // 到期后刚延长的盒子，记延长时的最近联系时间：还没变就是还没连回来，不叫人去看电源
  const [extended, setExtended] = useState<Record<string, string | null>>({})
  // changes：名单内容每换一次加一，晚到的重读据此作废
  const ticket = useRef(0), changes = useRef(0)

  const load = async (q: string, cursor?: string) => {
    const mine = ++ticket.current
    setBusy(true); setError('')
    if (!cursor) { setItems(null); setNext(null) }
    try {
      const page = await devicesApi.platformGateways({ q, cursor })
      if (mine !== ticket.current) return
      if (!cursor) changes.current++
      setItems(current => cursor ? [...current ?? [], ...page.items.filter(item => !current?.some(old => old.gateway_id === item.gateway_id))] : page.items)
      setNext(page.next_cursor)
    } catch (reason) {
      if (mine === ticket.current) setError(plainError(reason, '盒子没有读取成功。'))
    } finally { if (mine === ticket.current) setBusy(false) }
  }
  useEffect(() => { void load(asked); return () => { ticket.current++ } }, [])
  const search = (value: string) => { const q = value.trim(); setAsked(q); setNotice(null); writeParam('q', q); void load(q) }
  const submit = (event: FormEvent) => { event.preventDefault(); search(text) }

  const put = (row: PlatformGateway) => { changes.current++; setItems(current => current?.map(item => item.gateway_id === row.gateway_id ? row : item) ?? null) }
  const reread = async (gatewayId: string) => {
    const mine = ++changes.current
    const row = (await devicesApi.platformGateways({ q: gatewayId })).items.find(item => item.gateway_id === gatewayId)
    if (!row) throw new Error('missing')
    if (mine === changes.current) put(row)
    return row
  }
  const row = opened && items?.find(item => item.gateway_id === opened.gatewayId)
  const close = () => setOpened(null)

  return <section className="devices ops">
    <PageHeader title="接入排查" actions={<form role="search" className="ops-search" onSubmit={submit}>
      <input type="search" className="ds-control ds-input" aria-label="查盒子" placeholder="机身编号或盒子名称" maxLength={128} value={text} onChange={event => { setText(event.target.value); if (!event.target.value && asked) search('') }} />
      <Button type="submit">查</Button>
    </form>} />
    {items?.map(item => <GatewayCard key={item.gateway_id} row={item} returning={item.gateway_id in extended && extended[item.gateway_id] === item.last_contact_at} notice={notice?.gatewayId === item.gateway_id ? notice.text : ''} onOpen={value => { setNotice(null); setOpened(value) }} />)}
    {error ? <ErrorState message={error} onRetry={() => { void load(asked, items && next ? next : undefined) }} />
      : !items ? <Loading /> : !items.length ? <EmptyState title={asked ? '没有找到这台盒子' : '没有装到一半或离线的盒子'} />
        : next && <Button className="ops-more" loading={busy} onClick={() => { void load(asked, next) }}>再看一些</Button>}
    {row && opened && (opened.show === 'REQUESTS'
      ? <Requests row={row} onClose={close} onAct={(show, requestId) => setOpened({ gatewayId: row.gateway_id, show, requestId })} />
      : <ActionDialog key={opened.show + opened.requestId} row={row} action={opened.show} requestId={opened.requestId} reread={() => reread(row.gateway_id)} onClose={close}
        onDone={(message, value) => { if (opened.show === 'EXTEND' && row.credential_state === 'EXPIRED') setExtended(current => ({ ...current, [row.gateway_id]: value.last_contact_at })); put(value); setNotice({ gatewayId: value.gateway_id, text: message }); close() }} />)}
  </section>
}

function GatewayCard({ row, returning, notice, onOpen }: { row: PlatformGateway; returning: boolean; notice: string; onOpen: (opened: Opened) => void }) {
  const { gateway_id: gatewayId, name, actions } = row, open = (show: Action) => onOpen({ gatewayId, show })
  const menu = [
    ...(row.requests.length ? [{ label: '申请记录', onSelect: () => onOpen({ gatewayId, show: 'REQUESTS' }) }] : []),
    ...IN_MENU.filter(action => actions.includes(action)).map(action => ({ label: ACTIONS[action].label, danger: ACTIONS[action].danger, onSelect: () => open(action) })),
  ]
  // 凭据到期、撤销的盒子连不上不是没电没网，不说离线，也不叫人去看电源
  const expired = row.credential_state === 'EXPIRED' && row.retirement !== 'SCRAPPED'
  const revoked = row.credential_state === 'REVOKED' && row.auth_status === 'ACTIVE' && row.problem !== 'INSTALLING'
  const offline = row.problem === 'OFFLINE' && !expired && !revoked && !returning
  const pills = [expired && 'EXPIRED', revoked && 'REVOKED', row.problem === 'OFFLINE' && !offline ? null : row.problem, row.auth_status, row.retirement].flatMap(code => code && PILLS[code] ? [PILLS[code]] : [])
  // 程序没写完的才要插电脑；别的离线多半是没电没网
  const hint = row.stopped_at === 'WRITTEN' && !row.retirement ? '要到现场插电脑处理' : offline ? '先看电源和网络' : ''
  // 还有旧登记时后端不给隔离
  const retireFirst = row.legacy_sensors.length > 0 && !actions.includes('QUARANTINE') && ['ACTIVE', 'PENDING'].includes(row.auth_status) && row.problem !== 'INSTALLING'
  return <section className="box-card ops-gateway" aria-label={name}>
    <header>
      <div className="ops-gateway__name"><h2>{name}</h2>{pills.map(([label, tone]) => <Pill key={label} tone={tone}>{label}</Pill>)}
        <span className="devices-muted">{[row.serial_no ?? row.gateway_code, row.organization_name, row.station_name].filter(Boolean).join(' / ')}</span></div>
      {menu.length > 0 && <MoreMenu label={`更多：${name}`} items={menu} />}
    </header>
    <ol className="ops-stages">{STAGES.map(([code, key, label]) => {
      const state = row.stages[key] ? 'done' : row.stopped_at === code ? 'stopped' : 'todo'
      const last = code === 'ONLINE' ? row.last_contact_at : code === 'DATA' ? row.last_data_at : null
      return <li key={code} data-state={state}><strong>{label}</strong>{state === 'stopped' && <span>断在这里</span>}{last && <span className="devices-muted ds-num">{when(last)}</span>}</li>
    })}</ol>
    <div className="ops-gateway__foot">
      <Button size="sm" aria-label={`看盒子：${name}`} onClick={() => openCompanyBox(row.organization_id, gatewayId)}>看盒子</Button>
      {actions.includes('EXTEND') && <Button size="sm" aria-label={`${ACTIONS.EXTEND.label}：${name}`} onClick={() => open('EXTEND')}>{ACTIONS.EXTEND.label}</Button>}
      {row.credential_expires_at && (expired || row.credential_state === 'EXPIRING' || returning && !notice) && <span>{expiryText(row)}</span>}
      {hint && <span>{hint}</span>}
      {retireFirst && <span className="devices-muted">停用旧版登记后才能隔离</span>}
      {row.onboarding?.actor_name && <span className="devices-muted">安装的人：{row.onboarding.actor_name}</span>}
    </div>
    {notice && <p role="status" className="ops-notice">{notice}</p>}
  </section>
}

function Requests({ row, onAct, onClose }: { row: PlatformGateway; onAct: (action: Action, requestId: string) => void; onClose: () => void }) {
  return <Drawer open size="sm" title="申请记录" description={placeOf(row)} onClose={onClose}>
    <ul className="box-changes">{row.requests.map(item => <li key={item.request_id}>
      <div><strong>{REQUESTS[item.action] ?? '接入申请'}</strong><span>{item.maintenance_required ? '要到现场处理' : REQUEST_STATUS[item.status] ?? '状态不明'}</span></div>
      {item.reason && <p>{item.reason}</p>}
      <p className="devices-muted">{[item.actor_name, when(item.created_at)].filter(Boolean).join(' ')}</p>
      <div className="box-changes__actions">
        {item.can_approve && row.actions.includes('APPROVE') && <Button size="sm" variant="primary" onClick={() => onAct('APPROVE', item.request_id)}>批准</Button>}
        {item.can_cancel && row.actions.includes('CANCEL_REQUEST') && <Button size="sm" onClick={() => onAct('CANCEL_REQUEST', item.request_id)}>取消申请</Button>}
      </div>
    </li>)}</ul>
  </Drawer>
}

function ActionDialog({ row, action, requestId, reread, onClose, onDone }: {
  row: PlatformGateway; action: Action; requestId?: string; reread: () => Promise<PlatformGateway>
  onClose: () => void; onDone: (message: string, row: PlatformGateway) => void
}) {
  const { label, submit: submitLabel, done } = ACTIONS[action]
  const [reason, setReason] = useState(''), [confirming, setConfirming] = useState(false), [understood, setUnderstood] = useState(false)
  const { run, busy, uncertain, error } = useCommand<PlatformActionResult>(undefined, undefined, TRY_AGAIN)
  useUnsavedGuard(busy || uncertain)
  const request = row.requests.find(item => item.request_id === requestId)
  // 批准才让撤销、解除生效，所以和直接做一样要确认
  const { warning, danger } = action === 'APPROVE' && (request?.action === 'REVOKE' || request?.action === 'RELEASE') ? ACTIONS[request.action] : ACTIONS[action]
  const releasing = action === 'RELEASE' || action === 'APPROVE' && request?.action === 'RELEASE'
  const allowed = row.actions.includes(action) && (!requestId || !!(action === 'APPROVE' ? request?.can_approve : request?.can_cancel))
  const submit = async () => {
    if (warning && !confirming) return setConfirming(true)
    const body = { action, version: request?.version ?? row.version, reason: reason.trim(), ...(requestId ? { request_id: requestId } : {}) }
    const result = await run(key => devicesApi.platformAction(row.gateway_id, body, key), async () => { await reread(); return undefined })
    if (!result) return
    const waiting = !requestId && result.gateway.requests.some(item => item.request_id === result.request_id && item.status === 'PENDING_REVIEW')
    const until = result.gateway.credential_expires_at
    if (action === 'EXTEND' && until) return onDone(`已延长到 ${fullDay(until)}`, result.gateway)
    onDone(waiting ? '已提交，等另一位平台人员批准' : done, result.gateway)
  }
  // 没做成的多半是盒子的情况变了：关掉时重读这一台
  const leave = () => { if (error) void reread().catch(() => {}); onClose() }
  const frame = { title: confirming ? `确认${label}` : label, description: placeOf(row), busy, uncertain, error: error || (allowed || busy || uncertain ? '' : '这台盒子现在不能做这一步了。'), onSubmit: () => { void submit() }, onClose: leave }
  // 结果不明时要能原样再发，不看 allowed
  const blocked = !uncertain && (!allowed || !reason.trim())
  if (confirming) return <DialogForm {...frame} submitLabel={`确认${label}`} danger={danger} disabled={blocked || !understood}>
    <p>{warning}</p>{releasing && revokeFailed(row) && <p><strong>这台盒子上次撤销接入没做成，解除后又能接入平台。确实要停用就先取消，再点“撤销接入”。</strong></p>}<Checkbox label="我知道了" checked={understood} onChange={event => setUnderstood(event.target.checked)} />
  </DialogForm>
  return <DialogForm {...frame} submitLabel={warning ? '下一步' : submitLabel} disabled={blocked}>
    {action === 'RETIRE_LEGACY' && <ul className="ops-legacy">{row.legacy_sensors.map(item => <li key={item.sensor_id}><strong>{item.metric_name ?? `指标 ${item.metric_code}`}</strong><span className="devices-muted">{[item.sensor_code, item.modbus_address !== null && `地址 ${item.modbus_address}`].filter(Boolean).join('，')}</span></li>)}</ul>}
    {action === 'EXTEND' && row.credential_expires_at && <p>{expiryText(row)}</p>}
    {request && <p>{REQUESTS[request.action]}{request.reason && `：${request.reason}`}</p>}
    <Textarea label="原因" required maxLength={500} value={reason} onChange={event => setReason(event.target.value)} />
  </DialogForm>
}
