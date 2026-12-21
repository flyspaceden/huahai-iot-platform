// 出库的一行挑了哪几台：点 × 换一台；换新时给每台选换下的旧设备。
import { Select } from '../design'
import type { Picked } from './match'
import type { Device, Model } from './stock.api'

export function PickedDevices({ picks, models, loading, old, replaces, onDrop, onReplace }: {
  picks: Picked[]; models: Model[]; loading: boolean
  /** 换新时：这位客户手里的设备。 */
  old?: Device[]
  replaces: Record<string, string>; onDrop: (code: string) => void; onReplace: (code: string, oldCode: string) => void
}) {
  return <>{picks.map((pick, index) => {
    const model = models.find(item => item.model_id === pick.model_id)!, used = new Set(Object.values(replaces))
    return <div key={index} className="stock-picked">
      {picks.length > 1 && <strong>{model.name}</strong>}
      {pick.device && loading ? <span role="status">正在挑设备…</span> : <>
        {pick.short !== '0' && <span className="stock-short" role="status">库存不够，差 {pick.short} {model.unit}{pick.quantity !== '0' && `，先出 ${pick.quantity} ${model.unit}`}</span>}
        {pick.codes.length > 0 && <ul className="stock-codes" aria-label={`${model.name}的设备编号`}>{pick.codes.map(code => <li key={code}>
          <button type="button" className="stock-code" aria-label={`换掉 ${code}`} onClick={() => onDrop(code)}>{code}<span aria-hidden="true">×</span></button>
          {old && <Select label="换下" placeholder="不选" value={replaces[code] ?? ''} options={old.filter(item => item.device_code === replaces[code] || !used.has(item.device_code)).map(item => ({ value: item.device_code, label: `${item.device_code} ${item.model_name}` }))} onChange={event => onReplace(code, event.target.value)} />}
        </li>)}</ul>}
      </>}
    </div>
  })}</>
}
