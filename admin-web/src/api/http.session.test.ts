import { httpAdapter } from './http'
import { waitFor } from '@testing-library/react'
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(status === 200 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
const auth = { csrf_token: 'login-csrf', user: { display_name: 'admin', roles: ['PLATFORM_SUPER_ADMIN'] }, status: 'AUTHENTICATED' }
beforeEach(() => httpAdapter.clearLocalSession())
afterEach(() => vi.unstubAllGlobals())
it('完整读取响应结束后才能轮换，轮换未结束新读取不能出发', async () => {
  let finishBody!: (v: unknown) => void, finishRotation!: (v: Response) => void
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    calls.push(path)
    if (path.endsWith('/slow')) return { ok: true, headers: new Headers(), json: () => new Promise(r => { finishBody = r }) }
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'bootstrap-csrf' })
    if (path.endsWith('/auth/refresh')) return new Promise<Response>(r => { finishRotation = r })
    return reply({ ready: true })
  }))
  const read = httpAdapter.read('/slow')
  await waitFor(() => expect(finishBody).toBeDefined())
  const rotation = httpAdapter.refreshSession()
  await Promise.resolve(); await Promise.resolve()
  expect(calls.some(p => p.endsWith('/auth/refresh'))).toBe(false)
  finishBody({ data: [] }); await read
  await waitFor(() => expect(finishRotation).toBeDefined())
  const after = httpAdapter.read('/after')
  await Promise.resolve(); await Promise.resolve()
  expect(calls.some(p => p.endsWith('/after'))).toBe(false)
  finishRotation(reply({ csrf_token: 'rotated-csrf' })); await rotation; await after
  expect(calls.at(-1)).toMatch(/\/after$/)
})
it('业务写在独占锁内先获取最新CSRF，适应其他标签更新的会话', async () => {
  const calls: Array<{ path: string; token: string | null }> = []
  let csrfCounter = 0
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    calls.push({ path, token: new Headers(init.headers).get('X-CSRF-Token') })
    if (path.endsWith('/auth/login')) return reply(auth)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: `fresh-${++csrfCounter}` })
    return reply({ saved: true })
  }))
  await httpAdapter.login({ loginName: 'admin', password: 'test-only' })
  await Promise.all([httpAdapter.mutate('/one', 'POST', {}), httpAdapter.mutate('/two', 'POST', {})])
  expect(calls.filter(c => /\/(one|two)$/.test(c.path)).map(c => c.token)).toEqual(['fresh-1', 'fresh-2'])
})
it('退出并重新登录后迟到401不会清掉新会话', async () => {
  let finishOld!: (r: Response) => void
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path.endsWith('/old')) return new Promise<Response>(r => { finishOld = r })
    return reply(auth)
  }))
  const old = httpAdapter.read('/old').catch(e => e)
  await waitFor(() => expect(finishOld).toBeDefined())
  httpAdapter.clearLocalSession()
  const newLogin = httpAdapter.login({ loginName: 'admin', password: 'test-only' })
  finishOld(reply({ reason_code: 'AUTH_SESSION_REVOKED' }, 401))
  expect(await old).toMatchObject({ reasonCode: 'ADMIN_SESSION_EPOCH_CHANGED' })
  expect(await newLogin).toMatchObject({ mfaRequired: false })
})
