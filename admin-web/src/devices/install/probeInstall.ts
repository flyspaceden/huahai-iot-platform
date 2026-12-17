// 加探头的两条后台路：有“网关与采集配置”的人存整份设置，只有“加探头”的人走首次配置任务。页面只认 ProbeInstaller，两类账号看到的一样。
import type { usePondApi } from '../../AdminPondContext'
import { adminApi } from '../../api'
import type { FarmClient } from '../../api/farm'
import { buildProbeDevice, type CollectionConfig, type Point, type PublishedModel, type RuntimeStatus, type SensorTemplate } from '../../collectionConfig'
import { parseCreatedInitialPoint, parseInitialJob, parseInitialOptions, parseInitialPreview, parseInitialSaved, type InitialJob, type InitialPoint, type InitialPreview, type InitialRequest, type InitialScope } from '../../sensorInitialization'
import { reasonOf } from '../../useCommand'
import { canDo, devicesApi, type BoxDetail, type DeviceAccess, type ModelExtras, type Reading } from '../devices.api'
import { RESEND_FIRST } from '../box/settingsText'
import { readBoxConfiguration, saveBoxConfiguration, type BoxConfiguration } from '../dialogs/boxConfiguration'
import { explained } from '../dialogs/shared'

export type ProbeModel = ModelExtras & { template_id: string; version: number; manufacturer: string; model_name: string; /** 只有存整份设置的那条路给。 */ template?: SensorTemplate }
/** 这一路上已经用掉的地址；name 为 null 是查不到是哪只。 */
export type UsedAddress = { address: number; name: string | null; enabled: boolean }
export type ProbePort = { bus_id: string; /** 9600、8 位、无校验、1 停止位：只有这样才能在这里改地址。 */ standard: boolean; used: UsedAddress[] }
/** WAITING：盒子还没收到上一份设置；REJECTED：盒子没接受；UNPROVEN：盒子上有探头没核对过。 */
export type ProbeReadiness = 'READY' | 'WAITING' | 'REJECTED' | 'UNPROVEN' | 'BLOCKED'
export type ProbeOptions = {
  models: ProbeModel[]; ports: ProbePort[]; readiness: ProbeReadiness
  /** 盒子已收到最新设置，能当场改探头地址。 */
  applied: boolean
  /** 改地址要看的：哪几路、哪些地址在用。 */
  configuration: CollectionConfig
  /** 回应丢了、其实已经存上的这一只。 */
  added: ProbeDraft | null
}
export type ProbeDraft = { model: ProbeModel; busId: string; address: number }
export type ProbeProgress = {
  applied: boolean; rejected: boolean
  /** 盒子说读不到这只探头的时间；没说过是 null。 */
  failedAt: string | null
  readings: Reading[]
}
export type ProbeInstaller = {
  options: () => Promise<ProbeOptions>
  /** 同一个 key 再调：已经有结果的步骤跳过，没结果的那一步按原内容、原编号重发。回的是存上的那份：前一次其实已经存上时，以那次为准。 */
  submit: (draft: ProbeDraft, key: string) => Promise<ProbeDraft>
  /** 别人刚改过设置：重读；这只其实已经存上时返回它。 */
  recheck: () => Promise<ProbeDraft | undefined>
  progress: () => Promise<ProbeProgress>
}
type Deps = { client: FarmClient; org: string; api: ReturnType<typeof usePondApi> }

const INTERVAL = 30, NAME_MAX = 120
export const modelKey = (model: Pick<ProbeModel, 'template_id' | 'version'>) => `${model.template_id}@${model.version}`

/** 测点名称：“{塘名} {测什么}”，重了加“ 2”。太长时截塘名。 */
export function pointName(place: string, measure: string, taken: Iterable<string>): string {
  const used = new Set([...taken].map(name => name.trim().toLowerCase()))
  for (let n = 1; ; n++) {
    const tail = measure.slice(0, 100) + (n > 1 ? ` ${n}` : '')
    const name = `${place.slice(0, NAME_MAX - tail.length - 1).trim()} ${tail}`.trim()
    if (!used.has(name.toLowerCase())) return name
  }
}

