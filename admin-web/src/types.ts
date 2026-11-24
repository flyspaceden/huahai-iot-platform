export type SourceType = 'TEST_GENERATOR' | 'DEVICE' | 'MANUAL' | 'LAB' | 'AI_DERIVED' | 'ADMIN_MANAGED' | 'LEGACY_IMPORT' | 'UNKNOWN' | 'UNAVAILABLE'
export type Health = '正常' | '需关注' | '离线' | '已隔离'
export type ReviewStatus = '草稿' | '待审批' | '已批准' | '已拒绝' | '已过期' | '已应用' | '已取消' | '已撤销'

export interface Station {
  remoteMonitoring?: import('./remoteMonitoring').RemoteMonitoring
  demoCapabilities?: DemoCapability[]
  id?: string
  organizationId?: string
  stationType?: string
  subtype?: string
  province?: string
  city?: string
  district?: string
  addressDetail?: string
  latitude?: number
  longitude?: number
  code: string
  name: string
  organization: string
  status: 'ACTIVE' | 'MAINTENANCE' | 'INACTIVE'
  source: SourceType
  freshness: string
  gatewayCount?: number
  sensorCount?: number
  version?: number
  rawStatus?: string
}

export interface DemoCapability {
  category: 'soil' | 'water' | 'feed' | 'air' | 'climate' | 'sonar' | 'image' | 'remote'
  label: string
  observed_at: string
  interval_seconds: number
  source_type: 'TEST_GENERATOR'
  data_truth: 'TEST_ONLY'
  scenario_only: true
  fields: Array<{ key: string; label: string; unit: string; value: number | null; protocol_code?: number }>
  summary: string
  preview?: { kind: 'image_grid' | 'remote_grid' | 'sonar_points'; values: number[] }
}

export interface Organization {
  id: string
  name: string
  status: string
  source: SourceType
  creditSubjectRef?: string
  version?: number
}

export interface Gateway {
  unitId?: string
  technicalStationId?: string
  assignmentBasis?: string
  assignmentState?: string
  controlEligible?: boolean
  id?: string
  stationId?: string
  nodeId?: string
  code: string
  name: string
  stationCode: string
  serialNo: string
  status: Health
  firmware: string
  lastSeen: string
  source: SourceType
  version?: number
  rawStatus?: string
}

export interface Sensor {
  unitId?: string
  id?: string
  gatewayId?: string
  metricCode?: number
  modbusAddress?: number
  installPosition?: string
  rawStatus?: string
  code: string
  name: string
  stationCode: string
  metric: string
  value: string
  status: Health
  calibration: string
  freshness: string
  source: SourceType
  version?: number
}

export interface Approval {
  id: string
  organizationId?: string
  stationCode?: string
  type: string
  target: string
  applicant: string
  submittedAt: string
  policy: string
  status: ReviewStatus
  rawStatus?: string
  source: SourceType
  action?: string
  objectType?: string
  objectId?: string
  payloadHash?: string
  objectHash?: string
  scopeHash?: string
  evidenceHash?: string
  planHash?: string
  intendedApplierId?: string
  version?: number
}

export interface Advice {
  id: string
  title: string
  stationCode: string
  generatedBy: string
  validUntil: string
  reviewStatus: ReviewStatus
  source: SourceType
  evidence: string[]
  version?: number
  evidenceSetHash?: string
  rawStatus?: string
}

export interface FeedingPlan {
  id: string
  stationCode: string
  batch: string
  status: '待审批' | '已批准' | '已准备命令'
  dailyLimit: string
  evidence: string
  source: SourceType
  version?: number
  evidenceSetHash?: string
  reviewRequestId?: string
  rawStatus?: string
}

export interface AuditEvent {
  id: string
  stationCode?: string
  source: SourceType
  at: string
  action: string
  actor: string
  target: string
  result: string
  reasonCode: string
}

