/** 现场探头上报的氮磷钾是探头里的暂存值（按电导率换算或人工写入），不是实测，显示时必须标“参考值”。
 * 名称与后端 screen_fields.REFERENCE_LABELS 一致；化验值和演示数据不走这里。 */
const LABELS: Record<number, string> = { 41307: '氮（参考值）', 41308: '磷（参考值）', 41309: '钾（参考值）' }
export const probeReferenceName = (code: unknown, source: unknown): string | undefined =>
  source === 'DEVICE' ? LABELS[Number(code)] : undefined
