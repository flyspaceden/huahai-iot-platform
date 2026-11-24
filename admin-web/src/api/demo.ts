import type { AdminAdapter, AdminSnapshot, LoginRecord } from '../types'

const snapshot: AdminSnapshot = {
  organizations: [
    { id: 'ORG-HUHAI', name: '华海农业', status: 'ACTIVE', source: 'TEST_GENERATOR', creditSubjectRef: 'CREDIT-TEST-001', version: 1 },
  ],
  stations: [
    { code: 'WH-AQ-01', name: '武汉水产养殖基地', organization: '华海农业', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '2 分钟前', gatewayCount: 1, sensorCount: 6 },
    { code: 'JZ-AQ-01', name: '荆州水产试验站', organization: '华海农业', status: 'INACTIVE', source: 'TEST_GENERATOR', freshness: '无接入记录', gatewayCount: 0, sensorCount: 0 },
  ],
  gateways: [
    { code: 'GW-WH-001', name: '水塘北侧网关', stationCode: 'WH-AQ-01', serialNo: 'HaaS506-ED1-TEST-01', status: '正常', firmware: 'v2.1-test', lastSeen: '2 分钟前', source: 'TEST_GENERATOR' },
    { code: 'GW-WH-002', name: '备用网关', stationCode: 'WH-AQ-01', serialNo: '未登记', status: '已隔离', firmware: '—', lastSeen: '从未接入', source: 'TEST_GENERATOR' },
  ],
  sensors: [
    { code: 'S-DO-001', name: '溶解氧传感器', stationCode: 'WH-AQ-01', metric: '41206 · mg/L', value: '6.8', status: '正常', calibration: '有效至 2026-10-01', freshness: '2 分钟前', source: 'TEST_GENERATOR' },
    { code: 'S-TEMP-001', name: '水温传感器', stationCode: 'WH-AQ-01', metric: '41201 · °C', value: '27.4', status: '正常', calibration: '有效至 2026-10-01', freshness: '2 分钟前', source: 'TEST_GENERATOR' },
    { code: 'S-PH-001', name: 'pH 传感器', stationCode: 'WH-AQ-01', metric: '41202 · —', value: '7.2', status: '需关注', calibration: '标定将于 9 天后到期', freshness: '2 分钟前', source: 'TEST_GENERATOR' },
  ],
  approvals: [
    { id: 'CR-20260902-03', stationCode: 'WH-AQ-01', type: '网关激活申请', target: 'GW-WH-002 · 备用网关', applicant: '李明（站点操作员）', submittedAt: '今日 09:24', policy: '两人审批；发起人不能自审', status: '待审批', rawStatus: 'PENDING_REVIEW', source: 'TEST_GENERATOR' },
    { id: 'CR-20260902-02', stationCode: 'WH-AQ-01', type: '传感器标定记录', target: 'S-PH-001 · pH 传感器', applicant: '王蕾（检测人员）', submittedAt: '昨日 16:40', policy: '审核人复核', status: '待审批', rawStatus: 'PENDING_REVIEW', source: 'TEST_GENERATOR' },
  ],
  advice: [
    { id: 'ADV-TEST-012', title: '建议复核 pH 波动与投喂窗口', stationCode: 'WH-AQ-01', generatedBy: '规则引擎（测试环境）', validUntil: '2026-09-03 12:00', reviewStatus: '待审批', source: 'TEST_GENERATOR', evidence: ['pH 传感器 S-PH-001 · 测试数据 · 2 分钟前', '水温传感器 S-TEMP-001 · 测试数据 · 2 分钟前', '标定版本 CAL-20260801-03 · 有效'] },
  ],
  feedingPlans: [
    { id: 'FP-TEST-005', stationCode: 'WH-AQ-01', batch: '2026-WH-FISH-01', status: '已批准', dailyLimit: '日限额 80 kg；已预留 0 kg', evidence: '证据快照 EVID-TEST-005 已冻结', source: 'TEST_GENERATOR' },
    { id: 'FP-TEST-006', stationCode: 'WH-AQ-01', batch: '2026-WH-FISH-01', status: '待审批', dailyLimit: '日限额待核验', evidence: '等待审批与标定复核', source: 'TEST_GENERATOR' },
  ],
  audit: [
    { id: 'AUD-3341', stationCode: 'WH-AQ-01', source: 'TEST_GENERATOR', at: '今日 10:06:12', action: '查看 AI 建议证据', actor: '陈审核', target: 'ADV-TEST-012', result: '允许', reasonCode: 'READ_SCOPE_GRANTED' },
    { id: 'AUD-3340', stationCode: 'WH-AQ-01', source: 'TEST_GENERATOR', at: '今日 09:42:18', action: '提交网关激活申请', actor: '李明', target: 'GW-WH-002', result: '已记录', reasonCode: 'CHANGE_REQUEST_SUBMITTED' },
    { id: 'AUD-3339', stationCode: 'JZ-AQ-01', source: 'TEST_GENERATOR', at: '今日 09:17:03', action: '拒绝跨组织查询', actor: '未知会话', target: 'JZ-AQ-01', result: '拒绝', reasonCode: 'SCOPE_DENIED' },
  ],
  identityUsers: [
    { id: 'USR-001', name: '陈审核', login: 'reviewer', stationCode: 'WH-AQ-01', role: 'REVIEWER', session: '当前会话 · MFA 已验证', source: 'TEST_GENERATOR' },
    { id: 'USR-002', name: '周控制', login: 'controller', stationCode: 'WH-AQ-01', role: 'CONTROL_OPERATOR', session: '当前会话 · MFA 已验证', source: 'TEST_GENERATOR' },
  ],
  batches: [
    { id: 'BAT-WH-2026-01', stationCode: 'WH-AQ-01', name: '2026-WH-FISH-01', species: '淡水鱼试养批次', status: '进行中', startedAt: '2026-08-12', source: 'TEST_GENERATOR' },
    { id: 'BAT-JZ-2026-01', stationCode: 'JZ-AQ-01', name: '2026-JZ-FISH-01', species: '试验准备批次', status: '待结案', startedAt: '2026-08-28', source: 'TEST_GENERATOR' },
  ],
  inspections: [
    { id: 'INS-TEST-018', stationCode: 'WH-AQ-01', batchId: 'BAT-WH-2026-01', item: '水质抽检 · pH 复核', status: '待复核', attachment: 'lab-ph-20260902.pdf', quarantine: '扫描通过', source: 'TEST_GENERATOR' },
    { id: 'INS-TEST-019', stationCode: 'WH-AQ-01', batchId: 'BAT-WH-2026-01', item: '留样照片', status: '已隔离', attachment: 'sample-image.zip', quarantine: '隔离中', source: 'TEST_GENERATOR' },
  ],
  telemetry: [
    { id: 'TEL-TEST-001', stationCode: 'WH-AQ-01', sensorCode: 'S-DO-001', metric: '41206 · 溶解氧 mg/L', value: '6.8', observedAt: '2026-09-02 10:04:00', kind: '实时', source: 'TEST_GENERATOR' },
    { id: 'TEL-TEST-002', stationCode: 'WH-AQ-01', sensorCode: 'S-PH-001', metric: '41202 · pH', value: '7.2', observedAt: '2026-09-02 09:34:00', kind: '历史', source: 'TEST_GENERATOR' },
  ],
  ingressMessages: [
    { id: 'MSG-TEST-551', stationCode: 'WH-AQ-01', gateway: 'GW-WH-001', receivedAt: '2026-09-02 10:04:02', outcome: '已接收', reasonCode: 'MESSAGE_ACCEPTED', source: 'TEST_GENERATOR' },
    { id: 'MSG-TEST-552', stationCode: 'WH-AQ-01', gateway: 'GW-WH-002', receivedAt: '2026-09-02 10:05:18', outcome: '已拒绝', reasonCode: 'GATEWAY_QUARANTINED', source: 'TEST_GENERATOR' },
  ],
  securityAlerts: [
    { id: 'SEC-TEST-006', stationCode: 'WH-AQ-01', severity: '中', title: '隔离网关出现接入报文', status: '待核验', detectedAt: '2026-09-02 10:05:18', source: 'TEST_GENERATOR' },
  ],
  telemetryCorrections: [
    { id: 'COR-TEST-004', stationCode: 'WH-AQ-01', telemetryId: 'TEL-TEST-002', originalValue: '7.2', proposedValue: '7.1', reason: '实验室复核记录与仪表时间窗匹配', applicant: '王蕾（检测人员）', status: '待审批', source: 'TEST_GENERATOR' },
  ],
  protocolMetrics: [
    { code: '41201', name: '水温', unit: '°C', version: 'v2.1', status: '生效', source: 'TEST_GENERATOR' },
    { code: '41202', name: 'pH', unit: '—', version: 'v2.1', status: '生效', source: 'TEST_GENERATOR' },
    { code: '41206', name: '溶解氧', unit: 'mg/L', version: 'v2.1', status: '待变更', source: 'TEST_GENERATOR' },
  ],
  protocolChanges: [
    { id: 'PRC-TEST-002', stationCode: 'WH-AQ-01', title: '41206 单位显示规则澄清', fromVersion: 'v2.1', toVersion: 'v2.2（草案）', status: '待审批', source: 'TEST_GENERATOR' },
  ],
  systemHealth: [
    { component: '管理 API', status: '正常', checkedAt: '2026-09-02 10:06:00', evidence: '演示快照；不代表生产探针', source: 'TEST_GENERATOR' },
    { component: 'TDengine 只读查询', status: '需关注', checkedAt: '2026-09-02 10:05:30', evidence: '演示状态，尚未连接真实运行时', source: 'TEST_GENERATOR' },
  ],
  adminJobs: [
    { id: 'OPS-TEST-001', type: 'AUDIT_EXPORT', status: 'SUCCEEDED', createdAt: '2026-09-02 09:00:00', source: 'TEST_GENERATOR', version: 1 },
  ],
  recoveryIntegrations: [
    { id: 'OPS-TEST-001', type: '备份', target: 'PostgreSQL 逻辑备份', status: '待核验', checkedAt: '2026-09-02 09:00:00', source: 'TEST_GENERATOR' },
    { id: 'OPS-TEST-002', type: '恢复演练', target: '隔离临时库', status: '已验证', checkedAt: '2026-09-01 16:00:00', source: 'TEST_GENERATOR' },
    { id: 'OPS-TEST-003', type: '外部对接', target: 'HaaS506-ED1 接入', status: '未启用', checkedAt: '未提供生产验收', source: 'TEST_GENERATOR' },
  ],
  moduleAvailability: {
    gateways: true, sensors: true, approvals: true, advice: true, feeding: true, audit: true,
    identity: true, batches: true, inspections: true, telemetry: true, ingress: true, security: true,
    corrections: true, protocol: true, health: true, recovery: true,
  },
}

