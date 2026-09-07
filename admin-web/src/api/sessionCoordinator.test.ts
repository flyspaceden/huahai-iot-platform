import { describe, expect, it, vi } from 'vitest'
import { SessionCoordinator, type SessionLockManager } from './sessionCoordinator'

function gate<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
const flush = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve() }

describe('session read/write coordination', () => {
  it('local fallback permits shared concurrency and waits for complete response parsing', async () => {
    const coordinator = new SessionCoordinator(null), body = gate(), second = gate()
    const calls: string[] = []
    const firstRead = coordinator.runShared(async () => { calls.push('read1-start'); await body.promise; calls.push('read1-body-complete') })
    const secondRead = coordinator.runShared(async () => { calls.push('read2-start'); await second.promise })
    const rotation = coordinator.runExclusive(async () => { calls.push('rotate') })
    await flush()
    expect(calls).toEqual(['read1-start', 'read2-start'])
    body.resolve(); await firstRead; await flush(); expect(calls).not.toContain('rotate')
    second.resolve(); await Promise.all([secondRead, rotation]); expect(calls.at(-1)).toBe('rotate')
    expect(coordinator.coordinationScope).toBe('tab')
  })

  it('exclusive writer blocks later readers and is not starved', async () => {
    const coordinator = new SessionCoordinator(null), read = gate(), write = gate(), calls: string[] = []
    const a = coordinator.runShared(async () => { calls.push('read1'); await read.promise })
    const b = coordinator.runExclusive(async () => { calls.push('write'); await write.promise })
    const c = coordinator.runShared(async () => { calls.push('read2') })
    await flush(); expect(calls).toEqual(['read1'])
    read.resolve(); await a; await flush(); expect(calls).toEqual(['read1', 'write'])
    write.resolve(); await Promise.all([b, c]); expect(calls).toEqual(['read1', 'write', 'read2'])
  })

  it('releases a failed task lock without suppressing the original error', async () => {
    const coordinator = new SessionCoordinator(null)
    const failure = coordinator.runExclusive(async () => { throw new Error('fetch failed') })
    const next = coordinator.runExclusive(async () => 'next')
    await expect(failure).rejects.toThrow('fetch failed'); await expect(next).resolves.toBe('next')
  })

  it('same-origin tabs use the same Web Locks key with shared/exclusive semantics', async () => {
    const browserQueue = new SessionCoordinator(null)
    const names: string[] = []
    const manager: SessionLockManager = { request: (name, options, callback) => {
      names.push(`${name}:${options.mode}`)
      return options.mode === 'shared' ? browserQueue.runShared(callback) : browserQueue.runExclusive(callback)
    } }
    const tabA = new SessionCoordinator(manager), tabB = new SessionCoordinator(manager), body = gate(), calls: string[] = []
    const a = tabA.runShared(async () => { calls.push('A-read'); await body.promise })
    const b = tabB.runExclusive(async () => { calls.push('B-bootstrap'); calls.push('B-write') })
    await flush(); expect(calls).toEqual(['A-read'])
    body.resolve(); await Promise.all([a, b]); expect(calls).toEqual(['A-read', 'B-bootstrap', 'B-write'])
    expect(names).toEqual(['huahai-iot-admin-session-v1:shared', 'huahai-iot-admin-session-v1:exclusive'])
    expect(tabA.coordinationScope).toBe('origin')
  })

  it('epoch changes reject queued old work before dispatch and reject stale success', async () => {
    const coordinator = new SessionCoordinator(null), response = gate(), queuedTask = vi.fn(async () => 'old queued')
    const old = coordinator.runExclusive(async context => { await response.promise; context.assertCurrent(); return 'old token' })
    const queued = coordinator.runShared(queuedTask)
    const oldCheck = expect(old).rejects.toMatchObject({ reasonCode: 'ADMIN_SESSION_EPOCH_CHANGED' })
    const queuedCheck = expect(queued).rejects.toMatchObject({ reasonCode: 'ADMIN_SESSION_EPOCH_CHANGED' })
    await flush(); const epoch = coordinator.epoch; coordinator.bumpEpoch()
    expect(coordinator.isCurrent(epoch)).toBe(false)
    response.resolve(); await Promise.all([oldCheck, queuedCheck]); expect(queuedTask).not.toHaveBeenCalled()
    await expect(coordinator.runShared(async () => 'new auth')).resolves.toBe('new auth')
  })

  it('stale 401 becomes an epoch change so it cannot invalidate a new login', async () => {
    const coordinator = new SessionCoordinator(null), response = gate()
    const old = coordinator.runShared(async () => { await response.promise; throw { reasonCode: 'AUTH_SESSION_REVOKED' } })
    const check = expect(old).rejects.toMatchObject({ reasonCode: 'ADMIN_SESSION_EPOCH_CHANGED' })
    await flush(); coordinator.bumpEpoch(); response.resolve(); await check
  })

  it('Web Locks rejection is propagated without an unsafe duplicate fallback', async () => {
    const task = vi.fn(async () => 'should not dispatch')
    const manager: SessionLockManager = { request: () => Promise.reject(new Error('lock unavailable')) }
    await expect(new SessionCoordinator(manager).runExclusive(task)).rejects.toThrow('lock unavailable')
    expect(task).not.toHaveBeenCalled()
  })
})
