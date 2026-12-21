// 新建和修改塘、地块共用。修改可能要发几个请求（资料、作物、分组）：一个一个发，没成功的那个留在抽屉里再点只发它。
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { useUnsavedGuard } from '../companySelection'
import { Button, Dialog, Drawer, FormRow, NumberField, Select, TextField } from '../design'
import { NOT_REREAD, placesApi, reasonOf, TRY_AGAIN, useCommand, type BaseDetail, type Unit } from './places.api'

type Values = Record<'name' | 'code' | 'area' | 'areaUnit' | 'group' | 'crop' | 'soil' | 'capacity', string>
/** 服务端现在的样子：内容和两个版本号（作物和土壤资料另有版本号）。 */
type Facts = { version: number; profileVersion: number; values: Values }

/** 服务端的数值带补零（"5.000"），显示和比较时去掉。 */
export const plain = (value: string | null) => !value ? '' : value.includes('.') ? value.replace(/\.?0+$/, '') : value
export const areaText = (unit: Pick<Unit, 'area_value' | 'area_unit'>) => unit.area_value ? `${plain(unit.area_value)} ${unit.area_unit ?? ''}`.trim() : ''
const pondName = (code: string) => {
  const text = code.trim().replace(/[#＃]$/, '').trim()
  return text.endsWith('塘') ? text : `${text}号塘`
}
const factsOf = (unit: Unit): Facts => ({
  version: unit.version, profileVersion: unit.profile_version,
  values: { name: unit.name, code: unit.code ?? '', area: plain(unit.area_value), areaUnit: unit.area_unit ?? '亩', group: unit.group_id, crop: unit.crop_code ?? '', soil: unit.soil_texture ?? '', capacity: plain(unit.field_capacity_pct) },
})
const PROFILE = ['crop', 'soil', 'capacity'] as const
const differs = (a: Values, b: Values, keys: readonly (keyof Values)[]) => keys.some(key => a[key].trim() !== b[key].trim())
/** 别人改过以后：自己动过的留着，没动的换成最新。 */
const rebase = (mine: Values, before: Values, fresh: Values) =>
  Object.fromEntries((Object.keys(mine) as Array<keyof Values>).map(key => [key, mine[key] === before[key] ? fresh[key] : mine[key]])) as Values

export default function UnitDrawer({ client, org, base, kind, unit, canUpdate, canMove, reread, onChanged, onSaved, onClose }: {
  client: FarmClient; org: string; base: BaseDetail; kind: 'POND' | 'FIELD'; /** null 是新建 */ unit: Unit | null; canUpdate: boolean; canMove: boolean
  reread: () => Promise<BaseDetail>; /** 存上了一部分：页面重读，抽屉不关 */ onChanged: () => void; onSaved: () => void; onClose: () => void
}) {
  const formId = useId(), field = kind === 'FIELD'
  const active = base.groups.filter(group => group.status === 'ACTIVE')
  const addable = active.filter(group => group.can_add)
  const [start] = useState(() => {
    const facts: Facts = unit ? factsOf(unit) : { version: 0, profileVersion: 0, values: { name: '', code: '', area: '', areaUnit: '亩', group: !base.whole_station || active.length > 1 ? addable[0]?.group_id ?? '' : '', crop: '', soil: '', capacity: '' } }
    return { facts, values: facts.values }
  })
  // 一次保存要跨几个请求，最新内容放在 ref 里，界面跟着 shown
  const work = useRef(start), partly = useRef(false)
  const [{ facts, values }, setShown] = useState(start)
  const put = (next: Partial<typeof start>) => { work.current = { ...work.current, ...next }; setShown(work.current) }
  // 名字不是按塘号起的老塘才显示名称
  const [ownName] = useState(() => !field && Boolean(unit) && unit!.name !== pondName(unit!.code ?? ''))
  const [soilOpen] = useState(Boolean(start.values.soil || start.values.capacity))
  const [invalid, setInvalid] = useState(''), [failed, setFailed] = useState('')
  /** 停用前重读到的这口塘或这块地；有值时确认框开着。 */
  const [stopping, setStopping] = useState<Unit | null>(null), [checking, setChecking] = useState(false)
  const [crops, setCrops] = useState<Array<{ code: string; name: string }> | null>(null), [cropError, setCropError] = useState(false), [cropAttempt, setCropAttempt] = useState(0)
  const { run, busy, uncertain, error } = useCommand<object>()
  useEffect(() => {
    if (!field) return
    let live = true
    setCropError(false)
    void placesApi.crops(client, org).then(({ items }) => { if (live) setCrops(items) }, () => { if (live) setCropError(true) })
    return () => { live = false }
  }, [client, org, field, cropAttempt])

  /** 版本冲突：重读，换成新版本；done 判断要改的是不是已经是想要的样子。 */
  const settle = (done: (fresh: Facts, wanted: Values) => boolean) => async () => {
    const found = (await reread()).units.find(item => item.unit_id === unit!.unit_id)
    if (!found) return undefined
    const fresh = factsOf(found), wanted = rebase(work.current.values, work.current.facts.values, fresh.values)
    put({ facts: fresh, values: wanted })
    return done(fresh, wanted) ? { version: fresh.version } : undefined
  }
  const askStop = async () => {
    setInvalid(''); setChecking(true)
    try {
      const found = (await reread()).units.find(item => item.unit_id === unit!.unit_id)
      if (!found) throw new Error('UNIT_NOT_FOUND')
      if (found.status === 'INACTIVE') return onSaved()
      const fresh = factsOf(found)
      put({ facts: fresh, values: fresh.values }); setStopping(found)
    } catch { setInvalid('最新情况没有读出来，请再点一次。') } finally { setChecking(false) }
  }
  const locked = busy || uncertain || checking || stopping !== null
  const dirty = differs(values, facts.values, Object.keys(values) as Array<keyof Values>)
  useUnsavedGuard(dirty || busy || uncertain)
  const change = (next: Partial<Values>) => { setInvalid(''); put({ values: { ...work.current.values, ...next } }) }
  const close = () => { if (!locked && (!dirty || window.confirm('还有没保存的内容，确定关闭吗？'))) onClose() }

  /** 名称、塘号、面积里改过的。 */
  const staticChanges = (wanted: Values, before: Values) => {
    const code = wanted.code.trim(), changes: Record<string, unknown> = {}
    if (!field && code !== before.code) changes.code = code
    const name = field || ownName ? wanted.name.trim() : 'code' in changes ? pondName(code) : before.name
    if (name !== before.name) changes.name = name
    if (differs(wanted, before, ['area', 'areaUnit']) && wanted.area.trim()) Object.assign(changes, { area_value: wanted.area.trim(), area_unit: wanted.areaUnit })
    return changes
  }
  const problem = (): string => {
    const area = values.area.trim(), capacity = values.capacity.trim(), before = facts.values
    if (field || ownName) { if (!values.name.trim()) return field ? '请填写地块名称。' : '请填写塘名。' }
    if (!field && !values.code.trim().replace(/[#＃]$/, '').trim() && (!unit || before.code)) return '请填写塘号。'
    if (field && !values.crop && (!unit || differs(values, before, PROFILE))) return '请选择作物。'
    if (!area && before.area) return '面积不能清空。'
    if (area && differs(values, before, ['area']) && (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$/.test(area) || !/[1-9]/.test(area))) return '面积要大于 0，最多 3 位小数。'
    if (capacity && (!/^\d{1,3}(?:\.\d{1,2})?$/.test(capacity) || Number(capacity) <= 0 || Number(capacity) > 100)) return '田间持水量要在 0 到 100 之间，最多 2 位小数。'
    return ''
  }
  const create = (key: string) => {
    const area = values.area.trim(), code = values.code.trim(), capacity = values.capacity.trim()
    return placesApi.createUnit(client, org, {
      // 只管一个组的人看不到整个基地，只带组；只有一个组时由服务端归进去
      ...(values.group ? { group_id: values.group } : { station_id: base.station_id }), unit_type: kind,
      ...(field ? { name: values.name.trim(), crop_code: values.crop } : { name: pondName(code), code }),
      ...(area ? { area_value: area, area_unit: values.areaUnit } : {}),
      ...(field && values.soil ? { soil_texture: values.soil } : {}), ...(field && capacity ? { field_capacity_pct: capacity } : {}),
    }, key).catch(async reason => {
      // 抽屉打开后别人加了第二个分组：重读出分组，先选上第一个，填过的都留着
      if (reasonOf(reason) === 'GROUP_REQUIRED') {
        let fresh: BaseDetail
        try { fresh = await reread() } catch { throw Object.assign(new Error('分组没有读出来，请再点一次。'), { reasonCode: 'GROUP_REQUIRED', status: 422 }) }
        const first = fresh.groups.find(group => group.status === 'ACTIVE' && group.can_add)
        if (first) put({ values: { ...work.current.values, group: first.group_id } })
      }
      throw reason
    })
  }
  /** 依次发改过的部分；哪个没成功就停在哪个，返回 false。 */
  const update = async (unitId: string): Promise<boolean> => {
    const stored = (next: Partial<Facts>, keys: readonly (keyof Values)[]) => {
      partly.current = true
      const now = work.current
      put({ facts: { ...now.facts, ...next, values: { ...now.facts.values, ...Object.fromEntries(keys.map(key => [key, now.values[key]])) } } })
    }
    const changes = staticChanges(work.current.values, work.current.facts.values)
    if (Object.keys(changes).length) {
      const { version } = work.current.facts
      setFailed('')
      const result = await run(key => placesApi.patchUnit(client, org, unitId, version, changes, key), settle((fresh, wanted) => !Object.keys(staticChanges(wanted, fresh.values)).length))
      if (!result) return false
      stored({ version: result.version }, ['name', 'code', 'area', 'areaUnit'])
    }
    if (field && differs(work.current.values, work.current.facts.values, PROFILE)) {
      const { facts: { profileVersion }, values: { crop, soil, capacity } } = work.current
      setFailed('作物还没保存。')
      const result = await run(key => placesApi.saveField(client, org, unitId, profileVersion, { crop_code: crop, soil_texture: soil || null, field_capacity_pct: capacity.trim() || null }, key),
        async () => await settle((fresh, wanted) => !differs(wanted, fresh.values, PROFILE))() && { version: work.current.facts.profileVersion })
      if (!result) return false
      stored({ profileVersion: result.version }, PROFILE)
    }
    if (work.current.values.group !== work.current.facts.values.group) {
      const { facts: { version }, values: { group } } = work.current
      setFailed('分组还没换。')
      const result = await run(key => placesApi.moveUnit(client, org, unitId, version, group, key), settle((fresh, wanted) => wanted.group === fresh.values.group))
      if (!result) return false
      stored({ version: result.version }, ['group'])
    }
    return true
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || checking || stopping) return
    if (!uncertain) {
      const message = problem()
      setInvalid(message)
      if (message) return
      if (unit && !dirty) return onClose()
    }
    if (unit ? await update(unit.unit_id) : await run(create)) onSaved()
    else if (partly.current) onChanged()
  }

  const readOnly = locked || Boolean(unit) && !canUpdate
  const groupOptions = active.length > 1 ? [...addable, ...base.groups.filter(group => group.group_id === facts.values.group && !addable.includes(group))] : []
  const cropOptions = [...(crops ?? []), ...(unit?.crop_code && !crops?.some(crop => crop.code === unit.crop_code) ? [{ code: unit.crop_code, name: unit.crop_name ?? unit.crop_code }] : [])]
  const areaUnits = [...new Set(['亩', '公顷', '平方米', facts.values.areaUnit])]
  const message = invalid || (error && !uncertain ? failed + error : error)
  return <>
    <Drawer open size="sm" title={unit ? unit.name : field ? '新建地块' : '新建塘'} description={base.name} onClose={close} closeDisabled={locked} closeOnScrim={false} panelClassName="places-drawer"
      footer={<>{unit && canUpdate && <Button variant="text" className="places-stop" loading={checking} disabled={locked || dirty} onClick={() => { void askStop() }}>停用</Button>}
        <Button disabled={locked} onClick={close}>取消</Button><Button variant="primary" type="submit" form={formId} loading={busy}>保存</Button></>}>
      <form id={formId} className="places-form" noValidate onSubmit={event => { void submit(event) }}>
        {field ? <TextField label="地块名称" required maxLength={200} disabled={readOnly} placeholder="例如：一号地" value={values.name} onChange={event => change({ name: event.target.value })} />
          : <>
            {ownName && <TextField label="塘名" required maxLength={200} disabled={readOnly} value={values.name} onChange={event => change({ name: event.target.value })} />}
            <TextField label="塘号" required maxLength={64} disabled={readOnly} placeholder="例如：1" value={values.code} onChange={event => change({ code: event.target.value })} />
          </>}
        {field && <Select label="作物" required placeholder={crops || cropError ? '请选择' : '正在读取…'} disabled={readOnly || !crops} value={values.crop} onChange={event => change({ crop: event.target.value })}
          options={cropOptions.map(crop => ({ value: crop.code, label: crop.name }))} error={cropError && <>作物没有读取成功。<Button variant="text" size="sm" onClick={() => setCropAttempt(value => value + 1)}>重新读取</Button></>} />}
        <FormRow label="面积" htmlFor={formId + '-area'}><div className="places-area">
          <input id={formId + '-area'} className="ds-control ds-input ds-num" inputMode="decimal" disabled={readOnly} value={values.area} onChange={event => change({ area: event.target.value })} />
          <div className="ds-select"><select className="ds-control" aria-label="单位" disabled={readOnly} value={values.areaUnit} onChange={event => change({ areaUnit: event.target.value })}>{areaUnits.map(item => <option key={item}>{item}</option>)}</select></div>
        </div></FormRow>
        {groupOptions.length > 0 && <Select label="分组" disabled={locked || Boolean(unit) && !canMove} value={values.group} onChange={event => change({ group: event.target.value })} options={groupOptions.map(group => ({ value: group.group_id, label: group.name }))} />}
        {field && <details className="places-soil" open={soilOpen}><summary>土壤资料</summary><div className="places-form">
          <Select label="土壤质地" disabled={readOnly} value={values.soil} onChange={event => change({ soil: event.target.value })}
            options={[{ value: '', label: '不填' }, { value: 'SAND', label: '砂土' }, { value: 'LOAM', label: '壤土' }, { value: 'CLAY', label: '黏土' }]} />
          <NumberField label="田间持水量" unit="%" disabled={readOnly} value={values.capacity} onChange={event => change({ capacity: event.target.value })} />
        </div></details>}
        {message && <p role="alert" className="places-error">{message}</p>}
      </form>
    </Drawer>
    {stopping && <StopUnitDialog client={client} org={org} unit={stopping} reread={reread} onSaved={onSaved} onClose={problem => { setStopping(null); setInvalid(problem ?? '') }} />}
  </>
}

/** 停用确认。提醒按最新情况写；碰到版本冲突又读不出最新情况，就关掉，话留在抽屉里说。 */
function StopUnitDialog({ client, org, unit: opened, reread, onSaved, onClose }: { client: FarmClient; org: string; unit: Unit; reread: () => Promise<BaseDetail>; onSaved: () => void; onClose: (problem?: string) => void }) {
  const [unit, setUnit] = useState(opened)
  const { run, busy, uncertain, error } = useCommand<object>(key => placesApi.patchUnit(client, org, unit.unit_id, unit.version, { status: 'INACTIVE' }, key), async () => {
    const found = await reread().then(base => base.units.find(item => item.unit_id === unit.unit_id), () => undefined)
    if (!found) { onClose(NOT_REREAD); return undefined }
    setUnit(found)
    return found.status === 'INACTIVE' ? found : undefined
  }, TRY_AGAIN)
  const locked = busy || uncertain
  useUnsavedGuard(locked)
  return <Dialog open role="alertdialog" title={`停用${unit.name}`} onClose={() => onClose()} closeDisabled={locked}
    footer={<><Button disabled={locked} onClick={() => onClose()}>取消</Button>
      <Button variant="danger" loading={busy} onClick={() => { void run().then(result => { if (result) onSaved() }) }}>停用</Button></>}>
    <p>{unit.unit_type === 'POND' && unit.cycle_open ? '这口塘还在养，确定停用吗？' : '以前的数据都保留，随时可以恢复。'}{unit.unit_type === 'POND' && unit.cycle_open === null && '请先确认塘里没有在养。'}</p>
    {error && <p role="alert" className="places-error">{error}</p>}
  </Dialog>
}
