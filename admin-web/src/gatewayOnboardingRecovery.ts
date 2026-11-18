/** Only an unfinished create request is retained; installation credentials never enter storage. */
export type GatewayCreateScope={accountId:string;organizationId:string;stationId:string;unitId:string}
export type GatewayCreateRecovery={scope:GatewayCreateScope;key:string;body:{station_id:string;unit_id:string;name:string;install_position:string;serial_no:string|null}}
export const gatewayCreateStorageKey=(scope:GatewayCreateScope)=>'hh-gateway-create:v1:'+[scope.accountId,scope.organizationId,scope.stationId,scope.unitId].map(encodeURIComponent).join(':')
const object=(value:unknown):value is Record<string,unknown>=>!!value&&typeof value==='object'&&!Array.isArray(value)
export function parseGatewayCreateRecovery(value:unknown,scope:GatewayCreateScope):GatewayCreateRecovery{
 if(!object(value)||Object.keys(value).some(key=>!['scope','key','body'].includes(key))||!object(value.scope)||Object.keys(value.scope).length!==4||typeof value.key!=='string'||!/^[0-9a-f-]{36}$/i.test(value.key)||!object(value.body))throw new Error('GATEWAY_CREATE_RECOVERY_INVALID')
 const storedScope=value.scope
 if(Object.keys(scope).some(key=>storedScope[key]!==scope[key as keyof GatewayCreateScope]))throw new Error('GATEWAY_CREATE_RECOVERY_INVALID')
 const body=value.body
 if(Object.keys(body).sort().join(',')!=='install_position,name,serial_no,station_id,unit_id'||body.station_id!==scope.stationId||body.unit_id!==scope.unitId||typeof body.name!=='string'||!body.name.trim()||body.name.length>120||typeof body.install_position!=='string'||body.install_position.length>200||!(body.serial_no===null||typeof body.serial_no==='string'&&body.serial_no.length<=128))throw new Error('GATEWAY_CREATE_RECOVERY_INVALID')
 return {scope:{...scope},key:value.key,body:{station_id:scope.stationId,unit_id:scope.unitId,name:body.name,install_position:body.install_position,serial_no:body.serial_no as string|null}}
}
export function readGatewayCreateRecovery(scope:GatewayCreateScope){
 const raw=sessionStorage.getItem(gatewayCreateStorageKey(scope))
 if(raw===null)return null
 if(raw.length>12000)throw new Error('GATEWAY_CREATE_RECOVERY_INVALID')
 return parseGatewayCreateRecovery(JSON.parse(raw),scope)
}