const clone = <T,>(data: T): T => structuredClone(data)

const demoUsers = {
  reviewer: { displayName: '陈审核', roles: ['REVIEWER', 'AUDITOR'] },
  // 平台超级管理员：演示“职责设置”（职责数据见 roles/roles.api.ts 的演示实现）
  platform: { displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] },
  controller: { displayName: '周控制', roles: ['CONTROL_OPERATOR'] },
} as const

let pendingDemoUser: keyof typeof demoUsers | null = null

/** 演示：各公司的超级管理员名单与幂等重放（只存在于本页内存）。 */
const demoSuperAdmins = new Map<string, Array<{ user_id: string; display_name: string; phone_masked: string; wechat_bound: boolean; status: string }>>([
  ['ORG-HUHAI', [{ user_id: 'DEMO-SA-1', display_name: '陈审核', phone_masked: '+86138****0001', wechat_bound: true, status: 'ACTIVE' }]],
])
const demoReplays = new Map<string, unknown>()
const demoMask = (phone: unknown) => { const digits = String(phone ?? '').replace(/\D/g, '').slice(-11); return `+86${digits.slice(0, 3)}****${digits.slice(-4)}` }
function demoWrite(path: string, payload: Record<string, unknown>): unknown {
  if (path === '/auth/password/set') return { status: 'PASSWORD_SET_SIGN_IN_REQUIRED', revoked_sessions: 0 }
  const addAdmin = (orgId: string, name: unknown, phone: unknown) => {
    const admin = { user_id: `DEMO-SA-${demoReplays.size + 2}`, display_name: String(name ?? ''), phone_masked: demoMask(phone), wechat_bound: false, status: 'ACTIVE' }
    demoSuperAdmins.set(orgId, [...(demoSuperAdmins.get(orgId) ?? []), admin])
    return { user_id: admin.user_id, display_name: admin.display_name, phone_masked: admin.phone_masked, reused: false }
  }
  if (path === '/organizations/open') {
    const id = `DEMO-ORG-${demoReplays.size + 1}`
    return { organization_id: id, name: String(payload.name ?? ''), status: 'ACTIVE', version: 1, super_admin: addAdmin(id, payload.super_admin_name, payload.super_admin_phone) }
  }
  const orgId = decodeURIComponent(path.split('/')[2])
  return addAdmin(orgId, payload.name, payload.phone)
}

