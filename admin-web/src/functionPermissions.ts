export interface FunctionAccess {
  /** INSURER_SCREEN：保险电脑账号，只能进保险大屏 /screens/insurer，没有任何后台操作。 */
  surface_mode: 'BACKEND_AND_SCREEN' | 'SCREEN_ONLY' | 'INSURER_SCREEN'
  effective_permissions: string[]
  /** 只在 INSURER_SCREEN 时出现；为空表示这个人现在不是保险在用人员。 */
  insurer?: { insurer_id: string; name: string } | null
  organization_id?: string
  is_company_permission_owner?: boolean
  organization_permissions?: Array<{ organization_id: string; surface_mode: 'BACKEND_AND_SCREEN' | 'SCREEN_ONLY'; effective_permissions: string[]; grants?: Array<{ permission_code: string; allowed: boolean }>; version: number; is_company_permission_owner: boolean }>
  route_permissions?: Array<{ path: string; method: string; permission_code: string; surface: string }>
}
const prefix = '/api/iot/admin/v1'
export function operationAllowed(access: FunctionAccess | undefined, path: string, method = 'GET', legacy = true): boolean {
  if (access?.surface_mode === 'INSURER_SCREEN') return false
  if (!access?.route_permissions) return legacy
  const pathname = (path.startsWith('/api/') ? path : prefix + path).split('?')[0].replace(/\/$/, '')
  const matches = access.route_permissions.filter(route => route.method.toUpperCase() === method.toUpperCase() && (() => {
    const pattern = route.path.split('/').map(part => /^\{[^}]+\}$/.test(part) ? part.includes(':path') ? '.+' : '[^/]+' : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('/')
    return new RegExp('^' + pattern.replace(/\/$/, '') + '$').test(pathname)
  })()).sort((a, b) => b.path.replace(/\{[^}]+\}/g, '').length - a.path.replace(/\{[^}]+\}/g, '').length)
  const route = matches[0]
  return Boolean(route && access.effective_permissions.includes(route.surface === 'SCREEN' ? 'surface.screen.access' : 'surface.backend.access') && (access.surface_mode !== 'SCREEN_ONLY' || route.surface === 'SCREEN') && access.effective_permissions.includes(route.permission_code))
}

export function companyFunctionAccess(access: FunctionAccess | undefined, organizationId?: string): FunctionAccess | undefined {
  if (!access || !organizationId) return access
  if (!access.organization_permissions) return access.organization_id && access.organization_id !== organizationId ? { ...access, effective_permissions: [] } : access
  const company = access.organization_permissions.find(item => item.organization_id === organizationId)
  return { ...access, surface_mode: company?.surface_mode ?? access.surface_mode, effective_permissions: company?.effective_permissions ?? [] }
}
