import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import cropFixture from '../../tests/fixtures/species/crop_pest_fixture.json'
import tilapiaFixture from '../../tests/fixtures/species/tilapia_fixture.json'
import { KnowledgeWorkspace } from './PathogenKnowledge'
import { SpeciesSwitch } from './SpeciesKnowledge'
import { bannedFor, bannedRanges, defaultSpecies, speciesOptions } from './speciesKnowledgeData'

// 真实资料骨架的条目为空，测试一律换成 tests/fixtures/species 下的夹具
vi.mock('../../src/huahai_iot_admin/data/crop_pest_knowledge.json', async () => ({default: (await import('../../tests/fixtures/species/crop_pest_fixture.json')).default}))
vi.mock('../../src/huahai_iot_admin/data/tilapia_disease_knowledge.json', async () => ({default: (await import('../../tests/fixtures/species/tilapia_fixture.json')).default}))

const DISCLAIMER = '以上用药为参考建议，不构成植保处方。用药前请核对农药标签，按标签登记的作物、用量和安全间隔期使用，并咨询当地植保技术人员。因用药产生的后果由使用者自行承担，平台不承担法律责任。'
const speciesBar = () => screen.getByRole('group', {name: '品种'})
const pick = (name: string) => fireEvent.click(within(speciesBar()).getByRole('button', {name}))
const drugList = () => screen.getByRole('list', {name: '登记药物'})

beforeEach(() => localStorage.clear())

// 夹具里所有剂量类字段的非空原文：作物 dose/method/phi/max_uses/notes，罗非鱼 dose/course/withdrawal/not_for/notes
const values = (drugs: Record<string, unknown>[], fields: string[]) => drugs.flatMap(d => fields.map(f => d[f])).filter((v): v is string => typeof v === 'string' && v !== '')
const cropHidden = values(cropFixture.entries.flatMap(e => e.treatment.drugs as Record<string, unknown>[]), ['dose', 'method', 'phi', 'max_uses', 'notes'])
const tilapiaHidden = values(tilapiaFixture.entries.flatMap(e => ((e.treatment as {drugs?: Record<string, unknown>[]}).drugs ?? [])), ['dose', 'course', 'withdrawal', 'not_for', 'notes'])

it('只有一个品种可选时不显示切换条', () => {
  render(<SpeciesSwitch value="fish" onChange={() => {}} options={[{key: 'fish', name: '鱼类通用', group: 'AQUATIC'}]}/>)
  expect(screen.queryByRole('group', {name: '品种'})).not.toBeInTheDocument()
})

it('切换条只列有条目的品种，顺序同 SPECIES_ORDER', () => {
  expect(speciesOptions.map(o => o.key)).toEqual(['fish', 'tilapia', 'lychee', 'longan'])
  expect(speciesOptions.map(o => o.group)).toEqual(['AQUATIC', 'AQUATIC', 'CROP', 'CROP'])
  expect(defaultSpecies()).toBe('fish')
  expect(defaultSpecies('CROP')).toBe('lychee')
})

it('默认鱼类通用，内容与原来一致', () => {
  render(<KnowledgeWorkspace stationName="测试基地"/>)
  expect(within(speciesBar()).getByRole('button', {name: '鱼类通用'})).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', {name: '病原档案'})).toBeInTheDocument()
  expect(screen.getByText(`${catalog.entries.length} 个病原档案`)).toBeInTheDocument()
  expect(screen.getAllByText('小瓜虫').length).toBeGreaterThan(0)
})

it('种植基地第一次打开默认荔枝', () => {
  render(<KnowledgeWorkspace stationName="测试种植基地" stationType="CROP"/>)
  expect(within(speciesBar()).getByRole('button', {name: '荔枝'})).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('heading', {name: '测试夹具共用病害'})).toBeInTheDocument()
})

it('记住上次选的品种', () => {
  const first = render(<KnowledgeWorkspace stationName="测试基地"/>)
  pick('龙眼')
  expect(localStorage.getItem('huahai.kb.species')).toBe('longan')
  first.unmount()
  render(<KnowledgeWorkspace stationName="测试基地"/>)
  expect(within(speciesBar()).getByRole('button', {name: '龙眼'})).toHaveAttribute('aria-pressed', 'true')
})

it('荔枝与龙眼共用条目的药按品种过滤', () => {
  render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
  expect(within(drugList()).getAllByRole('listitem')).toHaveLength(2)
  pick('龙眼')
  expect(screen.getByRole('heading', {name: '测试夹具共用病害'})).toBeInTheDocument()
  const items = within(drugList()).getAllByRole('listitem')
  expect(items).toHaveLength(1)
  expect(items[0]).toHaveTextContent('测试夹具药乙 25%悬浮剂')
  // 只登记在荔枝上的药，选龙眼时不出现；该条目在龙眼下降级为未查到登记药物
  fireEvent.click(screen.getByRole('button', {name: /测试夹具仅荔枝有药/}))
  expect(screen.queryByText(/测试夹具药丙/)).not.toBeInTheDocument()
  expect(screen.getByText('未查到登记药物')).toBeInTheDocument()
  expect(screen.getByText('未查到登记在龙眼上的药物；以农艺、物理和生物措施为主。')).toBeInTheDocument()
})

