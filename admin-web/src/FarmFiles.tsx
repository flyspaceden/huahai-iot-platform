import { useEffect, useRef, useState } from 'react'
import { assertQualityActor, assertQualityCommandAccess, missingQualityReceipt, type LabUploadTarget } from './qualityCommandRecovery'
import { FarmClient, farmError, farmPrefix } from './api/farm'
import { Button, Pill, type Tone } from './design'
import './farm-files.css'

interface LabCompletion { asset_id: string; upload_state: string; sha256: string; byte_size: number }
export interface FarmUploadedFile { asset_id: string; name: string; content_type: string }
interface PendingFile { file: File; client_asset_id: string; complete_command_id: string; sha256?: string; asset_id?: string; state: string; error: string; attempted?: boolean; rejected?: boolean; rejection_archived?: boolean; owner_user_id?: string; owner_organization_id?: string }
/** 每个文件的状态色：已校验=正常，出错/未确认=严重，其余（排队、上传中、登记中）=进行中。 */
function fileTone(item: { state: string; error: string; rejected?: boolean }): Tone {
  if (item.error || item.rejected || item.state.startsWith('未确认')) return 'crit'
  if (item.state.startsWith('已校验')) return 'ok'
  if (item.state === '尚未上传') return 'neutral'
  return 'info'
}

