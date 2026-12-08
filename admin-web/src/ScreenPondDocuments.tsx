import { useEffect, useRef, useState } from 'react'
import { request } from './api/http'
import type { ScreenPondFrame } from './screenPondData'
import { documentFilename, documentPath, loadPondOriginal, parsePondDocuments, type PondDocument } from './pondDocumentData'
import { CATEGORY_LABELS, SCOPE_LABELS, groupScreenDocuments, isExpired, shanghaiToday } from './labDocumentCategory'
import './screen-pond-documents.css'

type Preview = { item: PondDocument; url: string }
type View = { scope: string; rows: PondDocument[]; cursor: string | null; more: boolean; loading: boolean; error: string; notice: string; operation: string; preview: Preview | null; blocked: boolean }
const initial = (scope: string): View => ({ scope, rows: [], cursor: null, more: false, loading: true, error: '', notice: '', operation: '', preview: null, blocked: false })
const errorText = (error: unknown, place: string) => error instanceof Error && /[\u3400-\u9fff]/.test(error.message) ? error.message : place + '资料读取失败，请刷新资料重试。'
const when = (value: string) => new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(value))

/** place：文字里的称呼（塘口“本塘”，地块“本地块”）；focusDocumentId：读到这份资料后直接打开原件预览（地块画面“查看化验单”）。 */
export default function ScreenPondDocuments({ frame, unitId, onScopeChanged, place = '本塘', focusDocumentId }: { frame: ScreenPondFrame; unitId: string; onScopeChanged?: (fingerprint: string) => void; place?: string; focusDocumentId?: string }) {
  const scope = JSON.stringify([frame.viewer_id, frame.organization_id, frame.station_id, frame.revision_id, frame.membership_version, frame.scope_fingerprint, frame.data_truth, frame.source_type, frame.test_only, frame.synthetic_observations_allowed, frame.truth_label, unitId])
  const scopeRef = useRef(scope); scopeRef.current = scope
  const sequence = useRef(0), listAbort = useRef<AbortController | null>(null), fileAbort = useRef<AbortController | null>(null), urls = useRef(new Set<string>()), cursors = useRef(new Set<string>()), releaseTimers = useRef(new Set<ReturnType<typeof setTimeout>>())
  const [view, setView] = useState(() => initial(scope)), [refresh, setRefresh] = useState(0)
  const previewRef = useRef<HTMLElement | null>(null)
  const shown = view.scope === scope ? view : initial(scope)
  const releaseUrls = () => { for (const timer of releaseTimers.current) clearTimeout(timer); releaseTimers.current.clear(); for (const url of urls.current) URL.revokeObjectURL(url); urls.current.clear() }
  const update = (patch: Partial<View>) => { if (scopeRef.current === scope) setView(value => ({ ...(value.scope === scope ? value : initial(scope)), ...patch })) }
  const stop = (message: string) => {
    sequence.current++; listAbort.current?.abort(); fileAbort.current?.abort(); releaseUrls()
    if (scopeRef.current === scope) setView({ ...initial(scope), loading: false, blocked: true, error: message })
  }
  const failed = (error: unknown, item?: PondDocument) => {
    if (error instanceof Error && error.message === 'SCREEN_POND_SCOPE_CHANGED') { stop(place + '授权范围已变化，请重新进入授权目录。'); onScopeChanged?.(frame.scope_fingerprint) }
    else if (error && typeof error === 'object' && 'status' in error && [401,403].includes(Number(error.status))) { stop('当前无权查看' + place + '资料，请重新进入授权目录。'); onScopeChanged?.(frame.scope_fingerprint) }
    else if (error && typeof error === 'object' && 'status' in error && Number(error.status) === 404) {
      if (!item) { releaseUrls(); update({ ...initial(scope), loading: false, error: place + '资料暂不可访问，请刷新资料重试。' }) }
      else {
        const preview = shown.preview?.item.document_id === item.document_id ? null : shown.preview
        if (shown.preview && !preview) { URL.revokeObjectURL(shown.preview.url); urls.current.delete(shown.preview.url) }
        update({ rows: shown.rows.filter(row => row.document_id !== item.document_id), preview, operation: '', error: '文件已更正、停用或不可访问，请刷新资料。' })
      }
    }
    else update({ error: errorText(error, place) })
  }
  async function read(cursor: string | null, append: boolean) {
    if (cursor && (cursors.current.has(cursor) || cursors.current.size >= 100)) { update({ error: '资料分页未继续，请刷新资料重新读取。' }); return }
    listAbort.current?.abort()
    const controller = new AbortController(), ticket = ++sequence.current; listAbort.current = controller
    const active = () => !controller.signal.aborted && ticket === sequence.current && scopeRef.current === scope
    update({ loading: true, error: '' })
    try {
      const query = new URLSearchParams({ limit: '50' }); if (cursor) query.set('cursor', cursor)
      const page = parsePondDocuments(await request(documentPath(frame, unitId) + '?' + query, { signal: controller.signal }), frame, unitId)
      if (!active()) return
      if (page.has_more && (page.next_cursor === cursor || cursors.current.has(page.next_cursor!))) throw new Error('资料分页未继续，请刷新资料重新读取。')
      if (cursor) cursors.current.add(cursor)
      setView(value => {
        if (!active()) return value
        const existing = append && value.scope === scope ? value.rows : []
        return { ...(value.scope === scope ? value : initial(scope)), rows: existing.concat(page.items.filter(item => !existing.some(old => old.document_id === item.document_id))), cursor: page.next_cursor, more: page.has_more, loading: false, blocked: false, error: '' }
      })
    } catch (error) { if (active()) failed(error) }
    finally { if (active()) update({ loading: false }) }
  }
  useEffect(() => {
    listAbort.current?.abort(); fileAbort.current?.abort(); releaseUrls(); cursors.current.clear()
    setView(initial(scope)); void read(null, false)
    const invalidated = () => stop('当前资料访问权限已变化，请重新进入授权目录。')
    for (const event of ['huahai-admin-session-ended','huahai-screen-access-ended','huahai-permissions-changed']) window.addEventListener(event, invalidated)
    return () => { sequence.current++; listAbort.current?.abort(); fileAbort.current?.abort(); releaseUrls(); for (const event of ['huahai-admin-session-ended','huahai-screen-access-ended','huahai-permissions-changed']) window.removeEventListener(event, invalidated) }
    // 同授权的轮询帧只更新时间，不重复读取文件目录。
  }, [scope, refresh])
  async function original(item: PondDocument, mode: 'preview' | 'download') {
    if (shown.blocked || shown.loading || shown.operation || view.scope !== scope) return
    const controller = new AbortController(), ticket = sequence.current; fileAbort.current = controller
    const active = () => !controller.signal.aborted && ticket === sequence.current && scopeRef.current === scope
    update({ operation: item.document_id + ':' + mode, error: '', notice: '' })
    try {
      const result = await loadPondOriginal(frame, unitId, item, controller.signal)
      if (!active()) return
      const url = URL.createObjectURL(result.blob); urls.current.add(url)
      if (mode === 'preview') { if (shown.preview) { URL.revokeObjectURL(shown.preview.url); urls.current.delete(shown.preview.url) }; update({ preview: { item, url } }) }
      else { const anchor = document.createElement('a'); anchor.href = url; anchor.download = documentFilename(item); anchor.click(); const timer = setTimeout(() => { URL.revokeObjectURL(url); urls.current.delete(url); releaseTimers.current.delete(timer) }, 1000); releaseTimers.current.add(timer) }
      if (result.currentVersion > item.version) update({ notice: '资料已有新版本，本次为已选版本原件；可刷新资料查看最新版。' })
    } catch (error) { if (active()) failed(error, item) }
    finally { if (active()) update({ operation: '' }) }
  }
  const focused = useRef('')
  useEffect(() => {
    if (!focusDocumentId || focused.current === scope + ':' + focusDocumentId || shown.loading || shown.blocked || shown.operation) return
    const item = shown.rows.find(row => row.document_id === focusDocumentId)
    if (!item) {
      // 化验单不在已读到的资料里：说清楚去哪里找；还有下一页时不记为已处理，翻到那一页再自动打开
      if (shown.error) return
      if (!shown.more) focused.current = scope + ':' + focusDocumentId
      const notice = shown.more ? '这份化验单不在当前列表里，请点下方“更多资料”继续查找。' : '资料列表里没有找到这份化验单，可能已更正或停用，请刷新资料后再找。'
      if (shown.notice !== notice) update({ notice })
      return
    }
    focused.current = scope + ':' + focusDocumentId
    void original(item, 'preview')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusDocumentId, scope, shown.loading, shown.blocked, shown.operation, shown.rows, shown.more, shown.error])
  // 打开预览后滚到预览区，避免原件显示在列表下方看不到
  const previewUrl = shown.preview?.url
  useEffect(() => { if (previewUrl) previewRef.current?.scrollIntoView?.({ block: 'start', behavior: 'smooth' }) }, [previewUrl])
  function closePreview() { if (shown.preview) { URL.revokeObjectURL(shown.preview.url); urls.current.delete(shown.preview.url) }; update({ preview: null }) }
  return <section className="screen-pond-documents" aria-label={place + '资质与检测资料'}>
    <header><h3>资质与检测资料</h3><button type="button" onClick={() => setRefresh(value => value + 1)} disabled={shown.loading || !!shown.operation || shown.blocked}>刷新资料</button></header>
    {shown.loading && <p className="command-empty" role="status">正在读取{place}资料…</p>}
    {shown.error && <p className="pond-documents-error" role="alert">{shown.error}</p>}
    {shown.notice && <p role="status">{shown.notice}</p>}
    {!shown.loading && !shown.error && !shown.rows.length && <p className="command-empty">{place}暂无资质或检测资料</p>}
    {(() => { const today = shanghaiToday(); return groupScreenDocuments(shown.rows).map(group => <section key={group.category} className="pond-documents-group" aria-label={CATEGORY_LABELS[group.category]}>
      <h4 className="pond-documents-group-title">{CATEGORY_LABELS[group.category]} {group.items.length} 份</h4>
      <div className="pond-documents-list">{group.items.map(item => <article key={item.document_id}>
        <div className="pond-document-copy"><h5>{item.title}</h5>
          <p className="pond-document-tags"><span className={'pond-document-tag scope-' + item.scope_level.toLowerCase()}>{item.scope_level === 'UNIT' ? place : SCOPE_LABELS[item.scope_level]}</span>{item.valid_until && (isExpired(item.valid_until, today) ? <span className="pond-document-tag expired">已过期</span> : <span className="pond-document-tag">有效期至 {item.valid_until}</span>)}</p>
          {item.filename && item.filename !== item.title && <p>{item.filename}</p>}<time dateTime={item.created_at}>{when(item.created_at)}</time></div>
        <div className="pond-document-actions"><button type="button" disabled={shown.loading || !!shown.operation || shown.blocked} onClick={() => void original(item, 'preview')}>{shown.operation === item.document_id + ':preview' ? '正在校验原件…' : '查看原件'}</button><button type="button" disabled={shown.loading || !!shown.operation || shown.blocked} onClick={() => void original(item, 'download')}>{shown.operation === item.document_id + ':download' ? '正在校验原件…' : '下载原件'}</button></div>
      </article>)}</div>
    </section>) })()}
    {shown.more && <button className="pond-documents-more" type="button" disabled={shown.loading || !!shown.operation || shown.blocked} onClick={() => void read(shown.cursor, true)}>更多资料</button>}
    {shown.preview && <section ref={previewRef} className="pond-document-preview" aria-label="资料原件预览"><header><h4>{shown.preview.item.filename || shown.preview.item.title}</h4><button type="button" onClick={closePreview}>关闭预览</button></header>{shown.preview.item.content_type === 'application/pdf' ? <iframe title="PDF资料原件" src={shown.preview.url} /> : <img alt={shown.preview.item.title + '原件'} src={shown.preview.url} />}</section>}
  </section>
}
