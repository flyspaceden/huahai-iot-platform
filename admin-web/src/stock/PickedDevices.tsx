// 出库的一行挑了哪几台：点 × 换一台；换新时给每台选换下的旧设备。
import { Select } from '../design'
import { CodeList } from './CodeList'
import type { Picked } from './match'
import { quantityText } from './money'
import type { Device, Model } from './stock.api'

export function PickedDevices({ picks, models, loading, hint, old, replaces, inUse, onDrop, onReplace }: {
  picks: Picked[]; models: Model[]; loading: boolean; hint: string
  /** 换新时：这位客户手里的设备。 */
  old?: Device[]
  replaces: Record<string, string>; /** 整张单里已经选了换下的。 */ inUse: ReadonlySet<string>; onDrop: (code: string) => void; onReplace: (code: string, oldCode: string) => void
}) {
  return <>{hint && <span className="stock-short" role="status">{hint}</span>}{picks.map((pick, index) => {
    const model = models.find(item => item.model_id === pick.model_id)!
    return <div key={index} className="stock-picked">
      {picks.length > 1 && <strong>{model.name}</strong>}
      {pick.device && loading ? <span role="status">正在挑设备…</span> : <>
        {pick.short !== '0' && <span className="stock-short" role="status">库存不够，{!pick.device && `现在剩 ${quantityText(model.in_stock)} ${model.unit}，`}差 {pick.short} {model.unit}{pick.quantity !== '0' && `，先出 ${pick.quantity} ${model.unit}`}</span>}
        {pick.codes.length > 0 && <CodeList items={pick.codes} text={code => [code, replaces[code]]} note={<strong>已挑 {pick.codes.length} 台</strong>}>{codes => <ul className="stock-codes" aria-label={`${model.name}的设备编号`}>{codes.map(code => <li key={code}>
          <button type="button" className="stock-code" aria-label={`换掉 ${code}`} onClick={() => onDrop(code)}>{code}<span aria-hidden="true">×</span></button>
          {old && <Select label="换下" placeholder="不选" value={replaces[code] ?? ''} options={old.filter(item => item.device_code === replaces[code] || !inUse.has(item.device_code)).map(item => ({ value: item.device_code, label: `${item.device_code} ${item.model_name}` }))} onChange={event => onReplace(code, event.target.value)} />}
        </li>)}</ul>}</CodeList>}
      </>}
    </div>
  })}</>
}
