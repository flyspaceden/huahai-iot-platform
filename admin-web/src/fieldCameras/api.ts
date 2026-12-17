// 地块摄像头分区：接口形状、读写请求和照片地址的取用与释放。
import { useEffect, useState } from 'react'
import { farmError, farmPrefix, releaseFarmMediaUrl, type FarmClient } from '../api/farm'
import { ReadQueue } from '../api/readQueue'
import { shortDateTime } from '../timeText'

export type CameraKind = 'BULLET' | 'PTZ'
export type Camera = { camera_id: string; slot_no: number; kind: CameraKind; model: string | null; lan_address: string; status: 'ACTIVE' | 'REMOVED'; version: number; last_photo_at: string | null; offline: boolean }
export type Schedule = { capture_hours: number[]; ai_hours: number[]; night_start: string; night_end: string; version: number }
export type RoundState = 'WAITING' | 'COMPLETE' | 'PARTIAL' | 'NOT_RECEIVED'
export type Round = { scheduled_at: string; ai_round: boolean; expected: number; received: number; state: RoundState; missing: { camera_no: number | null; preset_no: number | null; reason: string | null }[] }
export type CameraBox = { gateway_id: string; name: string; auth_status: string; schedule: Schedule | null; cameras: Camera[]; rounds_today: Round[] }
export type CameraView = { view_id: string; camera_id: string; camera_no: number; preset_no: number | null; purpose: 'PANORAMA' | 'TREE'; sample_tree_id: string | null; name: string; active: boolean; latest: { photo_id: string; captured_at: string; asset_id: string; thumb_asset_id: string | null } | null }
export type SampleTree = { tree_id: string; code: string; name: string; note: string | null; location_asset_id: string | null; status: 'ACTIVE' | 'INACTIVE'; version: number }
export type CameraSection = { unit: { unit_id: string; name: string; station_id: string }; can_edit: boolean; boxes: CameraBox[]; views: CameraView[]; sample_trees: SampleTree[] }
export type CameraPhoto = { photo_id: string; captured_at: string; kind: 'DAY_ROUND' | 'INTRUSION'; asset_id: string; thumb_asset_id: string | null }

export type CameraWrite = { method: 'POST' | 'PUT'; path: string; body: Record<string, unknown> }
/** 一块地的摄像头请求；写入的操作编号由调用方给，重试时才能沿用。 */
export type CameraApi = ReturnType<typeof cameraApi>
export function cameraApi(client: FarmClient, company: string, unitId: string) {
  const path = (value: string) => client.organizationPath(company, `/units/${encodeURIComponent(unitId)}${value}`)
  return {
    client, company,
    section: (signal?: AbortSignal) => client.request<CameraSection>(path('/cameras'), 'GET', undefined, signal),
    photos: (view: CameraView, before: string | null, signal?: AbortSignal) => {
      const query = new URLSearchParams({ camera_id: view.camera_id, limit: '12' })
      if (view.preset_no != null) query.set('preset_no', String(view.preset_no))
      if (before) query.set('before', before)
      return client.request<{ items: CameraPhoto[]; next_before: string | null }>(path('/camera-photos?' + query), 'GET', undefined, signal)
    },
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
  ['CAMERA_REMOVED', '这台相机已经拆除，请刷新。'],
  ['CAMERA_VIEW_PRESET_INVALID', '枪机不填预置位，球机要填。'],
  ['CAMERA_VIEW_TREE_INVALID', '请选择这块地在用的样本树。'],
  ['SAMPLE_TREE_PHOTO_INVALID', '照片没有传好，请重新选择。'],
])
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

export type MediaState = { status: 'loading' } | { status: 'ready'; url: string } | { status: 'error' }
/** 中继按来源限速且所有客户共用额度：全页面同时最多取 4 张。 */
const mediaQueue = new ReadQueue(4)
const RETRY_WAITS = [1000, 3000]
const wait = (ms: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  const cancel = () => { clearTimeout(timer); reject(signal.reason) }
  const timer = setTimeout(() => { signal.removeEventListener('abort', cancel); resolve() }, ms)
  signal.addEventListener('abort', cancel, { once: true })
})
/** 取图；被限速（429）时占着名额等一会儿再试，别的图也跟着慢下来。 */
async function fetchMedia({ client, company }: CameraApi, assetId: string, signal: AbortSignal): Promise<string> {
  for (let attempt = 0; ; attempt++) {
    try { return await client.mediaUrl(company, assetId, 'VIEW', signal) } catch (reason) {
      const limited = !!reason && typeof reason === 'object' && 'status' in reason && reason.status === 429
      if (signal.aborted || !limited || attempt >= RETRY_WAITS.length) throw reason
      await wait(RETRY_WAITS[attempt], signal)
    }
  }
}
/** 排队取一张私有照片的临时地址；换照片或卸载时离开队伍、中止请求并释放地址。first：大图插到最前；ready=false：先不取。 */
export function useMedia(api: CameraApi, assetId: string, first = false, ready = true): MediaState {
  const [state, setState] = useState<MediaState>({ status: 'loading' })
  useEffect(() => {
    if (!ready) return
    const abort = new AbortController()
    let owned = ''
    setState({ status: 'loading' })
    mediaQueue.run(() => fetchMedia(api, assetId, abort.signal), abort.signal, first).then(url => {
      if (abort.signal.aborted) { releaseFarmMediaUrl(url); return }
      owned = url
      setState({ status: 'ready', url })
    }, () => { if (!abort.signal.aborted) setState({ status: 'error' }) })
    return () => { abort.abort(); releaseFarmMediaUrl(owned) }
  }, [api, assetId, first, ready])
  return state
}

export const KIND_LABEL: Record<CameraKind, string> = { BULLET: '枪机', PTZ: '球机' }
/** “12-11 09:00”（基地当地时间）。 */
export const minuteText = (value: string) => shortDateTime(value).replace(/(\d{2}:\d{2}):\d{2}$/, '$1')
/** 盒子里还在用的相机，按编号排。 */
export const activeCameras = (box: CameraBox) => box.cameras.filter(camera => camera.status === 'ACTIVE').sort((a, b) => a.slot_no - b.slot_no)
