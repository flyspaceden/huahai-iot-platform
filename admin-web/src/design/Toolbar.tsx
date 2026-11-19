import type { ReactNode } from 'react'
import { cx } from './cx'

export interface ToolbarProps {
  children: ReactNode
  /** 靠右的一组（例如“导出”“新增”），放不下时换行。 */
  end?: ReactNode
  /** 读屏用的分组名称，例如“筛选条件”。 */
  label?: string
  className?: string
}

/** 筛选/操作条：子项自动换行，字段每项 200–320px，手机上每项占满一行。 */
export function Toolbar({ children, end, label, className }: ToolbarProps) {
  return (
    <div className={cx('ds-toolbar', className)} role={label ? 'group' : undefined} aria-label={label}>
      {children}
      {end != null && end !== false && <div className="ds-toolbar__end">{end}</div>}
    </div>
  )
}