it('大屏不显示用量和安全间隔期', () => {
  const {container} = render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
  expect(cropHidden).toEqual(expect.arrayContaining(['测试夹具间隔期不需要', '测试夹具次数不限', '10天', '喷雾']))
  expect(tilapiaHidden).toEqual(expect.arrayContaining(['测试夹具疗程3天', '测试夹具不适用对象', '500度日']))
  const check = () => {
    const text = container.textContent ?? ''
    for (const hidden of cropHidden) expect(text).not.toContain(hidden)
  }
  expect(container.textContent).toContain('登记作物：荔枝树')
  expect(container.textContent).toContain('防治对象：测试夹具病害')
  check()
  fireEvent.click(screen.getByRole('button', {name: /测试夹具检疫性害虫/}))
  expect(within(drugList()).getByText('按大类登记：测试夹具出处甲：荔枝属果树')).toBeInTheDocument()
  expect(screen.getByText('测试夹具：检疫性有害生物')).toBeInTheDocument()
  check()
  pick('罗非鱼')
  fireEvent.click(screen.getByRole('button', {name: /测试夹具罗非鱼病/}))
  const text = container.textContent ?? ''
  for (const hidden of tilapiaHidden) expect(text).not.toContain(hidden)
})

it('药名下常显 warning 提醒', () => {
  render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
  expect(screen.queryByRole('note')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: /测试夹具仅荔枝有药/}))
  const item = within(drugList()).getByRole('listitem')
  expect(within(item).getByRole('note')).toHaveTextContent('测试夹具：常显提醒。')
  // 在药名下、登记作物之前
  expect(item.textContent).toMatch(/测试夹具药丙 5%乳油.*测试夹具：常显提醒。.*登记作物：荔枝/)
})

it('未登记药物与无图片的条目正常显示', () => {
  render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
  fireEvent.click(screen.getByRole('button', {name: /测试夹具无登记药/}))
  expect(screen.getByRole('heading', {name: '测试夹具无登记药'})).toBeInTheDocument()
  expect(screen.getByText('未查到登记药物')).toBeVisible()
  expect(screen.getByText('图片待补')).toBeVisible()
  expect(screen.getByText('测试夹具：花叶')).toBeVisible()
  // 依据收入禁限用清单的出处（夹具里禁用药的依据只有出处乙，本条目自身只引用出处甲）
  expect(screen.getByRole('link', {name: '测试夹具出处乙'})).toBeInTheDocument()
})

it('作物分类与搜索', () => {
  render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
  expect(screen.getByText('4 个病虫害档案')).toBeInTheDocument()
  fireEvent.click(within(screen.getByRole('group', {name: '病虫害分类'})).getByRole('button', {name: '虫害'}))
  expect(screen.getByText('2 个病虫害档案')).toBeInTheDocument()
  fireEvent.click(within(screen.getByRole('group', {name: '病虫害分类'})).getByRole('button', {name: '全部'}))
  fireEvent.change(screen.getByRole('searchbox'), {target: {value: '测试夹具别名'}})
  expect(screen.getByText('1 个病虫害档案')).toBeInTheDocument()
  fireEvent.change(screen.getByRole('searchbox'), {target: {value: 'fixtura nulla'}})
  expect(screen.getByRole('heading', {name: '测试夹具无登记药'})).toBeInTheDocument()
})

it('禁限用清单按作物类别过滤', () => {
  const banned = [{name: '甲', scope: 'ALL', basis: []}, {name: '乙', scope: 'RESTRICTED', basis: []},
    {name: '丙', scope: 'SCOPED', classes: ['VEGETABLE'], range: '禁止在蔬菜上使用。', basis: []},
    {name: '丁', scope: 'SCOPED', classes: ['FRUIT', 'VEGETABLE', 'HERBAL'], range: '禁止在所有农作物上使用。', basis: []},
    {name: '戊', scope: 'PARTIAL', basis: []}]
  expect(bannedFor('FRUIT', banned).map(b => b.name)).toEqual(['甲', '乙', '丁'])
  expect(bannedFor('VEGETABLE', banned).map(b => b.name)).toEqual(['甲', '乙', '丙', '丁'])
  expect(bannedFor('HERBAL', banned).map(b => b.name)).toEqual(['甲', '乙', '丁'])
  expect(bannedFor('OTHER', banned).map(b => b.name)).toEqual(['甲'])
  // 非全面禁用的按原文范围分组；RESTRICTED 没写 range 时用名录原文
  expect(bannedRanges(bannedFor('VEGETABLE', banned))).toEqual([
    ['禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。', ['乙']], ['禁止在蔬菜上使用。', ['丙']], ['禁止在所有农作物上使用。', ['丁']]])
})

