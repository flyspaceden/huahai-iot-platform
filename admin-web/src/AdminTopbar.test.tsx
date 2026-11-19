import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import AdminTopbar from './AdminTopbar'
import { farmSidePages } from './AdminSidebar'
import { PLATFORM_CONTEXT, companyPages, rememberCompanyNames, soleCompanyOf, topbarContextName, useCompanyNames, useCurrentCompanyId } from './companyContext'
import { defaultStation, rememberStation, rememberedStation } from './stationScope'
import type { Station } from './types'

vi.mock('./api', () => ({ adminApi: { mode: 'api', changePassword: vi.fn() } }))

const names = new Map([['org-a', '甲水产公司'], ['org-b', '乙渔业公司']])

describe('顶栏左侧上下文', () => {
  it('公司级新页面显示地址栏公司名，基地级旧页面显示基地所属公司，平台页面或未选公司显示平台管理', () => {
    expect(topbarContextName({ page: 'alerts', companyId: 'org-b', names })).toBe('乙渔业公司')
    expect(topbarContextName({ page: 'ponds', names })).toBe(PLATFORM_CONTEXT)
    expect(topbarContextName({ page: 'gateways', station: { organizationId: 'org-a', organization: '旧名' }, names })).toBe('甲水产公司')
    expect(topbarContextName({ page: 'telemetry', station: { organizationId: 'org-x', organization: '丙公司' }, names })).toBe('丙公司')
    expect(topbarContextName({ page: 'telemetry', station: null, names })).toBe(PLATFORM_CONTEXT)
    for (const page of ['identity', 'organizations', 'health', 'audit', 'recovery', 'approvals', 'permissions'] as const)
      expect(topbarContextName({ page, companyId: 'org-a', station: { organizationId: 'org-a' }, names })).toBe(PLATFORM_CONTEXT)
    // 基地页“按公司查看基地”
    expect(topbarContextName({ page: 'stations', companyBases: true, companyId: 'org-b', station: { organizationId: 'org-a' }, names })).toBe('乙渔业公司')
  })

  it('非超管且只属一家公司时始终显示该公司名', () => {
    const sole = soleCompanyOf(['ORG_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }] })
    expect(sole).toBe('org-a')
    expect(topbarContextName({ page: 'audit', names, soleCompanyId: sole })).toBe('甲水产公司')
    expect(topbarContextName({ page: 'alerts', companyId: 'org-b', names, soleCompanyId: sole })).toBe('甲水产公司')
    expect(soleCompanyOf(['PLATFORM_SUPER_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }] })).toBeUndefined()
    expect(soleCompanyOf(['ORG_ADMIN'], { organization_permissions: [{ organization_id: 'org-a' }, { organization_id: 'org-b' }] })).toBeUndefined()
    expect(soleCompanyOf(['ORG_ADMIN'], undefined, [{ id: 'org-b' }])).toBe('org-b')
  })

  it('公司页清单与侧栏的农事页面一致', () => {
    expect([...companyPages].sort()).toEqual([...farmSidePages].sort())
  })

  it('页面读到的公司名与切换公司事件会更新顶栏', () => {
    window.history.replaceState(null, '', '/?workspace=alerts&company_id=org-c')
    const { result } = renderHook(() => ({ names: useCompanyNames(), company: useCurrentCompanyId('alerts') }))
    expect(result.current.company).toBe('org-c')
    act(() => rememberCompanyNames([{ organization_id: 'org-c', name: '丙养殖场' }]))
    expect(result.current.names.get('org-c')).toBe('丙养殖场')
    act(() => { window.dispatchEvent(new CustomEvent('huahai-farm-company-changed', { detail: 'org-d' })) })
    expect(result.current.company).toBe('org-d')
    window.history.replaceState(null, '', '/')
  })
})

describe('顶栏右侧', () => {
  it('用户名、绑定/更换手机号、修改密码、退出，不再有“已登录”占位', async () => {
    const logout = vi.fn().mockResolvedValue(undefined)
    render(<AdminTopbar user={{ displayName: '王师傅' }} context="甲水产公司" onLogout={logout} onPasswordChanged={vi.fn()} />)
    const bar = screen.getByRole('banner')
    expect(within(bar).getByText('甲水产公司')).toHaveAttribute('title', '甲水产公司')
    expect(within(bar).getByText('王师傅')).toBeInTheDocument()
    expect(within(bar).getByRole('button', { name: '绑定/更换手机号' })).toBeInTheDocument()
    expect(within(bar).queryByText('已登录')).not.toBeInTheDocument()
    fireEvent.click(within(bar).getByRole('button', { name: '修改密码' }))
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
