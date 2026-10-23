import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError, farmPrefix } from './api/farm'

export interface FarmUploadedFile { asset_id: string; name: string; content_type: string }
interface PendingFile { file: File; client_asset_id: string; complete_command_id: string; sha256?: string; asset_id?: string; state: string; error: string }
export default function FarmFiles({ client, company, purpose, onUploaded, disabled = false, onBusyChange }: { client: FarmClient; company: string; purpose: 'DOCUMENT' | 'PHOTO' | 'ATTACHMENT' | 'POND_MAP' | 'ALERT_RULE_IMPORT'; onUploaded: (file: FarmUploadedFile) => void; disabled?: boolean; onBusyChange?: (busy: boolean) => void }) {
  const [files, setFiles] = useState<PendingFile[]>([]), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const controller = useRef(new AbortController()), lock = useRef(false)
  useEffect(() => { controller.current = new AbortController(); return () => controller.current.abort() }, [])
  const update = (id: string, change: Partial<PendingFile>) => { if (!controller.current.signal.aborted) setFiles(previous => previous.map(item => item.client_asset_id === id ? { ...item, ...change } : item)) }
  async function upload(item: PendingFile) {
    if (lock.current || disabled) return
    lock.current = true; setBusy(true); onBusyChange?.(true); update(item.client_asset_id, { state: '校验原文件', error: '' })
    try {
      const digest = item.sha256 ?? Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await item.file.arrayBuffer()))).map(byte => byte.toString(16).padStart(2, '0')).join('')
      update(item.client_asset_id, { sha256: digest, state: '申请上传凭证' })
      const base = client.organizationPath(company, '/media')
      const ticket = await client.request<{ asset_id: string; upload_url: string; upload_state: string }>(base + '/upload-tickets', 'POST', { client_asset_id: item.client_asset_id, purpose, content_type: item.file.type, byte_size: item.file.size, sha256: digest }, controller.current.signal)
      if (!ticket.upload_url.startsWith(farmPrefix + base + '/')) throw new Error('上传凭证不属于当前公司。')
      update(item.client_asset_id, { asset_id: ticket.asset_id, state: '上传原文件' })
      if (ticket.upload_state !== 'VERIFIED') await client.upload(ticket.upload_url.slice(farmPrefix.length), item.file, controller.current.signal)
      update(item.client_asset_id, { state: '文件已上传，正在登记' })
      await client.request(base + `/${ticket.asset_id}/complete`, 'POST', { client_command_id: item.complete_command_id, sha256: digest }, controller.current.signal)
      if (controller.current.signal.aborted) return
      update(item.client_asset_id, { state: '已校验，可用于业务记录' })
      onUploaded({ asset_id: ticket.asset_id, name: item.file.name, content_type: item.file.type })
    } catch (reason) { if (!controller.current.signal.aborted) update(item.client_asset_id, { state: '未确认完成', error: farmError(reason) }) }
    finally { lock.current = false; onBusyChange?.(false); if (!controller.current.signal.aborted) setBusy(false) }
  }
  const imageOnly = purpose === 'PHOTO' || purpose === 'POND_MAP', pdfOnly = purpose === 'ALERT_RULE_IMPORT', maxBytes = purpose === 'POND_MAP' ? 8 * 1024 * 1024 : 20_000_000
  return <section className="farm-section"><h2>{pdfOnly ? '上传预警资料' : purpose === 'POND_MAP' ? '上传基地分布图' : purpose === 'PHOTO' ? '上传照片原件' : purpose === 'ATTACHMENT' ? '添加作业附件' : '添加整理文件'}</h2>{purpose !== 'POND_MAP' && !pdfOnly && <p>原件上传并校验后再登记业务。文件上传完成不等于照片已经归档。</p>}<label>选择{pdfOnly ? 'PDF' : purpose === 'PHOTO' ? '照片' : imageOnly ? '图片' : 'PDF或图片'}<input aria-label="选择上传文件" type="file" multiple={!pdfOnly && purpose !== 'POND_MAP'} disabled={busy || disabled} accept={pdfOnly ? 'application/pdf' : imageOnly ? 'image/jpeg,image/png' : 'application/pdf,image/jpeg,image/png'} onChange={event => {
    setError('')
    const selected = Array.from(event.target.files ?? [])
    if ((pdfOnly && selected.length > 1) || selected.some(file => !(pdfOnly ? ['application/pdf'] : ['image/jpeg', 'image/png', ...(!imageOnly ? ['application/pdf'] : [])]).includes(file.type) || file.size <= 0 || file.size > maxBytes)) { setError(pdfOnly ? '请选择一个PDF文件，最多20MB。' : purpose === 'POND_MAP' ? '基地图限8MB，支持JPEG、PNG。' : '每个文件限20MB，支持JPEG、PNG和PDF。'); return }
    setFiles(previous => previous.concat(selected.map(file => ({ file, client_asset_id: crypto.randomUUID(), complete_command_id: crypto.randomUUID(), state: '尚未上传', error: '' }))))
    event.target.value = ''
  }} /></label>{error && <p role="alert" className="form-error">{error}</p>}{files.map(item => <div className="farm-resource-row" key={item.client_asset_id}><strong>{item.file.name}</strong><span>{item.state}</span>{!item.state.startsWith('已校验') && <button className="secondary" disabled={busy || disabled} onClick={() => { void upload(item) }}>{item.error ? '用原文件重试' : '上传并校验'}</button>}{item.error && <p role="alert" className="form-error">{item.error}</p>}</div>)}</section>
}
