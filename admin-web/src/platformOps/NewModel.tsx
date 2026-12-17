// 新增型号：上传说明书 → 核对 → 发布。核对沿用 TemplateEditor，试读前先选一台盒子。
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useAdminPond } from '../AdminPondContext'
import { adminApi } from '../api'
import { FarmClient } from '../api/farm'
import type { MyCompany } from '../companySelection'
import { Button, Select, TextField } from '../design'
import BoxPondProvider, { useBoxPondStopped } from '../devices/BoxPondProvider'
import { portName, Reading, useLoaded, validAddress } from '../devices/dialogs/shared'
import { devicesApi, isBox, type BoxDetail, type ModelRequest, type PlatformModel } from '../devices/devices.api'
import { InstallShell } from '../devices/install/InstallShell'
import { plainError } from '../pondBoard/api'
import SensorDocumentUploader from '../SensorDocumentUploader'
import type { Connection } from '../SensorReadProbe'
import { TemplateEditor, type Draft, type Published } from '../SensorTemplateWorkspace'
import type { Gateway, ProtocolMetric } from '../types'
import { AddToList, type ListedSource, type ModelDefaults } from './ModelForm'

/** 从哪开始：登记、草稿、给已有型号建新版本；都没有就是从头加。 */
export type NewModelStart = { org: string; request?: ModelRequest; draftId?: string; previous?: Published }
type Editing = { draft?: Draft; published?: Published }
const STEPS = ['上传说明书', '核对', '发布']

export function NewModel({ start, companies, metrics, models, onCompany, onClose }: {
  start: NewModelStart; companies: readonly MyCompany[]; metrics: ProtocolMetric[]; models: PlatformModel[]
  /** 型号已经存到这家公司名下：名单页换到这家，没发布完也找得到。 */
  onCompany: (org: string) => void
  onClose: (message?: string) => void
}) {
  const { request, previous, draftId } = start
  const [org, setOrg] = useState(start.org)
  const [editing, setEditing] = useState<Editing | null>(() => previous ? { published: previous } : null)
  const [checked, setChecked] = useState<ListedSource | null>(null)
  const [error, setError] = useState(''), [opening, setOpening] = useState(false)
  const ticket = useRef(0), name = useRef(previous?.model_name ?? ''), sourceRef = useRef('')
  const open = async (id: string) => {
    const mine = ++ticket.current
    setError(''); setOpening(true)
    try {
      const draft = await adminApi.read<Draft>('/sensor-model-templates/drafts/' + encodeURIComponent(id))
      if (mine === ticket.current) { name.current = draft.model_name; sourceRef.current = draft.source_ref; setEditing({ draft }) }
    } catch (reason) {
      if (mine === ticket.current) setError(plainError(reason, '草稿没有读取成功。'))
    } finally { if (mine === ticket.current) setOpening(false) }
  }
  useEffect(() => { if (draftId) void open(draftId); return () => { ticket.current++ } }, [])

  const company = companies.find(item => item.organization_id === org)?.name ?? request?.organization.name ?? ''
  const about = [company, request?.model_name ?? previous?.model_name].filter(Boolean).join(' / ')
  const shell = (current: number, children: ReactNode, place: ReactNode = about, back?: () => void) => <InstallShell title={previous ? '建新版本' : '新增型号'} place={place} steps={STEPS} current={current} onBack={back}>{children}</InstallShell>

  if (checked) {
    // 同一个型号的上一版填过的资料带过来
    const same = models.filter(item => item.template_id === checked.template_id).sort((a, b) => b.version - a.version)[0]
    const initial: ModelDefaults = same ? { display_name: same.display_name, use_kind: same.use_kind, factory_address: same.factory_address, address_profile: same.address_profile } : {}
    return shell(2, <AddToList inline models={models} source={checked} name={name.current} initial={initial} request={request} onClose={added => onClose(added ? '型号已加到平台名单' : undefined)} onDone={() => onClose('已发布，公司加探头时能选到')} />, [company, name.current].filter(Boolean).join(' / '))
  }
  if (editing) return shell(1, <TryRead org={org}>{(gateways, connection, picker) => <TemplateEditor inline probeWith={picker} organizationId={org} metrics={metrics} gateways={gateways} connection={connection} draft={editing.draft} published={editing.published}
    backLabel="‹ 返回" publishLabel="核对好了" onSavedDraft={draft => { name.current = draft.model_name; sourceRef.current = draft.source_ref }} onClose={() => previous || draftId ? onClose() : setEditing(null)} onDone={() => onClose('草稿已作废')}
    onPublished={key => {
      const at = key.lastIndexOf(':')
      onCompany(org)
      setChecked({ organization_id: org, template_id: key.slice(0, at), version: Number(key.slice(at + 1)), source_ref: sourceRef.current })
    }} />}</TryRead>)
  const choose = !request && !draftId && companies.length > 1
  return shell(0, <>
    {error && <p role="alert" className="box-error">{error}{draftId && <Button size="sm" variant="text" onClick={() => { void open(draftId) }}>重新读取</Button>}</p>}
    {opening && <p role="status" className="devices-muted">正在打开草稿…</p>}
    {!draftId && <>
      <SensorDocumentUploader key={org} organizationId={org} canEdit onDraft={id => { void open(id) }} />
      <div><Button variant="text" disabled={opening} onClick={() => { name.current = ''; setEditing({}) }}>没有说明书，自己填</Button></div>
    </>}
  </>, choose ? <Select fieldClassName="ops-place" label="资料存在哪家公司" value={org} options={companies.map(item => ({ value: item.organization_id, label: item.name }))}
    onChange={event => { ticket.current++; setOpening(false); setError(''); setOrg(event.target.value) }} /> : about, () => onClose())
}

