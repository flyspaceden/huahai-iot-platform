// 品种病虫害知识：作物（荔枝、龙眼、圣女果、沉香）与罗非鱼资料随网页打包，在前端整理成大屏用的简明条目。
// 大屏只给领导和客户看：作物药不带用量、施药方法、安全间隔期、次数、备注；罗非鱼药沿用病原档案的 DrugSummary（同样不显示剂量）。
import cropRaw from '../../src/huahai_iot_admin/data/crop_pest_knowledge.json'
import tilapiaRaw from '../../src/huahai_iot_admin/data/tilapia_disease_knowledge.json'
import pathogenCatalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import type { PathogenDrug, PathogenEntry, PathogenImage } from './PathogenDrugGuide'

export const SPECIES_ORDER = ['fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood'] as const
export const SPECIES_STORAGE_KEY = 'huahai.kb.species'
export type SpeciesGroup = 'AQUATIC' | 'CROP'
export type SpeciesOption = {key: string; name: string; group: SpeciesGroup}

export type KnowledgeSource = {id: string; title: string; kind?: string; locator?: string | null; url?: string | null; status?: string}
export type CropSpecies = {key: string; name: string; latin: string; crop_class: string; crop_names: string[]}
export type CropDrug = {
  name: string; type: string; species: string[]; registered_crop: string; target: string; group_basis: string; basis: string[]
  // 常显提醒（如沉香“林木”大类登记的药），不属于开关裁剪字段，大屏在药名下显示
  warning?: string
  // 资料里有用量等字段，大屏一律不渲染
  dose?: string; method?: string; phi?: string; max_uses?: string; notes?: string
}
export type CropEntry = {
  id: string; name: string; aliases?: string[]; latin: string; kind: 'DISEASE' | 'PEST' | string; category: string; species: string[]
  parts: string; period: string; conditions: string[]; signs: string; confirmation: string; actions: string[]
  quarantine?: {text: string; basis: string[]}
  images: (PathogenImage & {species?: string[]})[]
  treatment: {status: string; summary: string; basis: string[]; drugs: CropDrug[]}
  sources: string[]
}
// scope：ALL 全面禁用；RESTRICTED 在蔬菜、瓜果、茶叶、菌类、中草药材上禁用；SCOPED 只对 classes 里的作物类别禁用，range 为名录原文范围
export type BannedPesticide = {name: string; scope: string; classes?: string[]; range?: string; basis: string[]}
type CropCatalog = {
  version: string; species: CropSpecies[]; categories: {id: string; name: string}[]; sources: KnowledgeSource[]
  drug_guide: {version: string; reviewed_on: string; edition: string; disclaimer: string; banned: BannedPesticide[]}
  entries: CropEntry[]
}
type TilapiaTreatment = {status: string; summary: string; prevention: string[]; basis: string[]; drugs?: PathogenDrug[]}
type TilapiaRawEntry = {
  id: string; ref?: string; name?: string; latin?: string; category: string; hosts?: string; signs?: string; confirmation?: string
  actions: string[]; tilapia_note?: string; reportable?: {text: string; basis: string[]}; images?: PathogenImage[]
  drugs?: {name: string}[]; treatment: TilapiaTreatment; sources?: string[]
}
type TilapiaCatalog = {version: string; categories: {id: string; name: string}[]; sources: KnowledgeSource[]; entries: TilapiaRawEntry[]}
export type PathogenEntryLike = PathogenEntry & {
  id: string; ref?: string; name: string; latin: string; category: string; hosts: string; signs: string; confirmation: string
  actions: string[]; sources: string[]; tilapia_note?: string; reportable?: {text: string; basis: string[]}
}

// 骨架资料的 entries 是空数组，JSON 推断出的类型不可用，这里按约定 A、B 显式声明
export const cropCatalog = cropRaw as unknown as CropCatalog
export const tilapiaCatalog = tilapiaRaw as unknown as TilapiaCatalog

const cropSpecies = (key: string) => cropCatalog.species.find(s => s.key === key)
const cropCount = (key: string) => cropCatalog.entries.filter(e => e.species.includes(key)).length

// 条目数为 0 的品种不出现；鱼类通用始终在
export const speciesOptions: SpeciesOption[] = SPECIES_ORDER.flatMap((key): SpeciesOption[] => {
  if (key === 'fish') return pathogenCatalog.entries.length ? [{key, name: '鱼类通用', group: 'AQUATIC'}] : []
  if (key === 'tilapia') return tilapiaCatalog.entries.length ? [{key, name: '罗非鱼', group: 'AQUATIC'}] : []
  const species = cropSpecies(key)
  return species && cropCount(key) ? [{key, name: species.name, group: 'CROP'}] : []
})

export const speciesOption = (key: string) => speciesOptions.find(o => o.key === key)

function storedSpecies() {
  try { return localStorage.getItem(SPECIES_STORAGE_KEY) ?? '' } catch { return '' }
}
export function rememberSpecies(key: string) {
  try { localStorage.setItem(SPECIES_STORAGE_KEY, key) } catch { /* 隐私模式等写不进去时只影响下次默认值 */ }
}

