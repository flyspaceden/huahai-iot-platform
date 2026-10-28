import { useEffect, useRef, useState, type FormEvent } from 'react'
import FarmFiles, { type FarmUploadedFile } from './FarmFiles'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'
import { collectionInstant } from './FarmCollectionEquipment'
import type { FarmBootstrap } from './farmTypes'

type Props = { client: FarmClient; company: string; userId: string; allowed: boolean; onSaved?: (result: Record<string, unknown>) => void; onPendingChange?: (pending: boolean) => void }
type Draft = FarmUploadedFile & { category: string; captureAt: string; note: string }
const categories = [['NORMAL', '日常'], ['ABNORMAL', '异常'], ['FEED', '饲料／投喂'], ['MORTALITY', '死亡'], ['OTHER', '其他']]

export default function FarmPhotoRegistration(props: Props) {
  return <PhotoRegistration key={props.company + ':' + props.userId} {...props} />
}

function PhotoRegistration({ client, company, userId, allowed, onSaved, onPendingChange }: Props) {
  const [drafts, setDrafts] = useState<Draft[]>([]), [selected, setSelected] = useState(''), [uploadBusy, setUploadBusy] = useState(false)
  const [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [access, setAccess] = useState(allowed), [checking, setChecking] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const alive = useRef(true), lock = useRef(false), received = useRef(new Set<string>()), pending = useRef<Record<string, unknown> | null>(null), callback = useRef(onPendingChange)
  const authority = useRef(0), lastAllowed = useRef(allowed)
  if (lastAllowed.current !== allowed) { lastAllowed.current = allowed; authority.current++ }
  callback.current = onPendingChange
  useEffect(() => { alive.current = true; return () => { alive.current = false; callback.current?.(false) } }, [])
  useEffect(() => { setAccess(allowed) }, [allowed])
  useEffect(() => { callback.current?.(drafts.length > 0 || uploadBusy || busy || uncertain) }, [drafts.length, uploadBusy, busy, uncertain])
  const draft = drafts.find(item => item.asset_id === selected), blocked = !access || busy || uncertain || uploadBusy || checking
  function uploaded(file: FarmUploadedFile) {
    if (!alive.current || received.current.has(file.asset_id)) return
    received.current.add(file.asset_id)
    setDrafts(previous => [...previous, { ...file, category: '', captureAt: '', note: '' }]); setSelected(previous => previous || file.asset_id)
  }
  function change(patch: Partial<Pick<Draft, 'category' | 'captureAt' | 'note'>>) {
    if (blocked) return
    pending.current = null; setError(''); setNotice('')
    setDrafts(previous => previous.map(item => item.asset_id === selected ? { ...item, ...patch } : item))
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!access || lock.current || uploadBusy || checking || !draft) return
    if (!pending.current && !categories.some(([code]) => code === draft.category)) { setError('请选择照片类别。'); return }
    let body = pending.current
    if (!body) {
      let captureAt: string | undefined
      try { if (draft.captureAt) captureAt = collectionInstant(draft.captureAt, Intl.DateTimeFormat().resolvedOptions().timeZone, '') } catch { setError('拍摄时间不存在或出现两次，请核对该时刻，或在小程序填写含时区的拍摄时间。'); return }
      body = { client_command_id: crypto.randomUUID(), asset_id: draft.asset_id, capture_kind: 'ALBUM', time_source: captureAt ? 'USER_REPORTED' : 'UNKNOWN', ...(captureAt ? { capture_at: captureAt } : {}), category_code: draft.category, note: draft.note }
    }
    const permission = authority.current
    pending.current = body; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const result = await client.request<Record<string, unknown>>(client.organizationPath(company, '/photos'), 'POST', body)
      if (!alive.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，登记结果待核对；内容和原操作已保留。'); return }
      if (!result || typeof result.photo_id !== 'string' || !result.photo_id || !Number.isSafeInteger(result.revision) || Number(result.revision) < 1) throw new FarmRequestError('RESPONSE_INVALID', '照片登记结果尚未确认，请用原操作重试。')
      pending.current = null; setUncertain(false)
      setDrafts(previous => previous.filter(item => item.asset_id !== body.asset_id)); setSelected(drafts.find(item => item.asset_id !== body.asset_id)?.asset_id ?? '')
      setNotice('照片已登记。'); onSaved?.(result)
    } catch (failure) {
      if (!alive.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，登记结果待核对；内容和原操作已保留。'); return }
      const code = failure && typeof failure === 'object' && 'reasonCode' in failure ? String(failure.reasonCode) : ''
      const status = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      const denied = [401, 403].includes(status) || /FORBIDDEN|^AUTH_|HTTP_(?:401|403)/.test(code)
      const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code)
      setError(farmError(failure)); setUncertain(unknown)
      if (denied) { authority.current++; setAccess(false) }
      if (!unknown && !denied) pending.current = null
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  async function refreshAccess() {
    if (busy || uploadBusy || checking) return
    const permission = authority.current; setChecking(true); setError('')
    try {
      const bootstrap = await client.request<FarmBootstrap>(client.organizationPath(company, '/bootstrap'))
      if (!alive.current || permission !== authority.current) return
      if (bootstrap.organization?.organization_id !== company || bootstrap.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次照片登记。')
      if (bootstrap.organization?.organization_id !== company || !Array.isArray(bootstrap.member?.permissions)) throw new Error('照片权限尚未完整读取，请重试。')
      const granted = bootstrap.member.permissions.includes('photos.submit'); authority.current++; setAccess(granted)
      if (!granted) setError('当前账号没有照片登记权限，待登记内容已保留。')
    } catch (failure) { if (alive.current && permission === authority.current) setError(farmError(failure)) }
    finally { if (alive.current) setChecking(false) }
  }
  function removeDraft() {
    if (!draft || busy || uncertain || uploadBusy || checking) return
    setDrafts(previous => previous.filter(item => item.asset_id !== draft.asset_id)); setSelected(drafts.find(item => item.asset_id !== draft.asset_id)?.asset_id ?? ''); pending.current = null; setError(''); setNotice('已移出本次登记，上传原件仍保留。')
  }
  if (!access && !drafts.length && !pending.current) return null
  return <section className="farm-section" aria-label="上传并登记照片">
    {!access && <div className="farm-actions"><p role="status">当前没有照片登记权限，待登记内容已保留。</p><button className="secondary" type="button" disabled={busy || checking || uploadBusy} onClick={() => { void refreshAccess() }}>{checking ? '正在读取权限…' : '重新读取照片权限'}</button></div>}
    <FarmFiles client={client} company={company} purpose="PHOTO" disabled={!access || busy || uncertain || checking} onBusyChange={setUploadBusy} onUploaded={uploaded} />
    {drafts.length > 0 && <form onSubmit={event => { void save(event) }}>
      <fieldset className="farm-form-grid" disabled={blocked}>
        <label>待登记照片<select aria-label="待登记照片" value={selected} onChange={event => { if (!blocked) { setSelected(event.target.value); setError(''); setNotice('') } }}>{drafts.map(item => <option key={item.asset_id} value={item.asset_id}>{item.name}</option>)}</select></label>
        <label>照片类别<select aria-label="照片类别" value={draft?.category ?? ''} required onChange={event => change({ category: event.target.value })}><option value="">请选择类别</option>{categories.map(([code, label]) => <option key={code} value={code}>{label}</option>)}</select></label>
        <label>原拍摄时间（电脑时区，未知留空）<input aria-label="原拍摄时间" type="datetime-local" value={draft?.captureAt ?? ''} onChange={event => change({ captureAt: event.target.value })} /></label>
        <label>备注<textarea aria-label="照片备注" maxLength={4000} rows={3} value={draft?.note ?? ''} onChange={event => change({ note: event.target.value })} /></label>
      </fieldset>
      <div className="farm-actions"><button className="primary" type="submit" disabled={!access || busy || uploadBusy || checking || !draft}>{busy ? '正在登记…' : uncertain ? '用原操作重试照片登记' : '保存照片'}</button><button className="secondary" type="button" disabled={busy || uncertain || uploadBusy || checking || !draft} onClick={removeDraft}>移出本次登记</button><span>待登记 {drafts.length} 张</span></div>
    </form>}
    {uncertain && <p role="status">登记结果尚未确认，照片和内容已锁定，请用原操作重试。</p>}
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}
  </section>
}
