/*
 * 清透数据设计底子：后台页面统一从这里引用基础组件。
 * 本文件不引入任何 CSS：tokens.css → 现有样式 → base.css → components.css 只在 main.tsx 中按此顺序引入，
 * 并且排在 `import App` 之前。若在这里引入 CSS，页面一旦 import './design'，Vite 会把 components.css
 * 排到 styles.css 前面，styles.css 中较重的全局规则就会盖过组件样式（design.test.tsx 会检查）。
 */

export { cx, type Tone } from './cx'
export { Truncate, type TruncateProps } from './Truncate'
export { Button, IconButton, type ButtonProps, type ButtonSize, type ButtonVariant, type IconButtonProps } from './Button'
export {
  FormRow, TextField, NumberField, Select, Textarea, Checkbox, Switch,
  type FieldLayout, type FormRowProps, type TextFieldProps, type NumberFieldProps, type SelectProps, type SelectOption, type TextareaProps, type CheckboxProps, type SwitchProps,
} from './Field'
export { Table, type TableColumn, type TableProps, type TableState } from './Table'
export { Pagination, PAGE_SIZES, type PaginationProps } from './Pagination'
export { ListBar, ListFrame, ListPager, type ListBarProps, type ListFrameProps, type ListPagerProps } from './ListBar'
export {
  useListView, useListState, forgetListPlaces, compareValues, optionsByName, timeRange, timeValue, chinaDay,
  type FilterSpec, type ListFilter, type ListModel, type ListOption, type ListSort, type ListSpec, type ListState, type ListView, type SortDir, type SortSpec, type SortValue,
} from './useListView'
export { useServerList, type ServerList, type ServerListSpec, type ServerPage, type ServerQuery } from './useServerList'
export { Pill, type PillProps } from './Pill'
export { ProgressRing, type ProgressRingProps } from './ProgressRing'
export { Card, KPI, KPIGrid, type CardProps, type KPIProps } from './Card'
export { PageHeader, type PageHeaderProps } from './PageHeader'
export { Toolbar, type ToolbarProps } from './Toolbar'
export { Tabs, Segmented, tabPanelProps, type TabItem, type TabsProps, type SegmentedOption, type SegmentedProps } from './Tabs'
export { Drawer, type DrawerProps } from './Drawer'
export { Dialog, type DialogProps } from './Dialog'
export { EmptyState, Loading, ErrorState, type EmptyStateProps, type LoadingProps, type ErrorStateProps } from './EmptyState'
export { ToastProvider, useToast, type ToastApi, type ToastOptions } from './Toast'
