import { findKbEntry, kbEntryOptions } from './kbKnowledgeCatalog'

it('六个品种都有条目且 id 在品种内唯一', () => {
  for (const key of ['fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood']) {
    const rows = kbEntryOptions(key); expect(rows.length).toBeGreaterThan(0)
    expect(new Set(rows.map(r => r.entry_id)).size).toBe(rows.length)
  }
  expect(findKbEntry('fish', 'ich')?.name).toBeTruthy(); expect(findKbEntry('lychee', 'ich')).toBeUndefined()
})
