import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TelemetryExplorer from './TelemetryExplorer'
import type { Station } from './types'

const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', read: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))
const stations: Station[] = ['阳江', '茂名'].map((name, index) => ({ id: `id-${index}`, code: `code-${index}`, name, organization: '华海', status: 'ACTIVE', source: 'ADMIN_MANAGED', freshness: '', gatewayCount: 1, sensorCount: 1 }))
const metrics = [{ code: '41201', name: '水温', unit: '℃', version: '2.1', status: '生效' as const, source: 'ADMIN_MANAGED' as const }]
const row = { telemetry_id: 'td-only', observation_event_id: null, station_id: 'id-0', sensor_id: 'sensor-0', metric_code: 41201, observed_at: '2026-09-04T10:00:00Z', original: { value_text: '24.8', source_type: 'TEST_GENERATOR' } }
function openHistory() { fireEvent.click(screen.getByRole('button', { name: '历史查询' })) }
function query() { fireEvent.click(screen.getByRole('button', { name: '查询历史数据' })) }
describe('历史数据查询', () => {
  beforeEach(() => { adminApi.read.mockReset(); adminApi.read.mockResolvedValue([row]); adminApi.mode = 'api' })
  afterEach(() => { cleanup(); vi.restoreAllMocks() })
  it('提交真实基地ID及带时区时间，展示原始数据和单位，不创建更正入口', async () => {
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory()
    fireEvent.change(screen.getByLabelText('查询指标'), { target: { value: '41201' } })
    query()
    expect(await screen.findByText('24.8 ℃')).toBeInTheDocument()
    const url = new URL(adminApi.read.mock.calls[0][0], 'https://example.com')
    expect(url.pathname).toBe('/telemetry/series')
    expect(url.searchParams.get('station_id')).toBe('id-0')
    expect(url.searchParams.get('metric_code')).toBe('41201')
    expect(url.searchParams.get('time_from')).toMatch(/Z$/)
    expect(url.searchParams.get('limit')).toBe('200')
    expect(screen.getByText('测试生成数据')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /更正/ })).not.toBeInTheDocument()
  })
  it('没有内部ID时不以编码冒充，禁用历史查询', () => {
    render(<TelemetryExplorer stations={[{ ...stations[0], id: undefined }]} telemetry={[]} metrics={metrics} />)
    openHistory()
    expect(screen.getByRole('button', { name: '查询历史数据' })).toBeDisabled()
    expect(adminApi.read).not.toHaveBeenCalled()
  })
  it('跨基地切换忽略先前异步结果', async () => {
    let resolve!: (rows: typeof row[]) => void
    adminApi.read.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory(); query()
    fireEvent.change(screen.getByLabelText('查询基地'), { target: { value: 'code-1' } })
    await act(async () => resolve([row]))
    expect(screen.queryByText('24.8 ℃')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '查询历史数据' })).toBeEnabled()
  })
  it('后端超量错误给出中文缩小范围提示', async () => {
    adminApi.read.mockRejectedValueOnce({ reasonCode: 'TELEMETRY_RESULT_TOO_LARGE' })
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory(); query()
    expect(await screen.findByRole('alert')).toHaveTextContent('缩短时间范围')
  })
  it('失效会话通知统一登录流程', async () => {
    adminApi.read.mockRejectedValueOnce({ reasonCode: 'AUTH_SESSION_REVOKED' })
    const listener = vi.fn()
    window.addEventListener('huahai-admin-session-ended', listener)
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory(); query()
    await waitFor(() => expect(listener).toHaveBeenCalledOnce())
    window.removeEventListener('huahai-admin-session-ended', listener)
  })
  it('超过31天不发送请求，200条不声称全部历史', async () => {
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory()
    fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-01-01T00:00' } })
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-03-01T00:00' } })
    query()
    expect(screen.getByRole('alert')).toHaveTextContent('不能超过31天')
    expect(adminApi.read).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-01-02T00:00' } })
    adminApi.read.mockResolvedValueOnce(Array.from({ length: 200 }, () => row))
    query()
    expect(await screen.findByText(/这不是完整历史总数/)).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(21)
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(screen.getByText('已加载结果 第2/10页，每页20条')).toBeInTheDocument()
  })
  it('后端返回不匹配基地时拒绝展示，空结果单独说明', async () => {
    adminApi.read.mockResolvedValueOnce([{ ...row, station_id: 'id-1' }])
    render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} />)
    openHistory(); query()
    expect(await screen.findByRole('alert')).toHaveTextContent('历史数据查询失败')
    expect(screen.queryByText('24.8 ℃')).not.toBeInTheDocument()
    adminApi.read.mockResolvedValueOnce([])
    query()
    expect(await screen.findByText('当前条件下暂无读数；这不代表设备已在线。')).toBeInTheDocument()
  })
  it('全局基地切换清空已加载历史', async () => {
    const view = render(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} currentStationCode="code-0" />)
    openHistory(); query()
    expect(await screen.findByText('24.8 ℃')).toBeInTheDocument()
    view.rerender(<TelemetryExplorer stations={stations} telemetry={[]} metrics={metrics} currentStationCode="code-1" />)
    expect(screen.queryByText('24.8 ℃')).not.toBeInTheDocument()
    expect(screen.getByLabelText('查询基地')).toHaveValue('code-1')
  })
})
