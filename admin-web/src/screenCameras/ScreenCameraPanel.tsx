// 大屏共用的相机照片面板：照片墙 → 点开一个视角在同一个窗口里看历史（不叠第二层弹窗）。只能看，没有任何编辑入口。
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { releaseFarmMediaUrl } from '../api/farm'
import { ReadQueue } from '../api/readQueue'
import { minuteText } from '../fieldCameras/api'
import type { ScreenCameraPhoto, ScreenCameraSource, ScreenCameraView } from './types'
import './screenCameras.css'

interface Reader { source: ScreenCameraSource; unitId: string; queue: ReadQueue }
type ImageState = { status: 'loading' } | { status: 'ready'; url: string } | { status: 'error' }

const cameraLabel = (view: ScreenCameraView) => `${view.camera_no}号${view.preset_no == null ? '' : ` 预置位${view.preset_no}`}`

/** 排队取一张照片的 blob 地址（同一面板最多 4 张同时在取）；换图或卸载时离开队伍、中止请求并释放地址。 */
function useImage({ source, unitId, queue }: Reader, assetId: string, first: boolean, ready: boolean): ImageState {
  const [state, setState] = useState<ImageState>({ status: 'loading' })
  useEffect(() => {
    if (!ready) return
    const abort = new AbortController()
    let owned = ''
    setState({ status: 'loading' })
    queue.run(() => source.image(unitId, assetId, abort.signal), abort.signal, first).then(url => {
      if (abort.signal.aborted) { releaseFarmMediaUrl(url); return }
      owned = url
      setState({ status: 'ready', url })
    }, () => { if (!abort.signal.aborted) setState({ status: 'error' }) })
    return () => { abort.abort(); releaseFarmMediaUrl(owned) }
  }, [source, unitId, queue, assetId, first, ready])
  return state
}

/** first：大图，马上取并排在最前；其余的快滚动到时才取。 */
function Photo({ reader, assetId, alt, first = false }: { reader: Reader; assetId: string; alt: string; first?: boolean }) {
  const [near, setNear] = useState(first || typeof IntersectionObserver === 'undefined'), holder = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (near || !holder.current) return
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) setNear(true) }, { rootMargin: '200px' })
    observer.observe(holder.current)
    return () => observer.disconnect()
  }, [near])
  const image = useImage(reader, assetId, first, near)
  return image.status === 'ready' ? <img src={image.url} alt={alt} /> : <span ref={holder}>{image.status === 'error' ? '照片暂时无法查看' : '读取中…'}</span>
}

function Failed({ onRetry }: { onRetry: () => void }) {
  return <div className="sc-cameras-state" role="alert">照片暂时无法查看<button type="button" className="sc-cameras-button" onClick={onRetry}>重试</button></div>
}

/** 一个视角的大图 + 横向缩略条（一页 12 张，“更早”往前翻）。 */
function ViewHistory({ reader, view, onBack }: { reader: Reader; view: ScreenCameraView; onBack: () => void }) {
  const [photos, setPhotos] = useState<ScreenCameraPhoto[]>([]), [before, setBefore] = useState<string | null>(null), [next, setNext] = useState<string | null>(null)
  const [loading, setLoading] = useState(true), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  const [current, setCurrent] = useState<{ asset_id: string; captured_at: string } | null>(view.latest)
  const back = useRef<HTMLButtonElement>(null)
  useEffect(() => { back.current?.focus() }, [])
  useEffect(() => {
    const abort = new AbortController()
    setLoading(true); setFailed(false)
    reader.source.photos(reader.unitId, view.view_id, before, abort.signal).then(page => {
      if (abort.signal.aborted) return
      setPhotos(previous => [...previous, ...page.items.filter(item => !previous.some(old => old.photo_id === item.photo_id))])
      setNext(page.next_before); setLoading(false)
    }, () => { if (!abort.signal.aborted) { setFailed(true); setLoading(false) } })
    return () => abort.abort()
  }, [reader, view.view_id, before, attempt])
  return <div className="sc-cameras-history">
    <header>
      <button ref={back} type="button" className="sc-cameras-button" onClick={onBack}>返回</button>
      <h3>{view.name}</h3><span className="sc-cameras-meta">{cameraLabel(view)}</span>
    </header>
    {current && <figure>
      <div className="sc-cameras-full"><Photo first key={current.asset_id} reader={reader} assetId={current.asset_id} alt={`${view.name} ${minuteText(current.captured_at)}`} /></div>
      <figcaption>{minuteText(current.captured_at)}</figcaption>
    </figure>}
    <div className="sc-cameras-strip">
      {photos.map(photo => <button key={photo.photo_id} type="button" className="sc-cameras-tile" aria-pressed={photo.asset_id === current?.asset_id} onClick={() => setCurrent(photo)}>
        <span className="sc-cameras-thumb"><Photo reader={reader} assetId={photo.thumb_asset_id ?? photo.asset_id} alt="" /></span>
        <span className="sc-cameras-time">{minuteText(photo.captured_at)}{photo.kind === 'INTRUSION' && ' 夜间'}</span>
      </button>)}
      {!loading && !failed && next && <button type="button" className="sc-cameras-button sc-cameras-more" onClick={() => setBefore(next)}>更早</button>}
    </div>
    {loading && <p className="sc-cameras-state" role="status">读取中…</p>}
    {failed && <Failed onRetry={() => setAttempt(value => value + 1)} />}
  </div>
}

