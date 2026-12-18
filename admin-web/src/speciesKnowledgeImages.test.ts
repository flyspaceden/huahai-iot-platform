import { expect, it } from 'vitest'
import { cropEntries } from './speciesKnowledgeData'

// 共用条目的配图按品种显示：龙眼不再出现只拍荔枝的照片，每条都有自己的图
it('shows only pictures tagged for the selected crop, and every entry keeps at least one', () => {
  for (const key of ['lychee', 'longan']) {
    const entries = cropEntries(key)
    expect(entries.length).toBeGreaterThan(0)
    for (const entry of entries) {
      expect(entry.images.length, entry.id).toBeGreaterThan(0)
      expect(entry.images.every(image => !image.species || image.species.includes(key)), entry.id).toBe(true)
    }
  }
  const anthracnose = cropEntries('longan').find(entry => entry.id === 'litchi-anthracnose')!
  expect(anthracnose.images.map(image => image.file)).toEqual(['crop-longan-anthracnose-1.webp'])
  // 有龙眼专属图的条目，封面（第一张）就是龙眼自己的图
  for (const entry of cropEntries('longan').filter(entry => entry.images.some(image => image.species?.includes('longan'))))
    expect(entry.images[0].species, entry.id).toEqual(['longan'])
})
