export const speciesAlertChanged = 'huahai-species-alerts-changed'
export interface SpeciesAlertChange { company: string; unitId?: string; kind: 'STANDARDS' | 'PROTECTION' | 'RULES'; source: string }
export function announceSpeciesAlertChange(change: SpeciesAlertChange) { window.dispatchEvent(new CustomEvent<SpeciesAlertChange>(speciesAlertChanged, { detail: change })) }
export function matchingSpeciesAlertChange(event: Event, company: string, source: string, unitId?: string) {
  const value = (event as CustomEvent<SpeciesAlertChange>).detail
  return value && value.company === company && value.source !== source && ['STANDARDS', 'PROTECTION', 'RULES'].includes(value.kind) && (unitId === undefined ? value.kind === 'STANDARDS' : !value.unitId || value.unitId === unitId)
}
