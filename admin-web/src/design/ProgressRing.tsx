import { cx } from './cx'

export interface ProgressRingProps {
  /** 已完成数量。 */
  value: number
  /** 总数；为 0 时圆环为空。 */
  total: number
  /** sm 40px（类别卡片）/ lg 72px（总览）。 */
  size?: 'sm' | 'lg'
  /** 环中间显示“3/8”还是“38%”。 */
  display?: 'ratio' | 'percent'
  /** 读屏用的完整说明，例如“生产决定已开 3 / 6 项”。 */
  label: string
  className?: string
}

const geometry = { sm: { box: 40, r: 16, stroke: 4 }, lg: { box: 72, r: 30, stroke: 6 } } as const

/** 进度环：底环 + 强调色弧线，中间等宽数字；弧线变化有 ≤200ms 过渡（减少动态效果时关闭）。 */
export function ProgressRing({ value, total, size = 'sm', display = 'ratio', label, className }: ProgressRingProps) {
  const { box, r, stroke } = geometry[size]
  const c = 2 * Math.PI * r
  const fraction = total > 0 ? Math.min(1, Math.max(0, value / total)) : 0
  const text = display === 'percent' ? `${Math.round(fraction * 100)}%` : `${value}/${total}`
  return (
    <span className={cx('ds-ring', `ds-ring--${size}`, className)} role="img" aria-label={label} title={label}>
      <svg width={box} height={box} viewBox={`0 0 ${box} ${box}`} aria-hidden="true">
        <circle className="ds-ring__track" cx={box / 2} cy={box / 2} r={r} fill="none" strokeWidth={stroke} />
        <circle className="ds-ring__bar" cx={box / 2} cy={box / 2} r={r} fill="none" strokeWidth={stroke} strokeLinecap="round"
          strokeDasharray={`${(fraction * c).toFixed(1)} ${c.toFixed(1)}`} transform={`rotate(-90 ${box / 2} ${box / 2})`} />
      </svg>
      <span className="ds-ring__text" aria-hidden="true">{text}</span>
    </span>
  )
}
