import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertWeatherSources from './AlertWeatherSources'
import { FarmClient, FarmRequestError } from './api/farm'
import { AdminRequestError } from './api/http'

const sources = { station_id: 'base-a', station_name: '海湾基地', version: 3, state: 'CONFIGURED', point_options: [{ point_id: 'weather-point', name: '场区气象站' }], permissions: { can_configure: true }, observed: { state: 'NOT_CONFIGURED', point_ids: [], items: [] }, forecast: { provider: 'TENCENT_LOCATION', state: 'CONFIGURED' }, issues: [] }
const forecast = { station_id: 'base-a', horizon_hours: 24, state: 'PARTIAL', provider: { code: 'TENCENT_LOCATION', name: '腾讯位置服务' }, resolution: 'HOURLY', issued_at: '2026-10-22T12:00:00Z', valid_until: '2026-10-23T00:00:00Z', coverage: { available_points: 12, has_gaps: true, complete: false }, missing_fields: ['pressure_hpa', 'rainfall_mm'], items: [{ valid_at: '2026-10-22T13:00:00Z', temperature_c: '26.5', condition_text: '多云', issued_at: '2026-10-22T12:00:00Z' }], issues: [] }
it.each([{ stations: [] }, { stations: [{ station_id: 'not-authorized', name: '不能借用广目录的基地' }] }])('天气读取使用专用授权目录，不从结构站目录推权限：$stations', async ({ stations }) => {
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request').mockImplementation(async path => {
    if (path.endsWith('/weather/stations')) return { items: [{ station_id: 'base-a', name: '海湾基地' }] }
    if (path.endsWith('/weather-source-options')) throw Error('读取用户不应索取配置目录')
    return path.includes('weather-sources') ? { ...sources, permissions: { can_configure: false } } : forecast
  })
  render(<AlertWeatherSources client={client} company="company-a" stations={stations} canReadWeather />)
  await screen.findByRole('option', { name: '海湾基地' })
  expect(screen.queryByRole('option', { name: '不能借用广目录的基地' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } })
  fireEvent.click(screen.getByRole('button', { name: '未来24小时' }))
  expect(await screen.findByText('26.5 ℃')).toBeVisible()
  expect(screen.queryByRole('button', { name: '设置气象来源' })).not.toBeInTheDocument()
  expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})
