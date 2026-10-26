import { uiError } from '../uiError'
import { requestFarm } from './http'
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
  async request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
    if (!path.startsWith('/') || path.startsWith('//')) throw new Error('INVALID_FARM_PATH')
    const epoch = this.epoch
    const init: RequestInit = { method, signal }
    if (body !== undefined) init.body = JSON.stringify(body)
    if (!this.local) return requestFarm<T>(path, init)
    const headers = new Headers({ Accept: 'application/json' })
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
  organizationPath(id: string, path: string) { return `/organizations/${encodeURIComponent(id)}${path}` }
}
export function farmMediaUrl(url: string) {
  const parsed = new URL(url, window.location.origin)
  if (parsed.origin !== window.location.origin || !parsed.pathname.startsWith(farmPrefix + '/media/private/')) throw new Error('文件访问地址不属于当前业务服务。')
  return parsed.href
}
export function farmError(reason: unknown) {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  if (code === 'VERSION_CONFLICT') return '此记录已被更正。你的输入已保留，请重新读取服务器版本后核对。'
  if (code === 'SCOPE_FORBIDDEN') return '当前账号没有此公司或资源的操作权限。'
  if (code === 'AUTH_REQUIRED') return '会话已失效，请重新登录；未提交内容仍保留在表单中。'
  return uiError(reason, '请求失败，请重试。')
}
