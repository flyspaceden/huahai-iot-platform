// 拍单 / 上传：选好几页 → 一个文件一个请求传上去 → 自动开始识别。中途断了，接着传没传上的。
import { useEffect, useRef, useState } from 'react'
import { confirmLeave, useUnsavedGuard } from '../companySelection'
import { Button, Dialog, IconButton } from '../design'
import { useCommand } from '../useCommand'
import { isPdf, MAX_FILES, prepare, toBase64 } from './photo'
import { stockApi, type Doc, type Purpose } from './stock.api'

type Item = { key: number; file: File; url: string; error?: string }
const ACCEPT = 'image/*,application/pdf'

/** existing：上次没传完的那份，接着往后传。fileOnly：只存原件，不送识别。onDone：传完并交上去了。 */
export function UploadDocument({ purpose, existing, fileOnly = false, onClose, onDone }: { purpose: Purpose; existing?: Doc; fileOnly?: boolean; onClose: () => void; onDone: (doc: Doc) => void }) {
  const [items, setItems] = useState<Item[]>([]), [sent, setSent] = useState(0), [started, setStarted] = useState(false), [error, setError] = useState('')
  const command = useCommand(), input = useRef<HTMLInputElement>(null), doc = useRef<Doc | undefined>(existing), running = useRef(false), count = useRef(0)
  const [working, setWorking] = useState(false)
  const before = useRef(existing?.files.length ?? 0).current
  useUnsavedGuard(items.length > 0)
  const urls = useRef(new Set<string>())
  useEffect(() => { const held = urls.current; return () => { for (const url of held) URL.revokeObjectURL(url) } }, [])

  function choose(files: FileList | null) {
    const picked = [...files ?? []]
    if (!picked.length) return
    setError(before + items.length + picked.length > MAX_FILES ? `一份单据最多 ${MAX_FILES} 个文件` : '')
    const added = picked.slice(0, MAX_FILES - before - items.length).map(file => {
      const url = isPdf(file) ? '' : URL.createObjectURL(file)
      if (url) urls.current.add(url)
      count.current += 1
      return { key: count.current, file, url }
    })
    const all = [...items, ...added]
    setItems(all)
    // 电脑上一次选齐了，直接传；手机上一张一张拍，等人拍完
    const phone = window.matchMedia?.('(pointer: coarse)').matches
    if (added.length && added.length === picked.length && (!phone || picked.length > 1 || isPdf(picked[0]))) void send(all)
  }
  async function send(all: Item[]) {
    if (running.current) return
    running.current = true
    setWorking(true); setStarted(true); setError('')
    try {
      doc.current ??= await command.run(key => stockApi.createDocument(purpose, key))
      if (!doc.current) return
      const id = doc.current.document_id
      for (let index = doc.current.files.length - before; index < all.length; index += 1) {
        let ready
        try { const { content_type, bytes } = await prepare(all[index].file); ready = { file_no: before + index + 1, content_type, content_base64: await toBase64(bytes) } }
        catch (reason) { setError(`第 ${before + index + 1} 个：${(reason as Error).message}`); setStarted(false); return }
        const saved = await command.run(key => stockApi.addFile(id, ready, key))
        if (!saved) return
        doc.current = saved
        setSent(index + 1)
      }
      if (fileOnly) return onDone(doc.current)
      const version = doc.current.version
      const submitted = await command.run(key => stockApi.documentStep(id, 'submit', version, key))
      if (submitted) onDone(submitted)
    } finally { running.current = false; setWorking(false) }
  }
  const locked = started || working, remove = (key: number) => { setItems(items.filter(item => item.key !== key)); setError('') }
  return <Dialog open size="md" title="拍单 / 上传" onClose={() => { if (!items.length || confirmLeave('关闭')) onClose() }} closeOnScrim={false} closeDisabled={working || command.uncertain}
    footer={<>
      {!locked && <Button onClick={() => input.current?.click()}>{items.length || before ? '再加一页' : '拍照或选文件'}</Button>}
      <Button variant="primary" loading={working} disabled={!items.length && !before} onClick={() => { void send(items) }}>{started && !working ? '接着传' : '传上去'}</Button>
    </>}>
    <input ref={input} type="file" hidden multiple accept={ACCEPT} aria-label="选照片或 PDF" onChange={event => { choose(event.target.files); event.target.value = '' }} />
    {!items.length && !before
      ? <button type="button" className="stock-drop" onClick={() => input.current?.click()} onDragOver={event => event.preventDefault()} onDrop={event => { event.preventDefault(); choose(event.dataTransfer.files) }}>拍照，或选照片、PDF</button>
      : <ol className="stock-pages" aria-label="要传的文件">
        {before > 0 && <li className="stock-page"><span className="stock-page__pdf">已传 {before} 个</span></li>}
        {items.map((item, index) => <li key={item.key} className="stock-page" data-sent={index < sent || undefined}>
          {item.url ? <img src={item.url} alt={`第 ${before + index + 1} 页`} /> : <span className="stock-page__pdf">{item.file.name}</span>}
          {index < sent ? <span className="stock-page__mark">已传</span> : !locked && index >= sent && <IconButton label={`去掉第 ${before + index + 1} 页`} icon="×" onClick={() => remove(item.key)} />}
        </li>)}
      </ol>}
    {(error || command.error) && <p role="alert" className="stock-error">{error || command.error}</p>}
  </Dialog>
}
