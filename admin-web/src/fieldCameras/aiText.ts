// AI 看照片的各个码对应的中文（约定 B），以及结论来源、整季变化、存证核对的文字。
import type { AiPass, AiResult, Amount, EvidenceCheck, Finding, Phenology, PhotoAi } from './api'

export const PHENOLOGY_LABEL: Record<Phenology, string> = {
  FLUSH: '抽梢', PANICLE: '花穗抽出', EARLY_BLOOM: '初花', FULL_BLOOM: '盛花', PETAL_FALL: '谢花', FRUIT_SET: '坐果',
  YOUNG_FRUIT: '幼果', GREEN_FRUIT: '青果', COLORING: '转色成熟', POST_HARVEST: '采后', UNKNOWN: '看不出',
}
/** 从少到多，也是阶梯线从下到上的顺序。 */
export const AMOUNTS: Amount[] = ['NONE', 'FEW', 'MEDIUM', 'MANY']
export const AMOUNT_LABEL: Record<Amount, string> = { NONE: '无', FEW: '少', MEDIUM: '中', MANY: '多' }
const UNUSABLE_LABEL: Record<NonNullable<AiResult['unusable_reason']>, string> = { BACKLIGHT: '逆光', FOG: '起雾', RAINDROP: '雨滴', BLOCKED: '遮挡', DARK: '太暗' }
const LEVEL_LABEL: Record<Finding['level'], string> = { NONE: '没有', SUSPECTED: '疑似', OBVIOUS: '明显' }
const FINDINGS = [['leaf_drop', '大面积落叶'], ['dieback', '枯梢'], ['fruit_drop', '落果'], ['wind_damage', '风害']] as const
const NOT_RUN_LABEL = new Map([
  ['CAMERA_AI_QUOTA_EXHAUSTED', '本周额度已用完'],
  ['CAMERA_AI_NOT_ENTITLED', '未开通'],
  ['CAMERA_AI_EXPIRED', '已到期'],
  ['CAMERA_AI_CROP_MISSING', '地块没有登记作物'],
  ['CAMERA_AI_CROP_UNSUPPORTED', '这种作物还不支持'],
  ['CAMERA_AI_PHOTO_INVALID', '照片文件对不上'],
])
/** 没有原因、或认不出的原因，只写前半句。 */
const withReason = (text: string, code: string | null) => { const reason = code && NOT_RUN_LABEL.get(code); return reason ? `${text}：${reason}` : text }

/** 标题右边的一句：结论是哪一步给的；没有结论时写为什么没有。 */
export function aiSource(ai: PhotoAi): string {
  if (ai.state === 'WAITING') return '等待分析'
  const second = ai.passes.find(pass => pass.role !== 'SCREEN')
  // 初筛没成、复核又被拒（例如没额度）：写出复核没做的原因
  if (ai.state === 'FAILED') return second?.status === 'NOT_RUN' ? withReason('没分析成，没有复核', second.error_code) : '没分析成'
  if (ai.state === 'NOT_RUN') return withReason('未分析', ai.reason)
  if (ai.final === 'REVIEW') return '已复核'
  if (ai.final === 'SPOT') return '已复核（抽查）'
  // 只有初筛的结论：该复核却没有时要说清楚，不能看着像复核过
  if (ai.review === 'WAITING') return '只经初筛，等待复核'
  if (ai.review === 'MISSED') return '只经初筛，没有复核'
  if (!second) return '只经初筛'
  return second.status === 'NOT_RUN' ? withReason('只经初筛，没有复核', second.error_code) : '只经初筛，没有复核：没分析成'
}
export const passTitle = (pass: AiPass) => [pass.role === 'SCREEN' ? '初筛' : '复核', pass.model].filter(Boolean).join(' · ')

/** 一步结论的各行：[名称, 内容]。 */
export function resultRows(result: AiResult): [string, string][] {
  if (!result.usable) return [['照片不能用', result.unusable_reason ? UNUSABLE_LABEL[result.unusable_reason] : '看不出']]
  const found = FINDINGS.flatMap(([key, label]) => {
    const item = result[key]
    return item && item.level !== 'NONE' ? [`${label} ${LEVEL_LABEL[item.level]}${item.where ? `（${item.where}）` : ''}`] : []
  })
  return [
    ['物候期', PHENOLOGY_LABEL[result.phenology ?? 'UNKNOWN']],
    // 不在花期时没有花量，不写这一行
    ...(result.flower ? [['花量', AMOUNT_LABEL[result.flower]] as [string, string]] : []),
    ['挂果', result.fruit ? AMOUNT_LABEL[result.fruit] : '看不出'],
    // 看不清叶片时模型也是留空，所以只能说“没看出”，不能说“没有”
    ['异常', found.join('、') || '没看出'],
    ['可能的病害', result.diseases.map(item => item.name).join('、') || '没看出'],
  ]
}

/** 核对结果，每种不对各一句；空数组表示返回的内容认不出来，不能当成对得上。 */
export function checkLines({ day, state, broken_day, bad_files }: EvidenceCheck): string[] {
  if (!['MATCH', 'CHANGED', 'CHAIN_BROKEN', 'NOT_SEALED'].includes(state) || !Number.isInteger(bad_files)) return []
  const lines = [
    ...(state === 'NOT_SEALED' ? ['这天还没有摘要'] : []),
    ...(state === 'CHANGED' ? ['对不上：这天的记录被改过'] : []),
    ...(state === 'CHAIN_BROKEN' ? [broken_day && broken_day > day ? `对不上：从 ${broken_day} 起接不上` : '对不上：和前一天接不上'] : []),
    ...(bad_files > 0 ? [`对不上：${bad_files} 张照片文件被换过或不见了`] : []),
  ]
  return lines.length ? lines : ['对得上']
}
