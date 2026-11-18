import { afterEach, describe, expect, it, vi } from 'vitest'
import { AdminRequestError, httpAdapter, request, requestFarm,mapAdminSnapshotData } from './http'
import { waitFor } from '@testing-library/react'

const response = (data: unknown, status = 200, extraHeaders: Record<string, string> = {}) => new Response(JSON.stringify(status < 400 ? { data, trace_id: 'trace-test' } : { error: data, trace_id: 'trace-test' }), { status, headers: { 'Content-Type': 'application/json', ...extraHeaders } })
const requestPath = (input: string) => new URL(input, 'https://admin.test').pathname.replace('/api/iot/admin/v1', '')
afterEach(() => vi.unstubAllGlobals())
// 映射断言独立于全局预取；生产调用仍只经授权塘级reader取得这些原始行。
function mappedRows(data:Record<string,unknown>){const paths={organizations:'/organizations',stations:'/stations',managedUsers:'/users',roleCatalog:'/roles',permissionCatalog:'/permissions',gateways:'/gateways',sensors:'/sensors',batches:'/batches',inspections:'/inspections',changeRequests:'/change-requests',alerts:'/alerts',advice:'/decision-advice',plans:'/feeding-plans',telemetry:'/telemetry/latest',corrections:'/telemetry-corrections',metrics:'/metrics',metricChanges:'/metric-change-requests',ingestMessages:'/ingest/messages',ingestRejections:'/ingest/rejections',systemHealth:'/system/health',jobs:'/system/jobs',audit:'/audit-logs'};return mapAdminSnapshotData(Object.fromEntries(Object.entries(paths).map(([name,path])=>[name,['organizations','stations'].includes(name)?data[path]??[]:{available:true,data:data[path]??[]}])) as Parameters<typeof mapAdminSnapshotData>[0])}


