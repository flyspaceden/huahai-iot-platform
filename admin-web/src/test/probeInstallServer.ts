// 加探头两条后台路共用的假后台：存下来的设置、任务和测点都记着，测试里可以让某一步出错。
import { vi } from 'vitest'
import { initialJob, initialModel, initialOptions, initialPreview } from './sensorInitializationFixtures'
import { boxDetail, ids, probeDetail, reading } from './devicesMock'
import type { BoxDetail, ModelExtras, UseKind } from '../devices/devices.api'

type Body = Record<string, unknown>
export type Call = { step: string; body: Body; key: string }
const model = (template_id: string, display_name: string, use_kind: UseKind | null, over: Partial<ModelExtras> = {}) => ({
  ...initialModel, template_id, version: 1, manufacturer: '测试厂家', model_name: template_id.toUpperCase(),
  display_name, use_kind, factory_address: 5, address_profile: null as string | null, platform: true, ...over,
})
export const serverModels = [model('water-a', '水质四合一', 'WATER'), model('ph-b', 'pH 电极', 'WATER', { address_profile: 'LD758C_ID_0064_V1', factory_address: 1 }), model('soil-c', '土壤五合一', 'SOIL'), model('weather-d', '气象站', 'WEATHER'), model('hk-e', '温湿度', 'WEATHER', { address_profile: 'HK_TH_ID_000A_V1', factory_address: 1 })]
const bus = (bus_id: string, baudrate: number) => ({ bus_id, baudrate, data_bits: 8, parity: 'N', stop_bits: 1 })

