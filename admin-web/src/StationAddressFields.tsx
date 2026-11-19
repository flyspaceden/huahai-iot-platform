import regions from './data/china-regions.json'
import { Button } from './design'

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
export const addressText = (value: Address) => [value.province, value.city, value.district, value.address_detail].filter(Boolean).join(' / ')

export default function StationAddressFields({ value, onChange, required = false, manual, onManualChange }: {
  value: Address; onChange: (next: Address) => void; required?: boolean; manual: boolean; onManualChange: (value: boolean) => void;
}) {
  const labels = { province: '省份 / 自治区 / 直辖市', city: '地级市 / 地区 / 自治州', district: '区 / 县 / 县级市' }
  const update = (field: 'province' | 'city' | 'district', text: string) => onChange({ ...value, [field]: text, ...(field === 'province' ? { city: '', district: '' } : field === 'city' ? { district: '' } : {}) })
  const options = { province: provinceChoices, city: cityChoices(value.province ?? ''), district: districtChoices(value.province ?? '', value.city ?? '') }
  return <div className="station-address-fields">
    <div className="station-address-head"><h3>基地地址</h3><Button variant="text" type="button" onClick={() => onManualChange(!manual)}>{manual ? '返回省市区选项' : '选项里没有？手动补充'}</Button></div>
    <div className="mutation-grid">{(['province', 'city', 'district'] as const).map(field => <label key={field}>{labels[field]}{required && ' *'}
      {manual ? <input aria-label={labels[field]} maxLength={64} required={required} value={value[field] ?? ''} onChange={e => update(field, e.target.value)} /> : <select aria-label={labels[field]} required={required} value={value[field] ?? ''} disabled={field === 'city' && !value.province || field === 'district' && !value.city} onChange={e => update(field, e.target.value)}>
        <option value="">请选择</option>{value[field] && !options[field].some(r => r.name === value[field]) && <option value={value[field]}>{value[field]}（已保存）</option>}{options[field].map(r => <option key={r.code} value={r.name}>{r.name}</option>)}
      </select>}
    </label>)}<label className="station-address-detail">详细地址{required && ' *'}<input aria-label="详细地址" maxLength={512} required={required} placeholder="乡镇、村名、道路、门牌或塘区" value={value.address_detail ?? ''} onChange={e => onChange({ ...value, address_detail: e.target.value })} /></label></div>
    <small>选好地址后，在下方地图确认位置。</small><details><summary>地址说明</summary><small>省市区为参考选项；行政区有调整时可手动补充现行地址。选好地址后，可在下方地图确认位置，无需填写坐标。</small></details>
  </div>
}
