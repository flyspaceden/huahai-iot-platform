import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync, readdirSync } from 'node:fs'
import { adminNavGroups, initialAdminPage, retiredAdminPage } from './AdminSidebar'

// 整页测试需要演示模式（npm test 设置 VITE_ADMIN_MODE=demo）；未设置时 App 模块按设计拒绝加载，只跑不需要 App 的导航断言。
const withApp = describe.skipIf(!import.meta.env.VITE_ADMIN_MODE)
const loadApp = async () => (await import('./App')).default

// 已下线的“旧版功能（待下线）”四页：生产批次、投喂计划、水体观测与历史、补充配置草稿。
const retired = [['batches', '生产批次'], ['feeding', '投喂计划'], ['aquaculture', '水体观测与历史'], ['aquacultureReal', '补充配置草稿']] as const

async function signIn() {
  fireEvent.change(screen.getByLabelText('登录名'), { target: { value: 'reviewer' } })
  fireEvent.click(screen.getByRole('button', { name: '继续验证' }))
  fireEvent.change(await screen.findByLabelText('6 位验证代码'), { target: { value: '123456' } })
  fireEvent.click(screen.getByRole('button', { name: '验证并进入' }))
}

beforeEach(() => window.history.replaceState(null, '', '/'))

it('导航定义里不再有旧版功能分组和四个下线页面', () => {
  expect(adminNavGroups.map(group => group.group)).not.toContain('旧版功能（待下线）')
  const keys = adminNavGroups.flatMap(group => group.entries.map(([key]) => key as string))
  const labels = adminNavGroups.flatMap(group => group.entries.map(([, label]) => label))
  for (const [key, label] of retired) {
    expect(keys).not.toContain(key)
    expect(labels).not.toContain(label)
  }
})

// 指向下线页面的写法：地址串 workspace=x、URLSearchParams.set/append('workspace', x)、对象 { workspace: x }、
// 以及按页面键跳转的函数调用；单引号、双引号、反引号都算。
const RETIRED_KEYS = '(?:batches|feeding|aquaculture|aquacultureReal)'
const Q = `['"\`]`
const retiredLink = new RegExp([
  `workspace=${RETIRED_KEYS}\\b`,
  `${Q}workspace${Q}\\s*,\\s*${Q}${RETIRED_KEYS}${Q}`,
  `(?:\\bworkspace|${Q}workspace${Q})\\s*:\\s*${Q}${RETIRED_KEYS}${Q}`,
  `(?:adminPageHref|setPage|onPage|selectPage|navigate|openPage)\\(\\s*${Q}${RETIRED_KEYS}${Q}`,
].join('|'))

it('下线链接检查能识别各种写法（自检）', () => {
  const hits = [
    "href='?workspace=batches'", 'href="/?workspace=feeding&x=1"', 'const u = `?workspace=aquaculture`',
    "params.set('workspace', 'aquacultureReal')", 'q.append("workspace","batches")', 'search.set(`workspace`, `feeding`)',
    "toUrl({ workspace: 'aquaculture' })", '{"workspace": "batches"}', "{ 'workspace' : 'feeding' }",
    "setPage('batches')", 'onPage("feeding")', 'selectPage( `aquacultureReal` )', "adminPageHref('aquaculture')", "navigate('batches')",
  ]
  for (const text of hits) expect(retiredLink.test(text), text).toBe(true)
  const misses = [
    "setPage('overview')", "params.set('workspace', 'ponds')", "{ workspace: 'aquacultureLab' }", 'const batches = []',
    "label: '投喂计划'", "params.set('tab', 'feeding')", "feedingPlan: true",
  ]
  for (const text of misses) expect(retiredLink.test(text), text).toBe(false)
})

it('源码里没有任何指向下线页面的链接或跳转', () => {
  const files: string[] = []
  const walk = (dir: string) => { for (const entry of readdirSync(dir, { withFileTypes: true })) { const path = `${dir}/${entry.name}`; if (entry.isDirectory()) walk(path); else if (/\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) files.push(path) } }
  walk('src')
  expect(files.filter(file => retiredLink.test(readFileSync(file, 'utf8')))).toEqual([])
})

it.each(retired)('直接访问下线页面 %s 落在运营总览并识别为已下线', (page, label) => {
  expect(initialAdminPage(`?workspace=${page}`)).toBe('overview')
  expect(retiredAdminPage(`?workspace=${page}`)).toBe(label)
  expect(retiredAdminPage('?workspace=ponds')).toBeNull()
  expect(retiredAdminPage('?workspace=toString')).toBeNull()
})

withApp('整页（演示模式）', () => {
  it('登录后侧栏不显示下线页面', async () => {
    const App = await loadApp()
    render(<App />)
    await signIn()
    await screen.findByRole('heading', { name: '运营总览' })
    const nav = screen.getByRole('navigation', { name: '主导航' })
    expect(within(nav).queryByText('旧版功能（待下线）')).not.toBeInTheDocument()
    for (const [, label] of retired) expect(within(nav).queryByRole('button', { name: label })).not.toBeInTheDocument()
  })

  it.each(retired)('带着下线页面地址 %s 登录后提示“该功能已下线”，按钮去塘总览', async (page, label) => {
    window.history.replaceState(null, '', `/?workspace=${page}`)
    const App = await loadApp()
    render(<App />)
    await signIn()
    const notice = await screen.findByRole('region', { name: '该功能已下线' })
    expect(within(notice).getByRole('heading', { name: '该功能已下线' })).toBeInTheDocument()
    expect(notice).toHaveTextContent(`“${label}”已下线`)
    expect(screen.queryByRole('heading', { name: '运营总览' })).not.toBeInTheDocument()
    fireEvent.click(within(notice).getByRole('button', { name: '前往塘总览' }))
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('workspace')).toBe('ponds'))
    expect(screen.queryByRole('region', { name: '该功能已下线' })).not.toBeInTheDocument()
  })

  it('下线提示里点侧栏“运营总览”后显示运营总览', async () => {
    window.history.replaceState(null, '', '/?workspace=feeding')
    const App = await loadApp()
    render(<App />)
    await signIn()
    await screen.findByRole('region', { name: '该功能已下线' })
    fireEvent.click(within(screen.getByRole('navigation', { name: '主导航' })).getByRole('button', { name: '运营总览' }))
    expect(await screen.findByRole('heading', { name: '运营总览' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '该功能已下线' })).not.toBeInTheDocument()
  })
})
