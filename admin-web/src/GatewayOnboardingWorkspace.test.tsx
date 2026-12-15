import {StrictMode} from 'react'
import {PermissionContext} from './PermissionContext'
import {renderPond as render,PondTestBoundary,testUnit,testPondQuery} from './test/pondScope'
import { webcrypto } from 'node:crypto'
import { act, fireEvent, render as renderPlain, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import GatewayOnboardingWorkspace, { useGatewayOnboarding } from './GatewayOnboardingWorkspace'
import type { Station } from './types'
import {gatewayCreateStorageKey} from './gatewayOnboardingRecovery'

const { read, mutate, select, serial } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn(), select: vi.fn(), serial: { connected: true, activate:vi.fn(),identify: vi.fn(),probe: vi.fn(), install: vi.fn(), close: vi.fn() } }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('./gatewaySerial', () => ({ GatewaySerial: { supported: () => true, choosePort: select } }))
const ed1Bundle = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: 'HaaS506-ED1 module V2.1.6 with ESP32S3', min_free_bytes: 524288 }
const station = { id: 'station-1', code: 'S1', name: '甲基地',organizationId:'org-1' } as Station
const base = {unit_id:testUnit,control_eligible:false,assignment_basis:'REGISTERED_PLAN', id: 'session-1', gateway_id: 'gw-1', station_id: 'station-1', name: '新盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, ready_at: null }
beforeEach(() => {
  sessionStorage.clear();serial.connected=true
  vi.clearAllMocks();read.mockReset();mutate.mockReset();select.mockReset();serial.activate.mockReset().mockImplementation(async(assertCurrent?:()=>void)=>{assertCurrent?.();return serial});serial.probe.mockReset();serial.close.mockReset()
  vi.stubGlobal('crypto', webcrypto)
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-install') ? [{ ...ed1Bundle, bundle_id: 'bundle-1', version: '1.1.0' }] : [])
  select.mockResolvedValue(serial)
  serial.probe.mockResolvedValue({ hardware: 'ED1-V2', vendor_firmware: '2.1.6', uid: 'abcdef123456', free_bytes: 1000000, existing_identity: false })
  serial.identify.mockResolvedValue('HaaS506-ED1 module V2.1.6 with ESP32S3')
  serial.close.mockResolvedValue(undefined)
})
afterEach(() => vi.unstubAllGlobals())
it('接入进度读取失败后成功刷新清除旧读错误，不误称创建结果未知', async () => {
 let failing = true
 read.mockImplementation(async (path: string) => {
  if (path.startsWith('/gateway-install')) return []
  if (failing) throw { reasonCode: 'ONBOARDING_UNAVAILABLE' }
  return [{ ...base, initial_access: true }]
 })
 initialPage()
 expect(await screen.findByText('接入进度读取失败，请刷新进度。')).toBeVisible()
 failing = false
 fireEvent.click(screen.getByRole('button', { name: '刷新进度' }))
 await screen.findByRole('button', { name: '查看并继续' })
 expect(screen.queryByText('接入进度读取失败，请刷新进度。')).not.toBeInTheDocument()
 expect(mutate).not.toHaveBeenCalled()
})
it('读取错误恢复只清读取提示，不覆盖未解决的串口操作错误', async () => {
 let failing = false
 read.mockImplementation(async (path: string) => {
  if (path.startsWith('/gateway-install')) return []
  if (failing) throw { reasonCode: 'ONBOARDING_UNAVAILABLE' }
  return path.includes('session-1?') ? { ...base, initial_access: true } : [{ ...base, initial_access: true }]
 })
 select.mockRejectedValueOnce(new DOMException('TEST_ONLY_SERIAL_DENIED', 'SecurityError'))
 initialPage()
 fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
 fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
 await screen.findByText(/浏览器未允许访问盒子串口/)
 failing = true
 fireEvent.click(screen.getByRole('button', { name: '刷新进度' }))
 await screen.findByText('接入进度读取失败，请刷新进度。')
 failing = false
 fireEvent.click(screen.getByRole('button', { name: '刷新进度' }))
 await waitFor(() => expect(screen.queryByText('接入进度读取失败，请刷新进度。')).not.toBeInTheDocument())
 expect(screen.getByText(/浏览器未允许访问盒子串口/)).toBeVisible()
 expect(mutate).not.toHaveBeenCalled()
})
it('安装版本读取失败不阻止会话进度更新，已READY不再读取安装包或保留其错误',async()=>{
 let ready=false
 read.mockImplementation(async(path:string)=>{
  if(path.startsWith('/gateway-install'))throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}
  return [{...base,initial_access:true,phase:ready?'READY':'WAITING_DEVICE',version:ready?3:2}]
 })
 initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}))
 await screen.findByText(/安装版本暂未读取/)
 ready=true;const before=read.mock.calls.filter(([path])=>path.startsWith('/gateway-install')).length
 fireEvent.click(screen.getByRole('button',{name:'刷新进度'}))
 await waitFor(()=>expect(screen.getAllByText('网关已就绪').length).toBeGreaterThan(0))
 expect(read.mock.calls.filter(([path])=>path.startsWith('/gateway-install'))).toHaveLength(before)
 expect(screen.queryByText(/安装版本暂未读取/)).not.toBeInTheDocument()
 expect(select).not.toHaveBeenCalled();expect(mutate).not.toHaveBeenCalled()
})
it('创建已提交但丢回执后刷新，只能明确重放本人原key，不产生第二个盒子或自动触发串口',async()=>{
 let created:typeof base|null=null
 const requests=new Map<string,typeof base>()
 let lost=true
 read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:created?[{...created,initial_access:true}]:[])
 mutate.mockImplementation(async(_path:string,_method:string,body:Record<string,unknown>,options:{idempotencyKey:string})=>{
  if(!requests.has(options.idempotencyKey))requests.set(options.idempotencyKey,{...base,name:String(body.name),install_position:String(body.install_position)})
  created=requests.get(options.idempotencyKey)!
  if(lost){lost=false;throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}}
  return created
 })
 const page=()=>render(<PermissionContext.Provider value={createAccess}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} accountId="operator-1" onReady={vi.fn()}/></PermissionContext.Provider>)
 const first=page();fireEvent.change(await screen.findByLabelText(/^网关名称/),{target:{value:'恢复同一只盒子'}})
 fireEvent.click(screen.getByRole('button',{name:'创建接入档案'}));await screen.findByRole('button',{name:'确认上次创建'})
 expect(screen.getByLabelText(/^网关名称/)).toBeDisabled()
 const sent=mutate.mock.calls[0];first.unmount()
 const second=page();expect(await screen.findByLabelText(/^网关名称/)).toHaveValue('恢复同一只盒子')
 expect(mutate).toHaveBeenCalledOnce();expect(screen.getByLabelText(/^网关名称/)).toBeDisabled()
 fireEvent.click(screen.getByRole('button',{name:'确认上次创建'}));await screen.findByRole('button',{name:'连接并检测盒子'})
 expect(mutate.mock.calls[1]).toEqual(sent);expect(requests.size).toBe(1)
 expect(select).not.toHaveBeenCalled();expect(serial.install).not.toHaveBeenCalled()
 expect(sessionStorage.getItem(gatewayCreateStorageKey({accountId:'operator-1',organizationId:'org-1',stationId:'station-1',unitId:testUnit}))).toBeNull()
 second.unmount()
})
it('恢复存储不可写时不发创建；损坏记录不会被清掉后另建',async()=>{
 const set=vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw new Error('blocked')})
 const first=render(<PermissionContext.Provider value={createAccess}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} accountId="operator-1" onReady={vi.fn()}/></PermissionContext.Provider>)
 fireEvent.change(await screen.findByLabelText(/^网关名称/),{target:{value:'不丢请求'}});fireEvent.click(screen.getByRole('button',{name:'创建接入档案'}))
 expect(await screen.findByRole('alert')).toHaveTextContent('恢复记录暂不能保存，本次未提交')
 expect(mutate).not.toHaveBeenCalled();first.unmount();set.mockRestore()
 const key=gatewayCreateStorageKey({accountId:'operator-1',organizationId:'org-1',stationId:'station-1',unitId:testUnit})
 sessionStorage.setItem(key,'{')
 render(<PermissionContext.Provider value={createAccess}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} accountId="operator-1" onReady={vi.fn()}/></PermissionContext.Provider>)
 expect(await screen.findByText(/上次盒子创建记录无法核对/)).toBeInTheDocument()
 expect(screen.getByRole('button',{name:'创建接入档案'})).toBeDisabled()
 expect(mutate).not.toHaveBeenCalled();expect(sessionStorage.getItem(key)).toBe('{')
})
it.each([
  ['choose', 'SecurityError', 'Blocked by permissions policy', '浏览器未允许访问盒子串口', ''],
  ['activate', 'NetworkError', 'Device disappeared', '盒子连接已中断', ''],
  ['activate', 'InvalidStateError', 'Failed to open serial port', '盒子连接已中断', ''],
  ['choose', 'Error', 'Unexpected native failure', '操作结果尚未确认', ''],
  ['choose', 'Error', 'Unexpected underlying failure', '操作结果尚未确认', 'constructor'],
  ['choose', 'Error', 'Unexpected underlying failure', '操作结果尚未确认', '__proto__'],
])('串口%s的%s在界面显示中文并保留原诊断', async (step, name, message, expected, code) => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings/session-1?') ? base : path.includes('initial=true') ? [] : path.startsWith('/gateway-install') ? [] : [base])
  const original = Object.assign(new Error(message), { name, ...(code ? { reasonCode: code } : {}) })
  if (step === 'choose') select.mockRejectedValueOnce(original)
  else serial.activate.mockRejectedValueOnce(original)
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(expected)
  expect(screen.getByRole('alert')).not.toHaveTextContent(message)
  expect(original.message).toBe(message); expect(original.name).toBe(name)
  expect(mutate).not.toHaveBeenCalled(); expect(serial.probe).not.toHaveBeenCalled()
  await waitFor(() => expect(screen.getByRole('button', { name: '连接并检测盒子' })).toBeEnabled())
})
it('普通管理员从名称建档，不输入节点或密钥', async () => {
  mutate.mockResolvedValue(base)
  render(<GatewayOnboardingWorkspace station={station} roles={['STATION_OPERATOR']} onReady={vi.fn()} />)
  await screen.findByRole('button', { name: '创建接入档案' })
  fireEvent.change(screen.getByLabelText(/^网关名称/), { target: { value: '新盒子' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '创建接入档案' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '创建接入档案' }))
  await screen.findByRole('button', { name: '连接并检测盒子' })
  expect(mutate).toHaveBeenCalledWith('/gateway-onboardings', 'POST', expect.objectContaining({ name: '新盒子', station_id: 'station-1', unit_id:testUnit, serial_no: null }), expect.objectContaining({ idempotencyKey: expect.any(String) }))
  expect(screen.queryByText('设备密码')).not.toBeInTheDocument()
})
it('设备检测后提交严格版本，并等待云端进度', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings/session-1?')?base:path.includes('initial=true')?[]:path.startsWith('/gateway-install') ? [] : [base])
  mutate.mockResolvedValue({ ...base, phase: 'DETECTED', version: 2 })
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateway-onboardings/session-1/probe'), 'POST', expect.objectContaining({ expected_version: 1, hardware: 'ED1-V2' }), expect.objectContaining({ version: 1 })))
})
it('已就绪由服务端状态显示，并进入新增传感器', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings/session-1?')?{...base,phase:'READY'}:path.includes('initial=true')?[]:path.startsWith('/gateway-install') ? [] : [{ ...base, phase: 'READY' }])
  const ready = vi.fn()
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={ready} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  expect(screen.getAllByText('网关已就绪').length).toBeGreaterThan(0)
  const link=screen.getByRole('link', { name: '添加传感器' });const url=new URL(link.getAttribute('href')!,'http://local')
  expect(url.pathname).toBe('/sensor-onboarding');expect(Object.fromEntries(url.searchParams)).toEqual({initial:'true',organization_id:'org-1',station_id:'station-1',unit_id:testUnit,gateway_id:'gw-1'})
  expect(ready).not.toHaveBeenCalled()
  expect(select).not.toHaveBeenCalled()
})
it('换基地立即释放旧串口并丢弃延迟检测结果', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings/session-1?')?base:path.includes('initial=true')?[]:path.startsWith('/gateway-install') ? [] : [base])
  let resolve!: (v: unknown) => void
  serial.probe.mockImplementation(() => new Promise(r => { resolve = r }))
  const { rerender } = render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  await waitFor(() => expect(serial.probe).toHaveBeenCalled())
  rerender(<GatewayOnboardingWorkspace station={{ ...station, id: 'station-2', name: '乙基地' }} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  await act(async () => resolve({ hardware: 'ED1-V2', vendor_firmware: '2.1.6' }))
  expect(serial.close).toHaveBeenCalled()
  expect(mutate).not.toHaveBeenCalled()
})
it('只读账号不创建档案，服务未配置不显示接入成功', async () => {
  read.mockRejectedValue({ reasonCode: 'ONBOARDING_NOT_CONFIGURED' })
  render(<GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()} />)
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '创建接入档案' })).not.toBeInTheDocument()
  expect(screen.queryByText('网关已就绪')).not.toBeInTheDocument()
})

