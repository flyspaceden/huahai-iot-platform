import {afterEach,expect,it} from 'vitest'
import {gatewayCreateStorageKey,parseGatewayCreateRecovery,readGatewayCreateRecovery,type GatewayCreateScope} from './gatewayOnboardingRecovery'

const scope:GatewayCreateScope={accountId:'operator',organizationId:'company-a',stationId:'station-a',unitId:'pond-a'}
const record={scope,key:'10000000-0000-4000-8000-000000000001',body:{station_id:'station-a',unit_id:'pond-a',name:'塘边盒子',install_position:'泵房',serial_no:null}}
afterEach(()=>sessionStorage.clear())
it('只保留已命名账号公司基地塘的创建请求，原key跨刷新可读但不自动发请求',()=>{
 sessionStorage.setItem(gatewayCreateStorageKey(scope),JSON.stringify(record))
 expect(readGatewayCreateRecovery(scope)).toEqual(record)
 for(const part of ['accountId','organizationId','stationId','unitId'] as const)expect(readGatewayCreateRecovery({...scope,[part]:'other'})).toBeNull()
 expect(()=>parseGatewayCreateRecovery(record,{...scope,accountId:'other'})).toThrow()
})
it('损坏记录和安装秘密字段不会被静默接受或转成新创建',()=>{
 for(const value of [{...record,body:{...record.body,delivery_token:'secret'}},{...record,installation:{secret:'secret'}},{...record,body:{...record.body,gateway_id:'old-box'}},{...record,body:{...record.body,unit_id:'other'}}])expect(()=>parseGatewayCreateRecovery(value,scope)).toThrow()
 sessionStorage.setItem(gatewayCreateStorageKey(scope),'{')
 expect(()=>readGatewayCreateRecovery(scope)).toThrow()
 expect(sessionStorage.getItem(gatewayCreateStorageKey(scope))).toBe('{')
})
