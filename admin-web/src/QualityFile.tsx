import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError, releaseFarmMediaUrl } from './api/farm'

export default function QualityFile({ client, company, assetId, name, label = '查看原件', download = false, contentType = 'application/pdf', canView = true, page }: { client: FarmClient; company: string; assetId: string; name: string; label?: string; download?: boolean; contentType?: string; canView?: boolean; page?: number }) {
  const context = company + ':' + assetId
  const [media, setMedia] = useState<{ context: string; url: string } | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const url = media?.context === context ? media.url : ''
  const owned = useRef(''), downloaded = useRef(''), lock = useRef(false), controller = useRef<AbortController | null>(null)
  useEffect(() => {
    const clear = () => { controller.current?.abort(); releaseFarmMediaUrl(owned.current); releaseFarmMediaUrl(downloaded.current); owned.current = ''; downloaded.current = ''; lock.current = false; setMedia(null); setBusy(false) }
    clear()
    window.addEventListener('huahai-permissions-changed', clear)
    window.addEventListener('huahai-admin-session-ended', clear)
    return () => { clear(); window.removeEventListener('huahai-permissions-changed', clear); window.removeEventListener('huahai-admin-session-ended', clear) }
  }, [company, assetId, client, canView, download])
  async function open(purpose: 'VIEW' | 'DOWNLOAD') {
    if (lock.current || purpose === 'VIEW' && !canView || purpose === 'DOWNLOAD' && !download) return
    lock.current = true
    controller.current?.abort()
    const request = new AbortController(); controller.current = request; setBusy(true); setError('')
    try {
      const next = await client.mediaUrl(company, assetId, purpose, request.signal)
      if (request.signal.aborted) { releaseFarmMediaUrl(next); return }
      if (purpose === 'DOWNLOAD') { releaseFarmMediaUrl(downloaded.current); downloaded.current = next; const anchor = document.createElement('a'); anchor.href = next; anchor.download = name.replace(/[\\/:*?"<>|]/g, '_'); document.body.appendChild(anchor); anchor.click(); anchor.remove() } else { releaseFarmMediaUrl(owned.current); owned.current = next; setMedia({ context, url: next }) }
    } catch (reason) { if (!request.signal.aborted) { releaseFarmMediaUrl(owned.current); owned.current = ''; setMedia(null); setError(farmError(reason)) } }
    finally { if (!request.signal.aborted) { lock.current = false; setBusy(false) } }
  }
  return <div className="quality-file"><div className="quality-actions">{canView && <button className="secondary" type="button" disabled={busy} onClick={() => { void open('VIEW') }}>{busy ? '正在读取文件…' : url ? '重新读取文件' : label}</button>}{download && <button className="secondary" type="button" disabled={busy} onClick={() => { void open('DOWNLOAD') }}>下载 PDF</button>}{url && <button className="text-button" type="button" onClick={() => { releaseFarmMediaUrl(owned.current); releaseFarmMediaUrl(downloaded.current); owned.current = ''; downloaded.current = ''; setMedia(null) }}>收起文件</button>}</div>{error && <p role="alert" className="form-error">{error}</p>}{url && canView && (contentType.startsWith('image/') ? <img className="quality-preview" src={url} title={name} alt={name} /> : <iframe className="quality-preview" src={url + (page && Number.isSafeInteger(page) && page > 0 ? '#page=' + page : '')} title={name} />)}</div>
}