/** 还没选盒子时的空位：一直套着同一层，选盒子、换盒子时核对的内容不会丢。 */
const NO_BOX = { box: { gateway_id: '' }, unit: null, station: { station_id: '' } } as unknown as BoxDetail
const CANNOT_READ = ['OFFLINE', 'INSTALLING', 'ACCESS_STOPPED']

function TryRead({ org, children }: { org: string; children: (gateways: Gateway[], connection: Connection, picker: ReactNode) => ReactNode }) {
  const client = useMemo(() => new FarmClient(), [])
  const [gatewayId, setGatewayId] = useState(''), [chosen, setChosen] = useState(''), [address, setAddress] = useState('')
  const boxes = useLoaded(async () => {
    await client.companyContext(org)
    return (await devicesApi.board(client, org)).items.filter(isBox).filter(row => row.installed && !row.scrapped)
  }, [client, org])
  const detail = useLoaded(async () => gatewayId ? devicesApi.box(client, org, gatewayId) : null, [client, org, gatewayId])
  const current = detail.data?.box.gateway_id === gatewayId ? detail.data : null
  const buses = current?.technical?.buses ?? [], busId = buses.length === 1 ? buses[0].bus_id : buses.some(bus => bus.bus_id === chosen) ? chosen : ''
  const connection: Connection = { gatewayId: current ? gatewayId : '', busId, address: validAddress(address) ? Number(address) : 0, busCount: buses.length || undefined }
  const picker = <div className="ops-try">
    {boxes.data ? <Select label="试读用哪台盒子" placeholder={boxes.data.length ? '请选择' : '这家公司还没有装好的盒子'} value={gatewayId} onChange={event => { setGatewayId(event.target.value); setChosen('') }}
      options={boxes.data.map(row => ({ value: row.gateway_id, label: CANNOT_READ.includes(row.state) ? `${row.name}（${row.state_label}）` : row.name, disabled: CANNOT_READ.includes(row.state) }))} /> : <Reading failed={boxes.failed} retry={boxes.retry} />}
    {buses.length > 1 && <Select label="接在哪一路" placeholder="请选择" value={busId} onChange={event => setChosen(event.target.value)} options={buses.map(bus => ({ value: bus.bus_id, label: portName(bus.bus_id, buses) }))} />}
    {current && <TextField label="探头地址" inputMode="numeric" maxLength={3} error={address && !validAddress(address) && '填 1 到 247 的数'} value={address} onChange={event => setAddress(event.target.value)} />}
    {gatewayId && !current && <Reading failed={detail.failed} retry={detail.retry} />}
  </div>
  return <BoxPondProvider detail={current ?? NO_BOX}><InBox onRetry={detail.retry}>{(gateways, problem) => children(gateways, connection, <>{picker}{problem}</>)}</InBox></BoxPondProvider>
}
function InBox({ children, onRetry }: { children: (gateways: Gateway[], problem: ReactNode) => ReactNode; onRetry: () => void }) {
  const pond = useAdminPond(), stopped = useBoxPondStopped()
  return <>{children(pond?.gateways ?? [], stopped && pond && <Reading failed retry={onRetry} />)}</>
}
