// 单次只读试读（诊断读）：核对盒子已生效配置 → 发起 → 每 2 秒查一次结果 → 成功时按模板解出数值。
// 加探头里的“检查连接”（SensorReadProbe）和设备中心“查看为什么没数据”共用这一套，不另写协议。
// 试读只读一次寄存器：不改探头地址、不改采集配置、不开始正式采集。
import { uiError } from './uiError'

export type DiagnosticBlock = { block_id: string; function: number; start: number; count: number }
export type DiagnosticState = { request_id: string; status: string; raw_frame_hex: string | null; error_code: string | null; observed_at_ms: number | null }
export type DiagnosticConfig = { desired_revision: number; reported_revision: number | null; payload: string | null }
type Api = {
  read: <T>(path: string) => Promise<T>
  mutate: <T>(path: string, method: 'POST', payload: Record<string, unknown>) => Promise<T>
}

/** 轮询间隔与次数：与原“检查连接”一致（约 96 秒；服务端约 1.5 分钟（90 秒）后把没人接的请求记为过期）。 */
export const DIAGNOSTIC_POLL_MS = 2000
export const DIAGNOSTIC_POLL_ATTEMPTS = 48
/** 要能等到服务端把没人接的请求记为过期（约 1.5 分钟，即 90 秒）时用：最多约 132 秒、留足余量；拿到“过期”结论后立即停（实际约 92 秒）。 */
export const DIAGNOSTIC_POLL_UNTIL_EXPIRED = 66

const gatewayPath = (gatewayId: string) => `/gateways/${encodeURIComponent(gatewayId)}`

/**
 * 盒子当前配置能不能试读：
 * - empty：盒子还没有任何采集配置（目标版本 0，新盒子第一次加探头前就是这样）；
 * - unsynced：有配置但盒子还没应用（目标版本与盒子回报的不一致，或没有内容）；
 * - ready：已应用，带上已生效配置里的总线。
 */
export type ConfigReadiness =
  | { kind: 'empty' }
  | { kind: 'unsynced'; desired: number; reported: number | null }
  | { kind: 'ready'; buses: string[] }
export function configReadiness(config: DiagnosticConfig): ConfigReadiness {
  if (!(config.desired_revision >= 1)) return { kind: 'empty' }
  if (config.reported_revision !== config.desired_revision || !config.payload) return { kind: 'unsynced', desired: config.desired_revision, reported: config.reported_revision }
  const body = JSON.parse(config.payload) as { buses?: Array<{ bus_id?: string }> }
  return { kind: 'ready', buses: (body.buses ?? []).map(bus => bus.bus_id).filter((id): id is string => typeof id === 'string' && !!id) }
}

export function readDiagnosticConfig(api: Api, gatewayId: string) {
  return api.read<DiagnosticConfig>(`${gatewayPath(gatewayId)}/configuration`)
}

/** 选一个能试读的读取块：功能码 03/04、寄存器数 1–16（单次试读上限）。 */
export function diagnosticBlock(blocks: DiagnosticBlock[] | undefined): DiagnosticBlock | undefined {
  return (blocks ?? []).find(block => [3, 4].includes(block.function) && Number.isInteger(block.start) && Number.isInteger(block.count) && block.count >= 1 && block.count <= 16)
}

export type DiagnosticRun =
  | { kind: 'done'; state: DiagnosticState }
  /** 轮询次数用完仍没有结果 */
  | { kind: 'waiting'; requestId: string }
  /** 调用方已换了请求（表单变化、离开页面），本次结果作废 */
  | { kind: 'stale' }

/** 发起一次试读并等结果；current() 返回 false 时立即停止（旧结果不再回写）。 */
export async function runDiagnosticRead(api: Api, gatewayId: string, request: { busId: string; address: number; block: DiagnosticBlock }, options: { current: () => boolean; onSubmitted?: () => void; attempts?: number }): Promise<DiagnosticRun> {
  const { busId, address, block } = request
  const requested = await api.mutate<DiagnosticState>(`${gatewayPath(gatewayId)}/diagnostic-reads`, 'POST',
    { request_id: crypto.randomUUID(), bus_id: busId, address, function: block.function, start: block.start, count: block.count })
  if (!options.current()) return { kind: 'stale' }
  options.onSubmitted?.()
  for (let attempt = 0; attempt < (options.attempts ?? DIAGNOSTIC_POLL_ATTEMPTS); attempt++) {
    if (!options.current()) return { kind: 'stale' }
    await new Promise(resolve => window.setTimeout(resolve, DIAGNOSTIC_POLL_MS))
    if (!options.current()) return { kind: 'stale' }
    const state = await api.read<DiagnosticState>(`${gatewayPath(gatewayId)}/diagnostic-reads/${encodeURIComponent(requested.request_id)}`)
    if (!options.current()) return { kind: 'stale' }
    if (['OK', 'FAILED', 'EXPIRED'].includes(state.status)) return { kind: 'done', state }
  }
  return { kind: 'waiting', requestId: requested.request_id }
}

/** 按模板把这次回复解成读数（服务端解码，与正式采集同一规则）。 */
export async function previewDiagnostic<C>(api: Api, gatewayId: string, requestId: string, blockId: string, candidate: C) {
  const decoded = await api.mutate<{ values: Record<string, number> }>(
    `${gatewayPath(gatewayId)}/diagnostic-reads/${encodeURIComponent(requestId)}/preview`, 'POST', { block_id: blockId, candidate: candidate as unknown as Record<string, unknown> })
  return decoded.values
}

/** 同一台盒子同一时间只能有一个试读（服务端限制）：别的检查还在进行时给的提示 */
export const BOX_BUSY_HINT = '这台盒子正在检查另一只探头，稍等片刻'
const reasonCode = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : ''
/** 发起试读被服务端拒绝时：盒子还没应用配置 → 'unsynced'；其他返回可读说明。 */
export function diagnosticRequestError(reason: unknown): { kind: 'unsynced' } | { kind: 'busy'; text: string } | { kind: 'message'; text: string } {
  const code = reasonCode(reason)
  if (code === 'DIAGNOSTIC_DEVICE_NOT_READY') return { kind: 'unsynced' }
  if (code === 'DIAGNOSTIC_ALREADY_PENDING') return { kind: 'busy', text: BOX_BUSY_HINT }
  if (code === 'DIAGNOSTIC_BUS_INVALID') return { kind: 'message', text: '盒子当前生效的配置里没有这条 485 总线，请到“传感器采集配置”核对。' }
  if (/^DIAGNOSTIC_CONTROL_/.test(code)) return { kind: 'message', text: '服务器上的试读服务暂时不可用，请稍后再试或联系管理员。' }
  return { kind: 'message', text: uiError(reason, '试读请求未完成，请核对盒子状态。') }
}
