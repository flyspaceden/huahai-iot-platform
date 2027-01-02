import { useEffect, useMemo, useRef, useState } from 'react'
import { Button, Drawer, ErrorState, Loading, Select, Switch, TextField, cx } from '../design'
import { MANY, PickList } from '../devices/PickList'
import GrantScopePicker from './GrantScopePicker'
import {
  beijingToday, insurerErrorText, insurerErrorUncertain, insurersApi, newKey,
  type Catalog, type Grant, type GrantBody, type GrantOptions, type GrantableCompany, type Insurer,
} from './insurers.api'
import { createCommandKeys, defaultValidUntil, grantBody, grantSummary, withStopped } from './model'

export interface GrantDrawerProps {
  open: boolean
  /** camera_enabled：这家保险公司的摄像头照片总开关（只用来显示，不写进授权）。 */
  insurer: Pick<Insurer, 'insurer_id' | 'name'> & Partial<Pick<Insurer, 'camera_enabled'>>
  /** 修改时传原授权；新建时为 null。 */
  grant: Grant | null
  catalog: Catalog
  onClose: () => void
  onSaved: (grant: Grant) => void
}

const DATE = /^\d{4}-\d{2}-\d{2}$/
const sameSet = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every(item => b.includes(item))

function blankDraft(catalog: Catalog): GrantBody {
  const today = beijingToday()
  const basic = catalog.presets[0]?.categories ?? []
  return {
    organization_id: '', scope: { mode: 'UNITS', station_ids: [], unit_ids: [] },
    categories: catalog.categories.map(item => item.code).filter(code => basic.includes(code) || catalog.categories.find(item => item.code === code)?.required),
    valid_from: today, valid_until: defaultValidUntil(today), note: '',
  }
}

