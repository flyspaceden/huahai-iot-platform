// 新建基地与“名称和位置”共用。公司是顶栏那家，只显示；选完地区自动定位，区域图读不出来也能保存。
import { useId, useMemo, useState, type FormEvent } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { Button, Drawer, FormRow, TextField } from '../design'
import { defaultMonitoring, monitoringRequest } from '../remoteMonitoring'
import { cityChoices, districtChoices, provinceChoices } from '../StationAddressFields'
import { regionReady } from '../stationLocation'
import StationLocationPicker from '../StationLocationPicker'
import { alreadySaved, placesApi, useCommand, type BaseDetail } from './places.api'

const REGION = ['province', 'city', 'district'] as const
type Values = Record<'name' | 'address_detail' | 'latitude' | 'longitude' | typeof REGION[number], string>
const valuesOf = (base: BaseDetail | null): Values => ({
  name: base?.name ?? '', province: base?.province ?? '', city: base?.city ?? '', district: base?.district ?? '', address_detail: base?.address_detail ?? '',
  latitude: base?.latitude?.toString() ?? '', longitude: base?.longitude?.toString() ?? '',
})
const PLACE = [...REGION, 'latitude', 'longitude'] as const
/** 别人改过以后：自己动过的留着，没动的换成最新；地区和位置连在一起，动过一个就都留着。 */
function rebase(mine: Values, before: Values, fresh: Values): Values {
  const keep = (keys: readonly (keyof Values)[]) => keys.some(key => mine[key] !== before[key])
  const next = { ...fresh }
  for (const keys of [['name'], ['address_detail'], PLACE] as const) if (keep(keys)) for (const key of keys) next[key] = mine[key]
  return next
}
const NO_POSITION = '还没有位置，请点“重新读取”。'
const sameRegion = (a: Values, b: Values) => REGION.every(key => a[key] === b[key])

/** 新建时的请求体；修改时只带改过的项。 */
function payloadOf(values: Values, initial: Values, base: BaseDetail | null, org: string): Record<string, unknown> {
  const payload: Record<string, unknown> = base ? {} : { organization_id: org, station_type: 'MIXED' }
  for (const key of ['name', ...REGION, 'address_detail'] as const) {
    const value = values[key].trim()
    if (base ? value !== initial[key].trim() : value) payload[key] = value || null
  }
  if (values.latitude === initial.latitude && values.longitude === initial.longitude) return payload
  if (!values.latitude) return { ...payload, latitude: null, longitude: null }
  const latitude = Number(values.latitude), longitude = Number(values.longitude)
  Object.assign(payload, { latitude, longitude })
  // 还在原来的监测范围里：只交坐标，服务端保留范围和归属；移出去才按默认范围重设。原来有位置、没设监测范围的基地不自动加
  const before = base?.remote_monitoring
  if (before) {
    const [west, south, east, north] = before.bbox_wgs84
    if (west <= longitude && longitude <= east && south <= latitude && latitude <= north) return payload
  }
  if (before || !initial.latitude) payload.remote_monitoring = monitoringRequest({ ...defaultMonitoring(longitude, latitude), enabled: before?.enabled ?? true })
  return payload
}

