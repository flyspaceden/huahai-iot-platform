// 照片墙和设置里的视角是同一份：同样的搜索、筛选和排序。
import { timeValue, useListView } from '../design'
import type { CameraView } from './api'

export function useViewList(id: string, scope: string, views: CameraView[]) {
  return useListView(views, {
    id, scope, natural: '按相机和预置位', text: view => [view.name],
    filters: {
      ...(new Set(views.map(view => view.camera_id)).size > 1 ? { camera: { all: '全部相机', of: (view: CameraView) => `${view.camera_no}号相机` } } : {}),
      purpose: { all: '全部', label: '拍什么', kind: 'chips', of: view => view.purpose, options: [{ value: 'PANORAMA', label: '全景' }, { value: 'TREE', label: '样本树' }] },
    },
    sorts: { name: { label: '名称', of: view => view.name }, latest: { label: '最近拍摄', of: view => timeValue(view.latest?.captured_at), first: 'desc' } },
  })
}
