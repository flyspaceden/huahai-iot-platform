// 地块“报告和检测资料”一节最上面的卡片：最近一次土壤化验的氮磷钾（化验值，不是探头读数）。
// 三格：项目名、数值、单位、分级（分级文字用墨色，颜色只在旁边的小色块上）；下面“结论：”逐项方向性提示；
// 底部采样日期 · 检测机构 · 依据，和“查看化验单”（走大屏现有的看原件流程）。没有化验时整块写“还没有化验数据”。
import type { SoilNutrients as Raw } from './insurerScreen.api'
import { nutrientView } from './model'

export default function SoilNutrients({ data, error, busy, onOpen }: {
  data: Raw | null; error: boolean; busy: boolean; onOpen: (assetId: string) => void
}) {
  const view = data ? nutrientView(data) : null
  return <div className="isc-nutrients" role="group" aria-label="土壤养分（氮磷钾）">
    <div className="isc-nutrients__head">
      <h4>土壤养分（氮磷钾）</h4>
      <span className="isc-tag">化验值</span>
    </div>
    {error && !data && <p className="isc-muted" role="status">暂时读取不到，稍后自动重试。</p>}
    {!view ? !error && <p className="isc-muted" role="status">正在读取…</p>
      : !view.available ? <p className="isc-nutrients__empty">还没有化验数据</p>
      : <>
        <div className="isc-nutrients__cells">{view.cells.map(cell => <div key={cell.element} className={`isc-nutrient is-${cell.tone}`}>
          <small>{cell.name}</small>
          <span className="isc-nutrient__value"><b>{cell.valueText}</b>{cell.unit && <small>{cell.unit}</small>}</span>
          {cell.gradeLabel ? <span className="isc-nutrient__grade"><i aria-hidden="true" />{cell.gradeLabel}</span> : <span className="isc-nutrient__grade isc-muted">—</span>}
        </div>)}</div>
        <div className="isc-nutrients__lines">
          <b>结论：</b>
          {view.lines.map(line => <p key={line}>{line}</p>)}
        </div>
        <div className="isc-nutrients__foot">
          <small className="isc-muted">{[view.dateText, view.institution, view.basis].filter(Boolean).join(' · ')}</small>
          {view.assetId && <button type="button" className="isc-link" disabled={busy} onClick={() => onOpen(view.assetId!)}>{busy ? '正在打开…' : '查看化验单'}</button>}
        </div>
      </>}
  </div>
}
