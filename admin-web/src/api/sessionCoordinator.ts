/**
 * Coordinates complete HTTP operations, not only fetch dispatch.
 * Tasks must include response body parsing and CSRF updates before resolving.
 * Never call runShared/runExclusive again from inside a coordinated task: an
 * exclusive callback must use raw HTTP helpers for bootstrap and its mutation.
 */
export type SessionLockMode = 'shared' | 'exclusive'
export interface SessionLockManager {
  request<T>(name: string, options: { mode: SessionLockMode }, callback: () => Promise<T>): Promise<T>
}
export interface SessionTaskContext {
  readonly epoch: number
  isCurrent(): boolean
  assertCurrent(): void
}
export class SessionEpochChangedError extends Error {
  readonly reasonCode = 'ADMIN_SESSION_EPOCH_CHANGED'
  constructor() { super('The local authentication generation changed.'); this.name = 'SessionEpochChangedError' }
}

type Waiter = { mode: SessionLockMode; enter: () => void }
/** Fair local reader/writer queue. This fallback cannot coordinate other tabs. */
class LocalReadWriteQueue {
  private readers = 0
  private writer = false
  private queue: Waiter[] = []
  run<T>(mode: SessionLockMode, task: () => Promise<T>): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      this.queue.push({ mode, enter: () => {
        if (mode === 'shared') this.readers += 1
        else this.writer = true
        // Promise.resolve().then also catches synchronous callback failures.
        void Promise.resolve().then(task).then(resolve, reject).finally(() => {
          if (mode === 'shared') this.readers -= 1
          else this.writer = false
          this.drain()
        })
      } })
      this.drain()
    })
  }
  private drain() {
    if (this.writer || !this.queue.length) return
    if (this.queue[0].mode === 'exclusive') {
      if (!this.readers) this.queue.shift()!.enter()
      return
    }
    // Readers arriving after an exclusive waiter cannot starve that writer.
    while (this.queue[0]?.mode === 'shared' && !this.writer) this.queue.shift()!.enter()
  }
}

const LOCK_NAME = 'huahai-iot-admin-session-v1'

export class SessionCoordinator {
  private generation = 0
  private readonly local = new LocalReadWriteQueue()
  private readonly manager: SessionLockManager | null
  constructor(manager?: SessionLockManager | null) {
    this.manager = manager === undefined
      ? typeof navigator !== 'undefined' && navigator.locks ? navigator.locks : null
      : manager
  }
  /** origin: cooperative same-origin tabs; tab: this instance only. */
  get coordinationScope(): 'origin' | 'tab' { return this.manager ? 'origin' : 'tab' }
  get epoch(): number { return this.generation }
  /** Local only: invalidates queued work and stale results, not a server session. */
  bumpEpoch(): number { this.generation += 1; return this.generation }
  isCurrent(epoch: number): boolean { return epoch === this.generation }
  runShared<T>(task: (context: SessionTaskContext) => Promise<T>): Promise<T> { return this.run('shared', task) }
  runExclusive<T>(task: (context: SessionTaskContext) => Promise<T>): Promise<T> { return this.run('exclusive', task) }
  private run<T>(mode: SessionLockMode, task: (context: SessionTaskContext) => Promise<T>): Promise<T> {
    const epoch = this.generation
    const context: SessionTaskContext = {
      epoch,
      isCurrent: () => this.isCurrent(epoch),
      assertCurrent: () => { if (!this.isCurrent(epoch)) throw new SessionEpochChangedError() },
    }
    const guarded = async () => {
      context.assertCurrent()
      try {
        const result = await task(context)
        context.assertCurrent()
        return result
      } catch (error) {
        // An old 401 must not clear a newly authenticated page.
        context.assertCurrent()
        throw error
      }
    }
    // Do not fall back if Web Locks itself rejects: that would evade an origin
    // lock and could duplicate an operation with an uncertain result.
    return this.manager
      ? this.manager.request(LOCK_NAME, { mode }, guarded)
      : this.local.run(mode, guarded)
  }
}

export const sessionCoordinator = new SessionCoordinator()

export const sessionTabId = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `tab-${Date.now()}-${Math.random()}`