/** 同厂家同型号两边都有时只留平台的；同一个型号只留最新一版。 */
export function currentModels(models: ProbeModel[]): ProbeModel[] {
  const same = (model: ProbeModel) => JSON.stringify([model.manufacturer.trim().toLowerCase(), model.model_name.trim().toLowerCase()])
  const platform = new Set(models.filter(model => model.platform).map(same))
  const listed = models.filter(model => model.platform || !platform.has(same(model)))
  return listed.filter(model => !listed.some(other => other.template_id === model.template_id && other.version > model.version))
}

const withExtras = (extras: Partial<ModelExtras> | undefined, name: string): ModelExtras => ({
  display_name: extras?.display_name || name, use_kind: extras?.use_kind ?? null, factory_address: extras?.factory_address ?? null,
  address_profile: extras?.address_profile ?? null, platform: extras?.platform === true,
})
const rejectedBy = (detail: BoxDetail) => detail.notices.some(notice => notice.code === 'SETTINGS_REJECTED')
function portsOf(buses: CollectionConfig['buses'], detail: BoxDetail, inUse: (busId: string) => number[]): ProbePort[] {
  return buses.map(bus => {
    const enabled = inUse(bus.bus_id), known = detail.probes.filter(probe => probe.bus_id === bus.bus_id)
    return {
      bus_id: bus.bus_id, standard: bus.baudrate === 9600 && bus.data_bits === 8 && bus.parity === 'N' && bus.stop_bits === 1,
      used: [...known.map(probe => ({ address: probe.address, name: probe.name, enabled: enabled.includes(probe.address) })),
        ...enabled.filter(address => !known.some(probe => probe.address === address)).map(address => ({ address, name: null, enabled: true }))],
    }
  })
}

const TEXT: Record<string, string> = {
  PUBLISHED_TEMPLATE_UNTRUSTED: RESEND_FIRST,
  TEMPLATE_PLATFORM_CONFLICT: '这个型号和平台名单里的对不上，请联系平台。',
  TEMPLATE_NOT_PUBLISHED: '这个型号现在不能用，请返回重新选型号。',
  BASE_BOX_WEATHER_ONLY: '这台盒子装在基地上，只能接气象探头。水质和土壤探头请接到塘或地块的盒子上。',
  SAMPLING_INTERVAL_BELOW_PROFILE: '盒子上有探头读得太勤，请先到盒子页把“多久读一次”调长。',
  MODBUS_ADDRESS_CONFLICT: '这个地址刚被别的探头用了，请换一个。',
  BUS_CAPACITY_EXCEEDED: '这一路接不下更多探头了，请接到另一路或另一台盒子。',
  MESSAGE_CAPACITY_EXCEEDED: '这台盒子接不下更多探头了，请接到另一台盒子。',
  DEVICE_CAPACITY_EXCEEDED: '这台盒子接不下更多探头了，请接到另一台盒子。',
  CHANNEL_CAPACITY_EXCEEDED: '这台盒子接不下更多探头了，请接到另一台盒子。',
  CONFIG_SIZE_EXCEEDED: '这台盒子接不下更多探头了，请接到另一台盒子。',
  BUS_COUNT_UNSUPPORTED: '盒子的设置和型号对不上，请联系平台。',
  CONFIG_BUS_LIST_INVALID: '盒子的设置和型号对不上，请联系平台。',
  CONFIGURATION_INVALID: '盒子不接受这只探头的设置，请联系平台。',
  CONFIG_METRIC_STATION_MISMATCH: '这种探头不能用在这个基地，请联系平台。',
  CONFIG_METRIC_UNAVAILABLE: '这种探头的读数平台还不能收，请联系平台。',
  CONFIG_METRIC_UNIT_MISMATCH: '这个型号的资料有误，请联系平台。',
  CONFIG_METRIC_VALIDATION_UNAVAILABLE: '现在不能加探头，请稍后再试。',
  DEVICE_PROFILE_NOT_VERIFIED: '这台盒子还没上线过，上线后再加。',
  SENSOR_INITIAL_BASE_NOT_READY: '盒子还没收到上一只的设置，请稍等。',
  EXISTING_SOURCE_UNPROVEN: '这台盒子的安装记录要先核对，请联系公司负责人。',
}
const CONFLICTS = ['CONFIG_VERSION_CONFLICT', 'SENSOR_INITIAL_VERSION_CONFLICT', 'VERSION_CONFLICT']
const told = <T,>(request: Promise<T>): Promise<T> => explained(request, TEXT).catch((error: unknown) => {
  if (CONFLICTS.includes(reasonOf(error))) throw { reasonCode: 'VERSION_CONFLICT', status: 409 }
  throw error
})

