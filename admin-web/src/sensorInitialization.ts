/** 新探头首次接入只消费窄回执，不读取或提交整盒配置。 */
export type InitialScope={organization_id:string;station_id:string;unit_id:string;gateway_id:string}
export type InitialFrame=InitialScope&{mode:'SENSOR_INITIALIZATION';control_eligible:false}
export type InitialOutput={channel_key:string;metric_code:number;metric_name:string;unit:string}
export type InitialModel={template_id:string;version:number;model_name:string;manufacturer:string;outputs:InitialOutput[]}
export type InitialBus={bus_id:string;baudrate:number;data_bits:number;parity:string;stop_bits:number;read_only:true;occupied_addresses:number[]}
export type InitialPoint={point_id:string;name:string}
export type InitialDevice={bus_id:string;modbus_address:number;interval_seconds:number;enabled_channel_keys:string[]}
export type InitialOptions=InitialFrame&{can_create:boolean;readiness:{state:'READY'|'BLOCKED';reason_code:string|null};configuration:{revision:number;reported_revision:number|null;sync_status:string};buses:InitialBus[];points:InitialPoint[];models:InitialModel[];limits:{min_interval_seconds:number;max_interval_seconds:number}}
export type InitialAcceptance={state:'PENDING'|'COMPLETE';accepted_ack:boolean;valid_sample:boolean;ack_at:string|null;sample_observed_at:string|null;completed_at:string|null;source_type:string|null;test_only:boolean|null}
export type InitialDiagnostics={checked_at:string;ack_status:string|null;ack_error_code:string|null;channels:Array<{channel_key:string;status:'OK'|'TIMEOUT'|'READ_ERROR'|'DISABLED';error_code:string|null;reported_at:string}>}
export type InitialSample={channel_key:string;metric_code:number;value:number;unit:string;observed_at:string;quality:'GOOD'|'SUSPECT';calibration_state:string|null;source_type:'DEVICE'|'TEST_GENERATOR';test_only:boolean}
export type InitialJob=InitialFrame&{initialization_id:string;asset_id:string;name:string;point:InitialPoint;model:InitialModel;phase:'DRAFT'|'CONFIGURED'|'COMPLETE';acceptance:InitialAcceptance;version:number;can_edit:boolean;read_only:boolean;created_at:string;new_device_config:InitialDevice|null;configuration:{base_revision:number;target_revision:number|null;reported_revision:number|null;sync_status:string;application_state:string};diagnostics?:InitialDiagnostics|null;first_sample?:InitialSample|null}
export type InitialPage={unit_id:string;items:InitialJob[];has_more:boolean;next_cursor:string|null}
export type InitialRequest=InitialDevice&{unit_id:string;expected_task_version:number;expected_revision:number}
export type InitialPreview=InitialFrame&{initialization_id:string;task_version:number;expected_revision:number;revision:number;payload_hash:string;payload_size:number;noop:boolean;device_applied:false;application_status:'PENDING_NOT_APPLIED';new_device_config:InitialDevice}
const object=(value:unknown):value is Record<string,unknown>=>!!value&&typeof value==='object'&&!Array.isArray(value)
const text=(value:unknown,max=256):value is string=>typeof value==='string'&&value.trim().length>0&&value.length<=max
const integer=(value:unknown,min=0):value is number=>Number.isSafeInteger(value)&&Number(value)>=min
const uuid=(value:unknown):value is string=>typeof value==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
const nullableRevision=(value:unknown)=>value===null||integer(value)
const unique=(values:string[])=>new Set(values).size===values.length
export class InitialResponseError extends Error{readonly reasonCode='SENSOR_INITIAL_RESPONSE_INVALID';constructor(){super('本次接入资料尚未核实，请保留原步骤重试')}}
function fail():never{throw new InitialResponseError()}
function frame(value:unknown,scope:InitialScope):asserts value is Record<string,unknown>&InitialFrame{if(!object(value)||value.mode!=='SENSOR_INITIALIZATION'||value.control_eligible!==false||(['organization_id','station_id','unit_id','gateway_id'] as const).some(key=>value[key]!==scope[key]))fail()}
function point(value:unknown):value is InitialPoint{return object(value)&&uuid(value.point_id)&&text(value.name,120)}
function model(value:unknown):value is InitialModel{return object(value)&&text(value.template_id,128)&&integer(value.version,1)&&text(value.model_name,200)&&typeof value.manufacturer==='string'&&Array.isArray(value.outputs)&&value.outputs.length>0&&value.outputs.length<=128&&value.outputs.every(output=>object(output)&&text(output.channel_key,128)&&integer(output.metric_code,1)&&text(output.metric_name,200)&&typeof output.unit==='string')&&unique(value.outputs.map(output=>output.channel_key))}
function instant(value:unknown):value is string{return typeof value==='string'&&/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value)&&Number.isFinite(Date.parse(value))}
function acceptance(value:unknown):value is InitialAcceptance{return object(value)&&['PENDING','COMPLETE'].includes(String(value.state))&&typeof value.accepted_ack==='boolean'&&typeof value.valid_sample==='boolean'&&['ack_at','sample_observed_at','completed_at'].every(key=>value[key]===null||instant(value[key]))&&(value.source_type===null||text(value.source_type,128))&&(value.test_only===null||typeof value.test_only==='boolean')&&(value.state!=='COMPLETE'||value.accepted_ack===true&&value.valid_sample===true&&instant(value.ack_at)&&instant(value.sample_observed_at)&&instant(value.completed_at)&&['DEVICE','TEST_GENERATOR'].includes(String(value.source_type))&&typeof value.test_only==='boolean'&&(value.source_type==='TEST_GENERATOR')===value.test_only)}
function device(value:unknown,outputs?:InitialOutput[]):value is InitialDevice{return object(value)&&text(value.bus_id,128)&&integer(value.modbus_address,1)&&Number(value.modbus_address)<=247&&integer(value.interval_seconds,1)&&Array.isArray(value.enabled_channel_keys)&&value.enabled_channel_keys.length>0&&value.enabled_channel_keys.every(key=>text(key,128)&&(!outputs||outputs.some(output=>output.channel_key===key)))&&unique(value.enabled_channel_keys as string[])}
export const initialModelKey=(value:Pick<InitialModel,'template_id'|'version'>)=>JSON.stringify([value.template_id,value.version])
export function sameInitialDevice(left:InitialDevice,right:InitialDevice){return left.bus_id===right.bus_id&&left.modbus_address===right.modbus_address&&left.interval_seconds===right.interval_seconds&&left.enabled_channel_keys.length===right.enabled_channel_keys.length&&left.enabled_channel_keys.every(key=>right.enabled_channel_keys.includes(key))}
const publicFrame=(scope:InitialScope):InitialFrame=>({...scope,mode:'SENSOR_INITIALIZATION',control_eligible:false})
const publicModel=(value:InitialModel):InitialModel=>({template_id:value.template_id,version:value.version,model_name:value.model_name,manufacturer:value.manufacturer,outputs:value.outputs.map(output=>({channel_key:output.channel_key,metric_code:output.metric_code,metric_name:output.metric_name,unit:output.unit}))})
const publicDevice=(value:InitialDevice):InitialDevice=>({bus_id:value.bus_id,modbus_address:value.modbus_address,interval_seconds:value.interval_seconds,enabled_channel_keys:[...value.enabled_channel_keys]})
export function parseInitialOptions(value:unknown,scope:InitialScope):InitialOptions{
 frame(value,scope)
 if(typeof value.can_create!=='boolean'||!object(value.readiness)||!['READY','BLOCKED'].includes(String(value.readiness.state))||!(value.readiness.reason_code===null||text(value.readiness.reason_code,128))||!object(value.configuration)||!integer(value.configuration.revision)||!nullableRevision(value.configuration.reported_revision)||!text(value.configuration.sync_status,128)||!object(value.limits)||!integer(value.limits.min_interval_seconds,1)||!integer(value.limits.max_interval_seconds,value.limits.min_interval_seconds)||!Array.isArray(value.buses)||!Array.isArray(value.points)||!Array.isArray(value.models))fail()
 if(!value.buses.every(bus=>object(bus)&&text(bus.bus_id,128)&&integer(bus.baudrate,1)&&integer(bus.data_bits,1)&&text(bus.parity,8)&&integer(bus.stop_bits,1)&&bus.read_only===true&&Array.isArray(bus.occupied_addresses)&&bus.occupied_addresses.every(address=>integer(address,1)&&Number(address)<=247)&&new Set(bus.occupied_addresses).size===bus.occupied_addresses.length)||!unique(value.buses.map(bus=>bus.bus_id))||!value.points.every(point)||!unique(value.points.map(p=>p.point_id))||!value.models.every(model)||!unique(value.models.map(initialModelKey)))fail()
 const result=value as unknown as InitialOptions
 return {...publicFrame(scope),can_create:result.can_create,readiness:{state:result.readiness.state,reason_code:result.readiness.reason_code},configuration:{revision:result.configuration.revision,reported_revision:result.configuration.reported_revision,sync_status:result.configuration.sync_status},buses:result.buses.map(bus=>({bus_id:bus.bus_id,baudrate:bus.baudrate,data_bits:bus.data_bits,parity:bus.parity,stop_bits:bus.stop_bits,read_only:true,occupied_addresses:[...bus.occupied_addresses]})),points:result.points.map(point=>({point_id:point.point_id,name:point.name})),models:result.models.map(publicModel),limits:{min_interval_seconds:result.limits.min_interval_seconds,max_interval_seconds:result.limits.max_interval_seconds}}
}
export function parseInitialJob(value:unknown,scope:InitialScope):InitialJob{
 frame(value,scope)
 if(!uuid(value.initialization_id)||!text(value.asset_id,128)||!text(value.name,120)||!point(value.point)||!model(value.model)||!['DRAFT','CONFIGURED','COMPLETE'].includes(String(value.phase))||!acceptance(value.acceptance)||!integer(value.version,1)||typeof value.can_edit!=='boolean'||typeof value.read_only!=='boolean'||value.can_edit&&value.read_only||typeof value.created_at!=='string'||!/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value.created_at)||!Number.isFinite(Date.parse(value.created_at))||!object(value.configuration)||!integer(value.configuration.base_revision)||!nullableRevision(value.configuration.target_revision)||!nullableRevision(value.configuration.reported_revision)||!text(value.configuration.sync_status,128)||!text(value.configuration.application_state,128)||!(value.new_device_config===null||device(value.new_device_config,value.model.outputs)))fail()
 if(value.phase!=='DRAFT'&&(!value.new_device_config||!integer(value.configuration.target_revision,1)))fail()
 if(value.phase==='COMPLETE'&&(value.acceptance.state!=='COMPLETE'||value.can_edit||!value.read_only)||value.acceptance.state==='COMPLETE'&&value.phase!=='COMPLETE')fail()
 const result=value as unknown as InitialJob
 const diagnostics=parseDiagnostics(value.diagnostics,result.model),firstSample=parseFirstSample(value.first_sample,result)
 return {...publicFrame(scope),initialization_id:result.initialization_id,asset_id:result.asset_id,name:result.name,point:{point_id:result.point.point_id,name:result.point.name},model:publicModel(result.model),phase:result.phase,acceptance:{state:result.acceptance.state,accepted_ack:result.acceptance.accepted_ack,valid_sample:result.acceptance.valid_sample,ack_at:result.acceptance.ack_at,sample_observed_at:result.acceptance.sample_observed_at,completed_at:result.acceptance.completed_at,source_type:result.acceptance.source_type,test_only:result.acceptance.test_only},version:result.version,can_edit:result.can_edit,read_only:result.read_only,created_at:result.created_at,new_device_config:result.new_device_config?publicDevice(result.new_device_config):null,configuration:{base_revision:result.configuration.base_revision,target_revision:result.configuration.target_revision,reported_revision:result.configuration.reported_revision,sync_status:result.configuration.sync_status,application_state:result.configuration.application_state},...(diagnostics!==undefined?{diagnostics}:{}),...(firstSample!==undefined?{first_sample:firstSample}:{})}
}
const errorCode=(value:unknown)=>value===null||typeof value==='string'&&/^[A-Z0-9][A-Z0-9_.:-]{0,63}$/.test(value)
function parseDiagnostics(value:unknown,model:InitialModel):InitialDiagnostics|null|undefined{
 if(value===null||value===undefined)return value
 if(!object(value)||!instant(value.checked_at)||!(value.ack_status===null||['RECEIVED','VALIDATED','APPLYING','APPLIED','APPLIED_WITH_WARNINGS','REJECTED','FAILED','ROLLED_BACK'].includes(String(value.ack_status)))||!errorCode(value.ack_error_code)||!Array.isArray(value.channels)||value.channels.length>64)fail()
 const channels=value.channels.map(row=>{if(!object(row)||!model.outputs.some(output=>output.channel_key===row.channel_key)||!['OK','TIMEOUT','READ_ERROR','DISABLED'].includes(String(row.status))||!errorCode(row.error_code)||!instant(row.reported_at))fail();return {channel_key:row.channel_key as string,status:row.status as InitialDiagnostics['channels'][number]['status'],error_code:row.error_code as string|null,reported_at:row.reported_at}})
 if(!unique(channels.map(row=>row.channel_key)))fail()
 return {checked_at:value.checked_at,ack_status:value.ack_status as string|null,ack_error_code:value.ack_error_code as string|null,channels}
}
function parseFirstSample(value:unknown,job:InitialJob):InitialSample|null|undefined{
 if(value===null||value===undefined)return value
 if(!object(value))fail()
 const output=job.model.outputs.find(row=>row.channel_key===value.channel_key)
 if(job.phase!=='COMPLETE'||!output||output.metric_code!==value.metric_code||output.unit!==value.unit||typeof value.value!=='number'||!Number.isFinite(value.value)||!instant(value.observed_at)||Date.parse(value.observed_at)!==Date.parse(job.acceptance.sample_observed_at??'')||!['GOOD','SUSPECT'].includes(String(value.quality))||!(value.calibration_state===null||typeof value.calibration_state==='string'&&/^[A-Z][A-Z0-9_]{0,63}$/.test(value.calibration_state))||value.source_type!==job.acceptance.source_type||value.test_only!==job.acceptance.test_only)fail()
 return {channel_key:output.channel_key,metric_code:output.metric_code,value:value.value,unit:output.unit,observed_at:value.observed_at,quality:value.quality as 'GOOD'|'SUSPECT',calibration_state:value.calibration_state as string|null,source_type:value.source_type as InitialSample['source_type'],test_only:value.test_only as boolean}
}
export function parseInitialPage(value:unknown,scope:InitialScope):InitialPage{
 if(!object(value)||value.unit_id!==scope.unit_id||!Array.isArray(value.items)||value.items.length>200||typeof value.has_more!=='boolean'||!(value.next_cursor===null||uuid(value.next_cursor))||value.has_more&&!value.next_cursor)fail()
 const items=value.items.map(item=>parseInitialJob(item,scope));if(!unique(items.map(item=>item.initialization_id)))fail()
 return {unit_id:scope.unit_id,items,has_more:value.has_more,next_cursor:value.next_cursor as string|null}
}
export function parseInitialPreview(value:unknown,scope:InitialScope,job:InitialJob,request:InitialRequest):InitialPreview{
 frame(value,scope)
 if(value.initialization_id!==job.initialization_id||value.task_version!==request.expected_task_version||value.expected_revision!==request.expected_revision||typeof value.noop!=='boolean'||value.revision!==request.expected_revision+(value.noop?0:1)||typeof value.payload_hash!=='string'||!/^[0-9a-f]{64}$/.test(value.payload_hash)||!integer(value.payload_size,1)||value.device_applied!==false||value.application_status!=='PENDING_NOT_APPLIED'||!device(value.new_device_config,job.model.outputs)||!sameInitialDevice(value.new_device_config,request))fail()
 const result=value as unknown as InitialPreview
 return {...publicFrame(scope),initialization_id:result.initialization_id,task_version:result.task_version,expected_revision:result.expected_revision,revision:result.revision,payload_hash:result.payload_hash,payload_size:result.payload_size,noop:result.noop,device_applied:false,application_status:'PENDING_NOT_APPLIED',new_device_config:publicDevice(result.new_device_config)}
}
export function parseInitialSaved(value:unknown,scope:InitialScope,prior:InitialJob,request:InitialRequest,preview:InitialPreview):InitialJob{
 if(!object(value)||typeof value.replayed!=='boolean'||!object(value.submission))fail()
 const saved=value.submission
 if(saved.expected_task_version!==request.expected_task_version||saved.expected_revision!==request.expected_revision||saved.task_version_after_save!==request.expected_task_version+1||saved.configuration_revision!==preview.revision||saved.payload_hash!==preview.payload_hash||!device(saved.new_device_config,prior.model.outputs)||!sameInitialDevice(saved.new_device_config,request))fail()
 const job=parseInitialJob(value.job,scope)
 if(job.version===saved.task_version_after_save&&(job.configuration.target_revision!==saved.configuration_revision||!job.new_device_config||!sameInitialDevice(job.new_device_config,request)))fail()
 if(job.initialization_id!==prior.initialization_id||job.asset_id!==prior.asset_id||job.name!==prior.name||job.point.point_id!==prior.point.point_id||initialModelKey(job.model)!==initialModelKey(prior.model)||job.phase==='DRAFT'||job.version<Number(saved.task_version_after_save))fail()
 return job
}
export function initialComplete(job:InitialJob){return job.phase==='COMPLETE'&&job.acceptance.state==='COMPLETE'&&job.acceptance.accepted_ack&&job.acceptance.valid_sample&&!!job.acceptance.ack_at&&!!job.acceptance.sample_observed_at&&!!job.acceptance.completed_at}
export type InitialUnitScope=Omit<InitialScope,'gateway_id'>
export function parseOwnInitialPage(value:unknown,scope:InitialUnitScope):InitialPage{
 if(!object(value)||value.unit_id!==scope.unit_id||!Array.isArray(value.items)||value.items.length>200||typeof value.has_more!=='boolean'||!(value.next_cursor===null||uuid(value.next_cursor))||value.has_more&&!value.next_cursor)fail()
 const items=value.items.map(item=>{if(!object(item)||!uuid(item.gateway_id))fail();return parseInitialJob(item,{...scope,gateway_id:item.gateway_id})})
 if(!unique(items.map(item=>item.initialization_id)))fail()
 return {unit_id:scope.unit_id,items,has_more:value.has_more,next_cursor:value.next_cursor as string|null}
}
export function initialFailureCode(error:unknown){return error&&typeof error==='object'&&'reasonCode'in error?String(error.reasonCode):error instanceof Error?error.message:''}
const initialRefusals=new Set(['CONFIG_VERSION_CONFLICT','SENSOR_INITIAL_VERSION_CONFLICT','VERSION_CONFLICT','CONFIG_REVISION_CONFLICT','SENSOR_INITIAL_CLOSED','SENSOR_INITIAL_APPEND_ONLY','SENSOR_INITIAL_CONTEXT_CHANGED','SENSOR_INITIAL_BASE_NOT_READY','EXISTING_SOURCE_UNPROVEN','DEVICE_PROFILE_NOT_VERIFIED','MODBUS_ADDRESS_CONFLICT','RESOURCE_NOT_FOUND','FUNCTION_FORBIDDEN','SCOPE_FORBIDDEN','POND_CONTEXT_CHANGED','POND_REQUIRED','COLLECTION_TARGET_INACTIVE','VALIDATION_FAILED','VALIDATION_ERROR','REQUEST_VALIDATION_FAILED'])
export function initialUncertain(error:unknown){const code=initialFailureCode(error);return !initialRefusals.has(code)&&!code.startsWith('AUTH_SESSION_')}
export function initialFailureText(error:unknown){
 const code=initialFailureCode(error)
 if(/FORBIDDEN|AUTH|RESOURCE_NOT_FOUND|POND_CONTEXT_CHANGED/.test(code))return '当前塘口或接入任务已无权访问，请重新选择'
 if(code==='IDEMPOTENCY_CONFLICT')return '本次请求内容需要核对，请保留原内容重试确认'
 if(/VERSION|REVISION/.test(code))return '配置或接入进度已变化，请重新读取后核对'
 if(code==='MODBUS_ADDRESS_CONFLICT')return '该总线地址已被占用，请核对新探头的实际地址'
 if(code==='CONFIG_BUS_LIST_INVALID')return '这台盒子的 485 路数和配置对不上，请刷新后重试'
 if(code==='SENSOR_INITIAL_CONTEXT_CHANGED')return '本次探头已被调整，请联系有配置权限的人'
 if(code==='SENSOR_INITIAL_CLOSED')return '本次接入已转为只读，请重新读取查看结果'
 if(code==='SENSOR_INITIAL_APPEND_ONLY')return '本次操作只允许新增这只探头'
 if(['SENSOR_INITIAL_BASE_NOT_READY','EXISTING_SOURCE_UNPROVEN','DEVICE_PROFILE_NOT_VERIFIED'].includes(code))return '盒子的接入基础尚未核实，请重新读取状态'
 if(/INACTIVE/.test(code))return '该塘已停用，不能新增或修改探头'
 return initialUncertain(error)?'结果尚未确认，请保留原内容重试':'本次操作未完成，请核对输入后重试'
}
export const initialSyncText=(value:string)=>({PENDING:'等待设备回报',NOT_SAVED:'尚未保存',CONTEXT_CHANGED:'探头配置或归属已变化，请重新核对',NOT_CONFIGURED:'尚未配置',WAITING_DEVICE:'等待设备同步',OFFERED:'已发送，等待设备确认',APPLIED:'设备已确认',APPLIED_WITH_WARNINGS:'设备已确认，部分采集异常',FAILED:'设备同步失败'} as Record<string,string>)[value]??'设备状态待核对'
export function initialReadinessText(code:string|null){return ({GATEWAY_NOT_READY:'盒子尚未就绪',NO_BUS:'盒子尚无可用总线',CONFIG_NOT_APPLIED:'盒子尚未应用当前配置',CONFIG_BINDING_CHANGED:'盒子归属已变化',COLLECTION_TARGET_INACTIVE:'该塘已停用'} as Record<string,string>)[code??'']??'当前盒子暂不能接入新探头'}
export function parseCreatedInitialPoint(value:unknown,scope:InitialScope,name:string):InitialPoint{if(!object(value)||value.unit_id!==scope.unit_id||!point(value)||value.name!==name)fail();return {point_id:value.point_id,name:value.name}}
