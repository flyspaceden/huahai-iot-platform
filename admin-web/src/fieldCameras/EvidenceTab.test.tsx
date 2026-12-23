import { fireEvent, render, screen, within } from '@testing-library/react'
import { FarmRequestError, type FarmClient } from '../api/farm'
import { FieldCameras } from './FieldCameras'

const SECTION = { unit: { unit_id: 'u1', name: '示例果园', station_id: 's1' }, can_edit: false, boxes: [], views: [], sample_trees: [] }
const row = (day: string, digit: string) => ({ day, photo_count: 65, judgment_count: 12, digest: digit.repeat(64), sealed_at: day + 'T02:10:00+08:00' })
const check = (day: string, state: string, bad_files: number, broken_day: string | null = null) => ({ day, state, broken_day, digest: 'a'.repeat(64), recomputed: 'a'.repeat(64), photo_count: 65, judgment_count: 12, sealed_at: null, bad_files })
function client(canView: boolean, canEdit = false) {
  const routes: Record<string, unknown> = {
    '/units/u1/cameras': { ...SECTION, can_edit: canEdit, can_view_evidence: canView },
    '/camera-evidence?limit=20': { items: [row('2026-12-20', 'a'), row('2026-12-19', 'b'), row('2026-12-18', 'c')], next_before: null },
    '/camera-evidence/2026-12-20': check('2026-12-20', 'MATCH', 0),
    '/camera-evidence/2026-12-19': check('2026-12-19', 'CHANGED', 2),
    '/camera-evidence/2026-12-18': check('2026-12-18', 'CHAIN_BROKEN', 0, '2026-12-19'),
  }
  return { organizationPath: (_company: string, path: string) => path, request: async (path: string) => {
    if (path in routes) return routes[path]
    throw new FarmRequestError('SCOPE_FORBIDDEN', '没有权限', 403)
  } } as unknown as FarmClient
}

it('不是负责人看不到存证页签', async () => {
  // 能改设置的人不一定是负责人：其他页签都在，只少存证
  render(<FieldCameras client={client(false, true)} company="org" unitId="u1" canEdit />)
  expect(await screen.findByRole('tab', { name: '拍照计划' })).toBeInTheDocument()
  expect(screen.queryByRole('tab', { name: '存证' })).not.toBeInTheDocument()
})

it('核对后显示对得上或对不上', async () => {
  // 负责人没有编辑权限时也看得到存证，只有这一个页签
  render(<FieldCameras client={client(true)} company="org" unitId="u1" canEdit={false} />)
  expect((await screen.findAllByRole('tab')).map(tab => tab.textContent)).toEqual(['存证'])
  const good = within(await screen.findByRole('row', { name: /2026-12-20/ })), bad = within(screen.getByRole('row', { name: /2026-12-19/ }))
  fireEvent.click(good.getByRole('button', { name: '核对' }))
  expect(await good.findByText('对得上')).toBeInTheDocument()
  fireEvent.click(bad.getByRole('button', { name: '核对' }))
  expect(await bad.findByText('对不上：这天的记录被改过')).toBeInTheDocument()
  expect(bad.getByText('对不上：2 张照片文件被换过或不见了')).toBeInTheDocument()
  const earlier = within(screen.getByRole('row', { name: /2026-12-18/ }))
  fireEvent.click(earlier.getByRole('button', { name: '核对' }))
  expect(await earlier.findByText('对不上：从 2026-12-19 起接不上')).toBeInTheDocument()
})
