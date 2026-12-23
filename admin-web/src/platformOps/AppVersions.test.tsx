// 程序版本：只看；没升级的点进那家公司的盒子页。
import { fireEvent, render, screen, within } from '@testing-library/react'
import { gatewayVersions } from '../test/platformOpsMock'
import { ids } from '../test/devicesMock'
import { AppVersions } from './AppVersions'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: api }))
beforeEach(() => { window.history.replaceState(null, '', '/?workspace=app-versions&company_id=' + ids.org); api.read.mockReset().mockResolvedValue(gatewayVersions()) })

it('每种型号一行，没升级和没得比的列出来，没有升级按钮', async () => {
  render(<AppVersions />)
  const row = within((await screen.findByText('ED1 V2')).closest('tr')!)
  expect(row.getByText('2.2.0')).toBeInTheDocument()
  expect(row.getByText('3 台')).toBeInTheDocument()
  expect(row.getByRole('button', { name: /1 号塘的盒子（2\.1\.0）/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /老盒子（0\.9\.0）/ })).toBeInTheDocument()
  expect(screen.getByText('不知道型号')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /升级/ })).not.toBeInTheDocument()
})

it('点没升级的盒子：打开盒子页，同时换到那家公司', async () => {
  const changed = vi.fn()
  window.addEventListener('popstate', changed)
  render(<AppVersions />)
  fireEvent.click(await screen.findByRole('button', { name: /1 号塘的盒子/ }))
  const query = new URLSearchParams(window.location.search)
  expect([query.get('workspace'), query.get('company_id'), query.get('device_id')]).toEqual(['device', ids.otherOrg, gatewayVersions()[0].behind[0].gateway_id])
  expect(changed).toHaveBeenCalledTimes(1)
  window.removeEventListener('popstate', changed)
})

it('没升级的很多：格子里只列几台，点开看全部，能搜', async () => {
  const [row] = gatewayVersions()
  api.read.mockResolvedValue([{ ...row, behind: Array.from({ length: 30 }, (_, index) => ({ ...row.behind[0], gateway_id: `g${index}`, name: `${index + 1} 号盒子` })) }])
  render(<AppVersions />)
  fireEvent.click(await screen.findByRole('button', { name: 'ED1 V2 没升级：看全部 30 台' }))
  const drawer = within(await screen.findByRole('dialog', { name: 'ED1 V2 没升级' }))
  expect(drawer.getAllByRole('button', { name: /号盒子$/ })).toHaveLength(20)
  fireEvent.change(drawer.getByLabelText('搜索盒子'), { target: { value: '27 号' } })
  expect(drawer.getAllByRole('button', { name: /号盒子$/ })).toHaveLength(1)
})
