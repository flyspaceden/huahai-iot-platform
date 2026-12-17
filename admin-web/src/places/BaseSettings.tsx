// 更多菜单里改基地的两件事：卫星监测范围、停用基地。后端按版本号把关，版本冲突时先重读再决定。
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { Button, Dialog, Drawer } from '../design'
import { monitoringRequest, validMonitoring, type RemoteMonitoring } from '../remoteMonitoring'
import { regionReady } from '../stationLocation'
import StationLocationPicker from '../StationLocationPicker'
import { placesApi, sameMonitoring, TRY_AGAIN, useCommand, type BaseDetail } from './places.api'

type Props = { base: BaseDetail; reread: () => Promise<BaseDetail>; onSaved: () => void; onClose: () => void }

export function RangeDrawer({ base: opened, canConfirm, reread, onSaved, onClose }: Props & { canConfirm: boolean }) {
  const [base, setBase] = useState(opened)
  const [range, setRange] = useState<RemoteMonitoring | undefined>(opened.remote_monitoring ?? undefined)
  const [edited, setEdited] = useState(false), [invalid, setInvalid] = useState('')
  const { run, busy, uncertain, error } = useCommand<object>(
    key => placesApi.patchBase(base.station_code, base.version, { remote_monitoring: monitoringRequest(range!) }, key),
    async () => {
      const fresh = await reread()
      if (sameMonitoring(fresh.remote_monitoring, range)) return fresh
      // 范围或位置被别人改过：换成新的，归属要对着新范围重新确认
      if (!sameMonitoring(fresh.remote_monitoring, base.remote_monitoring) || fresh.latitude !== base.latitude || fresh.longitude !== base.longitude) { setRange(fresh.remote_monitoring ?? undefined); setEdited(false) }
      setBase(fresh)
      return undefined
    })
  const locked = busy || uncertain
  useUnsavedGuard(edited || locked)
  const close = () => { if (!locked && (!edited || window.confirm('还有没保存的内容，确定关闭吗？'))) onClose() }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!uncertain) {
      if (!range) return setInvalid('请先设置监测范围。')
      if (sameMonitoring(range, base.remote_monitoring)) return onClose()
      if (!validMonitoring(range, base.longitude!, base.latitude!)) return setInvalid('监测范围要包含基地位置，东西和南北都在 0.2 到 20 公里之间。')
    }
    if (await run()) onSaved()
  }
  const address = { province: base.province ?? '', city: base.city ?? '', district: base.district ?? '' }
  const ready = regionReady(address)
  return <Drawer open title="卫星监测范围" description={base.name} onClose={close} closeDisabled={locked} closeOnScrim={false} panelClassName="places-drawer"
    footer={<><Button disabled={locked} onClick={close}>取消</Button><Button variant="primary" type="submit" form="places-range" loading={busy} disabled={!ready}>保存</Button></>}>
    <form id="places-range" className="places-form" noValidate onSubmit={event => { void submit(event) }}>
      {ready ? <StationLocationPicker autoCenter disabled={locked} value={{ ...address, latitude: String(base.latitude), longitude: String(base.longitude) }} onChange={() => {}}
        monitoring={range} onMonitoringChange={next => { setInvalid(''); setEdited(true); setRange(next) }} canConfirm={canConfirm} /> : <p className="places-error">请先在“名称和位置”里选好地区。</p>}
      {(invalid || error) && <p role="alert" className="places-error">{invalid || error}</p>}
    </form>
  </Drawer>
}

const HAS_BOXES = '这个基地名下还有盒子，暂时不能停用。', UNREAD = '最新情况没有读出来，请再点一次。'
/** 已停用的塘和地块里的盒子也算；看不到设备（null）时由服务端决定。 */
const hasBoxes = (base: BaseDetail) => base.units.some(unit => unit.boxes?.length) || !!base.station_boxes?.length

export function StopBaseDialog({ base, reread, onSaved, onClose }: Props) {
  const [opening, setOpening] = useState(true), [checking, setChecking] = useState(false), [problem, setProblem] = useState('')
  const { run, busy, uncertain, error } = useCommand<object>(undefined, undefined, TRY_AGAIN)
  // 打开时先重读：盒子可能刚被别人拆走或装上。重读的结果由页面从 base 传回来
  useEffect(() => {
    let live = true
    void reread().catch(() => { if (live) setProblem(UNREAD) }).finally(() => { if (live) setOpening(false) })
    return () => { live = false }
  }, [reread])
  const locked = checking || busy || uncertain
  const stop = async () => {
    if (opening || checking || busy) return
    let current = base
    if (!uncertain) {
      // 服务端不拦只登记、还没上线的盒子，所以先看最新的基地详情
      setChecking(true); setProblem('')
      try { current = await reread() } catch { setProblem(UNREAD); return } finally { setChecking(false) }
      if (hasBoxes(current)) return
      if (current.status === 'INACTIVE') return onSaved()
    }
    const result = await run<object>(key => placesApi.setBaseStatus(current.station_code, current.version, 'INACTIVE', key), async () => {
      const fresh = await reread()
      return fresh.status === 'INACTIVE' ? fresh : undefined
    })
    if (result) onSaved()
  }
  // 结果不明时要能重发，不能因为重读到盒子就收起按钮
  const blocked = !opening && !problem && hasBoxes(base) && !checking && !busy && !uncertain
  // 原来有焦点的按钮被换掉时，焦点留在框里
  const understood = useRef<HTMLButtonElement>(null)
  useEffect(() => { if (blocked && !document.activeElement?.closest('[role="alertdialog"]')) understood.current?.focus() }, [blocked])
  return <Dialog open role="alertdialog" title="停用基地" description={base.name} onClose={onClose} closeDisabled={locked}
    footer={blocked ? <Button ref={understood} onClick={onClose}>知道了</Button> : <><Button disabled={locked} onClick={onClose}>取消</Button><Button variant="danger" loading={opening || checking || busy} onClick={() => { void stop() }}>停用</Button></>}>
    <p>{blocked ? HAS_BOXES : '以前的数据都保留，随时可以恢复。'}</p>
    {!blocked && (problem || error) && <p role="alert" className="places-error">{problem || error}</p>}
  </Dialog>
}
