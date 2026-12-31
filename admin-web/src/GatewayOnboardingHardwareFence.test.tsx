import {webcrypto} from 'node:crypto'
import {act,fireEvent,screen,waitFor} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {renderPond as render,testUnit} from './test/pondScope'
import Harness from './test/OnboardingHarness'
import {AdminPondScope} from './AdminPondContext'
import type {Station} from './types'
import {readFileSync} from 'node:fs'
import {ED1,ED2} from './test/boxModelFixtures'
import {fakeBox,fakeInstallation,renderedConfig,unhex} from './test/gatewayDevice'
const api=vi.hoisted(()=>({read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:{mode:'api',...api}}))
const station={id:'base-a',code:'A',name:'甲基地'} as Station
const session={unit_id:testUnit,control_eligible:false,assignment_basis:'REGISTERED_PLAN',id:'session-a',gateway_id:'gateway-a',station_id:'base-a',name:'新盒子',install_position:'',phase:'DRAFT',version:1,error_code:null,ready_at:null,initial_access:true}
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
const lookup=(path:string)=>path.startsWith('/gateway-onboardings/lookup')
beforeEach(()=>{vi.stubGlobal('crypto',webcrypto);vi.stubGlobal('isSecureContext',true);port=fakePort();requestPort=vi.fn().mockResolvedValue(port);vi.stubGlobal('navigator',{serial:{requestPort}});api.read.mockReset().mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[ED1]:[]);api.mutate.mockReset().mockResolvedValue({state:'NEW'})})
afterEach(()=>vi.unstubAllGlobals())
async function connect(){await waitFor(()=>expect(screen.queryByText('记录：读取中')).not.toBeInTheDocument());fireEvent.click(screen.getByRole('button',{name:'连接'}))}
it.each(['换塘','离页'])('安装程序名单还没读到时%s：选过的串口不打开、不写',async mode=>{
  let finish!:(value:unknown)=>void
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?new Promise(resolve=>{finish=resolve}):[])
  const view=render(<Harness station={station} roles={['ORG_ADMIN']}/>);await connect();await waitFor(()=>expect(finish).toBeTypeOf('function'))
  if(mode==='离页')view.unmount();else view.rerender(<Harness station={{...station,id:'base-b'}} roles={['ORG_ADMIN']}/>)
  await act(async()=>finish([ED1]))
  expect(requestPort).toHaveBeenCalledOnce();expect(port.open).not.toHaveBeenCalled();expect(port.writer.write).not.toHaveBeenCalled();expect(api.mutate).not.toHaveBeenCalled()
})
it('名单读到以后才打开真实串口，先停下盒子里的程序再认盒子',async()=>{
  const view=render(<Harness station={station} roles={['ORG_ADMIN']}/>);await connect()
  await waitFor(()=>expect(api.mutate).toHaveBeenCalledOnce())
  expect(port.open).toHaveBeenCalledWith({baudRate:115200});expect(new TextDecoder().decode(port.writer.write.mock.calls[0][0])).toBe('\r\x03\x03\x01')
  expect(api.mutate.mock.calls[0][0]).toContain('/lookup?unit_id='+testUnit)
  view.unmount()
})
it('open已在等待时离页，返回后关闭端口且不发CTRL-C/探测/安装',async()=>{
  let finish!:()=>void;port.open.mockImplementation(()=>new Promise<void>(resolve=>{finish=resolve}))
  const view=render(<Harness station={station} roles={['ORG_ADMIN']}/>);await connect();await waitFor(()=>expect(port.open).toHaveBeenCalledOnce());view.unmount()
  await act(async()=>finish());expect(port.writer.write).not.toHaveBeenCalled();expect(port.close).toHaveBeenCalledOnce();expect(api.mutate).not.toHaveBeenCalled()
})
it('名单还没读到时权限变了：选过的串口不打开、不写',async()=>{
  let finish!:(value:unknown)=>void
  api.read.mockImplementation(async(path:string)=>path.startsWith('/ponds?')?{station_id:'base-a',items:[{unit_id:testUnit,station_id:'base-a',organization_id:'org-a',code:'34',name:'34号塘',status:'ACTIVE'}],has_more:false,read_only:true}:path.startsWith('/gateway-install')?new Promise(resolve=>{finish=resolve}):[])
  render(<AdminPondScope station={{...station,organizationId:'org-a',status:'ACTIVE'}} operation="gateway_create" loadGateways={false}>{()=> <Harness station={station} roles={['ORG_ADMIN']}/>}</AdminPondScope>)
  await screen.findByRole('option',{name:'塘口 · 34号塘'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:testUnit}});await connect();await waitFor(()=>expect(finish).toBeTypeOf('function'))
  act(()=>window.dispatchEvent(new Event('huahai-permissions-changed')))
  await act(async()=>finish([ED1]))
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
  const installation=await fakeInstallation({uid:kind==='ED2'?'0211223344a5':'aabbccddeeff',config,lte:kind==='ED2'})
  let current:typeof session|null=null
  api.read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?bundles:path.startsWith('/gateway-onboardings/session-a?')?current:current?[current]:[])
  api.mutate.mockImplementation(async(path:string)=>{
    if(lookup(path))return current&&current.phase!=='DRAFT'?{state:'IN_PROGRESS_MINE',session_id:'session-a',unit_id:testUnit}:{state:'NEW'}
    if(path==='/gateway-onboardings')return current={...session}
    const step=path.split('/')[3].split('?')[0];current=current!
    current={...current,version:current.version+1,phase:({probe:'DETECTED',prepare:'INSTALL_READY',delivery:'INSTALLING','installation-report':'WAITING_DEVICE'} as Record<string,string>)[step]??current.phase}
    return step==='delivery'?{session:current,installation}:current
  })
  const network=vi.fn();vi.stubGlobal('fetch',network)
  render(<Harness station={station} roles={['ORG_ADMIN']}/>);await connect()
  return {box,config,network,body:(step:string)=>api.mutate.mock.calls.find(([path])=>path.includes('/'+step+'?'))?.[2]}
}
const ready=()=>screen.findByText(/\|闲\|已连接/)
const install=()=>fireEvent.click(screen.getByRole('button',{name:'安装'}))
function fill(value:typeof wifi){fireEvent.change(screen.getByLabelText(/^WiFi 名称/),{target:{value:value.ssid}});fireEvent.change(screen.getByLabelText(/^WiFi 密码/),{target:{value:value.password}})}
const deviceConfig=async(box:Awaited<ReturnType<typeof fakeBox>>)=>unhex((await box.snapshot()).files['device_config.py']??'')

