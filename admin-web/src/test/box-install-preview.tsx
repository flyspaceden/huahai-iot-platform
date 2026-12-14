// 加盒子向导的本地样张：onboarding-preview.html?box=ED1 或 ?box=ED2。
// 接口和串口都是假的：不连任何服务，也不会打开真实串口。WiFi 密码填 wrong-password 可看连不上的样子。
import '../design/tokens.css'
import '../admin-responsive.css'
import '../design/base.css'
import '../design/components.css'
import InstallWizard from '../deviceBoard/InstallWizard'
import type { AuthenticatedUser } from '../types'
import { ED1, ED2 } from './boxModelFixtures'

const id = (n: number) => `a1b2c3d4-0000-4000-8000-${String(n).padStart(12, '0')}`
const ORG = id(1), ST = id(2), UNIT = id(3)
const model = new URLSearchParams(location.search).get('box') === 'ED2' ? ED2 : ED1
const session = { initial_access: true, unit_id: UNIT, control_eligible: false, assignment_basis: 'REGISTERED_PLAN', id: id(4), gateway_id: id(5), station_id: ST, phase: 'DRAFT', version: 1, name: '1号地块设备柜', install_position: '', error_code: null, ready_at: null }
let current: typeof session | null = null

const api = (path: string, method: string): unknown => {
  if (path === '/auth/session/bootstrap') return { csrf_token: 'local-preview' }
  if (path === '/stations') return [{ station_id: ST, station_code: 'QA', name: '示例基地', organization_id: ORG, status: 'ACTIVE' }]
  if (path === '/ponds') return { station_id: ST, items: [{ unit_id: UNIT, station_id: ST, organization_id: ORG, code: '1', name: '1号地块', status: 'ACTIVE', unit_type: 'FIELD' }], has_more: false, read_only: true }
  if (path.startsWith('/ponds/')) return { operation: 'gateway.read', minimal_relation: false, unit_id: UNIT, items: [], has_more: false, read_only: true }
  if (path === '/gateway-install-bundles') return [{ ...ED1, bundle_id: id(6), version: '1.1.0' }, { ...ED2, bundle_id: id(7), version: '2.0.0' }]
  if (path === '/gateway-onboardings' && method === 'GET') return current ? [current] : []
  if (path.startsWith('/gateway-onboardings')) {
    if (method === 'POST') current = { ...session, version: (current?.version ?? 0) + 1, phase: path.endsWith('/probe') ? 'DETECTED' : path === '/gateway-onboardings' ? 'DRAFT' : current?.phase ?? 'DRAFT' }
    return current
  }
  throw new Error('LOCAL_QA_ROUTE_UNAVAILABLE')
}
const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const prefix = '/api/iot/admin/v1'
  if (!url.startsWith(prefix)) return realFetch(input, init)
  try {
    const body = JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as { name?: string }
    if (body.name) session.name = body.name
    return new Response(JSON.stringify({ data: api(url.slice(prefix.length).split('?')[0], init?.method ?? 'GET'), trace_id: 't' }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  } catch { return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND' } }), { status: 404, headers: { 'Content-Type': 'application/json' } }) }
}

function fakePort() {
  let out!: ReadableStreamDefaultController<Uint8Array>, command = ''
  const emit = (s: string) => out.enqueue(new TextEncoder().encode(s))
  const reply = (code: string) => {
    if (code.includes('_try(')) return code.includes('wrong-password') ? 'REJECTED' : 'OK'
    if (!code.includes('machine.unique_id') && !code.includes("config('mac')")) return model.uname_machine
    return JSON.stringify({ uname_machine: model.uname_machine, vendor_firmware: model.vendor_firmware, uid: '0211223344a5', free_bytes: model === ED2 ? 7_800_000 : 1_000_000, existing_identity: false, main_sha256: null, marker: null, marker_corrupt: false, identity_session: null, main_size: 0, slot_recovery_required: false, slots_initialized: false })
  }
  return {
    open: async () => {}, close: async () => {},
    readable: new ReadableStream<Uint8Array>({ start(c) { out = c } }),
    writable: new WritableStream<Uint8Array>({ write(data) {
      command += new TextDecoder().decode(data)
      if (command.endsWith('\x01')) { command = ''; emit('raw REPL; CTRL-B to exit\r\n>') }
      else if (command.endsWith('\x04')) { const code = command; command = ''; emit('OK\r\n@@HH@@' + reply(code) + '@@END@@\x04\x04>') }
    } }),
  }
}
Object.defineProperty(navigator, 'serial', { configurable: true, value: { requestPort: async () => fakePort() } })

const user = { userId: id(8), displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
export default function BoxInstallPreview() { return <main style={{ maxWidth: 1120, margin: '24px auto', padding: '0 16px' }}><InstallWizard user={user} /></main> }
