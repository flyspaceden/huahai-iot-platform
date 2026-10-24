import {useMemo,type ReactElement,type ReactNode}from'react'
import{render as baseRender,type RenderOptions}from'@testing-library/react'
import{AdminPondContext,type AdminPondValue}from'../AdminPondContext'
import type{Station,Gateway}from'../types'
export const testUnit='81000000-0000-4000-8000-000000000001'
export const testPondQuery=(path:string)=>path+(path.includes('?')?'&':'?')+'unit_id='+testUnit
export function PondTestBoundary({children,inactive=false}:{children:ReactNode;inactive?:boolean}){const element=children as ReactElement<{station?:Station;sensor?:{code:string};gateways?:Gateway[];data?:{gateways:Gateway[]}}>,station=element.props.station??{id:'station-1',code:'S1',name:'测试基地',organizationId:'org-1',status:'ACTIVE'},scope=useMemo(()=>({}),[station.id,element.props.sensor?.code,inactive]),value:AdminPondValue={unit:{unit_id:testUnit,station_id:station.id!,organization_id:station.organizationId!,code:'34',name:'34号塘',status:inactive?'INACTIVE':'ACTIVE'},station,gateways:element.props.gateways??element.props.data?.gateways??[],gatewaysLoading:false,gatewaysError:'',canWrite:!inactive,scope,scopeKey:station.id+':'+String(inactive),isCurrent:()=>true,refresh:()=>{}};return <AdminPondContext.Provider value={value}>{children}</AdminPondContext.Provider>}
export function renderPond(ui:ReactElement,options?:Omit<RenderOptions,'wrapper'>){return baseRender(ui,{...options,wrapper:PondTestBoundary})}
