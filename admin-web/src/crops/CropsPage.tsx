import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Dialog, ErrorState, Loading, PageHeader, Pill, Table, TextField, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import { cropErrorText, cropErrorUncertain, cropsApi, newKey, type Crop } from './crops.api'
import './crops.css'

type CommandKeys = ReturnType<typeof createCommandKeys>
const IN_USE_HINT = '还有地块在用，只能停用'

/** 新增作物 / 改名：只填名字（1–20 字）。幂等键由页面持有，结果不确定时再点沿用原键。 */
function CropNameDialog({ editing, keys, onClose, onSaved, onUncertain }: { editing?: Crop; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const [name, setName] = useState(editing?.name ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    const value = name.trim()
    if (!value || busy) return
    if (editing && value === editing.name) { onClose(); return }
    const slot = editing ? `rename:${editing.crop_code}` : 'create'
    const key = keys.keyFor(slot, editing ? { code: editing.crop_code, name: value, v: editing.version } : { name: value })
    setBusy(true); setError('')
    try {
      if (editing) await cropsApi.update(editing.crop_code, { name: value }, editing.version, key)
      else await cropsApi.create(value, key)
      keys.settle(slot)
      onSaved()
    } catch (reason) {
      if (!cropErrorUncertain(reason)) keys.settle(slot)
      else onUncertain()
      setError(cropErrorText(reason))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={editing ? `改名 · ${editing.name}` : '新增作物'}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void save()}>保存</Button></>}>
      <form className="crop-form" onSubmit={event => { event.preventDefault(); void save() }}>
        <TextField label="作物名称" required value={name} maxLength={20} placeholder="例如 百香果" hint="最多 20 个字，不能和已有作物重名。"
          onChange={event => { setName(event.target.value); setError('') }} />
      </form>
      {error && <p className="crop-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** 删除作物要第二次确认。 */
function DeleteCropDialog({ crop, keys, onClose, onSaved, onUncertain }: { crop: Crop; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run() {
    if (busy) return
    const slot = `delete:${crop.crop_code}`
    const key = keys.keyFor(slot, { code: crop.crop_code, v: crop.version })
    setBusy(true); setError('')
    try {
      await cropsApi.remove(crop.crop_code, crop.version, key)
      keys.settle(slot)
      onSaved()
    } catch (reason) {
      if (!cropErrorUncertain(reason)) keys.settle(slot)
      else onUncertain()
      setError(cropErrorText(reason))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open role="alertdialog" onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`删除 ${crop.name}？`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="danger" loading={busy} onClick={() => void run()}>确认删除</Button></>}>
      <p className="crop-muted">删除后建地块时不能再选它。已经生成的报告不受影响。</p>
      {error && <p className="crop-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** 平台“作物管理”：全平台共用一份作物清单，建地块时从这里选。只有平台超级管理员能进。 */
export default function CropsPage() {
  const [crops, setCrops] = useState<Crop[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [creating, setCreating] = useState(false)
  const [renaming, setRenaming] = useState<Crop | null>(null)
  const [deleting, setDeleting] = useState<Crop | null>(null)
  const [toggling, setToggling] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const createKeys = useRef(createCommandKeys(newKey))
  const renameKeys = useRef(createCommandKeys(newKey))
  const deleteKeys = useRef(createCommandKeys(newKey))
  const statusKeys = useRef(createCommandKeys(newKey))

  useEffect(() => {
    let alive = true
    setLoadError('')
    cropsApi.list()
      .then(list => { if (alive) setCrops(list) })
      .catch(reason => { if (alive) setLoadError(cropErrorText(reason)) })
    return () => { alive = false }
  }, [attempt])
  const refresh = useCallback(() => setAttempt(value => value + 1), [])

  async function toggle(crop: Crop) {
    if (toggling) return
    const status = crop.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
    const slot = `status:${crop.crop_code}`
    const key = statusKeys.current.keyFor(slot, { code: crop.crop_code, status, v: crop.version })
    setToggling(crop.crop_code); setError(''); setNotice('')
    try {
      await cropsApi.update(crop.crop_code, { status }, crop.version, key)
      statusKeys.current.settle(slot)
      setNotice(status === 'DISABLED' ? `${crop.name}已停用：建地块时不再出现，已经选了它的地块不受影响。` : `${crop.name}已恢复。`)
      refresh()
    } catch (reason) {
      if (!cropErrorUncertain(reason)) statusKeys.current.settle(slot)
      else refresh()
      setError(cropErrorText(reason))
    } finally {
      setToggling('')
    }
  }

  const header = <PageHeader eyebrow="人员与公司 · 平台" title="作物管理"
    description="全平台共用一份作物清单，各公司建地块时从这里选作物。内置的四种不能删、不能改名，可以停用。"
    actions={crops ? <Button variant="primary" onClick={() => { setError(''); setNotice(''); setCreating(true) }}>新增作物</Button> : undefined} />
  if (loadError && !crops) return <section className="crop-page">{header}<ErrorState message={loadError} onRetry={refresh} retryLabel="重新读取" /></section>
  if (!crops) return <section className="crop-page">{header}<Loading label="正在读取作物…" /></section>

  const columns: TableColumn<Crop>[] = [
    { key: 'name', title: '作物名称', minWidth: 160, render: row => <span className="crop-name">{row.name}{row.builtin && <Pill tone="neutral" dot={false}>内置</Pill>}</span> },
    { key: 'has_cold_rule', title: '低温判断', width: 110, render: row => row.has_cold_rule ? '有' : '无' },
    { key: 'field_count', title: '在用地块数', width: 120, align: 'right', render: row => row.field_count },
    { key: 'status', title: '状态', width: 100, render: row => <Pill tone={row.status === 'ACTIVE' ? 'ok' : 'neutral'}>{row.status === 'ACTIVE' ? '在用' : '停用'}</Pill> },
    {
      key: 'actions', title: '操作', minWidth: 300, render: row => {
        const hintId = `crop-in-use-${row.crop_code}`
        return (
          <div className="crop-actions">
            {!row.builtin && <Button size="sm" disabled={!!toggling} aria-label={`给${row.name}改名`} onClick={() => { setError(''); setNotice(''); setRenaming(row) }}>改名</Button>}
            <Button size="sm" loading={toggling === row.crop_code} disabled={!!toggling && toggling !== row.crop_code} aria-label={`${row.status === 'ACTIVE' ? '停用' : '恢复'}${row.name}`}
              onClick={() => void toggle(row)}>{row.status === 'ACTIVE' ? '停用' : '恢复'}</Button>
            {!row.builtin && <>
              <Button size="sm" variant="danger" disabled={row.field_count > 0 || !!toggling} aria-label={`删除${row.name}`} aria-describedby={row.field_count > 0 ? hintId : undefined}
                title={row.field_count > 0 ? IN_USE_HINT : undefined} onClick={() => { setError(''); setNotice(''); setDeleting(row) }}>删除</Button>
              {row.field_count > 0 && <span className="crop-muted" id={hintId}>{IN_USE_HINT}</span>}
            </>}
          </div>
        )
      },
    },
  ]
  return (
    <section className="crop-page">
      {header}
      {error && <p className="crop-error" role="alert">{error}</p>}
      {notice && <p className="crop-notice" role="status">{notice}</p>}
      {loadError && <p className="crop-error" role="alert">{loadError}</p>}
      <Table columns={columns} rows={crops} rowKey="crop_code" caption="作物清单" emptyText="还没有作物。" />
      <p className="crop-muted">低温判断：报告只对有国家或行业低温标准的内置作物做低温判断；新加的作物没有。停用后建地块时不再出现，已经选了它的地块不受影响。</p>
      {creating && <CropNameDialog keys={createKeys.current} onClose={() => setCreating(false)} onUncertain={refresh}
        onSaved={() => { setCreating(false); setNotice('作物已新增。'); refresh() }} />}
      {renaming && <CropNameDialog editing={renaming} keys={renameKeys.current} onClose={() => setRenaming(null)} onUncertain={refresh}
        onSaved={() => { setRenaming(null); setNotice('作物已改名。'); refresh() }} />}
      {deleting && <DeleteCropDialog crop={deleting} keys={deleteKeys.current} onClose={() => setDeleting(null)} onUncertain={refresh}
        onSaved={() => { setDeleting(null); setNotice('作物已删除。'); refresh() }} />}
    </section>
  )
}