it('罗非鱼引用条目显示原文适用对象', () => {
  render(<KnowledgeWorkspace stationName="测试基地"/>)
  pick('罗非鱼')
  const source = catalog.entries.find(e => e.id === 'trichodina')!
  const drug = source.treatment.drugs.find(d => d.name === '硫酸铜硫酸亚铁粉（水产用）')!
  expect(screen.getByRole('heading', {name: source.name})).toBeInTheDocument()
  expect(screen.getByText(`适用：${drug.applies_to}`)).toBeInTheDocument()
  expect(screen.getByText('测试夹具：罗非鱼苗种期多发。')).toBeInTheDocument()
  // 引用条目只展开资料里列出的那一味药
  expect(screen.queryByText('苦参末')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: /测试夹具罗非鱼病/}))
  expect(screen.getByText('疫病上报提示')).toBeInTheDocument()
  expect(screen.getByText('测试夹具：二类动物疫病')).toBeInTheDocument()
  expect(screen.getByText('适用：罗非鱼')).toBeInTheDocument()
  // 罗非鱼自有出处进入“用药与禁用依据”
  const drugBasis = screen.getByRole('heading', {name: '用药与禁用依据'}).nextElementSibling as HTMLElement
  expect(within(drugBasis).getByText('测试夹具罗非鱼出处')).toBeInTheDocument()
})

it('选作物时栏目叫病虫害档案，并显示作物免责声明', () => {
  render(<KnowledgeWorkspace stationName="测试基地"/>)
  expect(screen.queryByText(DISCLAIMER)).not.toBeInTheDocument()
  pick('荔枝')
  expect(screen.getByRole('button', {name: '病虫害档案'})).toHaveAttribute('aria-pressed', 'true')
  expect(screen.queryByRole('button', {name: '病原档案'})).not.toBeInTheDocument()
  expect(screen.getByText(DISCLAIMER)).toBeInTheDocument()
  // 夹具：ALL 1 条、RESTRICTED 1 条、SCOPED 果树 1 条显示；SCOPED 蔬菜 1 条不显示
  const banned = screen.getByText(/禁限用清单（3 项/).closest('details')!
  expect(banned).not.toHaveAttribute('open')
  expect(within(banned).getByText('测试夹具禁用药')).toBeInTheDocument()
  const scoped = within(banned).getByRole('list', {name: '限定范围禁用'})
  expect(within(scoped).getByText('测试夹具限制使用药')).toBeInTheDocument()
  expect(within(scoped).getByText('禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。')).toBeInTheDocument()
  expect(within(scoped).getByText('测试夹具果树限用药')).toBeInTheDocument()
  expect(within(scoped).getByText('测试夹具：禁止在果树上使用。')).toBeInTheDocument()
  expect(within(banned).queryByText('测试夹具蔬菜限用药')).not.toBeInTheDocument()
  pick('鱼类通用')
  expect(screen.getByRole('button', {name: '病原档案'})).toBeInTheDocument()
})

it('顶部说明：作物、罗非鱼换成按品种的说明和该品种资料版本，鱼类通用不变', () => {
  render(<KnowledgeWorkspace stationName="测试基地"/>)
  const intro = () => document.querySelector('.kb-intro') as HTMLElement
  const FISH_INTRO = `从水体变化，找到需要核查的病原按病原查条件、查证据、查下一步。环境线索需要与养殖品种、症状及检测结果一起判断。整理候选版 ${catalog.version}`
  expect(intro().textContent).toBe(FISH_INTRO)
  pick('荔枝')
  expect(within(intro()).getByRole('heading', {name: '按品种查病虫害：看症状、怎么确认、怎么防，以及国家登记的用药。'})).toBeInTheDocument()
  expect(intro().textContent).not.toMatch(/水体|病原/)
  expect(within(intro()).getByText(`整理候选版 ${cropFixture.version}`)).toBeInTheDocument()
  pick('罗非鱼')
  expect(within(intro()).getByRole('heading', {name: '按品种查病虫害：看症状、怎么确认、怎么防，以及国家登记的用药。'})).toBeInTheDocument()
  expect(intro().textContent).not.toMatch(/水体|病原/)
  expect(within(intro()).getByText(`整理候选版 ${tilapiaFixture.version}`)).toBeInTheDocument()
  pick('鱼类通用')
  expect(intro().textContent).toBe(FISH_INTRO)
})

it('作物档案标题：学名为空时不多出分隔点', () => {
  const entry = cropFixture.entries.find(e => e.id === 'fixture-no-drug')!, latin = entry.latin
  entry.latin = ''
  try {
    render(<KnowledgeWorkspace stationName="测试基地" stationType="CROP"/>)
    fireEvent.click(screen.getByRole('button', {name: /测试夹具无登记药/}))
    const header = screen.getByRole('heading', {name: '测试夹具无登记药'}).closest('header')!
    expect(header.querySelector('p')!.textContent).toBe('荔枝')
    fireEvent.click(screen.getByRole('button', {name: /测试夹具共用病害/}))
    expect(screen.getByRole('heading', {name: '测试夹具共用病害'}).closest('header')!.querySelector('p')!.textContent).toBe('荔枝 · Fixtura communis')
  } finally { entry.latin = latin }
})