const createAccess={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:create'],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateway-onboardings',method:'GET',permission_code:'gateway:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{gateway_id}',method:'PATCH',permission_code:'gateway:update',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{gateway_id}/configuration',method:'GET',permission_code:'gateway:read',surface:'BACKEND'}]}
function initialPage(){return render(<PermissionContext.Provider value={createAccess}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()}/></PermissionContext.Provider>)}
const q=(path:string)=>new URL(path,'http://local').searchParams
it('仅新增权限从本人新建事实完成首次probe/prepare，不预取全包、不借旧盒update',async()=>{let current:typeof base|null=null;read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install-bundles')?[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}]:path.startsWith('/gateway-onboardings/session-1?')?{...current!,initial_access:true}:current?[{...current,initial_access:true}]:[]);mutate.mockImplementation(async(path:string,_method:string,body:Record<string,unknown>)=>{if(path==='/gateway-onboardings')current={...base,name:String(body.name),install_position:String(body.install_position)};else if(path.includes('/probe?'))current={...base,phase:'DETECTED',version:2};else if(path.includes('/prepare?'))current={...base,phase:'PROVISIONING',version:3};return current});initialPage();await screen.findByRole('button',{name:'创建接入档案'});await act(async()=>{});expect(read.mock.calls.some(([path])=>path.startsWith('/gateway-install-bundles'))).toBe(false);expect(read.mock.calls.every(([path])=>q(path).get('initial')==='true')).toBe(true);fireEvent.change(screen.getByLabelText(/^网关名称/),{target:{value:'本人新盒'}});fireEvent.click(screen.getByRole('button',{name:'创建接入档案'}));await screen.findByRole('button',{name:'连接并检测盒子'});await waitFor(()=>expect(read.mock.calls.some(([path])=>path.startsWith('/gateway-install-bundles'))).toBe(true));for(const[path]of read.mock.calls.filter(([path])=>path.startsWith('/gateway-install-bundles'))){expect(q(path).get('session_id')).toBe(base.id);expect(q(path).get('unit_id')).toBe(testUnit);expect(q(path).get('initial')).toBe('true')}fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await screen.findByLabelText('安装版本');fireEvent.change(screen.getByLabelText('安装版本'),{target:{value:'bundle-1'}});fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'));fireEvent.click(screen.getByRole('button',{name:'安装并接入'}));await waitFor(()=>expect(document.querySelector('.onboarding-state')).toHaveTextContent('正在准备设备身份'));const calls=mutate.mock.calls.filter(([path])=>path.includes('/probe?')||path.includes('/prepare?'));expect(calls).toHaveLength(2);for(const[path]of calls){expect(q(path).get('initial')).toBe('true');expect(q(path).get('unit_id')).toBe(testUnit)}expect(calls[0][2].expected_version).toBe(1);expect(calls[1][2].expected_version).toBe(2);expect(calls[0][3].version).toBe(1);expect(calls[1][3].version).toBe(2);expect(mutate.mock.calls[0][2]).toMatchObject({station_id:'station-1',unit_id:testUnit});expect(mutate.mock.calls.some(([path])=>path==='/gateways'||path.includes('DEPLOY'))).toBe(false);expect(serial.install).not.toHaveBeenCalled()})
it('管理员重载本人初始会话也用server证明initial链，普通维护列表保留且不重复',async()=>{read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install-bundles')?[]:path.startsWith('/gateway-onboardings/session-1?')?{...base,initial_access:true}:path.includes('initial=true')?[{...base,initial_access:true}]:[base]);mutate.mockResolvedValue({...base,phase:'DETECTED',version:2});render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()}/>);expect(await screen.findAllByRole('button',{name:'查看并继续'})).toHaveLength(1);fireEvent.click(screen.getByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await waitFor(()=>expect(mutate).toHaveBeenCalledOnce());expect(q(mutate.mock.calls[0][0]).get('initial')).toBe('true');expect(q(mutate.mock.calls[0][0]).get('unit_id')).toBe(testUnit)})
it('仅新增账号可读本人READY或取消历史，不能重开旧盒或进入无权采集配置',async()=>{read.mockResolvedValue([{...base,phase:'CANCELLED',initial_access:true}]);const ui=initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));expect(screen.queryByRole('button',{name:'重新开始本台接入'})).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'连接并检测盒子'})).not.toBeInTheDocument();ui.unmount();read.mockResolvedValue([{...base,phase:'READY',ready_at:new Date().toISOString(),initial_access:true}]);initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));expect(screen.queryByRole('link',{name:'添加传感器'})).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'安装并接入'})).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled();expect(select).not.toHaveBeenCalled()})
it('初始目录没有server初始证明时拒绝显示，不推断成可修改旧盒',async()=>{read.mockResolvedValue([base]);initialPage();expect(await screen.findByRole('alert')).toHaveTextContent('接入会话归属核验未通过');expect(screen.queryByRole('button',{name:'查看并继续'})).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()})
it('初始探测前重读发现READY则只读，不能停止已完成盒子的程序',async()=>{read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.startsWith('/gateway-onboardings/session-1?')?{...base,phase:'READY',version:2,initial_access:true}:[{...base,initial_access:true}]);initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await waitFor(()=>expect(screen.getAllByText('网关已就绪').length).toBeGreaterThan(0));expect(serial.probe).not.toHaveBeenCalled();expect(mutate).not.toHaveBeenCalled();expect(serial.close).toHaveBeenCalled()})
it('初始新建回执未核实保留原内容和原key，不另建对象后继续硬件流程',async()=>{read.mockResolvedValue([]);mutate.mockResolvedValueOnce({...base,name:'保留原内容',version:0}).mockResolvedValueOnce({...base,name:'保留原内容'});initialPage();await screen.findByRole('button',{name:'创建接入档案'});fireEvent.change(screen.getByLabelText(/^网关名称/),{target:{value:'保留原内容'}});fireEvent.click(screen.getByRole('button',{name:'创建接入档案'}));expect(await screen.findByRole('alert')).toHaveTextContent('接入回执尚未核实');expect(screen.getByLabelText(/^网关名称/)).toHaveValue('保留原内容');fireEvent.click(screen.getByRole('button',{name:'确认上次创建'}));await screen.findByRole('button',{name:'连接并检测盒子'});expect(mutate.mock.calls[1][3]).toEqual(mutate.mock.calls[0][3]);expect(serial.probe).not.toHaveBeenCalled()})
it.each([false,true])('没有新增权限、维护=%s时按原管理权限看旧会话；read不授重开权限',async maintain=>{
  const access={surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','gateway:read',...maintain?['gateway:update']:[]],route_permissions:[{path:'/api/iot/admin/v1/gateway-onboardings',method:'GET',permission_code:'gateway:read',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateway-onboardings',method:'POST',permission_code:'gateway:create',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{id}',method:'PATCH',permission_code:'gateway:update',surface:'BACKEND'}]}
  read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:[{...base,phase:'CANCELLED'}]);mutate.mockResolvedValue(base)
  render(<PermissionContext.Provider value={access}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()}/></PermissionContext.Provider>)
  fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));expect(screen.queryByRole('button',{name:'创建接入档案'})).not.toBeInTheDocument()
  expect(read.mock.calls.some(([path])=>q(path).get('initial')==='true')).toBe(false)
  if(maintain){fireEvent.click(screen.getByRole('button',{name:'重新开始本台接入'}));await waitFor(()=>expect(mutate).toHaveBeenCalledOnce());expect(mutate.mock.calls[0][0]).toBe('/gateway-onboardings');expect(mutate.mock.calls[0][2]).toMatchObject({gateway_id:base.gateway_id,unit_id:testUnit})}
  else{expect(screen.queryByRole('button',{name:'重新开始本台接入'})).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()}
  expect(select).not.toHaveBeenCalled()
})
it('盒子首次READY仅有gateway:create不提供新增探头入口，另有sensor:create才给本塘窄向导链接',async()=>{
  read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:[{...base,phase:'READY',initial_access:true}])
  const access={...createAccess,route_permissions:[...createAccess.route_permissions,{path:'/api/iot/admin/v1/sensors',method:'POST',permission_code:'sensor:create',surface:'BACKEND'}]}
  const first=render(<PermissionContext.Provider value={access}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()}/></PermissionContext.Provider>)
  fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));expect(screen.queryByRole('link',{name:'添加传感器'})).not.toBeInTheDocument();first.unmount()
  const ready=vi.fn();render(<PermissionContext.Provider value={{...access,effective_permissions:[...access.effective_permissions,'sensor:create']}}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={ready}/></PermissionContext.Provider>)
  fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));const href=screen.getByRole('link',{name:'添加传感器'}).getAttribute('href')!;const query=new URL(href,'http://local').searchParams
  expect(query.get('initial')).toBe('true');expect(query.get('organization_id')).toBe('org-1');expect(query.get('unit_id')).toBe(testUnit);expect(query.get('gateway_id')).toBe(base.gateway_id);expect(ready).not.toHaveBeenCalled()
})

