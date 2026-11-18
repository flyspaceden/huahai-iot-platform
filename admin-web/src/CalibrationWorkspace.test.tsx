import {renderPond as render,testPondQuery} from './test/pondScope'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { CalibrationWorkspace } from './CalibrationWorkspace'
import type { Sensor } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const sensor: Sensor = { code: 'S-01', name: '水温传感器', metric: '水温', stationCode: 'ST-01', value: '未知', status: '正常', calibration: '未知', freshness: '待核验', source: 'DEVICE' }
const roles = ['PLATFORM_SUPER_ADMIN']
const history = [{ calibration_id: 'c-1', version_label: '实验室原标定', calibrated_by: '王技术员', calibrated_at: '2026-09-01T08:00:00Z', valid_from: '2026-09-01T09:00:00Z', due_at: null, quality_status: 'VERIFIED', calibration_purpose: 'SENSOR_MEASUREMENT', revoked_at: null, parameters: { offset: 0.1 } }]
beforeEach(() => { read.mockReset(); mutate.mockReset(); read.mockResolvedValue(history) })
function fill() {
  fireEvent.change(screen.getByLabelText('实际标定人员'), { target: { value: '实际人员' } })
  fireEvent.change(screen.getByLabelText('实际标定时间'), { target: { value: '2026-09-01T08:00' } })
  fireEvent.change(screen.getByLabelText('生效时间'), { target: { value: '2026-09-01T09:00' } })
  fireEvent.change(screen.getByLabelText('参数名称 1'), { target: { value: 'offset' } })
  fireEvent.change(screen.getByLabelText('参数值 1'), { target: { value: '0.2' } })
}
it('真实历史只读，草稿默认未验证且因证据缺口不能提交', async () => {
  render(<CalibrationWorkspace sensor={sensor} roles={roles} onRefresh={vi.fn()} />)
  await screen.findByText('实验室原标定')
  expect(screen.getByLabelText('实际标定人员')).toHaveValue('')
  expect(screen.getByLabelText('材料质量状态')).toHaveValue('UNVERIFIED')
  expect(screen.queryByRole('option', { name: '已验证' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存标定草稿' })).not.toBeInTheDocument()
  fill()
  fireEvent.click(screen.getByRole('button', { name: '核对资料格式' }))
  expect(screen.getByText(/资料格式核对通过/)).toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
  expect(screen.queryByLabelText(/哈希|JSON/)).not.toBeInTheDocument()
})
it('核对实际日期与有限数值，不生成换算参数', async () => {
  render(<CalibrationWorkspace sensor={sensor} roles={roles} onRefresh={vi.fn()} />)
  await screen.findByText('实验室原标定')
  fill()
  fireEvent.change(screen.getByLabelText('生效时间'), { target: { value: '2026-08-01T09:00' } })
  fireEvent.click(screen.getByRole('button', { name: '核对资料格式' }))
  expect(screen.getByRole('alert')).toHaveTextContent('生效时间不能早于')
  fireEvent.change(screen.getByLabelText('生效时间'), { target: { value: '2026-09-01T09:00' } })
  fireEvent.change(screen.getByLabelText('参数值 1'), { target: { value: 'Infinity' } })
  fireEvent.click(screen.getByRole('button', { name: '核对资料格式' }))
  expect(screen.getByRole('alert')).toHaveTextContent('有限数值')
})
it('切换传感器清除草稿，迟到历史不污染新对象', async () => {
  let resolve!: (v: unknown) => void
  read.mockImplementationOnce(() => new Promise(r => { resolve = r })).mockResolvedValue([])
  const { rerender } = render(<CalibrationWorkspace sensor={sensor} roles={roles} onRefresh={vi.fn()} />)
  fill()
  rerender(<CalibrationWorkspace sensor={{ ...sensor, code: 'S-02' }} roles={roles} onRefresh={vi.fn()} />)
  expect(screen.getByLabelText('实际标定人员')).toHaveValue('')
  await act(async () => resolve(history))
  expect(screen.queryByText('实验室原标定')).not.toBeInTheDocument()
  expect(read).toHaveBeenCalledWith(testPondQuery('/sensors/S-02/calibrations?limit=50'))
})
it('只读用户看历史，不显示资料准备表单', async () => {
  render(<CalibrationWorkspace sensor={sensor} roles={['VIEWER']} onRefresh={vi.fn()} />)
  await screen.findByText('实验室原标定')
  expect(screen.queryByLabelText('实际标定人员')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('历史加载失败不显示没有记录，会话失效发出通知', async () => {
  read.mockRejectedValue({ reasonCode: 'AUTH_SESSION_REVOKED' })
  const listener = vi.fn(); window.addEventListener('huahai-admin-session-ended', listener)
  render(<CalibrationWorkspace sensor={sensor} roles={roles} onRefresh={vi.fn()} />)
  await screen.findByRole('alert')
  expect(listener).toHaveBeenCalledTimes(1)
  expect(screen.queryByText('当前未读取到标定记录。')).not.toBeInTheDocument()
  window.removeEventListener('huahai-admin-session-ended', listener)
})

it('标定原件随实装通道归档，网络失败后仍用原操作编号保存', async () => {
  const target = { channel_instance_id: '实际通道实例', channel_id: '探头通道一', point_name: '塘中央' }
  read.mockImplementation(async path => path.includes('calibration-targets') ? [target] : history)
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }).mockResolvedValueOnce({ request_id: '标定草稿一' })
  render(<CalibrationWorkspace sensor={sensor} roles={roles} onRefresh={vi.fn()} />)
  const picker = await screen.findByLabelText('实装通道')
  expect(picker).toHaveValue(target.channel_instance_id)
  fill()
  fireEvent.change(screen.getByLabelText('到期时间'), { target: { value: '2099-09-01T09:00' } })
  fireEvent.change(screen.getByLabelText('标定原件'), { target: { files: [new File(['evidence'], '标定.png', { type: 'image/png' })] } })
  fireEvent.submit(screen.getByRole('button', { name: '保存标定草稿' }).closest('form')!)
  await screen.findByRole('alert')
  fireEvent.submit(screen.getByRole('button', { name: '保存标定草稿' }).closest('form')!)
  await waitFor(() => expect(screen.getByRole('link', { name: '前往审批提交' })).toBeInTheDocument())
  expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
  expect(mutate.mock.calls[1][2]).toMatchObject({
    channel_instance_id: target.channel_instance_id, parameters: { offset: 0.2 },
    evidence_file: { filename: '标定.png', content_base64: 'ZXZpZGVuY2U=' },
  })
})
