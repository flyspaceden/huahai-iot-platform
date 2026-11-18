import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { plainError } from '../pondBoard/api'
import '../pondBoard/pondBoard.css'
import { nowInputValue, shortTime, toInstant } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import { deviceApi, resolutionLabels, type DataStatus, type Device, type DeviceBoard, type Resolution, type WorkOrder } from './api'
import './deviceBoard.css'

const statusClass: Record<DataStatus, string> = { NORMAL: 'ok', DELAYED: 'warn', OFFLINE: 'bad', NO_DATA: 'bad', NOT_INSTALLED: 'idle' }
type Tab = 'devices' | 'orders'
type Action = { kind: 'report'; device: Device } | { kind: 'move'; device: Device } | { kind: 'complete'; order: WorkOrder } | null

export default function DeviceBoardWorkspace({ local = false }: { local?: boolean }) {
  const { client, companies, org, bootstrap, error, setError, choose, permissions } = useFarmCompany(local)
  const [board, setBoard] = useState<DeviceBoard | null>(null)
  const [orders, setOrders] = useState<WorkOrder[] | null>(null)
  const [tab, setTab] = useState<Tab>('devices')
  const [problemsOnly, setProblemsOnly] = useState(false)
  const [action, setAction] = useState<Action>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [form, setForm] = useState({ title: '', detail: '', unit: '', when: nowInputValue(), resolution: 'FIXED' as Resolution, note: '' })

  const load = useCallback(async () => {
    if (!org) return
    try {
      const [b, o] = await Promise.all([deviceApi.board(client, org), deviceApi.orders(client, org)])
      setBoard(b)
      setOrders(o.items)
    } catch (reason) {
      setError(plainError(reason, '设备情况没有读取成功。'))
    }
  }, [client, org, setError])
  useEffect(() => { void load() }, [load])

  const canHandle = permissions.has('collection.deploy')
  const units = (bootstrap?.units ?? []).filter(u => u.status !== 'INACTIVE')
  const devices = (board?.items ?? []).filter(d => !problemsOnly || (d.installed && d.data_status !== 'NORMAL') || d.open_orders > 0)
  const names = new Map((board?.items ?? []).map(d => [d.device_id, `${d.kind_label} ${d.name}`]))

  function open(next: Action) {
    setFormError('')
    setForm({ title: '', detail: '', unit: '', when: nowInputValue(), resolution: 'FIXED', note: '' })
    setAction(next)
  }

  async function run(work: () => Promise<unknown>, message: string) {
    setBusy(true)
    setFormError('')
    try {
      await work()
      setAction(null)
      setNotice(message)
      await load()
    } catch (reason) {
      setFormError(plainError(reason))
    } finally {
      setBusy(false)
    }
  }

  function submitAction(event: FormEvent) {
    event.preventDefault()
    if (!action || busy) return
    if (action.kind === 'report') {
      if (!form.title.trim()) { setFormError('请写一句哪里不对，例如“盒子不亮灯”'); return }
      void run(() => deviceApi.report(client, org, action.device, form.title.trim(), form.detail.trim()), `已报修：${action.device.name}`)
    } else if (action.kind === 'move') {
      if (!form.unit) { setFormError('请选择搬到哪口塘'); return }
      void run(() => deviceApi.move(client, org, action.device, form.unit, toInstant(form.when)), `已登记换塘：${action.device.name}`)
    } else {
      void run(() => deviceApi.complete(client, org, action.order, form.resolution, form.note.trim()), '维修已完成')
    }
  }

  return (
    <section className="farm-workspace pond-board device-board">
      <header className="pond-head">
        <h1>设备中心</h1>
        <div className="pond-filters">
          {companies && companies.length > 1 && (
            <label>公司
              <select value={org} onChange={e => void choose(e.target.value)}>
                <option value="">请选择公司</option>
                {companies.map(c => <option key={c.organization_id} value={c.organization_id}>{c.name}</option>)}
              </select>
            </label>
          )}
        </div>
      </header>
      {error && <p className="form-error" role="alert">{error}</p>}
      {companies && companies.length > 1 && !org && !error && <p className="pond-empty">请先在右上角选择公司。</p>}
      {org && board && (
        <>
          <div className="device-summary" aria-label="设备概况">
            <span className="device-pill bad">离线 {board.summary.OFFLINE}</span>
            <span className="device-pill bad">从未收到数据 {board.summary.NO_DATA}</span>
            <span className="device-pill warn">数据延迟 {board.summary.DELAYED}</span>
            <span className="device-pill ok">正常 {board.summary.NORMAL}</span>
            <span className="device-pill idle">未安装 {board.summary.NOT_INSTALLED}</span>
            <span className="device-pill info">待修 {board.summary.open_orders}</span>
          </div>
          <nav className="pond-tabs" aria-label="设备中心功能">
            <button type="button" aria-pressed={tab === 'devices'} onClick={() => { setTab('devices'); setNotice('') }}>设备</button>
            <button type="button" aria-pressed={tab === 'orders'} onClick={() => { setTab('orders'); setNotice('') }}>维修单{orders?.length ? `（${orders.length}）` : ''}</button>
          </nav>
          {notice && <p className="pond-notice" role="status">{notice}</p>}
          {tab === 'devices' && (
            <>
              <label className="pond-check"><input type="checkbox" checked={problemsOnly} onChange={e => setProblemsOnly(e.target.checked)} />只看有问题的设备</label>
              {!devices.length && <p className="pond-empty">{problemsOnly ? '没有异常设备。' : '还没有设备。新盒子请先在“新增网关接入”完成接入。'}</p>}
              <ul className="device-list">
                {devices.map(d => (
                  <li key={d.kind + d.device_id} className={'device-row ' + statusClass[d.data_status]}>
                    <div className="device-main">
                      <strong>{d.kind_label} · {d.name}</strong>
                      <span className="pond-muted">{d.installed ? `在 ${d.unit_name ?? '未知塘'}` : '未安装'}{d.last_data_at ? ` · 最后数据 ${shortTime(d.last_data_at)}` : ''}</span>
                    </div>
                    <span className={'device-pill ' + statusClass[d.data_status]}>{d.data_status_label}</span>
                    {d.open_orders > 0 && <span className="device-pill info">{d.open_orders} 张维修单</span>}
                    {d.needs_review && <span className="device-pill warn">安装记录待核对</span>}
                    <div className="pond-actions">
                      <button type="button" className="secondary" onClick={() => open({ kind: 'report', device: d })}>报修</button>
                      {d.can_move && <button type="button" className="secondary" onClick={() => open({ kind: 'move', device: d })}>换塘</button>}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
          {tab === 'orders' && (
            <ul className="device-list">
              {!orders?.length && <p className="pond-empty">没有待处理的维修单。</p>}
              {orders?.map(o => (
                <li key={o.order_id} className="device-row">
                  <div className="device-main">
                    <strong>{o.title}</strong>
                    <span className="pond-muted">{names.get(o.device_id) ?? '设备'} · {shortTime(o.created_at)} 报修{o.detail ? ` · ${o.detail}` : ''}</span>
                  </div>
                  <span className={'device-pill ' + (o.status === 'OPEN' ? 'bad' : 'warn')}>{o.status_label}</span>
                  {canHandle && (
                    <div className="pond-actions">
                      {o.status === 'OPEN' && <button type="button" className="secondary" disabled={busy}
                        onClick={() => void run(() => deviceApi.start(client, org, o), `已开始维修：${o.title}`)}>开始维修</button>}
                      <button type="button" className="primary" disabled={busy} onClick={() => open({ kind: 'complete', order: o })}>完成维修</button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {org && !board && !error && <p className="pond-muted">读取中…</p>}

      {action && (
        <div className="pond-modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget && !busy) setAction(null) }}>
          <section className="pond-modal" role="dialog" aria-modal="true" aria-labelledby="device-action-title">
            <header className="pond-modal-head">
              <h2 id="device-action-title">
                {action.kind === 'report' ? `报修 · ${action.device.name}` : action.kind === 'move' ? `换塘 · ${action.device.name}` : `完成维修 · ${action.order.title}`}
              </h2>
              <button type="button" className="text-button" onClick={() => setAction(null)} disabled={busy}>关闭</button>
            </header>
            <form onSubmit={submitAction} noValidate>
              {action.kind === 'report' && (
                <>
                  <label>哪里不对<input value={form.title} maxLength={100} onChange={e => setForm({ ...form, title: e.target.value })} placeholder="例如：盒子不亮灯、溶氧一直是 0" /></label>
                  <label>补充说明（可不填）<textarea value={form.detail} maxLength={2000} onChange={e => setForm({ ...form, detail: e.target.value })} /></label>
                </>
              )}
              {action.kind === 'move' && (
                <>
                  <label>搬到哪口塘
                    <select value={form.unit} onChange={e => setForm({ ...form, unit: e.target.value })}>
                      <option value="">请选择</option>
                      {units.filter(u => String(u.unit_id) !== action.device.unit_id).map(u => <option key={String(u.unit_id)} value={String(u.unit_id)}>{String(u.name)}</option>)}
                    </select>
                  </label>
                  <label>搬过去的时间<input type="datetime-local" value={form.when} onChange={e => setForm({ ...form, when: e.target.value })} /></label>
                  <p className="pond-muted">这里只登记盒子已经搬到新塘，不会远程改设备配置。</p>
                </>
              )}
              {action.kind === 'complete' && (
                <>
                  <fieldset className="device-choices">
                    <legend>处理结果</legend>
                    {(Object.keys(resolutionLabels) as Resolution[]).map(r => (
                      <label key={r} className="pond-check"><input type="radio" name="resolution" checked={form.resolution === r} onChange={() => setForm({ ...form, resolution: r })} />{resolutionLabels[r]}</label>
                    ))}
                  </fieldset>
                  <label>备注（可不填）<input value={form.note} maxLength={2000} onChange={e => setForm({ ...form, note: e.target.value })} /></label>
                </>
              )}
              {formError && <p className="form-error" role="alert">{formError}</p>}
              <div className="pond-actions">
                <button type="submit" className="primary" disabled={busy}>{busy ? '保存中…' : '保存'}</button>
                <button type="button" className="secondary" onClick={() => setAction(null)} disabled={busy}>取消</button>
              </div>
            </form>
          </section>
        </div>
      )}
    </section>
  )
}
