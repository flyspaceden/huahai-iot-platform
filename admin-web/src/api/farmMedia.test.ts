import { FarmClient, farmMediaUrl } from './farm'
import { httpAdapter, requestFarmBlob } from './http'
import { sessionCoordinator } from './sessionCoordinator'

const company = 'company-a', asset = 'asset-a'
const path = '/api/iot/farm/v1/organizations/' + company + '/media/' + asset + '/download'
const grant = 'a'.repeat(64) + '.' + 'b'.repeat(64)
const json = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
let created: ReturnType<typeof vi.fn>, revoked: ReturnType<typeof vi.fn>
beforeEach(() => {
  class MediaURL extends URL {}
  created = vi.fn(() => 'blob:http://localhost/private-copy'); revoked = vi.fn()
  MediaURL.createObjectURL = created; MediaURL.revokeObjectURL = revoked
  vi.stubGlobal('URL', MediaURL)
})
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); httpAdapter.clearLocalSession() })
function downloadClient(local = false) {
  if (local) vi.stubEnv('VITE_FARM_LOCAL_TEST', 'true')
  return new FarmClient(local)
}
function image() { return new Response('synthetic picture bytes', { headers: { 'Content-Type': 'image/png' } }) }

it('后台普通地址只发Cookie与独立授权头，经会话锁获取Blob，不把授权放入地址', async () => {
  const calls: { path: string; init: RequestInit }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ path: url, init })
    if (url.endsWith('/auth/session/bootstrap')) return json({ csrf_token: 'current-csrf' })
    if (url.endsWith('/access-url')) return json({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
    return image()
  }))
  expect(await downloadClient().mediaUrl(company, asset)).toBe('blob:http://localhost/private-copy')
  const read = calls.at(-1)!
  expect(read.path).toBe(path); expect(read.path).not.toContain(grant)
  expect(read.init.credentials).toBe('include'); expect(read.init.redirect).toBe('error')
  expect(new Headers(read.init.headers).get('X-Farm-Media-Grant')).toBe(grant)
  expect(new Headers(read.init.headers).has('Authorization')).toBe(false)
  expect(created).toHaveBeenCalledOnce()
})
it('本地身份用冻结Bearer和独立授权头下载，不发送Cookie', async () => {
  const calls: { url: string; init: RequestInit }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ url, init })
    if (url.endsWith('/auth/local-session')) return json({ access_token: 'identity' })
    if (url.endsWith('/access-url')) return json({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
    return image()
  }))
  const client = downloadClient(true); await client.localSession('farmer')
  await client.mediaUrl(company, asset)
  const read = calls.at(-1)!
  expect(read.url).toBe(window.location.origin + path); expect(read.init.credentials).toBe('omit')
  expect(new Headers(read.init.headers).get('Authorization')).toBe('Bearer identity')
  expect(new Headers(read.init.headers).get('X-Farm-Media-Grant')).toBe(grant)
})
it.each([
  'https://external.invalid' + path,
  path.replace(company, 'company-b'),
  path.replace(asset, 'asset-b'),
  path + '?token=' + grant,
  path + '#token=' + grant,
  'http://user:password@localhost:3000' + path,
  '/api/iot/farm/v1/media/private/' + grant,
])('拒绝不属于精确当前资源的返回地址：%s', async url => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url, headers: { 'X-Farm-Media-Grant': grant } })
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  await expect(client.mediaUrl(company, asset)).rejects.toThrow('不属于当前业务服务')
  expect(fetcher).not.toHaveBeenCalled(); expect(created).not.toHaveBeenCalled()
})
it('不接受服务端试图覆盖登录头或缺失授权的返回结果', async () => {
  const client = downloadClient(), request = vi.spyOn(client, 'request')
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  for (const headers of [{ Authorization: 'other', 'X-Farm-Media-Grant': grant }, {}, { 'X-Farm-Media-Grant': 'bad\r\nCookie: leaked' }]) {
    request.mockResolvedValue({ url: path, headers })
    await expect(client.mediaUrl(company, asset)).rejects.toThrow('授权不完整')
  }
  expect(fetcher).not.toHaveBeenCalled()
})
it.each([[403, 'MEDIA_ACCESS_INVALID'], [410, 'MEDIA_ACCESS_EXPIRED']] as const)('文件授权%s不会注销有效IAM会话', async (status, reason) => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  vi.stubGlobal('fetch', vi.fn(async () => json({ reason_code: reason, message: '文件访问授权已失效，请重新读取' }, status)))
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  try {
    await expect(client.mediaUrl(company, asset)).rejects.toMatchObject({ reasonCode: reason, status })
    expect(ended).not.toHaveBeenCalled(); expect(created).not.toHaveBeenCalled()
  } finally { window.removeEventListener('huahai-admin-session-ended', ended) }
})
it('真实认证401沿用会话结束事件', async () => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  vi.stubGlobal('fetch', vi.fn(async () => json({ reason_code: 'AUTH_REQUIRED', message: '请重新登录' }, 401)))
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  try { await expect(client.mediaUrl(company, asset)).rejects.toMatchObject({ reasonCode: 'AUTH_REQUIRED', status: 401 }); expect(ended).toHaveBeenCalledOnce() }
  finally { window.removeEventListener('huahai-admin-session-ended', ended) }
})
it('迟到旧IAM的401不能清除新会话，迟到文件内容不创建对象URL', async () => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  let resolve!: (response: Response) => void
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(done => { resolve = done })))
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  try {
    const pending = client.mediaUrl(company, asset).catch(error => error)
    await vi.waitFor(() => expect(resolve).toBeTypeOf('function'))
    sessionCoordinator.bumpEpoch(); resolve(json({ reason_code: 'AUTH_REQUIRED', message: '旧会话' }, 401))
    expect(await pending).toMatchObject({ reasonCode: 'ADMIN_SESSION_EPOCH_CHANGED' }); expect(ended).not.toHaveBeenCalled(); expect(created).not.toHaveBeenCalled()
  } finally { window.removeEventListener('huahai-admin-session-ended', ended) }
})
it('重置本地身份后丢弃在飞二进制内容', async () => {
  const client = downloadClient(true); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  let resolve!: (value: Blob) => void
  vi.stubGlobal('fetch', vi.fn(async () => ({ status: 200, ok: true, redirected: false, blob: () => new Promise<Blob>(done => { resolve = done }) })))
  const pending = client.mediaUrl(company, asset).catch(error => error)
  await vi.waitFor(() => expect(resolve).toBeTypeOf('function')); client.reset(); resolve(new Blob(['private'], { type: 'image/png' }))
  expect(await pending).toMatchObject({ name: 'AbortError' }); expect(created).not.toHaveBeenCalled()
})
it('拒绝重定向和伪成功JSON文件', async () => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  const fetcher = vi.fn().mockResolvedValueOnce({ redirected: true }).mockResolvedValueOnce(json({ unexpected: true })); vi.stubGlobal('fetch', fetcher)
  await expect(client.mediaUrl(company, asset)).rejects.toThrow('跳转')
  await expect(client.mediaUrl(company, asset)).rejects.toThrow('内容未完整读取')
  expect(created).not.toHaveBeenCalled()
})
it('URL解析不允许其他资源或查询串', () => {
  expect(farmMediaUrl(path, company, asset)).toBe(window.location.origin + path)
  expect(() => farmMediaUrl(path, '..', asset)).toThrow('公司信息不完整')
})

