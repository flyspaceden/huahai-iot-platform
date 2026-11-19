import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import postcss from 'postcss'
import { useRef, useState } from 'react'
import {
  Button, Card, Checkbox, Dialog, Drawer, IconButton, KPI, NumberField, PageHeader, Pill, Segmented, Select, Switch, Table, Tabs, TextField, ToastProvider, Toolbar, Truncate, useToast,
  type TableColumn,
} from './index'

const LONG = '永兴基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）溶解氧持续偏低'

const tokensCss = readFileSync('src/design/tokens.css', 'utf8')
const baseCss = readFileSync('src/design/base.css', 'utf8')
const componentsCss = readFileSync('src/design/components.css', 'utf8')

interface PondRow { id: string; name: string; oxygen: number; status: string }
const rows: PondRow[] = [
  { id: 'p1', name: LONG, oxygen: 2.8, status: '严重' },
  { id: 'p2', name: '2 号塘', oxygen: 5.4, status: '正常' },
]
const columns: TableColumn<PondRow>[] = [
  { key: 'name', title: '塘名称（含基地与批次的完整说明）', minWidth: 220, truncate: true },
  { key: 'oxygen', title: '溶氧 mg/L', width: 110, align: 'right' },
  { key: 'status', title: '状态', width: 96, render: row => <Pill tone={row.status === '严重' ? 'crit' : 'ok'}>{row.status}</Pill> },
]

function injectCss(css: string) {
  const style = document.createElement('style')
  style.textContent = css
  document.head.append(style)
}

/** 从 tokens.css 读出 :root 中的十六进制颜色（解析一层 var() 引用）。 */
function tokenColors(): Record<string, string> {
  const values: Record<string, string> = {}
  postcss.parse(tokensCss).walkRules(':root', rule => rule.walkDecls(decl => { values[decl.prop] = decl.value }))
  for (const [name, value] of Object.entries(values)) {
    const ref = /^var\((--[\w-]+)\)$/.exec(value)
    if (ref) values[name] = values[ref[1]]
  }
  return values
}

