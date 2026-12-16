import { afterEach, expect, it, vi } from 'vitest'
import { GatewaySerial } from './gatewaySerial'
afterEach(() => vi.unstubAllGlobals())
it('未返回串口时给中文指引，并且不触碰盒子', async () => {
  const cancelled = new DOMException('No port selected by the user.', 'NotFoundError')
  const requestPort = vi.fn().mockRejectedValue(cancelled)
  vi.stubGlobal('navigator', { serial: { requestPort } });vi.stubGlobal('isSecureContext', true)
  await expect(GatewaySerial.select()).rejects.toThrow('未选择盒子串口，检测尚未开始')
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

const HANDSHAKE='\r\x03\x03\x01',PROMPT='raw REPL; CTRL-B to exit\r\n>'
/** 第 answerAt 次握手才应答的盒子；answerAt 为 0 时一直不应答。 */
function slowBox(answerAt:number,prompts=1){
  let out!:ReadableStreamDefaultController<Uint8Array>
  const emit=(s:string)=>out.enqueue(new TextEncoder().encode(s)),sent:string[]=[]
  const handshakes=()=>sent.filter(s=>s===HANDSHAKE).length
  const port={open:vi.fn().mockResolvedValue(undefined),close:vi.fn().mockResolvedValue(undefined),
    readable:new ReadableStream<Uint8Array>({start(c){out=c}}),
    writable:new WritableStream<Uint8Array>({write(bytes){
      const value=new TextDecoder().decode(bytes);sent.push(value)
      if(value===HANDSHAKE&&handshakes()===answerAt){emit('boot noise\r\n>>> '+PROMPT);for(let i=1;i<prompts;i++)setTimeout(()=>emit('\r\n'+PROMPT),i*100)}
      else if(value.endsWith('\x04')&&value!=='\x02\x04')emit('OK\r\n@@HH@@ED2@@END@@\x04\x04>')
    }})}
  vi.stubGlobal('navigator',{serial:{requestPort:vi.fn().mockResolvedValue(port)}});vi.stubGlobal('isSecureContext',true)
  return {port,sent,handshakes,unplug:()=>out.error(new Error('gone'))}
}
it('盒子正在启动时隔一会儿再发一次；一次回来多份提示也不影响后面的命令',async()=>{
  const box=slowBox(3,3),serial=await GatewaySerial.select()
  expect(box.handshakes()).toBe(3);expect(serial.connected).toBe(true)
  expect(await serial.identify()).toBe('ED2');expect(await serial.identify()).toBe('ED2')
  box.unplug();await vi.waitFor(()=>expect(serial.connected).toBe(false))
  await serial.close()
})
it('约 15 秒都没有应答才放弃，并提示断电重接',async()=>{
  vi.useFakeTimers()
  try{
    const box=slowBox(0),result=GatewaySerial.select().catch((e:Error)=>e.message)
    await vi.advanceTimersByTimeAsync(14000);expect(box.port.close).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2000)
    expect(await result).toBe('盒子没有应答，请把盒子的电源和 USB 线都拔掉，等 10 秒再接上，然后重新连接。')
    expect(box.handshakes()).toBe(15);expect(box.port.close).toHaveBeenCalledOnce()
  }finally{vi.useRealTimers()}
})
it.each(['范围失效','关闭','断线'])('等待应答时%s，立即停止，不再发送',async mode=>{
  vi.useFakeTimers()
  try{
    let allowed=true
    const box=slowBox(0),serial=await GatewaySerial.choosePort()
    const result=serial.activate(()=>{if(!allowed)throw new Error('scope')}).catch((e:Error)=>e.message)
    await vi.advanceTimersByTimeAsync(1500);expect(box.handshakes()).toBe(2)
    if(mode==='范围失效')allowed=false;else if(mode==='关闭')void serial.close();else box.unplug()
    await vi.advanceTimersByTimeAsync(1000)
    expect(await result).toBe(mode==='范围失效'?'scope':'设备响应超时或连接中断，请重新选择盒子后继续。')
    expect(box.handshakes()).toBe(2);expect(box.port.close).toHaveBeenCalledOnce()
  }finally{vi.useRealTimers()}
})
