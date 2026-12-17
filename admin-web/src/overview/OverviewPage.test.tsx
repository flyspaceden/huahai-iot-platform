import { fireEvent, render, screen } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import { overviewSnapshot } from '../test/accessMock'
import OverviewPage from './OverviewPage'

vi.mock('../api', () => ({ adminApi: { mode: 'api' } }))
afterEach(() => vi.restoreAllMocks())

it('设备数是各基地盒子数的和，点开进设备页', async () => {
  const request = vi.spyOn(FarmClient.prototype, 'request').mockResolvedValue({ whole_company: true, items: [{ boxes: { total: 3, attention: 1 } }, { boxes: null }, { boxes: { total: 2, attention: 1 } }] } as never)
  const onPage = vi.fn()
  render(<OverviewPage data={overviewSnapshot} hasStation canCreateStation onPage={onPage} onDetail={() => {}} />)
  const card = await screen.findByRole('button', { name: /5 台.*2 台要处理/ })
  expect(request).toHaveBeenCalledWith('/organizations/org-1/bases')
  fireEvent.click(card)
  expect(onPage).toHaveBeenCalledWith('devices')
})
