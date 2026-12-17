// 接线图：A 接 A、B 接 B、探头单独接电源、负极和盒子的地接在一起。各家探头线色不同，不标颜色。
/** port：“第 1 路”；只有一路时为空。 */
export function WiringDiagram({ port }: { port: string }) {
  return <svg className="add-probe-wiring" viewBox="0 0 400 190" role="img" aria-label="接线：探头的 A 接盒子的 A，B 接 B；探头单独接 10 到 30 伏电源，负极和盒子的地接在一起">
    <g className="add-probe-wiring__box"><rect x="8" y="44" width="96" height="112" rx="10" /><rect x="296" y="44" width="96" height="112" rx="10" /><rect x="146" y="138" width="108" height="44" rx="10" /></g>
    <g className="add-probe-wiring__name" textAnchor="middle"><text x="56" y="32">探头</text><text x="344" y="32">{port ? `盒子 ${port}` : '盒子'}</text><text x="200" y="165">电源 10–30V</text></g>
    <g className="add-probe-wiring__line"><path d="M94 68H306M94 94H306" /><path d="M94 120H128V150H146M94 142H116V172H146M254 160H274V130H306" /></g>
    <g textAnchor="end"><text x="84" y="73">A</text><text x="84" y="99">B</text><text x="84" y="125">正极</text><text x="84" y="147">负极</text></g>
    <g><text x="316" y="73">A</text><text x="316" y="99">B</text><text x="316" y="135">地</text></g>
  </svg>
}
