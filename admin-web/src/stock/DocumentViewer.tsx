// 看单据原件：翻页、放大。文件只当图片或 PDF 显示，换页、关掉时释放。
import { useEffect, useRef, useState } from 'react'
import { Button, Dialog, ErrorState, Loading } from '../design'
import { stockApi, type DocFile } from './stock.api'

/** fileNo 由外面指定时（光标到了某一行），跟着换到那一页。 */
export function DocumentViewer({ documentId, files, fileNo }: { documentId: string; files: DocFile[]; fileNo?: number }) {
  const [at, setAt] = useState(0), [zoom, setZoom] = useState(1), [shown, setShown] = useState<{ no: number; url: string } | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  const cache = useRef(new Map<number, string>())
  const file = files[at]
  useEffect(() => { const urls = cache.current; return () => { for (const url of urls.values()) URL.revokeObjectURL(url); urls.clear() } }, [documentId])
  useEffect(() => { const index = files.findIndex(item => item.file_no === fileNo); if (index >= 0) setAt(index) }, [fileNo, files])
  useEffect(() => {
    if (!file) return
    const abort = new AbortController(), no = file.file_no, had = cache.current.get(no)
    setFailed(false)
    if (had) { setShown({ no, url: had }); return }
    stockApi.documentFile(documentId, no, abort.signal).then(blob => {
      if (abort.signal.aborted) return
      // 类型以登记的为准，只会是照片或 PDF
      const url = URL.createObjectURL(new Blob([blob], { type: file.content_type }))
      cache.current.set(no, url)
      setShown({ no, url })
    }).catch(() => { if (!abort.signal.aborted) setFailed(true) })
    return () => abort.abort()
  }, [documentId, file, attempt])
  if (!file) return null
  const url = shown?.no === file.file_no ? shown.url : '', pdf = file.content_type === 'application/pdf'
  return <section className="stock-viewer" aria-label="单据原件">
    <div className="stock-viewer__bar">
      {files.length > 1 && <><Button size="sm" disabled={!at} onClick={() => setAt(at - 1)}>上一页</Button><span>{at + 1} / {files.length}</span><Button size="sm" disabled={at === files.length - 1} onClick={() => setAt(at + 1)}>下一页</Button></>}
      {!pdf && <Button size="sm" onClick={() => setZoom(zoom >= 3 ? 1 : zoom + 1)}>{zoom >= 3 ? '缩回' : '放大'}</Button>}
      {url && <a className="stock-link" href={url} target="_blank" rel="noreferrer">单独打开</a>}
    </div>
    <div className="stock-viewer__page">
      {failed ? <ErrorState compact title="原件没读出来" onRetry={() => setAttempt(attempt + 1)} />
        : !url ? <Loading compact label="正在读原件…" />
        : pdf ? <iframe title="单据原件 PDF" src={`${url}#navpanes=0&view=FitH`} /> : <img src={url} alt={`单据第 ${at + 1} 页`} style={{ width: `${zoom * 100}%` }} />}
    </div>
  </section>
}

export function DocumentDialog({ documentId, onClose }: { documentId: string; onClose: () => void }) {
  const [files, setFiles] = useState<DocFile[] | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setFailed(false)
    stockApi.document(documentId).then(doc => { if (live) setFiles(doc.files) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [documentId, attempt])
  return <Dialog open size="md" title="单据原件" onClose={onClose}>
    {failed ? <ErrorState compact title="原件没读出来" onRetry={() => setAttempt(attempt + 1)} /> : files ? <DocumentViewer documentId={documentId} files={files} /> : <Loading compact />}
  </Dialog>
}
