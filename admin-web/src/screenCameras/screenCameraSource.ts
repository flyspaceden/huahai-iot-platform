// 公司大屏读地块相机照片：走 /screens/{基地}/ponds/{地块}/… 三条只读接口。调用方用 useMemo 固定，换基地才换。
import { AdminRequestError, request, requestScreenCameraBlob } from '../api/http'
import { retryWhenLimited } from '../api/queuedMedia'
import type { ScreenCameraPhoto, ScreenCameraSource, ScreenCameraView } from './types'

const invalid = () => new AdminRequestError('ADMIN_RESPONSE_INVALID')

/** slug：大屏路由里的基地（同塘口目录、快照用的那个）。 */
export function screenCameraSource(slug: string): ScreenCameraSource {
  const unitPath = (unitId: string) => '/screens/' + encodeURIComponent(slug) + '/ponds/' + encodeURIComponent(unitId)
  return {
    async views(unitId, signal) {
      const data = await request<{ views?: unknown }>(unitPath(unitId) + '/cameras', { signal })
      if (!Array.isArray(data?.views)) throw invalid()
      return data.views as ScreenCameraView[]
    },
    async photos(unitId, viewId, before, signal) {
      const query = new URLSearchParams({ limit: '12' })
      if (before) query.set('before', before)
      const data = await request<{ items?: unknown; next_before?: unknown }>(unitPath(unitId) + '/cameras/' + encodeURIComponent(viewId) + '/photos?' + query, { signal })
      if (!Array.isArray(data?.items) || !(data.next_before === null || typeof data.next_before === 'string')) throw invalid()
      return { items: data.items as ScreenCameraPhoto[], next_before: data.next_before }
    },
    async image(unitId, assetId, signal) {
      // 被限速（429）时等一会儿再试；面板负责 revoke 返回的地址
      const { blob, headers } = await retryWhenLimited(() => requestScreenCameraBlob(unitPath(unitId) + '/camera-assets/' + encodeURIComponent(assetId), signal), signal)
      if (headers.get('X-Asset-Id') !== assetId) throw invalid()
      return URL.createObjectURL(blob)
    },
  }
}
