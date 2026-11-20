// 探头换塘：选同一基地里的目标塘 → 选目标塘里的盒子（单总线自动选）→ 填探头地址 → 确认；
// 复用 /collection 的 TRANSFER 与换盒配置导入（源盒移除、目标盒加入），错误码给出现场能看懂的说明。
// 设备清单给了探头现在的总线与地址时预填（目标盒有同名总线才选上）。
import { useEffect, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, EmptyState, Loading, NumberField, Select, TextField } from '../design'
import { plainError } from '../pondBoard/api'
import { deviceName, transferApi, transferErrors, withTarget, type Device, type TransferOptions, type TransferReceipt } from './api'

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const explain = (reason: unknown, fallback: string) => transferErrors[codeOf(reason)] ?? plainError(reason, fallback)

export default function SensorMoveDialog({ client, org, device, onClose, onDone }: {
  client: FarmClient; org: string; device: Device; onClose: () => void; onDone: (message: string) => void
}) {
  const [occurredAt] = useState(() => new Date().toISOString())
  const [options, setOptions] = useState<TransferOptions | null>(null)
  const [loadError, setLoadError] = useState('')
  const [unitId, setUnitId] = useState('')
  const [gatewayId, setGatewayId] = useState('')
  const [busId, setBusId] = useState(device.bus_id ?? '')
  const [address, setAddress] = useState(device.address != null ? String(device.address) : '')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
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
  const bus = target ? target.buses.find(b => b.bus_id === busId) ?? (target.buses.length === 1 ? target.buses[0] : undefined) : undefined

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!options || busy) return
    const n = Number(address)
    if (!unitId) { setError('请选择换到哪口塘'); return }
    if (!target) { setError(boxes.length ? '请选择目标塘里的盒子' : '目标塘还没有盒子，先给它加盒子'); return }
    if (!bus) { setError('请选择探头接在目标盒子的哪条总线'); return }
    if (!/^\d+$/.test(address) || n < 1 || n > 247) { setError('请填写探头地址（1–247，和探头上设的地址一致）'); return }
    if (![options.source.config_revision, target.config_revision].every(v => Number.isSafeInteger(v) && Number(v) > 0)) { setError('盒子的配置版本还没确认，请关闭后重新打开再试。'); return }
    setBusy(true); setError('')
    try {
      const value = await transferApi.transfer(client, org, device.device_id, {
        reason: note.trim() || '设备中心换塘', occurred_at: occurredAt, expected: withTarget(options.expected, target),
        target_gateway_id: target.gateway_id, target_bus_id: bus.bus_id, target_modbus_address: n,
        source_config_revision: options.source.config_revision, target_config_revision: target.config_revision,
      })
      setReceipt(value)
    } catch (reason) {
      setError(explain(reason, '换塘没有成功，请稍后再试。'))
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
      setConfigError(`${explain(reason, '采集配置没有更新成功。')} 换塘已经登记，可以稍后点“更新采集配置”重试，或在“更多农事功能 → 采集设备”里继续。`)
    } finally { setBusy(false) }
  }

  const title = `换塘 · ${deviceName(device)}`
  if (receipt) return (
    <Dialog open onClose={() => { if (!busy) onDone(`已登记换塘：${deviceName(device)}（采集配置待更新）`) }} title={title} size="md" closeOnScrim={false}
      footer={<><Button disabled={busy} onClick={() => onDone(`已登记换塘：${deviceName(device)}（采集配置待更新）`)}>稍后再说</Button>
        <Button variant="primary" loading={busy} onClick={() => void applyConfig()}>更新采集配置</Button></>}>
      <div className="device-move">
        <p className="device-move__ok" role="status">{`换塘已登记${receipt.review_status === 'PENDING' ? '（等待复核）' : ''}。`}</p>
        <p className="device-move__note">还要把两个盒子的采集配置更新好：原来的盒子不再读这只探头，新塘的盒子开始读它。更新后盒子联网会自动生效。</p>
        {configError && <p className="form-error" role="alert">{configError}</p>}
      </div>
    </Dialog>
  )
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} title={title} size="md" closeOnScrim={!busy}
      description="探头只能换到同一个基地里、已经有盒子的塘。"
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" type="submit" form={formId} loading={busy} disabled={!options}>确认换塘</Button></>}>
      {loadError ? <p className="form-error" role="alert">{loadError}</p> : !options ? <Loading label="正在读取可换的塘和盒子…" compact /> : (
        <form id={formId} className="board-form" onSubmit={e => void submit(e)} noValidate>
          {!units.length
            ? <EmptyState title="这个基地没有别的塘" description="探头只能在同一个基地里换塘。" compact />
            : <Select label="换到哪口塘" value={unitId} placeholder="请选择塘" onChange={e => { setUnitId(e.target.value); setGatewayId(''); setBusId(device.bus_id ?? '') }}
              options={units.map(u => ({ value: u.unit_id, label: u.name || u.code }))} />}
          {unitId && (boxes.length
            ? <Select label="接到哪个盒子" value={target?.gateway_id ?? ''} placeholder="请选择盒子" onChange={e => { setGatewayId(e.target.value); setBusId(device.bus_id ?? '') }}
              options={boxes.map(g => ({ value: g.gateway_id, label: g.name || '未命名盒子' }))} />
            : <p className="form-error" role="alert">这口塘还没有盒子，探头要接在盒子上：请先给这口塘加盒子。</p>)}
          {target && target.buses.length > 1 && (
            <Select label="接在哪条总线" value={bus?.bus_id ?? ''} placeholder="请选择总线" onChange={e => setBusId(e.target.value)}
              options={target.buses.map(b => ({ value: b.bus_id, label: b.bus_id }))} />
          )}
          {target && <NumberField label="探头地址" value={address} onChange={e => setAddress(e.target.value)} hint={device.address != null ? '已按探头现在的地址填好；和探头上设的 485 地址一致（1–247）' : '和探头上设的 485 地址一致（1–247）'} />}
          <TextField label="说明（选填）" value={note} maxLength={200} onChange={e => setNote(e.target.value)} placeholder="例如：2号塘缺溶氧探头，从1号塘挪过去" />
          {error && <p className="form-error" role="alert">{error}</p>}
        </form>
      )}
    </Dialog>
  )
}
