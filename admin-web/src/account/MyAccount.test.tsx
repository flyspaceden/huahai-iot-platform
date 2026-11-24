import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import MyAccount from './MyAccount'
import type { LoginRecord } from '../types'

const rows: LoginRecord[] = [
  { id: 'a', occurredAt: '2026-11-24T00:00:00Z', method: 'PASSWORD', deviceLabel: 'Windows · Chrome', ipMasked: '203.0.113.*', isNewDevice: false, isCurrent: true, active: true },
  { id: 'b', occurredAt: '2026-11-23T00:00:00Z', method: 'SMS', deviceLabel: 'Mac · Safari', ipMasked: '198.51.100.*', isNewDevice: true, isCurrent: false, active: true },
  { id: 'c', occurredAt: '2026-11-22T00:00:00Z', method: 'QR', deviceLabel: 'Windows · Edge', ipMasked: '192.0.2.*', isNewDevice: false, isCurrent: false, active: false },
]
const api = vi.hoisted(() => ({ adminApi: { mode: 'api', listLogins: vi.fn(), revokeOtherSessions: vi.fn(), read: vi.fn() } }))
vi.mock('../api', () => api)
vi.mock('../PhoneChange', () => ({ default: () => <button type="button">更换手机号</button> }))

const renderPage = (platformAdmin = false) => render(<MyAccount name="张三" platformAdmin={platformAdmin} passwordSettable={false} onPassword={vi.fn()} />)

describe('我的账号', () => {
  beforeEach(() => { api.adminApi.read.mockReset().mockResolvedValue({ phone_masked: '+86139****1111' }); api.adminApi.listLogins.mockReset().mockResolvedValue(rows); api.adminApi.revokeOtherSessions.mockReset().mockResolvedValue(1) })
  afterEach(cleanup)

  it('登录记录能显示，当前这台标“本机”，新电脑标“新电脑”，已退出的标“已退出”；手机号不带 +86', async () => {
    renderPage()
    expect(await screen.findByText('本机')).toBeTruthy()
    expect(screen.getByText('新电脑')).toBeTruthy()
    expect(screen.getByText('已退出')).toBeTruthy()
    expect(screen.getByText(/短信 · Mac · Safari · 198\.51\.100\.\*/)).toBeTruthy()
    expect(screen.getByText('更换手机号')).toBeTruthy()
    expect(await screen.findByText('139****1111')).toBeTruthy()
  })

  it('点“退出其他电脑”并确认后调用接口，列表刷新', async () => {
    renderPage()
    await screen.findByText('本机')
    fireEvent.click(screen.getByRole('button', { name: '退出其他电脑' }))
    expect(screen.getByText('其他电脑会立即退出登录，当前这台不受影响。')).toBeTruthy()
    expect(api.adminApi.revokeOtherSessions).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认退出' }))
    await waitFor(() => expect(api.adminApi.revokeOtherSessions).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(api.adminApi.listLogins).toHaveBeenCalledTimes(2))
    expect(await screen.findByText('已退出其他 1 台电脑')).toBeTruthy()
  })

  it('平台超管看不到手机号一行', async () => {
    api.adminApi.read.mockResolvedValue({ phone_masked: null })
    renderPage(true)
    await screen.findByText('本机')
    expect(screen.queryByText('手机号')).toBeNull()
    expect(screen.queryByText('更换手机号')).toBeNull()
  })
})