export default function BaseDrawer({ base: opened, org, reread, onSaved, onClose }: { /** null 是新建 */ base: BaseDetail | null; org: { id: string; name: string }; /** 修改时：碰到版本冲突重读这个基地 */ reread?: () => Promise<BaseDetail>; onSaved: (stationId: string) => void; onClose: () => void }) {
  const formId = useId()
  const [base, setBase] = useState(opened)
  const initial = useMemo(() => valuesOf(base), [base])
  const [values, setValues] = useState(initial)
  const [edited, setEdited] = useState(false)
  const [locating, setLocating] = useState(false)
  const [invalid, setInvalid] = useState('')
  const payload = payloadOf(values, initial, base, org.id)
  const { run, busy, uncertain, error } = useCommand<{ station_id: string }>(key => base ? placesApi.patchBase(base.station_code, base.version, payload, key) : placesApi.createBase(payload, key), base && reread ? async () => {
    const fresh = await reread()
    if (alreadySaved(fresh, payload)) return fresh
    setValues(current => rebase(current, initial, valuesOf(fresh)))
    setBase(fresh)
    return undefined
  } : undefined)
  const locked = busy || uncertain
  useUnsavedGuard(edited || locked)

  const change = (next: Partial<Values>) => { setEdited(true); setInvalid(''); setValues(current => ({ ...current, ...next })) }
  const changeRegion = (key: typeof REGION[number], value: string) => {
    const next = { ...values, [key]: value }
    if (key === 'province') next.city = cityChoices(value).length === 1 ? cityChoices(value)[0].name : ''
    if (key !== 'district') next.district = ''
    // 换了地区，原来的位置不再对；换回原来的地区就还原
    const back = sameRegion(next, initial)
    change({ ...next, latitude: back ? initial.latitude : '', longitude: back ? initial.longitude : '' })
  }
  const close = () => { if (!locked && (!edited || window.confirm('还有没保存的内容，确定关闭吗？'))) onClose() }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (locating || busy) return
    if (!uncertain) {
      if (!values.name.trim()) return setInvalid('请填写基地名称。')
      if (!regionReady(values)) return setInvalid('请选择地区。')
      if (noPosition) return setInvalid(NO_POSITION)
      if (base && !Object.keys(payload).length) return onClose()
    }
    const result = await run()
    if (result) onSaved(result.station_id)
  }

  const regions = { province: provinceChoices, city: cityChoices(values.province), district: districtChoices(values.province, values.city) }
  const labels = { province: '省份', city: '城市', district: '区县' }
  const parent = { province: true, city: Boolean(values.province), district: Boolean(values.city) }
  const message = invalid || error
  // 有监测范围的基地不能没有位置
  const noPosition = Boolean(base?.remote_monitoring) && payload.latitude === null
  return <Drawer open size="sm" title={base ? '名称和位置' : '新建基地'} description={base ? base.name : org.name} onClose={close} closeDisabled={locked} closeOnScrim={false} panelClassName="places-drawer"
    footer={<>{base?.remote_monitoring?.enabled && 'remote_monitoring' in payload && <p role="status" className="places-warning">位置移出了卫星监测范围，保存后范围会重新设，归属要重新确认。</p>}<Button disabled={locked} onClick={close}>取消</Button><Button variant="primary" type="submit" form={formId} loading={busy} disabled={locating}>保存</Button></>}>
    <form id={formId} className="places-form" noValidate onSubmit={event => { void submit(event) }}>
      <TextField label="基地名称" required maxLength={256} disabled={locked} placeholder="例如：东平基地" value={values.name} onChange={event => change({ name: event.target.value })} />
      <FormRow label="地区" required htmlFor={formId + '-province'}>
        <div className="places-region">{REGION.map(key => <div key={key} className="ds-select"><select id={`${formId}-${key}`} className="ds-control" aria-label={labels[key]} disabled={locked || !parent[key]} value={values[key]} onChange={event => changeRegion(key, event.target.value)}>
          <option value="">{labels[key]}</option>
          {values[key] && !regions[key].some(item => item.name === values[key]) && <option value={values[key]}>{values[key]}</option>}
          {regions[key].map(item => <option key={item.code} value={item.name}>{item.name}</option>)}
        </select></div>)}</div>
      </FormRow>
      <TextField label="详细地址" maxLength={512} disabled={locked} placeholder="镇、村，可以不填" value={values.address_detail} onChange={event => change({ address_detail: event.target.value })} />
      <StationLocationPicker autoCenter positionRequired={noPosition} disabled={locked} value={values} onLocating={setLocating}
        onChange={(position, auto) => {
          if (!auto) return change(position)
          setInvalid(current => current === NO_POSITION ? '' : current)
          setValues(current => ({ ...current, ...position }))
        }} />
      {message && <p role="alert" className="places-error">{message}</p>}
    </form>
  </Drawer>
}