/** 一块地：照片墙，点开某个视角看历史。 */
function UnitPhotos({ reader }: { reader: Reader }) {
  const [views, setViews] = useState<ScreenCameraView[] | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  const [open, setOpen] = useState<ScreenCameraView | null>(null), [returnTo, setReturnTo] = useState('')
  const wall = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const abort = new AbortController()
    setViews(null); setFailed(false)
    reader.source.views(reader.unitId, abort.signal).then(items => {
      if (abort.signal.aborted) return
      if (!Array.isArray(items)) { setFailed(true); return }
      setViews(items.filter(view => view.active || view.latest))
    }, () => { if (!abort.signal.aborted) setFailed(true) })
    return () => abort.abort()
  }, [reader, attempt])
  // 从历史返回后，焦点回到刚才点开的那张
  useEffect(() => {
    if (open || !returnTo) return
    Array.from(wall.current?.querySelectorAll<HTMLButtonElement>('[data-view]') ?? []).find(button => button.dataset.view === returnTo)?.focus()
  }, [open, returnTo])
  if (failed) return <Failed onRetry={() => setAttempt(value => value + 1)} />
  if (!views) return <p className="sc-cameras-state" role="status">读取中…</p>
  if (!views.length) return <p className="sc-cameras-state">这块地还没有摄像头照片</p>
  if (open) return <ViewHistory reader={reader} view={open} onBack={() => { setReturnTo(open.view_id); setOpen(null) }} />
  return <div className="sc-cameras-wall" ref={wall}>
    {views.map(view => <button key={view.view_id} type="button" className="sc-cameras-tile" data-view={view.view_id} disabled={!view.latest} onClick={() => setOpen(view)}>
      <span className="sc-cameras-thumb">{view.latest ? <Photo reader={reader} assetId={view.latest.thumb_asset_id ?? view.latest.asset_id} alt={view.name} /> : <span>还没有照片</span>}</span>
      <strong>{view.name}{!view.active && '（已停用）'}</strong>
      <span className="sc-cameras-meta">{cameraLabel(view)}</span>
      {view.latest && <span className="sc-cameras-time">{minuteText(view.latest.captured_at)}</span>}
    </button>)}
  </div>
}

export interface ScreenCameraPanelProps {
  source: ScreenCameraSource
  units: Array<{ unit_id: string; name: string }>
  initialUnitId?: string
}
export function ScreenCameraPanel({ source, units, initialUnitId }: ScreenCameraPanelProps) {
  const [unitId, setUnitId] = useState(() => initialUnitId ?? units[0]?.unit_id ?? '')
  const [queue] = useState(() => new ReadQueue(4))
  const reader = useMemo<Reader>(() => ({ source, unitId, queue }), [source, unitId, queue])
  const pickerId = useId()
  return <section className="sc-cameras" aria-label="摄像头照片">
    {units.length > 1 && <div className="sc-cameras-picker">
      <label htmlFor={pickerId}>地块</label>
      <select id={pickerId} value={unitId} onChange={event => setUnitId(event.target.value)}>
        {units.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.name}</option>)}
      </select>
    </div>}
    {/* 按地块重新挂载：打开的历史、已取的照片不带到另一块地 */}
    {unitId ? <UnitPhotos key={unitId} reader={reader} /> : <p className="sc-cameras-state">这块地还没有摄像头照片</p>}
  </section>
}
