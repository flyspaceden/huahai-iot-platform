import { FarmClient, farmLocalEnabled, farmError, farmMediaUrl } from './farm'
import { httpAdapter } from './http'

const reply = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); httpAdapter.clearLocalSession() })
it('本地身份只允许显式开发flag和回环主机', () => {
  expect(farmLocalEnabled({ DEV: true, VITE_FARM_LOCAL_TEST: 'true' } as ImportMetaEnv, '127.0.0.1')).toBe(true)
  expect(farmLocalEnabled({ DEV: false, VITE_FARM_LOCAL_TEST: 'true' } as ImportMetaEnv, '127.0.0.1')).toBe(false)
  expect(farmLocalEnabled({ DEV: true, VITE_FARM_LOCAL_TEST: 'true' } as ImportMetaEnv, 'iot-admin.huahainongke.com')).toBe(false)
  expect(farmLocalEnabled({ DEV: true } as ImportMetaEnv, 'localhost')).toBe(false)
})
it('正常后台农户写入沿用IAM会话锁和最新CSRF，不发本地令牌', async () => {
  const calls: Array<{ path: string; init: RequestInit }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => { calls.push({ path, init }); return reply(path.endsWith('/auth/session/bootstrap') ? { csrf_token: 'fresh-iam-csrf' } : { record_id: 'record' }) }))
  await new FarmClient().request('/organizations/company/production/events', 'POST', { client_command_id: 'command' })
  expect(calls.map(call => call.path)).toEqual(['/api/iot/admin/v1/auth/session/bootstrap', '/api/iot/farm/v1/organizations/company/production/events'])
  expect(new Headers(calls[1].init.headers).get('X-CSRF-Token')).toBe('fresh-iam-csrf')
  expect(new Headers(calls[1].init.headers).has('Authorization')).toBe(false)
  expect(calls[1].init.credentials).toBe('include')
})
it('公司上下文更换令牌，迟到旧公司响应失效', async () => {
  vi.stubEnv('VITE_FARM_LOCAL_TEST', 'true')
  let finish!: (response: Response) => void
  const calls: Array<{ path: string; token: string | null }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    calls.push({ path, token: new Headers(init.headers).get('Authorization') })
    if (path.endsWith('/auth/local-session')) return reply({ access_token: 'identity', user: { user_id: 'user', display_name: '本地成员' } })
    if (path.endsWith('/auth/company-context')) return reply({ access_token: 'company-new' })
    if (path.endsWith('/old')) return new Promise<Response>(resolve => { finish = resolve })
    return reply({ current: true })
  }))
  const client = new FarmClient(true)
  await client.localSession('farmer')
  const old = client.request('/organizations/old/old').catch(reason => reason)
  await client.companyContext('new')
  finish(reply({ private_old_data: true }))
  expect(await old).toMatchObject({ name: 'AbortError' })
  await client.request('/organizations/new/bootstrap')
  expect(calls.at(-1)?.token).toBe('Bearer company-new')
})
it('版本冲突明确保留输入并提示核对服务器版本', () => {
  expect(farmError({ reasonCode: 'VERSION_CONFLICT' })).toContain('你的输入已保留')
})

it('私有文件仅接受当前公司及文件的普通同源地址', () => {
  expect(farmMediaUrl('/api/iot/farm/v1/organizations/company/media/asset/download', 'company', 'asset')).toContain('/organizations/company/media/asset/download')
  expect(() => farmMediaUrl('https://external.example/file', 'company', 'asset')).toThrow('不属于当前业务服务')
  expect(() => farmMediaUrl('/api/iot/farm/v1/media/private/signed', 'company', 'asset')).toThrow('不属于当前业务服务')
})
it('IAM文件上传保留真实类型与CSRF，不把原件包装成JSON', async () => {
  const calls: Array<{ path: string; init: RequestInit }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => { calls.push({ path, init }); return reply(path.endsWith('/auth/session/bootstrap') ? { csrf_token: 'upload-csrf' } : { upload_state: 'UPLOADED' }) }))
  const file = new File(['%PDF-'], 'input.pdf', { type: 'application/pdf' })
  await new FarmClient().upload('/organizations/10000000-0000-4000-8000-000000000001/media/20000000-0000-4000-8000-000000000001/content', file)
  expect(calls[1].init.body).toBe(file)
  expect(new Headers(calls[1].init.headers).get('Content-Type')).toBe('application/pdf')
  expect(new Headers(calls[1].init.headers).get('X-CSRF-Token')).toBe('upload-csrf')
})
