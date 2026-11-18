import {expect,it} from 'vitest'
import {parseInitialJob,parseInitialOptions,parseInitialPage,parseInitialPreview,parseInitialSaved,parseCreatedInitialPoint,initialUncertain,initialFailureText,parseOwnInitialPage} from './sensorInitialization'

it('首次样本固定到完成证据，拒绝其它指标、错时刻、布尔数值和冒充真实来源',()=>{
 const sample={channel_key:'oxygen',metric_code:41206,value:0,unit:'mg/L',observed_at:'2026-10-24T12:02:00Z',quality:'SUSPECT',calibration_state:'AUTO_CHECKED',source_type:'TEST_GENERATOR',test_only:true,private_key:'stripped'}
 const parsed=parseInitialJob({...completeInitialJob,first_sample:sample},initialScope)
 expect(parsed.first_sample?.value).toBe(0);expect(parsed.first_sample).not.toHaveProperty('private_key')
 for(const patch of [{channel_key:'old-probe'},{metric_code:41204},{value:true},{value:Infinity},{unit:'ppm'},{observed_at:'2026-10-24T12:02:01Z'},{source_type:'DEVICE'},{test_only:false}])expect(()=>parseInitialJob({...completeInitialJob,first_sample:{...sample,...patch}},initialScope)).toThrow()
 expect(()=>parseInitialJob({...configuredInitialJob,first_sample:sample},initialScope)).toThrow()
})
it('任务诊断只接受本型号通道，保留明确拒绝并剔除私密字段',()=>{
 const diagnostics={checked_at:'2026-10-24T12:00:00Z',ack_status:'REJECTED',ack_error_code:'CONFIG_APPLY_REJECTED',channels:[{channel_key:'oxygen',status:'TIMEOUT',error_code:'SENSOR_RESPONSE_TIMEOUT',reported_at:'2026-10-24T12:00:00Z',node_id:'private'}],payload:'private'}
 const parsed=parseInitialJob({...configuredInitialJob,diagnostics},initialScope)
 expect(parsed.diagnostics?.ack_status).toBe('REJECTED');expect(parsed.diagnostics).not.toHaveProperty('payload');expect(parsed.diagnostics?.channels[0]).not.toHaveProperty('node_id')
 for(const channels of [[{...diagnostics.channels[0],channel_key:'other'}],[diagnostics.channels[0],diagnostics.channels[0]]])expect(()=>parseInitialJob({...configuredInitialJob,diagnostics:{...diagnostics,channels}},initialScope)).toThrow()
})
import {configuredInitialJob,initialJob,initialOptions,initialPoint,initialPreview,initialRequest,initialScope,initialSubmission,completeInitialJob} from './test/sensorInitializationFixtures'
const copy=<T,>(value:T):T=>JSON.parse(JSON.stringify(value)) as T
it('窄目录与本人任务接收必要关系及原单位，不需要完整盒子payload',()=>{expect(parseInitialOptions(initialOptions,initialScope)).toEqual(initialOptions);expect(parseInitialJob(initialJob,initialScope)).toEqual(initialJob);expect(parseInitialPage({unit_id:initialScope.unit_id,items:[initialJob],has_more:false,next_cursor:null},initialScope).items).toHaveLength(1)})
it.each(['organization_id','station_id','unit_id','gateway_id'] as const)('目录/任务不接受另一%s的回执',field=>{expect(()=>parseInitialOptions({...initialOptions,[field]:'foreign'},initialScope)).toThrow();expect(()=>parseInitialJob({...initialJob,[field]:'foreign'},initialScope)).toThrow()})
it('未知总线不被补成可编辑；重复型号/测点/指标不能混入',()=>{const bus=copy(initialOptions);bus.buses[0].read_only=false as true;expect(()=>parseInitialOptions(bus,initialScope)).toThrow();expect(()=>parseInitialOptions({...initialOptions,points:[initialPoint,initialPoint]},initialScope)).toThrow();const model=copy(initialOptions);model.models[0].outputs.push(model.models[0].outputs[0]);expect(()=>parseInitialOptions(model,initialScope)).toThrow()})
it('preview只证明未应用的新探头值和双CAS，不接受整盒成功或改值',()=>{expect(parseInitialPreview(initialPreview,initialScope,initialJob,initialRequest)).toEqual(initialPreview);for(const patch of [{device_applied:true},{application_status:'APPLIED'},{task_version:2},{expected_revision:3},{revision:99},{new_device_config:{...initialPreview.new_device_config,modbus_address:6}}])expect(()=>parseInitialPreview({...initialPreview,...patch},initialScope,initialJob,initialRequest)).toThrow()})
it('保存回执必须仍为本人的同实体/位置/型号/目标版本，不把已保存称设备已应用',()=>{expect(parseInitialSaved({job:configuredInitialJob,replayed:false,submission:initialSubmission},initialScope,initialJob,initialRequest,initialPreview)).toEqual(configuredInitialJob);for(const patch of [{initialization_id:'91000000-0000-4000-8000-000000000099'},{asset_id:'old-device'},{point:{...initialPoint,point_id:'91000000-0000-4000-8000-000000000098'}},{version:1},{configuration:{...configuredInitialJob.configuration,target_revision:7}},{new_device_config:{...configuredInitialJob.new_device_config!,interval_seconds:60}}])expect(()=>parseInitialSaved({job:{...configuredInitialJob,...patch},replayed:false,submission:initialSubmission},initialScope,initialJob,initialRequest,initialPreview)).toThrow()})
it('本人列表不能混塘或重复任务；more必须带有效cursor',()=>{expect(()=>parseInitialPage({unit_id:'other',items:[],has_more:false,next_cursor:null},initialScope)).toThrow();expect(()=>parseInitialPage({unit_id:initialScope.unit_id,items:[initialJob,initialJob],has_more:false,next_cursor:null},initialScope)).toThrow();expect(()=>parseInitialPage({unit_id:initialScope.unit_id,items:[],has_more:true,next_cursor:null},initialScope)).toThrow()})
it('明确新建测点只接受当前塘与原名称的回执',()=>{expect(parseCreatedInitialPoint({...initialPoint,unit_id:initialScope.unit_id},initialScope,initialPoint.name)).toEqual(initialPoint);expect(()=>parseCreatedInitialPoint({...initialPoint,unit_id:'foreign'},initialScope,initialPoint.name)).toThrow();expect(()=>parseCreatedInitialPoint({...initialPoint,unit_id:initialScope.unit_id,name:'changed'},initialScope,initialPoint.name)).toThrow()})

