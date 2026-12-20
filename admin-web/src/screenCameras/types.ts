// 大屏（公司大屏、保险公司大屏）共用的相机照片面板读取的数据；只给视角名、编号、拍照时间、图片编号，不含相机地址和型号。

export interface ScreenCameraView {
  view_id: string
  camera_no: number
  preset_no: number | null
  name: string
  /** 在用：视角启用且相机没拆；不在用的只在还有照片时才返回。 */
  active: boolean
  latest: { photo_id: string; captured_at: string; asset_id: string; thumb_asset_id: string | null } | null
}

export interface ScreenCameraPhoto {
  photo_id: string
  captured_at: string
  kind: 'DAY_ROUND' | 'INTRUSION'
  asset_id: string
  thumb_asset_id: string | null
}

/** 面板不自己发请求：公司大屏、保险公司大屏各自注入读取方式。 */
export interface ScreenCameraSource {
  views(unitId: string, signal: AbortSignal): Promise<ScreenCameraView[]>
  photos(unitId: string, viewId: string, before: string | null, signal: AbortSignal): Promise<{ items: ScreenCameraPhoto[]; next_before: string | null }>
  /** 返回 blob: URL，面板负责 revoke。 */
  image(unitId: string, assetId: string, signal: AbortSignal): Promise<string>
}
