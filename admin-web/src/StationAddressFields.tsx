import regions from './data/china-regions.json'

type Region = { code: string; name: string; children?: Region[] }
export type Address = { province?: string; city?: string; district?: string; address_detail?: string }
export const provinceChoices = regions as Region[]
const municipalities = new Set(['北京市', '天津市', '上海市', '重庆市'])
export const normalizeArea = (value: string | undefined) => (value ?? '').trim().replace(/(省|市|区|县|自治区|特别行政区)$/, '')
const provinceShort: Record<string, string> = { '15': '内蒙古', '45': '广西', '54': '西藏', '64': '宁夏', '65': '新疆' }
export function provinceKey(value: string | undefined) {
  if (!value?.trim()) return ''
  const row = provinceChoices.find(r => r.name === value || normalizeArea(r.name) === normalizeArea(value) || provinceShort[r.code] === value)
  return row?.code ?? normalizeArea(value)
}
export function cityChoices(province: string) {
  const row = provinceChoices.find(r => r.code === provinceKey(province))
  if (!row) return []
  return municipalities.has(row.name) ? [{ code: row.code, name: row.name, children: row.children?.flatMap(c => c.children ?? []) }] : row.children ?? []
}
export function districtChoices(province: string, city: string) {
  return cityChoices(province).find(r => r.name === city || normalizeArea(r.name) === normalizeArea(city))?.children ?? []
}
