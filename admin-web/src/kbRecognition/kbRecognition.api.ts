// AI 拍照识别：接口与类型（字段名、枚举逐字照 docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md §3、§4）
import { type FarmClient, farmError } from '../api/farm'

export interface KbSpecies { key: string; name: string }
/** 约定 §3.1；入口与按钮以 caps 为准，不从本地权限码推断 */
export interface KbConfig {
  enabled: boolean
  max_images: number
  species: KbSpecies[]
  disclaimer: string
  caps: { create: boolean; review: boolean }
}

export type KbJobState = 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED_BEFORE_ATTEMPT' | 'UNKNOWN' | 'INVALID_RESULT'
export type KbOutcome = 'CANDIDATES' | 'NO_MATCH' | 'UNCLEAR'
export type KbImageKind = 'PHONE_PHOTO' | 'MICROSCOPE' | 'UNKNOWN'
export type KbLikelihood = 'HIGH' | 'MEDIUM' | 'LOW'
export type KbOrigin = 'MINIAPP' | 'ADMIN_WEB'
export type KbReviewerOrigin = 'COMPANY' | 'PLATFORM'
export type KbVerdict = 'CORRECT' | 'WRONG'

export interface KbCandidate {
  species_key: string
  entry_id: string
  name: string
  latin: string | null
  likelihood: KbLikelihood
  likelihood_label: string
  /** 只有详情接口带；列表里没有 */
  reason?: string
  thumb: string | null
  detail_available: boolean
}
export interface KbResult {
  outcome: KbOutcome
  image_kind: KbImageKind
  candidates: KbCandidate[]
  no_match_reason: string | null
  /** 国家规定须报告疫病的黄框文字；只在详情里给，列表里为 null */
  report_notice?: string | null
}
/** 判断里的正确答案；回包里 ENTRY 带 name，NOT_IN_LIBRARY 的 name 在“说对了 + 库里没有”时为 null */
export type KbAnswer =
  | { type: 'ENTRY'; species_key: string; entry_id: string; name?: string }
  | { type: 'NOT_IN_LIBRARY'; name: string | null }
  | { type: 'UNCLEAR' }
export interface KbReview {
  verdict: KbVerdict
  answer: KbAnswer
  reviewer_origin: KbReviewerOrigin
  reviewer_name: string
  reviewed_at: string
}
export interface KbJobImage { index: number; asset_id: string; width: number; height: number }
export interface KbJob {
  job_id: string
  species_key: string
  species_name: string
  unit_id: string | null
  unit_name: string | null
  note: string
  origin: KbOrigin
  state: KbJobState
  state_label: string
  /** 给用户看的一句话；排队/识别中也可能有（自动换后备模型时） */
  message: string
  created_at: string
  finished_at: string | null
  created_by: { name: string; is_me: boolean }
  retry_of: string | null
  images: KbJobImage[]
  result: KbResult | null
  review: KbReview | null
  caps: { retry: boolean; review: boolean }
  /** 只有平台超管能看到 */
  model?: string
}
export interface KbJobPage { items: KbJob[]; next_cursor: string | null }
export interface KbJobFilters {
  scope?: 'mine' | 'all'
  species_key?: string
  state?: KbJobState
  reviewed?: 'yes' | 'no'
  unit_id?: string
  from?: string
  to?: string
  cursor?: string
  limit?: number
}
export interface KbCreateJobBody {
  client_job_id: string
  species_key: string
  asset_ids: string[]
  unit_id?: string
  note?: string
}
/** 提交时 ENTRY 不带 name；NOT_IN_LIBRARY 自填名称 1～60 字 */
export type KbReviewAnswerInput =
  | { type: 'ENTRY'; species_key: string; entry_id: string }
  | { type: 'NOT_IN_LIBRARY'; name: string }
  | { type: 'UNCLEAR' }
export type KbReviewBody =
  | { client_command_id: string; verdict: 'CORRECT'; answer?: KbReviewAnswerInput }
  | { client_command_id: string; verdict: 'WRONG'; answer: KbReviewAnswerInput }