it.each([0,6000])('合法会话读取延迟%s毫秒，轮询和手动刷新合并等待同一读取',async delay=>{
 vi.useFakeTimers()
 try{
  const pending:Array<(v:unknown)=>void>=[];read.mockImplementation(()=>new Promise(resolve=>pending.push(resolve)))
  initialPage();await act(async()=>{});expect(pending).toHaveLength(1)
  await act(async()=>{await vi.advanceTimersByTimeAsync(delay)})
  fireEvent.click(screen.getByRole('button',{name:'刷新进度'}));expect(pending).toHaveLength(1)
  await act(async()=>pending[0]([{...base,initial_access:true}]))
  expect(screen.getByRole('button',{name:'查看并继续'})).toBeInTheDocument();expect(screen.queryByText('正在读取接入会话…')).not.toBeInTheDocument()
 }finally{vi.useRealTimers()}
})
it('写后刷新等待正在读取的旧列表，再读取新的落账结果',async()=>{
 initialPage();await waitFor(()=>expect(screen.queryByText('正在读取接入会话…')).not.toBeInTheDocument())
 let finish!:(value:unknown)=>void,reads=0;read.mockImplementation(async(path:string)=>{if(path.startsWith('/gateway-install'))return [];reads++;if(reads===1)return new Promise(resolve=>{finish=resolve});return [{...base,initial_access:true}]})
 fireEvent.click(screen.getByRole('button',{name:'刷新进度'}));await waitFor(()=>expect(finish).toBeTypeOf('function'))
 mutate.mockResolvedValue({...base,initial_access:true});fireEvent.change(screen.getByLabelText(/^网关名称/),{target:{value:base.name}});fireEvent.click(screen.getByRole('button',{name:'创建接入档案'}));await waitFor(()=>expect(mutate).toHaveBeenCalledTimes(1))
 await act(async()=>finish([]));await waitFor(()=>expect(reads).toBe(2));expect(await screen.findByRole('button',{name:'查看并继续'})).toBeInTheDocument()
})

