// 按公司开通 AI 分析报告（只给平台超级管理员）：
//   GET /organizations/ai-report-access                 → {items:[{organization_id, enabled, version, updated_at}]}
//       只列出有过开通记录的公司；不在里面的公司 = 没开通、版本 0
//   PUT /organizations/{organization_id}/ai-report-access  {enabled, expected_version, reason}（原因 1–200 字），带 Idempotency-Key
// 演示模式（VITE_ADMIN_MODE=demo）用本页内存里的一份数据。
import { adminApi } from '../api'

export interface AiReportAccess { organization_id: string; enabled: boolean; version: number; updated_at: string | null }
export interface AiReportAccessBody { enabled: boolean; expected_version: number; reason: string }

/** 原因的字数上限（同后端）。 */
export const AI_ACCESS_REASON_MAX = 200
/** 没有记录的公司：没开通、版本 0。 */
export const accessOf = (list: ReadonlyMap<string, AiReportAccess>, organizationId: string): AiReportAccess =>
  list.get(organizationId) ?? { organization_id: organizationId, enabled: false, version: 0, updated_at: null }

/* ———————— 演示模式：同一 Idempotency-Key 重放第一次结果；版本旧时 409 ———————— */

const demoAccess = new Map<string, AiReportAccess>()
const demoReplays = new Map<string, AiReportAccess>()
const demoFail = (code: string, status: number) => Object.assign(new Error(code), { reasonCode: code, status })
function demoSet(organizationId: string, body: AiReportAccessBody): AiReportAccess {
  const reason = body.reason.trim()
  if (!reason || reason.length > AI_ACCESS_REASON_MAX) throw demoFail('VALIDATION_FAILED', 422)
  const prior = accessOf(demoAccess, organizationId)
  if (prior.version !== body.expected_version) throw demoFail('VERSION_CONFLICT', 409)
  if (prior.enabled === body.enabled) throw demoFail('SETTING_UNCHANGED', 409)
  const next = { organization_id: organizationId, enabled: body.enabled, version: prior.version + 1, updated_at: new Date().toISOString() }
  demoAccess.set(organizationId, next)
  return next
}

export const organizationsApi = {
  async aiReportAccessList(): Promise<Map<string, AiReportAccess>> {
    if (adminApi.mode === 'demo') return new Map([...demoAccess].map(([id, row]) => [id, { ...row }]))
    const data = await adminApi.read<{ items?: unknown } | null>('/organizations/ai-report-access')
    if (!data || !Array.isArray(data.items)) throw new Error('AI_ACCESS_RESPONSE_INVALID')
    const list = new Map<string, AiReportAccess>()
    for (const row of data.items as AiReportAccess[]) {
      if (row && typeof row.organization_id === 'string') list.set(row.organization_id, { ...row, enabled: row.enabled === true, version: Number(row.version) || 0 })
    }
    return list
  },
  async setAiReportAccess(organizationId: string, body: AiReportAccessBody, key: string): Promise<AiReportAccess> {
    if (adminApi.mode === 'demo') {
      const replayKey = `${organizationId}|${key}`
      const replay = demoReplays.get(replayKey) ?? demoSet(organizationId, body)
      demoReplays.set(replayKey, replay)
      return { ...replay }
    }
    return adminApi.mutate<AiReportAccess>(`/organizations/${encodeURIComponent(organizationId)}/ai-report-access`, 'PUT', { ...body }, { idempotencyKey: key })
  },
}

/* ———————— 错误文字：不出现错误码 ———————— */

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const statusOf = (reason: unknown) => (reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) || 0 : 0)

/** 这几种是“状态已经变了”：提示一句并重新读取开通情况。 */
export function accessStale(reason: unknown): boolean {
  return ['SETTING_UNCHANGED', 'VERSION_CONFLICT', 'CONFLICT'].includes(codeOf(reason)) || statusOf(reason) === 409 && !/^IDEMPOTENCY_/.test(codeOf(reason))
}

/** 结果不确定（网络断了、服务端 5xx、上一次还在处理）：用同一个 Idempotency-Key 再点一次。 */
export function accessUncertain(reason: unknown): boolean {
  const code = codeOf(reason), status = statusOf(reason)
  if (code === 'IDEMPOTENCY_REQUEST_IN_PROGRESS') return true
  if (accessStale(reason)) return false
  return status === 0 && !code || status >= 500 || /NETWORK|TIMEOUT|HTTP_5/.test(code)
}

export function accessErrorText(reason: unknown): string {
  const code = codeOf(reason), status = statusOf(reason)
  if (code === 'SETTING_UNCHANGED') return '已经是这个状态了，不用再改。已刷新，请看最新状态。'
  if (code === 'VERSION_CONFLICT') return '这家公司的开通状态刚被别人改过。已刷新，请看最新状态后再改。'
  if (accessStale(reason)) return '现在不能这样操作。已刷新，请看最新状态后再试。'
  if (code === 'IDEMPOTENCY_REQUEST_IN_PROGRESS') return '上一次提交还在处理，请稍后再点一次。'
  if (code === 'IDEMPOTENCY_KEY_REUSED') return '这次提交已失效，请关闭后重新填写。'
  if (status === 401 || /^AUTH_SESSION_/.test(code)) return '登录已过期，请重新登录后再试。'
  if (status === 403 || /FORBIDDEN/.test(code)) return '只有平台超级管理员可以操作。'
  if (status === 404 || code === 'RESOURCE_NOT_FOUND') return '没有找到这家公司，可能已被删除。'
  if (status === 422 || code === 'VALIDATION_FAILED') return '请填写原因（1–200 字）。'
  return '没有连上服务，结果还不确定，请稍后再点一次（不会重复提交）。'
}