it.each(['CONFIG_VERSION_CONFLICT','SENSOR_INITIAL_VERSION_CONFLICT','SENSOR_INITIAL_CLOSED','SENSOR_INITIAL_APPEND_ONLY','SENSOR_INITIAL_BASE_NOT_READY','EXISTING_SOURCE_UNPROVEN','DEVICE_PROFILE_NOT_VERIFIED','MODBUS_ADDRESS_CONFLICT','FUNCTION_FORBIDDEN','RESOURCE_NOT_FOUND'])('真实拒绝码%s可核对重读，不能误锁为未知成功',reasonCode=>{expect(initialUncertain({reasonCode})).toBe(false);expect(initialFailureText({reasonCode})).not.toMatch(/结果尚未确认/)})
it.each(['IDEMPOTENCY_CONFLICT','ADMIN_NETWORK_UNAVAILABLE','ADMIN_HTTP_500','SENSOR_INITIAL_RESPONSE_INVALID'])('未知或原请求需核对%s保留原内容与key',reasonCode=>expect(initialUncertain({reasonCode})).toBe(true))
it('窄状态只投影必要字段，额外旧payload/node/设备数组不会进入客户端资料',()=>{
 const raw={...initialOptions,node_id:'private-node',payload:'old-private-config',devices:[{asset_id:'old'}],models:[{...initialOptions.models[0],template:{raw:'private-registers'}}]}
 const parsed=parseInitialOptions(raw,initialScope);expect(parsed).not.toHaveProperty('node_id');expect(parsed).not.toHaveProperty('payload');expect(parsed).not.toHaveProperty('devices');expect(parsed.models[0]).not.toHaveProperty('template')
 const job=parseInitialJob({...initialJob,old_devices:[{secret:true}],configuration:{...initialJob.configuration,payload:'private'}},initialScope);expect(job).not.toHaveProperty('old_devices');expect(job.configuration).not.toHaveProperty('payload')
})
it('完成必须有本任务acceptedACK和合法采样的完整摘要，不能仅以保存/APPLIED/只读判完成',()=>{
 expect(parseInitialJob(completeInitialJob,initialScope).phase).toBe('COMPLETE')
 for(const acceptance of [{...completeInitialJob.acceptance,accepted_ack:false},{...completeInitialJob.acceptance,valid_sample:false},{...completeInitialJob.acceptance,ack_at:null},{...completeInitialJob.acceptance,sample_observed_at:null},{...completeInitialJob.acceptance,completed_at:null},{...completeInitialJob.acceptance,state:'PENDING'}])expect(()=>parseInitialJob({...completeInitialJob,acceptance},initialScope)).toThrow()
 expect(()=>parseInitialJob({...completeInitialJob,can_edit:true,read_only:false},initialScope)).toThrow()
 expect(()=>parseInitialJob({...completeInitialJob,phase:'CONFIGURED'},initialScope)).toThrow()
 expect(parseInitialJob({...configuredInitialJob,can_edit:false,read_only:true},initialScope).phase).toBe('CONFIGURED')
})
it('不可变submission确认原请求，freshJob可已完成或后来本人调整，不能猜exact完成版本',()=>{
 expect(parseInitialSaved({job:completeInitialJob,replayed:true,submission:initialSubmission},initialScope,initialJob,initialRequest,initialPreview)).toEqual(completeInitialJob)
 const latest={...configuredInitialJob,version:3,new_device_config:{...configuredInitialJob.new_device_config!,modbus_address:6},configuration:{...configuredInitialJob.configuration,target_revision:6}}
 expect(parseInitialSaved({job:latest,replayed:true,submission:initialSubmission},initialScope,initialJob,initialRequest,initialPreview)).toEqual(latest)
 for(const patch of [{expected_task_version:2},{expected_revision:3},{task_version_after_save:3},{configuration_revision:8},{payload_hash:'b'.repeat(64)},{new_device_config:{...initialSubmission.new_device_config,interval_seconds:60}}])expect(()=>parseInitialSaved({job:latest,replayed:true,submission:{...initialSubmission,...patch}},initialScope,initialJob,initialRequest,initialPreview)).toThrow()
})
it('noop preview只能保持原revision，不伪造新版本或deviceApplied',()=>{
 expect(parseInitialPreview({...initialPreview,noop:true,revision:4},initialScope,initialJob,initialRequest).revision).toBe(4)
 expect(()=>parseInitialPreview({...initialPreview,noop:true},initialScope,initialJob,initialRequest)).toThrow()
 expect(()=>parseInitialPreview({...initialPreview,noop:undefined},initialScope,initialJob,initialRequest)).toThrow()
})

