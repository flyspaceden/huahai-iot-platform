import {webcrypto} from 'node:crypto'
import {act,fireEvent,screen,waitFor} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {renderPond as render,testUnit} from './test/pondScope'
import Workspace from './GatewayOnboardingWorkspace'
import {AdminPondScope} from './AdminPondContext'
import type {Station} from './types'
const api=vi.hoisted(()=>({read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:{mode:'api',...api}}))
const station={id:'base-a',code:'A',name:'甲基地'} as Station
const session={unit_id:testUnit,control_eligible:false,assignment_basis:'REGISTERED_PLAN',id:'session-a',gateway_id:'gateway-a',station_id:'base-a',name:'本人新盒',install_position:'',phase:'DRAFT',version:1,error_code:null,ready_at:null,initial_access:true}
function fakePort(){
  let receive:((value:{done:boolean;value?:Uint8Array})=>void)|undefined,buffer:Uint8Array[]=[],ended=false
  const enqueue=(value:string)=>{const bytes=new TextEncoder().encode(value);if(receive){const done=receive;receive=undefined;done({done:false,value:bytes})}else buffer.push(bytes)}
  const writer={write:vi.fn(async(bytes:Uint8Array)=>{const value=new TextDecoder().decode(bytes);if(value==='\r\x03\x03\x01')enqueue('raw REPL; CTRL-B to exit\r\n>');else if(value.includes('import os, machine'))enqueue('OK'+JSON.stringify({hardware:'ED1-V2',vendor_firmware:'2.1.6',uid:'synthetic-uid',free_bytes:1000000,existing_identity:false})+'\x04\x04>')}),releaseLock:vi.fn()}
  const reader={read:vi.fn(()=>buffer.length?Promise.resolve({done:false,value:buffer.shift()}):ended?Promise.resolve({done:true}):new Promise(resolve=>{receive=resolve})),cancel:vi.fn(async()=>{ended=true;receive?.({done:true});receive=undefined}),releaseLock:vi.fn()}
  return {open:vi.fn().mockResolvedValue(undefined),close:vi.fn().mockResolvedValue(undefined),readable:{getReader:()=>reader},writable:{getWriter:()=>writer},writer}
}
let port:ReturnType<typeof fakePort>,requestPort:ReturnType<typeof vi.fn>
beforeEach(()=>{vi.stubGlobal('crypto',webcrypto);vi.stubGlobal('isSecureContext',true);port=fakePort();requestPort=vi.fn().mockResolvedValue(port);vi.stubGlobal('navigator',{serial:{requestPort}});api.read.mockReset().mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:[session]);api.mutate.mockReset().mockResolvedValue({...session,phase:'DETECTED',version:2})})
afterEach(()=>vi.unstubAllGlobals())
async function connect(){fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}))}
it.each(['READY','FORBIDDEN','INVALID'])('真实GatewaySerial在fresh %s前只选择端口，绝不open或写停止命令',async state=>{
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-a?')?state==='READY'?{...session,phase:'READY',version:2}:state==='INVALID'?{...session,gateway_id:'different-gateway'}:Promise.reject({reasonCode:'FUNCTION_FORBIDDEN'}):[session])
  render(<Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);await connect()
  await waitFor(()=>expect(document.querySelector('.onboarding-state')?.textContent==='网关已就绪'||screen.queryByRole('alert')).toBeTruthy())
  expect(requestPort).toHaveBeenCalledOnce();expect(port.open).not.toHaveBeenCalled();expect(port.writer.write).not.toHaveBeenCalled();expect(api.mutate).not.toHaveBeenCalled()
})
it.each(['换塘','离页','停止'])('freshGET待返回时%s使原选择失效，0open/0write',async mode=>{
  let finish!:(value:unknown)=>void
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-a?')?new Promise(resolve=>{finish=resolve}):[session])
  const view=render(<Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);await connect();await waitFor(()=>expect(finish).toBeTypeOf('function'))
  if(mode==='离页')view.unmount();else if(mode==='停止')fireEvent.click(screen.getByRole('button',{name:'停止现场操作'}));else view.rerender(<Workspace station={{...station,id:'base-b'}} roles={['ORG_ADMIN']} onReady={vi.fn()}/>)
  await act(async()=>finish(session))
  expect(port.open).not.toHaveBeenCalled();expect(port.writer.write).not.toHaveBeenCalled();expect(api.mutate).not.toHaveBeenCalled()
})
it('freshGET通过后才激活真实串口，open与每次固定命令保持授权栅栏',async()=>{
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-a?')?session:[session])
  const view=render(<Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);await connect()
  await waitFor(()=>expect(api.mutate).toHaveBeenCalledOnce())
  expect(port.open).toHaveBeenCalledWith({baudRate:115200});expect(new TextDecoder().decode(port.writer.write.mock.calls[0][0])).toBe('\r\x03\x03\x01')
  expect(api.mutate.mock.calls[0][0]).toContain('initial=true');expect(api.mutate.mock.calls[0][0]).toContain('unit_id='+testUnit)
  view.unmount()
})
it('open已在等待时离页，返回后关闭端口且不发CTRL-C/探测/安装',async()=>{
  let finish!:()=>void;port.open.mockImplementation(()=>new Promise<void>(resolve=>{finish=resolve}))
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-a?')?session:[session])
  const view=render(<Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);await connect();await waitFor(()=>expect(port.open).toHaveBeenCalledOnce());view.unmount()
  await act(async()=>finish());expect(port.writer.write).not.toHaveBeenCalled();expect(port.close).toHaveBeenCalledOnce();expect(api.mutate).not.toHaveBeenCalled()
})
it('真实塘scope同步撤权使待返回会话失效，选过端口仍0open/0write',async()=>{
  let finish!:(value:unknown)=>void
  api.read.mockImplementation(async(path:string)=>path.startsWith('/ponds?')?{station_id:'base-a',items:[{unit_id:testUnit,station_id:'base-a',organization_id:'org-a',code:'34',name:'34号塘',status:'ACTIVE'}],has_more:false,read_only:true}:path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-a?')?new Promise(resolve=>{finish=resolve}):[session])
  render(<AdminPondScope station={{...station,organizationId:'org-a',status:'ACTIVE'}} operation="gateway_create" loadGateways={false}>{()=> <Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>}</AdminPondScope>)
  await screen.findByRole('option',{name:'塘口 · 34号塘'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:testUnit}});await connect();await waitFor(()=>expect(finish).toBeTypeOf('function'))
  act(()=>window.dispatchEvent(new Event('huahai-permissions-changed')))
  await act(async()=>finish(session))
  expect(port.open).not.toHaveBeenCalled();expect(port.writer.write).not.toHaveBeenCalled();expect(api.mutate).not.toHaveBeenCalled()
})


