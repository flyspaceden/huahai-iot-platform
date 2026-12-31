// 盒子页弹窗共用的小件：外框、单选卡片、读资料、冲突时重读、把原因码换成现场看得懂的话。
import { useCallback, useEffect, useId, useState, type FormEvent, type ReactNode } from 'react'
import { useAdminPond } from '../../AdminPondContext'
import { Button, Drawer } from '../../design'
import { transferErrors } from '../../deviceBoard/api'
import type { FarmClient } from '../../api/farm'
import { reasonOf } from '../../useCommand'
import BoxPondProvider from '../BoxPondProvider'
import { devicesApi, type BoxChange, type BoxDetail, type Expected } from '../devices.api'
import '../devices.css'

/** 结果不明时（uncertain）内容锁住、不能关，只能原样再点一次。 */
export function DialogForm({ title, description, submitLabel, closeLabel = submitLabel ? '取消' : '关闭', danger, disabled, busy = false, uncertain = false, closable = !uncertain, error, actions, onSubmit, onClose, children }: {
  title: string; description?: ReactNode
  /** 不给就没有提交按钮。 */
  submitLabel?: string; closeLabel?: string; danger?: boolean; disabled?: boolean; busy?: boolean; uncertain?: boolean; error?: string
  /** 结果不明时也让关。 */
  closable?: boolean
  /** 提交按钮左边的别的按钮。 */
  actions?: ReactNode
  onSubmit?: () => void; onClose: () => void; children?: ReactNode
}) {
  const formId = useId()
  const submit = (event: FormEvent) => { event.preventDefault(); if (!busy && !disabled) onSubmit?.() }
  return <Drawer open size="sm" title={title} description={description} onClose={onClose} closeOnScrim={false} closeDisabled={busy || !closable}
    footer={<>{actions}<Button disabled={busy || !closable} onClick={onClose}>{closeLabel}</Button>
      {submitLabel && <Button variant={danger ? 'danger' : 'primary'} type="submit" form={formId} loading={busy} disabled={disabled}>{submitLabel}</Button>}</>}>
    <form id={formId} className="device-dialog-form" noValidate onSubmit={submit}>
      <fieldset className="device-dialog-fields" disabled={busy || uncertain}>{children}</fieldset>
      {error && <p role="alert" className="device-dialog-error">{error}</p>}
    </form>
  </Drawer>
}

export function Option({ name, value, checked, onSelect, title, note, side }: { name: string; value: string; checked: boolean; onSelect: (value: string) => void; title: string; note?: ReactNode; side?: ReactNode }) {
  return <label className="devices-option"><input type="radio" name={name} value={value} checked={checked} onChange={() => onSelect(value)} />
    <span><strong>{title}</strong>{note && <><br /><span className="devices-muted">{note}</span></>}</span>{side && <span className="device-dialog-side devices-muted">{side}</span>}</label>
}

/** 读一份资料；没读到时 failed 为 true，retry 再读。读的过程中换了条件，旧回应丢掉。 */
export function useLoaded<T>(load: () => Promise<T>, deps: unknown[]) {
  const [state, setState] = useState<{ data?: T; failed: boolean }>({ failed: false }), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setState({ failed: false })
    load().then(data => { if (live) setState({ data, failed: false }) }, () => { if (live) setState({ failed: true }) })
    return () => { live = false }
  }, [...deps, attempt])
  return { ...state, retry: useCallback(() => setAttempt(value => value + 1), []) }
}
export const Reading = ({ failed, retry }: { failed: boolean; retry: () => void }) => failed
  ? <p role="alert" className="device-dialog-error">没有读取成功。<Button size="sm" variant="text" onClick={retry}>重新读取</Button></p>
  : <p role="status" className="devices-muted">正在读取…</p>

/** 别人改过时重读这台盒子，用新的版本号再交；盒子页自己重读过就用盒子页的。 */
export function useFreshDetail(client: FarmClient, org: string, detail: BoxDetail) {
  const [newer, setNewer] = useState<{ from: BoxDetail; detail: BoxDetail } | null>(null)
  const reread = async () => {
    const next = await devicesApi.box(client, org, detail.box.gateway_id)
    setNewer({ from: detail, detail: next })
    return next
  }
  return { fresh: newer?.from === detail ? newer.detail : detail, reread }
}

