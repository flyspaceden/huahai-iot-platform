// 地块摄像头分区：接口形状、读写请求和照片地址的取用与释放。
import { useCallback } from 'react'
import { farmError, farmPrefix, releaseFarmMediaUrl, type FarmClient } from '../api/farm'
import { retryWhenLimited, useQueuedMedia, type MediaLoad, type MediaState } from '../api/queuedMedia'
import { ReadQueue } from '../api/readQueue'
import { shortDateTime } from '../timeText'

export type CameraKind = 'BULLET' | 'PTZ'
export type Camera = { camera_id: string; slot_no: number; kind: CameraKind; model: string | null; lan_address: string; status: 'ACTIVE' | 'REMOVED'; version: number; last_photo_at: string | null; offline: boolean }
/** capture_minutes、ai_minutes 是当天第几分钟（8:15 = 495）。 */
export type Schedule = { capture_minutes: number[]; ai_minutes: number[]; night_start: string; night_end: string; version: number; /** 每天日出、日落各拍一次；旧后端没有这两项。 */ at_sunrise?: boolean; at_sunset?: boolean }
export type RoundState = 'WAITING' | 'COMPLETE' | 'PARTIAL' | 'NOT_RECEIVED'
export type Round = { scheduled_at: string; ai_round: boolean; expected: number; received: number; state: RoundState; missing: { camera_no: number | null; preset_no: number | null; reason: string | null }[] }
export type CameraBox = { gateway_id: string; name: string; auth_status: string; schedule: Schedule | null; cameras: Camera[]; rounds_today: Round[]; /** 程序支不支持非整点时间和“马上拍一次”；没有编辑权限时为 null。 */ times?: { online: boolean; supported: boolean } | null; /** 今天日出、日落是第几分钟；基地没填位置时为 null；旧后端没有这一项。 */ sun?: { sunrise: number; sunset: number } | null; /** 今天一共拍哪些时刻：手动的加日出日落。 */ day_minutes?: number[] | null }
/** 能不能在后台调这台球机：READY 能调；OFFLINE 盒子离线；UNSUPPORTED 盒子程序不支持；OCCUPIED 别人在调。停用视角、枪机为 null。 */
export type PtzAdjust = 'READY' | 'OFFLINE' | 'UNSUPPORTED' | 'OCCUPIED'
export type CameraView = {
  view_id: string; camera_id: string; camera_no: number; preset_no: number | null; purpose: 'PANORAMA' | 'TREE'; sample_tree_id: string | null; name: string; active: boolean; latest: { photo_id: string; captured_at: string; asset_id: string; thumb_asset_id: string | null } | null
  ptz_adjust: PtzAdjust | null; ptz_occupied_by: string | null; adjusted_at: string | null
}
export type SampleTree = { tree_id: string; code: string; name: string; note: string | null; location_asset_id: string | null; status: 'ACTIVE' | 'INACTIVE'; version: number }
export type CameraSection = { unit: { unit_id: string; name: string; station_id: string }; can_edit: boolean; boxes: CameraBox[]; views: CameraView[]; sample_trees: SampleTree[]; /** 公司负责人才为真；旧后端没有这一项。 */ can_view_evidence?: boolean }
export type CameraPhoto = { photo_id: string; view_id: string; captured_at: string; kind: 'DAY_ROUND' | 'INTRUSION'; asset_id: string; thumb_asset_id: string | null; /** 不在 AI 轮次里的照片为 null；旧后端没有这一项。 */ ai?: PhotoAi | null }

