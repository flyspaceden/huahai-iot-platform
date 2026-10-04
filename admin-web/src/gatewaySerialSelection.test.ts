import { afterEach, expect, it, vi } from 'vitest'
import { GatewaySerial } from './gatewaySerial'
afterEach(() => vi.unstubAllGlobals())
it('未返回串口时给中文指引，并且不触碰盒子', async () => {
  const cancelled = new DOMException('No port selected by the user.', 'NotFoundError')
  const requestPort = vi.fn().mockRejectedValue(cancelled)
  vi.stubGlobal('navigator', { serial: { requestPort } });vi.stubGlobal('isSecureContext', true)
  await expect(GatewaySerial.select()).rejects.toThrow('浏览器没有返回已选串口，盒子检测尚未开始')
  expect(requestPort).toHaveBeenCalledOnce()
})
it('串口选择权限被拒绝时保留原错误，不误称未选设备', async () => {
  const denied = new DOMException('Blocked by policy', 'SecurityError')
  vi.stubGlobal('navigator', { serial: { requestPort: vi.fn().mockRejectedValue(denied) } });vi.stubGlobal('isSecureContext', true)
  await expect(GatewaySerial.select()).rejects.toBe(denied)
})
it('已经选中后打开端口失败，不被误映射为选择取消', async () => {
  const missing = new DOMException('Device disappeared', 'NotFoundError')
  const port = { open: vi.fn().mockRejectedValue(missing), close: vi.fn() }
  vi.stubGlobal('navigator', { serial: { requestPort: vi.fn().mockResolvedValue(port) } });vi.stubGlobal('isSecureContext', true)
  await expect(GatewaySerial.select()).rejects.toBe(missing)
  expect(port.open).toHaveBeenCalledWith({ baudRate: 115200 })
})