/** QUEUED/RUNNING 之外都是终态（RUNNING→QUEUED 自动换后备模型时仍属等待中） */
export function isKbTerminal(state: KbJobState): boolean { return state !== 'QUEUED' && state !== 'RUNNING' }

export function kbRecognitionApi(client: FarmClient, company: string) {
  const path = (suffix: string) => client.organizationPath(company, suffix)
  const jobPath = (jobId: string, suffix = '') => path('/kb-recognition-jobs/' + encodeURIComponent(jobId) + suffix)
  return {
    config: (signal?: AbortSignal) => client.request<KbConfig>(path('/kb-recognition/config'), 'GET', undefined, signal),
    listJobs(filters: KbJobFilters, signal?: AbortSignal) {
      const query = new URLSearchParams()
      for (const [key, value] of Object.entries(filters)) if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
      const search = query.toString()
      return client.request<KbJobPage>(path('/kb-recognition-jobs' + (search ? '?' + search : '')), 'GET', undefined, signal)
    },
    getJob: (jobId: string, signal?: AbortSignal) => client.request<KbJob>(jobPath(jobId), 'GET', undefined, signal),
    createJob: (body: KbCreateJobBody, signal?: AbortSignal) => client.request<KbJob>(path('/kb-recognition-jobs'), 'POST', body, signal),
    retryJob: (jobId: string, clientJobId: string, signal?: AbortSignal) => client.request<KbJob>(jobPath(jobId, '/retry'), 'POST', { client_job_id: clientJobId }, signal),
    reviewJob: (jobId: string, body: KbReviewBody, signal?: AbortSignal) => client.request<KbJob>(jobPath(jobId, '/reviews'), 'POST', body, signal),
  }
}
export type KbApi = ReturnType<typeof kbRecognitionApi>

const KB_ERROR_TEXT: Record<string, string> = {
  KB_RECOGNITION_DISABLED: 'AI 识别暂未开放。',
  KB_RECOGNITION_SPECIES_INVALID: '所选品种不可用，请重新选择。',
  KB_RECOGNITION_ASSET_INVALID: '照片未通过核对，请清空照片后重新上传。',
  KB_RECOGNITION_NOTE_TOO_LONG: '备注最多 200 字。',
  KB_RECOGNITION_PLATFORM_READONLY: '平台账号只能查看和判断，不能发起或重新识别。',
  KB_RECOGNITION_NOT_REVIEWABLE: '只有已完成的识别才能判断对错。',
  KB_RECOGNITION_ANSWER_INVALID: '正确答案无效，请重新选择。',
  KB_RECOGNITION_UNIT_NOT_FOUND: '这个塘或地块现在看不到了，请重新选择',
  // 同一幂等编号内容不同；调用方须换新的幂等编号
  COMMAND_PAYLOAD_CONFLICT: '这次提交和上一次内容不一致，请重试',
}
/** 识别相关错误翻成中文；未列出的走 farmError */
export function kbErrorMessage(reason: unknown): string {
  const failure = reason && typeof reason === 'object' ? reason as { reasonCode?: unknown; status?: unknown } : {}
  const code = typeof failure.reasonCode === 'string' ? failure.reasonCode : ''
  if (KB_ERROR_TEXT[code]) return KB_ERROR_TEXT[code]
  if (failure.status === 404) return '这条识别记录不存在，或你没有查看权限。'
  return farmError(reason)
}

/** 约定 §5：前 60 秒每 1 秒，之后每 3 秒，满 180 秒返回 null 表示停止 */
export function kbPollDelay(elapsedMs: number): number | null {
  if (elapsedMs >= 180_000) return null
  return elapsedMs < 60_000 ? 1000 : 3000
}

/** 同一内容（key）重试沿用旧幂等编号；内容变了换新号。调用方成功后把 slot.current 置 null */
export function reuseCommandId(slot: { current: { key: string; id: string } | null }, key: string): string {
  if (slot.current && slot.current.key === key) return slot.current.id
  const id = crypto.randomUUID()
  slot.current = { key, id }
  return id
}