export type Phenology = 'FLUSH' | 'PANICLE' | 'EARLY_BLOOM' | 'FULL_BLOOM' | 'PETAL_FALL' | 'FRUIT_SET' | 'YOUNG_FRUIT' | 'GREEN_FRUIT' | 'COLORING' | 'POST_HARVEST' | 'UNKNOWN'
export type Amount = 'NONE' | 'FEW' | 'MEDIUM' | 'MANY'
export type Finding = { level: 'NONE' | 'SUSPECTED' | 'OBVIOUS'; where: string }
/** AI 看一张照片的结论；照片不能用时其余各项为 null。 */
export type AiResult = {
  usable: boolean; unusable_reason: 'BACKLIGHT' | 'FOG' | 'RAINDROP' | 'BLOCKED' | 'DARK' | null; phenology: Phenology | null; flower: Amount | null; fruit: Amount | null
  leaf_drop: Finding | null; dieback: Finding | null; fruit_drop: Finding | null; wind_damage: Finding | null; diseases: { entry_id: string; name: string }[]; summary: string | null
}
/** SCREEN 初筛；REVIEW 复核；SPOT 抽查。 */
export type AiRole = 'SCREEN' | 'REVIEW' | 'SPOT'
export type AiPass = { role: AiRole; status: 'SUCCEEDED' | 'INVALID_RESULT' | 'FAILED' | 'NOT_RUN'; error_code: string | null; model: string | null; created_at: string; result: AiResult | null }
/** final：取哪一步的结论。review：该复核还没做是 WAITING，超过 7 天不会再做是 MISSED。 */
export type PhotoAi = { state: 'WAITING' | 'DONE' | 'NOT_RUN' | 'FAILED'; reason: string | null; final: AiRole | null; review: 'WAITING' | 'MISSED' | null; passes: AiPass[] }

/** 当天说得最多的结论；并列时 values 有几个。total：当天有结论的树（或全景视角）数。 */
export type SeasonVote<T> = { values: T[]; count: number; total: number }
export type SeasonDay = { day: string; basis: 'TREE' | 'PANORAMA'; phenology: SeasonVote<Phenology> | null; flower: SeasonVote<Amount> | null; fruit: SeasonVote<Amount> | null }
export type SeasonTree = { tree_id: string; code: string; name: string; days: { day: string; phenology: Phenology | null; flower: Amount | null; fruit: Amount | null; photo_id: string }[] }
export type CameraSeason = { from: string; to: string; current: SeasonDay | null; field: SeasonDay[]; trees: SeasonTree[] }

export type EvidenceDay = { day: string; photo_count: number; judgment_count: number; digest: string; sealed_at: string }
export type EvidenceCheck = { day: string; state: 'MATCH' | 'CHANGED' | 'CHAIN_BROKEN' | 'NOT_SEALED'; digest: string | null; recomputed: string | null; broken_day: string | null; photo_count: number | null; judgment_count: number | null; sealed_at: string | null; bad_files: number }
export type PtzPosition = { pan_deg: number | null; tilt_deg: number | null; zoom: number | null }
/** 存预置位加出来的视角版本：谁、什么时候调的，调整前后的位置（调整前找不到时为 null）。
 *  view_ids：这次调整管到的版本（它自己加上之后改名、改用途加的版本）。 */
export type PhotoAdjustment = { view_id: string; view_ids?: string[]; adjusted_at: string; adjusted_by: string; position: PtzPosition; before: PtzPosition | null }
export type PtzAction = 'GOTO' | 'STEP' | 'SAVE' | 'END'
export type PtzDirection = 'LEFT' | 'RIGHT' | 'UP' | 'DOWN' | 'ZOOM_IN' | 'ZOOM_OUT'
export type PtzStep = 'SMALL' | 'LARGE'
/** 只有 STEP 带方向和步子，其余为 null。 */
export type PtzBody = { camera_id: string; preset_no: number; action: PtzAction; direction: PtzDirection | null; step: PtzStep | null }
export type PtzCommand = {
  request_id: string; action: PtzAction; status: 'PENDING' | 'RESERVED' | 'SENT' | 'OK' | 'FAILED' | 'EXPIRED'; error_code: string | null
  position: PtzPosition | null; preview: { asset_id: string; captured_at: string } | null; expires_at: string
}

