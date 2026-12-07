// AI 识别用的知识条目目录：把鱼类通用、罗非鱼、锦鲤、四种作物的条目整理成同一形状（不带用药）。
// 锦鲤条目带 ref 的，名称、学名、症状、确认方法、图片取病原库同 id 条目，id 仍用锦鲤条目自己的。
// 体积较大，只经动态 import('./kbKnowledgeCatalog') 使用，不要静态引入。
import koiCatalog from '../../../src/huahai_iot_admin/data/koi_disease_knowledge.json'
import pathogenCatalog from '../../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import type { PathogenImage } from '../PathogenDrugGuide'
import { cropEntries, tilapiaEntries } from '../speciesKnowledgeData'

// 条目预览复用大屏的图片组件，随目录一起按需加载
export { PathogenImages } from '../PathogenDrugGuide'

export type KbEntryOption = { species_key: string; entry_id: string; name: string; latin: string; signs: string; confirmation: string; images: PathogenImage[] }

type EntryLike = { id: string; name: string; latin?: string | null; signs?: string; confirmation?: string; images?: PathogenImage[] }
const toOption = (speciesKey: string) => (e: EntryLike): KbEntryOption => ({
  species_key: speciesKey, entry_id: e.id, name: e.name, latin: e.latin ?? '', signs: e.signs ?? '', confirmation: e.confirmation ?? '', images: e.images ?? [],
})

type KoiRow = EntryLike & { ref?: string }
function koiEntries(): EntryLike[] {
  const pathogens = new Map((pathogenCatalog.entries as EntryLike[]).map(e => [e.id, e]))
  return (koiCatalog.entries as KoiRow[]).map(e => {
    const base = e.ref ? pathogens.get(e.ref) : undefined
    if (!base) return e
    return { id: e.id, name: base.name, latin: base.latin, signs: base.signs, confirmation: base.confirmation, images: base.images }
  })
}

const cache = new Map<string, KbEntryOption[]>()
export function kbEntryOptions(speciesKey: string): KbEntryOption[] {
  const hit = cache.get(speciesKey)
  if (hit) return hit
  const rows: EntryLike[] = speciesKey === 'fish' ? pathogenCatalog.entries as EntryLike[]
    : speciesKey === 'tilapia' ? tilapiaEntries()
    : speciesKey === 'koi' ? koiEntries()
    : cropEntries(speciesKey)
  const options = rows.map(toOption(speciesKey))
  cache.set(speciesKey, options)
  return options
}

export function findKbEntry(speciesKey: string, entryId: string): KbEntryOption | undefined {
  return kbEntryOptions(speciesKey).find(e => e.entry_id === entryId)
}