it('严格模式旧生命周期读取晚结束，不清除新生命周期正在等待的读取',async()=>{
 vi.useFakeTimers()
 try{
  const pending:Array<(v:unknown)=>void>=[];read.mockImplementation(()=>new Promise(resolve=>pending.push(resolve)))
  renderPlain(<StrictMode><PondTestBoundary><PermissionContext.Provider value={createAccess}><GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()}/></PermissionContext.Provider></PondTestBoundary></StrictMode>);
  await act(async()=>{});expect(pending).toHaveLength(2)
  await act(async()=>pending[0]([]));await act(async()=>{await vi.advanceTimersByTimeAsync(6000)})
  expect(pending).toHaveLength(2);await act(async()=>pending[1]([{...base,initial_access:true}]))
  expect(screen.getByRole('button',{name:'查看并继续'})).toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()
 }finally{vi.useRealTimers()}
})

it('一次确认后自动准备独立身份并安装，等待上线只读跟进不重放安装',async()=>{
 let hardwareGuard!:()=>void;serial.activate.mockImplementation(async(guard:()=>void)=>{hardwareGuard=guard;guard();return serial})
 let current={...base,initial_access:true},prepared=false
 read.mockImplementation(async(path:string)=>{
  if(path.startsWith('/gateway-install-bundles'))return[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}]
  if(path.startsWith('/gateway-onboardings/session-1?')){
   if(prepared&&current.phase==='PROVISIONING')current={...current,phase:'INSTALL_READY',version:4}
   return current
  }
  return[current]
 })
 mutate.mockImplementation(async(path:string)=>{
  if(path.includes('/probe?'))return current={...current,phase:'DETECTED',version:2}
  if(path.includes('/prepare?')){prepared=true;return current={...current,phase:'PROVISIONING',version:3}}
  if(path.includes('/delivery?')){current={...current,phase:'INSTALLING',version:5};return{session:current,installation:{}}}
  if(path.includes('/installation-report?'))return current={...current,phase:'WAITING_DEVICE',version:6}
  throw Error(path)
 })
 serial.install.mockImplementation(async()=>{hardwareGuard()})
 initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}))
 await screen.findByLabelText('安装版本');fireEvent.change(screen.getByLabelText('安装版本'),{target:{value:'bundle-1'}})
 expect(mutate.mock.calls.some(([path])=>path.includes('/prepare'))).toBe(false)
 fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'));fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
 await waitFor(()=>expect(screen.getByText('安装已提交，正在自动核对盒子上线')).toBeVisible(),{timeout:6000})
 expect(serial.install).toHaveBeenCalledTimes(1)
 for(const part of ['prepare','delivery','installation-report'])expect(mutate.mock.calls.filter(([path])=>path.includes('/'+part+'?'))).toHaveLength(1)
 const writes=mutate.mock.calls.length;fireEvent.click(screen.getByRole('button',{name:'刷新进度'}));await act(async()=>{})
 expect(mutate).toHaveBeenCalledTimes(writes);expect(screen.getByRole('button',{name:'安装并接入',hidden:true}).closest('details')).not.toHaveAttribute('open')
})
it('独立审查：停止准备后不得继续交付或安装',async()=>{let current={...base,initial_access:true},prepared=false;read.mockImplementation(async(path:string)=>{if(path.startsWith('/gateway-install-bundles'))return[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}];if(path.startsWith('/gateway-onboardings/session-1?')){if(prepared&&current.phase==='PROVISIONING')current={...current,phase:'INSTALL_READY',version:4};return current}return[current]});mutate.mockImplementation(async(path:string)=>{if(path.includes('/probe?'))return current={...current,phase:'DETECTED',version:2};if(path.includes('/prepare?')){prepared=true;return current={...current,phase:'PROVISIONING',version:3}}if(path.includes('/delivery?')){current={...current,phase:'INSTALLING',version:5};return{session:current,installation:{}}}if(path.includes('/installation-report?'))return current={...current,phase:'WAITING_DEVICE',version:6};throw Error(path)});serial.install.mockResolvedValue(undefined);initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await screen.findByLabelText('安装版本');fireEvent.change(screen.getByLabelText('安装版本'),{target:{value:'bundle-1'}});fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'));fireEvent.click(screen.getByRole('button',{name:'安装并接入'}));await waitFor(()=>expect(mutate.mock.calls.some(([path])=>path.includes('/prepare?'))).toBe(true));fireEvent.click(screen.getByRole('button',{name:'停止现场操作'}));await act(async()=>{await new Promise(resolve=>setTimeout(resolve,2400))});expect(mutate.mock.calls.filter(([path])=>path.includes('/delivery?'))).toHaveLength(0);expect(serial.install).not.toHaveBeenCalled()})
it.each(['prepare','delivery','install'])('停止发生在%s等待中时，不启动后续交付、硬件写入或上报',async(stage)=>{
 let current={...base,initial_access:true},finish!:(v:unknown)=>void
 const gate=new Promise(resolve=>{finish=resolve})
 read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install-bundles')?[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}]:path.startsWith('/gateway-onboardings/session-1?')?current:[current])
 mutate.mockImplementation(async(path:string)=>{
  if(path.includes('/probe?'))return current={...current,phase:'DETECTED',version:2}
  if(path.includes('/prepare?')){if(stage==='prepare')await gate;return current={...current,phase:'INSTALL_READY',version:3}}
  if(path.includes('/delivery?')){if(stage==='delivery')await gate;current={...current,phase:'INSTALLING',version:4};return{session:current,installation:{}}}
  if(path.includes('/installation-report?'))return current={...current,phase:'WAITING_DEVICE',version:5}
  throw Error(path)
 })
 serial.install.mockImplementation(async()=>{if(stage==='install')await gate})
 initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await screen.findByLabelText('安装版本');fireEvent.change(screen.getByLabelText('安装版本'),{target:{value:'bundle-1'}});fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'));fireEvent.click(screen.getByRole('button',{name:'安装并接入'}))
 await waitFor(()=>expect(stage==='install'?serial.install.mock.calls.length:mutate.mock.calls.filter(([path])=>path.includes('/'+stage+'?')).length).toBe(1))
 fireEvent.click(screen.getByRole('button',{name:'停止现场操作'}));await act(async()=>finish(undefined))
 expect(mutate.mock.calls.some(([path])=>path.includes('/installation-report?'))).toBe(false)
 if(stage==='prepare')expect(mutate.mock.calls.some(([path])=>path.includes('/delivery?'))).toBe(false)
 expect(serial.install).toHaveBeenCalledTimes(stage==='install'?1:0)
})
it('安装请求计算幂等摘要期间停止，摘要迟到也不发准备写入',async()=>{
 let current={...base,initial_access:true}
 read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install-bundles')?[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}]:path.startsWith('/gateway-onboardings/session-1?')?current:[current])
 mutate.mockImplementation(async(path:string)=>{if(path.includes('/probe?'))return current={...current,phase:'DETECTED',version:2};throw Error(path)})
 initialPage();fireEvent.click(await screen.findByRole('button',{name:'查看并继续'}));fireEvent.click(screen.getByRole('button',{name:'连接并检测盒子'}));await screen.findByLabelText('安装版本');fireEvent.change(screen.getByLabelText('安装版本'),{target:{value:'bundle-1'}});fireEvent.click(screen.getByLabelText('已核对目标盒子及所属基地、塘口，同意安装通用程序。'))
 let finish!:(value:ArrayBuffer)=>void;const digest=vi.spyOn(crypto.subtle,'digest').mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
 try{
  fireEvent.click(screen.getByRole('button',{name:'安装并接入'}));await waitFor(()=>expect(digest).toHaveBeenCalledTimes(1));fireEvent.click(screen.getByRole('button',{name:'停止现场操作'}));await act(async()=>finish(new ArrayBuffer(32)))
  expect(mutate.mock.calls.some(([path])=>path.includes('/prepare?')||path.includes('/delivery?')||path.includes('/installation-report?'))).toBe(false);expect(serial.install).not.toHaveBeenCalled()
 }finally{digest.mockRestore()}
})
it('安装向导走的同一条路径：上次创建待确认时字段从恢复记录预填，按原值确认发出与原请求相同的内容和幂等键',async()=>{
 const scope={accountId:'operator-1',organizationId:'org-1',stationId:'station-1',unitId:testUnit}
 const record={scope,key:'11111111-2222-4333-8444-555555555555',body:{station_id:'station-1',unit_id:testUnit,name:'1号塘设备柜',install_position:'塘边',serial_no:'SN-9'}}
 sessionStorage.setItem(gatewayCreateStorageKey(scope),JSON.stringify(record))
 mutate.mockResolvedValue({...base,name:'1号塘设备柜',install_position:'塘边',initial_access:true})
 function Harness(){const flow=useGatewayOnboarding({station,roles:['VIEWER'],accountId:'operator-1',onReady:vi.fn()})
  return <><p>{`预填：${flow.name}|${flow.position}|${flow.sn}|${flow.recovery.pending?'待确认':'无'}`}</p><button onClick={()=>flow.createSession({name:flow.name,position:flow.position,serial:flow.sn})}>确认上次创建</button></>}
 render(<PermissionContext.Provider value={createAccess}><Harness/></PermissionContext.Provider>)
 expect(await screen.findByText('预填：1号塘设备柜|塘边|SN-9|待确认')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'确认上次创建'}))
 await waitFor(()=>expect(mutate).toHaveBeenCalledTimes(1))
 const [path,method,body,options]=mutate.mock.calls[0]
 expect([path,method]).toEqual(['/gateway-onboardings','POST'])
 expect(body).toEqual(record.body)
 expect(options).toMatchObject({idempotencyKey:record.key})
})
it('选串口：点之前说明盒子在列表里叫什么；取消或没选到时给排查清单（不当报错），“重新选择”再打开选择窗口', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings/session-1?') ? base : path.includes('initial=true') ? [] : path.startsWith('/gateway-install') ? [] : [base])
  // 与 gatewaySerial 真实行为一致：NotFoundError 包成“未选择盒子串口…”，原错误放在 cause
  select.mockRejectedValueOnce(new Error('未选择盒子串口，检测尚未开始。请重新连接并选择串口。', { cause: new DOMException('No port selected by the user.', 'NotFoundError') }))
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  expect(screen.getByText('弹出的列表里，盒子在 Mac 上一般显示为 cu.usbserial-…，在 Windows 上是名称里带 USB 的 COM 口。看不到这一项就先取消。')).toBeInTheDocument()
  expect(screen.queryByRole('group', { name: '没有选到盒子的串口' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  const help = await screen.findByRole('group', { name: '没有选到盒子的串口' })
  expect(within(help).getByRole('list', { name: '串口排查清单' })).toHaveTextContent('能传数据的 Type-C 线')
  expect(help).toHaveTextContent('Thonny')
  expect(help).toHaveTextContent('系统信息 → USB')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  await waitFor(() => expect(within(help).getByRole('button', { name: '重新选择' })).toBeEnabled())
  fireEvent.click(within(help).getByRole('button', { name: '重新选择' }))
  await waitFor(() => expect(select).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(screen.queryByRole('group', { name: '没有选到盒子的串口' })).not.toBeInTheDocument())
  expect(serial.probe).toHaveBeenCalled()
})

// —— 安装前的网络请求失败：串口保留，直接重试
function retryPage(){
 const server={session:{...base,initial_access:true,phase:'DETECTED',version:2},offline:false,lose:'',drop:'',expired:false,deliveryExpired:false}
 const replies=new Map<string,unknown>()
 serial.install.mockReset().mockResolvedValue(undefined)
 read.mockImplementation(async(path:string)=>{
  if(server.offline)throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}
  if(path.startsWith('/gateway-install-bundles'))return[{...ed1Bundle,bundle_id:'bundle-1',version:'1.1.0'}]
  return path.startsWith('/gateway-onboardings/session-1?')?server.session:[server.session]
 })
 mutate.mockImplementation(async(path:string,_method:string,body:{expected_version:number},options:{idempotencyKey:string})=>{
  const step=path.split('/')[3].split('?')[0]
  if(server.expired)throw {reasonCode:'ONBOARDING_SESSION_CLOSED'}
  if(server.drop===step){server.drop='';throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}}
  if(server.deliveryExpired&&step==='delivery'&&replies.has(options.idempotencyKey))throw {reasonCode:'ONBOARDING_DELIVERY_EXPIRED'}
  if(!replies.has(options.idempotencyKey)){
   if(body.expected_version!==server.session.version)throw {reasonCode:'VERSION_CONFLICT'}
   const phase=({prepare:'PROVISIONING',delivery:'INSTALLING','installation-report':'WAITING_DEVICE'} as Record<string,string>)[step]
   server.session={...server.session,phase,version:server.session.version+1}
   replies.set(options.idempotencyKey,step==='delivery'?{session:server.session,installation:{}}:server.session)
  }
  if(server.lose===step){server.lose='';throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}}
  return replies.get(options.idempotencyKey)
 })
 function Harness(){const flow=useGatewayOnboarding({station,roles:['VIEWER'],accountId:'operator-1',onReady:vi.fn()})
  return <><p>{`状态：${flow.session?.phase}|${flow.busy?'忙':'闲'}|${flow.action??'无'}|${flow.probe?'已连接':'未连接'}|${flow.confirmed?'已确认':'未确认'}|${flow.bundleId}`}</p><p role="alert">{flow.error}</p>
   <button onClick={()=>flow.selectSession(flow.sessions[0])}>选择</button><button onClick={flow.connect}>连接</button><button onClick={()=>{flow.setBundleId('bundle-1');flow.setConfirmed(true)}}>填好</button><button onClick={flow.install}>安装</button><button onClick={flow.stop}>停止</button><button onClick={()=>void flow.refresh()}>刷新</button></>}
 const press=(name:string)=>fireEvent.click(screen.getByRole('button',{name}))
 const sent=(step:string)=>mutate.mock.calls.filter(([path])=>path.includes('/'+step+'?'))
 const open=async()=>{
  render(<PermissionContext.Provider value={createAccess}><Harness/></PermissionContext.Provider>)
  await waitFor(()=>expect(read).toHaveBeenCalled());await act(async()=>{});press('选择');await act(async()=>{});press('连接')
  await screen.findByText(/\|闲\|无\|已连接\|/);press('填好')
 }
 return {server,press,sent,open}
}
it('prepare 已生效但没收到回应、网络也没恢复：串口和已填内容都保留，重试用原版本和原 key，等就绪后装完',async()=>{
 const {server,press,sent,open}=retryPage();await open()
 server.lose='prepare';press('安装');server.offline=true
 expect(await screen.findByText('状态：DETECTED|闲|无|已连接|已确认|bundle-1')).toBeInTheDocument()
 expect(screen.getByRole('alert')).toHaveTextContent('请检查网络后重试');expect(serial.close).not.toHaveBeenCalled()
 server.offline=false;server.session={...server.session,phase:'INSTALL_READY',version:4}
 press('安装');await screen.findByText(/状态：WAITING_DEVICE/,{},{timeout:6000})
 expect(sent('prepare')).toHaveLength(2);expect(sent('prepare')[1]).toEqual(sent('prepare')[0])
 expect(sent('delivery')).toHaveLength(1);expect(sent('delivery')[0][2].expected_version).toBe(4)
 expect(serial.activate).toHaveBeenCalledTimes(1);expect(serial.install).toHaveBeenCalledTimes(1)
})
it('重试时会话已是 PROVISIONING：先等到 INSTALL_READY 再要安装包；delivery 丢了回应也用原 token 重试',async()=>{
 const {server,press,sent,open}=retryPage();await open()
 server.lose='prepare';press('安装');await screen.findByText('状态：PROVISIONING|闲|无|已连接|已确认|bundle-1')
 server.lose='delivery';press('安装');await screen.findByText('状态：PROVISIONING|忙|install|已连接|已确认|bundle-1')
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,300))});expect(sent('delivery')).toHaveLength(0)
 server.session={...server.session,phase:'INSTALL_READY',version:4}
 await screen.findByText('状态：INSTALLING|闲|无|已连接|已确认|bundle-1',{},{timeout:6000})
 expect(serial.close).not.toHaveBeenCalled();expect(serial.install).not.toHaveBeenCalled()
 press('安装');await screen.findByText(/状态：WAITING_DEVICE/,{},{timeout:6000})
 expect(sent('prepare')).toHaveLength(1);expect(sent('delivery')).toHaveLength(2);expect(sent('delivery')[1]).toEqual(sent('delivery')[0])
 expect(sent('delivery')[0][2].expected_version).toBe(4)
})
it.each(['会话已结束','已停止','已开始写盒子'])('%s：照旧关闭串口，要重新连接',async mode=>{
 const {server,press,open}=retryPage();await open()
 if(mode==='会话已结束')server.expired=true
 if(mode==='已开始写盒子'){server.session={...server.session,phase:'INSTALL_READY',version:4};press('停止');press('连接');await screen.findByText(/INSTALL_READY\|闲\|无\|已连接/);press('填好');serial.close.mockClear();serial.install.mockRejectedValue(new Error('设备执行失败'))}
 press('安装')
 if(mode==='已停止'){await waitFor(()=>expect(mutate).toHaveBeenCalled());press('停止')}
 await screen.findByText(/\|闲\|无\|未连接\|未确认\|/,{},{timeout:6000})
 expect(serial.close).toHaveBeenCalled()
})
it.each(['安装包过期','版本已变'])('delivery 被明确拒绝（%s）：下一次换新 token 和当前版本，不会一直卡住',async mode=>{
 const {server,press,sent,open}=retryPage();server.session={...server.session,phase:'INSTALL_READY',version:4};await open()
 if(mode==='安装包过期')server.lose='delivery';else server.drop='delivery'
 press('安装');await screen.findByText(/服务暂未连接/);await screen.findByText(/\|闲\|无\|已连接\|已确认/)
 if(mode==='安装包过期')server.deliveryExpired=true;else server.session={...server.session,version:5}
 press('安装');await screen.findByText(mode==='安装包过期'?'安装包已过期，请再点一次安装。':/接入进度已变化/);await screen.findByText(/\|闲\|无\|已连接\|已确认/)
 press('安装');await screen.findByText(/状态：WAITING_DEVICE/)
 const [first,second,third]=sent('delivery').map(call=>call[2]);expect(sent('delivery')).toHaveLength(3)
 expect(second).toEqual(first);expect(third.delivery_token).not.toBe(first.delivery_token);expect(third.expected_version).toBe(5)
 expect(serial.install).toHaveBeenCalledTimes(1)
})
it('连着盒子时轮询发现会话在别处取消：关闭串口、清掉检测结果和勾选；等待上线时不受影响',async()=>{
 const {server,press,open}=retryPage();server.session={...server.session,phase:'WAITING_DEVICE',version:6};await open()
 press('刷新');await act(async()=>{});expect(screen.getByText(/WAITING_DEVICE\|闲\|无\|已连接\|已确认/)).toBeInTheDocument();expect(serial.close).not.toHaveBeenCalled()
 server.session={...server.session,phase:'CANCEL_PENDING',version:7}
 await screen.findByText(/CANCEL_PENDING\|闲\|无\|未连接\|未确认/,{},{timeout:7000});expect(serial.close).toHaveBeenCalledTimes(1)
},10000)
it('会话在别处取消后点安装，先收到版本冲突：刷新后关闭串口',async()=>{
 const {server,press,open}=retryPage();await open()
 server.session={...server.session,phase:'CANCEL_PENDING',version:3};press('安装')
 await screen.findByText(/CANCEL_PENDING\|闲\|无\|未连接\|未确认/);expect(serial.close).toHaveBeenCalled();expect(serial.install).not.toHaveBeenCalled()
})
it.each(['安装前','准备身份时'])('%s串口断了：不请求安装包，提示重新连接',async when=>{
 const {press,sent,open}=retryPage();await open()
 if(when==='安装前')serial.connected=false
 press('安装')
 if(when==='准备身份时'){await waitFor(()=>expect(sent('prepare')).toHaveLength(1));serial.connected=false;read.mockImplementation(async(path:string)=>path.startsWith('/gateway-install')?[]:path.includes('session-1?')?{...base,initial_access:true,phase:'INSTALL_READY',version:4}:[{...base,initial_access:true,phase:'INSTALL_READY',version:4}])}
 expect(await screen.findByText('盒子连接已中断，请重新连接盒子。',{},{timeout:4000})).toBeInTheDocument()
 await screen.findByText(/\|闲\|无\|未连接\|未确认/)
 expect(sent('prepare')).toHaveLength(when==='安装前'?0:1);expect(sent('delivery')).toHaveLength(0);expect(serial.close).toHaveBeenCalled()
})