export type CameraWrite = { method: 'POST' | 'PUT'; path: string; body: Record<string, unknown> }
/** 一块地的摄像头请求；写入的操作编号由调用方给，重试时才能沿用。 */
export type CameraApi = ReturnType<typeof cameraApi>
export function cameraApi(client: FarmClient, company: string, unitId: string) {
  const path = (value: string) => client.organizationPath(company, `/units/${encodeURIComponent(unitId)}${value}`)
  return {
    client, company,
    section: (signal?: AbortSignal) => client.request<CameraSection>(path('/cameras'), 'GET', undefined, signal),
    photos: (view: CameraView, before: string | null, limit: number, signal?: AbortSignal) => {
      const query = new URLSearchParams({ camera_id: view.camera_id, limit: String(limit) })
      if (view.preset_no != null) query.set('preset_no', String(view.preset_no))
      if (before) query.set('before', before)
      return client.request<{ items: CameraPhoto[]; next_before: string | null; adjustments?: PhotoAdjustment[] }>(path('/camera-photos?' + query), 'GET', undefined, signal)
    },
    season: (days: number, signal?: AbortSignal) => client.request<CameraSeason>(path(`/camera-season?days=${days}`), 'GET', undefined, signal),
    /** 每天的存证摘要是全公司的，不按地块分；before 为空时从最新的一天读起。 */
    evidence: (before: string | null, limit: number, signal?: AbortSignal) => {
      const query = new URLSearchParams({ limit: String(limit) })
      if (before) query.set('before', before)
      return client.request<{ items: EvidenceDay[]; next_before: string | null }>(client.organizationPath(company, '/camera-evidence?' + query), 'GET', undefined, signal)
    },
    evidenceCheck: (day: string) => client.request<EvidenceCheck>(client.organizationPath(company, `/camera-evidence/${encodeURIComponent(day)}`)),
    /** 给球机下一条指令；指令编号就是 client_command_id，网络失败时用同一个编号重发。 */
    ptz: (body: PtzBody, commandId: string) => client.request<PtzCommand>(path('/camera-ptz'), 'POST', { client_command_id: commandId, ...body }),
    ptzGet: (requestId: string, signal?: AbortSignal) => client.request<PtzCommand>(path(`/camera-ptz/${encodeURIComponent(requestId)}`), 'GET', undefined, signal),
    write: ({ method, path: value, body }: CameraWrite, commandId: string) => client.request<unknown>(path(value), method, { client_command_id: commandId, ...body }),
  }
}

/** 选好的照片连同上传编号一起留着：上传到一半失败，再点保存会接着原来那次上传。 */
export type PickedPhoto = { file: File; client_asset_id: string; complete_command_id: string }
export async function uploadTreePhoto({ client, company }: CameraApi, { file, client_asset_id, complete_command_id }: PickedPhoto): Promise<string> {
  const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()))).map(byte => byte.toString(16).padStart(2, '0')).join('')
  const base = client.organizationPath(company, '/media')
  const ticket = await client.request<{ asset_id: string; upload_url: string; upload_state: string }>(base + '/upload-tickets', 'POST', { client_asset_id, purpose: 'SAMPLE_TREE_PHOTO', content_type: file.type, byte_size: file.size, sha256 })
  if (!ticket.upload_url.startsWith(farmPrefix + base + '/')) throw new Error('上传凭证不属于当前公司。')
  if (ticket.upload_state !== 'VERIFIED') await client.upload(ticket.upload_url.slice(farmPrefix.length), file)
  await client.request(`${base}/${ticket.asset_id}/complete`, 'POST', { client_command_id: complete_command_id, sha256 })
  return ticket.asset_id
}

