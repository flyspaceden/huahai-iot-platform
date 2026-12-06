import { fireEvent, render, screen } from '@testing-library/react'
import type { FarmClient } from '../api/farm'
import { pondContextError } from '../AdminPondContext'
import BoxMoveDialog from './BoxMoveDialog'
import type { Device } from './api'

const device = (over: Partial<Device>): Device => ({
  kind: 'GATEWAY', kind_label: '盒子', device_id: 'g1', gateway_id: 'g1', name: '1 号盒子', unit_id: 'p1', unit_name: '1 号塘', station_id: 's1', installed: true,
  last_data_at: null, data_status: 'ONLINE' as Device['data_status'], data_status_label: '在线', needs_review: false, open_orders: 0, can_move: true, expected: null, ...over,
})

it('塘口/地块错误文字和挪盒子的次要文字按单元类型说“塘”或“地块”', () => {
  const denied = { reasonCode: 'SCOPE_FORBIDDEN' }
  expect(pondContextError(denied)).toBe('当前塘口或设备已无权访问，请重新选择')
  expect(pondContextError(denied, 'FIELD')).toBe('当前地块或设备已无权访问，请重新选择')
  expect(pondContextError({ reasonCode: 'COLLECTION_TARGET_INACTIVE' }, 'FIELD')).toBe('该地块已停用，可查看历史，不能新增或修改设备')

  const probe = device({ kind: 'SENSOR', kind_label: '探头', device_id: 'x1', name: '溶氧探头' })
  render(<BoxMoveDialog client={{} as FarmClient} org="org" device={device({})} items={[probe]} canSync onClose={() => {}} onDone={() => {}}
    units={[{ unit_id: 'p1', name: '1 号塘', station_id: 's1', unit_type: 'POND' }, { unit_id: 'f1', name: '荔枝一区', station_id: 's1', unit_type: 'FIELD' }]} />)
  expect(screen.getByText('原塘没有别的盒子，探头只能跟着盒子走')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('搬到哪口塘或哪块地'), { target: { value: 'f1' } })
  expect(screen.getByText('这些探头会跟着盒子一起换到新地块')).toBeInTheDocument()
  expect(screen.getByText('这里只登记盒子已经搬到新地块，不会远程改设备配置。')).toBeInTheDocument()
})