// 上次选过且仍可用的品种优先；没有记录时种植基地默认荔枝，其余鱼类通用
export function defaultSpecies(stationType?: string): string {
  const stored = storedSpecies()
  if (speciesOption(stored)) return stored
  if (stationType === 'CROP' && speciesOption('lychee')) return 'lychee'
  return 'fish'
}

// 禁限用清单按作物类别过滤（与后端 species_knowledge.banned_for 口径一致）：ALL 全部显示；
// RESTRICTED 在蔬菜、瓜果、茶叶、菌类、中草药材上禁用，三类作物都显示（沉香已核实按中草药材管理）；
// SCOPED 只在 classes 含该作物类别时显示。未知 scope 不显示。
const RESTRICTED_CROP_CLASSES = new Set(['FRUIT', 'VEGETABLE', 'HERBAL'])
export const RESTRICTED_RANGE = '禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。'
export function bannedFor<T extends {scope: string; classes?: string[]}>(cropClass: string, banned: T[]): T[] {
  return banned.filter(b => b.scope === 'ALL'
    || (b.scope === 'RESTRICTED' && RESTRICTED_CROP_CLASSES.has(cropClass))
    || (b.scope === 'SCOPED' && (b.classes ?? []).includes(cropClass)))
}

// 非全面禁用的条目按原文适用范围分组：[[范围原文, [药名…]], …]；RESTRICTED 缺 range 时用名录原文
export function bannedRanges(banned: BannedPesticide[]): [string, string[]][] {
  const groups = new Map<string, string[]>()
  for (const b of banned) {
    if (b.scope === 'ALL') continue
    const range = b.range || (b.scope === 'RESTRICTED' ? RESTRICTED_RANGE : '')
    if (!range) continue
    groups.set(range, [...(groups.get(range) ?? []), b.name])
  }
  return [...groups]
}

export function cropSpeciesInfo(key: string) {
  const species = cropSpecies(key)
  if (!species) return undefined
  const guide = cropCatalog.drug_guide
  return {species, guide: {...guide, banned: bannedFor(species.crop_class, guide.banned)}}
}

// 药只留登记在该品种上的；过滤空了而原来是“已登记”，降级为未查到登记药物（与后端接口口径一致）
export function cropEntries(key: string): CropEntry[] {
  const species = cropSpecies(key)
  if (!species) return []
  return cropCatalog.entries.filter(e => e.species.includes(key)).map(e => {
    const drugs = e.treatment.drugs.filter(d => d.species.includes(key))
    // 共用条目的配图可标适用品种；未标的各品种都显示（与后端接口口径一致）
    const images = e.images.filter(i => !i.species || i.species.includes(key))
    const downgraded = !drugs.length && e.treatment.status === 'REGISTERED'
    return {...e, images, treatment: {...e.treatment, drugs,
      ...(downgraded ? {status: 'NO_REGISTERED_DRUG', summary: `未查到登记在${species.name}上的药物；以农艺、物理和生物措施为主。`} : {})}}
  })
}

export function cropSource(id: string) {
  return cropCatalog.sources.find(s => s.id === id)
}

// 罗非鱼引用条目按约定 B 从病原库展开：名称、学名、宿主、症状、确认方法、图片和药行取病原库原文
const pathogenEntries = new Map(pathogenCatalog.entries.map(e => [e.id, e]))
export function tilapiaEntries(): PathogenEntryLike[] {
  return tilapiaCatalog.entries.flatMap((item): PathogenEntryLike[] => {
    const own = {category: item.category, actions: item.actions, tilapia_note: item.tilapia_note, reportable: item.reportable}
    const treatment = {status: item.treatment.status, summary: item.treatment.summary, prevention: item.treatment.prevention ?? [], basis: item.treatment.basis ?? []}
    if (item.ref) {
      const source = pathogenEntries.get(item.ref)
      if (!source) return []
      const rows = new Map(source.treatment.drugs.map(d => [d.name, d as PathogenDrug]))
      const drugs = (item.drugs ?? []).flatMap(d => rows.get(d.name) ?? [])
      return [{id: item.id, ref: item.ref, name: source.name, latin: source.latin, hosts: source.hosts, signs: source.signs,
        confirmation: source.confirmation, images: source.images, sources: item.sources ?? source.sources, ...own,
        treatment: {...treatment, drugs}}]
    }
    return [{id: item.id, name: item.name ?? item.id, latin: item.latin ?? '', hosts: item.hosts ?? '', signs: item.signs ?? '',
      confirmation: item.confirmation ?? '', images: item.images ?? [], sources: item.sources ?? [], ...own,
      treatment: {...treatment, drugs: item.treatment.drugs ?? []}}]
  })
}

// 罗非鱼依据先查罗非鱼资料，再查病原库
export function tilapiaSource(id: string): KnowledgeSource | undefined {
  return tilapiaCatalog.sources.find(s => s.id === id) ?? pathogenCatalog.sources.find(s => s.id === id)
}
