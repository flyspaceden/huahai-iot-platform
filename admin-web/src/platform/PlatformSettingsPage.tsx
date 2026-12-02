import { useEffect, useRef, useState } from 'react'
import { Button, Card, Dialog, ErrorState, Loading, PageHeader, Pill, Table, Textarea, type TableColumn } from '../design'
import { DRUG_DETAIL_KEY, REASON_MAX, newKey, platformSettingsApi, type PlatformSettingEvent, type PlatformSettings } from './platformSettings.api'

const DRUG_DETAIL_LABEL = '详细用药（用法用量、疗程、不能用于、注意事项）'
const ENABLE_NOTICE = '打开前请确认微信小程序服务类目已包含相关类目（兽药、农药用药内容）；所有用药内容仍为参考建议'
export const CONFLICT_MESSAGE = '设置已被别人改过，已刷新'

const stateText = (on: boolean) => (on ? '已打开' : '已关闭')
const timeText = (at: string | null | undefined) => at && Number.isFinite(Date.parse(at))
  ? new Date(at).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  : '时间未确认'

function failure(reason: unknown): { message: string; conflict: boolean; uncertain: boolean } {
  const value = reason as { reasonCode?: unknown; status?: unknown } | null
  const code = typeof value?.reasonCode === 'string' ? value.reasonCode : ''
  const status = typeof value?.status === 'number' ? value.status : 0
  if (code === 'VERSION_CONFLICT') return { message: CONFLICT_MESSAGE, conflict: true, uncertain: false }
  if (code === 'SETTING_UNCHANGED') return { message: '开关已经是这个状态，已刷新。', conflict: true, uncertain: false }
  if (code === 'VALIDATION_FAILED' || status === 422) return { message: `请填写修改原因（1–${REASON_MAX} 字）。`, conflict: false, uncertain: false }
  if (status === 403 || /FORBIDDEN/.test(code)) return { message: '只有平台超级管理员可以修改平台开关。', conflict: false, uncertain: false }
  if (status === 401) return { message: '登录已过期，请重新登录后再试。', conflict: false, uncertain: false }
  if (status === 409) return { message: CONFLICT_MESSAGE, conflict: true, uncertain: false }
  if (status >= 400 && status < 500) return { message: '这次修改没有成功，请核对后重试。', conflict: false, uncertain: false }
  return { message: '修改结果暂未确认，请再点一次“确认”核对，不会重复修改。', conflict: false, uncertain: true }
}

const columns: TableColumn<PlatformSettingEvent>[] = [
  { key: 'created_at', title: '时间', width: 160, render: row => timeText(row.created_at) },
  { key: 'actor_name', title: '操作人', minWidth: 120, truncate: true, render: row => row.actor_name ?? '未知' },
  { key: 'change', title: '改动', width: 140, render: row => `从${row.enabled_from ? '开' : '关'}到${row.enabled_to ? '开' : '关'}` },
  { key: 'reason', title: '原因', minWidth: 200, render: row => row.reason },
]