const ERROR_TEXT = new Map([
  ['VERSION_CONFLICT', '已被别人改过，请刷新。'],
  ['CAMERA_SLOT_TAKEN', '这台盒子上已经有这个编号的相机。'],
  ['SAMPLE_TREE_CODE_TAKEN', '这个编号已经用过，请换一个。'],
  ['CAMERA_VIEW_TAKEN', '这个预置位在拍别的地块，你没有那块地的权限。'],
  ['CAMERA_REMOVED', '这台相机已经删除，请刷新。'],
  ['CAMERA_VIEW_PRESET_INVALID', '枪机不填预置位，球机要填。'],
  ['CAMERA_VIEW_TREE_INVALID', '请选择这块地在用的样本树。'],
  ['SAMPLE_TREE_PHOTO_INVALID', '照片没有传好，请重新选择。'],
  // 拍照时间、马上拍一次
  ['CAMERA_TIMES_NOT_SUPPORTED', '盒子程序还不支持，请先升级盒子'],
  ['CAMERA_CAPTURE_BOX_OFFLINE', '盒子不在线，请检查盒子电源和网络'],
  ['CAMERA_CAPTURE_TOO_SOON', '刚拍过，3 分钟后再试'],
  ['CAMERA_CAPTURE_NO_VIEW', '这台盒子还没有视角，请先添加'],
  // 调球机：下指令时被拒（文字同后端）
  ['CAMERA_PTZ_NOT_PTZ', '只有球机能调整方向'],
  ['CAMERA_PTZ_CAMERA_INVALID', '请选择在用的球机'],
  ['CAMERA_PTZ_VIEW_INVALID', '这个预置位没有对着这块地的在用视角'],
  ['CAMERA_PTZ_BOX_OFFLINE', '盒子不在线，请检查盒子电源和网络'],
  ['CAMERA_PTZ_NOT_SUPPORTED', '盒子程序还不支持后台调整，请先升级盒子'],
  ['CAMERA_PTZ_OCCUPIED', '别人正在调这台球机，请稍后再试'],
  ['CAMERA_PTZ_BUSY', '盒子正在执行上一条指令，请稍后再试'],
  // 调球机：盒子回报失败
  ['BUSY_ROUND', '正在拍照，过几分钟再试'],
  ['RELAY_POWERED', '这台球机平时断电，暂不能在后台调整'],
  ['CAMERA_UNREACHABLE', '连不上球机，请检查网线和电源'],
  ['CAMERA_AUTH_FAILED', '球机用户名或密码不对，请在盒子上重新设置'],
  ['PTZ_REJECTED', '球机没有执行这一步'],
  // 调球机：指令没送到盒子
  ['CAMERA_PTZ_DISPATCH_FAILED', '指令没发出去，请稍后再试'],
  ['DEVICE_NOT_ADMITTED', '盒子接入凭据失效，请联系管理员'],
  ['UNKNOWN_CAMERA', '盒子上没有这台相机，请刷新'],
  ['SNAPSHOT_FAILED', '球机转好了，但预览图没拍成'],
])
/** 盒子回报失败的原因；认不出的码按“没有执行”。 */
export const ptzFailText = (code: string | null) => (code && ERROR_TEXT.get(code)) || '球机没有执行这一步'
export function cameraError(reason: unknown) {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  return ERROR_TEXT.get(code) ?? farmError(reason)
}

/** 服务器明确拒绝（有原因码的 4xx）；断网、超时、5xx、网关错误都不算，可能已经存好。 */
export function isRejected(reason: unknown) {
  if (!reason || typeof reason !== 'object' || !('status' in reason) || !('reasonCode' in reason)) return false
  const status = Number(reason.status)
  return status >= 400 && status < 500 && ![408, 429].includes(status) && !/HTTP_\d/.test(String(reason.reasonCode))
}

export type { MediaState }
/** 中继按来源限速且所有客户共用额度：全页面同时最多取 4 张。 */
export const cameraMediaQueue = new ReadQueue(4)
/** 取图；被限速（429）时等一会儿再试。 */
const fetchMedia = ({ client, company }: CameraApi, assetId: string, signal: AbortSignal) =>
  retryWhenLimited(() => client.mediaUrl(company, assetId, 'VIEW', signal), signal)
/** 取这张图的函数，换公司、地块或照片时才变。 */
export const useCameraMediaLoad = (api: CameraApi, assetId: string) => useCallback<MediaLoad>(signal => fetchMedia(api, assetId, signal), [api, assetId])
/** 排队取一张私有照片的临时地址；换照片或卸载时离开队伍、中止请求并释放地址。first：大图插到最前；ready=false：先不取。 */
export function useMedia(api: CameraApi, assetId: string, first = false, ready = true): MediaState {
  return useQueuedMedia(useCameraMediaLoad(api, assetId), cameraMediaQueue, releaseFarmMediaUrl, first, ready)
}

export const KIND_LABEL: Record<CameraKind, string> = { BULLET: '枪机', PTZ: '球机' }
/** “12-11 09:00”（基地当地时间）。 */
export const minuteText = (value: string) => shortDateTime(value).replace(/(\d{2}:\d{2}):\d{2}$/, '$1')
/** 当天第几分钟 → “08:15”。 */
export const timeOfDay = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`
/** 盒子里还在用的相机，按编号排。 */
export const activeCameras = (box: CameraBox) => box.cameras.filter(camera => camera.status === 'ACTIVE').sort((a, b) => a.slot_no - b.slot_no)