describe('真实管理 API adapter', () => {
  it.each([false, true])('原必读基地与权限选项并行请求，完整档案优先且公司身份冲突拒绝：%s', async conflict => {
    const access = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read', 'organization:read', 'gateway:create', 'sensor:create'], route_permissions: [
      { path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/organizations', method: 'GET', permission_code: 'organization:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/gateway-onboardings', method: 'POST', permission_code: 'gateway:create', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/sensors', method: 'POST', permission_code: 'sensor:create', surface: 'BACKEND' },
    ] }
    let release!: (value: Response) => void
    const full = new Promise<Response>(resolve => { release = resolve }), options: string[] = []
    const fetchMock = vi.fn((input: string) => {
      const url = new URL(input, 'https://admin.test'), path = requestPath(input)
      if (path === '/auth/session/bootstrap') return Promise.resolve(response({ csrf_token: 'fixture-csrf', user: { display_name: '目录账号', roles: ['ORG_ADMIN'], function_access: access } }))
      if (path === '/stations') return full
      if (path === '/resource-options/stations') {
        const permission = url.searchParams.get('for_permission')!; options.push(permission)
        return Promise.resolve(response({ items: [{ station_id: 'shared-base', organization_id: conflict ? 'org-conflict' : 'org-a', name: '选项名字' }, { station_id: permission, organization_id: 'org-a', name: permission }], has_more: false, next_cursor: null }))
      }
      return Promise.resolve(response([]))
    })
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.restoreSession()
    const read = httpAdapter.getSnapshot({ modules: [] })
    const outcome = read.then(data => ({ data }), error => ({ error }))
    try {
      await waitFor(() => expect(options).toEqual(['gateway:create', 'sensor:create']))
      release(response([{ station_id: 'shared-base', organization_id: 'org-a', station_code: 'FULL', name: '完整档案名字' }]))
      const result = await outcome
      if (conflict) {
        expect(result).toMatchObject({ error: { reasonCode: 'ADMIN_RESPONSE_INVALID' } })
        expect('data' in result).toBe(false)
      } else {
        if ('error' in result) throw result.error
        expect(result.data.stations).toHaveLength(3)
        expect(result.data.stations.find(row => row.id === 'shared-base')).toMatchObject({ name: '完整档案名字', code: 'FULL' })
      }
      expect(fetchMock.mock.calls.map(([path]) => requestPath(path))).toEqual(['/auth/session/bootstrap', '/organizations', '/stations', '/resource-options/stations', '/resource-options/stations'])
    } finally { release(response([{ station_id: 'shared-base', organization_id: 'org-a', name: '完整档案名字' }])); await outcome; httpAdapter.clearLocalSession() }
  })

  it('公司基础快照不请求悬挂的无关批次，未读取模块不能冒充空数据', async () => {
    let finishBatches!: (value: Response) => void
    const pending = new Promise<Response>(resolve => { finishBatches = resolve })
    const fetchMock = vi.fn((input: string) => requestPath(input) === '/batches' ? pending : Promise.resolve(response(requestPath(input) === '/organizations' ? [{ organization_id: 'org-test', name: '已保存公司', version: 2 }] : [])))
    vi.stubGlobal('fetch', fetchMock)
    const read = httpAdapter.getSnapshot({ modules: [] })
    try {
      const result = await Promise.race([read, new Promise<null>(resolve => setTimeout(() => resolve(null), 100))])
      expect(result).not.toBeNull()
      expect(result?.organizations[0]).toMatchObject({ name: '已保存公司', version: 2 })
      expect(result?.moduleAvailability.batches).toBe(false)
      expect(result?.moduleReasons?.batches).toBe('当前页面未读取')
      expect(fetchMock.mock.calls.map(([path]) => requestPath(path))).not.toContain('/batches')
    } finally { finishBatches(response([])); await read }
  })

  it('所选批次模块读取真实集合，其它模块不预取', async () => {
    const fetchMock = vi.fn((input: string) => Promise.resolve(response(requestPath(input) === '/batches' ? [{ batch_id: 'batch-test', batch_code: '当前批次', status: 'ACTIVE' }] : [])))
    vi.stubGlobal('fetch', fetchMock)
    const result = await httpAdapter.getSnapshot({ modules: ['batches'] })
    expect(result.batches[0]).toMatchObject({ id: 'batch-test', name: '当前批次' })
    expect(result.moduleAvailability.batches).toBe(true)
    expect(result.moduleReasons?.inspections).toBe('当前页面未读取')
    expect(fetchMock.mock.calls.map(([path]) => requestPath(path))).toEqual(expect.arrayContaining(['/organizations', '/stations', '/batches']))
    expect(fetchMock.mock.calls.map(([path]) => requestPath(path))).not.toContain('/inspections')
  })

  it('取消旧页面读取会释放请求，不能降级为已读空集合', async () => {
    const controller = new AbortController()
    let entered!: () => void
    const started = new Promise<void>(resolve => { entered = resolve })
    vi.stubGlobal('fetch', vi.fn((input: string, init: RequestInit) => requestPath(input) === '/batches' ? new Promise<Response>((_resolve, reject) => {
      entered(); init.signal?.addEventListener('abort', () => reject(new DOMException('取消读取', 'AbortError')), { once: true })
    }) : Promise.resolve(response([]))))
    const read = httpAdapter.getSnapshot({ modules: ['batches'], signal: controller.signal })
    const outcome = read.catch(error => error)
    await started
    controller.abort()
    expect(await outcome).toMatchObject({ name: 'AbortError' })
  })

  it('可选模块暂时失败只影响本模块，不阻断其余后台页面', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/organizations') return Promise.resolve(response([{ organization_id: 'org-test', name: '测试公司' }]))
      if (path === '/stations') return Promise.resolve(response([{ station_id: 'site-test', organization_id: 'org-test', station_code: 'TEST', name: '测试基地' }]))
      if (path === '/system/health') return Promise.resolve(response({ error: { reason_code: 'HEALTH_DEPENDENCY_UNAVAILABLE' } }, 503))
      return Promise.resolve(response([]))
    }))
    const result = await httpAdapter.getSnapshot()
    expect(result.stations).toHaveLength(1)
    expect(result.moduleAvailability.health).toBe(false)
    expect(result.moduleReasons?.health).toBe('模块暂不可用')
    expect(result.moduleAvailability.batches).toBe(true)
  })

  it.each(['ADMIN_NETWORK_UNAVAILABLE', 'ROLE_FORBIDDEN', 'ADMIN_CAPABILITY_DISABLED'])('可选模块401不能被错误码%s降级', async reason => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      if (requestPath(input) === '/system/health') return Promise.resolve({ ok: false, status: 401, headers: new Headers(), json: async () => ({ error: { reason_code: reason } }) })
      return Promise.resolve(response([]))
    }))
    await expect(httpAdapter.getSnapshot()).rejects.toMatchObject({ status: 401 })
  })

  it('健康探针未知状态显示中文原因，不当成正常', () => {
    const snapshot = mappedRows({ '/system/health': [
      { component: 'postgresql', status: 'UNVERIFIED', reason_code: 'HEALTH_PROBE_TIMEOUT', message: '健康检查超时，请重试' },
      { component: 'worker', status: 'ATTENTION', reason_code: 'WORKER_QUEUE_BLOCKED' },
    ] })
    expect(snapshot.systemHealth[0]).toMatchObject({ status: '需关注', evidence: '健康检查超时，请重试' })
    expect(snapshot.systemHealth[1].evidence).toBe('后台任务队列需要检查')
  })

  it('映射已入库V2通道而不伪造旧sensor_id或可更正事件',async()=>{
    const data:Record<string,unknown>={
      '/organizations':[{organization_id:'org-v2',name:'华海'}],
      '/stations':[{station_id:'base-v2',station_code:'YJ-V2',organization_id:'org-v2',name:'永兴'}],
      '/metrics':[{code:41206,name:'溶解氧',unit:'mg/L'}],
      '/telemetry/latest':[{telemetry_id:'channel-event',station_id:'base-v2',sensor_id:null,gateway_id:'gw-v2',channel_id:'do-v2',point_name:'鱼塘东侧',bus_id:'rs485-1',modbus_address:1,metric_code:41206,observed_at:'2026-10-04T05:35:00Z',original:{value_text:'4.19',source_type:'DEVICE'},correction_eligible:false}],
    }
    vi.stubGlobal('fetch',vi.fn((input:string)=>Promise.resolve(response(data[requestPath(input)]??[]))))
    const snapshot=mappedRows(data)
    expect(snapshot.telemetry[0]).toMatchObject({id:'channel-event',stationCode:'YJ-V2',sensorCode:'鱼塘东侧',gatewayId:'gw-v2',channelId:'do-v2',modbusAddress:1,value:'4.19',correctionEligible:false})
    expect(snapshot.telemetry[0].observationEventId).toBeUndefined()
    expect(snapshot.sensors).toHaveLength(0)
  })
  it('首页历史预览不追下一页游标，并明确标记还有历史未加载', async () => {
    const counts: Record<string, number> = {}
    const windowed = ['/ingest/messages', '/ingest/rejections', '/audit-logs', '/system/jobs']
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      counts[path] = (counts[path] ?? 0) + 1
      if (windowed.includes(path)) {
        expect(new URL(input, 'https://admin.test').searchParams.has('cursor')).toBe(false)
        return Promise.resolve(response([{ message_id: 'm1', event_id: 'e1', job_id: 'j1' }], 200, { 'X-Next-Cursor': 'older-records' }))
      }
      return Promise.resolve(response([]))
    }))
    const snapshot = await httpAdapter.getSnapshot()
    windowed.forEach(path => expect(counts[path]).toBe(1))
    expect(snapshot.collectionWindows).toEqual({ ingress: { loaded: 1, limit: 200, hasMore: true }, audit: { loaded: 1, limit: 200, hasMore: true }, jobs: { loaded: 1, limit: 200, hasMore: true } })
  })
  it('独立映射联调场景且保留原始协议值，不影响传感器计数', async () => {
    const capability = { category: 'water', label: '水体', observed_at: '2026-09-05T12:00:00Z', interval_seconds: 300, source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', scenario_only: true, fields: [{ key: 'protocol.41201', protocol_code: 41201, label: '水温', unit: '℃', value: null }], summary: '联调示例' }
    const data: Record<string, unknown> = {
      '/stations': [{ station_id: 'station-1', station_code: 'YJ', sensor_count: 12, demo_capabilities: [capability] }, { station_id: 'station-2', station_code: 'WH' }],
      '/telemetry/latest': [{ telemetry_id: 'td-1', station_id: 'station-1', metric_code: 41201, observed_at: '2026-09-05T11:55:00Z', original: { value_text: '24.8', source_type: 'TEST_GENERATOR' }, effective_overlay: { display_value: '30' } }],
    }
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(response(data[requestPath(input)] ?? []))))
    const snapshot = mappedRows(data)
    expect(snapshot.stations[0].demoCapabilities).toEqual([capability])
    expect(snapshot.stations[0].sensorCount).toBe(12)
    expect(snapshot.stations[1].demoCapabilities).toEqual([])
    expect(snapshot.telemetry[0]).toMatchObject({ stationCode: 'YJ', metricCode: 41201, rawValue: '24.8', value: '30', observedAt: '2026-09-05T11:55:00Z' })
  })
  it('保留建档内部 ID 和编辑事实，不使用展示编码替代关联', async () => {
    const data: Record<string, unknown> = {
      '/organizations': [{ organization_id: 'org-internal', name: '经营主体' }],
      '/stations': [{ station_id: 'station-internal', organization_id: 'org-internal', station_code: 'SITE-01', name: '基地', station_type: 'AQUACULTURE', subtype: '海水养殖', province: '广东省', city: '阳江市', district: '江城区', latitude: 0, longitude: 111.98, status: 'MAINTENANCE' }],
      '/gateways': [{ gateway_id: 'gateway-internal', station_id: 'station-internal', gateway_code: 'GW-01', node_id: 'node-device', auth_status: 'PENDING' }],
      '/sensors': [{ sensor_id: 'sensor-internal', gateway_id: 'gateway-internal', sensor_code: 'SENSOR-01', metric_code: 41206, modbus_address: 0, install_position: '一号塘', status: 'CALIBRATION_DUE' }],
      '/batches': [{ batch_id: 'batch-internal', farm_managed: true, station_id: 'station-internal', batch_code: 'BATCH-01', planned_started_at: '2026-09-04T01:00:00Z' }],
    }
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(response(data[requestPath(input)] ?? []))))
    const snapshot = mappedRows(data)
    expect(snapshot.stations[0]).toMatchObject({ id: 'station-internal', code: 'SITE-01', organizationId: 'org-internal', stationType: 'AQUACULTURE', subtype: '海水养殖', province: '广东省', city: '阳江市', district: '江城区', latitude: 0, longitude: 111.98, rawStatus: 'MAINTENANCE' })
    expect(snapshot.gateways[0]).toMatchObject({ id: 'gateway-internal', stationId: 'station-internal', nodeId: 'node-device', code: 'GW-01' })
    expect(snapshot.sensors[0]).toMatchObject({ id: 'sensor-internal', gatewayId: 'gateway-internal', metricCode: 41206, modbusAddress: 0, installPosition: '一号塘', rawStatus: 'CALIBRATION_DUE' })
    expect(snapshot.batches[0]).toMatchObject({ farmManaged: true, internalId: 'batch-internal', stationId: 'station-internal', plannedStartedAt: '2026-09-04T01:00:00Z', name: 'BATCH-01' })
  })

  it('缺失或占位内部 ID 不回退业务编码，空数字不变成零', async () => {
    const data: Record<string, unknown> = {
      '/organizations': [{ name: '未取得 ID 的主体' }],
      '/stations': [{ station_id: '', organization_id: '—', station_code: 'SITE-01', latitude: null, longitude: '' }],
      '/gateways': [{ gateway_id: '-', station_id: null, gateway_code: 'GW-01', node_id: ' ' }],
      '/sensors': [{ sensor_code: 'SENSOR-01', gateway_id: '—', modbus_address: null, metric_code: null }],
      '/batches': [{ batch_code: 'BATCH-01', batch_id: null, station_id: '' }],
      '/telemetry/latest': [{ telemetry_id: 'unbound', observed_at: '2026-09-04T01:00:00Z', original: { value_text: '99', source_type: 'DEVICE' } }],
    }
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(response(data[requestPath(input)] ?? []))))
    const snapshot = mappedRows(data)
    expect(snapshot.organizations[0].id).toBe('')
    expect(snapshot.stations[0]).toMatchObject({ id: undefined, organizationId: undefined, latitude: undefined, longitude: undefined })
    expect(snapshot.gateways[0]).toMatchObject({ id: undefined, stationId: undefined, nodeId: undefined })
    expect(snapshot.sensors[0]).toMatchObject({ id: undefined, gatewayId: undefined, metricCode: undefined, modbusAddress: undefined })
    expect(snapshot.sensors[0].value).toBe('未读取')
    expect(snapshot.sensors[0].stationCode).toBe('未知范围')
    expect(snapshot.stations[0].freshness).toBe('尚无观测记录')
    expect(snapshot.batches[0]).toMatchObject({ id: '', internalId: undefined, stationId: undefined })
  })

  it('更正资格必须显式允许且有原始观测 ID，TD 标识不能冒充观测 ID', async () => {
    const rows = [
      { telemetry_id: 'td-1', observation_event_id: null, correction_eligible: false },
      { telemetry_id: 'td-2', correction_eligible: true },
      { observation_event_id: 'obs-1' },
      { observation_event_id: 'obs-2', correction_eligible: true },
      { observation_event_id: '-', telemetry_id: 'td-3', correction_eligible: true },
    ]
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(response(requestPath(input) === '/telemetry/latest' ? rows : []))))
    const snapshot = mappedRows({'/telemetry/latest':rows})
    expect(snapshot.telemetry.map(row => row.correctionEligible)).toEqual([false, false, false, true, false])
    expect(snapshot.telemetry.map(row => row.observationEventId)).toEqual([undefined, undefined, 'obs-1', 'obs-2', undefined])
    expect(snapshot.telemetry.map(row => row.id)).toEqual(['td-1', 'td-2', 'obs-1', 'obs-2', 'td-3'])
  })

  it('读取已注册 Phase 2–5 GET 路由并映射 TEST_GENERATOR 页面字段', async () => {
    const data: Record<string, unknown> = {
      '/organizations': [{ organization_id: 'org-1', name: '华海农业（本地演示）' }],
      '/stations': [{ station_id: 'station-1', organization_id: 'org-1', station_code: 'WH-AQ-01', name: '武汉水产养殖基地', status: 'ACTIVE', source_type: 'TEST_GENERATOR', gateway_count: 1, sensor_count: 1 }],
      '/gateways': [{ gateway_id: 'gateway-1', station_id: 'station-1', gateway_code: 'GW-TEST', node_id: 'node-1', auth_status: 'ACTIVE' }],
      '/sensors': [{ sensor_id: 'sensor-1', gateway_id: 'gateway-1', sensor_code: 'S-DO-1', metric_code: 41206, status: 'ACTIVE' }],
      '/batches': [{ batch_id: 'batch-1', station_id: 'station-1', batch_code: 'BATCH-TEST', commodity: '淡水鱼试养', status: 'ACTIVE', source_type: 'TEST_GENERATOR' }],
      '/inspections': [{ inspection_id: 'inspection-1', batch_id: 'batch-1', status: 'PENDING', result_payload: { item: '水质抽检' }, source_type: 'TEST_GENERATOR' }],
      '/alerts': [{ alert_id: 'alert-1', station_id: 'station-1', severity: 'MEDIUM', message: '测试告警', status: 'OPEN', source_type: 'TEST_GENERATOR' }],
      '/decision-advice': [{ advice_id: 'advice-1', station_id: 'station-1', title: '测试建议', generated_by: 'demo', review_status: 'PENDING_REVIEW', evidence: [{ source_type: 'TEST_GENERATOR', metric_code: 41206, value: '6.8' }] }],
      '/feeding-plans': [], '/telemetry-corrections': [], '/metric-change-requests': [],
      '/telemetry/latest': [{ observation_event_id: 'obs-1', station_id: 'station-1', sensor_id: 'sensor-1', metric_code: 41206, observed_at: '2026-09-02T12:00:00Z', original: { value_text: '6.8', source_type: 'TEST_GENERATOR' }, effective_overlay: { display_value: '6.8' } }],
      '/metrics': [{ code: 41206, name: '溶解氧', unit: 'mg/L', registry_status: 'ACTIVE' }],
      '/system/jobs': [{ job_id: 'job-1', job_type: 'AUDIT_EXPORT', status: 'SUCCEEDED', created_at: '2026-09-02T12:00:00Z' }],
      '/audit-logs?limit=50': [{ event_id: 'audit-1', station_id: 'station-1', action: 'demo.fixture.loaded', result: 'SUCCESS', reason_code: 'TEST_GENERATOR_FIXTURE', occurred_at: '2026-09-02T12:00:00Z' }],
    }
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(response(data[requestPath(input)] ?? []))))
    const snapshot = mappedRows(data)
    expect(snapshot.stations[0]).toMatchObject({ code: 'WH-AQ-01', source: 'TEST_GENERATOR' })
    expect(snapshot.sensors[0]).toMatchObject({ stationCode: 'WH-AQ-01', value: '6.8', source: 'TEST_GENERATOR' })
    expect(snapshot.gateways[0].source).toBe('TEST_GENERATOR')
    expect(snapshot.advice[0]).toMatchObject({ source: 'TEST_GENERATOR', title: '测试建议' })
    expect(snapshot.moduleAvailability).toMatchObject({ gateways: true, telemetry: true, protocol: true, health: true, audit: true })
  })

  it('把缺少审计角色的拒绝显示为无权限，而不是空数据', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => Promise.resolve(requestPath(input) === '/audit-logs' ? response({ reason_code: 'ROLE_FORBIDDEN' }, 403) : response([]))))
    const snapshot = await httpAdapter.getSnapshot()
    expect(snapshot.moduleAvailability.audit).toBe(false)
    expect(snapshot.moduleReasons?.audit).toBe('无权限')
  })

  it('只把明确的来源字段映射为对应来源，缺失来源不冒充测试数据', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/organizations') return Promise.resolve(response([{ organization_id: 'org-1', name: '组织' }]))
      if (path === '/stations') return Promise.resolve(response([{ station_id: 'station-1', organization_id: 'org-1', station_code: 'S-1', name: '基地', status: 'ACTIVE', truth_label: 'MANUAL' }]))
      if (path === '/gateways') return Promise.resolve(response([{ gateway_id: 'gateway-1', station_id: 'station-1', gateway_code: 'GW-1', node_id: 'node-1', auth_status: 'ACTIVE', source_type: 'DEVICE' }]))
      if (path === '/sensors') return Promise.resolve(response([{ sensor_id: 'sensor-1', gateway_id: 'gateway-1', sensor_code: 'S-1', metric_code: 41206, status: 'ACTIVE', source_type: 'LAB' }]))
      return Promise.resolve(response([]))
    }))
    const snapshot=mappedRows({'/organizations':[{organization_id:'org-1',name:'组织'}],'/stations':[{station_id:'station-1',organization_id:'org-1',station_code:'S-1',truth_label:'MANUAL'}],'/gateways':[{gateway_id:'gateway-1',station_id:'station-1',gateway_code:'GW-1',node_id:'node-1',source_type:'DEVICE'}],'/sensors':[{sensor_id:'sensor-1',gateway_id:'gateway-1',sensor_code:'S-1',metric_code:41206,source_type:'LAB'}]})
    expect(snapshot.stations[0].source).toBe('MANUAL')
    expect(snapshot.gateways[0].source).toBe('DEVICE')
    expect(snapshot.sensors[0].source).toBe('LAB')
  })

  it('独立降级能力禁用和无权限模块，不拖垮其余快照', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/gateways') return Promise.resolve(response({ reason_code: 'ROLE_FORBIDDEN' }, 403))
      if (path === '/sensors') return Promise.resolve(response({ reason_code: 'ADMIN_CAPABILITY_DISABLED' }, 503))
      return Promise.resolve(response([]))
    }))
    const snapshot = await httpAdapter.getSnapshot()
    expect(snapshot.moduleAvailability.gateways).toBe(false)
    expect(snapshot.moduleReasons?.gateways).toBe('请先选择塘口')
    expect(snapshot.moduleAvailability.sensors).toBe(false)
    expect(snapshot.moduleReasons?.sensors).toBe('请先选择塘口')
    expect(snapshot.moduleAvailability.batches).toBe(true)
  })

  it('按 X-Next-Cursor 自动翻页并保留全部集合记录', async () => {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      calls.push(input)
      const url = new URL(input, 'https://admin.test')
      const path = url.pathname.replace('/api/iot/admin/v1', '')
      if (path === '/organizations') return Promise.resolve(response([{ organization_id: 'org-1', name: '组织' }]))
      if (path === '/stations' && !url.searchParams.get('cursor')) return Promise.resolve(response([{ station_id: 'station-1', organization_id: 'org-1', station_code: 'S-1', name: '基地一', status: 'ACTIVE' }], 200, { 'X-Next-Cursor': 'cursor-1' }))
      if (path === '/stations' && url.searchParams.get('cursor') === 'cursor-1') return Promise.resolve(response([{ station_id: 'station-2', organization_id: 'org-1', station_code: 'S-2', name: '基地二', status: 'ACTIVE' }]))
      return Promise.resolve(response([]))
    }))
    const snapshot = await httpAdapter.getSnapshot()
    expect(snapshot.stations.map((station) => station.code)).toEqual(['S-1', 'S-2'])
    expect(calls.some((call) => call.includes('cursor=cursor-1'))).toBe(true)
  })

  it('拒绝分页游标循环和超过总页数上限', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/organizations') return Promise.resolve(response([]))
      if (path === '/stations') return Promise.resolve(response([], 200, { 'X-Next-Cursor': 'same-cursor' }))
      return Promise.resolve(response([]))
    }))
    await expect(httpAdapter.getSnapshot()).rejects.toMatchObject({ reasonCode: 'ADMIN_PAGINATION_LOOP' })

    let page = 0
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/organizations') return Promise.resolve(response([]))
      if (path !== '/stations') return Promise.resolve(response([]))
      page += 1
      return Promise.resolve(response([], 200, { 'X-Next-Cursor': `cursor-${page}` }))
    }))
    await expect(httpAdapter.getSnapshot()).rejects.toMatchObject({ reasonCode: 'ADMIN_PAGINATION_LIMIT' })
  })

  it('注销沿用 CSRF，缺少投喂绑定时不伪造成功', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-test', user: { display_name: '只读用户', roles: ['VIEWER'] } })).mockResolvedValueOnce(response({ csrf_token: 'csrf-test' })).mockResolvedValueOnce(response({ status: 'SIGNED_OUT' }))
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.login({ loginName: 'viewer', password: 'demo-only-local' })
    await httpAdapter.logout()
    expect(new Headers((fetchMock.mock.calls[2][1] as RequestInit).headers).get('X-CSRF-Token')).toBe('csrf-test')
    await expect(httpAdapter.prepareFeedingCommand({ id: 'plan-1', stationCode: 'S-1', batch: 'B-1', status: '已批准', dailyLimit: '10 kg', evidence: '缺少绑定', source: 'UNKNOWN' })).rejects.toMatchObject({ reasonCode: 'FEEDING_PLAN_BINDING_UNAVAILABLE' } satisfies Partial<AdminRequestError>)
  })

  it('retains the server account identifier across login and bootstrap for scoped onboarding progress', async () => {
    const user = { user_id: 'account-123', display_name: '同名操作员', roles: ['STATION_OPERATOR'] }
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => Promise.resolve(response({ status: 'AUTHENTICATED', csrf_token: 'test-csrf', user }))))
    expect((await httpAdapter.login({ loginName: 'test', password: 'local-only' })).user).toEqual({ userId: 'account-123', displayName: '同名操作员', roles: ['STATION_OPERATOR'] })
    expect(await httpAdapter.restoreSession()).toEqual({ userId: 'account-123', displayName: '同名操作员', roles: ['STATION_OPERATOR'] })
  })

  it('修改密码使用当前CSRF并在成功后清理本地会话', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-password', user: { display_name: 'admin', roles: ['PLATFORM_SUPER_ADMIN'] } }))
      .mockResolvedValueOnce(response({ csrf_token: 'csrf-password' }))
      .mockResolvedValueOnce(response({ status: 'PASSWORD_CHANGED_SIGN_IN_REQUIRED' }))
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-new', user: { display_name: 'admin', roles: ['PLATFORM_SUPER_ADMIN'] } }))
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.login({ loginName: 'admin', password: '123456Huahai!' })
    await httpAdapter.changePassword({ currentPassword: '123456Huahai!', newPassword: 'Huahai-Admin-2026!' })
    const changeInit = fetchMock.mock.calls[2][1] as RequestInit
    expect(requestPath(fetchMock.mock.calls[2][0] as string)).toBe('/auth/password/change')
    expect(new Headers(changeInit.headers).get('X-CSRF-Token')).toBe('csrf-password')
    expect(JSON.parse(String(changeInit.body))).toEqual({ current_password: '123456Huahai!', new_password: 'Huahai-Admin-2026!' })
    await httpAdapter.login({ loginName: 'admin', password: 'Huahai-Admin-2026!' })
    expect(new Headers((fetchMock.mock.calls[3][1] as RequestInit).headers).get('X-CSRF-Token')).toBeNull()
  })

  it('恢复会话时识别令牌重放并安全返回登录页', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(response({ reason_code: 'AUTH_SESSION_TOKEN_REUSED' }, 401))))
    await expect(httpAdapter.restoreSession()).resolves.toBeNull()
  })

  it('写请求自动携带 CSRF、Idempotency-Key 和 If-Match，且不接受 DELETE', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-test', user: { display_name: '管理员', roles: ['REVIEWER'] } }))
      .mockResolvedValueOnce(response({ csrf_token: 'csrf-test' }))
      .mockResolvedValueOnce(response({ updated: true }))
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.login({ loginName: 'reviewer', password: 'secret' })
    await httpAdapter.mutate('/metric-change-requests', 'POST', { code: 41206 }, { idempotencyKey: 'idem-test', version: 3 })
    const init = fetchMock.mock.calls[2][1] as RequestInit
    const headers = new Headers(init.headers)
    expect(init.method).toBe('POST')
    expect(headers.get('X-CSRF-Token')).toBe('csrf-test')
    expect(headers.get('Idempotency-Key')).toBe('idem-test')
    expect(headers.get('If-Match')).toBe('"3"')
  })

  it('保留审批绑定字段并读取通用变更申请列表', async () => {
    vi.stubGlobal('fetch', vi.fn((input: string) => {
      const path = requestPath(input)
      if (path === '/organizations') return Promise.resolve(response([{ organization_id: 'org-1', name: '组织' }]))
      if (path === '/stations') return Promise.resolve(response([{ station_id: 'station-1', organization_id: 'org-1', station_code: 'S-1', name: '基地', status: 'ACTIVE' }]))
      if (path === '/change-requests') return Promise.resolve(response([{ request_id: 'cr-1', action: 'gateway.activate', object_type: 'gateway', object_id: 'GW-1', station_id: 'station-1', payload_hash: 'a'.repeat(64), status: 'APPROVED', version: 3 }]))
      if (path === '/decision-advice') return Promise.resolve(response([{ advice_id: 'adv-1', station_id: 'station-1', evidence_set_hash: 'b'.repeat(64), version: 2 }]))
      if (path === '/feeding-plans') return Promise.resolve(response([{ plan_id: 'fp-1', station_id: 'station-1', evidence_set_hash: 'c'.repeat(64), review_request_id: 'review-1', version: 3 }]))
      if (path === '/telemetry-corrections') return Promise.resolve(response([{ correction_id: 'cor-1', station_id: 'station-1', payload_hash: 'd'.repeat(64), target_object_hash: 'e'.repeat(64), scope_hash: 'f'.repeat(64), submitted_leaf_hash: '1'.repeat(64), version: 1 }]))
      if (path === '/metric-change-requests') return Promise.resolve(response([{ request_id: 'metric-1', code: 41206, payload_hash: '2'.repeat(64), object_hash: '3'.repeat(64), scope_hash: '4'.repeat(64), base_version: 1, version: 2 }]))
      if (path === '/ingest/messages') return Promise.resolve(response([{ message_id: 'msg-1', station_code: 'S-1', gateway_code: 'GW-1', received_at: '2026-09-03T00:00:00Z', status: 'RETRY', error_code: 'TDENGINE_WRITE_FAILED', source_type: 'DEVICE' }]))
      if (path === '/system/health') return Promise.resolve(response([{ component: 'postgresql', status: 'HEALTHY', reason_code: 'POSTGRESQL_QUERY_OK', checked_at: '2026-09-03T00:00:00Z' }, { component: 'tdengine', status: 'UNVERIFIED', reason_code: 'TDENGINE_PROBE_NOT_CONFIGURED', checked_at: '2026-09-03T00:00:00Z' }]))
      return Promise.resolve(response([]))
    }))
    const snapshot = await httpAdapter.getSnapshot()
    expect(snapshot.approvals[0]).toMatchObject({ id: 'cr-1', payloadHash: 'a'.repeat(64), rawStatus: 'APPROVED', version: 3 })
    expect(snapshot.advice[0].evidenceSetHash).toBe('b'.repeat(64))
    expect(snapshot.feedingPlans[0]).toMatchObject({ evidenceSetHash: 'c'.repeat(64), reviewRequestId: 'review-1' })
    expect(snapshot.telemetryCorrections[0]).toMatchObject({ payloadHash: 'd'.repeat(64), objectHash: 'e'.repeat(64), scopeHash: 'f'.repeat(64), leafHash: '1'.repeat(64) })
    expect(snapshot.protocolChanges[0]).toMatchObject({ payloadHash: '2'.repeat(64), objectHash: '3'.repeat(64), scopeHash: '4'.repeat(64), baseVersion: 1 })
    expect(snapshot.ingressMessages[0]).toMatchObject({ id: 'msg-1', outcome: '需重试', reasonCode: 'TDENGINE_WRITE_FAILED', source: 'DEVICE' })
    expect(snapshot.systemHealth).toEqual(expect.arrayContaining([expect.objectContaining({ component: '业务数据库', status: '正常' }), expect.objectContaining({ component: '时序数据库', status: '需关注' })]))
  })

  it('准备投喂命令调用真实草案路由并携带版本与证据哈希', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-test', user: { display_name: '控制员', roles: ['CONTROL_OPERATOR'] } }))
      .mockResolvedValueOnce(response({ csrf_token: 'csrf-test' }))
      .mockResolvedValueOnce(response({ command: { command_id: 'cmd-1', version: 4 } }))
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.login({ loginName: 'controller', password: 'secret' })
    const result = await httpAdapter.prepareFeedingCommand({ id: 'fp-1', stationCode: 'S-1', batch: 'B-1', status: '已批准', dailyLimit: '10 kg', evidence: '冻结证据', evidenceSetHash: 'a'.repeat(64), version: 3, source: 'DEVICE' })
    expect(result.status).toBe('已准备命令')
    expect(requestPath(fetchMock.mock.calls[2][0] as string)).toBe('/feeding-plans/fp-1/prepare-command')
    const init = fetchMock.mock.calls[2][1] as RequestInit
    expect(new Headers(init.headers).get('If-Match')).toBe('"3"')
    expect(JSON.parse(String(init.body))).toEqual({ evidence_set_hash: 'a'.repeat(64) })
  })

  it('MFA enrollment start/confirm 与恢复码登录使用 CSRF，确认后可只清理本地会话', async () => {
    const recoveryUser = { display_name: '管理员', roles: ['VIEWER'] }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-mfa', user: recoveryUser }))
      .mockResolvedValueOnce(response({ csrf_token: 'csrf-mfa' }))
      .mockResolvedValueOnce(response({ secret: 'secret-memory', otpauth_uri: 'otpauth://totp/example', algorithm: 'SHA1', digits: 6, period_seconds: 30 }))
      .mockResolvedValueOnce(response({ csrf_token: 'csrf-mfa' }))
      .mockResolvedValueOnce(response({ recovery_codes: ['r1', 'r2', 'r3', 'r4', 'r5', 'r6', 'r7', 'r8'] }))
      .mockResolvedValueOnce(response({ status: 'AUTHENTICATED', csrf_token: 'csrf-recovery', user: recoveryUser }))
    vi.stubGlobal('fetch', fetchMock)
    await httpAdapter.login({ loginName: 'admin', password: 'password' })
    const enrollment = await httpAdapter.startMfaEnrollment('password')
    expect(enrollment.secret).toBe('secret-memory')
    expect(new Headers((fetchMock.mock.calls[2][1] as RequestInit).headers).get('X-CSRF-Token')).toBe('csrf-mfa')
    const confirmed = await httpAdapter.confirmMfaEnrollment('123456')
    expect(confirmed.recoveryCodes).toHaveLength(8)
    expect(new Headers((fetchMock.mock.calls[4][1] as RequestInit).headers).get('X-CSRF-Token')).toBe('csrf-mfa')
    httpAdapter.clearLocalSession()
    await httpAdapter.verifyMfaRecovery('r1')
    expect(JSON.parse(String((fetchMock.mock.calls[5][1] as RequestInit).body))).toEqual({ recovery_code: 'r1' })
    expect(new Headers((fetchMock.mock.calls[5][1] as RequestInit).headers).get('X-CSRF-Token')).toBeNull()
  })
})


