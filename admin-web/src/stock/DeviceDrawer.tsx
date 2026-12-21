// 一台设备：给了谁、哪张单进的、哪张单出的、改动记录；能改序列号、标报损和报废。
import { useCallback, useEffect, useState } from 'react'
import { Button, Drawer, ErrorState, Loading, Pill, TextField } from '../design'
import { Line, when } from '../devices/box/Line'
import '../devices/devices.css'
import { uiError } from '../uiError'
import { useCommand } from '../useCommand'
import type { LabelItem } from './Labels'
import { LIMITS } from './match'
import { moneyText } from './money'
import { ReasonDialog } from './ReasonDialog'
import { METHODS, STATES, stockApi, type Change, type DeviceAction, type DeviceDetail, type DeviceState, type Purpose } from './stock.api'

export const stateTone = (state: DeviceState) => state === 'IN_STOCK' ? 'ok' as const : state === 'SHIPPED' ? 'info' as const : state === 'DAMAGED' ? 'warn' as const : 'neutral' as const
/** 每种状态下能做的一件事。 */
const ACTIONS: Partial<Record<DeviceState, { action: DeviceAction; label: string }>> = {
  IN_STOCK: { action: 'DAMAGE', label: '标报损' }, DAMAGED: { action: 'UNDO_DAMAGE', label: '撤回报损' }, SHIPPED: { action: 'SCRAP', label: '标报废' }, SCRAPPED: { action: 'UNDO_SCRAP', label: '撤回报废' },
}
const ACTION_TEXT: Record<string, string> = {
  RECEIVE: '进货', UPDATE: '改序列号', SHIP: '出库', VOID_SHIPMENT: '作废出库', REPLACED: '被换下', UNDO_REPLACED: '取消换下',
  DAMAGE: '报损', UNDO_DAMAGE: '撤回报损', SCRAP: '报废', UNDO_SCRAP: '撤回报废', VOID_RECEIPT: '作废进货',
}
function changeText({ action, before, after }: Change): string {
  const was = before as Record<string, unknown> | null, now = after as Record<string, unknown> | null, detail = action === 'UPDATE' ? `${was?.factory_serial || '–'} → ${now?.factory_serial || '–'}` : action === 'SHIP' && typeof now?.holder === 'string' ? `给 ${now.holder}` : ''
  return [ACTION_TEXT[action] ?? '改动', detail].filter(Boolean).join(' ')
}

export function DeviceDrawer({ code, onClose, onChanged, onSlip, onPrint }: { code: string; onClose: () => void; onChanged: () => void; onSlip: (purpose: Purpose, id: string) => void; onPrint: (items: LabelItem[]) => void }) {
  const [device, setDevice] = useState<DeviceDetail | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [serial, setSerial] = useState<string | null>(null), [acting, setActing] = useState(false)
  const load = useCallback(() => stockApi.device(code), [code])
  useEffect(() => {
    let live = true
    setError('')
    load().then(next => { if (live) setDevice(next) }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [load, attempt])
  const reread = async () => { setDevice(await load()); return undefined }, settled = (next: DeviceDetail) => { setDevice(next); setSerial(null); onChanged() }
  const save = useCommand<DeviceDetail>(key => stockApi.updateDevice(code, { factory_serial: serial?.trim() || null, expected_version: device!.version }, key), reread)
  const act = device && ACTIONS[device.state], locked = save.busy || save.uncertain
  return <Drawer open title={code} description={device?.model_name} onClose={onClose} closeDisabled={locked}
    footer={device && <>{act && <Button disabled={locked} onClick={() => setActing(true)}>{act.label}</Button>}{device.state !== 'VOID' && <Button disabled={locked} onClick={() => onPrint([{ code, model: device.model_name }])}>打印标签</Button>}</>}>
    {error ? <ErrorState compact message={error} onRetry={() => setAttempt(attempt + 1)} /> : !device ? <Loading compact /> : <>
      <div className="stock-facts">
        <Line name="状态"><Pill tone={stateTone(device.state)}>{STATES[device.state]}</Pill> {device.state_reason}</Line>
        <Line name="收货方">{device.holder?.name ?? '–'}</Line>
        <Line name="进货">{device.receipt ? <><button type="button" className="stock-link" onClick={() => onSlip('RECEIPT', device.receipt!.receipt_id)}>{device.receipt.receipt_no}</button> {device.receipt.supplier} {moneyText(device.receipt.unit_price)}</> : '–'}</Line>
        <Line name="出库">{device.shipment ? <><button type="button" className="stock-link" onClick={() => onSlip('SHIPMENT', device.shipment!.shipment_id)}>{device.shipment.shipment_no}</button> {METHODS[device.shipment.method]} {moneyText(device.shipment.unit_price)}</> : '–'}</Line>
      </div>
      <div className="stock-serial">
        <TextField label="厂家序列号" maxLength={LIMITS.serial} disabled={locked || device.state === 'VOID'} value={serial ?? device.factory_serial ?? ''} onChange={event => setSerial(event.target.value)} />
        {serial !== null && (serial.trim() || null) !== device.factory_serial && <Button variant="primary" loading={save.busy} onClick={() => { void save.run().then(next => { if (next) settled(next) }) }}>保存</Button>}
      </div>
      {save.error && <p role="alert" className="stock-error">{save.error}</p>}
      {device.history.length > 0 && <section aria-label="改动记录"><h3 className="stock-section">改动记录</h3>
        <ol className="stock-history">{device.history.map((item, index) => <li key={index}><span>{[changeText(item), item.reason].filter(Boolean).join('，')}</span><small>{when(item.at)} {item.actor_name}</small></li>)}</ol>
      </section>}
      {acting && act && <ReasonDialog<DeviceDetail> title={`${code} ${act.label}`} submitLabel={act.label} danger={act.action === 'SCRAP' || act.action === 'DAMAGE'} onClose={() => setActing(false)} onConflict={reread}
        send={(reason, key) => stockApi.deviceState(code, { action: act.action, reason, expected_version: device.version }, key)} onDone={next => { setActing(false); settled(next) }} />}
    </>}
  </Drawer>
}
