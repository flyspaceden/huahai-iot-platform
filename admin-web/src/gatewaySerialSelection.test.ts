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
it('只选择端口不会打开或停止程序，未激活的取消也不写端口',async()=>{
  const port={open:vi.fn(),close:vi.fn(),readable:{getReader:vi.fn()},writable:{getWriter:vi.fn()}}
  const requestPort=vi.fn().mockResolvedValue(port)
  vi.stubGlobal('navigator',{serial:{requestPort}});vi.stubGlobal('isSecureContext',true)
  const chosen=await GatewaySerial.choosePort()
  expect(requestPort).toHaveBeenCalledOnce();expect(port.open).not.toHaveBeenCalled();expect(port.readable.getReader).not.toHaveBeenCalled();expect(port.writable.getWriter).not.toHaveBeenCalled()
  await chosen.close();expect(port.close).not.toHaveBeenCalled()
})
it('激活前授权失效不打开端口，open途中失效后只关闭不发停止命令',async()=>{
  let finish!:()=>void
  const port={open:vi.fn(()=>new Promise<void>(resolve=>{finish=resolve})),close:vi.fn(),readable:{getReader:vi.fn()},writable:{getWriter:vi.fn()}}
  vi.stubGlobal('navigator',{serial:{requestPort:vi.fn().mockResolvedValue(port)}});vi.stubGlobal('isSecureContext',true)
  const blocked=await GatewaySerial.choosePort()
  await expect(blocked.activate(()=>{throw new Error('scope')})).rejects.toThrow('scope')
  expect(port.open).not.toHaveBeenCalled()
  const next=await GatewaySerial.choosePort();let allowed=true
  const opening=next.activate(()=>{if(!allowed)throw new Error('scope')})
  allowed=false;await next.close();finish()
  await expect(opening).rejects.toThrow('scope')
  expect(port.open).toHaveBeenCalledOnce();expect(port.close).toHaveBeenCalledOnce();expect(port.writable.getWriter).not.toHaveBeenCalled()
})
it('停止、离页与finally并发关闭仅发送一次恢复字节且仅关闭一次端口',async()=>{
  let next:((value:{done:boolean;value?:Uint8Array})=>void)|undefined,finish!:()=>void
  const reader={read:vi.fn(()=>new Promise(resolve=>{next=resolve})),cancel:vi.fn(async()=>{next?.({done:true})}),releaseLock:vi.fn()}
  const writer={write:vi.fn(async(bytes:Uint8Array)=>{const value=new TextDecoder().decode(bytes);if(value==='\r\x03\x03\x01')next?.({done:false,value:new TextEncoder().encode('raw REPL; CTRL-B to exit>')});if(value==='\x02\x04')await new Promise<void>(resolve=>{finish=resolve})}),releaseLock:vi.fn()}
  const port={open:vi.fn().mockResolvedValue(undefined),close:vi.fn().mockResolvedValue(undefined),readable:{getReader:()=>reader},writable:{getWriter:()=>writer}}
  vi.stubGlobal('navigator',{serial:{requestPort:vi.fn().mockResolvedValue(port)}});vi.stubGlobal('isSecureContext',true)
  const connected=await (await GatewaySerial.choosePort()).activate()
  const first=connected.close(),second=connected.close(),third=connected.close()
  await Promise.resolve()
  const resets=()=>writer.write.mock.calls.filter(([bytes])=>new TextDecoder().decode(bytes)==='\x02\x04')
  expect(resets()).toHaveLength(1);expect(port.close).not.toHaveBeenCalled()
  finish();await Promise.all([first,second,third]);await connected.close()
  expect(resets()).toHaveLength(1);expect(port.close).toHaveBeenCalledOnce();expect(reader.cancel).toHaveBeenCalledOnce();expect(writer.releaseLock).toHaveBeenCalledOnce()
})
