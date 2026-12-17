// 公司资料没读到时，用到它的七个页面都能点“重试”接着读。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ComponentType } from 'react'
import AiMembershipPage from '../aiMembership/AiMembershipPage'
import AlertList from '../alerts/AlertList'
import AlertSettings from '../alerts/AlertSettings'
import { FarmClient } from '../api/farm'
import CompanySettingsPage from '../company/CompanySettingsPage'
import DeviceBoardWorkspace from '../deviceBoard/DeviceBoardWorkspace'
import PeopleWorkspace from '../peopleBoard/PeopleWorkspace'
import { openCompany } from '../test/farmCompany'
import PondBoardWorkspace from './PondBoardWorkspace'

beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it.each<[string, ComponentType]>([
  ['人员', PeopleWorkspace], ['预警', AlertList], ['AI 会员', AiMembershipPage], ['提醒设置', AlertSettings], ['设备中心', DeviceBoardWorkspace], ['塘总览', PondBoardWorkspace], ['公司设置', CompanySettingsPage],
])('%s：公司资料没读到时有“重试”，再读到就不报错', async (_name, Page) => {
  let down = true
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (down) throw Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE', status: 0 })
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'o', name: '甲水产公司' }, member: { permissions: [] }, units: [], stations: [] }
    return { items: [], summary: {}, status_labels: {} }
  })
  render(<Page />)
  const retry = await screen.findByRole('button', { name: '重试' })
  down = false
  fireEvent.click(retry)
  await waitFor(() => expect(screen.queryByText('没有读取成功')).toBeNull())
  await waitFor(() => expect(screen.queryByText('正在读取公司…')).toBeNull())
})