async function mount(client: FarmClient) { render(<AlertWeatherSources client={client} company="company-a" stations={[{ station_id: 'base-a', name: '海湾基地' }]} />); await screen.findByRole('option', { name: '海湾基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }) }
it('区域预报和位置来源明确显示，不冒充现场测量', async () => {
  const client = new FarmClient(), position = { location_basis: 'REGIONAL_REFERENCE', location_source: '平冈区域参考', location_accuracy_m: 1000 }
  vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? { ...sources, forecast: { ...sources.forecast, ...position } } : { ...forecast, ...position })
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' }))
  expect(await screen.findByText('区域预报')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '来源设置' }))
  expect(await screen.findByText('区域参考')).toBeVisible()
  expect(screen.getByText('平冈区域参考')).toBeVisible()
  expect(screen.getByText('1000米')).toBeVisible()
})
it('24小时逐小时表显示覆盖和缺字段，部分预报不写成未配置', async () => {
  const client = new FarmClient(); vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast)
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('预报覆盖不完整')).toBeVisible(); expect(screen.getByText('26.5 ℃')).toBeVisible(); expect(screen.getByText('缺少 气压、降雨量，相应规则无法判断。')).toBeVisible(); expect(screen.queryByText('未来24小时预报尚未配置。')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '未来48小时' })).not.toBeInTheDocument()
})
it('天气读取权撤去后立即隐藏旧预报，配置模式重选授权基地且不再请求事实', async () => {
  const client = new FarmClient(), stations = [{ station_id: 'base-a', name: '海湾基地' }]
  const request = vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather-source-options') ? { items: stations } : path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast)
  const view = render(<AlertWeatherSources client={client} company="company-a" stations={stations} canReadWeather />)
  await screen.findByRole('option', { name: '海湾基地' }); fireEvent.change(screen.getByLabelText('气象基地'), { target: { value: 'base-a' } }); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); await screen.findByText('26.5 ℃')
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
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => { if (method === 'PUT') { writes += 1; bodies.push(body); if (writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线'); return { station_id: 'base-a', version: 4 } }; return path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast })
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '来源设置' })); fireEvent.click(await screen.findByRole('button', { name: '设置气象来源' })); expect(request.mock.calls.filter(call => call[1] === 'PUT')).toHaveLength(0); fireEvent.click(screen.getByLabelText('场区气象站')); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '已核对基地位置和气象站' } }); fireEvent.click(screen.getByRole('button', { name: '保存气象来源' })); expect(await screen.findByText('结果未确认，输入已锁定。')).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(bodies[0]).toMatchObject({ expected_version: 3, provider: 'TENCENT_LOCATION', observed_point_ids: ['weather-point'] }); expect(bodies[1]).toEqual(bodies[0])
})
it('手动刷新只POST24小时，FETCHING继续查原请求且不误报完成', async () => {
  const client = new FarmClient(); const bodies: unknown[] = []; let first = true
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => { if (method === 'POST') { bodies.push(body); if (first) { first = false; return { request_id: 'request-a', status: 'FETCHING' } }; return { request_id: 'request-a', status: 'COMPLETED', forecast } }; return path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast })
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); fireEvent.click(await screen.findByRole('button', { name: '刷新24小时预报' })); fireEvent.change(screen.getByLabelText('刷新原因'), { target: { value: '人工查看最新24小时预报' } }); fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '刷新24小时预报' })); expect(await screen.findByText('预报请求处理中，请用原操作查询结果。')).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()); expect(bodies).toHaveLength(2); expect(bodies[0]).toEqual(bodies[1])
})

it('选好基地即可设置来源，无需先切来源设置；切页不触发写操作', async () => {
  const client = new FarmClient(), request = vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast)
  await mount(client); fireEvent.click(await screen.findByRole('button', { name: '设置气象来源' }))
  expect(screen.getByRole('dialog', { name: '设置气象来源' })).toBeVisible(); expect(screen.getByLabelText('场区气象站')).not.toBeChecked(); expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' })); fireEvent.click(screen.getByRole('button', { name: '未来24小时' })); expect(await screen.findByText('26.5 ℃')).toBeVisible(); expect(screen.getAllByRole('button', { name: '设置气象来源' })).toHaveLength(1)
})

it.each([0, 408, 429, 503])('正常IAM刷新状态%s保留原请求和原因，不能另发命令', async status => {
  const client = new FarmClient(), bodies: unknown[] = []
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (method === 'POST') {
      bodies.push(body)
      if (bodies.length === 1) throw new AdminRequestError(status ? 'DEPENDENCY_NOT_READY' : 'ADMIN_NETWORK_UNAVAILABLE', undefined, '刷新结果未确认', status)
      return { request_id: 'request-a', status: 'COMPLETED', forecast }
    }
    return path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast
  })
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' }))
  fireEvent.click(await screen.findByRole('button', { name: '刷新24小时预报' }))
  fireEvent.change(screen.getByLabelText('刷新原因'), { target: { value: '保留本次刷新' } })
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '刷新24小时预报' }))
  expect(await screen.findByText('结果未确认，输入已锁定。')).toBeVisible()
  expect(screen.getByLabelText('刷新原因')).toBeDisabled()
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(bodies).toHaveLength(2); expect(bodies[1]).toEqual(bodies[0])
})

