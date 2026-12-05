// 测试夹具：内容取接口约定 §3.1、§4 原样示例（假编号、假姓名）
import type { KbConfig, KbJob } from './kbRecognition.api'

export function kbConfig(patch: Partial<KbConfig> = {}): KbConfig {
  return {
    enabled: true,
    max_images: 3,
    species: [
      { key: 'fish', name: '鱼类' }, { key: 'tilapia', name: '罗非鱼' },
      { key: 'lychee', name: '荔枝' }, { key: 'longan', name: '龙眼' },
      { key: 'cherry_tomato', name: '圣女果' }, { key: 'agarwood', name: '沉香' },
    ],
    disclaimer: 'AI 识别结果仅供参考，请结合现场检查确认',
    caps: { create: true, review: false },
    ...patch,
  }
}

export function kbJob(patch: Partial<KbJob> = {}): KbJob {
  return {
    job_id: '30000000-0000-4000-8000-000000000001',
    species_key: 'fish', species_name: '鱼类',
    unit_id: null, unit_name: null,
    note: '',
    origin: 'MINIAPP',
    state: 'SUCCEEDED',
    state_label: '已完成',
    message: '',
    created_at: '2026-12-05T08:00:00Z', finished_at: '2026-12-05T08:00:07Z',
    created_by: { name: '张三', is_me: true },
    retry_of: null,
    images: [{ index: 1, asset_id: '30000000-0000-4000-8000-0000000000a1', width: 3000, height: 4000 }],
    result: {
      outcome: 'CANDIDATES',
      image_kind: 'MICROSCOPE',
      candidates: [{
        species_key: 'fish', entry_id: 'ich', name: '小瓜虫', latin: 'Ichthyophthirius multifiliis',
        likelihood: 'HIGH', likelihood_label: '可能性较高',
        reason: '圆形虫体，可见马蹄形大核',
        thumb: 'ich-1-thumb.webp',
        detail_available: true,
      }],
      no_match_reason: null,
    },
    review: {
      verdict: 'WRONG',
      answer: { type: 'ENTRY', species_key: 'fish', entry_id: 'trichodina', name: '车轮虫' },
      reviewer_origin: 'COMPANY', reviewer_name: '李四', reviewed_at: '2026-12-05T09:00:00Z',
    },
    caps: { retry: true, review: true },
    ...patch,
  }
}