/** WCAG 2.x 对比度。 */
function contrast(foreground: string, background: string): number {
  const luminance = (hex: string) => {
    const channels = hex.replace('#', '').match(/../g)!.map(part => parseInt(part, 16) / 255)
    const [r, g, b] = channels.map(c => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const [light, dark] = [luminance(foreground), luminance(background)].sort((a, b) => b - a)
  return (light + 0.05) / (dark + 0.05)
}

afterEach(() => {
  document.head.querySelectorAll('style').forEach(style => style.remove())
  vi.useRealTimers()
})

describe('文字规则', () => {
  it('long text truncates with title', () => {
    render(<>
      <Truncate text={LONG} />
      <Pill tone="warn">{LONG}</Pill>
      <Button>{LONG}</Button>
      <TextField label={LONG} />
      <Table columns={columns} rows={rows} rowKey="id" />
    </>)
    const truncated = screen.getAllByTitle(LONG)
    // Truncate 本身、Pill、按钮文字、字段标签、表格名称单元格 —— 每处都有 title 全文
    expect(truncated.length).toBeGreaterThanOrEqual(5)
    expect(truncated[0]).toHaveClass('ds-truncate')
    expect(truncated[0]).toHaveTextContent(LONG)
    const cell = screen.getAllByRole('cell')[0]
    expect(within(cell).getByTitle(LONG)).toHaveClass('ds-truncate')
    expect(screen.getByRole('columnheader', { name: '塘名称（含基地与批次的完整说明）' }).querySelector('.ds-truncate')).toHaveAttribute('title', '塘名称（含基地与批次的完整说明）')
    // 字段标签省略后仍能通过标签找到输入框
    expect(screen.getByLabelText(LONG)).toHaveClass('ds-control')
  })

  it('two-line truncate keeps full text in title', () => {
    render(<Truncate text={LONG} lines={2} />)
    expect(screen.getByTitle(LONG)).toHaveClass('ds-truncate', 'ds-truncate--2')
  })

  it('truncate css keeps text on one line with ellipsis', () => {
    injectCss(componentsCss)
    render(<Truncate text={LONG} />)
    const style = getComputedStyle(screen.getByTitle(LONG))
    expect(style.whiteSpace).toBe('nowrap')
    expect(style.textOverflow).toBe('ellipsis')
    expect(style.overflow).toBe('hidden')
    expect(style.minWidth).toBe('0')
  })
})

describe('Table', () => {
  it('table wraps in scroll container', () => {
    injectCss(componentsCss)
    render(<Table columns={columns} rows={rows} rowKey="id" caption="塘列表" />)
    const table = screen.getByRole('table', { name: '塘列表' })
    const wrap = table.parentElement!
    expect(wrap).toHaveClass('ds-table-wrap')
    expect(wrap).toHaveAttribute('role', 'region')
    expect(getComputedStyle(wrap).overflow).toBe('auto')
    expect(getComputedStyle(table).tableLayout).toBe('fixed')
    // 最小宽度 = 220 + 110 + 96：容器更窄时表格在框内滚动，而不是挤压列或撑破页面
    expect(table.style.minWidth).toBe('426px')
    const cols = table.querySelectorAll('col')
    expect(cols[1]).toHaveStyle({ width: '110px' })
  })

  it('numeric columns are right aligned with tabular digits', () => {
    injectCss(componentsCss)
    render(<Table columns={columns} rows={rows} rowKey="id" />)
    const oxygen = screen.getByRole('cell', { name: '2.8' })
    expect(oxygen).toHaveClass('ds-cell--right')
    expect(getComputedStyle(oxygen).textAlign).toBe('right')
    expect(getComputedStyle(oxygen).whiteSpace).toBe('nowrap')
    expect(screen.getByRole('columnheader', { name: '溶氧 mg/L' })).toHaveClass('ds-cell--right')
  })

  it('table shows empty/error states', () => {
    const retry = vi.fn()
    const { rerender } = render(<Table columns={columns} rows={[]} rowKey="id" emptyText="还没有提醒项" />)
    expect(screen.getByText('还没有提醒项')).toBeInTheDocument()
    expect(screen.getAllByRole('columnheader')).toHaveLength(3)
    expect(screen.getByRole('cell')).toHaveAttribute('colspan', '3')

    rerender(<Table columns={columns} rows={rows} rowKey="id" state="error" errorText="网络中断" onRetry={retry} />)
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('网络中断')
    expect(screen.queryByText('2 号塘')).not.toBeInTheDocument()
    fireEvent.click(within(alert).getByRole('button', { name: '重试' }))
    expect(retry).toHaveBeenCalledTimes(1)

    rerender(<Table columns={columns} rows={[]} rowKey="id" state="loading" />)
    expect(screen.getByRole('status')).toHaveTextContent('正在加载')
    expect(screen.getByRole('table')).toHaveAttribute('aria-busy', 'true')
    expect(screen.getAllByRole('columnheader')).toHaveLength(3)
  })

  it('row click works by mouse and keyboard but not from inner buttons', () => {
    const onRow = vi.fn()
    const onInner = vi.fn()
    const withButton: TableColumn<PondRow>[] = [...columns, { key: 'op', title: '操作', width: 96, render: () => <Button size="sm" onClick={onInner}>处理</Button> }]
    render(<Table columns={withButton} rows={rows} rowKey="id" onRowClick={onRow} rowTone={row => (row.status === '严重' ? 'crit' : undefined)} />)
    const firstRow = screen.getAllByRole('row')[1]
    expect(firstRow).toHaveAttribute('data-tone', 'crit')
    fireEvent.click(within(firstRow).getByText('2.8'))
    expect(onRow).toHaveBeenCalledWith(rows[0], 0)
    fireEvent.keyDown(screen.getAllByRole('row')[2], { key: 'Enter' })
    expect(onRow).toHaveBeenLastCalledWith(rows[1], 1)
    fireEvent.click(within(firstRow).getByRole('button', { name: '处理' }))
    expect(onInner).toHaveBeenCalledTimes(1)
    expect(onRow).toHaveBeenCalledTimes(2)
  })
})

describe('Table 与弹层、键盘', () => {
  it('clicks inside a dialog opened from a cell do not trigger the row click', () => {
    const onRow = vi.fn()
    function ClaimCell() {
      const [open, setOpen] = useState(false)
      return <>
        <Button size="sm" onClick={() => setOpen(true)}>我来处理</Button>
        <Dialog open={open} onClose={() => setOpen(false)} title="确认认领" footer={<Button onClick={() => setOpen(false)}>取消</Button>}>认领后由你负责处理。</Dialog>
      </>
    }
    const withDialog: TableColumn<PondRow>[] = [...columns, { key: 'op', title: '操作', width: 112, render: () => <ClaimCell /> }]
    render(<Table columns={withDialog} rows={rows.slice(0, 1)} rowKey="id" onRowClick={onRow} />)
    fireEvent.click(screen.getByRole('button', { name: '我来处理' }))
    const dialog = screen.getByRole('dialog', { name: '确认认领' })
    fireEvent.click(within(dialog).getByText('认领后由你负责处理。'))
    fireEvent.keyDown(within(dialog).getByRole('button', { name: '取消' }), { key: 'Enter' })
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onRow).not.toHaveBeenCalled()
  })

  it('table wrapper is a tab stop only when it scrolls horizontally', () => {
    const { unmount } = render(<Table columns={columns} rows={rows} rowKey="id" />)
    const wrap = document.querySelector('.ds-table-wrap')!
    expect(wrap).not.toHaveAttribute('tabindex')
    expect(wrap).not.toHaveAttribute('role')
    unmount()
    const scrollWidth = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(900)
    const clientWidth = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(375)
    render(<Table columns={columns} rows={rows} rowKey="id" caption="塘列表" />)
    expect(screen.getByRole('region', { name: '塘列表' })).toHaveAttribute('tabindex', '0')
    scrollWidth.mockRestore()
    clientWidth.mockRestore()
  })
})

describe('Button', () => {
  it('button loading disables', () => {
    const onClick = vi.fn()
    render(<Button variant="primary" loading onClick={onClick}>保存提醒设置</Button>)
    const button = screen.getByRole('button', { name: '保存提醒设置' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).toHaveAttribute('type', 'button')
    fireEvent.click(button)
    expect(onClick).not.toHaveBeenCalled()
  })

  it('icon button exposes its label', () => {
    render(<IconButton label="刷新读数" icon="↻" />)
    expect(screen.getByRole('button', { name: '刷新读数' })).toHaveAttribute('title', '刷新读数')
  })
})

describe('表单', () => {
  it('labels, hints and errors are tied to the control', () => {
    render(<>
      <TextField label="塘名称" hint="最多 40 个字" error="不能为空" />
      <NumberField label="预警下限" unit="mg/L" defaultValue="4" />
    </>)
    const name = screen.getByLabelText('塘名称')
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveAccessibleDescription('最多 40 个字 不能为空')
    const number = screen.getByLabelText('预警下限')
    expect(number).toHaveAttribute('inputmode', 'decimal')
    expect(number).toHaveAccessibleDescription('mg/L')
  })

  it('select shows the selected option in title', () => {
    const options = [{ value: 'a', label: '永兴基地' }, { value: 'b', label: LONG }]
    render(<Select label="基地" options={options} placeholder="请选择基地" />)
    const select = screen.getByLabelText('基地')
    expect(select).toHaveAttribute('title', '请选择基地')
    fireEvent.change(select, { target: { value: 'b' } })
    expect(select).toHaveAttribute('title', LONG)
  })

  it('switch toggles from its label and reports state', () => {
    function Harness() {
      const [on, setOn] = useState(false)
      return <Switch label="溶氧提醒" checked={on} onChange={setOn} />
    }
    render(<Harness />)
    const toggle = screen.getByRole('switch', { name: '溶氧提醒' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByText('溶氧提醒'))
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('checkbox long label wraps instead of truncating, box aligned to first line', () => {
    const long = '我已核对本次申请的全部内容、关联对象、影响范围以及审批责任人，并确认此操作无法撤销'.repeat(3)
    const { container } = render(<Checkbox label={long} />)
    const label = container.querySelector('.ds-check__label') as HTMLElement
    expect(label.textContent).toBe(long)
    expect(container.querySelector('.ds-truncate')).toBeNull()
    expect(label.hasAttribute('title')).toBe(false)
    // 样式契约：换行、可断长词、复选框顶对齐
    const css = readFileSync('src/design/components.css', 'utf8')
    const rule = (selector: string) => css.slice(css.indexOf(selector), css.indexOf('}', css.indexOf(selector)))
    expect(rule('.ds-check .ds-check__label')).toMatch(/white-space:\s*normal/)
    expect(rule('.ds-check .ds-check__label')).toMatch(/overflow-wrap:\s*anywhere/)
    expect(rule('.ds-check {')).toMatch(/align-items:\s*flex-start/)
  })

  it('checkbox label is clickable', () => {
    render(<Checkbox label="同时发短信" />)
    const box = screen.getByRole('checkbox', { name: '同时发短信' })
    fireEvent.click(screen.getByText('同时发短信'))
    expect(box).toBeChecked()
  })
})

describe('表单：说明编号合并', () => {
  it('a caller aria-describedby is kept and merged with the field hint / unit / error', () => {
    render(<>
      <p id="outer-note">保存会覆盖别人的修改</p>
      <TextField label="名称" hint="最多 20 字" error="不能为空" aria-describedby="outer-note" />
      <NumberField label="溶解氧" unit="mg/L" aria-describedby="outer-note" />
      <Select label="塘" options={[{ value: 'a', label: '1号塘' }]} hint="只列有权限的塘" aria-describedby="outer-note" />
      <Checkbox label="同时生成报修工单" hint="设备预警默认勾选" aria-describedby="outer-note" />
      <Switch label="开启" checked={false} onChange={() => {}} aria-describedby="outer-note outer-note" />
    </>)
    expect(screen.getByLabelText(/^名称/)).toHaveAccessibleDescription('保存会覆盖别人的修改 最多 20 字 不能为空')
    expect(screen.getByLabelText(/^溶解氧/)).toHaveAccessibleDescription('保存会覆盖别人的修改 mg/L')
    expect(screen.getByLabelText(/^塘/)).toHaveAccessibleDescription('保存会覆盖别人的修改 只列有权限的塘')
    expect(screen.getByLabelText('同时生成报修工单')).toHaveAccessibleDescription('保存会覆盖别人的修改 设备预警默认勾选')
    expect(screen.getByRole('switch', { name: '开启' })).toHaveAttribute('aria-describedby', 'outer-note')
  })
})

describe('Tabs / Segmented', () => {
  it('segmented marks active', () => {
    function Harness() {
      const [value, setValue] = useState('24h')
      return <Segmented label="时间范围" value={value} onChange={setValue} options={[{ value: '24h', label: '24 小时' }, { value: '7d', label: '7 天' }, { value: '30d', label: '30 天' }]} />
    }
    render(<Harness />)
    const group = screen.getByRole('radiogroup', { name: '时间范围' })
    const day = within(group).getByRole('radio', { name: '24 小时' })
    expect(day).toHaveAttribute('aria-checked', 'true')
    expect(day).toHaveClass('is-active')
    fireEvent.click(within(group).getByRole('radio', { name: '7 天' }))
    expect(within(group).getByRole('radio', { name: '7 天' })).toHaveAttribute('aria-checked', 'true')
    expect(day).toHaveAttribute('aria-checked', 'false')
    expect(day).not.toHaveClass('is-active')
    fireEvent.keyDown(within(group).getByRole('radio', { name: '7 天' }), { key: 'ArrowRight' })
    expect(within(group).getByRole('radio', { name: '30 天' })).toHaveAttribute('aria-checked', 'true')
    expect(within(group).getByRole('radio', { name: '30 天' })).toHaveFocus()
  })

  it('tabs select by click and arrow keys, skipping disabled', () => {
    function Harness() {
      const [value, setValue] = useState('open')
      return <Tabs label="预警分类" value={value} onChange={setValue} items={[{ key: 'open', label: '进行中', count: 3 }, { key: 'muted', label: '已静默', disabled: true }, { key: 'closed', label: '已恢复' }]} />
    }
    render(<Harness />)
    const open = screen.getByRole('tab', { name: '进行中 3' })
    expect(open).toHaveAttribute('aria-selected', 'true')
    expect(open).toHaveAttribute('tabindex', '0')
    fireEvent.keyDown(open, { key: 'ArrowRight' })
    expect(screen.getByRole('tab', { name: '已恢复' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: '已静默' })).toHaveAttribute('aria-selected', 'false')
  })
})

describe('Drawer / Dialog', () => {
  it('drawer is a modal dialog, closes on Escape and returns focus', () => {
    function Harness() {
      const [open, setOpen] = useState(false)
      const field = useRef<HTMLInputElement>(null)
      return <>
        <Button onClick={() => setOpen(true)}>查看塘详情</Button>
        <Drawer open={open} onClose={() => setOpen(false)} title={LONG} description="最近 24 小时读数" initialFocus={field} footer={<Button onClick={() => setOpen(false)}>完成</Button>}>
          <input ref={field} aria-label="备注" />
        </Drawer>
      </>
    }
    render(<Harness />)
    const opener = screen.getByRole('button', { name: '查看塘详情' })
    opener.focus()
    fireEvent.click(opener)
    const dialog = screen.getByRole('dialog', { name: LONG })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAccessibleDescription('最近 24 小时读数')
    expect(screen.getByLabelText('备注')).toHaveFocus()
    expect(document.body.style.overflow).toBe('hidden')
    fireEvent.keyDown(screen.getByLabelText('备注'), { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(opener).toHaveFocus()
    expect(document.body.style.overflow).toBe('')
  })

  it('tab key cycles inside the drawer', () => {
    render(<Drawer open onClose={() => {}} title="详情" footer={<Button>完成</Button>}><p>内容</p></Drawer>)
    const close = screen.getByRole('button', { name: '关闭' })
    const done = screen.getByRole('button', { name: '完成' })
    expect(done).toHaveFocus()
    fireEvent.keyDown(done, { key: 'Tab' })
    expect(close).toHaveFocus()
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(done).toHaveFocus()
  })

  it('table label names the <table> without turning the wrapper into a second region; caption keeps the region', () => {
    const { unmount } = render(<section aria-label="公司成员"><Table columns={columns} rows={rows} rowKey="id" label="公司成员" /></section>)
    expect(screen.getByRole('table', { name: '公司成员' })).toBeInTheDocument()
    expect(screen.getAllByRole('region', { name: '公司成员' })).toHaveLength(1)
    expect(document.querySelector('.ds-table-wrap')).not.toHaveAttribute('role')
    expect(document.querySelector('caption')).toBeNull()
    unmount()
    render(<Table columns={columns} rows={rows} rowKey="id" caption="塘列表" />)
    expect(screen.getByRole('region', { name: '塘列表' })).toBeInTheDocument()
    expect(screen.getByRole('table', { name: '塘列表' })).toBeInTheDocument()
  })

  it('tabs report a click on the already selected tab through onReselect only', () => {
    const onChange = vi.fn(), onReselect = vi.fn()
    render(<Tabs label="分区" value="a" onChange={onChange} onReselect={onReselect} items={[{ key: 'a', label: '甲' }, { key: 'b', label: '乙' }]} />)
    fireEvent.click(screen.getByRole('tab', { name: '甲' }))
    expect(onReselect).toHaveBeenCalledWith('a')
    expect(onChange).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('tab', { name: '乙' }))
    expect(onChange).toHaveBeenCalledWith('b')
    expect(onReselect).toHaveBeenCalledTimes(1)
  })

  it('closeDisabled blocks the close button, Esc and scrim on drawer and dialog, then re-enables', () => {
    for (const Overlay of [Drawer, Dialog]) {
      const onClose = vi.fn()
      const { rerender, unmount } = render(<Overlay open closeDisabled onClose={onClose} title="提交中" closeLabel="关闭编辑"><TextField label="原因" /></Overlay>)
      const close = screen.getByRole('button', { name: '关闭编辑' })
      expect(close).toBeDisabled()
      fireEvent.click(close)
      fireEvent.keyDown(screen.getByLabelText('原因'), { key: 'Escape' })
      fireEvent.click(document.querySelector('.ds-scrim')!)
      expect(onClose).not.toHaveBeenCalled()
      expect(screen.getByRole('dialog', { name: '提交中' })).toBeVisible()
      rerender(<Overlay open onClose={onClose} title="提交中" closeLabel="关闭编辑"><TextField label="原因" /></Overlay>)
      expect(screen.getByRole('button', { name: '关闭编辑' })).toBeEnabled()
      fireEvent.keyDown(screen.getByLabelText('原因'), { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
      fireEvent.click(document.querySelector('.ds-scrim')!)
      expect(onClose).toHaveBeenCalledTimes(2)
      unmount()
    }
  })

  it('Esc still closes the top layer when focus left the panel (e.g. after a scrim click), and pressing the scrim keeps focus inside', () => {
    const outer = vi.fn(), inner = vi.fn()
    const { rerender } = render(<>
      <Drawer open onClose={outer} title="外层" closeOnScrim={false}><TextField label="外层备注" /></Drawer>
      <Dialog open onClose={inner} title="内层" closeOnScrim={false}><TextField label="内层备注" /></Dialog>
    </>)
    // 按下遮罩：默认行为被阻止，焦点不会离开面板
    const scrims = document.querySelectorAll('.ds-scrim')
    expect(fireEvent.mouseDown(scrims[scrims.length - 1])).toBe(false)
    // 焦点被移到弹层外（body）：Esc 只关最上层
    ;(document.activeElement as HTMLElement | null)?.blur()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(inner).toHaveBeenCalledTimes(1)
    expect(outer).not.toHaveBeenCalled()
    rerender(<Drawer open onClose={outer} title="外层" closeOnScrim={false}><TextField label="外层备注" /></Drawer>)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(outer).toHaveBeenCalledTimes(1)
    expect(inner).toHaveBeenCalledTimes(1)
  })

  it('Esc inside the panel closes only once (the document fallback does not double-fire)', () => {
    const onClose = vi.fn()
    render(<Dialog open onClose={onClose} title="说明"><TextField label="备注" /></Dialog>)
    fireEvent.keyDown(screen.getByLabelText('备注'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('when the opener disappeared while open, focus returns to the main content instead of body', () => {
    function Harness() {
      const [open, setOpen] = useState(false)
      const [claimed, setClaimed] = useState(false)
      return <main id="main" tabIndex={-1}>
        {!claimed && <Button onClick={() => setOpen(true)}>我来处理</Button>}
        <Drawer open={open} onClose={() => setOpen(false)} title="处理"><Button onClick={() => setClaimed(true)}>认领</Button></Drawer>
      </main>
    }
    render(<Harness />)
    const opener = screen.getByRole('button', { name: '我来处理' })
    opener.focus()
    fireEvent.click(opener)
    fireEvent.click(screen.getByRole('button', { name: '认领' }))
    expect(screen.queryByRole('button', { name: '我来处理' })).not.toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('button', { name: '认领' }), { key: 'Escape' })
    expect(screen.getByRole('main')).toHaveFocus()
  })

  it('alert dialog ignores scrim clicks, normal dialog closes', () => {
    const onClose = vi.fn()
    const { rerender } = render(<Dialog open role="alertdialog" onClose={onClose} title="删除提醒项？" footer={<Button variant="danger">删除</Button>}>删除后不再提醒。</Dialog>)
    expect(screen.getByRole('alertdialog', { name: '删除提醒项？' })).toHaveAttribute('aria-modal', 'true')
    fireEvent.click(document.querySelector('.ds-scrim')!)
    expect(onClose).not.toHaveBeenCalled()
    rerender(<Dialog open onClose={onClose} title="说明">内容</Dialog>)
    fireEvent.click(document.querySelector('.ds-scrim')!)
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

describe('Toast', () => {
  it('announces messages and dismisses them automatically', () => {
    vi.useFakeTimers()
    function Trigger() {
      const toast = useToast()
      return <>
        <Button onClick={() => toast.show({ message: '已保存提醒设置', tone: 'ok' })}>保存</Button>
        <Button onClick={() => toast.show({ message: '短信通道不可用', tone: 'crit', duration: 0 })}>失败</Button>
      </>
    }
    render(<ToastProvider><Trigger /></ToastProvider>)
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    fireEvent.click(screen.getByRole('button', { name: '失败' }))
    expect(screen.getByRole('status')).toHaveTextContent('已保存提醒设置')
    expect(screen.getByRole('alert')).toHaveTextContent('短信通道不可用')
    act(() => { vi.advanceTimersByTime(4100) })
    expect(screen.queryByText('已保存提醒设置')).not.toBeInTheDocument()
    expect(screen.getByText('短信通道不可用')).toBeInTheDocument()
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: '关闭提示' }))
    expect(screen.queryByText('短信通道不可用')).not.toBeInTheDocument()
  })

  it('hovering or focusing a toast pauses its auto-dismiss; leaving resumes with the remaining time', () => {
    vi.useFakeTimers()
    function Trigger() {
      const toast = useToast()
      return <Button onClick={() => toast.show({ message: '已保存提醒设置', tone: 'ok' })}>保存</Button>
    }
    render(<ToastProvider><Trigger /></ToastProvider>)
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    const toast = screen.getByText('已保存提醒设置').closest('.ds-toast') as HTMLElement
    act(() => { vi.advanceTimersByTime(3000) })
    fireEvent.mouseEnter(toast)
    act(() => { vi.advanceTimersByTime(10_000) })
    expect(screen.getByText('已保存提醒设置')).toBeInTheDocument()
    fireEvent.mouseLeave(toast)
    act(() => { vi.advanceTimersByTime(900) })
    expect(screen.getByText('已保存提醒设置')).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(200) })
    expect(screen.queryByText('已保存提醒设置')).not.toBeInTheDocument()
    // 键盘焦点同样暂停
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    const again = screen.getByText('已保存提醒设置').closest('.ds-toast') as HTMLElement
    fireEvent.focus(within(again).getByRole('button', { name: '关闭提示' }))
    act(() => { vi.advanceTimersByTime(10_000) })
    expect(screen.getByText('已保存提醒设置')).toBeInTheDocument()
  })

  it('over the limit, the oldest normal toast is dropped before any critical one', () => {
    function Trigger() {
      const toast = useToast()
      return <>
        <Button onClick={() => toast.show({ message: '短信通道不可用', tone: 'crit', duration: 0 })}>严重</Button>
        <Button onClick={() => { for (const n of [1, 2, 3]) toast.show({ message: `普通${n}`, tone: 'ok', duration: 0 }) }}>普通</Button>
      </>
    }
    render(<ToastProvider max={3}><Trigger /></ToastProvider>)
    fireEvent.click(screen.getByRole('button', { name: '严重' }))
    fireEvent.click(screen.getByRole('button', { name: '普通' }))
    expect(screen.getByText('短信通道不可用')).toBeInTheDocument()
    expect(screen.queryByText('普通1')).not.toBeInTheDocument()
    expect(screen.getByText('普通2')).toBeInTheDocument()
    expect(screen.getByText('普通3')).toBeInTheDocument()
  })

  it('useToast outside provider fails loudly', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    function Bad() { useToast(); return null }
    expect(() => render(<Bad />)).toThrow('ToastProvider')
    spy.mockRestore()
  })
})

describe('版面组件', () => {
  it('page header, toolbar, card and KPI render their slots', () => {
    render(<>
      <PageHeader title="提醒设置" description="为每个塘设置提醒项" actions={<Button variant="primary">保存</Button>} />
      <Toolbar label="筛选条件" end={<Button>导出</Button>}><TextField label="搜索塘" /></Toolbar>
      <Card title={LONG} tone="crit" actions={<Button size="sm">处理</Button>}>正文</Card>
      <KPI label="进行中预警" value={12} unit="条" tone="crit" />
    </>)
    expect(screen.getByRole('heading', { level: 1, name: '提醒设置' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '筛选条件' })).toContainElement(screen.getByRole('button', { name: '导出' }))
    expect(screen.getByRole('heading', { level: 2, name: LONG }).querySelector('[title]')).toHaveAttribute('title', LONG)
    const kpi = screen.getByRole('group', { name: '进行中预警' })
    expect(kpi).toHaveAttribute('data-tone', 'crit')
    expect(within(kpi).getByTitle('12 条')).toHaveTextContent('12')
  })
})

describe('样式约束', () => {
  const colorPattern = /#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/

  it('phones (≤640) raise --control-md to the 44px touch size; the big-screen reset leaves control tokens alone', () => {
    const root = postcss.parse(tokensCss)
    const desktop = root.nodes.find((node): node is postcss.Rule => node.type === 'rule' && node.selector === ':root')!
    const decl = (rule: postcss.Container, prop: string) => rule.nodes?.find((node): node is postcss.Declaration => node.type === 'decl' && node.prop === prop)?.value
    expect(decl(desktop, '--control-md')).toBe('36px')
    expect(decl(desktop, '--control-touch')).toBe('44px')
    const mobile = root.nodes.filter((node): node is postcss.AtRule => node.type === 'atrule' && node.name === 'media' && /max-width:\s*640px/.test(node.params))
    const mobileRoot = mobile.flatMap(rule => rule.nodes ?? []).find((node): node is postcss.Rule => node.type === 'rule' && node.selector === ':root')
    expect(mobileRoot).toBeDefined()
    expect(decl(mobileRoot!, '--control-md')).toBe('var(--control-touch)')
    const screenReset = root.nodes.find((node): node is postcss.Rule => node.type === 'rule' && node.selector.includes('.screens-shell'))!
    expect(screenReset.nodes.some(node => node.type === 'decl' && node.prop.startsWith('--control'))).toBe(false)
  })

  it('switch keeps its 24px height under the phone-wide button rule in styles.css', () => {
    // styles.css ≤760：`:where(.app-shell…) button:not(.row-link){min-height:48px}`，权重 (0,1,1)
    const styles = readFileSync('src/styles.css', 'utf8')
    let phoneRule = ''
    postcss.parse(styles).walkRules(rule => {
      if (rule.selector.includes('button:not(.row-link)') && rule.nodes.some(n => n.type === 'decl' && n.prop === 'min-height' && n.value === '48px')) phoneRule = rule.selector
    })
    expect(phoneRule).toMatch(/^:where\([^)]*\) button:not\(\.row-link\)$/)
    // 开关的尺寸规则必须至少同权重（元素 + 类），且 components.css 排在 styles.css 之后，才能压过它
    const sized: string[] = []
    postcss.parse(componentsCss).walkRules(rule => {
      if (rule.nodes.some(n => n.type === 'decl' && n.prop === 'min-height' && n.value === '24px')) sized.push(rule.selector)
    })
    expect(sized).toContain('button.ds-switch')
  })

  it('colors live only in tokens.css', () => {
    expect(tokensCss).toMatch(/--accent:\s*#0E8586/)
    for (const css of [baseCss, componentsCss]) {
      postcss.parse(css).walkDecls(decl => {
        expect(`${decl.prop}: ${decl.value}`).not.toMatch(colorPattern)
      })
    }
  })

  it('spacing (gap / padding / margin) in the design components uses the --sp-* scale, not raw pixels', () => {
    const offScale: string[] = []
    postcss.parse(componentsCss).walkDecls(/^(gap|row-gap|column-gap|padding.*|margin.*)$/, decl => {
      // 只允许：0、令牌、含令牌的 calc；视觉隐藏的 margin:-1px 是标准写法
      const raw = decl.value.replace(/\/\*.*?\*\//g, '').replace(/calc\([^)]*var\(--sp-\d+\)[^)]*\)/g, '').replace(/var\(--[a-z0-9-]+\)/g, '')
      if (/\b[1-9]\d*(\.\d+)?px\b/.test(raw) && !(decl.prop === 'margin' && decl.value === '-1px')) offScale.push(`${(decl.parent as postcss.Rule).selector} { ${decl.prop}: ${decl.value} }`)
    })
    expect(offScale).toEqual([])
  })

  it('the image fallback keeps an explicit height attribute and adds no specificity', () => {
    injectCss(baseCss)
    document.body.innerHTML = '<div class="admin-app"><img id="sized" width="40" height="40" alt=""><img id="free" alt=""></div>'
    expect(getComputedStyle(document.getElementById('free')!).height).toBe('auto')
    expect(getComputedStyle(document.getElementById('sized')!).height).not.toBe('auto')
    document.body.innerHTML = ''
    let heightRule = ''
    postcss.parse(baseCss).walkDecls('height', decl => { heightRule = (decl.parent as postcss.Rule).selector })
    expect(heightRule).toContain(':not(:where([height]))')
  })

  it('base.css is scoped to the admin app and never reaches the screens', () => {
    const root = postcss.parse(baseCss)
    let count = 0
    root.walkRules(rule => {
      count += 1
      for (const selector of rule.selectors) {
        expect(selector.startsWith(':where(.admin-app)')).toBe(true)
        if (selector !== ':where(.admin-app)') expect(selector).toContain(':not(:where(.screens-shell, .platform-command, .screen-root) *)')
      }
      rule.walkDecls(decl => {
        expect(decl.prop).not.toBe('display')
        expect(decl.important).toBeFalsy()
      })
    })
    expect(count).toBeGreaterThan(5)
  })

  it('text-bearing color pairs meet 4.5:1 contrast', () => {
    const tokens = tokenColors()
    const pairs: Array<[string, string]> = [
      ['--on-accent', '--accent-strong'], ['--on-accent', '--accent-deep'], ['--on-accent', '--crit'], ['--on-accent', '--crit-ink'],
      ['--accent-strong', '--surface'], ['--accent-strong', '--accent-weak'], ['--crit-ink', '--crit-weak'], ['--warn-ink', '--warn-weak'],
      ['--ok-ink', '--ok-weak'], ['--muted', '--surface'], ['--muted', '--bg'], ['--muted', '--surface-sunken'], ['--muted', '--neutral-weak'], ['--ink', '--surface'],
    ]
    for (const [fg, bg] of pairs) expect({ pair: `${fg} on ${bg}`, ratio: contrast(tokens[fg], tokens[bg]) >= 4.5 }).toEqual({ pair: `${fg} on ${bg}`, ratio: true })
    // 原值 --accent 与白字只有约 4.45:1，所以带文字的强调色底面不得直接用 --accent
    expect(contrast(tokens['--on-accent'], tokens['--accent'])).toBeLessThan(4.5)
  })

  it('accent surfaces that carry text use --accent-strong', () => {
    const backgrounds = new Map<string, string>()
    postcss.parse(componentsCss).walkRules(rule => rule.walkDecls('background', decl => { for (const sel of rule.selectors) backgrounds.set(sel, decl.value) }))
    expect(backgrounds.get('.ds-btn--primary')).toBe('var(--accent-strong)')
    expect(backgrounds.get('.ds-btn--primary:hover:not(:disabled)')).toBe('var(--accent-deep)')
    expect(backgrounds.get('.ds-segmented__opt.is-active')).toBe('var(--accent-strong)')
  })

  it('css is loaded only from main.tsx, before App, in cascade order', () => {
    const index = readFileSync('src/design/index.ts', 'utf8')
    expect(index).not.toMatch(/import\s+['"][^'"]+\.css['"]/)
    for (const file of ['Button', 'Field', 'Table', 'Pill', 'Card', 'PageHeader', 'Toolbar', 'Tabs', 'overlay', 'Drawer', 'Dialog', 'EmptyState', 'Toast', 'Truncate']) {
      expect(readFileSync(`src/design/${file}.tsx`, 'utf8')).not.toMatch(/\.css['"]/)
    }
    const imports = [...readFileSync('src/main.tsx', 'utf8').matchAll(/^import\s+(?:.+\s+from\s+)?['"]([^'"]+)['"]/gm)].map(match => match[1])
    const order = ['./design/tokens.css', './styles.css', './admin-responsive.css', './design/base.css', './design/components.css', './App']
    const positions = order.map(name => imports.indexOf(name))
    expect(positions.every(position => position >= 0)).toBe(true)
    expect([...positions].sort((a, b) => a - b)).toEqual(positions)
  })

  it('screens reset the generic token names so the big screen keeps its old look', () => {
    let reset: postcss.Rule | undefined
    postcss.parse(tokensCss).walkRules(rule => { if (rule.selectors.includes('.screens-shell')) reset = rule })
    expect(reset?.selectors).toEqual(['.screens-shell', '.platform-command'])
    for (const name of ['--bg', '--surface', '--line', '--ink', '--muted', '--accent', '--accent-weak', '--crit', '--warn', '--ok']) {
      const decl = reset!.nodes.find(node => node.type === 'decl' && node.prop === name) as postcss.Declaration | undefined
      expect(decl?.value).toBe('initial')
    }
    // 旧文件里以 var(--x, 兜底值) 读取通用名的地方已改为写死兜底值，外观不受新令牌影响
    for (const file of ['src/station-location.css', 'src/pathogen-knowledge.css']) {
      expect(readFileSync(file, 'utf8')).not.toMatch(/var\(--(bg|surface|line|ink|muted)\b/)
    }
  })

  it('base.css applies in the admin shell but not inside an embedded screen', () => {
    injectCss(baseCss)
    document.body.innerHTML = '<div class="admin-app"><table><tr><th id="admin-th">表头</th></tr></table><section class="screens-shell"><table><tr><th id="screen-th">大屏表头</th></tr></table></section></div>'
    expect(getComputedStyle(document.getElementById('admin-th')!).whiteSpace).toBe('nowrap')
    expect(getComputedStyle(document.getElementById('screen-th')!).whiteSpace).not.toBe('nowrap')
    document.body.innerHTML = ''
  })
})
