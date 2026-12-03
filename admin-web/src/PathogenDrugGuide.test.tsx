import catalog from '../../src/huahai_iot_admin/data/pathogen_knowledge.json'
import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { DrugSummary, PathogenImages, type PathogenEntry } from './PathogenDrugGuide'

it('shows approved drug names, banned list, basis and disclaimer, but no dose', () => {
  const entry = catalog.entries.find(e => e.treatment.status === 'APPROVED_DRUGS')!
  const {container} = render(<DrugSummary entry={entry}/>)
  const text = container.textContent ?? ''
  expect(screen.getByRole('heading', {name: '国标用药参考'})).toBeVisible()
  for (const drug of entry.treatment.drugs) {
    expect(text).toContain(drug.name)
    expect(text).toContain(drug.applies_to)
    if (drug.dose !== '见产品说明书') expect(text).not.toContain(drug.dose)
  }
  expect(text).toContain(catalog.drug_guide.banned[0].name)
  expect(text).toContain(catalog.drug_guide.disclaimer)
})

it('shows placeholder for an entry without images and without drugs', () => {
  const entry = {images: [], treatment: {status: 'NO_APPROVED_DRUG', summary: 'x', drugs: [], prevention: [], basis: []}} as unknown as PathogenEntry
  render(<><PathogenImages entry={entry}/><DrugSummary entry={entry}/></>)
  expect(screen.getByText('图片待补')).toBeVisible()
  expect(screen.getByText('目前没有国家批准的针对性药物')).toBeVisible()
})

it('hides the credit line and the word 照片 for an image without credit', () => {
  const entry = {images: [{file: 'crop-agarwood-heortia-vitessoides-1.webp', thumb: '', kind: 'SYMPTOM', caption: '叶片病斑', credit: '', license: '', source_url: ''}]} as unknown as PathogenEntry
  render(<PathogenImages entry={entry}/>)
  expect(screen.getByText('叶片病斑')).toBeVisible()
  expect(screen.getByText('症状')).toBeVisible()
  expect(screen.queryByText(/授权/)).toBeNull()
  expect(screen.queryByText('原图出处')).toBeNull()
  expect(screen.queryByText(/照片/)).toBeNull()
})
