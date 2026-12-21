import { render, screen } from '@testing-library/react'
import type { FarmClient } from '../api/farm'
import { cameraApi, type CameraSeason } from './api'
import { SeasonLine } from './SeasonLine'

const show = (season: Partial<CameraSeason>) => {
  const client = { request: vi.fn(async () => ({ from: '2025-12-22', to: '2026-12-21', current: null, field: [], trees: [], ...season })), organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<SeasonLine api={cameraApi(client, 'org', 'u1')} />)
  return screen.findByRole('region', { name: '整季变化' })
}

it('照片没有特写时标按全景照片', async () => {
  const day = { day: '2026-12-21', basis: 'PANORAMA' as const, phenology: { values: ['GREEN_FRUIT' as const], count: 3, total: 5 }, flower: null, fruit: null }
  await show({ current: day, field: [day] })
  expect(await screen.findByText('按全景照片')).toBeInTheDocument()
  expect(screen.getByText('青果（5 个视角里 3 个）')).toBeInTheDocument()
})

it('并列时两个都写', async () => {
  const day = { day: '2026-12-21', basis: 'TREE' as const, phenology: { values: ['GREEN_FRUIT' as const, 'COLORING' as const], count: 2, total: 5 }, flower: null, fruit: null }
  await show({ current: day, field: [day] })
  expect(await screen.findByText('青果、转色成熟（5 棵里 2 棵）')).toBeInTheDocument()
  expect(screen.queryByText('按全景照片')).not.toBeInTheDocument()
})

it('以前有结论、最近 7 天没有时写清楚', async () => {
  const day = { day: '2026-12-01', basis: 'PANORAMA' as const, phenology: { values: ['GREEN_FRUIT' as const], count: 5, total: 5 }, flower: null, fruit: null }
  await show({ current: null, field: [day] })
  expect(await screen.findByText('最近 7 天还没有结论')).toBeInTheDocument()
})

it('没有结论写还没有结论', async () => {
  await show({})
  expect(await screen.findByText('还没有结论')).toBeInTheDocument()
})
