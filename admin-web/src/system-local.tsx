// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import './people-management.css'
import './asset-workspace.css'
import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { adminApi } from './api'
import { AlertWorkspace } from './AlertWorkspace'
import { AuditPage, HealthPage, RecoveryPage, type SystemDetail } from './system/SystemPages'
import { Drawer } from './design'
import LocalShell from './test/LocalShell'
import type { AdminPage } from './AdminSidebar'
import type { AdminJob, AdminSnapshot, SecurityAlert } from './types'

// 仅本机开发样张（DEV + 本机地址）：系统 4 页 + 超长中文假数据，供版面审计。?page=security|health|recovery|audit
if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
const page = (new URLSearchParams(location.search).get('page') ?? 'security') as 'security' | 'health' | 'recovery' | 'audit'
const long = (base: string, i: number) => i % 3 === 0 ? `${base}（示例养殖合作社第三生产基地高位池示范区 · 东北角溶氧探头复核）` : base
const sources = ['DEVICE', 'ADMIN_MANAGED', 'TEST_GENERATOR'] as const
const alerts: SecurityAlert[] = Array.from({ length: 23 }, (_, i) => ({ id: `0f8b1c2e-4d5a-4b6c-9e7f-${String(100000000000 + i)}`, title: long(`后台登录异常：同一账号 10 分钟内连续 ${i + 5} 次密码错误`, i), severity: (['高', '中', '低'] as const)[i % 3], status: i % 4 ? '待核验' : '已缓解', detectedAt: `2026-11-${String(10 + (i % 9)).padStart(2, '0')} 0${i % 10}:1${i % 6}:00`, source: sources[i % 3], stationCode: i % 5 ? `YJ-YONGXING-HIGHPOND-${String(i).padStart(3, '0')}` : undefined, version: 3 }))
const health: AdminSnapshot['systemHealth'] = ['管理服务 API', '物联网接入网关集群（MQTT Broker 与设备会话中心）', '数据库主库', '对象存储（检测报告与现场照片）', '预警评价任务 huahai-farm-evaluate', '短信与服务号通知通道'].flatMap((component, i) => Array.from({ length: 4 }, (_, j) => ({ component: `${component}${j ? ` · 节点 ${j + 1}` : ''}`, status: (['正常', '需关注', '离线'] as const)[(i + j) % 3], checkedAt: `2026-11-18 0${j}:3${i}:00`, evidence: long(`最近一次探测返回 ${200 + j}，耗时 ${120 + i * 7} ms；连续 ${j + 1} 次检查一致`, i + j), source: sources[(i + j) % 3] })))
const recovery: AdminSnapshot['recoveryIntegrations'] = Array.from({ length: 12 }, (_, i) => ({ id: `rec-7a1c9e04-${String(1000 + i)}-4f1b-8c2d-${String(100000000000 + i)}`, type: (['备份', '恢复演练', '外部对接'] as const)[i % 3], target: long(`PostgreSQL 主库 farm schema 每日全量备份（保留 30 天）第 ${i + 1} 组`, i), status: (['已验证', '待核验', '未启用'] as const)[i % 3], checkedAt: `2026-11-1${i % 9} 02:00:00`, source: sources[i % 3] }))
const jobs: AdminJob[] = Array.from({ length: 6 }, (_, i) => ({ id: `job-3f9a2b7c-${String(1000 + i)}-4e8d-9a1b-${String(100000000000 + i)}`, type: i % 2 ? 'AUDIT' : 'CREDIT_EVIDENCE（确权证据导出 · 示例养殖合作社全部基地）', status: i % 3 ? '待处理' : '已完成', createdAt: `2026-11-18 1${i}:00:00`, source: 'ADMIN_MANAGED', version: 2 }))
const audit: AdminSnapshot['audit'] = Array.from({ length: 47 }, (_, i) => ({ id: `audit-${i}`, at: `2026-11-18 ${String(i % 24).padStart(2, '0')}:0${i % 6}:00`, action: (['LOGIN', 'PERMISSION_CHANGE', 'EXPORT_CREATE', 'ALERT_ACK'] as const)[i % 4], actor: i % 2 ? `示例值班员（华海农科平台运营值班长 · 夜班）` : `admin-${i}`, target: long(`公司“示例养殖合作社联合社有限公司”成员权限`, i), result: i % 5 ? '成功' : '拒绝', reasonCode: '', source: sources[i % 3] }))
Object.assign(adminApi, { mode: 'api', read: async (path: string) => {
  if (path.startsWith('/alerts/')) { const id = decodeURIComponent(path.split('/')[2]); return { alert_id: id, status: 'ACKNOWLEDGED', message: long('后台登录异常：同一账号 10 分钟内连续多次密码错误，已临时锁定 30 分钟', 0), version: 4, disposition_conclusion: '已联系账号本人确认为误输入，已重置密码并开启双重验证。', disposition_evidence_ref: '工单 OPS-2026-11-18-0042（示例基地 IT 值班记录）' } }
  if (path.startsWith('/system/jobs/')) return { status: 'SUCCEEDED', input_hash: 'a3f1c9e0b7d24f6a8c1e5b9d0f2a4c6e8b1d3f5a7c9e1b3d5f7a9c1e3b5d7f9a', version: 2 }
  throw new Error('本机样张未提供此接口：' + path)
}, readPage: async (path: string) => {
  const query = new URL(path, 'http://local').searchParams, limit = Number(query.get('limit')), from = Number(query.get('cursor') ?? query.get('offset') ?? 0)
  const rows = path.startsWith('/alerts')
    ? alerts.map(row => ({ alert_id: row.id, station_id: row.stationCode, severity: { 高: 'HIGH', 中: 'MEDIUM', 低: 'LOW' }[row.severity], message: row.title, status: row.status === '已缓解' ? 'RESOLVED' : 'OPEN', source_type: row.source, version: row.version }))
    : audit.map(row => ({ event_id: row.id, occurred_at: row.at, action: row.action, actor_hint: row.actor, target_hint: row.target, result: row.result, source_type: row.source }))
  return { data: rows.slice(from, from + limit), nextCursor: from + limit < rows.length ? String(from + limit) : null, total: rows.length }
}, mutate: async () => { throw new Error('本机样张不支持写入') } })
const titles: Record<typeof page, string> = { security: '系统安全事件', health: '系统健康', recovery: '备份恢复与外部对接', audit: '系统审计' }
function Local() {
  const [detail, setDetail] = useState<SystemDetail | null>(null)
  return <LocalShell page={page as AdminPage} title={titles[page]}>
    {page === 'security' && <AlertWorkspace alerts={alerts} roles={['PLATFORM_SUPER_ADMIN']} />}
    {page === 'health' && <HealthPage health={health} />}
    {page === 'recovery' && <RecoveryPage items={recovery} jobs={jobs} roles={["PLATFORM_SUPER_ADMIN"]} onRefresh={() => undefined} onDetail={setDetail} />}
    {page === 'audit' && <AuditPage audit={audit} />}
    {/* 本机替身：正式后台用 App 内的证据抽屉显示同样的 facts */}
    {detail && <Drawer open title={detail.title} description={detail.subtitle} onClose={() => setDetail(null)}><dl>{detail.facts.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>{detail.note && <p>{detail.note}</p>}</Drawer>}
  </LocalShell>
}
createRoot(document.getElementById('root')!).render(<StrictMode><Local /></StrictMode>)