/** 建测点。建好了但后面没存上的，换了编号再试时接着用，不再建一个。 */
function pointMaker(detail: BoxDetail, api: Deps['api'], listNames: () => Promise<string[]>, parse: (value: unknown, name: string) => InitialPoint) {
  const unit = detail.unit!
  let made: { measure: string; point: InitialPoint } | null = null
  let pending: { key: string; name: string; taken: string[] } | null = null
  return async (measure: string, key: string): Promise<InitialPoint> => {
    if (made?.measure === measure) return made.point
    if (pending?.key !== key) {
      const taken = await listNames()
      pending = { key, taken, name: pointName(unit.name, measure, taken) }
    }
    for (const mine = pending; ;) {
      try {
        const value = await api.mutate<unknown>('/measurement-points', 'POST', { station_id: detail.station.station_id, name: mine.name }, { idempotencyKey: `${key}-point-${mine.taken.length}` })
        made = { measure, point: parse(value, mine.name) }
        return made.point
      } catch (error) {
        // 同一个基地里另一口同名的塘占了这个名字
        if (reasonOf(error) !== 'POND_POINT_CONFLICT') throw error
        mine.taken.push(mine.name)
        mine.name = pointName(unit.name, measure, mine.taken)
      }
    }
  }
}

/** 按这个人的权限挑一条路。盒子要装着（detail.unit 不为 null）。 */
export function probeInstaller(access: DeviceAccess, detail: BoxDetail, deps: Deps): ProbeInstaller {
  return canDo(access, deps.org, 'CONFIGURE') ? wholeConfiguration(detail, deps) : firstSetup(detail, deps)
}

function wholeConfiguration(detail: BoxDetail, { client, org, api }: Deps): ProbeInstaller {
  const gateway = detail.box.gateway_id, path = `/gateways/${encodeURIComponent(gateway)}`, station = detail.station.station_id
  const assetId = crypto.randomUUID()
  const makePoint = pointMaker(detail, api,
    async () => (await api.read<Point[]>('/measurement-points?station_id=' + encodeURIComponent(station))).map(point => point.name),
    (value, name) => parseCreatedInitialPoint(value, { organization_id: org, station_id: station, unit_id: detail.unit!.unit_id, gateway_id: gateway }, name))
  let attempt: { key: string; draft: ProbeDraft; saved: BoxConfiguration; target: CollectionConfig } | null = null
  const mine = (saved: BoxConfiguration) => saved.configuration.devices.find(device => device.asset_id === assetId)
  const added = (saved: BoxConfiguration) => mine(saved) ? attempt!.draft : undefined
  return {
    async options() {
      const [saved, catalog, fresh] = await Promise.all([
        readBoxConfiguration(api, gateway),
        adminApi.read<{ published: Array<PublishedModel & { manufacturer?: string } & Partial<ModelExtras>> }>(`/sensor-model-templates?organization_id=${encodeURIComponent(org)}&summary=true`),
        devicesApi.box(client, org, gateway),
      ])
      const { configuration } = saved
      return {
        models: catalog.published.map(model => ({ template_id: model.template.template_id, version: model.template.version, manufacturer: model.manufacturer ?? '', model_name: model.model_name, template: model.template, ...withExtras(model, model.model_name) })),
        ports: portsOf(configuration.buses, fresh, busId => configuration.devices.filter(device => device.enabled && device.bus_id === busId).map(device => device.modbus_address)),
        readiness: saved.empty || saved.applied ? 'READY' : rejectedBy(fresh) ? 'REJECTED' : 'WAITING', applied: saved.applied, configuration, added: added(saved) ?? null,
      }
    },
    submit: (draft, key) => told((async () => {
      if (attempt?.key !== key) {
        const { model, busId, address } = draft, point = await makePoint(model.display_name, key), saved = await readBoxConfiguration(api, gateway)
        const already = added(saved)
        if (already) return already
        const device = buildProbeDevice({ asset_id: assetId, point_id: point.point_id, bus_id: busId, modbus_address: address, interval_seconds: INTERVAL, enabled: true, template: model.template! })
        attempt = { key, draft, saved, target: { ...saved.configuration, devices: [...saved.configuration.devices, device] } }
      }
      await saveBoxConfiguration(api, gateway, attempt.target, attempt.saved.revision, key)
      return attempt.draft
    })()),
    recheck: async () => added(await readBoxConfiguration(api, gateway)),
    async progress() {
      const [saved, fresh, runtime] = await Promise.all([
        readBoxConfiguration(api, gateway), devicesApi.box(client, org, gateway),
        // 只用来早点知道读不到，没有它也能等
        api.read<RuntimeStatus>(path + '/runtime-status').catch(() => null),
      ])
      const device = mine(saved), reports = runtime?.channels.filter(report => device?.channels.some(channel => channel.channel_id === report.channel_id)) ?? []
      return progressOf(fresh, assetId, saved.applied && !!device, reports)
    },
  }
}

