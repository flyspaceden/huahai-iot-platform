import { fireEvent, render, screen } from '@testing-library/react'
import StationWeatherSources from './StationWeatherSources'
import { FarmRequestError, type FarmClient } from './api/farm'

const SOURCES = {
  station_id: 's1', station_name: '示例基地', version: 3,
  point_options: [{ point_id: 'p1', name: '气象站测点 A', metric_codes: [41101, 41117] }, { point_id: 'p2', name: '气象站测点 B', metric_codes: [41102] }],
  observed: { state: 'NOT_CONFIGURED', point_ids: [], items: [] },
  forecast: { state: 'CONFIGURED', provider: 'TENCENT_LOCATION' },
  permissions: { can_configure: true, can_read_weather: true },
}
const SAVED = { station_id: 's1', version: 4, provider: 'TENCENT_LOCATION', observed_point_ids: ['p1'] }
const props = (client: FarmClient) => ({ client, company: 'org', stations: [{ station_id: 's1', name: '示例基地' }], permissions: ['iot.weather.configure', 'iot.weather.read'] })
type Call = { key: string; body?: Record<string, unknown> }
function mockClient(routes: Record<string, unknown | (() => unknown)>) {
  const calls: Call[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const key = method + ' ' + path.replace('/organizations/org', '')
    calls.push({ key, body })
    if (key in routes) { const value = routes[key]; return typeof value === 'function' ? value() : value }
    throw new Error('unexpected ' + key)
  })
  return { calls, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}

it('指定基地气象站：勾测点、填原因、保存时带回原来的天气来源', async () => {
  const { calls, client } = mockClient({ 'GET /stations/s1/weather-sources': SOURCES, 'PUT /stations/s1/weather-sources': SAVED })
  render(<StationWeatherSources {...props(client)} />)
  fireEvent.click(await screen.findByLabelText('气象站测点 A'))
  fireEvent.change(screen.getByLabelText('原因'), { target: { value: '新装气象站' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('基地气象站已保存。')).toBeInTheDocument()
  expect(calls.at(-1)!.key).toBe('PUT /stations/s1/weather-sources')
  expect(calls.at(-1)!.body).toMatchObject({ provider: 'TENCENT_LOCATION', observed_point_ids: ['p1'], expected_version: 3, reason: '新装气象站' })
})

it('没有可选测点时说明原因，只读账号不能保存', async () => {
  const { client } = mockClient({ 'GET /stations/s1/weather-sources': { ...SOURCES, point_options: [], permissions: { can_configure: false, can_read_weather: true } } })
  render(<StationWeatherSources {...props(client)} permissions={['iot.weather.read']} />)
  expect(await screen.findByText('这个基地还没有报过气象读数的测点。')).toBeInTheDocument()
  // 气象站直接装在基地上、自动登记：不再教人选地块
  expect(screen.queryByText(/设备登记|安装向导/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存' })).not.toBeInTheDocument()
})

it('只改测点被“基地位置未核实”拒收时，说清楚要先核实基地位置', async () => {
  const { client } = mockClient({ 'GET /stations/s1/weather-sources': SOURCES, 'PUT /stations/s1/weather-sources': () => { throw new FarmRequestError('DEPENDENCY_NOT_READY', '依赖未就绪', 409) } })
  render(<StationWeatherSources {...props(client)} />)
  fireEvent.click(await screen.findByLabelText('气象站测点 A'))
  fireEvent.change(screen.getByLabelText('原因'), { target: { value: '新装气象站' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('基地位置需要先重新核实，才能保存气象站测点')
})

it('在一个基地里用：不选基地、不问原因、不出现“测点”，原因由系统写', async () => {
  const sources = { ...SOURCES, point_options: [{ point_id: 'p1', name: '楼顶气象站' }], observed: { state: 'CONFIGURED', point_ids: ['gone'], items: [] } }
  let refuse = true
  const { calls, client } = mockClient({ 'GET /stations/s1/weather-sources': sources, 'PUT /stations/s1/weather-sources': () => { if (refuse) { refuse = false; throw new FarmRequestError('VALIDATION_FAILED', '测点不属于该基地', 422) } return SAVED } })
  const { container } = render(<StationWeatherSources {...props(client)} fixedStation />)
  fireEvent.click(await screen.findByLabelText('楼顶气象站'))
  expect(screen.getByRole('group', { name: '气象站读数来自' })).toBeInTheDocument()
  expect(screen.queryByRole('combobox')).toBeNull()
  expect(screen.queryByRole('heading')).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.getByText('原来选的有 1 个最近 7 天没有气象读数，保存后会去掉。')).toBeInTheDocument()
  expect(container.querySelectorAll('p')).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).not.toHaveTextContent('测点')
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('基地气象站已保存。')).toBeInTheDocument()
  expect(calls.at(-1)!.body).toMatchObject({ observed_point_ids: ['p1'], reason: '在基地页修改' })
  expect(container).not.toHaveTextContent('测点')
})

it('在一个基地里用：没有可选的、以前也没选过，只显示一行', async () => {
  const { client } = mockClient({ 'GET /stations/s1/weather-sources': { ...SOURCES, point_options: [] } })
  const { container } = render(<StationWeatherSources {...props(client)} fixedStation />)
  expect(await screen.findByText('这个基地最近 7 天没有气象读数。')).toBeInTheDocument()
  expect(container).toHaveTextContent(/^这个基地最近 7 天没有气象读数。$/)
  expect(screen.queryByRole('button')).toBeNull()
})
