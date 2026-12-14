// AI 识别发起面板：选品种（清单只有一项时不显示下拉，直接用那一项）、上传 1～3 张照片、可选关联塘或地块和备注，点「开始识别」。
// 同一内容重试沿用同一个 client_job_id（约定的幂等键），内容变了才换新号；ref 锁防双击。
import { useEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Select, Textarea } from '../design'
import FarmFiles from '../FarmFiles'
import { kbErrorMessage, reuseCommandId, type KbApi, type KbConfig, type KbCreateJobBody, type KbJob } from './kbRecognition.api'
import { refreshAiQuota } from '../aiMembership/aiQuota'

const NOTE_LIMIT = 200

export function KbStartPanel({ api, client, company, userId, config, units, onCreated, onPendingChange }: {
  api: KbApi
  client: FarmClient
  company: string
  userId: string
  config: KbConfig
  units: Array<{ unit_id: string; name: string }>
  onCreated: (job: KbJob) => void
  onPendingChange?: (pending: boolean) => void
}) {
  const [speciesKey, setSpeciesKey] = useState(config.species[0]?.key ?? '')
  const [assetIds, setAssetIds] = useState<string[]>([])
  // 递增后 FarmFiles 重新挂载，照片列表随之清空
  const [filesKey, setFilesKey] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [unitId, setUnitId] = useState('')
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const slot = useRef<{ key: string; id: string } | null>(null)
  const abort = useRef<AbortController | null>(null)

  // 上传中、提交中都算“有未完成的操作”
  const pending = uploading || submitting
  const onPendingRef = useRef(onPendingChange); onPendingRef.current = onPendingChange
  useEffect(() => { onPendingRef.current?.(pending) }, [pending])
  useEffect(() => () => { abort.current?.abort(); onPendingRef.current?.(false) }, [])

  const noteTooLong = Array.from(note).length > NOTE_LIMIT
  // 品种清单为空（如锦鲤资料暂时读不到）时禁止发起
  const reason = config.species.length === 0 ? '识别品种暂不可用，请稍后再试。'
    : assetIds.length < 1 || assetIds.length > config.max_images ? '请上传 1～3 张照片并完成校验。'
    : uploading ? '照片还在上传，请稍候。'
    : ''
  const blocked = Boolean(reason) || noteTooLong || !speciesKey

  function clearPhotos() {
    setAssetIds([]); setUploading(false); setFilesKey(key => key + 1)
  }

  async function submit() {
    if (lock.current || blocked) return
    lock.current = true; setSubmitting(true); setError('')
    const controller = new AbortController(); abort.current = controller
    const trimmed = note.trim()
    const content: Omit<KbCreateJobBody, 'client_job_id'> = {
      species_key: speciesKey,
      asset_ids: assetIds,
      ...(unitId ? { unit_id: unitId } : {}),
      ...(trimmed ? { note: trimmed } : {}),
    }
    try {
      const body: KbCreateJobBody = { client_job_id: reuseCommandId(slot, JSON.stringify(content)), ...content }
      const job = await api.createJob(body, controller.signal)
      if (controller.signal.aborted) return
      slot.current = null
      refreshAiQuota() // 顶栏 AI 额度细线重新取
      // 成功后清照片与备注，品种和塘保留
      clearPhotos(); setNote('')
      onCreated(job)
    } catch (failure) {
      if (controller.signal.aborted) return
      // 同一编号内容不一致：下次换新的幂等编号
      if ((failure as { reasonCode?: unknown } | null)?.reasonCode === 'COMMAND_PAYLOAD_CONFLICT') slot.current = null
      setError(kbErrorMessage(failure))
    } finally {
      if (abort.current === controller) { abort.current = null; lock.current = false; setSubmitting(false) }
    }
  }

  return <section className="kb-start" aria-label="发起识别">
    {config.species.length > 1 && <Select label="品种" value={speciesKey} disabled={submitting} options={config.species.map(s => ({ value: s.key, label: s.name }))} onChange={event => setSpeciesKey(event.target.value)} />}
    <FarmFiles key={filesKey} client={client} company={company} userId={userId} purpose="KB_RECOGNITION" maxFiles={config.max_images} disabled={submitting}
      onBusyChange={setUploading}
      onUploaded={file => setAssetIds(previous => previous.includes(file.asset_id) ? previous : [...previous, file.asset_id])} />
    <p className="kb-result-hint">1～3 张，JPEG/PNG，每张不超过 20MB；显微照片请尽量用原图</p>
    <div><Button size="sm" disabled={submitting} onClick={clearPhotos}>清空照片</Button></div>
    {units.length > 0 && <Select label="关联塘或地块（选填）" value={unitId} disabled={submitting}
      options={[{ value: '', label: '不关联' }, ...units.map(u => ({ value: u.unit_id, label: u.name }))]}
      onChange={event => setUnitId(event.target.value)} />}
    <Textarea label="备注（选填）" hint="不超过 200 字，不发给 AI" error={noteTooLong ? '备注最多 200 字。' : undefined} value={note} disabled={submitting} onChange={event => setNote(event.target.value)} />
    {reason && <p role="note" className="kb-result-hint">{reason}</p>}
    <div><Button variant="primary" disabled={blocked || submitting} onClick={() => { void submit() }}>{submitting ? '正在提交…' : '开始识别'}</Button></div>
    {error && <p role="alert" className="form-error">{error}</p>}
  </section>
}