export default function FarmFiles({ client, company, purpose, onUploaded, disabled = false, onBusyChange, userId, onUnresolvedChange, labTarget, maxFiles }: { client: FarmClient; company: string; purpose: 'DOCUMENT' | 'PHOTO' | 'ATTACHMENT' | 'POND_MAP' | 'ALERT_RULE_IMPORT' | 'LAB_REPORT' | 'REPORT_STANDARD_SOURCE' | 'KB_RECOGNITION'; onUploaded: (file: FarmUploadedFile) => void; disabled?: boolean; /** 最多保留的文件数（不含已被拒绝的）；超出时整批不加入并提示 */ maxFiles?: number; onBusyChange?: (busy: boolean) => void; userId?: string; labTarget?: LabUploadTarget; onUnresolvedChange?: (pending: boolean) => void }) {
  const [files, setFiles] = useState<PendingFile[]>([]), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const labContext = useRef(''), labDisabled = useRef(disabled), labTargetRef = useRef(labTarget); labDisabled.current = disabled; labTargetRef.current = labTarget; labContext.current = company + ':' + (userId || '')
  const labUnresolved = purpose === 'LAB_REPORT' && files.some(item => item.attempted && !item.rejection_archived && !item.state.startsWith('已校验'))
  const standardSource = purpose === 'REPORT_STANDARD_SOURCE'
  const controller = useRef(new AbortController()), lock = useRef(false)
  useEffect(() => { controller.current = new AbortController(); return () => controller.current.abort() }, [])
  const update = (id: string, change: Partial<PendingFile>) => { if (!controller.current.signal.aborted) setFiles(previous => previous.map(item => item.client_asset_id === id ? { ...item, ...change } : item)) }
  function archiveRejection(item: PendingFile) {
    const key = 'farm:lab-upload-rejected:' + encodeURIComponent(item.owner_user_id || '') + ':' + encodeURIComponent(item.owner_organization_id || '')
    const raw = sessionStorage.getItem(key), rows: Array<Record<string, unknown>> = raw ? JSON.parse(raw) : []
    if (!Array.isArray(rows)) throw new Error('本机上传记录未完整读取，请保留本次操作。')
    const entry = { client_asset_id: item.client_asset_id, complete_command_id: item.complete_command_id, asset_id: item.asset_id, sha256: item.sha256, name: item.file.name, content_type: item.file.type, byte_size: item.file.size, outcome: 'VALIDATION_REJECTED' }
    const previous = rows.find(row => row && row.complete_command_id === item.complete_command_id)
    if (previous && Object.entries(entry).some(([key, value]) => previous[key] !== value)) throw new Error('本机失败记录不一致，请保留原操作。')
    if (!previous) sessionStorage.setItem(key, JSON.stringify([...rows, entry]))
    update(item.client_asset_id, { rejected: true, rejection_archived: true, state: '原件校验未通过，请重新选择文件' }); onUnresolvedChange?.(false)
  }
  async function uploadLab(item: PendingFile, continueOriginal = false) {
    if (lock.current || disabled) return
    if (item.rejected && (item.owner_user_id !== userId || item.owner_organization_id !== company)) { update(item.client_asset_id, { error: '请在原账号和原公司保存失败记录。' }); return }
    if (item.rejected) { try { archiveRejection(item) } catch { update(item.client_asset_id, { error: '失败记录尚未保存在本机，请恢复本机空间后保存记录。' }) } return }
    const context = labContext.current, signal = controller.current.signal, targetKey = JSON.stringify(labTarget || null), version = client.contextVersion?.()
    const current = () => !signal.aborted && context === labContext.current && JSON.stringify(labTargetRef.current || null) === targetKey && client.contextVersion?.() === version
    const active = () => { if (!current() || labDisabled.current) throw new DOMException('账号或公司已切换', 'AbortError') }
    let attempted = item.attempted === true, completing = false
    let attempt = { ...item }
    lock.current = true; setBusy(true); onBusyChange?.(true); update(item.client_asset_id, { state: '校验原文件', error: '' })
    try {
      if (!userId || item.owner_user_id !== userId || item.owner_organization_id !== company) throw new Error('请在原账号和原公司核对这份检测原件。')
      const bytes = await item.file.arrayBuffer(); active()
      if (bytes.byteLength !== item.file.size) throw new Error('本机原文件大小已变化，请重新核对。')
      const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))).map(byte => byte.toString(16).padStart(2, '0')).join(''); active()
      if (item.sha256 && item.sha256 !== digest) throw new Error('本机原文件内容已变化，请核对原件。')
      if (!item.attempted || item.sha256) { attempt = { ...attempt, sha256: digest }; update(item.client_asset_id, { sha256: digest }) }
      const base = client.organizationPath(company, '/media')
      let receipt: LabCompletion | null = null
      if (attempted) {
        try { receipt = await client.request<LabCompletion>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(item.complete_command_id)), 'GET', undefined, signal); active() }
        catch (reason) { active(); if (!missingQualityReceipt(reason)) throw reason }
        await assertQualityActor(client, company, { userId, signal, active: () => current() && !labDisabled.current }); active()
        if (receipt && (receipt.upload_state !== 'VERIFIED' || receipt.sha256 !== digest || receipt.byte_size !== item.file.size || item.asset_id && receipt.asset_id !== item.asset_id)) throw new Error('原完成回执与检测原件不一致，请继续核对原上传。')
      } else {
        attempted = true; update(item.client_asset_id, { attempted: true }); onUnresolvedChange?.(true)
      }
      if (continueOriginal) {
        if (!item.attempted || !labTarget) throw new Error('原上传目标尚未核对，请保留原文件。')
        await assertQualityCommandAccess(client, company, { kind: 'LAB', path: client.organizationPath(company, labTarget.document_id ? '/lab-documents/' + encodeURIComponent(labTarget.document_id) + '/versions' : '/lab-documents'), body: { unit_id: labTarget.unit_id, batch_id: labTarget.batch_id } }, { userId, signal, active: () => current() && !labDisabled.current }, true); active()
      }
      const ticket = await client.request<{ asset_id: string; client_asset_id: string; uploaded_by: string; organization_id: string; content_type: string; byte_size: number; sha256: string; upload_state: string; upload_url: string; upload_method: string }>(base + '/upload-tickets', 'POST', { client_asset_id: item.client_asset_id, purpose: 'LAB_REPORT', content_type: item.file.type, byte_size: item.file.size, sha256: digest }, signal); active()
      if (!ticket || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(ticket.asset_id) || ticket.client_asset_id !== item.client_asset_id || ticket.uploaded_by !== userId || ticket.organization_id !== company || ticket.content_type !== item.file.type || ticket.byte_size !== item.file.size || ticket.sha256 !== digest || item.asset_id && ticket.asset_id !== item.asset_id || receipt && receipt.asset_id !== ticket.asset_id || ticket.upload_url !== farmPrefix + base + '/' + ticket.asset_id + '/content' || ticket.upload_method !== 'PUT') throw new Error('检测原件票据未确认归属及原始字节，请继续核对原上传。')
      attempt = { ...attempt, asset_id: ticket.asset_id, attempted: true }; update(item.client_asset_id, { asset_id: ticket.asset_id })
      if (ticket.upload_state !== 'VERIFIED') {
        if (item.attempted && !continueOriginal) throw new Error('原上传尚未确认，文件仍保留；可核对或继续本次上传。')
        if (item.attempted && !item.sha256) throw new Error('原文件指纹未保存，只能核对已验证原件，不能续传未确认字节。')
        if (!['PENDING', 'UPLOADED'].includes(ticket.upload_state)) throw new Error('检测原件上传状态尚未确认。')
        if (ticket.upload_state === 'PENDING') { update(item.client_asset_id, { state: '上传原文件' }); await client.upload(ticket.upload_url.slice(farmPrefix.length), item.file, signal); active() }
        update(item.client_asset_id, { state: '登记检测原件' })
        completing = true
        const completed = await client.request<{ asset_id: string; upload_state: string; sha256: string; byte_size: number }>(base + '/' + ticket.asset_id + '/complete', 'POST', { client_command_id: item.complete_command_id, sha256: digest }, signal); active()
        if (!completed || completed.asset_id !== ticket.asset_id || completed.upload_state !== 'VERIFIED' || completed.sha256 !== digest || completed.byte_size !== item.file.size) throw new Error('检测原件完成结果未确认，请核对原回执。')
      }
      update(item.client_asset_id, { state: '已校验，可用于业务记录', attempted: false }); onUnresolvedChange?.(false); onUploaded({ asset_id: ticket.asset_id, name: item.file.name, content_type: item.file.type })
    } catch (reason) {
      if (current()) {
        const failure = reason as { status?: number; reasonCode?: string }
        if ((!item.attempted || continueOriginal) && completing && failure.status === 422 && failure.reasonCode === 'VALIDATION_FAILED') {
          update(item.client_asset_id, { rejected: true, error: farmError(reason) })
          try { archiveRejection({ ...attempt, rejected: true }) } catch { update(item.client_asset_id, { state: '失败记录待保存', error: '原件校验已拒绝，但本机失败记录未保存。请恢复本机空间后保存记录；不会重发原上传。' }) }
        } else update(item.client_asset_id, { state: attempted ? '上传结果待核对' : '尚未上传', error: farmError(reason) })
      }
    }
    finally { lock.current = false; onBusyChange?.(false); if (!signal.aborted) setBusy(false) }
  }
  async function upload(item: PendingFile) {
    if (purpose === 'LAB_REPORT') { await uploadLab(item); return }
    if (lock.current || disabled) return
    const context = labContext.current, epoch = client.contextVersion?.(), signal = controller.current.signal
    const active = () => {
      if (standardSource && (signal.aborted || labContext.current !== context || labDisabled.current || client.contextVersion?.() !== epoch)) {
        throw new DOMException('账号或公司已切换', 'AbortError')
      }
    }
    lock.current = true; setBusy(true); onBusyChange?.(true); update(item.client_asset_id, { state: '校验原文件', error: '' })
    try {
      if (standardSource && (!userId || item.owner_user_id !== userId || item.owner_organization_id !== company)) throw new Error('请在原账号和原公司继续上传标准原件。')
      const digest = item.sha256 ?? Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await item.file.arrayBuffer()))).map(byte => byte.toString(16).padStart(2, '0')).join('')
      active()
      update(item.client_asset_id, { sha256: digest, state: '申请上传凭证' })
      const base = client.organizationPath(company, '/media')
      const ticket = await client.request<{ asset_id: string; upload_url: string; upload_state: string; upload_method?: string; client_asset_id?: string; uploaded_by?: string; organization_id?: string; content_type?: string; byte_size?: number; sha256?: string }>(base + '/upload-tickets', 'POST', { client_asset_id: item.client_asset_id, purpose, content_type: item.file.type, byte_size: item.file.size, sha256: digest }, signal)
      active()
      if (standardSource && (!ticket || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(ticket.asset_id) || item.asset_id && item.asset_id !== ticket.asset_id || ticket.upload_url !== farmPrefix + base + '/' + ticket.asset_id + '/content' || ticket.upload_method !== 'PUT' || ticket.client_asset_id !== item.client_asset_id || ticket.uploaded_by !== userId || ticket.organization_id !== company || ticket.sha256 !== digest || ticket.byte_size !== item.file.size || ticket.content_type !== item.file.type || !['PENDING', 'UPLOADED', 'VERIFIED'].includes(ticket.upload_state))) throw new Error('标准原件上传凭证与原文件不一致，请用原文件重试。')
      if (!ticket.upload_url.startsWith(farmPrefix + base + '/')) throw new Error('上传凭证不属于当前公司。')
      update(item.client_asset_id, { asset_id: ticket.asset_id, state: '上传原文件' })
      if (ticket.upload_state !== 'VERIFIED' && (!standardSource || ticket.upload_state === 'PENDING')) await client.upload(ticket.upload_url.slice(farmPrefix.length), item.file, signal)
      active()
      update(item.client_asset_id, { state: '文件已上传，正在登记' })
      const result = await client.request<LabCompletion>(base + `/${ticket.asset_id}/complete`, 'POST', { client_command_id: item.complete_command_id, sha256: digest }, signal)
      active()
      if (signal.aborted) return
      if (standardSource && (!result || result.asset_id !== ticket.asset_id || result.upload_state !== 'VERIFIED' || result.sha256 !== digest || result.byte_size !== item.file.size)) throw new Error('标准原件登记结果未确认，请用原文件核对。')
      update(item.client_asset_id, { state: standardSource ? '已校验文件摘要，保存时核对页码' : purpose === 'KB_RECOGNITION' ? '已校验，可用于识别' : '已校验，可用于业务记录' })
      onUploaded({ asset_id: ticket.asset_id, name: item.file.name, content_type: item.file.type })
    } catch (reason) { if (!controller.current.signal.aborted) update(item.client_asset_id, { state: '未确认完成', error: farmError(reason) }) }
    finally { lock.current = false; onBusyChange?.(false); if (!controller.current.signal.aborted) setBusy(false) }
  }
  const kbRecognition = purpose === 'KB_RECOGNITION', imageOnly = purpose === 'PHOTO' || purpose === 'POND_MAP' || kbRecognition, pdfOnly = purpose === 'ALERT_RULE_IMPORT' || standardSource, maxBytes = purpose === 'POND_MAP' ? 8 * 1024 * 1024 : 20_000_000
  const title = purpose === 'LAB_REPORT' ? '上传检测原件' : standardSource ? '上传标准原件' : pdfOnly ? '上传预警资料' : purpose === 'POND_MAP' ? '上传基地分布图' : kbRecognition ? '上传识别照片' : purpose === 'PHOTO' ? '上传照片' : purpose === 'ATTACHMENT' ? '作业附件' : '整理文件'
  // 设计底子：外框、选择文件、每个文件一行（文件名换行不裁切、状态用 Pill、操作用 design Button）；样式见 farm-files.css（不依赖农事页样式，预警抽屉里也一致）
  return <section className="farm-section farm-files" aria-label={title}><label className="farm-files__picker"><span className="farm-files__label">{purpose === 'LAB_REPORT' ? '选择检测原件' : pdfOnly ? '选择PDF' : purpose === 'PHOTO' ? '选择照片' : kbRecognition ? '选择识别照片' : imageOnly ? '选择基地图片' : purpose === 'ATTACHMENT' ? '选择附件' : '选择整理文件'}</span><input className="farm-files__input" aria-label="选择上传文件" type="file" multiple={!pdfOnly && purpose !== 'POND_MAP' && purpose !== 'LAB_REPORT'} disabled={busy || disabled || labUnresolved} accept={pdfOnly ? 'application/pdf' : imageOnly ? 'image/jpeg,image/png' : 'application/pdf,image/jpeg,image/png'} onChange={event => {
    setError('')
    if (purpose === 'LAB_REPORT' && labUnresolved) return
    const selected = Array.from(event.target.files ?? [])
    if (((pdfOnly || purpose === 'LAB_REPORT') && selected.length > 1) || selected.some(file => !(pdfOnly ? ['application/pdf'] : ['image/jpeg', 'image/png', ...(!imageOnly ? ['application/pdf'] : [])]).includes(file.type) || file.size <= 0 || file.size > maxBytes) || (maxFiles !== undefined && files.filter(item => !item.rejected).length + selected.length > maxFiles)) { setError(kbRecognition ? `最多${maxFiles ?? 3}张照片，每张限20MB，支持JPEG、PNG。` : pdfOnly ? '请选择一个PDF文件，最多20MB。' : purpose === 'POND_MAP' ? '基地图限8MB，支持JPEG、PNG。' : '每个文件限20MB，支持JPEG、PNG和PDF。'); return }
    const added = selected.map(file => ({ file, client_asset_id: crypto.randomUUID(), complete_command_id: crypto.randomUUID(), state: '尚未上传', error: '', ...(purpose === 'LAB_REPORT' || standardSource ? { owner_user_id: userId, owner_organization_id: company } : {}) })); setFiles(previous => standardSource ? added : purpose === 'LAB_REPORT' ? previous.filter(item => item.rejected).concat(added) : previous.concat(added))
    event.target.value = ''
  }} /></label>{error && <p role="alert" className="form-error farm-files__error">{error}</p>}{files.map(item => <div className="farm-resource-row farm-files__item" key={item.client_asset_id}><strong className="farm-files__name">{item.file.name}</strong><Pill tone={fileTone(item)} dot={false}>{item.state}</Pill>{!item.state.startsWith('已校验') && !item.rejection_archived && <Button disabled={busy || disabled} onClick={() => { void upload(item) }}>{purpose === 'LAB_REPORT' && item.rejected ? '保存失败记录' : purpose === 'LAB_REPORT' && item.attempted ? '核对原上传' : item.error ? '用原文件重试' : '上传并校验'}</Button>}{purpose === 'LAB_REPORT' && item.attempted && !item.rejected && !item.state.startsWith('已校验') && <Button disabled={busy || disabled} onClick={() => { void uploadLab(item, true) }}>继续本次上传</Button>}{item.error && <p role="alert" className="form-error farm-files__error">{item.error}</p>}</div>)}</section>
}