/** 校准、升级、改地址这些走后台接口的要知道在哪口塘；盒子页已经包好时用盒子页的。 */
export function InBoxPond({ detail, children }: { detail: BoxDetail; children: ReactNode }) {
  return useAdminPond() ? children : <BoxPondProvider detail={detail}>{children}</BoxPondProvider>
}

const TEXT: Record<string, string> = {
  ...transferErrors,
  COLLECTION_OTHER_BASE: '只能在同一个基地里换。',
  // 时间不再让人填，碰到这两个都是电脑的时间不对
  COLLECTION_FUTURE_TIME: '这台电脑的时间不准，请先校准再试。',
  COLLECTION_RETIRE_TOO_EARLY: '这台电脑的时间不准，请先校准再试。',
  COLLECTION_TARGET_UNIT_INACTIVE: '这个地方已经停用，请换一个。',
  COLLECTION_TARGET_OFFLINE: '这台盒子离线，恢复以后再换。',
  COLLECTION_BUS_SETTINGS_DIFFER: '这台盒子的通信参数和这只探头不一样，不能换过去。',
  COLLECTION_ADDRESS_CONFLICT: '那台盒子上已经有这个地址的探头，请先改探头地址。',
  COLLECTION_PROBE_REMOVED: '这只探头已经取下。',
  COLLECTION_GATEWAY_RETIRED: '这台盒子已经拆回或报废。',
  COLLECTION_GATEWAY_SCRAPPED: '这台盒子已经报废。',
  COLLECTION_GATEWAY_NOT_INSTALLED: '这台盒子已经不在塘或地块里。',
  COLLECTION_DEPLOYMENT_UNPROVEN: '这台盒子装在哪还没有明确记录，请先核对安装记录。',
  COLLECTION_INSTALLATION_UNPROVEN: '这只探头接在哪还没有明确记录，请先核对安装记录。',
  COLLECTION_BUS_UNPROVEN: '那台盒子还没有收到过设置，请稍后再试。',
  GATEWAY_ACTIVE_SENSORS_PRESENT: '这台盒子还有旧版探头登记，请联系平台处理。',
}
/** useCommand 直接显示错误里的中文；没有现场说法的原因码保留服务端的原话。 */
export const explained = <T,>(request: Promise<T>, texts: Record<string, string> = TEXT): Promise<T> => request.catch((error: unknown) => {
  const code = reasonOf(error)
  // 版本冲突由 useCommand 重读
  if (code === 'VERSION_CONFLICT' || !texts[code]) throw error
  // 为什么没收到过设置，服务端说得更准
  if (code === 'COLLECTION_BUS_UNPROVEN' && error instanceof Error && error.message) throw error
  throw Object.assign(new Error(texts[code]), { reasonCode: code, status: error && typeof error === 'object' && 'status' in error ? error.status : 0 })
})

/** 设置没能马上存到盒子时的说法：登记已经好了，不用重做。 */
export function changeDone(change: BoxChange | true, done: string): [string, { pending: boolean }] {
  const pending = change !== true && change.boxes.some(box => box.pending_reason)
  return [pending ? done + '，盒子上线后会收到新设置' : done, { pending }]
}

/** 几份版本合在一起，同一台设备只带一次。 */
export const mergeExpected = (...parts: Array<Expected[] | null | undefined>): Expected[] =>
  [...new Map(parts.flatMap(part => part ?? []).map(item => [item.kind + item.id, item])).values()]

export const validAddress = (value: string) => /^\d{1,3}$/.test(value.trim()) && Number(value) >= 1 && Number(value) <= 247
/** 从 1 开始第一个没人用的地址；全占了返回 undefined。 */
export const freeAddress = (used: number[]) => Array.from({ length: 247 }, (_, index) => index + 1).find(address => !used.includes(address))
/** “第 1 路”；只有一路时不说。 */
export const portName = (busId: string, buses: Array<{ bus_id: string }>) => buses.length > 1 ? `第 ${buses.findIndex(bus => bus.bus_id === busId) + 1} 路` : ''
