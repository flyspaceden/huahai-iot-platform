import { findKbEntry, kbEntryOptions } from './kbKnowledgeCatalog'
import koiCatalog from '../../../src/huahai_iot_admin/data/koi_disease_knowledge.json'

it('六个品种都有条目且 id 在品种内唯一', () => {
  for (const key of ['fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood']) {
    const rows = kbEntryOptions(key); expect(rows.length).toBeGreaterThan(0)
    expect(new Set(rows.map(r => r.entry_id)).size).toBe(rows.length)
  }
  expect(findKbEntry('fish', 'ich')?.name).toBeTruthy(); expect(findKbEntry('lychee', 'ich')).toBeUndefined()
})

it('锦鲤：条数与锦鲤库一致，引用条目取病原库资料，只在锦鲤下能查到', () => {
  const rows = kbEntryOptions('koi')
  expect(rows.length).toBe(koiCatalog.entries.length)
  expect(new Set(rows.map(r => r.entry_id)).size).toBe(rows.length)
  const ich = findKbEntry('koi', 'ich')
  expect(ich?.name).toBe('小瓜虫'); expect(ich?.signs).toBeTruthy(); expect(ich?.images.length).toBeGreaterThan(0)
  expect(findKbEntry('koi', 'khv')?.name).toBe('锦鲤疱疹病毒病')
  expect(findKbEntry('fish', 'khv')).toBeUndefined()
})