/** 平台“平台开关”：全平台“详细用药”开关（只平台超管）；切换必须填原因，立即对所有公司生效。 */
export default function PlatformSettingsPage() {
  const [data, setData] = useState<PlatformSettings | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const [reason, setReason] = useState('')
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [noticeTone, setNoticeTone] = useState<'ok' | 'warn'>('ok')
  const [error, setError] = useState('')
  const command = useRef<{ body: string; key: string } | null>(null)

  useEffect(() => {
    let alive = true
    setLoadError('')
    platformSettingsApi.get()
      .then(next => { if (alive) setData(next) })
      .catch(() => { if (alive) setLoadError('平台开关没有读取成功。') })
    return () => { alive = false }
  }, [attempt])

  const header = <PageHeader eyebrow="系统 · 平台" title="平台开关" description="这里的开关对全平台所有公司立即生效，不用重启服务。" />
  if (loadError) return <section className="page-section">{header}<ErrorState message={loadError} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" /></section>
  if (!data) return <section className="page-section">{header}<Loading label="正在读取平台开关…" /></section>

  const setting = data.items.find(item => item.key === DRUG_DETAIL_KEY)
  const target = !setting?.enabled
  const trimmed = reason.trim()
  const reasonError = !trimmed ? '请填写修改原因' : trimmed.length > REASON_MAX ? `原因最多 ${REASON_MAX} 字` : ''

  const open = () => { setReason(''); setTouched(false); setError(''); setNotice(''); command.current = null; setConfirming(true) }
  const close = () => { if (!busy) { setConfirming(false); setError('') } }

  async function submit() {
    setTouched(true)
    if (busy || !setting || reasonError) return
    setBusy(true); setError('')
    const body = JSON.stringify([target, setting.version, trimmed])
    const current = command.current?.body === body ? command.current : { body, key: newKey() }
    command.current = current
    try {
      const next = await platformSettingsApi.set(DRUG_DETAIL_KEY, target, setting.version, trimmed, current.key)
      command.current = null
      setData(next)
      setConfirming(false)
      setNoticeTone('ok')
      setNotice(`已${target ? '打开' : '关闭'}详细用药，立即对全平台生效。`)
    } catch (reason) {
      const result = failure(reason)
      if (!result.uncertain) command.current = null
      if (result.conflict) {
        setConfirming(false)
        setNoticeTone('warn')
        setNotice(result.message)
        try { setData(await platformSettingsApi.get()) } catch { setAttempt(value => value + 1) }
      } else setError(result.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="page-section platform-settings">
      {header}
      {notice && <p role="status" data-tone={noticeTone} style={{ margin: 'var(--sp-12) 0', padding: 'var(--sp-8) var(--sp-12)', borderRadius: 'var(--r-10)', background: noticeTone === 'warn' ? 'var(--warn-weak)' : 'var(--ok-weak)', color: noticeTone === 'warn' ? 'var(--warn-ink)' : 'var(--ok-ink)' }}>{notice}</p>}
      <Card title="用药内容" description="小程序和大屏的病原知识、锦鲤病害知识按这里的开关显示剂量类内容。">
        {!setting
          ? <p role="alert">没有读到“详细用药”开关，请稍后刷新再看。</p>
          : (
            <div className="platform-settings__row" role="group" aria-label={DRUG_DETAIL_LABEL} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--sp-16)' }}>
              <div style={{ minWidth: 0, flex: '1 1 280px' }}>
                <p style={{ margin: 0, fontWeight: 600 }}>{DRUG_DETAIL_LABEL}</p>
                <p style={{ margin: 'var(--sp-4) 0 0', color: 'var(--admin-muted)', fontSize: 13 }}>
                  {setting.updated_at ? `最近修改：${timeText(setting.updated_at)} · ${setting.updated_by_name ?? '未知'}` : '默认关闭，还没有修改过'}
                </p>
              </div>
              <Pill tone={setting.enabled ? 'ok' : 'neutral'}>当前：{stateText(setting.enabled)}</Pill>
              <Button variant={setting.enabled ? 'secondary' : 'primary'} onClick={open}>{setting.enabled ? '关闭详细用药' : '打开详细用药'}</Button>
            </div>
          )}
      </Card>
      <Card title="最近修改记录" description="最近 20 条，新的在前。" flush>
        <Table caption="平台开关修改记录" columns={columns} rows={data.events} rowKey={(row, index) => `${row.version}-${index}`} emptyText="还没有修改记录" />
      </Card>
      <Dialog open={confirming} onClose={close} role="alertdialog" closeDisabled={busy}
        title={target ? '打开详细用药' : '关闭详细用药'}
        description={`确认后立即对全平台生效：${target ? '小程序和大屏将显示' : '小程序和大屏将不再显示'}用法用量、疗程、不能用于、注意事项。`}
        footer={<>
          <Button onClick={close} disabled={busy}>取消</Button>
          <Button variant={target ? 'primary' : 'danger'} onClick={() => void submit()} loading={busy} disabled={Boolean(reasonError)}>确认{target ? '打开' : '关闭'}</Button>
        </>}>
        {target && <p role="note" style={{ margin: '0 0 var(--sp-12)', fontWeight: 600 }}>{ENABLE_NOTICE}</p>}
        <Textarea label="修改原因" required value={reason} maxLength={REASON_MAX} rows={3}
          hint={`必填，1–${REASON_MAX} 字（${trimmed.length}/${REASON_MAX}）`}
          error={touched ? reasonError : undefined}
          onChange={event => { setReason(event.target.value); setTouched(true) }} />
        {error && <p role="alert" style={{ margin: 'var(--sp-8) 0 0', color: 'var(--crit-ink)', fontSize: 'var(--fs-13)' }}>{error}</p>}
      </Dialog>
    </section>
  )
}