it('同塘历史列表接受已移走盒子的冻结任务，不借当前盒目录，外公司/外塘仍拒绝',()=>{const unit={organization_id:initialScope.organization_id,station_id:initialScope.station_id,unit_id:initialScope.unit_id};const moved={...completeInitialJob,gateway_id:'91000000-0000-4000-8000-000000000077'};expect(parseOwnInitialPage({unit_id:unit.unit_id,items:[moved],has_more:false,next_cursor:null},unit).items[0].gateway_id).toBe(moved.gateway_id);expect(()=>parseOwnInitialPage({unit_id:unit.unit_id,items:[{...moved,organization_id:'foreign'}],has_more:false,next_cursor:null},unit)).toThrow();expect(()=>parseOwnInitialPage({unit_id:unit.unit_id,items:[{...moved,unit_id:'foreign'}],has_more:false,next_cursor:null},unit)).toThrow()})

it('完成摘要必须保持设备与本地合成来源诚实配对，待接入摘要仍可未知',()=>{
 for(const [source_type,test_only] of [['TEST_GENERATOR',false],['TEST_GENERATOR',null],['DEVICE',true],['DEVICE',null],['UNKNOWN',false],[null,null]])expect(()=>parseInitialJob({...completeInitialJob,acceptance:{...completeInitialJob.acceptance,source_type,test_only}},initialScope)).toThrow()
 for(const [source_type,test_only] of [['DEVICE',false],['TEST_GENERATOR',true]])expect(parseInitialJob({...completeInitialJob,acceptance:{...completeInitialJob.acceptance,source_type,test_only}},initialScope).phase).toBe('COMPLETE')
 expect(parseInitialJob(initialJob,initialScope).acceptance.source_type).toBeNull()
})
