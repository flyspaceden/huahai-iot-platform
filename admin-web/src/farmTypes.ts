export interface FarmPage<T> { items: T[]; next_cursor: string | null; has_more: boolean }
export interface FarmOrganization { organization_id: string; name: string }
export interface FarmResource { [key: string]: unknown }
export interface FarmBootstrap {
  organization: FarmOrganization
  member: { user_id: string; role_code: string; scope_mode: string; is_reviewer: boolean; is_company_permission_owner?: boolean; permissions?: string[] }
  stations: FarmResource[]
  groups: FarmResource[]
  units: FarmResource[]
  permission_catalog?: import('./ActionPermissions').ActionPermission[]
  templates?: FarmResource[]
  species: FarmResource[]
  warehouses: FarmResource[]
  feed_products: FarmResource[]
  feed_lots: FarmResource[]
  business_timezones: Record<string, string>
  capabilities: { iot_read: boolean; photo_upload: boolean; counting: boolean; pond_maps?: boolean; collection?: boolean }
}
export interface FarmSession { access_token: string; user: { user_id: string; display_name: string } }
export interface FarmResponsibilities { membership_id: string; version: number; unit_ids: string[] }
export interface FarmResponsibilityResources {
  units: Array<{ unit_id: string; station_id: string; group_id: string; name: string; unit_type: string; status: string }>
  members: Array<{ membership_id: string; user_id: string; display_name: string }>
}
export interface FarmOverviewSettings {
  version: number
  metric_codes: number[]
  metric_options: Array<{ code: number; label: string; unit: string }>
}
export interface FarmReceipt { record_id?: string; revision?: number; effect_status?: string; review_status?: string; discrepancies?: unknown[]; records?: FarmReceipt[]; [key: string]: unknown }
export interface FarmRecord extends FarmResource {
  record_id: string
  revision: number
  event_type?: string
  effect_status: string
  review_status: string
  occurred_at: string
  payload: Record<string, unknown>
  allowed_actions: string[]
}
