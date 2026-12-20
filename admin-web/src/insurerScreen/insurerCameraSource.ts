// 保险公司大屏读地块相机照片：视角和照片列表走 /insurer/units/{地块}/cameras…；图片走现有的换凭据 → 下载（同“报告和检测资料”）。
// 调用方用 useMemo 按 api 固定（换预览的保险公司才换）。
import { AdminRequestError } from '../api/http'
import { retryWhenLimited } from '../api/queuedMedia'
import type { ScreenCameraPhoto, ScreenCameraSource, ScreenCameraView } from '../screenCameras/types'
import type { InsurerScreenApi } from './insurerScreen.api'

const invalid = () => new AdminRequestError('ADMIN_RESPONSE_INVALID')

export function insurerCameraSource(api: InsurerScreenApi): ScreenCameraSource {
  return {
    async views(unitId, signal) {
      const data = await api.cameras(unitId, signal)
      if (!Array.isArray(data?.views)) throw invalid()
      return data.views as ScreenCameraView[]
    },
    async photos(unitId, viewId, before, signal) {
      const data = await api.cameraPhotos(unitId, viewId, before, signal)
      if (!Array.isArray(data?.items) || !(data.next_before === null || typeof data.next_before === 'string')) throw invalid()
      return { items: data.items as ScreenCameraPhoto[], next_before: data.next_before }
    },
    async image(unitId, assetId, signal) {
      // 换凭据或下载被限速（429）时等一会儿再从换凭据重来（凭据只有 120 秒）；面板负责 revoke 返回的地址
      const blob = await retryWhenLimited(() => api.cameraImage(unitId, assetId, signal), signal)
      return URL.createObjectURL(blob)
    },
  }
}
