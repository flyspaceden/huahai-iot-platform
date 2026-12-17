// 探头换塘：选同一基地里的目标塘 → 选目标塘里的盒子（只有一路 485 时不用选接在哪一路）→ 填探头地址 → 确认；
// 复用 /collection 的 TRANSFER 与换盒配置导入（源盒移除、目标盒加入），错误码给出现场能看懂的说明。
// 设备清单给了探头现在的地址时预填；目标盒子有两路 485 时接在哪一路要用户选，不预选。
import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { busName, NO_CONFIG_TARGET, soleBus } from '../busName'
import { Button, Dialog, EmptyState, Loading, NumberField, Select, TextField } from '../design'
import { newCommandId, plainError } from '../pondBoard/api'
import { deviceName, transferApi, transferErrors, withTarget, type Device, type TransferOptions, type TransferReceipt } from './api'
import { uncertainResult } from '../useCommand'

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const explain = (reason: unknown, fallback: string) => transferErrors[codeOf(reason)] ?? plainError(reason, fallback)

export default function SensorMoveDialog({ client, org, device, canSync = true, unitTypes = {}, onClose, onDone }: {
  client: FarmClient; org: string; device: Device
  /** 单元编号 → 类型（POND / FIELD…），取自公司资料；换塘选项里不带类型，次要文字靠它说“塘”或“地块” */
  unitTypes?: Record<string, string>
  /** 有采集配置权限：登记后可当场“更新采集配置”；没有时提示待有权限的人在设备中心同步 */
  canSync?: boolean
  onClose: () => void; onDone: (message: string) => void
}) {
  // 这次换塘的操作编号：上次结果不明（网络断开等）时再点“确认换塘”沿用原编号、原内容，服务端按编号回放，不会做两次
  const command = useRef<{ id: string; body: Record<string, unknown>; uncertain: boolean } | null>(null)
  const [occurredAt] = useState(() => new Date().toISOString())
  const [options, setOptions] = useState<TransferOptions | null>(null)
  const [loadError, setLoadError] = useState('')
  const [unitId, setUnitId] = useState('')
  const [gatewayId, setGatewayId] = useState('')
  const [busId, setBusId] = useState('')
  const [address, setAddress] = useState(device.address != null ? String(device.address) : '')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  // 上次结果不明：锁住表单，只能按原内容重试，直到结果确认（成功，或明确没做成）
  const [locked, setLocked] = useState(false)
  const [busy, setBusy] = useState(false)
  const [receipt, setReceipt] = useState<TransferReceipt | null>(null)
  const [configError, setConfigError] = useState('')
  const formId = 'sensor-move-form'

  useEffect(() => {
    let live = true
    transferApi.options(client, org, device.device_id, occurredAt)
      .then(value => { if (live) setOptions(value) })
      .catch(reason => { if (live) setLoadError(explain(reason, '换塘需要的资料没有读取成功，请稍后再试。')) })
    return () => { live = false }
  }, [client, org, device.device_id, occurredAt])

  const sourceGateway = options?.source.current_installation?.gateway_id ?? device.gateway_id
  // 只能换到同一基地里的其他塘
  const units = (options?.units ?? []).filter(u => u.station_id === device.station_id && u.unit_id !== device.unit_id)
  const boxes = (options?.gateways ?? []).filter(g => g.current_deployment?.unit_id === unitId && g.gateway_id !== sourceGateway)
  const target = boxes.find(g => g.gateway_id === gatewayId) ?? (boxes.length === 1 ? boxes[0] : undefined)
  // 选中的目标是地块时，次要文字说“地块”，否则说“塘”
  const toField = (units.find(u => u.unit_id === unitId)?.unit_type ?? unitTypes[unitId]) === 'FIELD', to = toField ? '地块' : '塘'
  const bus = target ? target.buses.find(b => b.bus_id === (soleBus(target) || busId)) : undefined

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!options || busy) return
    if (locked) { void send(); return }
    const n = Number(address)
    if (!unitId) { setError('请选择换到哪口塘'); return }
    if (!target) { setError(boxes.length ? '请选择目标塘里的盒子' : '目标塘还没有盒子，先给它加盒子'); return }
    if (!target.buses.length) { setError(NO_CONFIG_TARGET); return }
    if (!bus) { setError('请选择接在哪一路'); return }
    if (!/^\d+$/.test(address) || n < 1 || n > 247) { setError('请填写探头地址（1–247，和探头上设的地址一致）'); return }
    if (![options.source.config_revision, target.config_revision].every(v => Number.isSafeInteger(v) && Number(v) > 0)) { setError('盒子的配置版本还没确认，请关闭后重新打开再试。'); return }
    void send(n, target, bus.bus_id)
  }

  async function send(n?: number, target?: TransferOptions['gateways'][number], busId?: string) {
    if (!options) return
    setBusy(true); setError('')
    try {
      if (!command.current?.uncertain) {
        if (!target || !busId || n == null) return
        const body = {
          reason: note.trim() || '设备中心换塘', occurred_at: occurredAt, expected: withTarget(options.expected, target),
          target_gateway_id: target.gateway_id, target_bus_id: busId, target_modbus_address: n,
          source_config_revision: options.source.config_revision, target_config_revision: target.config_revision,
        }
        command.current = { id: newCommandId(), body, uncertain: false }
      }
      const value = await transferApi.transfer(client, org, device.device_id, { ...command.current.body, client_command_id: command.current.id })
      command.current = null
      setLocked(false)
      setReceipt(value)
    } catch (reason) {
      const unknown = uncertainResult(reason)
      if (command.current) command.current.uncertain = unknown
      setLocked(unknown)
      setError(`${explain(reason, '换塘没有成功，请稍后再试。')}${unknown ? ' 结果还不确定：已锁住填写的内容，只能点“按原内容重试”核对，不会换两次。' : ''}`)
    } finally { setBusy(false) }
  }

  /** 登记换塘后，把两个盒子的采集配置更新好（源盒移除、目标盒加入），探头才会在新塘开始上报。 */
  async function applyConfig() {
    if (!receipt || busy) return
    setBusy(true); setConfigError('')
    try {
      const plan = await transferApi.plan(client, org, receipt.change_id)
      if (!plan.source.already_configured) await transferApi.importPlan(client, org, plan, 'SOURCE', note.trim() || '设备中心换塘')
      if (!plan.target.already_configured) await transferApi.importPlan(client, org, plan, 'TARGET', note.trim() || '设备中心换塘')
      onDone(`已换塘：${deviceName(device)} → ${units.find(u => u.unit_id === unitId)?.name ?? '新塘'}；采集配置已更新，盒子联网后自动生效。`)
    } catch (reason) {
      setConfigError(`${explain(reason, '采集配置没有更新成功。')} 换塘已经登记，可以再点“更新采集配置”重试；关闭后设备中心会标“配置待同步”，也可以在那里点“同步配置”。`)
    } finally { setBusy(false) }
  }

  const title = `换塘 · ${deviceName(device)}`
  const later = `已登记换塘：${deviceName(device)}（采集配置待同步：设备中心会标“配置待同步”，同步前这只探头不会出数据）`
  if (receipt && !canSync) return (
    <Dialog open onClose={() => onDone(later)} title={title} size="md" closeOnScrim={false}
      footer={<Button variant="primary" onClick={() => onDone(later)}>知道了</Button>}>
      <div className="device-move">
        <p className="device-move__ok" role="status">{`换塘已登记${receipt.review_status === 'PENDING' ? '（等待复核）' : ''}。`}</p>
        <p className="device-move__note">{`还要把两个盒子的采集配置同步好，探头才会在新${to}出数据。`}你没有采集配置权限：请有权限的人在设备中心点这只探头的“同步配置”。</p>
      </div>
    </Dialog>
  )
  if (receipt) return (
    <Dialog open onClose={() => { if (!busy) onDone(later) }} title={title} size="md" closeOnScrim={false}
      footer={<><Button disabled={busy} onClick={() => onDone(later)}>稍后再说</Button>
        <Button variant="primary" loading={busy} onClick={() => void applyConfig()}>更新采集配置</Button></>}>
      <div className="device-move">
        <p className="device-move__ok" role="status">{`换塘已登记${receipt.review_status === 'PENDING' ? '（等待复核）' : ''}。`}</p>
        <p className="device-move__note">{`还要把两个盒子的采集配置更新好：原来的盒子不再读这只探头，新${to}的盒子开始读它。更新后盒子联网会自动生效。`}</p>
        {configError && <p className="form-error" role="alert">{configError}</p>}
      </div>
    </Dialog>
  )
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} title={title} size="md" closeOnScrim={!busy}
      description="探头只能换到同一个基地里、已经有盒子的塘。"
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" type="submit" form={formId} loading={busy} disabled={!options}>{locked ? '按原内容重试' : '确认换塘'}</Button></>}>
      {loadError ? <p className="form-error" role="alert">{loadError}</p> : !options ? <Loading label="正在读取可换的塘和盒子…" compact /> : (
        <form id={formId} className="board-form" onSubmit={e => void submit(e)} noValidate>
          {!units.length
            ? <EmptyState title="这个基地没有别的塘" description="探头只能在同一个基地里换塘。" compact />
            : <Select label="换到哪口塘或哪块地" disabled={locked} value={unitId} placeholder="请选择塘口或地块" onChange={e => { setUnitId(e.target.value); setGatewayId(''); setBusId('') }}
              options={units.map(u => ({ value: u.unit_id, label: u.name || u.code }))} />}
          {unitId && (boxes.length
            ? <Select label="接到哪个盒子" disabled={locked} value={target?.gateway_id ?? ''} placeholder="请选择盒子" onChange={e => { setGatewayId(e.target.value); setBusId('') }}
              options={boxes.map(g => ({ value: g.gateway_id, label: g.name || '未命名盒子' }))} />
            : <p className="form-error" role="alert">{toField ? '这块地还没有盒子，探头要接在盒子上：请先给这块地加盒子。' : '这口塘还没有盒子，探头要接在盒子上：请先给这口塘加盒子。'}</p>)}
          {target && target.buses.length > 1 && (
            <Select label="接在哪一路" disabled={locked} value={bus?.bus_id ?? ''} placeholder="请选择" onChange={e => setBusId(e.target.value)}
              options={target.buses.map(b => ({ value: b.bus_id, label: busName(b.bus_id, target.buses.length) }))} />
          )}
          {target && <NumberField label="探头地址" disabled={locked} value={address} onChange={e => setAddress(e.target.value)} hint={device.address != null ? '已按探头现在的地址填好；和探头上设的 485 地址一致（1–247）' : '和探头上设的 485 地址一致（1–247）'} />}
          <TextField label="说明（选填）" disabled={locked} value={note} maxLength={200} onChange={e => setNote(e.target.value)} placeholder="例如：2号塘缺溶氧探头，从1号塘挪过去" />
          {error && <p className="form-error" role="alert">{error}</p>}
        </form>
      )}
    </Dialog>
  )
}