it('不将部分响应或空文件作为完整原件展示', async () => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response('partial', { status: 206, headers: { 'Content-Type': 'image/png' } })).mockResolvedValueOnce(new Response('', { headers: { 'Content-Type': 'image/png' } })))
  await expect(client.mediaUrl(company, asset)).rejects.toMatchObject({ status: 206 })
  await expect(client.mediaUrl(company, asset)).rejects.toThrow('内容未完整读取')
  expect(created).not.toHaveBeenCalled()
})
it('后台二进制读取完整消耗响应体前持有共享会话锁', async () => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant } })
  let finish!: (blob: Blob) => void
  vi.stubGlobal('fetch', vi.fn(async () => ({ status: 200, ok: true, redirected: false, blob: () => new Promise<Blob>(resolve => { finish = resolve }) })))
  const download = client.mediaUrl(company, asset)
  await vi.waitFor(() => expect(finish).toBeTypeOf('function'))
  let changed = false
  const change = sessionCoordinator.runExclusive(async () => { changed = true })
  await Promise.resolve(); expect(changed).toBe(false)
  finish(new Blob(['authorized'], { type: 'image/png' })); await download; await change
  expect(changed).toBe(true)
})

it.each(['\r', '\n', '\u2028', '\u2029'])('Cookie及本地下载均拒绝授权尾行分隔符%j，不发文件请求', async separator => {
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  for (const local of [false, true]) {
    const client = downloadClient(local)
    vi.spyOn(client, 'request').mockResolvedValue({ url: path, headers: { 'X-Farm-Media-Grant': grant + separator } })
    await expect(client.mediaUrl(company, asset)).rejects.toMatchObject({ reasonCode: 'MEDIA_ACCESS_INVALID' })
  }
  expect(fetcher).not.toHaveBeenCalled(); expect(created).not.toHaveBeenCalled()
})
it.each(['?', '#'])('拒绝只有空分隔符%s的文件地址，不发送凭证', async suffix => {
  const client = downloadClient(); vi.spyOn(client, 'request').mockResolvedValue({ url: path + suffix, headers: { 'X-Farm-Media-Grant': grant } })
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  await expect(client.mediaUrl(company, asset)).rejects.toThrow('不属于当前业务服务')
  expect(fetcher).not.toHaveBeenCalled(); expect(created).not.toHaveBeenCalled()
})
it.each(['\r', '\n', '\u2028', '\u2029'])('导出的binary入口独立拒绝路径和授权尾行分隔符%j', async separator => {
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  const relative = path.replace('/api/iot/farm/v1', '')
  await expect(requestFarmBlob(relative + separator, grant)).rejects.toMatchObject({ reasonCode: 'MEDIA_ACCESS_INVALID' })
  await expect(requestFarmBlob(relative, grant + separator)).rejects.toMatchObject({ reasonCode: 'MEDIA_ACCESS_INVALID' })
  expect(fetcher).not.toHaveBeenCalled()
})
