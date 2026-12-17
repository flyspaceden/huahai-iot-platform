/** Bound backend fan-out without changing any server-side rate limit. */
export class ReadQueue {
  private active = 0
  private waiting: Array<() => void> = []
  constructor(private readonly limit = 4) { if (!Number.isInteger(limit) || limit < 1) throw new Error('Invalid read concurrency') }
  /** first：排到等候队伍最前面。 */
  async run<T>(task: () => Promise<T>, signal?: AbortSignal, first = false): Promise<T> {
    signal?.throwIfAborted()
    await new Promise<void>((resolve, reject) => {
      const start = () => { signal?.removeEventListener('abort', cancel); resolve() }
      const cancel = () => {
        const index = this.waiting.indexOf(start)
        if (index < 0) return
        this.waiting.splice(index, 1)
        signal?.removeEventListener('abort', cancel)
        reject(signal?.reason)
      }
      signal?.addEventListener('abort', cancel, { once: true })
      if (first) this.waiting.unshift(start); else this.waiting.push(start)
      this.drain()
    })
    try { signal?.throwIfAborted(); return await task() }
    finally { this.active -= 1; this.drain() }
  }
  private drain() { while (this.active < this.limit && this.waiting.length) { this.active += 1; this.waiting.shift()!() } }
}
export const readQueue = new ReadQueue(4)
export const HISTORY_FOCUS_EVENT = 'huahai-history-focus'