function firstSetup(detail: BoxDetail, { client, org, api }: Deps): ProbeInstaller {
  const gateway = detail.box.gateway_id, unitId = detail.unit!.unit_id
  const scope: InitialScope = { organization_id: org, station_id: detail.station.station_id, unit_id: unitId, gateway_id: gateway }
  const readOptions = async () => {
    const raw = await api.read<unknown>('/sensor-initialization-options?gateway_id=' + encodeURIComponent(gateway))
    return { raw, parsed: parseInitialOptions(raw, scope) }
  }
  const makePoint = pointMaker(detail, api, async () => (await readOptions()).parsed.points.map(point => point.name), (value, name) => parseCreatedInitialPoint(value, scope, name))
  const taskPath = (task: InitialJob) => '/sensor-initializations/' + encodeURIComponent(task.initialization_id)
  /** 建好的任务和它的型号；没存上时换了编号再试也接着用它。 */
  let job: InitialJob | null = null, jobModel: ProbeModel | null = null
  let attempt: { key: string; request?: InitialRequest; preview?: InitialPreview } | null = null
  const reread = async () => {
    if (!job) return
    const next = parseInitialJob(await api.read<unknown>(taskPath(job)), scope)
    // 读的时候可能已经换了型号、另建了任务，或这个任务刚存上：迟到的旧资料不要
    if (next.initialization_id === job.initialization_id && next.version >= job.version) job = next
  }
  const added = (): ProbeDraft | undefined => job && job.phase !== 'DRAFT' ? { model: jobModel!, busId: job.new_device_config!.bus_id, address: job.new_device_config!.modbus_address } : undefined
  const fits = (task: InitialJob, model: ProbeModel, point: InitialPoint) => task.model.template_id === model.template_id && task.model.version === model.version && task.point.point_id === point.point_id
  return {
    async options() {
      const [{ raw, parsed }, fresh] = await Promise.all([readOptions(), devicesApi.box(client, org, gateway), reread()])
      const { revision, reported_revision, sync_status } = parsed.configuration, { state, reason_code } = parsed.readiness
      const extras = (raw as { models: Array<{ template_id: string; version: number } & Partial<ModelExtras>> }).models
      return {
        models: parsed.models.map(({ template_id, version, manufacturer, model_name }) => ({ template_id, version, manufacturer, model_name, ...withExtras(extras.find(item => item.template_id === template_id && item.version === version), model_name) })),
        ports: portsOf(parsed.buses, fresh, busId => parsed.buses.find(bus => bus.bus_id === busId)!.occupied_addresses),
        readiness: state === 'READY' && parsed.can_create ? 'READY' : reason_code === 'EXISTING_SOURCE_UNPROVEN' ? 'UNPROVEN'
          : reason_code === 'SENSOR_INITIAL_BASE_NOT_READY' ? rejectedBy(fresh) ? 'REJECTED' : 'WAITING' : 'BLOCKED',
        applied: revision > 0 && sync_status === 'APPLIED' && reported_revision === revision,
        added: added() ?? null,
        // 这条路拿不到整份设置，只补改地址要看的几项
        configuration: {
          node_id: '', buses: parsed.buses.map(({ bus_id, baudrate, data_bits, parity, stop_bits }) => ({ bus_id, baudrate, data_bits, parity, stop_bits })),
          devices: parsed.buses.flatMap(bus => bus.occupied_addresses.map(address => ({
            asset_id: `${bus.bus_id}-${address}`, point_id: '', bus_id: bus.bus_id, modbus_address: address, interval_seconds: INTERVAL, enabled: true,
            template: { template_id: '', version: 0, source_ref: '', blocks: [], outputs: [] }, channels: [],
          }))),
        },
      }
    },
    submit: ({ model, busId, address }, key) => told((async () => {
      if (attempt?.key !== key) {
        const already = added()
        if (already) return already
        attempt = { key }
      }
      const mine = attempt, point = await makePoint(model.display_name, key)
      if (!job || !fits(job, model, point)) {
        const created = parseInitialJob(await api.mutate<unknown>('/sensor-initializations', 'POST',
          { unit_id: unitId, gateway_id: gateway, point_id: point.point_id, name: point.name, template_id: model.template_id, template_version: model.version }, { idempotencyKey: key + '-create' }), scope)
        if (!fits(created, model, point)) throw { reasonCode: 'SENSOR_INITIAL_RESPONSE_INVALID' }
        job = created; jobModel = model
      }
      if (!mine.request) {
        const { parsed } = await readOptions(), { min_interval_seconds: min, max_interval_seconds: max } = parsed.limits
        mine.request = {
          unit_id: unitId, expected_task_version: job.version, expected_revision: parsed.configuration.revision,
          bus_id: busId, modbus_address: address, interval_seconds: Math.max(min, Math.min(INTERVAL, max)), enabled_channel_keys: job.model.outputs.map(output => output.channel_key),
        }
      }
      const { request } = mine
      mine.preview ??= parseInitialPreview(await api.mutate<unknown>(taskPath(job) + '/preview', 'POST', request, { idempotencyKey: key + '-preview' }), scope, job, request)
      job = parseInitialSaved(await api.mutate<unknown>(taskPath(job) + '/save', 'POST', request, { idempotencyKey: key + '-save' }), scope, job, request, mine.preview)
      return added()!
    })()),
    async recheck() {
      await reread()
      return added()
    },
    async progress() {
      const [next, fresh] = await Promise.all([api.read<unknown>(taskPath(job!)).then(value => parseInitialJob(value, scope)), devicesApi.box(client, org, gateway)])
      return progressOf(fresh, next.asset_id, next.acceptance.accepted_ack, next.diagnostics?.channels ?? [])
    },
  }
}

function progressOf(detail: BoxDetail, assetId: string, applied: boolean, reports: Array<{ status: string; reported_at?: string }>): ProbeProgress {
  const probe = detail.probes.find(item => item.asset_id === assetId), readings = probe?.readings ?? []
  const failed = reports.length > 0 && reports.every(report => ['TIMEOUT', 'READ_ERROR'].includes(report.status))
  return {
    // 读到了就是收到设置了；只看时间，数值不合格也算读到
    applied: applied || readings.some(item => item.observed_at !== null), rejected: rejectedBy(detail),
    failedAt: failed ? reports.map(report => report.reported_at ?? '').sort().at(-1)! : null, readings,
  }
}