it('装 ED2：整个流程走完，WiFi 名称和密码只经串口，不进任何请求、存储、日志和页面',async()=>{
  const logs=(['log','info','warn','error','debug'] as const).map(level=>vi.spyOn(console,level))
  const {box,network,body}=await page('ED2')
  await ready();expect(screen.getByText('型号：ED2 V1')).toBeInTheDocument()
  fill(wifi);install()
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(body('probe')).toMatchObject({hardware:'ED2-V1',vendor_firmware:'0.1.1',uname_machine:ED2.uname_machine,uid:'0211223344a5'})
  expect(body('prepare')).toMatchObject({bundle_id:'bundle-ed2'})
  expect(await deviceConfig(box)).toContain('WIFI_SSID = '+JSON.stringify(wifi.ssid)+'\nWIFI_PASSWORD = '+JSON.stringify(wifi.password)+'\n')
  const secrets=[wifi.ssid,wifi.password].flatMap(s=>[s,JSON.stringify(s).slice(1,-1),encodeURIComponent(s)])
  const seen=JSON.stringify([api.read.mock.calls,api.mutate.mock.calls,logs.flatMap(log=>log.mock.calls.map(String))])+Object.entries({...sessionStorage,...localStorage})+document.documentElement.outerHTML
  for(const secret of secrets){expect(seen).not.toContain(secret);expect(seen).not.toContain(JSON.stringify(secret).slice(1,-1))}
  expect(network).not.toHaveBeenCalled()
  expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument()
  logs.forEach(log=>log.mockRestore())
},30000)
it('装 ED2 选 4G：没试通就一个文件都不写；试通后不填 WiFi 也能装完，盒子第一次启动就用 4G',async()=>{
  const {box,body}=await page('ED2',{lte:{on:true,sim:false,signal:20,dial:true,platform:true}})
  await ready();fireEvent.click(screen.getByRole('button',{name:'用 4G'}));install()
  expect(await screen.findByText(/没读到 SIM 卡/,{}, {timeout:20000})).toBeInTheDocument()
  expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py']);expect(body('delivery')).toBeUndefined()
  await box.set({lte:{on:true,sim:true,signal:20,dial:true,platform:true}});install()
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:30000})
  const {files}=await box.snapshot(),state=JSON.parse(unhex(files['network_settings.json']))
  expect(state.current).toEqual({version:1,primary:'LTE',backup:false,lte:{apn:''},wifi:null})
  expect(state.config_mark).toMatch(/^[0-9a-f]{64}$/)
  expect(await deviceConfig(box)).toContain('WIFI_SSID = "no-wifi-')
},60000)
it('名单外的型号：一个文件都不写，也不碰网络和平台',async()=>{
  const {box}=await page('ED2',{machine:'HaaS506-ED2 module V0.1.2 NONE with ESP32S31'})
  expect(await screen.findByRole('alert')).toHaveTextContent('这台盒子的型号或厂家固件还没有核对过，不能自动安装')
  expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py']);expect((await box.snapshot()).network).toEqual([])
  expect(api.mutate).not.toHaveBeenCalled()
})
it.each([ED1.uname_machine,'HaaS506-ED1 module V2.1.6 rev2 with ESP32S3'])('装 ED1 和以前一样（%s）：没有 WiFi 一步，不碰 network，写入的就是下发的配置',async machine=>{
  const {box,config,body}=await page('ED1',{machine})
  expect(screen.queryByLabelText(/^WiFi/)).not.toBeInTheDocument()
  await ready();install()
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(body('probe')?.uname_machine).toBe(machine===ED1.uname_machine?machine:undefined);expect(body('prepare')).toMatchObject({bundle_id:'bundle-ed1'})
  expect(await deviceConfig(box)).toBe(config);expect((await box.snapshot()).network).toEqual([])
},30000)
it.each([[{...wifi,ssid:'nowhere'},'没搜到这个 WiFi（要 2.4G，且不能隐藏名称）'],[{...wifi,password:'wrong-password'},'WiFi 密码不对，或信号太弱']])('盒子连不上 WiFi 就停住，什么都不写，改好后接着装：%#',async(wrong,message)=>{
  const {box,body}=await page('ED2');await ready();fill(wrong)
  install()
  expect(await screen.findByText(message)).toHaveAttribute('role','alert')
  expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py']);expect(body('prepare')).toBeUndefined()
  expect(box.port.close).not.toHaveBeenCalled()
  fill(wifi);expect(screen.queryByText(message)).not.toBeInTheDocument()
  install()
  await waitFor(()=>expect(body('prepare')).toBeTruthy())
},30000)
it('填了密码后拔掉 USB 或取消：回到连接这一步，密码不保留',async()=>{
  const {box}=await page('ED2');await ready();fill(wifi)
  act(()=>box.unplug())
  expect(await screen.findByText('盒子连接已中断，请重新连接盒子。')).toBeInTheDocument()
  expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'连接'}))
  expect(await screen.findByLabelText(/^WiFi 密码/)).toHaveValue('')
  fill(wifi);fireEvent.click(screen.getByRole('button',{name:'选择'}))
  await waitFor(()=>expect(screen.queryByLabelText(/^WiFi 密码/)).not.toBeInTheDocument())
})
it('准备身份的请求没收到回应：不关串口、不让盒子重启，WiFi 还在，再点一次就装完',async()=>{
  const {box,body}=await page('ED2');await ready();fill(wifi)
  const answer=api.mutate.getMockImplementation()!
  let lost=false
  api.mutate.mockImplementation(async(path:string)=>{const reply=await answer(path);if(path.includes('/prepare?')&&!lost){lost=true;throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}}return reply})
  install()
  expect(await screen.findByRole('alert')).toHaveTextContent('请检查网络后重试')
  expect(box.port.close).not.toHaveBeenCalled();expect(Object.keys((await box.snapshot()).files)).toEqual(['boot.py'])
  expect(screen.getByLabelText(/^WiFi 名称/)).toHaveValue(wifi.ssid);expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue(wifi.password)
  await ready()
  install()
  await waitFor(()=>expect(body('installation-report')).toMatchObject({success:true}),{timeout:20000})
  expect(box.port.open).toHaveBeenCalledOnce()
  expect(await deviceConfig(box)).toContain('WIFI_SSID = '+JSON.stringify(wifi.ssid))
},30000)