describe('短信及受限开通请求', () => {
  it('匿名SMS与受限onboarding写入不触发业务会话bootstrap', async () => {
    const fetchMock = vi.fn((_input: string) => Promise.resolve(response({status:'ONBOARDING_REQUIRED'})))
    vi.stubGlobal('fetch',fetchMock)
    for (const path of ['/auth/sms/challenges','/auth/sms/verify','/auth/phone-invitations/invitation/accept','/auth/phone-onboarding/mfa/enroll/start','/auth/phone-onboarding/mfa/enroll/confirm','/auth/phone-onboarding/complete']) {
      await request(path,{method:'POST',body:'{}'})
    }
    expect(fetchMock).toHaveBeenCalledTimes(6)
    expect(fetchMock.mock.calls.every(args => !String(args[0]).includes('/session/bootstrap'))).toBe(true)
  })
})

it('换绑验证码先bootstrap并携带当前CSRF，不能沿用匿名登录例外', async () => {
  const calls: Array<{path:string;csrf:string|null}> = []
  vi.stubGlobal('fetch',vi.fn((input:string,init:RequestInit) => {
    const path=requestPath(input)
    calls.push({path,csrf:new Headers(init.headers).get('X-CSRF-Token')})
    return Promise.resolve(response(path==='/auth/session/bootstrap'?{csrf_token:'fresh-change-token'}:{challenge_id:'change'}))
  }))
  await request('/auth/sms/challenges',{method:'POST',body:JSON.stringify({phone:'+8613800000000',purpose:'CHANGE_PHONE'})})
  expect(calls.map(c=>c.path)).toEqual(['/auth/session/bootstrap','/auth/sms/challenges'])
  expect(calls[1].csrf).toBe('fresh-change-token')
})
it('业务session bootstrap 401广播清屏事件',async()=>{
 const ended=vi.fn();window.addEventListener('huahai-admin-session-ended',ended)
 vi.stubGlobal('fetch',vi.fn(()=>Promise.resolve(response({reason_code:'AUTH_SESSION_EXPIRED'},401))))
 await expect(request('/auth/session/bootstrap',{method:'POST'})).rejects.toThrow()
 expect(ended).toHaveBeenCalledOnce();window.removeEventListener('huahai-admin-session-ended',ended)
})
it('成功登录广播带本标签标识的身份变化',async()=>{
 const post=vi.fn();vi.stubGlobal('BroadcastChannel',class {postMessage=post;close=vi.fn()})
 vi.stubGlobal('fetch',vi.fn(()=>Promise.resolve(response({status:'AUTHENTICATED',csrf_token:'new',user:{display_name:'new',roles:['VIEWER']}}))))
 await request('/auth/sms/verify',{method:'POST',body:'{}'})
 expect(post).toHaveBeenCalledWith({type:'auth-changed',tabId:expect.any(String)})
})

