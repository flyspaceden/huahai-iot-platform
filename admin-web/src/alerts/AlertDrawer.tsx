// 预警详情抽屉：数值大字 + 近 2 小时曲线、谁收不到提醒、建议、“我来处理”与处理表单、备注、时间线（通知按波次合并）、通知结果。
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import FarmFiles, { type FarmUploadedFile } from '../FarmFiles'
import { Button, Checkbox, Drawer, ErrorState, Loading, Pill, Textarea, useToast } from '../design'
import { shortTime } from '../pondBoard/time'
import {
  alertError, alertHeading, alertsApi, channelLabels, durationText, errorCode, groupTimeline, measureLabel, measureOptionsFor, metricName, notifyAlertsChanged,
  purposeLabels, rowTone, severityLabel, stateText, valueText, waveSummary,
  type AlertDelivery, type AlertDetail, type AlertLog, type AlertRow, type NotifyWave,
} from './api'

// ---------------------------------------------------------------- 曲线

function Sparkline({ detail }: { detail: AlertDetail }) {
  const points = detail.series.map(p => ({ t: Date.parse(p.t), v: p.v == null ? NaN : Number(p.v) })).filter(p => Number.isFinite(p.t) && Number.isFinite(p.v))
  if (points.length < 2) return <p className="alert-muted">暂无近 2 小时曲线。</p>
  const width = 320, height = 72, pad = 4
  const t0 = points[0].t, t1 = points[points.length - 1].t
  const vs = points.map(p => p.v), min = Math.min(...vs), max = Math.max(...vs)
  const x = (t: number) => pad + ((t - t0) / Math.max(1, t1 - t0)) * (width - pad * 2)
  const y = (v: number) => height - pad - ((v - min) / Math.max(1e-9, max - min)) * (height - pad * 2)
  const line = points.map(p => `${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ')
  const last = points[points.length - 1]
  const unit = detail.unit ? ` ${detail.unit}` : ''
  return (
    <svg className="alert-spark" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img"
      aria-label={`近 2 小时${metricName(detail.metric_name)}从 ${valueText(String(points[0].v))}${unit} 变为 ${valueText(String(last.v))}${unit}`}>
      <polyline points={line} fill="none" vectorEffect="non-scaling-stroke" />
      <circle cx={x(last.t)} cy={y(last.v)} r="3" />
    </svg>
  )
}

// ---------------------------------------------------------------- 时间线

function logText(log: AlertLog): { title: string; detail?: string } {
  const who = log.actor_name || '系统'
  const threshold = typeof log.payload?.threshold_text === 'string' ? log.payload.threshold_text : undefined
  switch (log.kind) {
    case 'OPENED': return { title: log.payload?.severity === 'CRITICAL' ? '开始严重预警' : '开始预警', detail: threshold }
    case 'ESCALATED': return { title: '升级为严重', detail: threshold }
    case 'CLAIMED':
      if (log.payload?.takeover) return { title: log.note || `改由${who}处理` }
      if (log.payload?.auto) return { title: `${who}直接填写了处理结果` }
      return { title: `${who}：我来处理` }
    case 'HANDLED': {
      const parts = [log.measures.length ? log.measures.map(measureLabel).join('、') : '', log.note ?? ''].filter(Boolean)
      const extra = [log.photo_ids.length ? `${log.photo_ids.length} 张照片` : '', typeof log.payload?.work_order_id === 'string' ? (log.payload?.work_order_reused ? '沿用已有报修单' : '已生成报修单') : ''].filter(Boolean)
      return { title: `${who}已处理`, detail: [...parts, ...extra].join(' · ') || undefined }
    }
    case 'NOTE': return { title: log.actor_name ? `${who}备注` : '系统附注', detail: log.note ?? undefined }
    case 'RECOVERED': return { title: '数值恢复正常' }
    case 'CLOSED': return { title: '预警已关闭', detail: log.note ?? undefined }
    case 'RULE_CHANGED': return { title: log.note || '因修改提醒设置关闭' }
    default: return { title: log.note || String(log.kind) }
  }
}

function Wave({ wave }: { wave: NotifyWave }) {
  const [open, setOpen] = useState(false)
  const id = `alert-wave-${wave.key.replace(/[^A-Za-z0-9_-]/g, '-')}`
  const title = `${purposeLabels[wave.purpose] ?? '通知'}${wave.purpose === 'REMIND' && wave.seq ? `（第 ${wave.seq} 次）` : ''}`
  return (
    <li className="alert-timeline__item" data-kind="wave" data-tone={wave.failed.length ? 'warn' : undefined}>
      <span className="alert-timeline__time">{shortTime(wave.at)}</span>
      <div className="alert-timeline__body">
        <p className="alert-timeline__title">{title}：{waveSummary(wave)}</p>
        <Button variant="text" size="sm" aria-expanded={open} aria-controls={id} onClick={() => setOpen(v => !v)}>{open ? '收起明细' : '查看明细'}</Button>
        {open && (
          <ul className="alert-timeline__wave" id={id}>
            {[...wave.sent, ...wave.failed].map(log => (
              <li key={log.log_id} data-failed={log.kind === 'NOTIFY_FAILED' ? 'true' : undefined}>
                {log.kind === 'NOTIFY_FAILED' ? '未送达：' : '已送达：'}{log.note}
              </li>
            ))}
          </ul>
        )}
      </div>
    </li>
  )
}

function Timeline({ logs }: { logs: AlertLog[] }) {
  if (!logs.length) return <p className="alert-muted">还没有记录。</p>
  return (
    <ol className="alert-timeline" aria-label="处理记录">
      {groupTimeline(logs).map(entry => {
        if (entry.type === 'wave') return <Wave key={entry.key} wave={entry} />
        const { title, detail } = logText(entry.log)
        return (
          <li key={entry.log.log_id} className="alert-timeline__item" data-kind={entry.log.kind}>
            <span className="alert-timeline__time">{shortTime(entry.log.at)}</span>
            <div className="alert-timeline__body">
              <p className="alert-timeline__title">{title}</p>
              {detail && <p className="alert-timeline__detail">{detail}</p>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

// ---------------------------------------------------------------- 通知结果：每人每通道看最近一次

const deliveryTone: Record<string, 'ok' | 'crit' | 'warn' | 'neutral' | 'info'> = { SENT: 'ok', FAILED: 'crit', SKIPPED: 'warn', PENDING: 'info', SENDING: 'info' }
const deliveryText: Record<string, string> = { SENT: '已送达', FAILED: '失败', SKIPPED: '没有发出', PENDING: '等待发送', SENDING: '发送中' }

function Deliveries({ deliveries }: { deliveries: AlertDelivery[] }) {
  if (!deliveries.length) return <p className="alert-muted">还没有发出通知。</p>
  // 按人（user_id）分组：同名的两个人分开显示
  const people = new Map<string, { name: string; channels: Map<string, AlertDelivery> }>()
  for (const d of deliveries) {
    const key = d.user_id ?? `name:${d.user_name ?? ''}`
    const person = people.get(key) ?? { name: d.user_name || '未命名成员', channels: new Map<string, AlertDelivery>() }
    person.channels.set(d.channel, d) // 已按时间排序：后面的覆盖前面的
    people.set(key, person)
  }
  return (
    <ul className="alert-people" aria-label="通知结果">
      {[...people].map(([key, { name, channels }]) => (
        <li key={key} className="alert-person">
          <div className="alert-person__main"><span className="alert-person__name">{name}</span></div>
          <ul className="alert-delivery">
            {[...channels.values()].map(d => (
              <li key={d.channel}>
                <span className="alert-delivery__channel">{channelLabels[d.channel] ?? d.channel}</span>
                <Pill tone={deliveryTone[d.status] ?? 'neutral'}>{deliveryText[d.status] ?? d.status}</Pill>
                {d.reason && <span className="alert-delivery__reason">{d.reason}</span>}
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  )
}

// ---------------------------------------------------------------- 处理表单

interface Photo { photo_id: string; name: string }

/** 备注示例按预警种类给：塘口照旧，地块、天气、设备各给贴切的例子。 */
function notePlaceholder(detail: AlertDetail): string {
  if (detail.kind === 'WEATHER') return '例如：已清理排水沟，加固了大棚'
  if (detail.kind === 'DEVICE') return '例如：已更换电源，设备恢复上报'
  if (detail.unit_type === 'FIELD') return '例如：已灌溉 1 小时，明早复看土壤湿度'
  return '例如：开了 2 台增氧机，30 分钟后复看'
}

function HandleForm({ client, org, detail, canPhoto, onDone, onConflict }: {
  client: FarmClient; org: string; detail: AlertDetail; canPhoto: boolean
  onDone: (next: AlertDetail) => void; onConflict: (message: string) => void
}) {
  const toast = useToast()
  const device = detail.kind === 'DEVICE'
  // 天气预警不挂单元：处理照片必须属于基地里的某个单元，这里没法选，网页上不附照片（小程序可选单元附照片）
  const weather = detail.kind === 'WEATHER'
  const [measures, setMeasures] = useState<string[]>([])
  const [note, setNote] = useState('')
  const [photos, setPhotos] = useState<Photo[]>([])
  const photosRef = useRef<Photo[]>([])   // 多张照片同时登记时按最新列表判断是否满 6 张
  const [photoBusy, setPhotoBusy] = useState(false)
  const [registering, setRegistering] = useState(0)   // 上传完成、正在登记的照片数：登记完才能提交
  const [photoError, setPhotoError] = useState('')
  const [workOrder, setWorkOrder] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const repair = measures.includes('DEVICE_REPAIR')
  // 只有别人认领时才提示“提交后改由你处理”；自己认领的不提示（claimed_by_me 由后端按当前账号计算）
  const otherClaimant = detail.handling !== 'NONE' && !detail.claimed_by_me

  async function uploaded(file: FarmUploadedFile) {
    setPhotoError('')
    setRegistering(n => n + 1)
    try {
      const result = await alertsApi.registerPhoto(client, org, file.asset_id, detail.unit_id)
      if (photosRef.current.length >= 6) { setPhotoError(`最多附 6 张照片，“${file.name}”没有附上。`); return }
      photosRef.current = [...photosRef.current, { photo_id: result.photo_id, name: file.name }]
      setPhotos(photosRef.current)
    } catch (reason) {
      setPhotoError(alertError(reason, '照片没有登记成功，请重新上传。'))
    } finally { setRegistering(n => n - 1) }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setError('')
    if (!measures.length) { setError('请至少选一项处理措施。'); return }
    setBusy(true)
    try {
      const next = await alertsApi.handle(client, org, detail.alert_id, {
        revision: detail.revision, measures, note: note.trim() || null, photo_ids: photos.map(p => p.photo_id),
        create_work_order: device && repair && workOrder,
      })
      const order = next.work_order
      if (order && !order.created && order.reason) toast.show({ tone: 'warn', duration: 10000, message: `已处理。报修单没有生成：${order.reason}` })
      else if (order?.reused) toast.show({ tone: 'ok', message: '已处理，这台设备已有未完成的报修单，已沿用。' })
      else if (order?.created) toast.show({ tone: 'ok', message: '已处理，并已生成报修单。' })
      else toast.show({ tone: 'ok', message: '已处理，数值恢复前会继续观察。' })
      setMeasures([]); setNote(''); photosRef.current = []; setPhotos([])
      onDone(next)
    } catch (reason) {
      const message = alertError(reason, '处理结果没有保存成功，请稍后再试。')
      if (['ALREADY_CLAIMED', 'VERSION_CONFLICT', 'ALERT_ENDED'].includes(errorCode(reason))) onConflict(message)
      else setError(message)
    } finally { setBusy(false) }
  }

  const toggle = (code: string, checked: boolean) => { setError(''); setMeasures(list => (checked ? [...list, code] : list.filter(m => m !== code))) }
  return (
    <form className="alert-form" aria-label="填写处理结果" noValidate onSubmit={event => void submit(event)}>
      {otherClaimant && detail.display_state === 'CLAIMED' && (
        <p className="alert-muted">{detail.claimed_by_name || '其他人'}正在处理。你也可以直接填写处理结果，提交后改由你处理。</p>
      )}
      {detail.claimed_by_me && detail.display_state === 'CLAIMED' && (
        <p className="alert-muted">你已认领这条预警，处理完选上措施后点“已处理”。</p>
      )}
      <fieldset className="alert-measures">
        <legend>处理措施（可多选）</legend>
        <div className="alert-measures__grid">
          {measureOptionsFor(detail.kind, detail.unit_type).map(([code, label]) => (
            <Checkbox key={code} label={label} checked={measures.includes(code)} onChange={event => toggle(code, event.target.checked)} />
          ))}
        </div>
      </fieldset>
      {device && (
        <Checkbox label="同时生成报修工单" checked={repair && workOrder} disabled={!repair} onChange={event => setWorkOrder(event.target.checked)}
          hint={repair ? '会给这台设备开一张报修单；已有未完成的报修单时沿用，不重复开。' : '选了“设备检修”才会生成报修单。'} />
      )}
      <Textarea label="备注" value={note} maxLength={500} placeholder={notePlaceholder(detail)} onChange={event => setNote(event.target.value)} />
      {canPhoto && !weather && (
        <div className="alert-photos">
          <FarmFiles client={client} company={org} purpose="PHOTO" disabled={photos.length >= 6 || busy || registering > 0} onBusyChange={setPhotoBusy} onUploaded={file => void uploaded(file)} />
          {photos.length > 0 && (
            <ul className="alert-photos__list" aria-label="已上传照片">
              {photos.map(photo => (
                <li key={photo.photo_id}>
                  <span className="alert-photos__name">{photo.name}</span>
                  <Button size="sm" variant="text" onClick={() => { photosRef.current = photosRef.current.filter(p => p.photo_id !== photo.photo_id); setPhotos(photosRef.current) }}>不用这张</Button>
                </li>
              ))}
            </ul>
          )}
          {photoError && <p className="alert-error" role="alert">{photoError}</p>}
        </div>
      )}
      {error && <p className="alert-error" role="alert">{error}</p>}
      <div className="alert-form__actions">
        <Button type="submit" variant="primary" loading={busy} disabled={photoBusy || registering > 0}>已处理</Button>
      </div>
    </form>
  )
}

function NoteForm({ client, org, detail, onDone }: { client: FarmClient; org: string; detail: AlertDetail; onDone: (next: AlertDetail) => void }) {
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!note.trim()) { setError('请先写备注内容。'); return }
    setBusy(true); setError('')
    try { onDone(await alertsApi.note(client, org, detail.alert_id, note.trim())); setNote('') }
    catch (reason) { setError(alertError(reason, '备注没有保存成功，请稍后再试。')) }
    finally { setBusy(false) }
  }
  return (
    <form className="alert-form" aria-label="添加备注" noValidate onSubmit={event => void submit(event)}>
      <Textarea label="补充备注" rows={2} value={note} maxLength={500} onChange={event => { setNote(event.target.value); setError('') }} />
      {error && <p className="alert-error" role="alert">{error}</p>}
      <div className="alert-form__actions"><Button type="submit" loading={busy}>添加备注</Button></div>
    </form>
  )
}

// ---------------------------------------------------------------- 抽屉

interface Props {
  client: FarmClient
  org: string
  alert: AlertRow
  permissions: Set<string>
  onClose: () => void
  /** 详情有变化（认领/处理/备注）时通知列表刷新。 */
  onChanged: () => void
}

export default function AlertDrawer({ client, org, alert, permissions, onClose, onChanged }: Props) {
  const [detail, setDetail] = useState<AlertDetail | null>(null)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState('')
  const [claiming, setClaiming] = useState(false)
  const [attempt, setAttempt] = useState(0)

  const load = useCallback(() => setAttempt(n => n + 1), [])
  useEffect(() => {
    let alive = true
    setError('')
    alertsApi.detail(client, org, alert.alert_id)
      .then(value => { if (alive) setDetail(value) })
      .catch(reason => { if (alive) setError(alertError(reason, '预警详情没有读取成功。')) })
    return () => { alive = false }
  }, [client, org, alert.alert_id, attempt])

  const changed = (next: AlertDetail) => { setDetail(next); setConflict(''); onChanged(); notifyAlertsChanged() }
  // 别人抢先：提示是谁，并重新读取详情（详情里会显示当前处理人）
  const conflicted = (message: string) => { setConflict(message); load(); onChanged(); notifyAlertsChanged() }

  async function claim() {
    if (!detail) return
    setClaiming(true); setConflict('')
    try { changed(await alertsApi.claim(client, org, detail.alert_id, detail.revision)) }
    catch (reason) { conflicted(alertError(reason, '没有认领成功，请刷新后再看。')) }
    finally { setClaiming(false) }
  }

  const row = detail ?? alert
  // 后端可能给出空名字（成员没有昵称）：显示为“未命名成员”，并去重
  const noChannel = [...new Set((detail?.no_channel_users ?? []).map(name => name?.trim() || '未命名成员'))]
  const active = row.condition === 'ACTIVE'
  const unit = row.unit ? ` ${row.unit}` : ''
  return (
    <Drawer open onClose={onClose} size="lg" title={alertHeading(row)}
      description={`${row.station_name && row.kind !== 'WEATHER' ? `${row.station_name} · ` : ''}${shortTime(row.opened_at)} 开始`}>
      <div className="alert-drawer">
        <section className="alert-hero" data-tone={rowTone(row)} aria-label="当前数值">
          <Pill tone={rowTone(row)}>{`${severityLabel(row.severity)} · ${stateText(row)}`}</Pill>
          <p className="alert-hero__num">
            {row.kind === 'DEVICE' && row.last_value == null ? '离线' : valueText(row.last_value)}
            {row.unit && <small>{row.unit}</small>}
          </p>
          <p className="alert-hero__why">
            {[row.threshold_text, `${active ? '已持续' : '持续'} ${durationText(row.duration_minutes)}`,
              row.peak_value != null ? `最极端 ${valueText(row.peak_value)}${unit}` : '',
              row.recovered_at ? `${shortTime(row.recovered_at)} 恢复` : '',
              row.closed_reason_text ?? ''].filter(Boolean).join(' · ')}
          </p>
          {/* 天气预警按基地气象站判断，没有单元曲线 */}
          {detail && row.kind !== 'WEATHER' && <Sparkline detail={detail} />}
        </section>

        {error && <ErrorState title="没有读取成功" message={error} onRetry={load} compact />}
        {!detail && !error && <Loading label="正在读取预警详情…" compact />}

        {detail && (
          <>
            {noChannel.length > 0 && (
              <div className="alert-callout" data-tone="crit">
                <strong>以下人员收不到提醒：{noChannel.join('、')}</strong>
                <p>他们的小程序没有剩余提醒次数，也没有绑定服务号或验证手机号。请让他们在小程序里授权提醒，或补全联系方式。</p>
              </div>
            )}
            <section className="alert-section" aria-label="建议先做">
              <h3 className="alert-section__title">建议先做</h3>
              <p className="alert-section__text">{detail.suggestion}</p>
            </section>

            {conflict && <p className="alert-error" role="alert">{conflict}</p>}

            {active && (
              <section className="alert-section" aria-label="处理">
                <h3 className="alert-section__title">{detail.display_state === 'HANDLED' ? '补充处理' : '处理'}</h3>
                {detail.display_state === 'OPEN' && (
                  <div className="alert-claim">
                    <p className="alert-muted">还没有人处理。点“我来处理”后填写处理措施，其他人不会再收到重复提醒。</p>
                    <Button variant="primary" loading={claiming} onClick={() => void claim()}>我来处理</Button>
                  </div>
                )}
                {detail.display_state === 'HANDLED' && (
                  <p className="alert-muted">{detail.handled_by_name || '有人'}已处理（{detail.handled_at ? shortTime(detail.handled_at) : '—'}），数值恢复前继续观察。</p>
                )}
                {/* 未认领的预警先只看详情：认领后才出现措施表单 */}
                {detail.display_state !== 'OPEN' && (
                  <HandleForm client={client} org={org} detail={detail} canPhoto={permissions.has('photos.submit')} onDone={changed} onConflict={conflicted} />
                )}
              </section>
            )}

            <section className="alert-section">
              <NoteForm client={client} org={org} detail={detail} onDone={changed} />
            </section>

            <section className="alert-section" aria-label="时间线">
              <h3 className="alert-section__title">时间线</h3>
              <Timeline logs={detail.logs} />
            </section>

            <section className="alert-section" aria-label="通知情况">
              <h3 className="alert-section__title">通知情况</h3>
              <Deliveries deliveries={detail.deliveries} />
            </section>
          </>
        )}
      </div>
    </Drawer>
  )
}