export function probeServer(detail: BoxDetail = boxDetail(), buses = ['rs485-1'], baudrate = 9600) {
  const scope = { organization_id: ids.org, station_id: ids.station, unit_id: ids.unit, gateway_id: detail.box.gateway_id }
  const template = (item: typeof serverModels[number]) => ({ template_id: item.template_id, version: item.version, source_ref: 'test', blocks: [{ block_id: 'b', function: 3, start: 0, count: 2 }],
    outputs: item.outputs.map(({ channel_key, metric_code, unit }) => ({ channel_key, metric_code, unit, block_id: 'b', register_offset: 0, data_type: 'uint16', byte_order: 'AB', scale: 1, offset: 0, reject_negative: false })) })
  const installed = detail.probes.map(probe => ({ asset_id: probe.asset_id, point_id: ids.order, bus_id: probe.bus_id, modbus_address: probe.address, interval_seconds: 60, enabled: true, template: template(serverModels[0]), channels: [] }))
  const state = {
    detail, scope, revision: 4, reported: 4, sync: 'APPLIED', points: ['塘边东侧'], devices: installed as Body[], job: null as Body | null,
    calls: [] as Call[], /** 某一步下一次怎么出错；after 为 true 时先存上再断。 */ fail: {} as Record<string, { error: unknown; after?: boolean } | undefined>,
    values: false, /** 读到了，但数值不合格。 */ poor: false, unit: '℃', timeoutAt: null as string | null,
  }
  const asset = () => String(state.job?.asset_id ?? state.devices.at(-1)!.asset_id)
  const answers = (): BoxDetail => ({ ...state.detail, probes: [...state.detail.probes, ...(state.values ? [probeDetail({ device_id: ids.otherProbe, asset_id: asset(), address: 9, readings: [reading({ value: state.poor ? null : 25.1, unit: state.unit })] })] : [])] })
  const read = vi.fn(async (full: string): Promise<unknown> => {
    const path = full.split('?')[0]
    if (path.endsWith('/runtime-status')) return { channels: state.timeoutAt ? (state.devices.at(-1)!.channels as Array<{ channel_id: string }>).map(item => ({ channel_id: item.channel_id, status: 'TIMEOUT', reported_at: state.timeoutAt })) : [] }
    if (path.endsWith('/configuration')) return { desired_revision: state.revision, reported_revision: state.reported, sync_status: state.sync, binding_current: true, node_id: 'n', bus_ids: buses, payload: JSON.stringify({ schema: 1, revision: state.revision, node_id: 'n', buses: buses.map(id => bus(id, baudrate)), devices: state.devices }) }
    if (path === '/sensor-model-templates') return { published: serverModels.map(item => ({ ...item, organization_id: ids.org, template: template(item) })) }
    if (path === '/measurement-points') return state.points.map((name, index) => ({ point_id: `p${index}`, name }))
    if (path === '/sensor-initialization-options') {
      const ready = state.sync === 'APPLIED'
      return { ...initialOptions, ...scope, can_create: ready, readiness: { state: ready ? 'READY' : 'BLOCKED', reason_code: ready ? null : 'SENSOR_INITIAL_BASE_NOT_READY' }, configuration: { revision: state.revision, reported_revision: state.reported, sync_status: state.sync },
        buses: buses.map(id => ({ ...bus(id, baudrate), read_only: true, occupied_addresses: state.devices.filter(item => item.bus_id === id).map(item => item.modbus_address) })), points: state.points.map((name, index) => ({ point_id: `93000000-0000-4000-8000-00000000000${index}`, name })), models: serverModels }
    }
    if (path.startsWith('/sensor-initializations/')) return { ...state.job, ...(state.timeoutAt ? { diagnostics: { checked_at: state.timeoutAt, ack_status: 'APPLIED', ack_error_code: null, channels: [{ channel_key: 'oxygen', status: 'TIMEOUT', error_code: null, reported_at: state.timeoutAt }] } } : {}) }
    throw new Error('没准备 ' + full)
  })
  const save = (step: string, body: Body): unknown => {
    if (step === 'point') { state.points.push(String(body.name)); return { point_id: '94000000-0000-4000-8000-000000000001', name: body.name, unit_id: ids.unit } }
    if (step === 'create') {
      const used = serverModels.find(item => item.template_id === body.template_id)!
      const { template_id, version, model_name, manufacturer, outputs } = used
      return state.job = { ...initialJob, ...scope, initialization_id: `95000000-0000-4000-8000-00000000000${state.calls.filter(call => call.step === 'create').length}`, name: body.name, point: { point_id: body.point_id, name: body.name }, model: { template_id, version, model_name, manufacturer, outputs } }
    }
    const next = { bus_id: body.bus_id, modbus_address: body.modbus_address, interval_seconds: body.interval_seconds, enabled_channel_keys: body.enabled_channel_keys }
    if (step === 'preview') return body.desired ? {} : { ...initialPreview, ...scope, initialization_id: state.job!.initialization_id, new_device_config: next }
    if (body.desired) state.devices = (body.desired as { devices: Body[] }).devices
    else {
      state.job = { ...state.job, phase: 'CONFIGURED', version: 2, new_device_config: next, configuration: { base_revision: 4, target_revision: 5, reported_revision: 4, sync_status: 'WAITING_DEVICE', application_state: 'WAITING_DEVICE' } }
      state.devices = [...state.devices, next]
    }
    state.revision = 5; state.sync = 'WAITING_DEVICE'
    return { job: state.job, replayed: false, submission: { expected_task_version: body.expected_task_version, expected_revision: 4, task_version_after_save: 2, configuration_revision: 5, payload_hash: initialPreview.payload_hash, new_device_config: next } }
  }
  const done = new Map<string, unknown>()
  const mutate = vi.fn(async (full: string, _method: string, body: Body, options: { idempotencyKey: string }): Promise<unknown> => {
    const path = full.split('?')[0], key = options.idempotencyKey
    const step = path === '/measurement-points' ? 'point' : path === '/sensor-initializations' ? 'create' : path.endsWith('/preview') ? 'preview' : 'save'
    state.calls.push({ step, body, key })
    const failure = state.fail[step]
    state.fail[step] = undefined
    if (failure && !failure.after) throw failure.error
    // 和真后台一样：存过的按编号回原来的结果，没存过的先比版本号；整份设置的检查不记编号
    if (!done.has(key)) {
      if ('expected_revision' in body && body.expected_revision !== state.revision) throw { reasonCode: body.desired ? 'CONFIG_VERSION_CONFLICT' : 'SENSOR_INITIAL_VERSION_CONFLICT', status: 409 }
      const result = save(step, body)
      if (step === 'preview' && body.desired) { if (failure) throw failure.error; return result }
      done.set(key, result)
    }
    if (failure) throw failure.error
    return done.get(key)
  })
  /** 盒子收到设置了。 */
  const apply = () => {
    state.reported = state.revision; state.sync = 'APPLIED'
    if (state.job) state.job = { ...state.job, acceptance: { ...initialJob.acceptance, accepted_ack: true, ack_at: '2026-12-16T02:00:00+00:00' }, configuration: { base_revision: 4, target_revision: 5, reported_revision: 5, sync_status: 'APPLIED', application_state: 'APPLIED' } }
  }
  return { state, read, mutate, apply, answers }
}
