import {webcrypto} from 'node:crypto'
import {act,fireEvent,screen,waitFor,within} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {renderPond as render,testUnit} from './test/pondScope'
import Workspace from './GatewayOnboardingWorkspace'
import {AdminPondScope} from './AdminPondContext'
import type {Station} from './types'
import {readFileSync} from 'node:fs'
import {ED1,ED2} from './test/boxModelFixtures'
import {fakeBox,fakeInstallation,renderedConfig,unhex} from './test/gatewayDevice'
const api=vi.hoisted(()=>({read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:{mode:'api',...api}}))
const station={id:'base-a',code:'A',name:'甲基地'} as Station
const session={unit_id:testUnit,control_eligible:false,assignment_basis:'REGISTERED_PLAN',id:'session-a',gateway_id:'gateway-a',station_id:'base-a',name:'本人新盒',install_position:'',phase:'DRAFT',version:1,error_code:null,ready_at:null,initial_access:true}
function fakePort(){
  let receive:((value:{done:boolean;value?:Uint8Array})=>void)|undefined,buffer:Uint8Array[]=[],ended=false
  const enqueue=(value:string)=>{const bytes=new TextEncoder().encode(value);if(receive){const done=receive;receive=undefined;done({done:false,value:bytes})}else buffer.push(bytes)}
  let command=''
  const writer={write:vi.fn(async(bytes:Uint8Array)=>{const value=new TextDecoder().decode(bytes);if(value==='\r\x03\x03\x01'){enqueue('raw REPL; CTRL-B to exit\r\n>');return}
    command+=value;if(!command.endsWith('\x04'))return;const whole=command;command=''
    if(whole.includes('import os, machine'))enqueue('OK\r\n@@HH@@'+JSON.stringify({uname_machine:ED1.uname_machine,vendor_firmware:'2.1.6',uid:'synthetic-uid',free_bytes:1000000,existing_identity:false})+'@@END@@\x04\x04>');else if(whole.includes('os.uname().machine'))enqueue('OK\r\n@@HH@@'+ED1.uname_machine+'@@END@@\x04\x04>')}),releaseLock:vi.fn()}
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



// —— 真实 GatewaySerial + 会执行命令的假盒子，走完整个页面流程
const bundles=[{...ED1,bundle_id:'bundle-ed1',version:'1.1.0'},{...ED2,bundle_id:'bundle-ed2',version:'2.0.0'}]
const wifi={ssid:'果园-$&-测试',password:`syn'th"etic\\1`}
const boxes:Array<()=>Promise<void>>=[]
afterEach(async()=>{for(const dispose of boxes.splice(0))await dispose()})
async function page(kind:'ED1'|'ED2',state:object={}){
  const box=await fakeBox(kind);boxes.push(box.dispose);await box.set({wifi,...state})
  const template=readFileSync('../firmware/ed1_v2/config.v2.example.py','utf8')
  const config=renderedConfig(template,kind==='ED2'?'WIFI':'LTE')
  const installation=await fakeInstallation({uid:kind==='ED2'?'0211223344a5':'aabbccddeeff',config})
  let current={...session}
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?bundles:path.startsWith('/gateway-onboardings/session-a?')?current:[current])
  api.mutate.mockImplementation(async(path:string)=>{
    const step=path.split('/')[3].split('?')[0]
    current={...current,version:current.version+1,phase:({probe:'DETECTED',prepare:'INSTALL_READY',delivery:'INSTALLING','installation-report':'WAITING_DEVICE'} as Record<string,string>)[step]??current.phase}
    return step==='delivery'?{session:current,installation}:current
  })
  const network=vi.fn();vi.stubGlobal('fetch',network)
  const view=render(<Workspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);await connect()
  return {box,config,network,view,body:(step:string)=>api.mutate.mock.calls.find(([path])=>path.includes('/'+step+'?'))?.[2]}
}
async function choose(bundle:string){
  fireEvent.change(await screen.findByLabelText('安装版本'),{target:{value:bundle}})
  fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'))
}
function fill(value:typeof wifi){fireEvent.change(screen.getByLabelText(/^WiFi 名称/),{target:{value:value.ssid}});fireEvent.change(screen.getByLabelText(/^WiFi 密码/),{target:{value:value.password}})}
const deviceConfig=async(box:Awaited<ReturnType<typeof fakeBox>>)=>unhex((await box.snapshot()).files['device_config.py']??'')

