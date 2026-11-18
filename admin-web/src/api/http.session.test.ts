import { httpAdapter, request, requestFarmBlob } from './http'
import { waitFor } from '@testing-library/react'
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(status === 200 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
const auth = { csrf_token: 'login-csrf', user: { display_name: 'admin', roles: ['PLATFORM_SUPER_ADMIN'] }, status: 'AUTHENTICATED' }
beforeEach(() => httpAdapter.clearLocalSession())
afterEach(() => vi.unstubAllGlobals())
it('历史分页在后台读取占满名额时仍能发出请求', async () => {
  const background: Array<(response: Response) => void> = []
  const requests = vi.fn((url: string) => {
    if (url.includes('/telemetry/series')) return Promise.resolve(reply([{ value: 4.2 }]))
    return new Promise<Response>(resolve => { background.push(resolve) })
  })
  vi.stubGlobal('fetch', requests)
  const pending = Array.from({ length: 4 }, (_, n) => httpAdapter.read(`/slow-${n}`))
  try {
    await waitFor(() => expect(background).toHaveLength(4))
    const page = httpAdapter.readPage('/telemetry/series?limit=20')
    await waitFor(() => expect(requests).toHaveBeenCalledTimes(5))
    expect(await page).toEqual({ data: [{ value: 4.2 }], nextCursor: null })
  } finally {
    background.forEach(resolve => resolve(reply([])))
    await Promise.allSettled(pending)
  }
})
it('切页取消悬挂快照后释放共享锁，正常保存仍经过独占bootstrap', async () => {
  const controller = new AbortController()
  let entered!: () => void
  const started = new Promise<void>(resolve => { entered = resolve })
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit) => {
    const path = new URL(url, 'https://admin.test').pathname.replace('/api/iot/admin/v1', '')
    calls.push(path)
    if (path === '/batches') return new Promise<Response>((_resolve, reject) => {
      entered(); init.signal?.addEventListener('abort', () => reject(new DOMException('取消读取', 'AbortError')), { once: true })
    })
    if (path === '/auth/session/bootstrap') return Promise.resolve(reply({ csrf_token: 'fresh-csrf' }))
    if (path === '/organizations/test-company') {
      expect(new Headers(init.headers).get('X-CSRF-Token')).toBe('fresh-csrf')
      return Promise.resolve(reply({ version: 2 }))
    }
    return Promise.resolve(reply([]))
  }))
  const read = httpAdapter.getSnapshot({ modules: ['batches'], signal: controller.signal }).catch(error => error)
  await started
  const write = httpAdapter.mutate('/organizations/test-company', 'PATCH', { name: '已保存公司' }, { version: 1 })
  await Promise.resolve(); await Promise.resolve()
  expect(calls).not.toContain('/auth/session/bootstrap')
  controller.abort()
  expect(await read).toMatchObject({ name: 'AbortError' })
  expect(await write).toMatchObject({ version: 2 })
  expect(calls.slice(-2)).toEqual(['/auth/session/bootstrap', '/organizations/test-company'])
})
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
it('排队读取不占会话锁，续期先于尚未开始的后续读取',async()=>{
 const held:Array<(value:Response)=>void>=[],calls:string[]=[]
 vi.stubGlobal('fetch',vi.fn((url:string)=>{
  calls.push(url)
  if(/\/hold-[0-3]$/.test(url))return new Promise<Response>(resolve=>held.push(resolve))
  return Promise.resolve(reply(url.includes('/auth/')?{csrf_token:'fresh'}:{}))
 }))
 const reads=Array.from({length:8},(_,i)=>httpAdapter.read('/hold-'+i))
 await waitFor(()=>expect(held).toHaveLength(4))
 const refresh=httpAdapter.refreshSession()
 held.forEach(resolve=>resolve(reply({})))
 await refresh;await Promise.all(reads)
 expect(calls.indexOf('/api/iot/admin/v1/auth/session/bootstrap')).toBeLessThan(calls.indexOf('/api/iot/admin/v1/hold-4'))
})
it('等待读取名额期间换账号，原排队请求不会借新会话发出',async()=>{
 const held:Array<(value:Response)=>void>=[]
 const fetcher=vi.fn(()=>new Promise<Response>(resolve=>held.push(resolve)))
 vi.stubGlobal('fetch',fetcher)
 const reads=Array.from({length:5},(_,i)=>httpAdapter.read('/queued-'+i).catch(error=>error))
 await waitFor(()=>expect(held).toHaveLength(4))
 httpAdapter.clearLocalSession();held.forEach(resolve=>resolve(reply({})))
 const results=await Promise.all(reads)
 expect(fetcher).toHaveBeenCalledTimes(4)
 expect(results.every(error=>error&&typeof error==='object'&&'reasonCode'in error&&error.reasonCode==='ADMIN_SESSION_EPOCH_CHANGED')).toBe(true)
})
it('读取截止后释放名额',async()=>{
 const timeout=new AbortController()
 const clock=vi.spyOn(AbortSignal,'timeout').mockReturnValue(timeout.signal)
 vi.stubGlobal('fetch',vi.fn((_url:string,init:RequestInit)=>new Promise<Response>((_resolve,reject)=>init.signal?.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true}))))
 try{
  const read=httpAdapter.readPage('/deadline').catch(error=>error)
  await waitFor(()=>expect(clock).toHaveBeenCalledWith(45000))
  timeout.abort()
  expect(await read).toMatchObject({reasonCode:'ADMIN_NETWORK_UNAVAILABLE'})
 }finally{clock.mockRestore()}
})

it('共享四槽占满时，JSON和文件排队取消立即返回且不发网络请求',async()=>{
 const pendingResponses:Array<(response:Response)=>void>=[]
 const fetcher=vi.fn(()=>new Promise<Response>(resolve=>pendingResponses.push(resolve)))
 vi.stubGlobal('fetch',fetcher)
 const running=Array.from({length:4},(_,i)=>request('/occupied-'+i))
 const jsonController=new AbortController(),blobController=new AbortController()
 let jsonError:unknown,blobError:unknown
 try {
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(4))
  const json=request('/queued-json',{signal:jsonController.signal}).catch(error=>{jsonError=error})
  const blob=requestFarmBlob('/organizations/org/media/file/download','a'.repeat(32)+'.'+'b'.repeat(64),blobController.signal).catch(error=>{blobError=error})
  jsonController.abort();blobController.abort()
  await waitFor(()=>{expect(jsonError).toMatchObject({name:'AbortError'});expect(blobError).toMatchObject({name:'AbortError'})})
  await Promise.all([json,blob]);expect(fetcher).toHaveBeenCalledTimes(4)
 } finally {
  pendingResponses.forEach(resolve=>resolve(reply([])));await Promise.allSettled(running)
 }
 expect(fetcher).toHaveBeenCalledTimes(4)
})
