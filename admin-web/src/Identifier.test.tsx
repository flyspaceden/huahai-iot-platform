import {AssetDialog} from './AssetWorkspace'
import { act, fireEvent, render, screen } from '@testing-library/react'
import Identifier from './Identifier'
const value = '12345678-1234-4321-9876-123456789abc'
function clipboard(writeText?: (value: string) => Promise<void>) { vi.stubGlobal('navigator', { clipboard: writeText ? { writeText } : undefined }) }
afterEach(() => vi.unstubAllGlobals())
it.each(['0034', 'abc', '1234567890123456789'])('短编号 %s 完整显示且没有多余操作', text => {
  render(<Identifier value={text} />)
  expect(screen.getByText(text)).toBeVisible(); expect(screen.queryByRole('button')).not.toBeInTheDocument()
})
it('20字符开始缩略为前后6字符，图标用浮层显示可选全文，不创建模态弹窗或撑开原组件', () => {
  render(<Identifier value="12345678901234567890" label="设备编号" />)
  expect(screen.getByText('123456…567890')).toBeVisible()
  const eye = screen.getByRole('button', { name: '查看完整编号' })
  expect(eye).toHaveAttribute('title', '查看完整编号'); expect(eye.textContent).toBe('')
  fireEvent.click(eye); const full = screen.getByLabelText('设备编号全文')
  expect(full).toHaveTextContent('12345678901234567890'); expect(full).toHaveAttribute('tabindex', '0')
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '收起完整编号' })); expect(screen.queryByLabelText('设备编号全文')).not.toBeInTheDocument()
})
it('复制按钮仅含图标，复制完整原值且不提交外层表单', async () => {
  const write = vi.fn().mockResolvedValue(undefined), submit = vi.fn(); clipboard(write)
  render(<form onSubmit={submit}><Identifier value={value} /></form>)
  const button = screen.getByRole('button', { name: '复制完整编号' })
  expect(button.textContent).toBe(''); expect(button).toHaveAttribute('title', '复制完整编号')
  fireEvent.click(button); expect(await screen.findByRole('status')).toHaveTextContent('已复制完整编号')
  expect(write).toHaveBeenCalledExactlyOnceWith(value); expect(submit).not.toHaveBeenCalled()
})
it.each([false, true])('复制未支持或失败时展开全文并明确失败，不假称成功：%s', async supported => {
  clipboard(supported ? vi.fn().mockRejectedValue(new Error('denied')) : undefined)
  render(<Identifier value={value} />); fireEvent.click(screen.getByRole('button', { name: '复制完整编号' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(supported ? '复制未完成' : '当前环境不支持复制')
  expect(screen.getByLabelText('编号全文')).toHaveTextContent(value); expect(screen.queryByRole('status')).not.toBeInTheDocument()
})
it('等待复制时防重复，换编号后旧结果不会覆盖新编号反馈', async () => {
  let finish!: () => void; const write = vi.fn(() => new Promise<void>(resolve => { finish = resolve })); clipboard(write)
  const ui = render(<Identifier value={value} />); const copy = screen.getByRole('button', { name: '复制完整编号' })
  fireEvent.click(copy); fireEvent.click(copy); expect(write).toHaveBeenCalledTimes(1); expect(copy).toBeDisabled()
  ui.rerender(<Identifier value="different-long-identifier-123456" />)
  await act(async () => finish()); expect(screen.queryByRole('status')).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '复制完整编号' })).toBeEnabled()
})
it('不判断编号内容，短状态或名称样式文本不被翻译', () => {
  render(<Identifier value="ACTIVE" />); expect(screen.getByText('ACTIVE')).toBeVisible()
})

it('完整编号与复制反馈浮在原组件外，外点和Escape关闭不触发父操作',()=>{
 const parent=vi.fn();render(<div onClick={parent}><Identifier value={value}/><button>其他位置</button></div>);const eye=screen.getByRole('button',{name:'查看完整编号'});const identifier=eye.closest('.identifier')!;const initialChildren=identifier.childElementCount;fireEvent.click(eye);const full=screen.getByLabelText('编号全文');expect(identifier.contains(full)).toBe(false);expect(identifier.childElementCount).toBe(initialChildren);expect(parent).not.toHaveBeenCalled();fireEvent.keyDown(document,{key:'Escape'});expect(screen.queryByLabelText('编号全文')).not.toBeInTheDocument();expect(eye).toHaveFocus();fireEvent.click(eye);fireEvent.pointerDown(screen.getByRole('button',{name:'其他位置'}));expect(screen.queryByLabelText('编号全文')).not.toBeInTheDocument()
})

it('编辑抽屉内Escape只收编号，复制失败时键盘可达完整文本且保留表单',async()=>{
 const close=vi.fn();clipboard();render(<AssetDialog title="编辑资料" onClose={close}><label>姓名<input defaultValue="未保存草稿"/></label><Identifier value={value}/></AssetDialog>);const eye=screen.getByRole('button',{name:'查看完整编号'});fireEvent.click(eye);fireEvent.keyDown(window,{key:'Escape'});expect(close).not.toHaveBeenCalled();expect(screen.getByRole('dialog',{name:'编辑资料'})).toBeVisible();expect(screen.queryByLabelText('编号全文')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'复制完整编号'}));await screen.findByRole('alert');const full=screen.getByLabelText('编号全文');expect(screen.getByRole('dialog').contains(full)).toBe(true);expect(full).toHaveFocus();expect(window.getSelection()?.toString()).toBe(value);expect(screen.getByRole('textbox',{name:'姓名'})).toHaveValue('未保存草稿')
})

it('编号保留尾号区分同一设备前缀，选项缩略也不改原值',async()=>{
 const {abbreviateIdentifier}=await import('./identifierText');const first='HH-GW-2026-abcdef-000001',second='HH-GW-2026-abcdef-000002';expect(abbreviateIdentifier(first)).not.toBe(abbreviateIdentifier(second));expect(abbreviateIdentifier(first)).toContain('000001');expect(abbreviateIdentifier(second)).toContain('000002')
})

it('基地短编号保留复制便利，不增加无用眼睛按钮',async()=>{
 const write=vi.fn().mockResolvedValue(undefined);clipboard(write);render(<Identifier value="S001" label="基地编号" copyShort/>);expect(screen.queryByRole('button',{name:'查看完整编号'})).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'复制基地编号'}));expect(await screen.findByRole('status')).toHaveTextContent('已复制完整编号');expect(write).toHaveBeenCalledExactlyOnceWith('S001')
})
