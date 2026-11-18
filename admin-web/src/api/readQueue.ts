/** Bound backend fan-out without changing any server-side rate limit. */
export class ReadQueue {
  private active = 0
  private waiting: Array<() => void> = []
  constructor(private readonly limit = 4) { if (!Number.isInteger(limit) || limit < 1) throw new Error('Invalid read concurrency') }
  async run<T>(task: () => Promise<T>): Promise<T> {
    await new Promise<void>(resolve => { this.waiting.push(resolve); this.drain() })
    try { return await task() }
    finally { this.active -= 1; this.drain() }
  }
  private drain() { while (this.active < this.limit && this.waiting.length) { this.active += 1; this.waiting.shift()!() } }
}
export const readQueue = new ReadQueue(4)
export const HISTORY_FOCUS_EVENT = 'huahai-history-focus'