it('正常IAM已知422拒绝允许修改原因后重新提交', async () => {
  const client = new FarmClient(), bodies: unknown[] = []
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (method === 'POST') {
      bodies.push(body)
      if (bodies.length === 1) throw new AdminRequestError('VALIDATION_FAILED', undefined, '请修正原因', 422)
      return { request_id: 'request-b', status: 'COMPLETED', forecast }
    }
    return path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? sources : forecast
  })
  await mount(client); fireEvent.click(screen.getByRole('button', { name: '未来24小时' }))
  fireEvent.click(await screen.findByRole('button', { name: '刷新24小时预报' }))
  fireEvent.change(screen.getByLabelText('刷新原因'), { target: { value: '初次原因' } })
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '刷新24小时预报' }))
  expect(await screen.findByText('请修正原因')).toBeVisible()
  expect(screen.getByLabelText('刷新原因')).toBeEnabled()
  fireEvent.change(screen.getByLabelText('刷新原因'), { target: { value: '已修正原因' } })
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '刷新24小时预报' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(bodies[1]).toMatchObject({ reason: '已修正原因' }); expect(bodies[1]).not.toEqual(bodies[0])
})

it('实测列表保留测点身份和零值，质量无效值以缺数显示', async () => {
  const client = new FarmClient()
  const measured = { ...sources, observed: { state: 'CONFIGURED', point_ids: ['weather-point'], items: [
    { point_name: '场区气象站甲', metric_label: '雨量', value: '0', unit: 'mm', observed_at: '2026-10-22T12:00:00Z' },
    { point_name: '场区气象站乙', metric_label: '相对湿度', value: '0', unit: '%', observed_at: '2026-10-22T12:00:00Z' },
    { point_name: '场区气象站乙', metric_label: '空气温度', value: null, raw_value: '999', unit: '℃', quality: 'SUSPECT', observed_at: '2026-10-22T12:00:00Z' },
  ] } }
  vi.spyOn(client, 'request').mockImplementation(async path => path.endsWith('/weather/stations') ? { items: [{ station_id: 'base-a', name: '海湾基地' }] } : path.includes('weather-sources') ? measured : forecast)
  await mount(client)
  const view = within(await screen.findByRole('region', { name: '气象实测' }))
  expect(await view.findByText('0 mm')).toBeVisible(); expect(view.getByText('0 %')).toBeVisible()
  expect(view.getByRole('columnheader', { name: '测点' })).toBeVisible()
  expect(view.getByText('场区气象站甲')).toBeVisible(); expect(view.getAllByText('场区气象站乙')).toHaveLength(2)
  expect(view.getByText('缺数据 ℃')).toBeVisible(); expect(view.queryByText('999 ℃')).not.toBeInTheDocument()
})

it('实测预览截断仅显示局部提示，配置和逐小时预报仍可正常操作', async () => {
  const client = new FarmClient()
  let version = sources.version
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method) => {
    if (path.endsWith('/weather/stations')) return { items: [{ station_id: 'base-a', name: '海湾基地' }] }
    if (method === 'PUT') return { ...sources, version: ++version }
    if (path.endsWith('/weather-sources')) return { ...sources, version, observed: { state: 'CONFIGURED', point_ids: ['weather-point'], items: [], preview_window_minutes: 15, preview_error: '气象记录超过本次安全读取范围，暂不能确认最近读数' } }
    return forecast
  })
  await mount(client)
  expect(await screen.findByText('最近15分钟实测预览')).toBeVisible()
  expect(screen.getByText('气象记录超过本次安全读取范围，暂不能确认最近读数')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '气象实测' })).queryByRole('table')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '设置气象来源' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByLabelText('场区气象站')).toBeChecked()
  fireEvent.change(dialog.getByLabelText('变更原因'), { target: { value: '预览缺数时仍可保存来源' } })
  fireEvent.click(dialog.getByRole('button', { name: '保存气象来源' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(request.mock.calls.find(call => call[1] === 'PUT')?.[2]).toMatchObject({ expected_version: 3, observed_point_ids: ['weather-point'] })
  fireEvent.click(screen.getByRole('button', { name: '未来24小时' }))
  expect(await screen.findByText('26.5 ℃')).toBeVisible()
})