it('装 ED2：整个流程走完，WiFi 名称和密码只经串口，不进任何请求、存储、日志和页面',async()=>{
  const logs=(['log','info','warn','error','debug'] as const).map(level=>vi.spyOn(console,level))
  const {box,network,body}=await page('ED2')
  await screen.findByText(/已检测：ED2 V1（WiFi，485 × 2）/)
  expect(within(await screen.findByLabelText('安装版本')).getAllByRole('option').map(o=>o.textContent)).toEqual(['请选择已核验版本','2.0.0 · ED2 V1（WiFi，485 × 2）'])
  expect(body('probe')).toMatchObject({hardware:'ED2-V1',vendor_firmware:'0.1.1',uname_machine:ED2.uname_machine,uid:'0211223344a5'})
  await choose('bundle-ed2');fill(wifi)
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(await deviceConfig(box)).toContain('WIFI_SSID = '+JSON.stringify(wifi.ssid)+'\nWIFI_PASSWORD = '+JSON.stringify(wifi.password)+'\n')
  const secrets=[wifi.ssid,wifi.password].flatMap(s=>[s,JSON.stringify(s).slice(1,-1),encodeURIComponent(s)])
  const seen=JSON.stringify([api.read.mock.calls,api.mutate.mock.calls,logs.flatMap(log=>log.mock.calls.map(String))])+Object.entries({...sessionStorage,...localStorage})+document.documentElement.outerHTML
  for(const secret of secrets){expect(seen).not.toContain(secret);expect(seen).not.toContain(JSON.stringify(secret).slice(1,-1))}
  expect(network).not.toHaveBeenCalled()
  expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument()
  logs.forEach(log=>log.mockRestore())
},30000)
it('名单外的型号：一个文件都不写，也不碰网络和平台',async()=>{
  const {box}=await page('ED2',{machine:'HaaS506-ED2 module V0.1.2 NONE with ESP32S31'})
  expect(await screen.findByRole('alert')).toHaveTextContent('这台盒子的型号或厂家固件还没有核对过，不能自动安装')
  expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py']);expect((await box.snapshot()).network).toEqual([])
  expect(api.mutate).not.toHaveBeenCalled()
})
it.each([ED1.uname_machine,'HaaS506-ED1 module V2.1.6 rev2 with ESP32S3'])('装 ED1 和以前一样（%s）：没有 WiFi 一步，不碰 network，写入的就是下发的配置',async machine=>{
  const {box,config,body}=await page('ED1',{machine})
  expect(within(await screen.findByLabelText('安装版本')).getAllByRole('option').map(o=>o.textContent)).toEqual(['请选择已核验版本','1.1.0 · ED1 V2（4G，485 × 1）'])
  expect(screen.queryByLabelText(/^WiFi/)).not.toBeInTheDocument()
  expect(body('probe')?.uname_machine).toBe(machine===ED1.uname_machine?machine:undefined)
  await choose('bundle-ed1');fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(await deviceConfig(box)).toBe(config);expect((await box.snapshot()).network).toEqual([])
},30000)
it.each([[{...wifi,ssid:'nowhere'},'没搜到这个 WiFi（要 2.4G，且不能隐藏名称）'],[{...wifi,password:'wrong-password'},'WiFi 密码不对，或信号太弱']])('盒子连不上 WiFi 就停住，什么都不写，改好后接着装：%#',async(wrong,message)=>{
  const {box,body}=await page('ED2');await choose('bundle-ed2');fill(wrong)
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  expect(await screen.findByText(message)).toHaveAttribute('role','alert')
  expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py']);expect(body('prepare')).toBeUndefined()
  expect(box.port.close).not.toHaveBeenCalled()
  fill(wifi);expect(screen.queryByText(message)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  await waitFor(()=>expect(body('prepare')).toBeTruthy())
},30000)
it('填了密码后拔掉 USB 或取消：回到连接这一步，密码不保留',async()=>{
  const {box}=await page('ED2');await choose('bundle-ed2');fill(wifi)
  act(()=>box.unplug())
  expect(await screen.findByText('盒子连接已中断，请重新连接盒子。')).toBeInTheDocument()
  expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}))
  expect(await screen.findByLabelText(/^WiFi 密码/)).toHaveValue('')
  fill(wifi);fireEvent.click(screen.getByRole('button',{name:'取消本次接入'}))
  await waitFor(()=>expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument())
})
it('准备身份的请求没收到回应：不关串口、不让盒子重启，WiFi 还在，再点一次就装完',async()=>{
  const {box,body}=await page('ED2');await choose('bundle-ed2');fill(wifi)
  const answer=api.mutate.getMockImplementation()!
  api.mutate.mockImplementationOnce(async(path:string)=>{await answer(path);throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}})
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('请检查网络后重试')
  expect(box.port.close).not.toHaveBeenCalled();expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py'])
  expect(screen.getByLabelText(/^WiFi 名称/)).toHaveValue(wifi.ssid);expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue(wifi.password)
  await waitFor(()=>expect(screen.getByRole('button',{name:'安装并接入'})).toBeEnabled())
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(box.port.open).toHaveBeenCalledOnce()
  expect(await deviceConfig(box)).toContain('WIFI_SSID = '+JSON.stringify(wifi.ssid))
},30000)
