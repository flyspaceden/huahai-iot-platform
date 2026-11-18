import {createElement} from 'react'
import Identifier from './Identifier'
import { cellSearchText, isoToLocalInput, localInputToIso } from './formValues'
it('日期输入按本地时区转换并可回填', () => {
  const input = '2026-09-05T10:30'
  expect(localInputToIso(input)).toBe(new Date(input).toISOString())
  expect(isoToLocalInput(localInputToIso(input))).toBe(input)
  expect(localInputToIso('')).toBe('')
  expect(localInputToIso('bad')).toBe('')
  expect(isoToLocalInput('bad')).toBe('')
})
it('表格搜索只读取展示文本，不搜索隐藏属性', () => {
  expect(cellSearchText(['基地', { props: { secret: '隐藏内容', children: ['武汉', 12] } }])).toBe('基地 武汉 12')
  expect(cellSearchText(null)).toBe('')
})

it('编号默认简写时仍能按完整原值搜索，其他组件value不纳入隐藏搜索',()=>{
 const id='12345678-1234-4321-9876-123456789abc';expect(cellSearchText(createElement(Identifier,{value:id}))).toBe(id);expect(cellSearchText({type:'input',props:{value:'隐藏内容',children:'可见文本'}})).toBe('可见文本')
})
