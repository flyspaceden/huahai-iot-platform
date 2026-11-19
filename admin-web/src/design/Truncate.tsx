import { cx } from './cx'

export interface TruncateProps {
  /** 要显示的文字；null/undefined 显示为空。 */
  text: string | number | null | undefined
  /** 最多显示几行，默认 1 行。 */
  lines?: 1 | 2
  className?: string
}

/**
 * 超长省略：放不下时以“…”结尾，鼠标悬停（title）可看到全文。
 * 标签、按钮、表头、状态标签、名称类单元格都用它。
 */
export function Truncate({ text, lines = 1, className }: TruncateProps) {
  const value = text == null ? '' : String(text)
  return <span className={cx('ds-truncate', lines === 2 && 'ds-truncate--2', className)} title={value || undefined}>{value}</span>
}