export const demoAdapter: AdminAdapter = {
  mode: 'demo',
  async login({ loginName, password }) {
    if (!(loginName in demoUsers) || password !== 'demo-only') throw new Error('AUTH_INVALID_CREDENTIALS')
    // 所有人都不需要身份验证器：演示账号密码正确即登录
    const user = demoUsers[loginName as keyof typeof demoUsers]
    return { mfaRequired: false, user: { displayName: user.displayName, roles: [...user.roles] } }
  },
  async verifyMfa(code) {
    if (!pendingDemoUser || code !== '123456') throw new Error('MFA_CODE_INVALID')
    const user = demoUsers[pendingDemoUser]
    pendingDemoUser = null
    return { displayName: user.displayName, roles: [...user.roles] }
  },
  async verifyMfaRecovery(_code) { throw new Error('DEMO_MFA_RECOVERY_UNAVAILABLE') },
  async startMfaEnrollment(_password) { throw new Error('DEMO_MFA_ENROLLMENT_UNAVAILABLE') },
  async confirmMfaEnrollment(_code) { throw new Error('DEMO_MFA_ENROLLMENT_UNAVAILABLE') },
  async changePassword(_input) { throw new Error('DEMO_PASSWORD_CHANGE_UNAVAILABLE') },
  async listLogins() {
    const base = Date.parse('2026-11-24T08:00:00+08:00')
    const rows: LoginRecord[] = [
      { id: 'demo-login-1', occurredAt: new Date(base).toISOString(), method: 'PASSWORD', deviceLabel: 'Windows · Chrome', ipMasked: '203.0.113.*', isNewDevice: false, isCurrent: true, active: true },
      { id: 'demo-login-2', occurredAt: new Date(base - 26 * 3600e3).toISOString(), method: 'SMS', deviceLabel: 'Mac · Safari', ipMasked: '198.51.100.*', isNewDevice: true, isCurrent: false, active: true },
    ]
    return rows
  },
  async revokeOtherSessions() { return 0 },
  clearLocalSession() { pendingDemoUser = null },
  async restoreSession() {
    return null
  },
  async refreshSession() {},
  async logout() {
    pendingDemoUser = null
  },
  async getSnapshot() {
    return clone(snapshot)
  },
  async read<T = unknown>(path: string): Promise<T> {
    if (path === '/me') return { phone_masked: '139****1111' } as T
    const superAdmins = path.match(/^\/organizations\/([^/?]+)\/super-admins$/)
    if (superAdmins) return { items: structuredClone(demoSuperAdmins.get(decodeURIComponent(superAdmins[1])) ?? []) } as T
    throw new Error('DEMO_READ_UNAVAILABLE')
  },
  async readPage<T = unknown>(_path: string): Promise<{data: T; nextCursor: string | null}> {
    throw new Error('DEMO_READ_UNAVAILABLE')
  },
  async mutate<T = unknown>(path: string, method: 'POST' | 'PATCH' | 'PUT', payload: Record<string, unknown>, options: { idempotencyKey?: string } = {}): Promise<T> {
    // 开通公司 / 添加超级管理员 / 设置登录密码：只在本页内存里演示，同一操作编号重放第一次结果
    if (method === 'POST' && ['/organizations/open', '/auth/password/set'].includes(path) || method === 'POST' && /^\/organizations\/[^/]+\/super-admins$/.test(path)) {
      const key = `${path}|${options.idempotencyKey ?? ''}`
      const replay = demoReplays.get(key)
      if (replay) return structuredClone(replay) as T
      const result = demoWrite(path, payload)
      demoReplays.set(key, result)
      return structuredClone(result) as T
    }
    throw new Error('DEMO_WRITE_DISABLED')
  },
}
