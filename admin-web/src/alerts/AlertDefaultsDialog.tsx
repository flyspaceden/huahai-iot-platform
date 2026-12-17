// 公司默认值：新塘开启提醒时按这里预填；改默认值不影响已经设置过的塘。
import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Dialog, ErrorState, Loading } from '../design'
import { useUnsavedGuard } from '../companySelection'
import LevelEditor, { rowsChanged, rowsFrom, validateRows, type LevelRow } from './LevelEditor'
import { alertError, alertsApi, errorCode, type AlertDefaults } from './api'

interface Props { client: FarmClient; org: string; onClose: () => void; onSaved?: () => void }

export default function AlertDefaultsDialog({ client, org, onClose, onSaved }: Props) {
  const [data, setData] = useState<AlertDefaults | null>(null)
  const [rows, setRows] = useState<LevelRow[]>([])
  const [loadError, setLoadError] = useState('')
  const [errors, setErrors] = useState<Record<number, string>>({})
  const [saveError, setSaveError] = useState('')
  const [saving, setSaving] = useState(false)
  const [attempt, setAttempt] = useState(0)
  // 版本冲突：保留草稿，记下最新默认值，由用户决定载入最新还是用自己的修改覆盖
  const [conflict, setConflict] = useState<{ message: string; latest: AlertDefaults } | null>(null)
  useUnsavedGuard(saving || Boolean(data && rowsChanged(rows, data.items)))

  useEffect(() => {
    let alive = true
    setLoadError('')
    alertsApi.defaults(client, org)
      .then(value => { if (alive) { setData(value); setRows(rowsFrom(value.items)); setErrors({}) } })
      .catch(reason => { if (alive) setLoadError(alertError(reason, '公司默认值没有读取成功。')) })
    return () => { alive = false }
  }, [client, org, attempt])

  async function save() {
    if (!data) return
    setSaveError('')
    if (!rows.length) { setSaveError('请至少保留一项默认值。'); return }
    const found = validateRows(rows)
    setErrors(found)
    if (Object.keys(found).length) { setSaveError('有提醒线没有填对，请按红字修改后再保存。'); return }
    setSaving(true)
    try {
      await alertsApi.saveDefaults(client, org, data.version, rows.map(row => row.draft))
      onSaved?.()
      onClose()
    } catch (reason) {
      const message = alertError(reason, '公司默认值没有保存成功，请稍后再试。')
      if (errorCode(reason) !== 'VERSION_CONFLICT') { setSaveError(message); return }
      try {
        const latest = await alertsApi.defaults(client, org)
        setData(latest)
        setConflict({ message, latest })
      } catch { setSaveError(`${message}。最新默认值没有读取成功，请稍后再试。`) }
    } finally { setSaving(false) }
  }

  return (
    <Dialog open onClose={onClose} size="md" title="公司默认值" closeDisabled={saving}
      description="新塘开启提醒时按这里预填；已经设置过的塘不受影响。"
      footer={<>
        <Button onClick={onClose} disabled={saving}>取消</Button>
        <Button variant="primary" loading={saving} disabled={!data} onClick={() => void save()}>保存默认值</Button>
      </>}>
      {loadError ? <ErrorState title="没有读取成功" message={loadError} onRetry={() => setAttempt(n => n + 1)} compact />
        : !data ? <Loading label="正在读取默认值…" compact />
          : (
            <>
              {conflict && (
                <div className="alert-callout" data-tone="warn" role="alert">
                  <strong>{conflict.message}</strong>
                  <p>你的修改还在，没有保存。</p>
                  <ul className="alert-callout__list">
                    <li>“载入最新”：换成别人刚保存的默认值，你的修改会丢掉。</li>
                    <li>“保留我的修改”：再点“保存默认值”时，会用你页面上的全部默认值<strong>整体覆盖</strong>别人刚保存的默认值。</li>
                  </ul>
                  <div className="alert-callout__actions">
                    <Button size="sm" variant="primary" onClick={() => { setRows(rowsFrom(conflict.latest.items)); setErrors({}); setConflict(null) }}>载入最新</Button>
                    <Button size="sm" onClick={() => setConflict(null)}>保留我的修改</Button>
                  </div>
                </div>
              )}
              <LevelEditor mode="defaults" rows={rows} errors={errors} metricOptions={data.metric_options} onChange={setRows} />
            </>
          )}
      {saveError && <p className="alert-error" role="alert">{saveError}</p>}
    </Dialog>
  )
}
