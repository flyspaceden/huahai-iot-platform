import { uiError } from '../uiError'
import { requestFarm, requestFarmBlob } from './http'
import { sessionCoordinator } from './sessionCoordinator'
import type { FarmSession } from '../farmTypes'

export const farmPrefix = '/api/iot/farm/v1'
export class FarmRequestError extends Error {
  constructor(readonly reasonCode: string, message: string, readonly status = 0, readonly traceId?: string) { super(message) }
}
export function farmLocalEnabled(env = import.meta.env, hostname = window.location.hostname) {
  return env.DEV && env.VITE_FARM_LOCAL_TEST === 'true' && ['127.0.0.1', 'localhost', '[::1]'].includes(hostname)
}
export class FarmClient {
  private token = ''
  private epoch = 0
  constructor(readonly local = false) {
    if (local && !farmLocalEnabled()) throw new FarmRequestError('LOCAL_SESSION_DISABLED', '本地测试入口未启用。')
  }
  reset() { this.token = ''; this.epoch += 1 }
  contextVersion() { return this.local ? 'local:' + this.epoch : this.epoch + ':' + sessionCoordinator.epoch }
  async request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal, expectedActor?: string): Promise<T> {
    if (!path.startsWith('/') || path.startsWith('//')) throw new Error('INVALID_FARM_PATH')
    const epoch = this.epoch
    const init: RequestInit = { method, signal, headers: expectedActor ? { 'X-Farm-Expected-Actor': expectedActor } : undefined }
    if (body !== undefined) init.body = JSON.stringify(body)
    if (!this.local) return requestFarm<T>(path, init)
    const headers = new Headers(init.headers)
    headers.set('Accept', 'application/json')
    if (body !== undefined) headers.set('Content-Type', 'application/json')
    if (this.token) headers.set('Authorization', `Bearer ${this.token}`)
    let response: Response
    try { response = await fetch(farmPrefix + path, { ...init, headers, credentials: 'omit' }) }
    catch (reason) { if (signal?.aborted) throw reason; throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络连接失败，请保留本次内容并用原操作重试。') }
    if (epoch !== this.epoch) throw new DOMException('公司上下文已切换', 'AbortError')
    const payload = await response.json().catch(() => ({})) as { data?: T; error?: { reason_code?: string; message?: string }; trace_id?: string }
    if (epoch !== this.epoch) throw new DOMException('公司上下文已切换', 'AbortError')
    if (!response.ok || payload.data === undefined) throw new FarmRequestError(payload.error?.reason_code ?? `HTTP_${response.status}`, payload.error?.message ?? '请求失败，请重试。', response.status, payload.trace_id)
    return payload.data
  }
  async localSession(profile: 'admin' | 'reviewer' | 'farmer') {
    if (!this.local) throw new FarmRequestError('LOCAL_SESSION_DISABLED', '本地测试入口未启用。')
    this.reset()
    const session = await this.request<FarmSession>('/auth/local-session', 'POST', { profile })
    this.token = session.access_token
    return session
  }
  async companyContext(organization_id: string) {
    const session = await this.request<FarmSession>('/auth/company-context', 'POST', { organization_id })
    if (this.local) this.token = session.access_token
    this.epoch += 1
    return session
  }
  async upload(path: string, file: File, signal?: AbortSignal) {
    if (!/^\/organizations\/[\da-f-]+\/media\/[\da-f-]+\/content$/i.test(path)) throw new Error('上传地址不属于当前业务服务。')
    const init: RequestInit = { method: 'PUT', body: file, signal, headers: { 'Content-Type': file.type } }
    if (!this.local) return requestFarm(path, init)
    const epoch = this.epoch
    const response = await fetch(farmPrefix + path, { ...init, credentials: 'omit', headers: { 'Content-Type': file.type, Authorization: `Bearer ${this.token}` } })
    const payload = await response.json() as { data?: unknown; error?: { reason_code?: string; message?: string } }
    if (epoch !== this.epoch) throw new DOMException('公司上下文已切换', 'AbortError')
    if (!response.ok) throw new FarmRequestError(payload.error?.reason_code ?? 'UPLOAD_FAILED', payload.error?.message ?? '文件上传失败，请用原文件重试。', response.status)
    return payload.data
  }
  async mediaUrl(organizationId: string, assetId: string, purpose: 'VIEW' | 'DOWNLOAD' = 'VIEW', signal?: AbortSignal) {
    const epoch = this.epoch, token = this.token
    const access = await this.request<{ url: string; headers: Record<string, unknown> }>(this.organizationPath(organizationId, `/media/${encodeURIComponent(assetId)}/access-url`), 'POST', { purpose }, signal)
    const assertCurrent = () => { if (epoch !== this.epoch || signal?.aborted) throw new DOMException('公司上下文已切换', 'AbortError') }
    assertCurrent()
    if (!access || typeof access.url !== 'string') throw new FarmRequestError('MEDIA_ACCESS_INVALID', '文件访问授权不完整，请重新读取。')
    const url = farmMediaUrl(access.url, organizationId, assetId)
    const grant = access.headers?.['X-Farm-Media-Grant']
    if (!access.headers || Object.keys(access.headers).length !== 1 || typeof grant !== 'string' || /[^\x21-\x7e]/.test(grant) || !/^[0-9a-f]{32,4096}\.[0-9a-f]{64}$/.test(grant)) throw new FarmRequestError('MEDIA_ACCESS_INVALID', '文件访问授权不完整，请重新读取。')
    let blob: Blob
    if (!this.local) blob = await requestFarmBlob(new URL(url).pathname.slice(farmPrefix.length), grant, signal)
    else {
      let response: Response
      try { response = await fetch(url, { method: 'GET', signal, credentials: 'omit', redirect: 'error', headers: { Accept: 'image/*, application/pdf', Authorization: `Bearer ${token}`, 'X-Farm-Media-Grant': grant } }) }
      catch (error) { assertCurrent(); throw signal?.aborted ? error : new FarmRequestError('NETWORK_UNAVAILABLE', '文件暂时无法读取，请重试。') }
      assertCurrent()
      if (response.redirected) throw new FarmRequestError('MEDIA_ACCESS_INVALID', '文件地址发生跳转，已停止读取。')
      if (response.status !== 200) {
        const payload = await response.json().catch(() => ({})) as { error?: { reason_code?: string; message?: string }; trace_id?: string }
        assertCurrent()
        throw new FarmRequestError(payload.error?.reason_code ?? `HTTP_${response.status}`, payload.error?.message ?? '文件暂不可访问，请重新读取。', response.status, payload.trace_id)
      }
      blob = await response.blob()
    }
    assertCurrent()
    if (!blob.size || !['image/png', 'image/jpeg', 'application/pdf'].includes(blob.type.split(';')[0].trim().toLowerCase())) throw new FarmRequestError('MEDIA_RESPONSE_INVALID', '文件内容未完整读取，请重试。')
    if (typeof URL.createObjectURL !== 'function') throw new FarmRequestError('MEDIA_VIEW_UNAVAILABLE', '当前浏览器无法打开文件，请更换浏览器后重试。')
    return URL.createObjectURL(blob)
  }
  organizationPath(id: string, path: string) { return `/organizations/${encodeURIComponent(id)}${path}` }
}
export function farmMediaUrl(url: string, organizationId: string, assetId: string) {
  if (![organizationId, assetId].every(value => typeof value === 'string' && !/[^\x21-\x7e]/.test(value) && /^[A-Za-z0-9_-]{1,128}$/.test(value))) throw new Error('文件编号或公司信息不完整，请重新读取。')
  const parsed = new URL(url, window.location.origin)
  const expected = `${farmPrefix}/organizations/${encodeURIComponent(organizationId)}/media/${encodeURIComponent(assetId)}/download`
  if (parsed.origin !== window.location.origin || parsed.username || parsed.password || parsed.pathname !== expected || parsed.href !== parsed.origin + expected) throw new Error('文件访问地址不属于当前业务服务。')
  return parsed.href
}
export function releaseFarmMediaUrl(url?: string) { if (url?.startsWith('blob:') && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url) }
export function isMediaGrantError(reason: unknown) { return Boolean(reason && typeof reason === 'object' && 'reasonCode' in reason && ['MEDIA_ACCESS_INVALID', 'MEDIA_ACCESS_EXPIRED'].includes(String(reason.reasonCode))) }
export function farmError(reason: unknown) {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  if (code === 'VERSION_CONFLICT') return '此记录已被更正。你的输入已保留，请重新读取服务器版本后核对。'
  if (code === 'SCOPE_FORBIDDEN') return '当前账号没有此公司或资源的操作权限。'
  if (code === 'AUTH_REQUIRED') return '会话已失效，请重新登录；未提交内容仍保留在表单中。'
  return uiError(reason, '请求失败，请重试。')
}
