import { createHash } from 'node:crypto'
import { readdir, readFile } from 'node:fs/promises'

// Verify the exact existing asset, not a claim of licensing or map approval.
const assets = new URL('../dist/api/assets/', import.meta.url)
const files = await readdir(assets)
const maps = files.filter(name => /^china-provinces-[A-Za-z0-9_-]+\.geojson$/.test(name))
if (maps.length !== 1) throw new Error('Expected one existing China map asset')
const data = await readFile(new URL(maps[0], assets))
if (createHash('sha256').update(data).digest('hex') !== '99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275') throw new Error('Unexpected map asset change')
const scripts = await Promise.all(files.filter(name => name.endsWith('.js')).map(name => readFile(new URL(name, assets), 'utf8')))
if (!scripts.some(script => script.includes(maps[0]))) throw new Error('Map asset is not referenced by the application')
console.log('Existing map asset and lazy application reference verified')