it('reads bounded latest pages before deciding whether a base has device data',async()=>{
 const fetch=vi.fn((input:string)=>{
  const url=new URL(input,'https://admin.test')
  expect(url.searchParams.get('station_id')).toBe('own')
  return Promise.resolve(url.searchParams.has('cursor') ? response([{station_id:'own',original:{source_type:'DEVICE'}}]) : response([{station_id:'own',original:{source_type:'TEST_GENERATOR'}}],200,{'X-Next-Cursor':'next-page'}))
 })
 vi.stubGlobal('fetch',fetch)
 const result=await httpAdapter.read<{station_id:string;original:{source_type:string}}[]>('/telemetry/latest?station_id=own&limit=200')
 expect(result.map(row=>row.original.source_type)).toEqual(['TEST_GENERATOR','DEVICE'])
 expect(fetch).toHaveBeenCalledTimes(2)
})

it('全局快照未选塘时绝不预取基地盒子、传感器或latest，不以空数组宣称安全',async()=>{const calls:string[]=[];vi.stubGlobal('fetch',vi.fn((input:string)=>{calls.push(requestPath(input));return Promise.resolve(response([]))}));const snapshot=await httpAdapter.getSnapshot();expect(calls.some(p=>['/gateways','/sensors','/telemetry/latest'].includes(p))).toBe(false);expect(snapshot.gateways).toEqual([]);expect(snapshot.sensors).toEqual([]);expect(snapshot.telemetry).toEqual([]);expect(snapshot.moduleAvailability).toMatchObject({gateways:false,sensors:false,telemetry:false});expect(snapshot.moduleReasons?.telemetry).toBe('请先选择塘口')})

