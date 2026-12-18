import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { use, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AdminSnapshot, AuthenticatedUser } from './types'

// 分层侧栏里部分分组与三级（运维工具、高级）默认收起：要点组内页面先全部展开
const openTools = () => { for (const head of [...document.querySelectorAll<HTMLElement>('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')]) fireEvent.click(head) }


function deferred<T>() { let resolve!: (value:T)=>void, reject!: (reason:Error)=>void; const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no}); return {promise,resolve,reject} }
const user: AuthenticatedUser={displayName:'路由测试账号',roles:['PLATFORM_SUPER_ADMIN'],functionAccess:{surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access','surface.screen.access']}}
const snapshot: AdminSnapshot={organizations:[],stations:[{id:'10000000-0000-4000-8000-000000000001',organizationId:'20000000-0000-4000-8000-000000000001',code:'S-1',name:'路由基地',organization:'组织',status:'ACTIVE',source:'DEVICE',freshness:'刚刚',gatewayCount:1,sensorCount:1}],gateways:[],sensors:[],approvals:[],advice:[],feedingPlans:[],audit:[],identityUsers:[],batches:[],inspections:[],telemetry:[],ingressMessages:[],securityAlerts:[],telemetryCorrections:[],protocolMetrics:[],protocolChanges:[],systemHealth:[],adminJobs:[],recoveryIntegrations:[],moduleAvailability:{gateways:true,sensors:true,approvals:true,advice:true,feeding:true,audit:true,identity:true,batches:true,inspections:true,telemetry:true,ingress:true,security:true,corrections:true,protocol:true,health:true,recovery:true}}
let auth:ReturnType<typeof deferred<AuthenticatedUser|null>>,screenCode:ReturnType<typeof deferred<void>>,userCode:ReturnType<typeof deferred<void>>
function apiMock(){return {mode:'api',restoreSession:vi.fn(()=>auth.promise),clearLocalSession:vi.fn(),getSnapshot:vi.fn(async()=>snapshot),read:vi.fn(),readPage:vi.fn(),mutate:vi.fn(),logout:vi.fn(async()=>{}),refreshSession:vi.fn(),login:vi.fn(),verifyMfa:vi.fn(),verifyMfaRecovery:vi.fn(),changePassword:vi.fn()}}
let api:ReturnType<typeof apiMock>
const starts={screen:vi.fn(),user:vi.fn(),farm:vi.fn()},mounts={screen:vi.fn(),user:vi.fn()}
async function mount(){const {default:App}=await import('./App');return render(<App/>)}
async function signedIn(){await act(async()=>auth.resolve(user))}

beforeEach(()=>{
 vi.resetModules();vi.clearAllMocks();window.history.replaceState(null,'','/')
 auth=deferred();screenCode=deferred();userCode=deferred()
 api=apiMock()
 vi.doMock('./api',()=>({adminApi:api}))
 vi.doMock('./ScreenWorkspace',async()=>{starts.screen();const {PermissionContext}=await import('./PermissionContext');const {useContext}=await import('react');await screenCode.promise;return{default:({user:account}:{user:AuthenticatedUser})=>{mounts.screen();const access=useContext(PermissionContext);return <h1>屏幕路由 {account.displayName} {access?.surface_mode}</h1>}}})
 // 等待放在组件里：应用会先预读再渲染，同一模块加载中被第二次 import 时 vitest 会绕过替身、读到真页面
 vi.doMock('./ApprovalWorkspace',()=>{starts.user();return{default:({onRefresh}:{onRefresh:()=>void})=>{use(userCode.promise);mounts.user();const[value,setValue]=useState('');return <section><h1>用户路由</h1><input aria-label="未保存草稿" value={value} onChange={e=>setValue(e.target.value)}/><button onClick={onRefresh}>只刷新数据</button></section>}}})
 vi.doMock('./FarmWorkspace',()=>{starts.farm();return{default:()=> <h1>农户路由</h1>}})
})
afterEach(()=>{cleanup();screenCode.resolve();userCode.resolve();auth.resolve(null);vi.restoreAllMocks()})

describe('路由代码按需读取',()=>{
 it('当前深链代码与认证并行，但认证完成前不挂载页面或读取业务数据',async()=>{
  window.history.replaceState(null,'','/screens/base/base-id');await mount()
  expect(screen.getByText('正在核验管理会话…')).toBeVisible()
  await waitFor(()=>expect(starts.screen).toHaveBeenCalledOnce())
  expect(starts.farm).not.toHaveBeenCalled();expect(starts.user).not.toHaveBeenCalled()
  expect(mounts.screen).not.toHaveBeenCalled();expect(api.read).not.toHaveBeenCalled();expect(api.getSnapshot).not.toHaveBeenCalled()
  await act(async()=>screenCode.resolve());expect(mounts.screen).not.toHaveBeenCalled()
  await signedIn();expect(await screen.findByRole('heading',{name:'屏幕路由 路由测试账号 BACKEND_AND_SCREEN'})).toBeVisible()
 })
 it('代码尚未到达时显示加载状态，退出后迟到代码不能重新挂载授权页',async()=>{
  window.history.replaceState(null,'','/screens');await mount();await signedIn()
  expect(await screen.findByText('正在加载页面…')).toBeVisible()
  act(()=>window.dispatchEvent(new Event('huahai-admin-session-ended')))
  expect(await screen.findByRole('button',{name:'账号密码登录'})).toBeVisible()
  await act(async()=>screenCode.resolve());expect(mounts.screen).not.toHaveBeenCalled()
 })
 it('预先读到公开代码也不能绕过当前账号入口权限',async()=>{
  window.history.replaceState(null,'','/screens');await mount()
  await act(async()=>{screenCode.resolve();auth.resolve({...user,functionAccess:{surface_mode:'SCREEN_ONLY',effective_permissions:[],route_permissions:[]}})})
  expect(await screen.findByRole('alert')).toHaveTextContent('尚未获授权')
  expect(mounts.screen).not.toHaveBeenCalled();expect(api.read).not.toHaveBeenCalled();expect(api.getSnapshot).not.toHaveBeenCalled()
 })
 it('路由下载失败有可操作反馈，不留下空白页',async()=>{
  vi.spyOn(console,'error').mockImplementation(()=>{})
  // 一读就失败：应用预读和渲染各读一次，若挂着等失败，第二次会绕过替身去读真页面，考的就不是下载失败了
  vi.doMock('./ScreenWorkspace',()=>{throw new Error('ChunkLoadError')})
  window.history.replaceState(null,'','/screens');await mount();await signedIn()
  expect(await screen.findByRole('alert')).toHaveTextContent('页面加载失败')
  expect(screen.getByRole('button',{name:'重新加载页面'})).toBeVisible()
 })
 it.each([['probe-models','探头型号'],['app-versions','程序版本'],['access-check','接入排查']])('平台运维页 %s：按地址打开，顶栏“全部公司”，不读管理数据',async(page,title)=>{
  api.read.mockReturnValue(new Promise(()=>{})) // 三页一打开就读自己的数据，这里只看外壳
  window.history.replaceState(null,'','/?workspace='+page);await mount();await signedIn()
  // 每例都重新读一遍全部代码，机器忙时第一页要 1 秒多
  expect(await screen.findByRole('heading',{level:1,name:title},{timeout:5000})).toBeVisible()
  expect(screen.getByText('全部公司')).toBeVisible();expect(api.getSnapshot).not.toHaveBeenCalled()
 })
 it('切换时保留导航，迟到的旧路由不会覆盖当前页面',async()=>{
  window.history.replaceState(null,'','/?workspace=approvals');await mount();await signedIn()
  expect(await screen.findByText('正在加载页面…')).toBeVisible()
  openTools(); fireEvent.click(screen.getByRole('button',{name:'系统健康'}))
  expect(await screen.findByRole('heading',{name:'系统健康'})).toBeVisible()
  await act(async()=>userCode.resolve());expect(screen.queryByRole('heading',{name:'用户路由'})).not.toBeInTheDocument()
 })
 it('数据刷新不重建已挂载路由，保留原有未保存表单',async()=>{
  window.history.replaceState(null,'','/?workspace=approvals');userCode.resolve();await mount();await signedIn()
  const input=await screen.findByLabelText('未保存草稿');fireEvent.change(input,{target:{value:'保留草稿'}})
  fireEvent.click(screen.getByRole('button',{name:'只刷新数据'}));await waitFor(()=>expect(api.getSnapshot).toHaveBeenCalledTimes(2))
  expect(screen.getByLabelText('未保存草稿')).toHaveValue('保留草稿')
 })
})
