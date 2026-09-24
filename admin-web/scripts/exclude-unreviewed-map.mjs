import { readdir, readFile, unlink } from 'node:fs/promises'

const root = new URL('../dist/api/', import.meta.url)
const assets = new URL('assets/', root)
const files = await readdir(assets)
const unreviewed = files.filter(name => /^china-provinces-[A-Za-z0-9_-]+\.geojson$/.test(name))
if (unreviewed.length !== 1) throw new Error('Expected exactly one local-review map asset in API build')

const rendered = await Promise.all(files.filter(name => /\.(js|css)$/.test(name)).map(name => readFile(new URL(name, assets), 'utf8')))
rendered.push(await readFile(new URL('index.html', root), 'utf8'))
for (const name of unreviewed) {
  if (rendered.some(content => content.includes(name))) throw new Error('Public bundle still references unreviewed map asset')
  await unlink(new URL(name, assets))
}
if ((await readdir(assets)).some(name => name.endsWith('.geojson'))) throw new Error('Unexpected map boundary in public build')
console.log('Unreviewed local map boundary excluded from API release build')
