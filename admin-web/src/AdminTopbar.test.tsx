import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import AdminTopbar, { contextLabel, resetTopbarContext } from './AdminTopbar'
import { FarmClient } from './api/farm'
import { farmSidePages } from './AdminSidebar'
import { PLATFORM_CONTEXT, companyPages, rememberCompanyNames, resetCompanyNames, soleCompanyOf, topbarContextName, useCompanyNames, useCurrentCompanyId } from './companyContext'
import { defaultStation, rememberStation, rememberedStation } from './stationScope'
import type { Station } from './types'

vi.mock('./api', () => ({ adminApi: { mode: 'api', changePassword: vi.fn(), listLogins: async () => [], read: async () => ({}) } }))

const names = new Map([['org-a', '甲水产公司'], ['org-b', '乙渔业公司']])

describe('顶栏左侧上下文', () => {
  const admin = { platformAdmin: true, names }
  const member = { platformAdmin: false, names }
  it('平台管理员：公司级页面显示地址栏公司名，基地级页面显示基地所属公司，平台页面或未选公司显示平台管理', () => {
    expect(topbarContextName({ ...admin, page: 'alerts', companyId: 'org-b' })).toBe('乙渔业公司')
    expect(topbarContextName({ ...admin, page: 'ponds' })).toBe(PLATFORM_CONTEXT)
    expect(topbarContextName({ ...admin, page: 'gateways', station: { organizationId: 'org-a', organization: '旧名' } })).toBe('甲水产公司')
    expect(topbarContextName({ ...admin, page: 'telemetry', station: { organizationId: 'org-x', organization: '丙公司' } })).toBe('丙公司')
    expect(topbarContextName({ ...admin, page: 'telemetry', station: null })).toBe(PLATFORM_CONTEXT)
    for (const page of ['identity', 'organizations', 'health', 'audit', 'recovery', 'approvals', 'permissions'] as const)
      expect(topbarContextName({ ...admin, page, companyId: 'org-a', station: { organizationId: 'org-a' } })).toBe(PLATFORM_CONTEXT)
    expect(topbarContextName({ ...admin, page: 'stations', companyBases: true, companyId: 'org-b', station: { organizationId: 'org-a' } })).toBe('乙渔业公司')
  })

  it('非平台管理员永不显示“平台管理”：取不到公司名时返回空（顶栏显示中性占位）', () => {
    const multi = { ...member, allowedCompanyIds: new Set(['org-a', 'org-b']) }
    for (const page of ['identity', 'organizations', 'health', 'audit', 'recovery', 'approvals', 'permissions', 'alerts', 'ponds', 'overview', 'gateways'] as const) {
      expect(topbarContextName({ ...multi, page })).not.toBe(PLATFORM_CONTEXT)
      expect(topbarContextName({ ...multi, page, names: new Map() })).toBe('')
    }
    // 多公司 ORG_ADMIN 在平台页面：有地址栏公司或当前基地时显示公司名
    expect(topbarContextName({ ...multi, page: 'audit', companyId: 'org-b' })).toBe('乙渔业公司')
    expect(topbarContextName({ ...multi, page: 'approvals', station: { organizationId: 'org-a' } })).toBe('甲水产公司')
    expect(topbarContextName({ ...multi, page: 'alerts', companyId: 'org-b', station: { organizationId: 'org-a' } })).toBe('乙渔业公司')
  })

  it('非超管且只属一家公司时始终显示该公司名', () => {
    const sole = soleCompanyOf(['ORG_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }] })
    expect(sole).toBe('org-a')
    expect(topbarContextName({ ...member, page: 'audit', soleCompanyId: sole })).toBe('甲水产公司')
    expect(topbarContextName({ ...member, page: 'alerts', companyId: 'org-b', soleCompanyId: sole })).toBe('甲水产公司')
    expect(soleCompanyOf(['PLATFORM_SUPER_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }] })).toBeUndefined()
    expect(soleCompanyOf(['ORG_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }, { organization_id: 'org-b' }] })).toBeUndefined()
    expect(soleCompanyOf(['ORG_ADMIN'], undefined, [{ id: 'org-b' }])).toBe('org-b')
  })

  it('顶栏不显示原始公司编号；只在本账号可访问的公司里解析名字', () => {
    const uuid = '6f1c2b7e-1b2c-4d5e-8f90-a1b2c3d4e5f6'
    // 快照里没有公司列表时 station.organization 就是编号
    expect(topbarContextName({ ...member, page: 'ingress', station: { organizationId: uuid, organization: uuid }, names: new Map() })).toBe('')
    expect(topbarContextName({ ...admin, page: 'ingress', station: { organizationId: uuid, organization: uuid }, names: new Map() })).toBe(PLATFORM_CONTEXT)
    expect(topbarContextName({ ...member, page: 'ingress', soleCompanyId: uuid, station: { organizationId: uuid, organization: uuid }, names: new Map([[uuid, uuid]]) })).toBe('')
    // 地址栏残留别家公司（不在本账号可访问范围）
    expect(topbarContextName({ ...member, page: 'alerts', companyId: 'org-b', allowedCompanyIds: new Set(['org-a']) })).toBe('')
  })

  it('公司页清单与侧栏的农事页面一致', () => {
    // 加盒子 / 加探头也按公司显示（与设备中心一致）
    expect([...companyPages].sort()).toEqual([...farmSidePages, 'add-box', 'add-probe'].sort())
    expect(topbarContextName({ page: 'add-probe', platformAdmin: true, companyId: 'o-1', names: new Map([['o-1', '东海渔业']]) })).toBe('东海渔业')
    expect(topbarContextName({ page: 'add-box', platformAdmin: true, companyId: '', names: new Map() })).toBe('平台管理')
  })

  it('页面读到的公司名与切换公司事件会更新顶栏；登出后清空', () => {
    window.history.replaceState(null, '', '/?workspace=alerts&company_id=org-c')
    const { result } = renderHook(() => ({ names: useCompanyNames(), company: useCurrentCompanyId('alerts') }))
    expect(result.current.company).toBe('org-c')
    act(() => rememberCompanyNames([{ organization_id: 'org-c', name: '丙养殖场' }, { organization_id: 'org-z', name: 'org-z' }]))
    expect(result.current.names.get('org-c')).toBe('丙养殖场')
    expect(result.current.names.has('org-z')).toBe(false)
    act(() => { window.dispatchEvent(new CustomEvent('huahai-farm-company-changed', { detail: 'org-d' })) })
    expect(result.current.company).toBe('org-d')
    act(() => resetCompanyNames())
    expect(result.current.names.get('org-c')).toBeUndefined()
    window.history.replaceState(null, '', '/')
  })
})

describe('顶栏占位与读取“我的公司”', () => {
  // 先卸载上一个用例的顶栏，再清空公司名（否则旧顶栏会在清空后立刻重新读取）
  afterEach(() => { cleanup(); vi.restoreAllMocks(); resetCompanyNames(); resetTopbarContext() })
  function Bar({ platformAdmin, holdPrevious = false, page = 'audit' as const }: { platformAdmin: boolean; holdPrevious?: boolean; page?: 'audit' | 'overview' }) {
    const known = useCompanyNames()
    const context = topbarContextName({ page, platformAdmin, names: known, soleCompanyId: platformAdmin ? undefined : 'org-m' })
    return <AdminTopbar user={{ displayName: '李工' }} context={context} platformAdmin={platformAdmin} holdPrevious={holdPrevious} onLogout={vi.fn()} onPasswordChanged={vi.fn()} />
  }
  it('公司用户取不到公司名时显示中性占位并只读一次“我的公司”，读到后显示公司名，从不出现平台管理', async () => {
    const request = vi.spyOn(FarmClient.prototype, 'request').mockResolvedValue({ items: [{ organization_id: 'org-m', name: '茂名渔业公司' }], has_more: false, next_cursor: null } as never)
    const { rerender } = render(<Bar platformAdmin={false} />)
    const bar = document.querySelector('.topbar')!
    expect(bar).not.toHaveTextContent('平台管理')
    expect(within(bar as HTMLElement).getByText('正在读取公司…')).toHaveAttribute('aria-busy', 'true')
    expect(await within(bar as HTMLElement).findByText('公司：茂名渔业公司')).toBeInTheDocument()
    rerender(<Bar platformAdmin={false} />)
    expect(request).toHaveBeenCalledTimes(1)
    expect(request.mock.calls[0][0]).toMatch(/^\/me\/companies\?/)
  })
  it('读取失败不反复重试，仍不显示平台管理', async () => {
    const request = vi.spyOn(FarmClient.prototype, 'request').mockRejectedValue(new Error('HTTP_403'))
    const { rerender } = render(<Bar platformAdmin={false} />)
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(document.querySelector('.context-name--pending')).not.toHaveAttribute('aria-busy'))
    rerender(<Bar platformAdmin={false} />)
    await act(async () => {})
    expect(request).toHaveBeenCalledTimes(1)
    expect(document.querySelector('.topbar')).not.toHaveTextContent('平台管理')
  })
  it('平台管理员不读“我的公司”，平台页面显示平台管理', () => {
    const request = vi.spyOn(FarmClient.prototype, 'request')
    render(<Bar platformAdmin />)
    expect(document.querySelector('.topbar')).toHaveTextContent('平台管理')
    expect(request).not.toHaveBeenCalled()
  })
  it('切页时管理数据还在读：沿用上一次显示的公司名，不闪出平台管理或占位', () => {
    act(() => rememberCompanyNames([{ organization_id: 'org-m', name: '茂名渔业公司' }]))
    const { rerender } = render(<AdminTopbar user={{ displayName: '王' }} context="茂名渔业公司" platformAdmin onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)
    rerender(<AdminTopbar user={{ displayName: '王' }} context={PLATFORM_CONTEXT} platformAdmin holdPrevious onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)
    expect(document.querySelector('.topbar')).toHaveTextContent('茂名渔业公司')
    expect(document.querySelector('.topbar')).not.toHaveTextContent('平台管理')
    rerender(<AdminTopbar user={{ displayName: '王' }} context="乙渔业公司" platformAdmin onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)
    expect(document.querySelector('.topbar')).toHaveTextContent('乙渔业公司')
  })
})

describe('顶栏右侧', () => {
  it('用户名、我的账号、退出，不再有“已登录”占位', async () => {
    const logout = vi.fn().mockResolvedValue(undefined)
    render(<AdminTopbar user={{ displayName: '王师傅' }} context="甲水产公司" platformAdmin={false} onLogout={logout} onPasswordChanged={vi.fn()} />)
    const bar = screen.getByRole('banner')
    expect(within(bar).getByText('公司：甲水产公司')).toHaveAttribute('title', '公司：甲水产公司')
    expect(within(bar).getByText('王师傅')).toBeInTheDocument()
    expect(within(bar).queryByText('已登录')).not.toBeInTheDocument()
    // 更换手机号、修改密码都收进“我的账号”
    expect(within(bar).queryByRole('button', { name: '修改密码' })).not.toBeInTheDocument()
    fireEvent.click(within(bar).getByRole('button', { name: '我的账号' }))
    expect(await screen.findByRole('button', { name: '更换手机号' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '修改' }))
    expect(await screen.findByRole('dialog', { name: '修改密码' })).toBeInTheDocument()
    fireEvent.click(within(bar).getByRole('button', { name: '退出' }))
    expect(logout).toHaveBeenCalledOnce()
  })
})

describe('默认基地', () => {
  const station = (id: string, gatewayCount = 0, sensorCount = 0): Station => ({ id, code: id.toUpperCase(), name: id, organizationId: 'org', organization: '公司', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount, sensorCount })
  const stations = [station('s1'), station('s2', 0, 3), station('s3', 1)]
  it('地址栏 station_id > 本用户上次选择 > 第一个有网关或探头的基地 > 第一个基地', () => {
    expect(defaultStation(stations, 's3', 's1')?.id).toBe('s3')
    expect(defaultStation(stations, 'gone', 's1')?.id).toBe('s1')
    expect(defaultStation(stations, null, null)?.id).toBe('s2')
    expect(defaultStation([station('a'), station('b')], null, 'gone')?.id).toBe('a')
    expect(defaultStation([], null, null)).toBeUndefined()
    // 优先在用基地：停用/维护中的基地即使有设备也排在后面
    const inactive = { ...station('d', 4, 4), status: 'INACTIVE' as const }, maintenance = { ...station('m', 1), status: 'MAINTENANCE' as const }
    expect(defaultStation([inactive, maintenance, station('a'), station('b', 1)], null, null)?.id).toBe('b')
    expect(defaultStation([inactive, maintenance, station('a')], null, null)?.id).toBe('a')
    expect(defaultStation([inactive, maintenance], null, null)?.id).toBe('d')
    // 地址栏或上次选择的停用基地仍然尊重
    expect(defaultStation([inactive, station('a', 1)], 'd', null)?.id).toBe('d')
  })
  it('上次选择按用户记在本机，本机存储不可用时不报错', () => {
    rememberStation('u1', 's2')
    expect(rememberedStation('u1')).toBe('s2')
    expect(rememberedStation('u2')).toBeNull()
    const spy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    expect(rememberedStation('u1')).toBeNull()
    expect(() => rememberStation('u1', 's3')).not.toThrow()
    spy.mockRestore()
    vi.restoreAllMocks()
    window.localStorage.removeItem('huahai.admin.station.u1')
  })
})

it('顶栏公司名换行显示（最多两行，全文在 title），不再单行省略', async () => {
  const { readFileSync } = await import('node:fs')
  const css = readFileSync('src/shell.css', 'utf8')
  const rule = /\.app-shell \.topbar > \.context > \.context-name \{([^}]*)\}/.exec(css)?.[1] ?? ''
  expect(rule).toContain('white-space: normal')
  expect(rule).toContain('-webkit-line-clamp: 2')
  expect(rule).not.toContain('nowrap')
})

it('顶栏公司名显示为“公司：名称”（title 同文）；“平台管理”与中性占位不加前缀', () => {
  expect(contextLabel('甲水产公司')).toBe('公司：甲水产公司')
  expect(contextLabel('平台管理')).toBe('平台管理')
  expect(contextLabel('')).toBe('')
  const view = render(<AdminTopbar user={{ displayName: '王' }} context="平台管理" platformAdmin onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)
  const name = document.querySelector('.topbar .context-name') as HTMLElement
  expect(name).toHaveTextContent(/^平台管理$/)
  expect(name).toHaveAttribute('title', '平台管理')
  view.rerender(<AdminTopbar user={{ displayName: '王' }} context="阳江沿海超长名称水产养殖示范基地合作社" platformAdmin onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)
  expect(document.querySelector('.topbar .context-name')).toHaveTextContent(/^公司：阳江沿海超长名称水产养殖示范基地合作社$/)
  expect(document.querySelector('.topbar .context-name')).toHaveAttribute('title', '公司：阳江沿海超长名称水产养殖示范基地合作社')
})
