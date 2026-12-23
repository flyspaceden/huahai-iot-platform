import { fireEvent, render, screen, within } from '@testing-library/react'
import StructurePreview from './StructurePreview'

const base = { preview_id: 'plan-a', version: 3, expires_at: '2026-11-08T12:30:01Z', plan_hash: 'original-hash', updates: [], deletions: [] }
const names = new Map([['station-a', '甲基地']])
const renderDetails = (value: unknown) => <pre>{JSON.stringify(value)}</pre>

it('以中文呈现真实计数、名称、基地、组和原始编号，完整依据可展开', () => {
  const value = { ...base, additions: { groups: [{ group_id: 'group-new', station_id: 'station-a', name: '新增甲组', code: '0008' }], units: [{ unit_id: 'unit-new', group_id: 'group-new', unit_type: 'FIELD', name: '试验地块', code: '0012', area_value: '2.500', area_unit: '亩' }] } }
  render(<StructurePreview value={value} names={names} groups={[]} renderDetails={renderDetails} />)
  expect(screen.getByText('管理组 1 个，生产单元 1 个')).toBeVisible()
  const group = within(screen.getByRole('table', { name: '新增管理组' }))
  expect(group.getByText('甲基地')).toBeVisible()
  expect(group.getByText('0008')).toBeVisible()
  const unit = within(screen.getByRole('table', { name: '新增生产单元' }))
  for (const label of ['试验地块', '地块', '甲基地', '新增甲组', '0012', '2.500 亩']) expect(unit.getByText(label, { exact: true })).toBeVisible()
  expect(screen.getByText('original-hash')).not.toBeVisible()
  fireEvent.click(screen.getByText('预览编号与完整依据'))
  expect(screen.getByText('original-hash')).toBeVisible()
  expect(screen.getByText(JSON.stringify(value))).toBeVisible()
})

it('更新和停用非空时显示明细，不将缺失新增清单视为空清单', () => {
  const updates = [{ unit_id: 'old-unit', name: '更正名称', expected_version: 7 }]
  const deletions = [{ group_id: 'old-group', reason: '原始原因' }]
  render(<StructurePreview value={{ ...base, updates, deletions }} names={names} groups={[]} renderDetails={renderDetails} />)
  expect(screen.getByText('管理组 未确认 个，生产单元 未确认 个')).toBeVisible()
  expect(within(screen.getByRole('region', { name: '更新明细' })).getByText(JSON.stringify(updates))).toBeVisible()
  expect(within(screen.getByRole('region', { name: '停用明细' })).getByText(JSON.stringify(deletions))).toBeVisible()
  expect(screen.queryByText('0 项')).not.toBeInTheDocument()
})

it('已有管理组可提供真实基地归属，缺失的编号和面积不编造', () => {
  render(<StructurePreview value={{ ...base, additions: { groups: [], units: [{ unit_id: 'unit-a', group_id: 'old-group', name: '鸡舍甲', unit_type: 'COOP' }] } }} names={names} groups={[{ group_id: 'old-group', station_id: 'station-a', name: '原管理组' }]} renderDetails={renderDetails} />)
  const unit = within(screen.getByRole('table', { name: '新增生产单元' }))
  expect(unit.getByText('甲基地')).toBeVisible()
  expect(unit.getByText('原管理组')).toBeVisible()
  expect(unit.getByText('鸡舍', { exact: true })).toBeVisible()
  expect(unit.getAllByText('未提供')).toHaveLength(2)
})

it('几百个单元分页看，编号重复的排在最前，总数写全部', () => {
  const units = Array.from({ length: 60 }, (_, index) => ({ unit_id: 'u' + index, group_id: 'g', station_id: 'station-a', unit_type: 'POND', name: `${index + 1}号塘`, code: index === 59 ? '1' : String(index + 1) }))
  render(<StructurePreview value={{ ...base, additions: { groups: [], units } }} names={names} groups={[{ group_id: 'g', station_id: 'station-a', name: '一组' }]} renderDetails={() => null} />)
  expect(screen.getByText('管理组 0 个，生产单元 60 个')).toBeVisible()
  const rows = within(screen.getByRole('table', { name: '新增生产单元' })).getAllByRole('row')
  expect(rows).toHaveLength(21)
  expect(rows[1]).toHaveTextContent('1号塘'); expect(rows[1]).toHaveTextContent('编号重复'); expect(rows[2]).toHaveTextContent('60号塘'); expect(rows[3]).not.toHaveTextContent('编号重复')
})