export interface IdentityUser { id: string; name: string; login: string; stationCode?: string; role: string; session: string; source: SourceType; status?: string; mfaStatus?: string; roles?: string[]; organizationIds?: string[]; stationIds?: string[]; version?: number }
export interface Batch { farmManaged?: boolean; id: string; internalId?: string; stationId?: string; plannedStartedAt?: string; stationCode: string; name: string; species: string; status: '进行中' | '计划中' | '待结案' | '已归档' | '已取消'; rawStatus?: string; startedAt: string; source: SourceType; version?: number }
export interface InspectionRecord { id: string; stationCode: string; batchId: string; item: string; status: '待复核' | '已定稿' | '未通过' | '结论不确定' | '已取消' | '已隔离'; rawStatus?: string; attachment: string; quarantine: '扫描通过' | '隔离中' | '已拒绝' | '附件状态未加载'; source: SourceType; version?: number; payloadHash?: string }
export interface TelemetryRecord { unitId?: string; unit?: string; physicalAssetId?: string; technicalAssetId?: string; id: string; correctionEligible?: boolean; observationEventId?: string; stationCode: string; sensorCode: string; metric: string; metricCode?: number; rawValue?: string; value: string; observedAt: string; kind: '实时' | '历史'; source: SourceType; gatewayId?: string; channelId?: string; assetId?: string; pointId?: string; pointName?: string; gatewayName?: string; busId?: string; modbusAddress?: number }
export interface IngressMessage { id: string; stationId?: string; stationCode: string; gateway: string; receivedAt: string; outcome: '已接收' | '已拒绝' | '处理中' | '需重试'; reasonCode: string; source: SourceType }
export interface SecurityAlert { id: string; stationCode?: string; severity: '高' | '中' | '低'; title: string; status: '待核验' | '已缓解'; detectedAt: string; source: SourceType; version?: number }
export interface TelemetryCorrection { id: string; stationCode: string; telemetryId: string; originalValue: string; proposedValue: string; reason: string; applicant: string; status: ReviewStatus; rawStatus?: string; operation?: string; source: SourceType; version?: number; payloadHash?: string; objectHash?: string; scopeHash?: string; leafHash?: string }
export interface ProtocolMetric { code: string; name: string; unit: string; version: string; status: '生效' | '待变更'; source: SourceType; versionNumber?: number }
export interface ProtocolChange { id: string; stationCode?: string; title: string; fromVersion: string; toVersion: string; status: ReviewStatus; rawStatus?: string; source: SourceType; version?: number; baseVersion?: number; payloadHash?: string; objectHash?: string; scopeHash?: string }
export interface SystemHealth { component: string; status: '正常' | '需关注' | '离线'; checkedAt: string; evidence: string; source: SourceType }
export interface RecoveryIntegration { id: string; type: '备份' | '恢复演练' | '外部对接'; target: string; status: '已验证' | '待核验' | '未启用'; checkedAt: string; source: SourceType }
export interface AdminJob { id: string; type: string; status: string; createdAt: string; source: SourceType; version?: number }
export interface MfaEnrollmentStart { secret: string; otpauthUri: string; algorithm: string; digits: number; periodSeconds: number }
export interface MfaEnrollmentConfirm { recoveryCodes: string[] }
export interface AuthenticatedUser { userId?: string; farmEnabled?: boolean; displayName: string; roles: string[]; functionAccess?: import('./functionPermissions').FunctionAccess }

export interface AdminSnapshot {
  collectionWindows?: Partial<Record<'ingress' | 'audit' | 'jobs', { loaded: number; limit: number; hasMore: boolean }>>
  organizations: Organization[]
  stations: Station[]
  gateways: Gateway[]
  sensors: Sensor[]
  approvals: Approval[]
  advice: Advice[]
  feedingPlans: FeedingPlan[]
  audit: AuditEvent[]
  identityUsers: IdentityUser[]
  batches: Batch[]
  inspections: InspectionRecord[]
  telemetry: TelemetryRecord[]
  ingressMessages: IngressMessage[]
  securityAlerts: SecurityAlert[]
  telemetryCorrections: TelemetryCorrection[]
  protocolMetrics: ProtocolMetric[]
  protocolChanges: ProtocolChange[]
  systemHealth: SystemHealth[]
  adminJobs: AdminJob[]
  recoveryIntegrations: RecoveryIntegration[]
  moduleAvailability: {
    gateways: boolean
    sensors: boolean
    approvals: boolean
    advice: boolean
    feeding: boolean
    audit: boolean
    identity: boolean
    batches: boolean
    inspections: boolean
    telemetry: boolean
    ingress: boolean
    security: boolean
    corrections: boolean
    protocol: boolean
    health: boolean
    recovery: boolean
  }
  /** A disabled module must explain authorization/route state rather than look empty. */
  moduleReasons?: Partial<Record<keyof AdminSnapshot['moduleAvailability'], '无权限' | '模块暂不可用' | '请先选择塘口' | '当前页面未读取'>>
}

export interface AdminSnapshotOptions {
  modules?: Array<keyof AdminSnapshot['moduleAvailability']>
  stationDetails?: boolean | 'management'
  directory?: 'none' | 'organizations' | 'stations' | 'station-only'
  includeSetupStations?: boolean
  includeUserNames?: boolean
  scopedIngress?: boolean
  historicalStations?: boolean
  signal?: AbortSignal
}

/** 最近登录记录（GET /me/logins）。 */
export interface LoginRecord { id: string; occurredAt: string; method: 'QR' | 'SMS' | 'PASSWORD'; deviceLabel: string; ipMasked: string; isNewDevice: boolean; isCurrent: boolean; active: boolean }

export interface AdminAdapter {
  readonly mode: 'demo' | 'api'
  login(input: { loginName: string; password: string }): Promise<{ mfaRequired: boolean; user?: AuthenticatedUser }>
  verifyMfa(code: string): Promise<AuthenticatedUser>
  restoreSession(): Promise<AuthenticatedUser | null>
  refreshSession(): Promise<void>
  logout(): Promise<void>
  getSnapshot(options?: AdminSnapshotOptions): Promise<AdminSnapshot>
  startMfaEnrollment(password: string): Promise<MfaEnrollmentStart>
  confirmMfaEnrollment(code: string): Promise<MfaEnrollmentConfirm>
  verifyMfaRecovery(code: string): Promise<AuthenticatedUser>
  changePassword(input: { currentPassword: string; newPassword: string }): Promise<void>
  clearLocalSession(): void
  /** 我的账号：最近 30 天的登录记录。 */
  listLogins(signal?: AbortSignal): Promise<LoginRecord[]>
  /** 我的账号：退出除当前这台以外的其他电脑，返回退出的个数。 */
  revokeOtherSessions(): Promise<number>
  read<T = unknown>(path: string, signal?: AbortSignal): Promise<T>
  readPage<T = unknown>(path: string, signal?: AbortSignal): Promise<{data: T; nextCursor: string | null}>
  mutate<T = unknown>(path: string, method: 'POST' | 'PATCH' | 'PUT', payload: Record<string, unknown>, options?: { version?: number; idempotencyKey?: string }): Promise<T>
}
