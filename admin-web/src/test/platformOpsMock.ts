// 平台运维三页测试用的假资料，名称和编号都是编的。
import type { GatewayVersions, ModelRequest, PlatformGateway, PlatformModel, PlatformRequest } from '../devices/devices.api'
import { ids } from './devicesMock'

const AT = '2026-12-16T02:00:00Z'
export const requestId = '90000000-0000-4000-8000-000000000001'
export const companies = [{ organization_id: ids.org, name: '示例养殖公司' }, { organization_id: ids.otherOrg, name: '另一家公司' }]

export const platformGateway = (over: Partial<PlatformGateway> = {}): PlatformGateway => ({
  gateway_id: ids.box, organization_id: ids.otherOrg, organization_name: '另一家公司', station_name: '示例基地', unit_id: ids.unit, name: '3 号塘的盒子', serial_no: 'SN-TEST-3', gateway_code: 'GW-TEST-3',
  version: 7, auth_status: 'ACTIVE', retirement: null, problem: 'OFFLINE', last_contact_at: '2026-12-14T02:00:00Z', last_data_at: '2026-12-14T02:00:00Z',
  stages: { written: true, online: false, data: false }, stopped_at: 'ONLINE', onboarding: null, requests: [], legacy_sensors: [], credential_expires_at: '2027-12-01T02:00:00Z', credential_state: 'OK', actions: ['QUARANTINE', 'REVOKE'], ...over,
})
export const platformRequest = (over: Partial<PlatformRequest> = {}): PlatformRequest => ({
  kind: 'CREDENTIAL', request_id: requestId, action: 'ROTATE', status: 'PENDING_REVIEW', version: 2, reason: '换了主板', actor_name: '平台同事', created_at: AT, maintenance_required: false, can_approve: true, can_cancel: false, ...over,
})
/** 装到一半的、离线的、正常有申请和旧登记的各一台。 */
export const platformGateways = () => [
  platformGateway({ gateway_id: ids.otherBox, name: '装到一半的盒子', serial_no: null, problem: 'INSTALLING', last_contact_at: null, last_data_at: null, stages: { written: false, online: false, data: false }, stopped_at: 'WRITTEN', credential_expires_at: null, credential_state: 'NONE', actions: ['RESTART_INSTALL'],
    onboarding: { session_id: ids.session, phase: 'EXPIRED', step: 'PREPARED', mine: false, actor_name: '安装员', expires_at: '2026-12-15T02:00:00Z', restartable: true } }),
  platformGateway(),
  platformGateway({ gateway_id: ids.twoBusBox, name: '正常的盒子', serial_no: 'SN-TEST-20', problem: null, last_contact_at: AT, last_data_at: AT, stages: { written: true, online: true, data: true }, stopped_at: null, credential_expires_at: '2027-01-08T02:00:00Z', credential_state: 'EXPIRING',
    requests: [platformRequest()], legacy_sensors: [{ sensor_id: 's1', sensor_code: 'OLD-1', metric_code: 1, metric_name: '水温', modbus_address: 1 }], actions: ['EXTEND', 'APPROVE', 'RETIRE_LEGACY', 'REVOKE'] }),
]

const box = (n: number, name: string, version: string | null) => ({ gateway_id: `40000000-0000-4000-8000-00000000010${n}`, organization_id: ids.otherOrg, organization_name: '另一家公司', name, version })
export const gatewayVersions = (): GatewayVersions[] => [
  { hardware: 'ED1-V2', display_name: 'ED1 V2', latest_version: '2.2.0', up_to_date: 3, behind: [box(1, '1 号塘的盒子', '2.1.0')], unknown: [box(2, '没报过版本的盒子', null)] },
  { hardware: 'OLD-1', display_name: 'OLD-1', latest_version: null, up_to_date: 0, behind: [], unknown: [box(3, '老盒子', '0.9.0')] },
  { hardware: null, display_name: null, latest_version: null, up_to_date: 0, behind: [], unknown: [box(4, '不认识的盒子', null)] },
]

export const modelTemplate = (template_id: string, metric_code = 2, unit = 'mg/L') => ({
  template_id, version: 1, source_ref: '说明书第 2 页', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 1 }],
  outputs: [{ channel_key: 'value', metric_code, unit, block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false }],
})
export const platformModel = (over: Partial<PlatformModel> = {}): PlatformModel => ({
  template_id: 'do-a', version: 1, manufacturer: '示例厂家', model_name: 'DO-100', hardware_revision: null, template: modelTemplate('do-a'), display_name: '溶解氧探头', use_kind: 'WATER', factory_address: 1, address_profile: null,
  status: 'LISTED', version_lock: 4, source_organization: { id: ids.org, name: '示例养殖公司' }, in_use: 12, published_at: AT, updated_at: AT, ...over,
})
export const modelRequest = (over: Partial<ModelRequest> = {}): ModelRequest => ({
  request_id: requestId, organization: { id: ids.otherOrg, name: '另一家公司' }, requested_by_name: '设备员', manufacturer: '某厂', model_name: 'PH-200', note: '测酸碱度', status: 'OPEN', template_id: null, template_version: null, created_at: AT, handled_at: null, ...over,
})
export const metrics = [{ code: '1', name: '水温', unit: '℃' }, { code: '2', name: '溶解氧', unit: 'mg/L' }, { code: '3', name: 'pH', unit: '—' }]
