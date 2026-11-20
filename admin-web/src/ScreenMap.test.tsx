import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, it, expect, vi } from 'vitest'
import ScreenMap, { RegionDirectory } from './ScreenMap'

afterEach(() => vi.unstubAllGlobals())

it('highlights a known region without inventing a base coordinate', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="base" stations={[{ station_id: 'yangjiang', station_name: '阳江设备联调点', province: '广东省', city: '阳江', latitude: null, longitude: null }]} />)
  await waitFor(() => expect(container.querySelectorAll('.screen-map-region.is-authorized')).toHaveLength(1))
  expect(container.querySelectorAll('.screen-map-marker')).toHaveLength(0)
  expect(screen.getByText('仅显示行政区域，基地坐标未登记')).toBeInTheDocument()
  const map = screen.getByRole('img', { name: /本基地位置行政区划地图/ })
  expect(map).toHaveAttribute('viewBox', '0.0 0.0 800.0 604.0')
  expect(screen.queryByLabelText('地图基地列表')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '放大地图' }))
  fireEvent.click(screen.getByRole('button', { name: '重置地图缩放' }))
  expect(map).toHaveAttribute('viewBox', '0.0 0.0 800.0 604.0')
})

it('marks only authorized stations with recorded coordinates', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="company" stations={[{ station_id: 'a', station_name: '甲基地', province: '广东省', latitude: 22.1, longitude: 113.2 }, { station_id: 'b', station_name: '乙基地', province: '广东省', latitude: null, longitude: null }]} />)
  await waitFor(() => expect(container.querySelectorAll('.screen-map-marker')).toHaveLength(1))
  expect(container.querySelector('.screen-map-marker')?.getAttribute('aria-label')).toContain('甲基地')
  expect(screen.getByText('1 个基地未登记坐标，未在地图上放置点位。')).toBeInTheDocument()
})

it('uses a region directory without loading unreviewed map boundaries in the API fallback', () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  render(<RegionDirectory scope="company" stations={[{
    station_id: 'own', station_name: '本公司基地', province: '广东省', city: '阳江',
    latitude: null, longitude: null, published_revision_id: 'r', slug: 'own',
  }, {
    station_id: 'other-own', station_name: '同公司第二基地', province: '广东', city: '茂名',
    latitude: null, longitude: null,
  }]} />)
  expect(screen.getByRole('group', { name: '授权基地地区档案' })).toHaveTextContent('广东省2')
  expect(screen.queryByText('广东')).not.toBeInTheDocument()
  expect(screen.getByText('基地坐标未登记，不放置虚构点位')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '打开本公司基地大屏' })).toHaveAttribute('href', '/screens/base/own')
  expect(screen.getByText('未发布')).toBeInTheDocument()
  expect(screen.queryByRole('img')).not.toBeInTheDocument()
  expect(fetch).not.toHaveBeenCalled()
})

it('lets a parent select a base and supports reviewed local map zoom', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const select = vi.fn()
  render(<ScreenMap scope="platform" selectedStationId="a" onSelect={select} stations={[{ station_id: 'a', station_name: '甲基地', province: '广东省', latitude: 22.1, longitude: 113.2 }, { station_id: 'b', station_name: '乙基地', province: '广东省', latitude: 22.3, longitude: 113.5 }]} />)
  await screen.findByRole('button', { name: '放大地图' })
  const map = screen.getByRole('img', { name: /行政区划地图/ })
  const before = map.getAttribute('viewBox')
  fireEvent.click(screen.getByRole('button', { name: '放大地图' }))
  expect(map.getAttribute('viewBox')).not.toBe(before)
  fireEvent.click(screen.getByRole('button', { name: '重置地图缩放' }))
  expect(map.getAttribute('viewBox')).toBe(before)
  fireEvent.click(screen.getByRole('button', { name: '查看乙基地位置档案' }))
  expect(select).toHaveBeenCalledWith('b')
})

