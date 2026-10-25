import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertWeatherSources from './AlertWeatherSources'
import { FarmClient, FarmRequestError } from './api/farm'

const sources = { station_id: 'base-a', station_name: '海湾基地', version: 3, state: 'CONFIGURED', point_options: [{ point_id: 'weather-point', name: '场区气象站' }], permissions: { can_configure: true }, observed: { state: 'NOT_CONFIGURED', point_ids: [], items: [] }, forecast: { provider: 'TENCENT_LOCATION', state: 'CONFIGURED' }, issues: [] }
const forecast = { station_id: 'base-a', horizon_hours: 24, state: 'PARTIAL', provider: { code: 'TENCENT_LOCATION', name: '腾讯位置服务' }, resolution: 'HOURLY', issued_at: '2026-10-22T12:00:00Z', valid_until: '2026-10-23T00:00:00Z', coverage: { available_points: 12, has_gaps: true, complete: false }, missing_fields: ['pressure_hpa', 'rainfall_mm'], items: [{ valid_at: '2026-10-22T13:00:00Z', temperature_c: '26.5', condition_text: '多云', issued_at: '2026-10-22T12:00:00Z' }], issues: [] }
function mount(client: FarmClient) { render(<AlertWeatherSources client={client} company="company-a" stations={[{ station_id: 'base-a', name: '海湾基地' }]} />); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }) }
it('24小时逐小时表显示覆盖和缺字段，部分预报不写成未配置', async () => {
  const client = new FarmClient(); vi.spyOn(client, 'request').mockImplementation(async path => path.includes('weather-sources') ? sources : forecast)
  mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('预报覆盖不完整')).toBeVisible(); expect(screen.getByText('26.5 ℃')).toBeVisible(); expect(screen.getByText('缺少 气压、降雨量，相应规则无法判断。')).toBeVisible(); expect(screen.queryByText('未来24小时预报尚未配置。')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '未来48小时' })).not.toBeInTheDocument()
})
it('天气读取权撤去后立即隐藏旧预报，配置模式重选授权基地且不再请求事实', async () => {
  const client = new FarmClient(), stations = [{ station_id: 'base-a', name: '海湾基地' }]
  const request = vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather-source-options') ? { items: stations } : path.includes('weather-sources') ? sources : forecast)
  const view = render(<AlertWeatherSources client={client} company="company-a" stations={stations} canReadWeather />)
  fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); await screen.findByText('26.5 ℃')
  const previousForecastRequests = request.mock.calls.filter(call => String(call[0]).includes('/weather-forecast')).length
  view.rerender(<AlertWeatherSources client={client} company="company-a" stations={stations} canReadWeather={false} />)
  expect(screen.queryByText('26.5 ℃')).not.toBeInTheDocument(); expect(screen.getByLabelText('气象基地')).toHaveValue(''); expect(screen.queryByRole('button', { name: '未来24小时' })).not.toBeInTheDocument(); await screen.findByRole('option', { name: '海湾基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }); await screen.findByRole('button', { name: '设置气象来源' }); expect(request.mock.calls.filter(call => String(call[0]).includes('/weather-forecast'))).toHaveLength(previousForecastRequests); expect(screen.queryByText('26.5 ℃')).not.toBeInTheDocument()
})
it('配置目录重读移除旧基地时，旧来源和选择立即失效，不以旧基地请求资料', async () => {
  const client = new FarmClient(); let stationId = 'base-a'
  const request = vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather-source-options') ? { items: [{ station_id: stationId, name: stationId === 'base-a' ? '海湾基地' : '河口基地' }] } : sources)
  render(<AlertWeatherSources client={client} company="company-a" stations={[]} canReadWeather={false} />); await screen.findByRole('option', { name: '海湾基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }); await screen.findByRole('button', { name: '设置气象来源' }); const previousSourceRequests = request.mock.calls.filter(call => String(call[0]).endsWith('/weather-sources')).length
  stationId = 'base-b'; fireEvent.click(screen.getByRole('button', { name: '重新读取' })); expect(screen.getByLabelText('气象基地')).toHaveValue(''); expect(screen.queryByRole('button', { name: '设置气象来源' })).not.toBeInTheDocument(); await screen.findByRole('option', { name: '河口基地' }); expect(screen.getByLabelText('气象基地')).toHaveValue(''); expect(screen.queryByRole('option', { name: '海湾基地' })).not.toBeInTheDocument(); expect(request.mock.calls.filter(call => String(call[0]).endsWith('/weather-sources'))).toHaveLength(previousSourceRequests)
})
it('来源绑定只在显式保存时PUT，沿用CAS和原操作重试', async () => {
  const client = new FarmClient(); let writes = 0; const bodies: unknown[] = []
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => { if (method === 'PUT') { writes += 1; bodies.push(body); if (writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return { station_id: 'base-a', version: 4 } }; return path.includes('weather-sources') ? sources : forecast })
  mount(client); fireEvent.click(screen.getByRole('button', { name: '来源设置' })); fireEvent.click(await screen.findByRole('button', { name: '设置气象来源' })); expect(request.mock.calls.filter(call => call[1] === 'PUT')).toHaveLength(0); fireEvent.click(screen.getByLabelText('场区气象站')); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '已核对基地位置和气象站' } }); fireEvent.click(screen.getByRole('button', { name: '保存气象来源' })); expect(await screen.findByText('结果未确认，输入已锁定。')).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(bodies[0]).toMatchObject({ expected_version: 3, provider: 'TENCENT_LOCATION', observed_point_ids: ['weather-point'] }); expect(bodies[1]).toEqual(bodies[0])
})
it('手动刷新只POST24小时，FETCHING继续查原请求且不误报完成', async () => {
  const client = new FarmClient(); const bodies: unknown[] = []; let first = true
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => { if (method === 'POST') { bodies.push(body); if (first) { first = false; return { request_id: 'request-a', status: 'FETCHING' } }; return { request_id: 'request-a', status: 'COMPLETED', forecast } }; return path.includes('weather-sources') ? sources : forecast })
  mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); fireEvent.click(await screen.findByRole('button', { name: '刷新24小时预报' })); fireEvent.change(screen.getByLabelText('刷新原因'), { target: { value: '人工查看最新24小时预报' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '刷新24小时预报' })); expect(await screen.findByText('预报请求处理中，请用原操作查询结果。')).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(bodies).toHaveLength(2); expect(bodies[0]).toEqual(bodies[1])
})

it('选好基地即可设置来源，无需先切来源设置；切页不触发写操作', async () => {
  const client = new FarmClient(), request = vi.spyOn(client, 'request').mockImplementation(async path => path.includes('weather-sources') ? sources : forecast)
  mount(client); fireEvent.click(await screen.findByRole('button', { name: '设置气象来源' }))
  expect(screen.getByRole('dialog', { name: '设置气象来源' })).toBeVisible(); expect(screen.getByLabelText('场区气象站')).not.toBeChecked(); expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' })); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('26.5 ℃')).toBeVisible(); expect(screen.getAllByRole('button', { name: '设置气象来源' })).toHaveLength(1)
})