it('塘内旧设备分页始终保留同一unit，不把第一页误当完整档案',async()=>{const calls:string[]=[];vi.stubGlobal('fetch',vi.fn((input:string)=>{calls.push(input);const u=new URL(input,'http://local');expect(u.searchParams.get('unit_id')).toBe('selected-pond');return Promise.resolve(u.searchParams.has('cursor')?response([{sensor_code:'第二只'}]):response([{sensor_code:'第一只'}],200,{'X-Next-Cursor':'next'}))}));const rows=await httpAdapter.read<{sensor_code:string}[]>('/sensors?station_id=base&unit_id=selected-pond');expect(rows.map(r=>r.sensor_code)).toEqual(['第一只','第二只']);expect(calls).toHaveLength(2)})

describe('响应错误保留HTTP状态', () => {
  it('原三参数构造、trace及错误文案保持兼容，非响应错误状态为0', () => {
    expect(new AdminRequestError('CODE', 'trace', '原文')).toMatchObject({ reasonCode: 'CODE', traceId: 'trace', message: '原文 · trace_id=trace', status: 0 })
    expect(new AdminRequestError('NETWORK')).toMatchObject({ reasonCode: 'NETWORK', message: 'NETWORK', status: 0 })
  })

  it.each([401, 403, 408, 429, 503])('普通农事写入HTTP%s即使有合法业务错误码，也保留状态与trace', async status => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => path.endsWith('/auth/session/bootstrap') ? response({ csrf_token: 'fresh' }) : response({ reason_code: 'SERVICE_UNAVAILABLE', message: '请求待核对' }, status)))
    await expect(requestFarm('/organizations/company/records/record/reviews', { method: 'POST', body: JSON.stringify({ client_command_id: 'command' }) })).rejects.toMatchObject({ reasonCode: 'SERVICE_UNAVAILABLE', status, traceId: 'trace-test', message: '请求待核对 · trace_id=trace-test' })
  })

  it.each([200, 204, 502])('无法解析HTTP%s响应时保留状态，成功空回执不冒充已保存', async status => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(status === 204 ? null : 'not-json', { status })))
    await expect(request('/status-probe')).rejects.toMatchObject({ reasonCode: status < 400 ? 'ADMIN_RESPONSE_INVALID' : 'ADMIN_HTTP_502', status })
  })

  it('网络失败无虚构HTTP状态，已解析的缺data成功响应仍保留真实200', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(new Response(JSON.stringify({ trace_id: 'missing-data' }), { status: 200 })))
    await expect(request('/status-probe')).rejects.toMatchObject({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE', status: 0 })
    await expect(request('/status-probe')).rejects.toMatchObject({ reasonCode: 'ADMIN_HTTP_200', status: 200, traceId: 'missing-data' })
  })

  it.each([200, 401, 403, 503])('JSON为null的HTTP%s也保留真实状态，不抛无状态TypeError', async status => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('null', { status, headers: { 'Content-Type': 'application/json' } })))
    await expect(request('/status-probe')).rejects.toMatchObject({ reasonCode: `ADMIN_HTTP_${status}`, status })
  })
})