/** 新建 / 修改授权：① 养殖公司 ② 看哪些塘 ③ 看哪些数据 ④ 有效期 ⑤ 备注；底部实时显示一句话总结。 */
export default function GrantDrawer({ open, insurer, grant, catalog, onClose, onSaved }: GrantDrawerProps) {
  const editing = grant != null
  const [draft, setDraft] = useState<GrantBody>(() => (grant ? grantBody(grant) : blankDraft(catalog)))
  const [companies, setCompanies] = useState<GrantableCompany[] | null>(grant ? [{ id: grant.organization.id, name: grant.organization.name }] : null)
  const [companiesError, setCompaniesError] = useState('')
  const [companiesTry, setCompaniesTry] = useState(0)
  const [companyQuery, setCompanyQuery] = useState('')
  const [options, setOptions] = useState<GrantOptions | null>(null)
  const [optionsError, setOptionsError] = useState('')
  const [optionsTry, setOptionsTry] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const keys = useRef(createCommandKeys(newKey))

  // 养殖公司：只列水产养殖、在用的；新建时默认选第一家
  useEffect(() => {
    if (!open || editing) return
    let alive = true
    setCompaniesError('')
    insurersApi.grantableCompanies()
      .then(list => {
        if (!alive) return
        setCompanies(list)
        setDraft(prior => (prior.organization_id || !list.length ? prior : { ...prior, organization_id: list[0].id }))
      })
      .catch(reason => { if (alive) setCompaniesError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [open, editing, companiesTry])

  // 选定公司后读它的基地和塘
  const organizationId = draft.organization_id
  useEffect(() => {
    if (!open || !organizationId) return
    let alive = true
    setOptions(null); setOptionsError('')
    insurersApi.grantOptions(organizationId)
      .then(next => { if (alive) setOptions(next) })
      .catch(reason => { if (alive) setOptionsError(insurerErrorText(reason)) })
    return () => { alive = false }
  }, [open, organizationId, optionsTry])

  // 修改时：原授权里已停用的塘或基地并进勾选树，名字后带“（已停用）”，照样勾着、可以取消
  const shown = useMemo(() => (options ? withStopped(options, grant && options.organization.id === grant.organization.id ? grant : null) : null), [options, grant])

  const codes = useMemo(() => catalog.categories.map(item => item.code), [catalog])
  const required = useMemo(() => catalog.categories.filter(item => item.required).map(item => item.code), [catalog])
  const setCategories = (next: readonly string[]) => setDraft(prior => ({ ...prior, categories: codes.filter(code => next.includes(code) || required.includes(code)) }))
  // 摄像头照片：权限包都不带它，点权限包时保持这条授权现在的勾选（存了就留着，没存就不加）
  const withCamera = (next: readonly string[]) => (draft.categories.includes('CAMERA') ? [...next.filter(code => code !== 'CAMERA'), 'CAMERA'] : next.filter(code => code !== 'CAMERA'))
  // 范围里有没有地块：摄像头照片只对地块有效；只有塘时不显示可选
  const hasField = useMemo(() => Boolean(shown?.stations.some(station => station.units.some(unit => unit.unit_type === 'FIELD'
    && (draft.scope.mode === 'STATIONS' ? draft.scope.station_ids.includes(station.station_id) : draft.scope.unit_ids.includes(unit.unit_id))))), [shown, draft.scope])
  const update = (patch: Partial<GrantBody>) => { setError(''); setDraft(prior => ({ ...prior, ...patch })) }

  const chooseCompany = (id: string) => update({ organization_id: id, scope: { ...draft.scope, station_ids: [], unit_ids: [] } })
  const company = companies?.find(item => item.id === draft.organization_id)

  const picked = draft.scope.mode === 'STATIONS' ? draft.scope.station_ids.length : draft.scope.unit_ids.length
  const datesValid = DATE.test(draft.valid_from) && DATE.test(draft.valid_until)
  const orderError = datesValid && draft.valid_until < draft.valid_from ? '结束日期要晚于开始日期。' : ''
  const canSave = Boolean(draft.organization_id && options && picked > 0 && datesValid && !orderError && !busy)
  const summary = options && options.organization.id === draft.organization_id ? grantSummary(insurer.name, draft, shown, catalog, MANY) : { text: '请先勾选要给看的基地、塘或地块。' }

  async function save() {
    if (!canSave) return
    // 只提交当前选法下勾的那一组
    // 只有塘的范围不新加摄像头照片；原授权存了的照原样保留
    const categories = !hasField && !grant?.categories.includes('CAMERA') ? draft.categories.filter(code => code !== 'CAMERA') : draft.categories
    const body: GrantBody = {
      ...draft, categories, note: draft.note.trim(),
      scope: { mode: draft.scope.mode, station_ids: draft.scope.mode === 'STATIONS' ? draft.scope.station_ids : [], unit_ids: draft.scope.mode === 'UNITS' ? draft.scope.unit_ids : [] },
    }
    const slot = grant ? `grant:${grant.grant_id}` : 'grant:new'
    const key = keys.current.keyFor(slot, [body, grant?.version])
    setBusy(true); setError('')
    try {
      const saved = grant ? await insurersApi.updateGrant(insurer.insurer_id, grant.grant_id, body, grant.version, key) : await insurersApi.createGrant(insurer.insurer_id, body, key)
      keys.current.settle(slot)
      onSaved(saved)
    } catch (reason) {
      if (!insurerErrorUncertain(reason)) keys.current.settle(slot)
      setError(insurerErrorText(reason))
    } finally {
      setBusy(false)
    }
  }

  const presetOn = (categories: readonly string[]) => sameSet(withCamera(codes.filter(code => categories.includes(code) || required.includes(code))), draft.categories)
  const footer = (
    <>
      <div className="ins-summary">
        <p role="status">{summary.text}</p>
        {summary.names && <p className="ins-summary__names" tabIndex={0} aria-label="勾着的塘和地块">{summary.names}</p>}
      </div>
      {error && <p className="ins-error" role="alert">{error}</p>}
      <Button onClick={onClose} disabled={busy}>取消</Button>
      <Button variant="primary" onClick={() => void save()} disabled={!canSave} loading={busy}>保存授权</Button>
    </>
  )

  return (
    <Drawer open={open} onClose={onClose} title={`${editing ? '修改授权' : '新建授权'} · ${insurer.name}`} size="lg" footer={footer} closeDisabled={busy} closeOnScrim={false} panelClassName="ins-drawer">
      <div className="ins-form">
        <section className="ins-step" aria-label="养殖公司">
          {companiesError
            ? <ErrorState compact title="养殖公司没有读到" message={companiesError} onRetry={() => setCompaniesTry(value => value + 1)} />
            : !companies
              ? <Loading compact label="正在读取养殖公司…" />
              : !companies.length
                ? <p className="ins-muted">现在没有可以授权的水产养殖公司。</p>
                : companies.length > MANY
                  // 公司多时下拉里不好找：搜完直接点；选着的那家一直写在上面，也一直留在名单里
                  ? <>
                    <h3 className="ins-step__title">① 养殖公司{company && <span className="ins-company__now">{company.name}</span>}</h3>
                    <PickList items={companies} label="养殖公司" query={companyQuery} onQuery={setCompanyQuery} text={item => [item.name]} keep={item => item.id === draft.organization_id}>
                      {rows => <div className="ins-company" role="radiogroup" aria-label="养殖公司">{rows.map(item => (
                        <label key={item.id} className="ds-check"><input type="radio" className="ds-check__input" name="ins-company" value={item.id} checked={item.id === draft.organization_id} disabled={busy} onChange={() => chooseCompany(item.id)} /><span className="ds-check__label">{item.name}</span></label>
                      ))}</div>}
                    </PickList>
                  </>
                : <Select label="① 养殖公司" layout="inline" value={draft.organization_id} disabled={editing || busy}
                  hint={editing ? '修改授权时不能换公司；要换公司请收回后新建。' : '只列出在用的水产养殖公司。'}
                  options={companies.map(company => ({ value: company.id, label: company.name }))}
                  onChange={event => chooseCompany(event.target.value)} />}
        </section>

        <section className="ins-step" aria-labelledby="ins-step-scope">
          <h3 className="ins-step__title" id="ins-step-scope">② 看哪些塘和地块</h3>
          {!draft.organization_id
            ? <p className="ins-muted">先选养殖公司。</p>
            : optionsError
              ? <ErrorState compact title="基地、塘和地块没有读到" message={optionsError} onRetry={() => setOptionsTry(value => value + 1)} />
              : !shown
                ? <Loading compact label="正在读取基地、塘和地块…" />
                : <GrantScopePicker key={shown.organization.id} options={shown} scope={draft.scope} onChange={scope => update({ scope })} />}
        </section>

        <section className="ins-step" aria-labelledby="ins-step-data">
          <h3 className="ins-step__title" id="ins-step-data">③ 看哪些数据</h3>
          <div className="ins-presets" role="group" aria-label="权限包">
            {catalog.presets.map(preset => {
              const on = presetOn(preset.categories)
              return (
                <button key={preset.code} type="button" className={cx('ins-preset', on && 'is-active')} aria-pressed={on} onClick={() => { setError(''); setCategories(withCamera(preset.categories)) }}>
                  <span className="ins-preset__name">{preset.label}</span>
                  <span className="ins-preset__use">{preset.use} · {preset.categories.length} 类</span>
                </button>
              )
            })}
          </div>
          <div className="ins-cats">
            {catalog.categories.map(item => {
              // 摄像头照片：总开关开着时只显示“已勾”，保存仍按这条授权自己的勾选（draft.categories 不动）
              // 范围里没有地块时摄像头照片不勾、不可选（总开关开着也一样）
              const camera = item.code === 'CAMERA', noField = camera && !hasField, byMaster = camera && hasField && insurer.camera_enabled === true
              return (
                <Switch key={item.code} label={item.label} hint={item.hint} fieldClassName="ins-row"
                  aside={byMaster ? '已由总开关开通' : camera ? '只对地块有效' : undefined}
                  checked={!noField && (item.required || byMaster || draft.categories.includes(item.code))} disabled={item.required || byMaster || noField}
                  onChange={on => { setError(''); setCategories(on ? [...draft.categories, item.code] : draft.categories.filter(code => code !== item.code)) }} />
              )
            })}
          </div>
        </section>

        <section className="ins-step" aria-labelledby="ins-step-dates">
          <h3 className="ins-step__title" id="ins-step-dates">④ 有效期</h3>
          <div className="ins-dates">
            <TextField type="date" label="开始日期" value={draft.valid_from} onChange={event => update({ valid_from: event.target.value })} />
            <TextField type="date" label="结束日期" value={draft.valid_until} error={orderError} onChange={event => update({ valid_until: event.target.value })} />
            <Button size="sm" disabled={!DATE.test(draft.valid_from)} onClick={() => update({ valid_until: defaultValidUntil(draft.valid_from) })}>从开始日起一年</Button>
          </div>
          <p className="ins-muted">到期后第二天起自动看不到；结束日当天仍能看。</p>
        </section>

        <section className="ins-step" aria-label="备注">
          <TextField label="⑤ 备注" layout="inline" value={draft.note} maxLength={200} placeholder="例如 保单号、险种（选填）" onChange={event => update({ note: event.target.value })} />
        </section>
      </div>
    </Drawer>
  )
}
