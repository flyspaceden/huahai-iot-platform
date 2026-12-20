// 排队取私有照片的临时地址（blob: URL）：基地页摄像头和大屏照片面板共用。怎么取（含限速重试）、排哪个队、怎么释放由调用方给。
import { useEffect, useRef, useState } from 'react'
import type { ReadQueue } from './readQueue'

export type MediaState = { status: 'loading' } | { status: 'ready'; url: string } | { status: 'error' }
/** 取一张图的临时地址；调用方用 useCallback 固定，换图时才变。 */
export type MediaLoad = (signal: AbortSignal) => Promise<string>

const RETRY_WAITS = [1000, 3000]
const wait = (ms: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  const cancel = () => { clearTimeout(timer); reject(signal.reason) }
  const timer = setTimeout(() => { signal.removeEventListener('abort', cancel); resolve() }, ms)
  signal.addEventListener('abort', cancel, { once: true })
})
/** 取图被限速（429）时占着名额等一会儿再试（最多两次），别的图也跟着慢下来；其他错误直接抛。 */
export async function retryWhenLimited<T>(run: () => Promise<T>, signal: AbortSignal): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try { return await run() } catch (reason) {
      const limited = !!reason && typeof reason === 'object' && 'status' in reason && reason.status === 429
      if (signal.aborted || !limited || attempt >= RETRY_WAITS.length) throw reason
      await wait(RETRY_WAITS[attempt], signal)
    }
  }
}

/** 排队取一张照片的临时地址；换照片或卸载时离开队伍、中止请求并释放地址。first：插到队伍最前；ready=false：先不取。 */
export function useQueuedMedia(load: MediaLoad, queue: ReadQueue, release: (url: string) => void, first = false, ready = true): MediaState {
  const [state, setState] = useState<MediaState>({ status: 'loading' })
  useEffect(() => {
    if (!ready) return
    const abort = new AbortController()
    let owned = ''
    setState({ status: 'loading' })
    queue.run(() => load(abort.signal), abort.signal, first).then(url => {
      if (abort.signal.aborted) { release(url); return }
      owned = url
      setState({ status: 'ready', url })
    }, () => { if (!abort.signal.aborted) setState({ status: 'error' }) })
    return () => { abort.abort(); if (owned) release(owned) }
  }, [load, queue, release, first, ready])
  return state
}

/** 一张照片：first 马上取；其余的快滚动到时才取（没有 IntersectionObserver 时直接取）。 */
export function QueuedPhoto({ load, queue, release, alt, first = false }: { load: MediaLoad; queue: ReadQueue; release: (url: string) => void; alt: string; first?: boolean }) {
  const [near, setNear] = useState(first || typeof IntersectionObserver === 'undefined'), holder = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (near || !holder.current) return
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) setNear(true) }, { rootMargin: '200px' })
    observer.observe(holder.current)
    return () => observer.disconnect()
  }, [near])
  const media = useQueuedMedia(load, queue, release, first, near)
  return media.status === 'ready' ? <img src={media.url} alt={alt} /> : <span ref={holder}>{media.status === 'error' ? '照片暂时无法查看' : '读取中…'}</span>
}
