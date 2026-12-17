// 技术详情：机身编号、各路通信参数、接入凭据、设置版本、控制暂停。按塘成员没有这一块。
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { usePondApi } from '../../AdminPondContext'
import type { FarmClient } from '../../api/farm'
import { Button, Dialog, Textarea, TextField } from '../../design'
import { useCommand } from '../../useCommand'
import type { BoxDetail, DeviceAction } from '../devices.api'
import type { BoxDialog } from './BoxCards'
import { checkApi, type Options } from './checkInstall.api'
import { busLabel, fullDay, Line } from './Line'

const AUTH: Record<string, string> = { ACTIVE: '有效', PENDING: '还没生效', QUARANTINED: '平台停了接入', REVOKED: '已撤销' }
function credentialText({ auth_status: auth, credential_state: state, credential_expires_at: at }: NonNullable<BoxDetail['technical']>) {
  if (auth === 'ACTIVE' && state === 'EXPIRED' && at) return `${fullDay(at)}已到期`
  const text = AUTH[auth === 'ACTIVE' && state === 'REVOKED' ? state : auth] ?? auth
  return auth === 'ACTIVE' && at ? `${text}，${fullDay(at)}到期` : text
}
const PARITY: Record<string, string> = { N: '无校验', E: '偶校验', O: '奇校验' }

export default function BoxTechnical({ client, org, detail, can, placed, staff, upgrade, reread, onDialog, onSaved }: {
  client: FarmClient; org: string; detail: BoxDetail
  can: (action: DeviceAction) => boolean; placed: boolean
  /** 平台人员才能更正机身编号。 */
  staff: boolean
  upgrade: string; reread: () => Promise<BoxDetail>
  onDialog: (dialog: BoxDialog) => void; onSaved: (message: string) => void
}) {
  const [opened, setOpened] = useState(false), [fixing, setFixing] = useState(false)
  const { technical, box, settings } = detail
  if (!technical) return null
  const { desired_revision: desired, reported_revision: reported } = technical
  return <details className="box-card" onToggle={event => setOpened(event.currentTarget.open)}>
    <summary>技术详情</summary>
    <div className="box-lines">
      <Line name="机身编号" action={staff && placed && <Button variant="text" size="sm" onClick={() => setFixing(true)}>更正</Button>}>{technical.serial_no ?? '—'}</Line>
      <Line name="通信参数" action={placed && technical.buses.length > 0 && can('CONFIGURE') && <Button variant="text" size="sm" aria-label="改通信参数" onClick={() => onDialog('busParams')}>改</Button>}>
        {technical.buses.length ? technical.buses.map(bus => <div key={bus.bus_id}>{[busLabel(bus.bus_id, technical.buses.length), bus.baudrate, PARITY[bus.parity] ?? bus.parity, `停止位 ${bus.stop_bits}`].filter(Boolean).join(' ')}</div>) : '—'}</Line>
      <Line name="接入凭据">{credentialText(technical)}</Line>
      <Line name="设置版本">{desired ? `第 ${desired} 版，${reported === desired ? '盒子已收到' : reported ? `盒子还在用第 ${reported} 版` : '盒子还没收到'}` : '—'}</Line>
      {placed && can('UPGRADE') && settings.app?.active_version && !upgrade && <Line name="程序" action={<Button variant="text" size="sm" onClick={() => onDialog('upgrade')}>退回上一版</Button>}>{settings.app.active_version}</Line>}
      {opened && box.installed && (can('CONTROL_PAUSE') || can('CONTROL_RECONFIRM')) && <ControlLine client={client} org={org} gatewayId={box.gateway_id} canPause={can('CONTROL_PAUSE')} canConfirm={can('CONTROL_RECONFIRM')} onSaved={onSaved} />}
    </div>
    {fixing && <SerialDialog detail={detail} reread={reread} onClose={() => setFixing(false)} onSaved={() => { setFixing(false); onSaved('机身编号已更正') }} />}
  </details>
}