it('moves the selected highlight to the new province without inventing a missing coordinate', async()=>{
 const features=Array.from({length:34},(_,index)=>({properties:{name:index===0?'湖北省':index===1?'广东省':`地区-${index}`},geometry:{type:'Polygon',coordinates:[[[110,20],[116,20],[116,25],[110,25],[110,20]]]}}))
 vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features})}))
 const stations=[{station_id:'wuhan',station_name:'武汉',province:'湖北省',latitude:30.5,longitude:114.3},{station_id:'yangjiang',station_name:'阳江',province:'广东省',latitude:null,longitude:null}]
 const view=render(<ScreenMap scope="platform" stations={stations} selectedStationId="wuhan"/>)
 await waitFor(()=>expect(view.container.querySelector('.screen-map-marker.is-selected')).not.toBeNull())
 view.rerender(<ScreenMap scope="platform" stations={stations} selectedStationId="yangjiang"/>)
 expect(view.container.querySelector('.screen-map-marker.is-selected')).toBeNull()
 expect(view.container.querySelectorAll('.screen-map-marker')).toHaveLength(1)
 expect(view.container.querySelectorAll('.screen-map-region')[1]).toHaveClass('is-selected')
 expect(view.container.querySelectorAll('.screen-map-region')[0]).not.toHaveClass('is-selected')
 expect(screen.getByText('当前：阳江 · 黄色省份高亮')).toBeInTheDocument()
})

it('单基地地图卡不重复“未登记坐标”计数说明，卡片内容超高时不居中裁切（首行与末行都能看到）', async () => {
  const features = [{ properties: { name: '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }]
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="base" onOpenRemote={vi.fn()} stations={[{ station_id: 'b', station_name: '乙基地', province: '广东省', latitude: null, longitude: null }]} />)
  await waitFor(() => expect(container.querySelector('.screen-map-detail h3')).toHaveTextContent('乙基地'))
  expect(screen.getByRole('button', { name: '查看基地遥感' })).toBeInTheDocument()
  expect(screen.getByText('仅显示行政区域，基地坐标未登记')).toBeInTheDocument()
  expect(screen.queryByText(/个基地未登记坐标/)).not.toBeInTheDocument()
  const { readFileSync } = await import('node:fs')
  const css = readFileSync('src/screens.css', 'utf8')
  expect(css).not.toMatch(/\.screen-map--base \.screen-map-detail\{justify-content:center\}/)
  expect(css).toContain('.screen-map--base .screen-map-detail>:first-child{margin-top:auto}')
})

it('放大或拖动地图后信息卡收成小标签，点开可再看，回到全国视图自动展开', async () => {
  const features = Array.from({ length: 34 }, (_, index) => ({ properties: { name: index ? `地区-${index}` : '广东省' }, geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] } }))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ features }) }))
  const { container } = render(<ScreenMap scope="platform" stations={[{ station_id: 'a', station_name: '甲基地', province: '广东省', latitude: 22.1, longitude: 113.2 }]} />)
  await screen.findByRole('button', { name: '放大地图' })
  const map = container.querySelector('.screen-map')!
  expect(map).toHaveAttribute('data-card', 'default')
  const { readFileSync } = await import('node:fs')
  fireEvent.click(screen.getByRole('button', { name: '放大地图' }))
  expect(map).toHaveAttribute('data-card', 'collapsed')
  fireEvent.click(screen.getByRole('button', { name: '展开基地信息：甲基地' }))
  expect(map).toHaveAttribute('data-card', 'open')
  fireEvent.click(screen.getByRole('button', { name: '收起信息卡' }))
  expect(map).toHaveAttribute('data-card', 'collapsed')
  fireEvent.click(screen.getByRole('button', { name: '重置地图缩放' }))
  expect(map).toHaveAttribute('data-card', 'default')
  // 全国视图下（矮屏由 CSS 显示为小标签）点小标签也能展开，再收起后保持收起，直到回到全国视图
  fireEvent.click(screen.getByRole('button', { name: '展开基地信息：甲基地' }))
  expect(map).toHaveAttribute('data-card', 'open')
  fireEvent.click(screen.getByRole('button', { name: '收起信息卡' }))
  expect(map).toHaveAttribute('data-card', 'collapsed')
  // 矮屏（≥1101 宽、≤850 高）全国视图下信息卡以小标签开始
  const viewportCss = readFileSync('src/command-viewport.css', 'utf8')
  const shortTier = viewportCss.slice(viewportCss.lastIndexOf('@media(min-width:1101px) and (max-height:850px)'))
  expect(shortTier).toContain('.screen-map[data-card=default] .screen-map-detail{display:none}')
  expect(shortTier).toContain('.screen-map[data-card=default] .screen-map-detail-chip{display:inline-flex}')
  // 收起只在大屏叠放信息卡时生效；其他地图版面默认不显示标签和“收起”按钮
  expect(readFileSync('src/screens.css', 'utf8')).toContain('.screen-map-detail-chip,.screen-map-detail-collapse{display:none}')
})