function SerialDialog({ detail, reread, onClose, onSaved }: { detail: BoxDetail; reread: () => Promise<BoxDetail>; onClose: () => void; onSaved: () => void }) {
  const api = usePondApi(), latest = useRef(api); latest.current = api
  const [serial, setSerial] = useState(detail.technical?.serial_no ?? '')
  const wanted = serial.trim(), version = detail.box.gateway_version
  const { run, busy, uncertain, error } = useCommand<object>(
    key => latest.current.mutate<object>('/gateways/' + encodeURIComponent(detail.box.gateway_code), 'PATCH', { serial_no: wanted, version }, { version, idempotencyKey: key }),
    async () => { const fresh = await reread(); return fresh.technical?.serial_no === wanted ? fresh : undefined })
  const locked = busy || uncertain
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!uncertain && wanted === detail.technical?.serial_no) return onClose()
    if (await run()) onSaved()
  }
  return <Dialog open title="更正机身编号" description={detail.box.name} onClose={onClose} closeDisabled={locked} closeOnScrim={false}
    footer={<><Button disabled={locked} onClick={onClose}>取消</Button><Button variant="primary" type="submit" form="box-serial" loading={busy} disabled={!wanted}>保存</Button></>}>
    <form id="box-serial" className="box-form" onSubmit={event => { void submit(event) }}>
      <TextField label="机身编号" maxLength={128} disabled={locked} value={serial} onChange={event => setSerial(event.target.value)} />
      {error && <p role="alert" className="box-error">{error}</p>}
    </form>
  </Dialog>
}

function ControlLine({ client, org, gatewayId, canPause, canConfirm, onSaved }: { client: FarmClient; org: string; gatewayId: string; canPause: boolean; canConfirm: boolean; onSaved: (message: string) => void }) {
  const [options, setOptions] = useState<Options | null>(null), [failed, setFailed] = useState(false)
  const [asking, setAsking] = useState(false), [reason, setReason] = useState('')
  const ticket = useRef(0)
  const load = useCallback(async () => {
    const mine = ++ticket.current
    setFailed(false)
    try {
      const value = await checkApi.options(client, org, canPause ? 'CONTROL_PAUSE' : 'CONTROL_RECONFIRM', gatewayId)
      if (mine === ticket.current) setOptions(value)
    } catch { if (mine === ticket.current) setFailed(true) }
  }, [client, org, gatewayId, canPause])
  useEffect(() => { void load(); return () => { ticket.current += 1 } }, [load])
  const { run, busy, uncertain, error } = useCommand<object>(undefined, async () => { await load(); return undefined })
  const control = options?.source.control, paused = control?.state === 'PAUSED', snapshot = control?.confirmation_snapshot
  // 装好以后没换过地方的盒子没有可确认的内容：不是谁暂停的，也点不了重新确认
  const verb = paused ? '重新确认' : '暂停'
  const locked = busy || uncertain
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const path = `/gateways/${encodeURIComponent(gatewayId)}/${paused ? 'control-reconfirmations' : 'control-pauses'}`
    const body = { reason: reason.trim(), expected: options!.expected, ...(paused ? snapshot : {}) }
    if (!await run(key => checkApi.send(client, org, path, body, key), async () => { await load(); return undefined })) return
    setAsking(false); setReason(''); void load()
    onSaved(paused ? '控制已重新确认' : '控制已暂停')
  }
  return <>
    <Line name="控制" action={failed ? <Button variant="text" size="sm" onClick={() => { void load() }}>重新读取</Button>
      : control && (paused ? canConfirm && snapshot : canPause) && <Button variant="text" size="sm" onClick={() => setAsking(true)}>{verb}控制</Button>}>
      {failed ? '没有读出来' : !control ? '正在读取…' : !paused ? '已确认' : snapshot ? '已暂停' : '还不能远程控制'}</Line>
    {asking && <Dialog open title={`${verb}控制`} onClose={() => setAsking(false)} closeDisabled={locked} closeOnScrim={false}
      footer={<><Button disabled={locked} onClick={() => setAsking(false)}>取消</Button><Button variant="primary" type="submit" form="box-control" loading={busy} disabled={!reason.trim()}>{verb}</Button></>}>
      <form id="box-control" className="box-form" onSubmit={event => { void submit(event) }}>
        <Textarea label="原因" maxLength={2000} disabled={locked} value={reason} onChange={event => setReason(event.target.value)} />
        {error && <p role="alert" className="box-error">{error}</p>}
      </form>
    </Dialog>}
  </>
}
